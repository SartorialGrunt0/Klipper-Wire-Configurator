"""A config file included by TWO holders is a Klipper startup fail (#75).

One file, one holder — the validation mirror of the graph-view re-home law
(law 4). Klipper loads a file once per ACTIVE include line, so a doubly-
included file defines every one of its sections twice and configfile.py
hard-fails on the duplicate section. KWC's UI now re-homes the include when
a card is reconnected; this pass catches the same shape written by hand, by
text edit, or by the AI write path, where no re-home runs.

Globs are SKIPPED, exactly as in the cycle and missing-include passes: a
glob line loads whatever its directory pattern expands to and can never be
keyed against another include line — two globs sharing a '*.cfg' tail name
disjoint files and MUST NOT collide.

Severity: ERROR — Klipper cannot load such a project at all.
"""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser.config_parser import parse_config  # noqa: E402
from parser.validator import validate_project_configs  # noqa: E402
from parser import project_checks  # noqa: E402

PRINTER = "[printer]\nkinematics: corexy\nmax_velocity: 300\nmax_accel: 3000\n"
MACRO = "[gcode_macro M]\ngcode: M105\n"
CODE = "double_include"


def _project(files: dict[str, str]) -> dict:
    return validate_project_configs({
        name: parse_config(text, name) for name, text in files.items()
    })


def _findings(results: dict) -> list[tuple[str, Any]]:
    return [
        (name, e)
        for name, fr in results.items() for e in fr.errors
        if e.code == CODE
    ]


def test_double_include_is_an_error_naming_both_holders():
    # printer.cfg and a.cfg both ACTIVE-include macros.cfg.
    results = _project({
        "printer.cfg": "[include macros.cfg]\n[include a.cfg]\n" + PRINTER,
        "a.cfg": "[include macros.cfg]\n[gcode_macro A]\ngcode: G28\n",
        "macros.cfg": MACRO,
    })
    findings = _findings(results)
    assert findings, "a file included by two holders must be flagged"
    assert all(e.severity == "error" for _f, e in findings)
    # One finding per participating include line, each anchored on its own
    # holder's include line (line 0 never renders in the editor gutter).
    assert sorted(name for name, _e in findings) == ["a.cfg", "printer.cfg"]
    for _name, e in findings:
        assert "macros.cfg" in e.message
        assert "printer.cfg" in e.message and "a.cfg" in e.message
        assert e.line_number == 1
        assert e.section == "include macros.cfg"


def test_fanout_is_legal():
    # One holder including TWO different files is not a double include.
    results = _project({
        "printer.cfg": "[include a.cfg]\n[include b.cfg]\n" + PRINTER,
        "a.cfg": "[gcode_macro A]\ngcode: G28\n",
        "b.cfg": "[gcode_macro B]\ngcode: G28\n",
    })
    assert _findings(results) == []


def test_commented_second_include_is_legal():
    # The commented line is inert — Klipper never loads it. It must sit in an
    # ACTIVE file (a.cfg is actively included below) so the pin runs THROUGH
    # the pass's is_commented_out guard; a commented line in a file no one
    # loads never reaches the guard and proves nothing.
    results = _project({
        "printer.cfg": "[include macros.cfg]\n[include a.cfg]\n" + PRINTER,
        "a.cfg": "#[include macros.cfg]\n[gcode_macro A]\ngcode: G28\n",
        "macros.cfg": MACRO,
    })
    assert _findings(results) == []


def test_self_include_in_two_files_caught():
    # macros.cfg includes itself AND printer.cfg includes it: two active
    # lines, two holders. (The pure one-line self-include stays the
    # include_cycle check's job; this is the cross-file shape.)
    results = _project({
        "printer.cfg": "[include macros.cfg]\n" + PRINTER,
        "macros.cfg": "[include macros.cfg]\n" + MACRO,
    })
    findings = _findings(results)
    assert findings, "a self-include living in two files must be flagged"
    assert sorted(name for name, _e in findings) == ["macros.cfg", "printer.cfg"]
    for _name, e in findings:
        assert "printer.cfg" in e.message and "macros.cfg" in e.message


def test_globs_never_collide():
    # Glob lines are SKIPPED (the cycle-builder law, F14 corrected): they
    # name a pattern, never a file. Two distinct globs sharing a '*.cfg'
    # tail — the old literal-basename keying made them "twins" — and even
    # two IDENTICAL glob lines never produce a finding; a glob and a plain
    # include never collide either.
    distinct_tails = _project({
        "printer.cfg": "[include macros/*.cfg]\n[include panels/*.cfg]\n" + PRINTER,
    })
    assert _findings(distinct_tails) == [], [
        e.message for _n, e in _findings(distinct_tails)]
    identical = _project({
        "printer.cfg": "[include cfg/*.cfg]\n[include a.cfg]\n" + PRINTER,
        "a.cfg": "[include cfg/*.cfg]\n[gcode_macro A]\ngcode: G28\n",
    })
    assert _findings(identical) == []
    glob_and_plain = _project({
        "printer.cfg": "[include cfg/*.cfg]\n[include a.cfg]\n" + PRINTER,
        "a.cfg": "[include plain.cfg]\n[gcode_macro A]\ngcode: M105\n",
        "cfg/plain.cfg": "[gcode_macro P]\ngcode: M105\n",
    })
    assert _findings(glob_and_plain) == []


def test_same_basename_different_path_spelling_collides():
    # Basename keying law: 'cfg/a.cfg' and 'a.cfg' are the SAME target once
    # Klipper resolves the include — two active holders, double definition,
    # startup fail. Differing path spellings never dodge the check.
    results = _project({
        "printer.cfg": "[include cfg/a.cfg]\n[include b.cfg]\n" + PRINTER,
        "b.cfg": "[include a.cfg]\n[gcode_macro B]\ngcode: M105\n",
        "cfg/a.cfg": MACRO,
    })
    findings = _findings(results)
    assert findings, "'cfg/a.cfg' + 'a.cfg' are two holders of ONE file"
    assert sorted({name for name, _e in findings}) == ["b.cfg", "printer.cfg"]
    for _name, e in findings:
        assert "a.cfg" in e.message


def test_inactive_holder_line_does_not_collide():
    # The ACTIVE-only half of the docstring contract: include lines in
    # loaded-but-UNREACHABLE files are inert — deleting the active_files
    # filter (mutation M11) turns dormant.cfg's line into a false
    # "macros.cfg has two holders" error on a project Klipper loads fine.
    configs = {
        "printer.cfg": parse_config("[include macros.cfg]\n" + PRINTER, "printer.cfg"),
        "macros.cfg": parse_config(MACRO, "macros.cfg"),
        "dormant.cfg": parse_config("[include macros.cfg]\n", "dormant.cfg"),
    }
    findings = project_checks._check_include_single_source(
        configs, active_files={"printer.cfg", "macros.cfg"})
    assert findings == []


def test_check_signature_defaults_active_files():
    # active_files=None means "all loaded files" (plan docstring contract).
    configs = {
        "printer.cfg": parse_config("[include macros.cfg]\n" + PRINTER, "printer.cfg"),
        "macros.cfg": parse_config("[include macros.cfg]\n" + MACRO, "macros.cfg"),
    }
    findings = project_checks._check_include_single_source(configs)
    assert sorted(name for name, _e in findings) == ["macros.cfg", "printer.cfg"]
