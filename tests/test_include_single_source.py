"""A config file included by TWO holders is a Klipper startup fail (#75).

One file, one holder — the validation mirror of the graph-view re-home law
(law 4). Klipper loads a file once per ACTIVE include line, so a doubly-
included file defines every one of its sections twice and configfile.py
hard-fails on the duplicate section. KWC's UI now re-homes the include when
a card is reconnected; this pass catches the same shape written by hand, by
text edit, or by the AI write path, where no re-home runs.

Globs match LITERALLY, exactly as in every other include consumer here
(_check_include_cycles, _check_missing_includes): a glob line only collides
with another identical literal spec — a documented conservative limit (F14).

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
    # The commented line is inert — Klipper never loads it.
    results = _project({
        "printer.cfg": "[include macros.cfg]\n" + PRINTER,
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


def test_globs_match_literally():
    # Two IDENTICAL glob lines collide (literal basename match); a glob and
    # a plain include never collide in-memory — documented conservative
    # limit (F14), same as the cycle/missing-include passes.
    collide = _project({
        "printer.cfg": "[include cfg/*.cfg]\n[include a.cfg]\n" + PRINTER,
        "a.cfg": "[include cfg/*.cfg]\n[gcode_macro A]\ngcode: G28\n",
    })
    assert len(_findings(collide)) == 2, [e.message for _n, e in _findings(collide)]
    no_collide = _project({
        "printer.cfg": "[include cfg/*.cfg]\n[include a.cfg]\n" + PRINTER,
        "a.cfg": "[include plain.cfg]\n[gcode_macro A]\ngcode: G28\n",
        "cfg/plain.cfg": "[gcode_macro P]\ngcode: M105\n",
    })
    assert _findings(no_collide) == []


def test_check_signature_defaults_active_files():
    # active_files=None means "all loaded files" (plan docstring contract).
    configs = {
        "printer.cfg": parse_config("[include macros.cfg]\n" + PRINTER, "printer.cfg"),
        "macros.cfg": parse_config("[include macros.cfg]\n" + MACRO, "macros.cfg"),
    }
    findings = project_checks._check_include_single_source(configs)
    assert sorted(name for name, _e in findings) == ["macros.cfg", "printer.cfg"]
