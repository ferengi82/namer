import unittest
from unittest import mock

from namer.http import TIMEOUT, CachedLimiterSession, Http


class UnitTestAsTheDefaultExecution(unittest.TestCase):
    def test_requests_get_a_timeout(self):
        with mock.patch.object(Http.session, 'request', return_value=mock.Mock(status_code=200)) as request:
            Http.get('https://example.org')
        self.assertEqual(request.call_args.kwargs['timeout'], TIMEOUT)

    def test_an_own_timeout_is_kept(self):
        with mock.patch.object(Http.session, 'request', return_value=mock.Mock(status_code=200)) as request:
            Http.get('https://example.org', timeout=3)
        self.assertEqual(request.call_args.kwargs['timeout'], 3)

    def test_cached_requests_get_a_timeout(self):
        session = mock.MagicMock(spec=CachedLimiterSession)
        session.request.return_value = mock.Mock(status_code=200)
        Http.get('https://example.org', cache_session=session)
        self.assertEqual(session.request.call_args.kwargs['timeout'], TIMEOUT)
