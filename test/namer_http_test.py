import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests
from requests_ratelimiter import LimiterSession

from namer.configuration_utils import default_config
from namer.http import REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE, TIMEOUT, CachedLimiterSession, Http, make_limiter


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


class RateLimitTest(unittest.TestCase):
    def setUp(self):
        self.kept = Http.limiter, Http.session

    def tearDown(self):
        Http.limiter, Http.session = self.kept

    @staticmethod
    def rates(limiter):
        return [(rate.limit, rate.interval) for rate in limiter.bucket_factory.rates]

    def test_default_rates_stay_well_below_theporndb(self):
        # Cloudflare allows 20 per 10 s for the host, ThePornDB 120 per minute for the token
        self.assertEqual((REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE), (2, 12))
        Http.configure(REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE)
        self.assertEqual(self.rates(Http.session.limiter), [(2, 10_000), (12, 60_000)])

    def test_cached_and_plain_session_count_together(self):
        with tempfile.TemporaryDirectory() as folder:
            cached = Http.create_cache_session(str(Path(folder) / 'cache'), backend='sqlite')
            self.assertIs(cached.limiter, Http.session.limiter)
            cached.close()

    def test_configure_sets_new_rates(self):
        Http.configure(5, 30)
        self.assertEqual(self.rates(Http.session.limiter), [(5, 10_000), (30, 60_000)])

    def test_a_limit_that_never_binds_is_left_out(self):
        # pyrate_limiter would refuse these combinations at the first request
        self.assertEqual(self.rates(make_limiter(1, 12)), [(1, 10_000)])
        self.assertEqual(self.rates(make_limiter(20, 10)), [(10, 60_000)])
        self.assertEqual(self.rates(make_limiter(0, 0)), [(1, 60_000)])
        for per_window, per_minute in ((1, 12), (20, 10), (2, 12), (0, 0), (100_000, 1_000_000)):
            session = LimiterSession(limiter=make_limiter(per_window, per_minute))
            with mock.patch.object(requests.Session, 'send', return_value=mock.Mock(status_code=200)):
                session.get('https://api.theporndb.net/scenes')

    def test_requests_wait_for_the_window(self):
        session = LimiterSession(limiter=make_limiter(2, 60, window_ms=300))
        with mock.patch.object(requests.Session, 'send', return_value=mock.Mock(status_code=200)):
            start = time.monotonic()
            for _ in range(5):
                session.get('https://api.theporndb.net/scenes')
            elapsed = time.monotonic() - start
        # 2 at once, 2 after one window, the fifth after the second
        self.assertGreaterEqual(elapsed, 0.6)

    def test_config_defaults_and_override(self):
        config = default_config()
        self.assertEqual((config.requests_per_10_seconds, config.requests_per_minute), (REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE))
        with tempfile.TemporaryDirectory() as folder:
            cfg = Path(folder) / 'namer.cfg'
            cfg.write_text('[namer]\nrequests_per_10_seconds = 4\nrequests_per_minute = 20\n', encoding='UTF-8')
            config = default_config(cfg)
        self.assertEqual((config.requests_per_10_seconds, config.requests_per_minute), (4, 20))


class CacheSessionTest(unittest.TestCase):
    def test_answers_without_a_result_are_kept(self):
        from datetime import timedelta

        from namer.__main__ import create_cache_session

        with tempfile.TemporaryDirectory() as folder:
            session = create_cache_session(Path(folder) / 'namer_cache', timedelta(minutes=10))
            self.assertEqual(tuple(session.settings.allowable_codes), (200, 404))
            self.assertIs(session.limiter, Http.limiter)
            session.close()
