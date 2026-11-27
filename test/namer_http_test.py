import unittest
from unittest import mock

from namer.http import TIMEOUT, Http


class UnitTestAsTheDefaultExecution(unittest.TestCase):
    def test_requests_get_a_timeout(self):
        with mock.patch('namer.http.requests.request') as request:
            Http.get('https://example.org')
        self.assertEqual(request.call_args.kwargs['timeout'], TIMEOUT)

    def test_an_own_timeout_is_kept(self):
        with mock.patch('namer.http.requests.request') as request:
            Http.get('https://example.org', timeout=3)
        self.assertEqual(request.call_args.kwargs['timeout'], 3)

    def test_cached_requests_get_a_timeout(self):
        with mock.patch('namer.http.CachedSession', new=mock.MagicMock) as session_type:
            session = session_type()
            Http.get('https://example.org', cache_session=session)
        self.assertEqual(session.request.call_args.kwargs['timeout'], TIMEOUT)
