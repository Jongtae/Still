"""#1735: a burst of connections waiting for the local web server is queued, not reset."""
import socket
import sys
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from personal_agent.quickstart import StillHTTPServer


def _burst(server_class, count):
    """Connect ``count`` clients while the server accepts none; return how many were refused."""
    server = server_class(('127.0.0.1', 0), BaseHTTPRequestHandler)
    clients, refused = [], 0
    try:
        for _ in range(count):
            client = socket.socket()
            client.settimeout(2)
            clients.append(client)
            try:
                client.connect(server.server_address)
                client.sendall(b'GET / HTTP/1.0\r\n\r\n')
            except OSError:
                refused += 1
    finally:
        for client in clients:
            client.close()
        server.server_close()
    return refused


class ListenBacklog(unittest.TestCase):
    def test_a_burst_of_twenty_waiting_connections_is_queued(self):
        # The page fires 4-6 requests every 1-2 s; other tabs and clients add more.
        self.assertGreaterEqual(StillHTTPServer.request_queue_size, 128)
        self.assertEqual(_burst(StillHTTPServer, 20), 0)

    @unittest.skipUnless(sys.platform == 'darwin', 'macOS resets a connection beyond the backlog at once')
    def test_the_stdlib_default_backlog_resets_that_burst_on_macos(self):
        self.assertGreater(_burst(ThreadingHTTPServer, 20), 0)


if __name__ == '__main__':
    unittest.main()
