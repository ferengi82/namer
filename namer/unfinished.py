"""
Remembers which files are being written, so that what a killed namer left over is found again without searching the
destination: that took 100 seconds for an archive of 200,000 files.
"""

import contextlib
import json
from pathlib import Path
from threading import Lock
from typing import Iterator, List, Optional, Set

from loguru import logger

# What is still being written has this extension, which is no movie's: namer may be killed meanwhile (docker stop), and
# the next start must not take the half for the movie.
PART_SUFFIX = '.namer-part'

_LOCK = Lock()
_PARTS: Set[Path] = set()
_journal: Optional[Path] = None


def _save():
    if _journal:
        try:
            new = _journal.with_name(_journal.name + '.new')
            new.write_text(json.dumps(sorted(map(str, _PARTS))), encoding='UTF-8')
            new.replace(_journal)
        except (OSError, ValueError) as error:
            # only the cleaning up after a kill depends on it
            logger.debug('Could not write {}: {}', _journal, error)


def keep_journal(file: Optional[Path]) -> List[Path]:
    """
    From now on file names what is being written. Returns what it named before: left over by a namer that was killed.
    """
    global _journal  # noqa: PLW0603
    left_over: List[Path] = []
    if file:
        with contextlib.suppress(OSError, ValueError, TypeError):
            left_over = [Path(name) for name in json.loads(file.read_text(encoding='UTF-8')) if isinstance(name, str) and name.endswith(PART_SUFFIX)]

    with _LOCK:
        _journal = file
        _PARTS.clear()
        # until they are deleted, namer may be killed again
        _PARTS.update(left_over)

    return left_over


def forget(part: Path):
    with _LOCK:
        _PARTS.discard(part)
        _save()


@contextlib.contextmanager
def writing(part: Path) -> Iterator[Path]:
    with _LOCK:
        _PARTS.add(part)
        _save()
    try:
        yield part
    finally:
        forget(part)
