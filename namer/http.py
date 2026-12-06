import time
from enum import Enum
from io import BytesIO
from typing import Optional

from loguru import logger
from requests import Session
from requests.exceptions import ConnectionError, Timeout, ChunkedEncodingError
from requests_cache import CacheMixin
from pyrate_limiter import Duration, Limiter, Rate
from requests_ratelimiter import LimiterMixin, LimiterSession
from requests_ratelimiter.buckets import HostBucketFactory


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


class Http:
    RETRIES = 3
    RETRY_BACKOFF = 1
    RETRY_STATUSES = (429, 500, 502, 503, 504)

    # The plain and the cached session share one limiter, so their requests count together
    limiter = make_limiter(REQUESTS_PER_10_SECONDS, REQUESTS_PER_MINUTE)
    session = LimiterSession(limiter=limiter)

    @staticmethod
    def configure(per_10_seconds: int, per_minute: int):
        """Sets the rates from namer.cfg; call it before create_cache_session"""
        Http.limiter = make_limiter(per_10_seconds, per_minute)
        Http.session = LimiterSession(limiter=Http.limiter)
        logger.debug(f'At most {per_10_seconds} requests per 10 s and {per_minute} per minute and host')

    @staticmethod
    def create_cache_session(*args, **kwargs) -> CachedLimiterSession:
        return CachedLimiterSession(*args, **{'limiter': Http.limiter, **kwargs})

    @staticmethod
    def request(method: RequestType, url: str, **kwargs):
        logger.debug(f'Requesting {method.value} "{url}"')

        retries = kwargs.pop('retries', Http.RETRIES)
        backoff = kwargs.pop('retry_backoff', Http.RETRY_BACKOFF)

        cache_session: Optional[CachedLimiterSession] = kwargs.pop('cache_session', None)
        session = cache_session if isinstance(cache_session, CachedLimiterSession) else Http.session
        kwargs.setdefault('timeout', TIMEOUT)

        for attempt in range(retries + 1):
            try:
                response = session.request(method.value, url, **kwargs)
                if response.status_code not in Http.RETRY_STATUSES or attempt >= retries:
                    return response

                retry_after = response.headers.get('Retry-After')
                try:
                    delay = float(retry_after) if retry_after else backoff * (2 ** attempt)
                except (ValueError, TypeError):
                    delay = backoff * (2 ** attempt)

                response.close()

                logger.warning(f'HTTP {response.status_code} for "{url}". Retrying in {delay:.1f}s ({attempt + 1}/{retries})')
                time.sleep(delay)
            except (ConnectionError, Timeout, ChunkedEncodingError) as error:
                if attempt >= retries:
                    raise

                delay = backoff * (2 ** attempt)

                logger.warning(f'{type(error).__name__} for "{url}". Retrying in {delay:.1f}s ({attempt + 1}/{retries})')
                time.sleep(delay)

        raise RuntimeError('Unexpected retry loop termination')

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
    def download_file(url: str, **kwargs) -> Optional[BytesIO]:
        kwargs.setdefault('stream', True)

        with Http.get(url, **kwargs) as response:
            if not response.ok:
                return None

            file = BytesIO()

            for data in response.iter_content(1024):
                if data:
                    file.write(data)

            file.seek(0)
            return file
