"""D-03 unit laws for the shared private-state writer."""
import os
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import services.secure_state as secure_state  # noqa: E402


def test_private_writer_uses_a_unique_temp_name_per_write(tmp_path, monkeypatch):
    """Two writes must never share one temp path: the old pid-only suffix
    made concurrent in-process writes open the same temp inode (O_TRUNC),
    so they could interleave and corrupt the store."""
    seen: list[str] = []
    real_replace = secure_state.os.replace

    def spy(src, dst):
        seen.append(str(src))
        return real_replace(src, dst)

    monkeypatch.setattr(secure_state.os, "replace", spy)
    path = tmp_path / "store.txt"
    secure_state.write_private_text(path, "first\n")
    secure_state.write_private_text(path, "second\n")
    assert len(seen) == 2
    assert seen[0] != seen[1], f"temp path reused across writes: {seen}"
    assert path.read_text(encoding="utf-8") == "second\n"


def test_private_writer_leaves_no_temp_litter_and_keeps_content_on_replace_failure(
    tmp_path, monkeypatch,
):
    path = tmp_path / "store.txt"
    path.write_text("original\n", encoding="utf-8")

    def fail_replace(src, dst):
        raise OSError("simulated replace failure")

    monkeypatch.setattr(secure_state.os, "replace", fail_replace)
    try:
        secure_state.write_private_text(path, "new\n")
    except OSError:
        pass
    else:  # pragma: no cover - the writer must propagate the failure
        raise AssertionError("write_private_text swallowed the replace failure")
    assert path.read_text(encoding="utf-8") == "original\n"
    assert list(tmp_path.iterdir()) == [path]


def test_private_writer_closes_fd_and_cleans_temp_on_write_failure(
    tmp_path, monkeypatch,
):
    """A failure INSIDE the file write (fd still open under the with-block)
    must close the descriptor, remove the temp file and keep old content."""
    path = tmp_path / "store.txt"
    path.write_text("original\n", encoding="utf-8")
    opened: list[int] = []
    real_fdopen = secure_state.os.fdopen

    class Wrapping:
        def __init__(self, fh):
            self._fh = fh

        def __enter__(self):
            self._fh.__enter__()
            return self

        def __exit__(self, *exc):
            return self._fh.__exit__(*exc)

        def write(self, data):
            raise OSError("simulated write failure")

    def fake_fdopen(fd, *a, **k):
        opened.append(fd)
        return Wrapping(real_fdopen(fd, *a, **k))

    monkeypatch.setattr(secure_state.os, "fdopen", fake_fdopen)
    with pytest.raises(OSError):
        secure_state.write_private_text(path, "new\n")
    assert len(opened) == 1
    with pytest.raises(OSError):
        os.fstat(opened[0])  # descriptor was closed by the with-block
    assert path.read_text(encoding="utf-8") == "original\n"
    assert list(tmp_path.iterdir()) == [path]


def test_private_writer_closes_fd_when_fdopen_fails(tmp_path, monkeypatch):
    """The owned_fd=True cleanup branch: if os.fdopen itself raises, the
    descriptor from mkstemp is still open and must be closed by the writer
    (mutation deleting the branch leaves this fd open)."""
    path = tmp_path / "store.txt"
    path.write_text("original\n", encoding="utf-8")
    opened: list[int] = []

    def fail_fdopen(fd, *a, **k):
        opened.append(fd)
        raise OSError("simulated fdopen failure")

    monkeypatch.setattr(secure_state.os, "fdopen", fail_fdopen)
    with pytest.raises(OSError):
        secure_state.write_private_text(path, "new\n")
    assert len(opened) == 1
    with pytest.raises(OSError):
        os.fstat(opened[0])  # owned_fd path closed the descriptor
    assert path.read_text(encoding="utf-8") == "original\n"
    assert list(tmp_path.iterdir()) == [path]
