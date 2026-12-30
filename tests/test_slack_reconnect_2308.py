"""#2308: Slack messages arrive again after a connection dropped without a TLS close.

The real SDK client talks TLS to a local WebSocket server; only the Web API answer and the address are stand-ins.
"""
import _ssl
import base64
import ctypes
import errno
import hashlib
import json
import socket
import ssl
import struct
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from slack_sdk.socket_mode.builtin import connection

from personal_agent.slack_surface import socket_client
from test_telegram_transport_121 import _certificate


def leave_tls_error():
    """Leave an error on this thread's OpenSSL queue, as a read of a connection dropped without a TLS close does.

    (Whether a real drop leaves one depends on which thread meets it first; this is the state itself.)
    """
    openssl = ctypes.CDLL(_ssl.__file__)
    openssl.ERR_peek_error.restype = ctypes.c_ulong
    openssl.BIO_new_file(b'/does-not-exist', b'r')
    return openssl.ERR_peek_error()


class Server:
    """A TLS WebSocket server that delivers one envelope on each connection, a moment after it opens."""

    def __init__(self, directory):
        self.context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.context.load_cert_chain(*_certificate(directory))
        self.listener = socket.create_server(('127.0.0.1', 0))
        self.port = self.listener.getsockname()[1]
        self.connections, self.open = 0, []
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                raw, _ = self.listener.accept()
            except OSError:
                return
            self.connections += 1
            threading.Thread(target=self.talk, args=(raw, self.connections), daemon=True).start()

    def talk(self, raw, number):
        try:
            conn = self.context.wrap_socket(raw, server_side=True)
            request = b''
            while b'\r\n\r\n' not in request:
                request += conn.recv(1024)
            key = next(line.split(b':', 1)[1].strip() for line in request.split(b'\r\n')
                       if line.lower().startswith(b'sec-websocket-key'))
            accept = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
            conn.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                         b'Sec-WebSocket-Accept: ' + accept + b'\r\n\r\n')
            time.sleep(0.5)   # the reader is waiting by now: only a read that waits meets a stale error
            body = json.dumps({'type': 'events_api', 'envelope_id': f'e{number}', 'payload': {'n': number}}).encode()
            conn.sendall(b'\x81' + (bytes([len(body)]) if len(body) < 126 else b'\x7e' + struct.pack('!H', len(body))) + body)
            self.open.append(conn)
            while conn.recv(1024):
                pass
        except OSError:
            pass

    def close(self):
        self.listener.close()
        for conn in self.open:
            conn.close()


class SlackReconnectTests(unittest.TestCase):
    def test_messages_arrive_again_after_a_dropped_connection(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        server = Server(tmp.name)
        self.addCleanup(server.close)
        trust = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        trust.check_hostname, trust.verify_mode = False, ssl.CERT_NONE
        receive, dropped = connection._receive_messages, []

        def tls(**_):
            return trust.wrap_socket(socket.create_connection(('127.0.0.1', server.port), 3))

        def first_read_meets_the_drop(**kwargs):
            if dropped:
                return receive(**kwargs)
            dropped.append(leave_tls_error())
            raise BrokenPipeError(errno.EPIPE, 'Broken pipe')
        web = SimpleNamespace(ssl=None, apps_connections_open=lambda **_: {'url': 'wss://slack.test/link/?ticket=1'})
        with mock.patch.object(connection, '_establish_new_socket_connection', tls), \
                mock.patch.object(connection, '_receive_messages', first_read_meets_the_drop), \
                self.assertLogs('personal_agent.slack.sdk', 'ERROR') as logs:
            client = socket_client('xapp-test', web)
            self.addCleanup(client.close)
            client.current_app_monitor.interval_seconds = 0.3
            got = threading.Event()
            client.socket_mode_request_listeners.append(lambda sdk, request: got.set())
            client.connect()
            self.assertTrue(got.wait(8), f'nothing arrived over {server.connections} connections')
        self.assertTrue(dropped[0], 'the reading thread really held a TLS error')
        self.assertEqual(server.connections, 2, 'the first new connection already works')
        self.assertEqual(len(logs.output), 1, logs.output)


if __name__ == '__main__':
    unittest.main()
