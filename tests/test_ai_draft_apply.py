"""Unit tests for services/ai_draft_apply.py — fenced cfg-block extraction."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', 'backend'))

from services.ai_draft_apply import (  # noqa: E402
    CONFIG_CODE_LANGUAGES,
    RE_CODE_BLOCK,
    extract_config_code_blocks,
)


def test_returns_all_config_language_blocks_in_order():
    content = (
        "Here is the change:\n"
        "```cfg\n[stepper_x]\nrotation_distance: 40\n```\n"
        "and another:\n"
        "```Klipper\n  [extruder]\n  nozzle_diameter: 0.4\n  ```\n"
        "and a plain fence:\n"
        "```\n[fan]\nspeed: 1\n```\n"
    )
    blocks = extract_config_code_blocks(content)
    assert blocks == [
        "[stepper_x]\nrotation_distance: 40",
        "[extruder]\n  nozzle_diameter: 0.4",
        "[fan]\nspeed: 1",
    ]


def test_config_languages_take_precedence_over_other_languages():
    content = (
        "```python\nprint('hi')\n```\n"
        "```printercfg\n[printer]\nkinematics: cartesian\n```\n"
    )
    assert extract_config_code_blocks(content) == ["[printer]\nkinematics: cartesian"]


def test_falls_back_to_first_non_config_language_block():
    content = (
        "```python\nprint('hi')\n```\n"
        "```bash\necho other\n```\n"
    )
    assert extract_config_code_blocks(content) == ["print('hi')"]


def test_empty_fenced_blocks_are_skipped():
    content = "```cfg\n   \n```\n```python\nreal()\n```\n"
    assert extract_config_code_blocks(content) == ["real()"]

    assert extract_config_code_blocks("```cfg\n\n```") == []


def test_raw_content_markers_are_returned_whole():
    delete_marker = "*[stepper_x]\nrest of the file\n"
    assert extract_config_code_blocks(delete_marker) == [delete_marker]

    file_hint = "# file: printer.cfg\n[printer]\n"
    assert extract_config_code_blocks(file_hint) == [file_hint]

    semicolon_hint = "intro\n  ; file : macros.cfg\n[gcode_macro X]\n"
    assert extract_config_code_blocks(semicolon_hint) == [semicolon_hint]


def test_no_blocks_and_no_markers_returns_empty_list():
    assert extract_config_code_blocks("just prose about [stepper_x] without fences") == []
    assert extract_config_code_blocks("") == []


def test_constants_match_expected_languages_and_regex():
    assert set(CONFIG_CODE_LANGUAGES) == {'', 'cfg', 'conf', 'ini', 'klipper', 'printercfg'}
    match = RE_CODE_BLOCK.search("```cfg\nx: 1\n```")
    assert match is not None
    assert match.group(1) == 'cfg'
    assert match.group(2) == "x: 1\n"
