import pytest

from namer.http import Http


@pytest.fixture(autouse=True)
def fast_http():
    """The fake ThePornDB and the parrot web server answer at once; the real pacing would only slow the tests down"""
    Http.configure(100_000, 600_000)
    yield
