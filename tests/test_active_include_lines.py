"""One active-include-line generator behind every include scan (#96).

Four checks used to scan the same law independently — the cycle builder,
the single-source (double-include) check, the missing-include scan, and
the self-include scan: walk the ACTIVE files' sections, keep non-commented
[include] lines, and drop empty or glob specs ("exactly as in the cycle
builder", said each copy's comment). The validator even ran the cycle and
single-source scans back to back, so every debounced edit walked every
section twice.

`_active_include_lines` is now the ONE implementation: it yields
(holder_file, line_number, full_header, spec) per active include line,
every include scan consumes it, and `validate_project_configs` walks the
project's include lines exactly once.

Regression contract:
- the generator applies the whole filter law (active-only, non-commented,
  non-glob, non-empty spec) and yields the four consumer fields;
- blanking the generator silences EVERY include finding class — proof
  each scan consumes it rather than keeping a private copy of the scan;
- a project validation makes exactly one project-wide include-line walk.
"""
import sys
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser.config_parser import ConfigFile, ConfigSection, parse_config  # noqa: E402
from parser.validator import validate_project_configs  # noqa: E402
from parser import project_checks  # noqa: E402

PRINTER = "[printer]\nkinematics: corexy\nmax_velocity: 300\nmax_accel: 3000\n"
INCLUDE_CODES = {"include_cycle", "double_include", "missing_include"}


def _configs(files: dict[str, str]) -> dict:
    return {name: parse_config(text, name) for name, text in files.items()}


def _findings(results: dict) -> list[tuple[str, Any]]:
    return [
        (name, e)
        for name, fr in results.items() for e in fr.errors
        if e.code in INCLUDE_CODES
    ]


def test_generator_yields_holder_line_header_and_spec():
    configs = _configs({
        "b.cfg": "[include a.cfg]\n[gcode_macro B]\ngcode: M105\n",
        "printer.cfg": ("[include  a.cfg ]\n#[include b.cfg]\n"
                        "[include cfg/*.cfg]\n" + PRINTER),
    })
    # Sorted by file, then source-line order. Commented-out and glob lines
    # never appear; the spec is the stripped include target; the header is
    # the section's own full_header so findings anchor in the gutter.
    assert list(project_checks._active_include_lines(configs)) == [
        ("b.cfg", 1, "include a.cfg", "a.cfg"),
        ("printer.cfg", 1, "include a.cfg", "a.cfg"),
    ]


def test_generator_skips_empty_specs():
    # A whitespace-only include spec is inert, not a line-0 mystery.
    config = ConfigFile(filename="printer.cfg", sections=[
        ConfigSection(section_type="include", section_name="   ",
                      full_header="include", line_number=1),
        ConfigSection(section_type="include", section_name="a.cfg",
                      full_header="include a.cfg", line_number=2),
    ])
    assert list(project_checks._active_include_lines({"printer.cfg": config})) == [
        ("printer.cfg", 2, "include a.cfg", "a.cfg"),
    ]


def test_generator_respects_the_active_set():
    configs = _configs({
        "printer.cfg": "[include macros.cfg]\n" + PRINTER,
        "macros.cfg": "[gcode_macro M]\ngcode: M105\n",
        "dormant.cfg": "[include macros.cfg]\n",
    })
    active = {"printer.cfg", "macros.cfg"}
    assert list(project_checks._active_include_lines(configs, active)) == [
        ("printer.cfg", 1, "include macros.cfg", "macros.cfg"),
    ]
    # active_files=None is the documented "all loaded files" default.
    assert ("dormant.cfg", 1, "include macros.cfg", "macros.cfg") in list(
        project_checks._active_include_lines(configs))


def test_blanking_the_generator_silences_every_include_scan(monkeypatch):
    # Unpatched, this project raises every class at once: a cycle
    # (printer <-> b), a double include (b included twice), a missing
    # include (gone.cfg), and a self-include (dormant d.cfg includes
    # itself — caught on the per-file path, active or not).
    project = _configs({
        "printer.cfg": ("[include b.cfg]\n[include b.cfg]\n"
                        "[include gone.cfg]\n[include c.cfg]\n" + PRINTER),
        "b.cfg": "[include printer.cfg]\n[gcode_macro B]\ngcode: M105\n",
        "c.cfg": "[gcode_macro C]\ngcode: M105\n",
        "d.cfg": "[include d.cfg]\n",
    })
    raised = {e.code for _n, e in _findings(validate_project_configs(project))}
    assert raised == INCLUDE_CODES, \
        f"project must raise every include-finding class, got {raised}"
    # One shared scan means one seam: blank it and NONE of the four finding
    # classes can fire — the cycle, single-source, missing-include and
    # self-include checks must have no private copy of the scan left.
    monkeypatch.setattr(project_checks, "_active_include_lines",
                        lambda configs, active_files=None: iter(()))
    results = validate_project_configs(project)
    assert _findings(results) == [], [
        e.message for _n, e in _findings(results)]


def test_project_validation_walks_include_lines_once(monkeypatch):
    # The walk-sharing half of #96: the missing-include, cycle and
    # single-source passes run off ONE project-wide scan, not one apiece.
    calls: list[list[str]] = []
    real = project_checks._active_include_lines

    def counting(configs, active_files=None):
        calls.append(sorted(configs))
        return real(configs, active_files)

    monkeypatch.setattr(project_checks, "_active_include_lines", counting)
    validate_project_configs(_configs({
        "printer.cfg": "[include macros.cfg]\n" + PRINTER,
        "macros.cfg": "[gcode_macro M]\ngcode: M105\n",
    }))
    project_wide = [names for names in calls if len(names) > 1]
    assert project_wide == [["macros.cfg", "printer.cfg"]], (
        f"expected one project-wide include-line walk, got {project_wide}")
