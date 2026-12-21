"""FTI-001 — whole-corpus parse -> smart_export byte-identity roundtrip.

Converted 2026-12-21 (test-suite integrity audit) from a print-only
diagnostic script that collected ZERO tests into real assertions. Ground
truth at conversion: all 296 vendored .cfg files (reference/config/**,
reference/Trident_backup/**) round-trip BYTE-IDENTICAL through
parse_config -> smart_export. Note what that actually pins (round-2
review): every corpus file exits smart_export through the verbatim
fast path (sections match 1-to-1 -> return raw_text), so this gate
covers parse normalization + the fast-path decision — the SURGICAL
re-writer is pinned by test_config_writer.py and the rebuild path by
test_diff_roundtrip.py. A fast-path regression reddens here, naming
the file.

Paths anchor to the repo root (the old cwd-relative globs silently
scanned zero files when pytest ran from anywhere else — the vacuity
class this conversion also fixes).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'backend'))

from parser.config_parser import parse_config  # noqa: E402
from parser.config_writer import smart_export  # noqa: E402


def _corpus() -> list[Path]:
    return sorted(
        set((ROOT / 'reference' / 'config').rglob('*.cfg'))
        | set((ROOT / 'reference' / 'Trident_backup').rglob('*.cfg'))
    )


def test_corpus_is_present():
    # Anti-vacuity: without the vendored corpus every test below is the
    # all()-over-empty class. The count only moves when someone prunes
    # or extends reference data.
    assert len(_corpus()) >= 200, (
        'reference .cfg corpus vanished or moved — the roundtrip gate '
        'is scanning nothing and passes vacuously'
    )


def test_every_reference_config_roundtrips_byte_identical():
    offenders = []
    skipped = []
    for cfg_path in _corpus():
        try:
            original = cfg_path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            skipped.append(cfg_path)
            continue
        exported = smart_export(parse_config(original, cfg_path.name))
        if exported != original:
            ol, el = original.splitlines(), exported.splitlines()
            diffs = sum(1 for a, b in zip(ol, el) if a != b) + abs(len(ol) - len(el))
            offenders.append(f"{cfg_path.relative_to(ROOT)} ({diffs} diff lines)")
    assert skipped == [], (
        f"non-UTF-8 files silently shrink the gate: {[str(f) for f in skipped]}"
    )
    assert offenders == [], (
        f"parse -> export lost fidelity on {len(offenders)} file(s):\n"
        + "\n".join(offenders)
    )


def test_export_never_raises_on_the_corpus():
    # The writer's crash-safety law: whatever the bytes, smart_export
    # must return text, not raise. Errors here used to print 'ERROR:'
    # lines into a terminal nobody read.
    for cfg_path in _corpus():
        try:
            original = cfg_path.read_text(encoding='utf-8')
        except UnicodeDecodeError:
            continue
        try:
            smart_export(parse_config(original, cfg_path.name))
        except Exception as ex:  # noqa: BLE001 - the point is: nothing may raise
            raise AssertionError(f"{cfg_path.relative_to(ROOT)}: {ex!r}") from ex
