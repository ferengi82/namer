import json
import os
import time
from contextlib import contextmanager
from enum import Enum
from pathlib import Path
from urllib.parse import urlparse
from io import BytesIO
from typing import Optional

from loguru import logger
from requests import Session
from requests.exceptions import ConnectionError, Timeout, ChunkedEncodingError
from requests_cache import CacheMixin
from pyrate_limiter import Duration, Limiter, Rate
from requests_ratelimiter import LimiterMixin, LimiterSession
from requests_ratelimiter.buckets import HostBucketFactory

try:
    import fcntl
except ImportError:  # windows: no flock, so rate_limit_file can not be shared there
    fcntl = None  # type: ignore


# Seconds to connect and to wait for each answer. Without them a server that
# accepts a request and never answers holds the single processing thread forever.
TIMEOUT = (10, 120)


class RequestType(Enum):
    GET = 'GET'
    POST = 'POST'
    HEAD = 'HEAD'


class CachedLimiterSession(CacheMixin, LimiterMixin, Session):
    """Session with caching and rate-limiting."""


# ThePornDB allows 120 requests per minute and user, and Cloudflare in front of it 20 per 10 seconds by IP.
# Every namer instance on a host, and every other client with the same token, shares both, so one instance
# only takes a small part by default (namer.cfg: requests_per_10_seconds, requests_per_minute).
REQUESTS_PER_10_SECONDS = 2
REQUESTS_PER_MINUTE = 12


def make_limiter(per_window: int, per_minute: int, window_ms: int = 10 * Duration.SECOND) -> Limiter:
    """One limiter, a bucket per host, never more than per_window requests in window_ms and per_minute in a minute.
    pyrate_limiter refuses (at the first request) a longer interval with a higher density or a limit not above the
    shorter one's, so a limit that can never bind is left out."""
    per_window, per_minute = max(1, int(per_window)), max(1, int(per_minute))
    rates = []
    if per_window < per_minute:
        rates.append(Rate(per_window, window_ms))
    if per_minute * window_ms <= per_window * Duration.MINUTE or not rates:
        rates.append(Rate(per_minute, Duration.MINUTE))
    return Limiter(HostBucketFactory(rates=rates), buffer_ms=50)


class _NoBuckets(HostBucketFactory):
    """Passes LimiterMixin's check for per-host limiting; SharedLimiter keeps its own count"""

    def __init__(self):  # noqa: D107  the factory's buckets and leak thread are not wanted
        self.rates = []


class SharedLimiter:
    """
    Counts the requests of every namer naming the same file (rate_limit_file), per host: at most per_window in any
    window seconds and per_minute in any minute for all of them together. One instance alone may use all of it,
    several share it; namers on one host share ThePornDB's limits anyway. A 429 seen by one pauses all of them.
    The file is locked (flock) only while it is read and written. Should it fail, this process counts alone at
    the default rates, so a broken file never stops namer.
    """

    bucket_factory = _NoBuckets()
    LOCK_SECONDS = 10

    def __init__(self, path: Path, per_window: int, per_minute: int, window: float = 10.0):
        self.path = Path(path)
        self.per_window, self.per_minute, self.window = max(1, int(per_window)), max(1, int(per_minute)), window
        self.fallback = make_limiter(REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE)
        self.failed = False

    def try_acquire(self, name: str, weight: int = 1, blocking: bool = True, timeout: float = -1) -> bool:
        deadline = time.monotonic() + timeout if timeout is not None and timeout >= 0 else None
        while True:
            try:
                wait = self.__take(name)
            except OSError as error:
                if not self.failed:
                    logger.error(f'Shared rate limit file {self.path} unusable ({error}), counting alone')
                    self.failed = True
                return self.fallback.try_acquire(name, weight=weight, blocking=blocking, timeout=timeout)

            self.failed = False
            if wait <= 0:
                return True
            if not blocking or (deadline is not None and time.monotonic() + wait > deadline):
                return False
            time.sleep(min(wait, 1.0))

    def blocked(self, host: str, seconds: float):
        """ThePornDB answered 429: nobody sharing the file sends to that host for seconds"""
        try:
            with self.__locked() as (handle, data):
                until = time.time() + seconds
                blocked = data.setdefault('blocked', {})
                blocked[host] = max(blocked.get(host, 0), until)
                self.__write(handle, data)
        except OSError as error:
            logger.error(f'Shared rate limit file {self.path} unusable ({error})')

    def __take(self, name: str) -> float:
        """Records a request and returns 0, or returns the seconds to wait"""
        with self.__locked() as (handle, data):
            now = time.time()
            wait = data.get('blocked', {}).get(name, 0) - now
            hosts = data.setdefault('hosts', {})
            stamps = sorted(stamp for stamp in hosts.get(name, []) if now - stamp < 60)
            recent = [stamp for stamp in stamps if now - stamp < self.window]
            if len(recent) >= self.per_window:
                wait = max(wait, recent[-self.per_window] + self.window - now)
            if len(stamps) >= self.per_minute:
                wait = max(wait, stamps[-self.per_minute] + 60 - now)
            if wait <= 0:
                stamps.append(now)
                hosts[name] = stamps
                for host in [host for host, values in hosts.items() if not any(now - stamp < 60 for stamp in values)]:
                    del hosts[host]
                data['blocked'] = {host: until for host, until in data.get('blocked', {}).items() if until > now}
                self.__write(handle, data)
            return wait

    @contextmanager
    def __locked(self):
        """The open file, locked, and what it holds"""
        if fcntl is None:
            raise OSError('this system has no file locks (flock)')

        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o666)
        with os.fdopen(fd, 'r+', encoding='UTF-8') as handle:
            end = time.monotonic() + SharedLimiter.LOCK_SECONDS
            while True:
                try:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() > end:
                        raise OSError(f'lock not given within {SharedLimiter.LOCK_SECONDS} s') from None
                    time.sleep(0.01)
            try:
                status = os.fstat(fd)
                if status.st_uid == os.getuid() and status.st_mode & 0o666 != 0o666:
                    os.chmod(self.path, 0o666)  # every namer, whatever user it runs as
                handle.seek(0)
                text = handle.read()
                try:
                    data = json.loads(text) if text.strip() else {}
                except ValueError:
                    data = {}
                yield handle, data if isinstance(data, dict) else {}
            finally:
                fcntl.flock(handle, fcntl.LOCK_UN)

    @staticmethod
    def __write(handle, data: dict):
        handle.seek(0)
        handle.truncate()
        handle.write(json.dumps(data, separators=(',', ':')))
        handle.flush()


class Http:
    RETRIES = 3
    RETRY_BACKOFF = 1
    RETRY_STATUSES = (429, 500, 502, 503, 504)
    # ThePornDB says no time with its 429, and counts per minute: 1, 2 and 4 s were too short, and the search was lost
    LIMITED_WAITS = (5, 10, 20, 40, 60)

    # The plain and the cached session share one limiter, so their requests count together
    limiter = make_limiter(REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE)
    session = LimiterSession(limiter=limiter)

    @staticmethod
    def configure(per_10_seconds: int, per_minute: int, shared_file: Optional[Path] = None):
        """Sets the rates from namer.cfg, for this process or, with shared_file, for every namer naming that file;
        call it before create_cache_session"""
        if shared_file:
            Http.limiter = SharedLimiter(shared_file, per_10_seconds, per_minute)
            # its own 429 handling (blocked) instead of LimiterMixin filling a bucket
            Http.session = LimiterSession(limiter=Http.limiter, limit_statuses=())
            logger.debug(f'At most {per_10_seconds} requests per 10 s and {per_minute} per minute and host, with every namer counting in {shared_file}')
        else:
            Http.limiter = make_limiter(per_10_seconds, per_minute)
            Http.session = LimiterSession(limiter=Http.limiter)
            logger.debug(f'At most {per_10_seconds} requests per 10 s and {per_minute} per minute and host')

    @staticmethod
    def create_cache_session(*args, **kwargs) -> CachedLimiterSession:
        extra = {'limit_statuses': ()} if isinstance(Http.limiter, SharedLimiter) else {}
        return CachedLimiterSession(*args, **{'limiter': Http.limiter, **extra, **kwargs})

    @staticmethod
    def request(method: RequestType, url: str, **kwargs):
        logger.debug(f'Requesting {method.value} "{url}"')

        retries = kwargs.pop('retries', Http.RETRIES)
        backoff = kwargs.pop('retry_backoff', Http.RETRY_BACKOFF)

        cache_session: Optional[CachedLimiterSession] = kwargs.pop('cache_session', None)
        session = cache_session if isinstance(cache_session, CachedLimiterSession) else Http.session
        kwargs.setdefault('timeout', TIMEOUT)

        attempt, limited = 0, 0  # tries again after other errors, and after a 429
        while True:
            try:
                response = session.request(method.value, url, **kwargs)
            except (ConnectionError, Timeout, ChunkedEncodingError) as error:
                if attempt >= retries:
                    raise

                delay = backoff * (2 ** attempt)
                attempt += 1
                logger.warning(f'{type(error).__name__} for "{url}". Retrying in {delay:.1f}s ({attempt}/{retries})')
                time.sleep(delay)
                continue

            if response.status_code not in Http.RETRY_STATUSES:
                return response

            if response.status_code == 429:
                if limited >= len(Http.LIMITED_WAITS):
                    return response
                delay = Http.__retry_after(response, Http.LIMITED_WAITS[limited])
                limited += 1
                count = f'{limited}/{len(Http.LIMITED_WAITS)}'
            else:
                if attempt >= retries:
                    return response
                delay = Http.__retry_after(response, backoff * (2 ** attempt))
                attempt += 1
                count = f'{attempt}/{retries}'

            response.close()

            if response.status_code == 429 and isinstance(Http.limiter, SharedLimiter):
                Http.limiter.blocked(urlparse(url).netloc, delay)

            logger.warning(f'HTTP {response.status_code} for "{url}". Retrying in {delay:.1f}s ({count})')
            time.sleep(delay)

    @staticmethod
    def __retry_after(response, default: float) -> float:
        """The seconds the server asks for, else default"""
        try:
            return float(response.headers.get('Retry-After') or default)
        except (ValueError, TypeError):
            return default

    @staticmethod
    def get(url: str, **kwargs):
        return Http.request(RequestType.GET, url, **kwargs)

    @staticmethod
    def post(url: str, **kwargs):
        return Http.request(RequestType.POST, url, **kwargs)

    @staticmethod
    def head(url: str, **kwargs):
        return Http.request(RequestType.HEAD, url, **kwargs)

    @staticmethod
    def download_to(url: str, target: Path, **kwargs) -> bool:
        """
        Streams url into target without holding it in memory (trailers are hundreds of MB). It is written beside
        target first, so an interrupted download never leaves a part that later counts as done.
        """
        kwargs.setdefault('stream', True)
        part = target.with_name(target.name + '.part')
        try:
            with Http.get(url, **kwargs) as response:
                if not response.ok:
                    return False

                with open(part, 'wb') as file:
                    for data in response.iter_content(1024 * 1024):
                        if data:
                            file.write(data)

            part.replace(target)
            return True
        finally:
            part.unlink(missing_ok=True)

    @staticmethod
    def download_file(url: str, **kwargs) -> Optional[BytesIO]:
        kwargs.setdefault('stream', True)

        with Http.get(url, **kwargs) as response:
            if not response.ok:
                return None

            file = BytesIO()

            # 1 KiB steps made a trailer of some 100 MB take a hundred thousand reads
            for data in response.iter_content(1024 * 1024):
                if data:
                    file.write(data)

            file.seek(0)
            return file
