"""#1890: a certificate or secure-connection failure is its own code, not ``host_unreachable``.

The RCA case: the site answers, but its certificate names another host (www.smbs.co.kr presented a
certificate for m.smbs.biz). The model must not be sent to another address for that, and no http://
fallback is tried.
"""
import queue
import threading
import unittest
from unittest import mock

from personal_agent import browser_session as bs
from personal_agent.browser_session import ToolError, WebKitWorkerDriver


class _Error:
    def __init__(self, domain, code):
        self._domain, self._code = domain, code

    def domain(self):
        return self._domain

    def code(self):
        return self._code


class TlsFailureMessageTests(unittest.TestCase):
    def test_message_names_the_certificate_cause_and_does_not_steer_to_another_address(self):
        text = bs.TLS_FAILED_TEXT
        self.assertIn('인증서', text)
        self.assertIn('보안 연결', text)
        self.assertNotIn('정확한 주소', text)
        self.assertNotIn('주소가 맞는지 확인', text)
        self.assertNotEqual(text, bs.HOST_UNREACHABLE_TEXT)


class WebKitTlsRouteTests(unittest.TestCase):
    def test_webkit_tls_codes_are_tls_failed_and_connection_codes_stay_unreachable(self):
        import personal_agent.browser_worker as bw
        for code in (-1200, -1201, -1202, -1203, -1204, -1205, -1206):
            with self.subTest(code=code):
                self.assertEqual(bw.navigation_error_code(_Error('NSURLErrorDomain', code)), 'tls_failed')
        for code in (-1001, -1004, -1005):
            with self.subTest(code=code):
                self.assertEqual(bw.navigation_error_code(_Error('NSURLErrorDomain', code)), 'host_unreachable')
        self.assertEqual(bw.navigation_error_code(_Error('NSURLErrorDomain', -1003)), 'host_not_found')


class WorkerReplyMappingTests(unittest.TestCase):
    """The session turns a worker's ``tls_failed`` reply into the TLS ToolError, with effect none.

    Drives the real reply handling in ``WebKitWorkerDriver._send_ident``; only the pipe to the
    worker process is stubbed (the command write answers with the given error).
    """

    def _driver_answering(self, error_code):
        # No worker process: construction skips ``_start`` (CI has no browser engine).
        with mock.patch.object(WebKitWorkerDriver, '_start', lambda self: None):
            driver = WebKitWorkerDriver('honest-fixture', cwd='.')
        driver._proc = object()
        driver._queue = queue.Queue()
        driver._observation_lock = threading.Lock()
        driver._observations = {'alive': True, 'drained': False, 'steps': {}, 'active': set()}

        def answer(proc, command):
            driver._queue.put({'id': command['id'], 'ok': False, 'error': error_code})

        driver._write_command = answer
        return driver

    def test_tls_failed_reply_raises_the_tls_message_and_code(self):
        driver = self._driver_answering('tls_failed')
        with self.assertRaises(ToolError) as caught:
            driver._send_ident('goto', 5, 1, None, url='https://www.smbs.co.kr/')
        self.assertEqual(caught.exception.code, 'tls_failed')
        self.assertEqual(str(caught.exception), bs.TLS_FAILED_TEXT)

    def test_host_unreachable_reply_keeps_its_own_message(self):
        driver = self._driver_answering('host_unreachable')
        with self.assertRaises(ToolError) as caught:
            driver._send_ident('goto', 5, 1, None, url='https://down.example/')
        self.assertEqual(caught.exception.code, 'host_unreachable')
        self.assertEqual(str(caught.exception), bs.HOST_UNREACHABLE_TEXT)


if __name__ == '__main__':
    unittest.main()
