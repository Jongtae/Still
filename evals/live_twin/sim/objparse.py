"""Tolerant extraction of JSON / Python-repr dicts from truncated stdout excerpts."""
import ast
import json


def _match(text, i):
    """Return index of the brace matching text[i]=='{', or -1 (string-aware)."""
    depth = 0
    q = None
    n = len(text)
    j = i
    while j < n:
        ch = text[j]
        if q:
            if ch == "\\":
                j += 2
                continue
            if ch == q:
                q = None
        else:
            if ch in "\"'":
                q = ch
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    return j if ch == "}" else -1
        j += 1
    return -1


def _load(s):
    try:
        return json.loads(s)
    except Exception:
        pass
    try:
        return ast.literal_eval(s)
    except Exception:
        return None


def objects(text):
    """Yield (pos, dict) for maximal complete dicts; descend into truncated ones."""
    i = 0
    n = len(text)
    while i < n:
        k = text.find("{", i)
        if k < 0:
            return
        e = _match(text, k)
        if e > 0:
            o = _load(text[k:e + 1])
            if isinstance(o, dict):
                yield k, o
                i = e + 1
                continue
        i = k + 1


def walk(o, path=()):
    """Yield (path, dict) for every dict nested in o."""
    if isinstance(o, dict):
        yield path, o
        for k, v in o.items():
            yield from walk(v, path + (k,))
    elif isinstance(o, list):
        for x in o:
            yield from walk(x, path + ("[]",))
