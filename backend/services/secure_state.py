"""Owner-only (0600) atomic writers for KWC's private state files.

Three modules — api_keys (api_keys.json), native_services (settings.json)
and warning_acknowledgments (acknowledged_*.cfg/.txt) — each carried their
own temp-file + os.replace writer, and the warning-acknowledgments copy
inherited the EXISTING file's mode instead of forcing owner-only, so a
legacy 0644 file never upgraded (D-03).

This module is the single writer: the temp file is CREATED 0600 (no
world-readable create window), replaced atomically, then the resulting
mode is verified and re-applied when the filesystem ignored the create
mode — with a loud warning when the bits still persist (the mode is the OS
truth; no inline platform predicate).
"""
from __future__ import annotations

import json
import logging
import os
import stat
import tempfile
from pathlib import Path
from typing import Any

_PRIVATE_MODE = stat.S_IRUSR | stat.S_IWUSR  # 0o600


def _enforce_private_mode(
    path: Path, logger: logging.Logger, label: str,
) -> None:
    """Re-apply 0600 when the filesystem ignored the create mode; warn if
    the bits persist (NFS/FAT/SMB homes can silently drop modes)."""
    mode = stat.S_IMODE(path.stat().st_mode)
    if mode & 0o077:
        try:
            os.chmod(path, _PRIVATE_MODE)
            mode = stat.S_IMODE(path.stat().st_mode)
        except OSError:
            pass
    if mode & 0o077:
        logger.warning(
            "%s is group/world-readable (mode %s) and the chmod fix failed "
            "— private state on this filesystem is readable by other users "
            "(NFS/FAT/SMB homes?).", label, oct(mode))


def write_private_text(
    path: Path,
    content: str,
    *,
    logger: logging.Logger | None = None,
    label: str | None = None,
) -> None:
    """Atomically write ``content`` to ``path`` owner-only (0600)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    # Unique temp per write (mkstemp is 0600 on POSIX and O_EXCL-safe):
    # a pid-only suffix let concurrent writes in one process share a temp
    # inode (O_TRUNC) and interleave/corrupt each other.
    fd, tmp_name = tempfile.mkstemp(
        prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    # mkstemp creates the descriptor 0600 on POSIX; _enforce_private_mode
    # re-checks the final mode and warns when a filesystem drops it.
    owned_fd = True
    try:
        fh = os.fdopen(fd, "w", encoding="utf-8")
        owned_fd = False  # the file object owns the descriptor from here
        with fh:
            fh.write(content)
        os.replace(tmp, path)
    except BaseException:
        if owned_fd:
            try:
                os.close(fd)
            except OSError:
                pass
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    _enforce_private_mode(
        path, logger or logging.getLogger(__name__), label or path.name)


def write_private_json(
    path: Path,
    data: Any,
    *,
    logger: logging.Logger | None = None,
    label: str | None = None,
) -> None:
    """Atomically write JSON ``data`` to ``path`` owner-only (0600)."""
    write_private_text(
        path, json.dumps(data, indent=2), logger=logger, label=label)


def append_private_text(
    path: Path,
    content: str,
    *,
    logger: logging.Logger | None = None,
    label: str | None = None,
) -> None:
    """Append to a private store, creating it 0600 and upgrading a legacy
    group/world-readable file to 0600 on the way through."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, _PRIVATE_MODE)
    with os.fdopen(fd, "a", encoding="utf-8") as fh:
        fh.write(content)
    _enforce_private_mode(
        path, logger or logging.getLogger(__name__), label or path.name)
