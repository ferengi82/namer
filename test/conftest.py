import pytest

import namer.watchdog
from namer.http import Http


@pytest.fixture(autouse=True)
def fast_http(monkeypatch):
    """The fake ThePornDB and the parrot web server answer at once, and test files are written in one go: the real
    pacing and the wait for a quiet file would only slow the tests down"""
    Http.configure(100_000, 600_000)
    monkeypatch.setattr(namer.watchdog, 'QUIET_SECONDS', 0)
    yield
