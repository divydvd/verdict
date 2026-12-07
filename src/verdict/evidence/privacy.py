"""Filesystem privacy helpers for failure evidence.

Evidence can contain screenshots, logcat and bug reports of a user's device, so
it is written owner-only: a directory the current user can enter, and files the
current user can read. Every writer goes through these two helpers rather than
calling `mkdir`/`chmod` itself, so a pre-existing world-readable directory or
file is tightened as well as a newly created one.
"""

from __future__ import annotations

from pathlib import Path

DIR_MODE = 0o700
FILE_MODE = 0o600


def private_dir(path: Path) -> Path:
    """Create `path` if needed and make it owner-only.

    `mkdir(mode=...)` is masked by the process umask and does nothing when the
    directory already exists, so the explicit `chmod` is what actually sets the
    mode. On a filesystem without POSIX permissions the `chmod` raises
    `OSError`; evidence collection must still work there, so it is ignored.
    """
    path.mkdir(parents=True, exist_ok=True, mode=DIR_MODE)
    try:
        path.chmod(DIR_MODE)
    except OSError:
        pass
    return path


def private_file(path: Path) -> Path:
    """Make an evidence file owner-only, ignoring filesystems without modes."""
    try:
        path.chmod(FILE_MODE)
    except OSError:
        pass
    return path
