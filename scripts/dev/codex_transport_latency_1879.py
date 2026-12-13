#!/usr/bin/env python3
"""Compare Codex exec with an initialized stdio app-server on macOS or Linux."""

import argparse
import json
import math
import os
from pathlib import Path
import selectors
import signal
import statistics
import subprocess
import sys
import tempfile
import time


PROMPT = "Reply with exactly OK. Do not use tools."
CONFIG = (
    'approval_policy="never"',
    'sandbox_mode="read-only"',
    'web_search="disabled"',
    'mcp_servers={}',
    'features.plugins=false',
    'features.shell_tool=false',
    'project_doc_max_bytes=0',
    'skills.include_instructions=false',
)


class JsonLines:
    def __init__(self, argv, cwd, *, rpc=False):
        self.process = subprocess.Popen(
            argv, cwd=cwd, start_new_session=True, bufsize=0,
            stdin=subprocess.PIPE if rpc else subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        )
        self.selector = selectors.DefaultSelector()
        self.selector.register(self.process.stdout, selectors.EVENT_READ)
        self.buffer = bytearray()
        self.received = 0.0
        self.request_id = 0
        if rpc:
            os.set_blocking(self.process.stdin.fileno(), False)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            if self.process.stdin is not None:
                self.process.stdin.close()
            if self.process.returncode is None:
                try:
                    self.process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    pass
        finally:
            try:
                os.killpg(self.process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            finally:
                self.process.wait(timeout=2)
                self.selector.close()
                self.process.stdout.close()

    def read(self, deadline):
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("deadline waiting for Codex stdout")
            end = self.buffer.find(b"\n")
            if end >= 0:
                line = self.buffer[:end]
                del self.buffer[:end + 1]
                received = self.received
            else:
                if not self.selector.select(remaining):
                    raise TimeoutError("deadline waiting for Codex stdout")
                chunk = os.read(self.process.stdout.fileno(), 65536)
                self.received = time.monotonic()
                if not chunk:
                    if not self.buffer:
                        raise ValueError("Codex stdout closed before the expected event")
                    line, self.buffer = self.buffer, bytearray()
                    received = self.received
                else:
                    self.buffer.extend(chunk)
                    continue
            if line.strip():
                try:
                    record = json.loads(line)
                except (ValueError, UnicodeError):
                    raise ValueError("invalid JSON on Codex stdout") from None
                if not isinstance(record, dict):
                    raise ValueError("expected a JSON object on Codex stdout")
                return received, record

    def send(self, message):
        line = (json.dumps(message) + "\n").encode()
        if os.write(self.process.stdin.fileno(), line) != len(line):
            raise ValueError("short write to app-server stdin")

    def request(self, method, params, deadline, *, events=(), thread_id=None):
        self.request_id += 1
        self.send({"id": self.request_id, "method": method, "params": params})
        result = None
        seen = {}
        while result is None or len(seen) < len(events):
            received, record = self.read(deadline)
            event = record.get("method")
            if "id" in record:
                if event is not None:
                    raise ValueError("unexpected app-server request to the benchmark client")
                if record["id"] != self.request_id:
                    raise ValueError("unexpected app-server response ID")
                if "error" in record or not isinstance(record.get("result"), dict):
                    raise ValueError(f"app-server rejected {method} or returned an invalid result")
                result = record["result"]
            elif event in events or event == "error":
                payload = record["params"]
                if thread_id is not None and payload.get("threadId") != thread_id:
                    continue
                if event == "error":
                    if method == "turn/start" and not payload.get("willRetry"):
                        raise ValueError("app-server reported a terminal turn error")
                else:
                    seen.setdefault(event, (received, payload))
        return result, seen


def measure_exec(binary, config, cwd, timeout):
    argv = [binary, "exec", "--json", "--ephemeral", "--skip-git-repo-check",
            *config, PROMPT]
    started = time.monotonic()
    deadline = started + timeout
    first = None
    with JsonLines(argv, cwd) as cli:
        while True:
            received, record = cli.read(deadline)
            event = record.get("type")
            if event == "thread.started" and first is None:
                first = received
            elif event in ("error", "turn.failed"):
                raise ValueError(f"exec emitted {event}")
            elif event == "turn.completed":
                if first is None:
                    raise ValueError("exec completed without thread.started")
                if cli.process.wait(timeout=max(0, deadline - time.monotonic())):
                    raise ValueError("exec exited unsuccessfully after turn.completed")
                return first - started, received - started


def measure_server(server, cwd, timeout):
    started = time.monotonic()
    deadline = started + timeout
    thread, events = server.request(
        "thread/start", {"cwd": cwd, "ephemeral": True, "approvalPolicy": "never",
                         "sandbox": "read-only"},
        deadline, events=("thread/started",),
    )
    thread_id = thread["thread"]["id"]
    first, opened = events["thread/started"]
    if opened["thread"]["id"] != thread_id or not thread["thread"]["ephemeral"]:
        raise ValueError("app-server did not start the requested ephemeral thread")

    turn_sent = time.monotonic()
    turn, events = server.request(
        "turn/start",
        {"threadId": thread_id,
         "input": [{"type": "text", "text": PROMPT, "text_elements": []}]},
        deadline, events=("turn/started", "turn/completed"), thread_id=thread_id,
    )
    turn_id = turn["turn"]["id"]
    turn_started, began = events["turn/started"]
    completed, finished = events["turn/completed"]
    if (began["turn"]["id"] != turn_id or finished["turn"]["id"] != turn_id
            or finished["turn"]["status"] != "completed"):
        raise ValueError("app-server did not complete the requested turn successfully")

    # Subscription cleanup occurs outside the recorded turn latency.
    closed, _ = server.request("thread/unsubscribe", {"threadId": thread_id},
                               time.monotonic() + timeout)
    if closed["status"] != "unsubscribed":
        raise ValueError("app-server did not release the thread subscription")
    return first - started, completed - started, turn_started - turn_sent


def summarize(mode, event, samples):
    p90 = sorted(samples)[math.ceil(0.9 * len(samples)) - 1]
    print(f"{mode:10} {event:28} median {statistics.median(samples):8.3f} s"
          f"   p90 {p90:8.3f} s   n={len(samples)}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=10, help="successful turns per mode")
    parser.add_argument("--timeout", type=float, default=240, help="seconds per sample")
    parser.add_argument("--codex", default="codex", help="Codex executable or path")
    parser.add_argument("--model", help="use the same explicit model in both modes")
    parser.add_argument("--effort", help="use the same explicit reasoning effort in both modes")
    args = parser.parse_args()
    if args.runs < 1 or not math.isfinite(args.timeout) or args.timeout <= 0:
        parser.error("--runs and --timeout must be positive and finite")
    binary = str(Path(args.codex).absolute()) if "/" in args.codex else args.codex
    config = [arg for value in CONFIG for arg in ("-c", value)]
    if args.model:
        config += ["-c", f"model={json.dumps(args.model)}"]
    if args.effort:
        config += ["-c", f"model_reasoning_effort={json.dumps(args.effort)}"]

    exec_samples, server_samples = [], []
    stage = "Codex version"
    try:
        version = subprocess.check_output(
            [binary, "--version"], timeout=args.timeout, text=True, stderr=subprocess.DEVNULL,
        ).strip()
        print(f"{version} | {args.runs} turns per mode | timeout {args.timeout:g} s", flush=True)
        with tempfile.TemporaryDirectory(prefix="codex-latency-1879-") as cwd:
            stage = "app-server initialize"
            with JsonLines([binary, "app-server", "--stdio", *config], cwd, rpc=True) as server:
                server.request("initialize", {
                    "clientInfo": {"name": "still_codex_latency", "title": None,
                                   "version": "1.0.0"},
                    "capabilities": None,
                }, time.monotonic() + args.timeout)
                server.send({"method": "initialized"})
                for index in range(args.runs):
                    # Alternate order to reduce bias from provider latency drift.
                    modes = ("exec", "app-server") if index % 2 == 0 else ("app-server", "exec")
                    for mode in modes:
                        stage = f"{mode} sample {index + 1}"
                        if mode == "exec":
                            exec_samples.append(measure_exec(binary, config, cwd, args.timeout))
                        else:
                            server_samples.append(measure_server(server, cwd, args.timeout))
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        # Never include raw stderr, provider messages or model output.
        detail = f": {exc}" if isinstance(exc, (ValueError, TimeoutError)) else ""
        print(f"{stage} failed ({type(exc).__name__}){detail}", file=sys.stderr)
        return 1

    for mode, samples, events in (
        ("exec", exec_samples, ("thread.started", "turn.completed")),
        ("app-server", server_samples,
         ("thread/started", "turn/completed", "turn/started after request")),
    ):
        for event, timings in zip(events, zip(*samples)):
            summarize(mode, event, timings)
    return 0


if __name__ == "__main__":
    sys.exit(main())
