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
