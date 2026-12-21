import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import requests
from requests_ratelimiter import LimiterSession

import namer.http
from namer.configuration_utils import default_config
from namer.http import REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE, TIMEOUT, CachedLimiterSession, Http, SharedLimiter, make_limiter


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


NEEDS_FLOCK = unittest.skipIf(namer.http.fcntl is None, 'no flock on this system')


class SharedLimiterTest(unittest.TestCase):
    def setUp(self):
        self.kept = Http.limiter, Http.session

    def tearDown(self):
        Http.limiter, Http.session = self.kept

    def test_without_flock_namer_counts_alone(self):
        """windows has no fcntl: importing it unconditionally kept namer from starting there"""
        with tempfile.TemporaryDirectory() as folder, mock.patch.object(namer.http, 'fcntl', None):
            path = Path(folder) / 'tpdb.json'
            limiter = SharedLimiter(path, 2, 12)
            self.assertTrue(limiter.try_acquire('api.theporndb.net'))
            limiter.blocked('api.theporndb.net', 1)  # logged, nothing raised
            self.assertFalse(path.exists())

    @NEEDS_FLOCK
    def test_namers_naming_one_file_count_together(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tpdb.json'
            # two namers, each with its own open file, as two processes would have
            first, second = SharedLimiter(path, 2, 60, window=0.3), SharedLimiter(path, 2, 60, window=0.3)
            start = time.monotonic()
            for limiter in (first, second, first, second, first):
                self.assertTrue(limiter.try_acquire('api.theporndb.net'))
            # 2 at once, 2 after one window, the fifth after the second: for both together
            self.assertGreaterEqual(time.monotonic() - start, 0.6)
            self.assertLess(time.monotonic() - start, 2)

    @NEEDS_FLOCK
    def test_other_hosts_count_apart(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tpdb.json'
            first, second = SharedLimiter(path, 2, 60), SharedLimiter(path, 2, 60)
            self.assertTrue(first.try_acquire('api.theporndb.net', blocking=False))
            self.assertTrue(second.try_acquire('api.theporndb.net', blocking=False))
            self.assertFalse(first.try_acquire('api.theporndb.net', blocking=False))
            self.assertTrue(first.try_acquire('thumb.theporndb.net', blocking=False))

    @NEEDS_FLOCK
    def test_one_namer_alone_may_use_all_of_it(self):
        with tempfile.TemporaryDirectory() as folder:
            limiter = SharedLimiter(Path(folder) / 'tpdb.json', 12, 72)
            for _ in range(12):
                self.assertTrue(limiter.try_acquire('api.theporndb.net', blocking=False))
            self.assertFalse(limiter.try_acquire('api.theporndb.net', blocking=False))

    @NEEDS_FLOCK
    def test_a_429_pauses_every_namer(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tpdb.json'
            first, second = SharedLimiter(path, 10, 60), SharedLimiter(path, 10, 60)
            first.blocked('api.theporndb.net', 0.5)
            self.assertFalse(second.try_acquire('api.theporndb.net', blocking=False))
            start = time.monotonic()
            self.assertTrue(second.try_acquire('api.theporndb.net'))
            self.assertGreaterEqual(time.monotonic() - start, 0.4)

    def test_an_unusable_file_never_stops_namer(self):
        limiter = SharedLimiter(Path('/nonexistent-dir/tpdb.json'), 2, 12)
        self.assertTrue(limiter.try_acquire('api.theporndb.net'))
        limiter.blocked('api.theporndb.net', 1)  # logged, nothing raised

    @NEEDS_FLOCK
    def test_a_damaged_file_starts_over(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tpdb.json'
            path.write_text('{"hosts": [', encoding='UTF-8')
            self.assertTrue(SharedLimiter(path, 2, 12).try_acquire('api.theporndb.net'))
            self.assertIn('api.theporndb.net', path.read_text(encoding='UTF-8'))

    @NEEDS_FLOCK
    def test_configure_with_a_file(self):
        with tempfile.TemporaryDirectory() as folder:
            Http.configure(12, 72, Path(folder) / 'tpdb.json')
            self.assertIsInstance(Http.limiter, SharedLimiter)
            cached = Http.create_cache_session(str(Path(folder) / 'cache'), backend='sqlite')
            self.assertIs(cached.limiter, Http.limiter)
            self.assertEqual(tuple(cached.limit_statuses), ())
            with mock.patch.object(requests.Session, 'send', return_value=mock.Mock(status_code=200)):
                Http.session.get('https://api.theporndb.net/scenes')
            self.assertIn('api.theporndb.net', (Path(folder) / 'tpdb.json').read_text(encoding='UTF-8'))
            cached.close()

    def test_config_reads_the_file(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(default_config().rate_limit_file)
            cfg = Path(folder) / 'namer.cfg'
            cfg.write_text('[namer]\nrate_limit_file = /storage/shared/tpdb.json\n', encoding='UTF-8')
            self.assertEqual(default_config(cfg).rate_limit_file, Path('/storage/shared/tpdb.json').resolve())

    def retried(self, status: int, refusals: int):
        """The answer, and the seconds waited before each new try"""
        Http.configure(REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE)
        answers = [mock.Mock(status_code=status, headers={}) for _ in range(refusals)] + [mock.Mock(status_code=200, headers={})]
        with mock.patch.object(Http.session, 'request', side_effect=answers), mock.patch('namer.http.time.sleep') as sleep:
            answer = Http.get('https://api.theporndb.net/scenes')
        return answer.status_code, [call.args[0] for call in sleep.call_args_list]

    def test_a_429_without_a_time_waits_until_theporndb_takes_requests_again(self):
        # ThePornDB says no time; its limits are per minute: 1, 2 and 4 seconds were not enough, the search was lost
        self.assertEqual(self.retried(429, 5), (200, [5, 10, 20, 40, 60]))
        self.assertEqual(self.retried(429, 6), (429, [5, 10, 20, 40, 60]))

    def test_other_errors_are_tried_again_soon(self):
        self.assertEqual(self.retried(503, 3), (200, [1, 2, 4]))
        self.assertEqual(self.retried(503, 4), (503, [1, 2, 4]))

    @NEEDS_FLOCK
    def test_a_429_through_http_pauses_the_others(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'tpdb.json'
            Http.configure(12, 72, path)
            refused = mock.Mock(status_code=429, headers={'Retry-After': '30'})
            answers = [refused, mock.Mock(status_code=200)]
            with mock.patch.object(Http.session, 'request', side_effect=answers), mock.patch('namer.http.time.sleep'):
                self.assertEqual(Http.get('https://api.theporndb.net/scenes').status_code, 200)
            other = SharedLimiter(path, 12, 72)
            self.assertFalse(other.try_acquire('api.theporndb.net', blocking=False))
