"""
Checks the files a browser asks for.
"""

from pathlib import Path

from flask import abort

from namer.configuration import NamerConfig


def resolve_failed_file(file_param: str, config: NamerConfig) -> Path:
    """
    Validate the ``file`` of a request and return an absolute, resolved
    path that is guaranteed to live inside ``config.failed_dir``.

    Rejects absolute paths, backslashes, directory traversal, symlink escapes,
    and non-file targets with an HTTP error.
    """
    if not file_param:
        abort(400)

    # Reject backslashes to avoid Windows-style escapes sneaking past.
    if '\\' in file_param:
        abort(400)

    candidate = Path(file_param)
    if candidate.is_absolute():
        abort(403)

    failed_root = config.failed_dir.resolve()
    try:
        requested = (failed_root / candidate).resolve()
    except (OSError, RuntimeError):
        abort(400)

    # ``resolve()`` follows symlinks; ``is_relative_to`` on the resolved path
    # catches both ``..`` traversal and symlink escapes out of failed_dir.
    if not requested.is_relative_to(failed_root):
        abort(403)

    if not requested.is_file():
        abort(404)

    return requested
