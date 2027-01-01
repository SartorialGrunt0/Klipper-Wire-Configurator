"""The SAVE_CONFIG tail is preserved ONCE by smart_export.

The tail block is carried in the PARSED model as the trailing comments of
whichever section sat last when the file was parsed. When surgical export
regenerates that section (anything about it differs from the raw text —
including the ownership moving because #74 spliced a new block above the
banner), write_section used to emit the model's copy of the tail inline AND
the preserved raw copy still lands at EOF: two complete SAVE_CONFIG blocks.
The law: with a preserved tail in the raw text, a section's trailing copy of
THAT SAME tail run must never be re-emitted.
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

from parser.config_parser import (  # noqa: E402
    ConfigFile,
    ConfigParam,
    ConfigSection,
    parse_config,
)
from parser import config_writer as cw  # noqa: E402

TAIL = [
    "#*# <---------------------- SAVE_CONFIG ---------------------->",
    "#*# DO NOT EDIT THIS BLOCK OR BELOW. The contents are auto-generated.",
    "#*#",
    "#*# [extruder]",
    "#*#  pressure_advance = 0.04",
]

TEXT = (
    "[printer]\n"
    "kinematics: corexy\n"
    "\n"
    "[gcode_macro BED_PROBE]\n"
    "gcode:\n"
    "    probe_bed\n"
    "#BED_MESH_CALIBRATE\n"
    + "\n".join(TAIL) + "\n"
)

MATERIALIZED = (
    "[printer]\n"
    "kinematics: corexy\n"
    "\n"
    "[gcode_macro BED_PROBE]\n"
    "gcode:\n"
    "    probe_bed\n"
    "#BED_MESH_CALIBRATE\n"
    "\n"
    "[output_pin probe_z]\n"
    "pin: PA0\n"
    "\n"
    + "\n".join(TAIL) + "\n"
)


def _new_probe_section() -> ConfigSection:
    return ConfigSection(
        section_type="output_pin",
        section_name="probe_z",
        full_header="output_pin probe_z",
        params=[ConfigParam(key="pin", value="PA0")],
        header_comments=[],
        trailing_comments=[],
        is_commented_out=False,
    )


def _config(raw_text: str, sections) -> ConfigFile:
    return ConfigFile(filename="printer.cfg", sections=sections, raw_text=raw_text)


def test_add_shape_desync_preserves_tail_once():
    # The #74 add shape: text has the new block spliced above the banner,
    # the model still carries the tail on the section that carried it at
    # parse time. Surgical export must land the block above the banner and
    # ship the tail EXACTLY once.
    original = parse_config(TEXT, "printer.cfg")
    sections = original.sections + [_new_probe_section()]
    out = cw.smart_export(_config(MATERIALIZED, sections))
    assert out.count("SAVE_CONFIG") == 1, "SAVE_CONFIG banner appeared twice"
    assert out.count("pressure_advance") == 1, "the auto-generated tail appeared twice"
    assert out.index("[output_pin probe_z]") < out.index("#*# <"), "block landed below the tail"
    assert out.count("#BED_MESH_CALIBRATE") == 1


def test_tail_section_edit_preserves_tail_once():
    # A direct edit of the section that carries the tail regenerates it; the
    # regenerated block must not re-emit the tail the preserved copy already
    # carries.
    original = parse_config(TEXT, "printer.cfg")
    sections = [
        ConfigSection(
            section_type=sec.section_type,
            section_name=sec.section_name,
            full_header=sec.full_header,
            params=[
                ConfigParam(key=p.key, value="probe_bed_faster" if p.key == "gcode" else p.value)
                if sec.full_header == "gcode_macro BED_PROBE" and p.key == "gcode" else p
                for p in sec.params
            ],
            header_comments=sec.header_comments,
            trailing_comments=sec.trailing_comments,
            is_commented_out=sec.is_commented_out,
            line_number=sec.line_number,
        )
        for sec in original.sections
    ]
    out = cw.smart_export(_config(TEXT, sections))
    assert out.count("SAVE_CONFIG") == 1, "regenerating the tail carrier duplicated the tail"
    assert out.index("probe_bed_faster") < out.index("#*# <")
    assert out.rstrip().endswith(TAIL[-1])


REAL_CFG = os.path.join(
    os.path.dirname(__file__), "..", "reference", "Trident_backup",
    "printer_data", "config", "printer.cfg",
)


def test_real_trident_bytes_add_shape_ships_tail_once():
    # The same law on the REAL config that dogfooding broke on: splicing the
    # new block above the banner (the #74 add) moves the tail run from the
    # old last section's trailing_comments to the new section's in the TEXT
    # half, while the submitted model still parks it on the old carrier.
    with open(REAL_CFG, encoding="utf-8") as fh:
        real = fh.read()
    real_lines = real.splitlines()
    banner = next(
        i for i, line in enumerate(real_lines)
        if line.startswith("#*# <") and "SAVE_CONFIG" in line
    )
    materialized = "\n".join(
        real_lines[:banner]
        + ["[output_pin probe_z]", "pin: PA0", ""]
        + real_lines[banner:]
    ) + "\n"
    model = parse_config(real, "printer.cfg").sections  # what the client has
    submitted = model + [_new_probe_section()]
    out = cw.smart_export(_config(materialized, submitted))
    assert out.count("SAVE_CONFIG") == 1, "the real tail block appeared twice"
    assert len([l for l in out.splitlines() if l.startswith("#*#")]) == len(
        [l for l in real_lines if l.startswith("#*#")]
    ), "the real tail's #*# lines were not shipped exactly once"
    # The real file carries "#BED_MESH_CALIBRATE" TWICE as config bytes (an
    # indented comment inside a macro body AND a bare trailing comment above
    # the banner): both must survive the add-shape export exactly once each.
    assert out.count("#BED_MESH_CALIBRATE") == real.count("#BED_MESH_CALIBRATE")
    assert out.index("[output_pin probe_z]") < out.index("#*# <")


def test_new_section_carrying_tail_ships_tail_once():
    # The new-section append call site of for_write: a payload that puts the
    # tail run on a section the raw text does not have yet must still ship
    # the tail exactly once (the preserved EOF copy wins; the ride-along
    # copy is not emitted).
    original = parse_config(TEXT, "printer.cfg")
    carried = _new_probe_section()
    carried.trailing_comments = list(TAIL)
    out = cw.smart_export(_config(TEXT, original.sections + [carried]))
    assert out.count("SAVE_CONFIG") == 1
    assert out.count("pressure_advance") == 1


def test_export_does_not_mutate_the_submitted_model():
    # for_write works on a view; the client-submitted sections must come
    # out of smart_export exactly as they went in.
    original = parse_config(TEXT, "printer.cfg")
    sections = original.sections + [_new_probe_section()]
    before = [list(sec.trailing_comments) for sec in sections]
    cw.smart_export(_config(MATERIALIZED, sections))
    assert [list(sec.trailing_comments) for sec in sections] == before


def test_near_copy_tail_lookalike_is_kept_not_trimmed():
    # The no-trim branch: a #*# run on the carrier that is NOT strip-equal
    # to the preserved tail is the section's own bytes — trimming it would
    # delete config content, so it is kept and the tail still ships once.
    original = parse_config(TEXT, "printer.cfg")
    near = [
        "#*# carried_near_copy = 1",
        "#*# [extruder]",
        "#*#  pressure_advance = 0.99",
    ]
    sections = []
    for sec in original.sections:
        if sec is original.sections[-1]:
            own = [c for c in sec.trailing_comments if not c.startswith("#*#")]
            sec.trailing_comments = own + near
        sections.append(sec)
    out = cw.smart_export(_config(TEXT, sections))
    assert out.count("carried_near_copy") == 1, "a near-copy of the tail was silently dropped"
    assert out.count("SAVE_CONFIG") == 1, "the preserved tail itself must still ship once"


def test_tailless_file_regeneration_is_unaffected():
    # Empty tail_cmp guard: with no preserved tail there is nothing to
    # compare against — regeneration behaves as if the fix were not there.
    assert cw._without_carried_tail_run(["# keep me"], []) == ["# keep me"]
    text = "[printer]\nkinematics: corexy\n\n[misc]\n#note\n"
    original = parse_config(text, "printer.cfg")
    sections = [
        ConfigSection(
            section_type=sec.section_type,
            section_name=sec.section_name,
            full_header=sec.full_header,
            params=[
                ConfigParam(key=p.key, value="hybrid_corexy" if p.key == "kinematics" else p.value)
                if sec.full_header == "printer" and p.key == "kinematics" else p
                for p in sec.params
            ],
            header_comments=sec.header_comments,
            trailing_comments=sec.trailing_comments,
            is_commented_out=sec.is_commented_out,
            line_number=sec.line_number,
        )
        for sec in original.sections
    ]
    out = cw.smart_export(_config(text, sections))
    assert out.count("kinematics: hybrid_corexy") == 1
    assert "#*#" not in out


def test_midfile_star_hash_comments_survive_regeneration():
    # A `#*#`-looking comment block mid-file (NOT the tail) is config bytes
    # like any other: regenerating its section keeps every line.
    text = (
        "[output_pin fan_note]\n"
        "pin: PA1\n"
        "#*# this is not the save_config tail\n"
        "\n"
        "[gcode_macro LATER]\n"
        "gcode: NOOP\n"
        "\n"
        + "\n".join(TAIL) + "\n"
    )
    original = parse_config(text, "printer.cfg")
    sections = [
        ConfigSection(
            section_type=sec.section_type,
            section_name=sec.section_name,
            full_header=sec.full_header,
            params=[
                ConfigParam(key=p.key, value="NOOP2" if p.key == "gcode" else p.value)
                if sec.full_header == "gcode_macro LATER" and p.key == "gcode" else p
                for p in sec.params
            ],
            header_comments=sec.header_comments,
            trailing_comments=sec.trailing_comments,
            is_commented_out=sec.is_commented_out,
            line_number=sec.line_number,
        )
        for sec in original.sections
    ]
    out = cw.smart_export(_config(text, sections))
    assert out.count("this is not the save_config tail") == 1
    assert out.count("SAVE_CONFIG") == 1
