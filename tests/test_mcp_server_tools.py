"""Tests for the embedded MCP server (mcp_server.py).

Covers the DocIndex search engine, all 14 tool handlers, argument
coercion, and the JSON-RPC protocol surface (initialize, tools/list,
tools/call, resources, ping).
"""
import io
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

import mcp_server  # noqa: E402
from mcp_server import DocIndex, McpServer  # noqa: E402


# ── Fixtures ────────────────────────────────────────────────────────────


def _make_doc(tmp_path, filename, content):
    path = tmp_path / filename
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return path


def _index_for(tmp_path):
    index = DocIndex(docs_dir=tmp_path)
    index.load()
    return index


def _call_tool(server, name, arguments):
    """Invoke a tool via the JSON-RPC surface and return its text result."""
    response = server.handle_jsonrpc({
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": name, "arguments": arguments},
    })
    assert response is not None
    assert "result" in response, response
    content = response["result"].get("content", [])
    return "\n".join(item.get("text", "") for item in content)


def _server(tmp_path):
    """Server backed by a synthetic docs index plus isolated user configs."""
    _make_doc(tmp_path / "docs", "Bed_Mesh.md", (
        "# Bed Mesh\n\n"
        "## horizontal_move_z\n\n"
        "The bed_mesh horizontal_move_z parameter sets the Z hop before travel.\n"
    ))
    _make_doc(tmp_path / "docs", "Probe.md", (
        "# Probe\n\n"
        "## z_offset\n\n"
        "The probe z_offset is calibrated against the nozzle.\n"
    ))
    _make_doc(tmp_path / "docs", "Config_Reference.md", (
        "# Config Reference\n\n"
        "### [bed_mesh]\n"
        "horizontal_move_z: The Z gap when traversing the mesh.\n"
        "\n"
        "### [extruder]\n"
        "heater_pin: Heater output pin.\n"
    ))
    server = McpServer(index=DocIndex(docs_dir=tmp_path / "docs"))
    server.index.load()

    # Isolated user config storage.
    mcp_server.LOCAL_CONFIGS_DIR = tmp_path / "user_configs"
    # Handlers resolve per call via _system_config_path(); point it at the
    # isolated dir so tests don't read the real host settings.
    mcp_server._system_config_path = lambda: tmp_path / "system_config"
    mcp_server.CONFIG_EXAMPLES_DIR = tmp_path / "config"
    (tmp_path / "config").mkdir(parents=True, exist_ok=True)
    return server, tmp_path


# ── DocIndex ────────────────────────────────────────────────────────────


def test_doc_index_loads_and_lists_docs(tmp_path):
    _make_doc(tmp_path, "Bed_Mesh.md", "# Bed Mesh\n\ncontent here")
    _make_doc(tmp_path, "Probe.md", "# Probe\n\nmore content")
    index = _index_for(tmp_path)

    assert index.is_ready()
    assert index.get_doc_count() == 2
    docs = index.list_docs()
    assert {d["filename"] for d in docs} == {"Bed_Mesh.md", "Probe.md"}
    assert all("headings" in d and "size_bytes" in d for d in docs)


def test_doc_index_load_missing_dir():
    index = DocIndex(docs_dir=Path("/nonexistent/path"))
    index.load()
    assert not index.is_ready()
    assert index.get_doc_count() == 0
    assert index.list_docs() == []


def test_doc_index_search_ranks_and_snippets(tmp_path):
    _make_doc(tmp_path, "Bed_Mesh.md", "# Bed Mesh\n\n" + "horizontal_move_z " * 30)
    _make_doc(tmp_path, "Probe.md", "# Probe\n\nno matching words here")
    index = _index_for(tmp_path)

    results = index.search("horizontal_move_z", limit=10)
    assert results
    assert results[0]["filename"] == "Bed_Mesh.md"
    assert results[0]["score"] > 0
    assert "horizontal_move_z" in results[0]["snippet"].lower()


def test_doc_index_search_empty_query(tmp_path):
    _make_doc(tmp_path, "Bed_Mesh.md", "# Bed Mesh")
    index = _index_for(tmp_path)
    assert index.search("") == []
    assert index.search("   ") == []


def test_doc_index_search_underscore_space_synonyms(tmp_path):
    _make_doc(tmp_path, "Bed_Mesh.md", "# Bed Mesh\n\n" + "horizontal_move_z " * 30)
    _make_doc(tmp_path, "Probe.md", "# Probe\n\nno matching words here")
    index = _index_for(tmp_path)

    # Natural-language spacing must match the joined config term.
    results = index.search("horizontal move z", limit=10)
    assert results
    assert results[0]["filename"] == "Bed_Mesh.md"


def test_doc_index_search_plural_fold(tmp_path):
    _make_doc(tmp_path, "Probe.md", "# Probe\n\nThe probe z_offset is calibrated. Probes measure offsets.\n")
    _make_doc(tmp_path, "Bed_Mesh.md", "# Bed Mesh\n\nno matching words here")
    index = _index_for(tmp_path)

    # Plural query forms must fold onto singular index terms (and vice versa).
    results = index.search("probe z offsets", limit=10)
    assert results
    assert results[0]["filename"] == "Probe.md"


def test_doc_index_search_alias_map(tmp_path):
    _make_doc(tmp_path, "Endstop.md", "# Endstop\n\nThe end_stop pin is configured.\n")
    _make_doc(tmp_path, "Probe.md", "# Probe\n\nno matching words here")
    index = _index_for(tmp_path)

    # Unseparated human spelling must match the joined config term.
    results = index.search("endstop", limit=10)
    assert results
    assert results[0]["filename"] == "Endstop.md"


def test_doc_index_read_doc_pagination(tmp_path):
    content = "A" * 100 + "B" * 100
    _make_doc(tmp_path, "Bed_Mesh.md", content)
    index = _index_for(tmp_path)

    first = index.read_doc("Bed_Mesh", limit=50)
    assert first["content"] == "A" * 50
    assert first["truncated"] is True
    assert first["total_chars"] == 200

    second = index.read_doc("Bed_Mesh", offset=100, limit=200)
    assert second["content"] == "B" * 100
    assert second["truncated"] is False

    assert index.read_doc("Missing") is None


def test_doc_index_config_reference_section(tmp_path):
    _make_doc(tmp_path, "Config_Reference.md", (
        "# Config Reference\n\n"
        "### [bed_mesh]\n"
        "horizontal_move_z: The Z gap.\n"
        "\n"
        "### [extruder]\n"
        "heater_pin: Heater output.\n"
    ))
    index = _index_for(tmp_path)

    result = index.get_config_reference_section("bed_mesh")
    assert result is not None
    assert result["section"] == "bed_mesh"
    assert "horizontal_move_z" in result["content"]
    assert "bed_mesh" in result["aliases"]

    assert index.get_config_reference_section("nonexistent") is None


# ── search_klipper_docs / read_klipper_doc / list_klipper_docs ──────────


def test_search_klipper_docs(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_klipper_docs", {"query": "horizontal_move_z"})
    assert "Search results for: horizontal_move_z" in out
    assert "Bed_Mesh.md" in out
    assert "score" in out


def test_search_klipper_docs_empty_query(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_klipper_docs", {"query": "  "})
    assert "Please provide a search query" in out


def test_search_klipper_docs_no_results(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_klipper_docs", {"query": "zzzznomatchzzzz"})
    assert "No results found" in out


def test_search_klipper_docs_config_reference_section(tmp_path):
    # A hit inside Config_Reference.md must carry the enclosing section so
    # the model can jump straight to get_config_reference_section.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_klipper_docs", {"query": "heater_pin"})
    assert "Config_Reference.md [extruder]" in out
    assert "score" in out


def test_search_klipper_docs_config_reference_top_of_file(tmp_path):
    # A match in the Config_Reference preamble (before any ### [section])
    # must be labelled "(top of file)" rather than a wrong section name.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_klipper_docs", {"query": "Config Reference"})
    assert "Config_Reference.md (top of file)" in out


def test_read_klipper_doc(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "read_klipper_doc", {"filename": "Bed_Mesh.md"})
    assert "# Bed_Mesh.md" in out
    assert "horizontal_move_z" in out


def test_read_klipper_doc_partial_match(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "read_klipper_doc", {"filename": "Bed_Mesh"})
    assert "# Bed_Mesh.md" in out


def test_read_klipper_doc_not_found(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "read_klipper_doc", {"filename": "Nope.md"})
    assert "not found" in out


def test_read_klipper_doc_empty_filename(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "read_klipper_doc", {"filename": ""})
    assert "Please provide a filename" in out


def test_list_klipper_docs(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "list_klipper_docs", {})
    assert "Klipper Documentation" in out
    assert "Bed_Mesh.md" in out
    assert "Probe.md" in out


# ── get_config_reference_section ────────────────────────────────────────


def test_get_config_reference_section(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "get_config_reference_section", {"section_name": "bed_mesh"})
    assert "# [bed_mesh]" in out
    assert "horizontal_move_z" in out


def test_get_config_reference_section_not_found(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "get_config_reference_section", {"section_name": "warp_drive"})
    assert "not found" in out
    assert "list_sections" in out  # nudge points at advertised tools only


# ── validate_klipper_config ─────────────────────────────────────────────


def test_validate_klipper_config_valid(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_klipper_config", {
        "config_text": "[mcu]\nserial: /dev/serial/by-id/usb-klipper\n",
    })
    assert "Validation result" in out
    assert "valid" in out.lower() or "Errors" in out


def test_validate_klipper_config_empty(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_klipper_config", {"config_text": ""})
    assert "Please provide config text" in out


# ── search_example_configs / read_example_config ────────────────────────


def test_search_example_configs(tmp_path):
    server, root = _server(tmp_path)
    mainboard = root / "config" / "Mainboard"
    mainboard.mkdir(parents=True)
    (mainboard / "generic-bigtreetech-manta-m4p.cfg").write_text(
        "# BTT Manta M4P board\n[mcu]\nserial: /dev/serial/by-id/xyz\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_example_configs", {"query": "manta"})
    assert "Example configs matching: manta" in out
    assert "generic-bigtreetech-manta-m4p.cfg" in out


def test_search_example_configs_empty_query(tmp_path):
    # Empty query is a browse: list everything (capped) instead of erroring.
    server, root = _server(tmp_path)
    mainboard = root / "config" / "Mainboard"
    mainboard.mkdir(parents=True)
    (mainboard / "generic-bigtreetech-manta-m4p.cfg").write_text(
        "[mcu]\nserial: xyz\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_example_configs", {"query": ""})
    assert "All example configs:" in out
    assert "generic-bigtreetech-manta-m4p.cfg" in out


def test_search_example_configs_no_results(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_example_configs", {"query": "zzzznomatch"})
    assert "No example configs matching" in out


def test_read_example_config(tmp_path):
    server, root = _server(tmp_path)
    mainboard = root / "config" / "Mainboard"
    mainboard.mkdir(parents=True)
    (mainboard / "generic-bigtreetech-manta-m4p.cfg").write_text(
        "[mcu]\nserial: xyz\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "read_example_config", {"filename": "generic-bigtreetech-manta-m4p.cfg"})
    assert "generic-bigtreetech-manta-m4p.cfg" in out
    assert "[mcu]" in out


def test_read_example_config_not_found(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "read_example_config", {"filename": "nope.cfg"})
    assert "not found" in out


# ── search_user_configs / read_user_config ──────────────────────────────


def test_search_user_configs(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "[mcu]\nserial: /dev/serial/by-id/voron\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "voron"})
    assert "User configs matching: voron" in out
    assert "my_printer.cfg" in out


def test_search_user_configs_empty_query(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_user_configs", {"query": ""})
    assert "Please provide a search query" in out


def test_search_user_configs_no_results(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "search_user_configs", {"query": "zzzznomatch"})
    assert "No user configs matching" in out
    assert "list_user_configs" in out  # nudge to browse


def test_search_user_configs_plural_fold(tmp_path):
    # Shared tokenizer: plural query matches singular content term even when
    # the filename carries no hint.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro PRINT_START]\ngcode: M117 printing macro\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "macros"})
    assert "printer.cfg" in out


def test_search_user_configs_alias_synonym(tmp_path):
    # ALIAS_MAP synonym: "bltouch" matches content written as "bl_touch".
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "probe.cfg").write_text(
        "# bl_touch probe setup\n[mcu]\nserial: xyz\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "bltouch"})
    assert "probe.cfg" in out


def test_search_user_configs_section_annotation(tmp_path):
    # A content match inside a section must carry the enclosing section so
    # the model can jump straight to read_user_config with section=.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[extruder]\nheater_pin: PA1\nsensor_pin: PA2\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "heater_pin"})
    assert "printer.cfg [extruder]" in out
    assert "read_user_config" in out


def test_search_user_configs_lists_all_matching_section_headers(tmp_path):
    # Enumeration (2026-09-13 TRIDENT-15/16 finding): a query matching
    # SECTION NAMES must surface EVERY matching header in the file, not
    # just the enclosing section of the first hit. Before this, searching
    # 'neopixel' labeled Hotkey.cfg at [gcode_macro _BUTTON_B5] and the
    # [neopixel hotkey_leds] strip was invisible -> "all my LEDs" edits
    # silently missed it.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "Hotkey.cfg").write_text(
        "[gcode_macro _BUTTON_B5]\ngcode: M117 neopixel ping\n"
        "[neopixel hotkey_leds]\npin: PA7\n"
        "[neopixel hotkey_status]\npin: PA8\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "neopixel"})
    assert "[neopixel hotkey_leds]" in out
    assert "[neopixel hotkey_status]" in out


def test_search_user_configs_occurrence_checklist_across_sections(tmp_path):
    # live report 2026-10-12: "rename every reference to Level_Bed" missed
    # `RESPOND TYPE=error MSG='Level_Bed'`. The tool showed only the first
    # match's enclosing section plus a file-head snippet, so references
    # living in OTHER sections were invisible and the model had no way to
    # verify it swept everything. Search must enumerate every occurrence
    # with section, line number, and line text — the rename checklist.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[include mainsail.cfg]\n"
        "[heater_bed]\n"
        "sensor_type: NTC 100k beta 3950\n"
        "[gcode_macro Level_Bed]\n"
        "gcode:\n"
        "    RESPOND TYPE=error MSG='Level_Bed'\n"
        "    G28\n"
        "[gcode_macro PRINT_START]\n"
        "gcode:\n"
        "    Level_Bed\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "level_bed"})
    # Each content hit: section label, xCOUNT, (LINES), and the line text.
    assert "[gcode_macro Level_Bed] x1 (L6):" in out
    assert "RESPOND TYPE=error MSG='Level_Bed'" in out
    assert "[gcode_macro PRINT_START] x1 (L10): Level_Bed" in out


def test_search_user_configs_occurrences_are_word_bounded(tmp_path):
    # The count doubles as the rename done-check: after renaming to
    # LEVEL_BED1, searching 'level_bed' must NOT count LEVEL_BED1 as a
    # stale reference ('_' is a word char), only genuine bare Level_Bed.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro LEVEL_BED1]\n"
        "gcode:\n"
        "    LEVEL_BED1\n"
        "    Level_Bed\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "level_bed"})
    assert "(L4): Level_Bed" in out
    assert "(L3)" not in out  # LEVEL_BED1 is not a stale level_bed hit
    assert "x1 (" in out


def test_search_user_configs_occurrences_truncate(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    hits = "\n".join(f"    RESPOND TYPE=echo MSG='Level_Bed {i}'" for i in range(15))
    (user_dir / "printer.cfg").write_text(
        f"[gcode_macro Level_Bed]\ngcode:\n{hits}\n", encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "level_bed"})
    assert "x15 (" in out          # total count survives the cap
    assert "not listed" in out     # truncation is explicit, not silent


def test_search_user_configs_all_listed_lines_leave_no_phantom_remainder(tmp_path):
    # Round-6 review (R6-C1): the trailing '... N more occurrence(s) not
    # listed' subtracted LISTED-LINE count from an OCCURRENCE total, so a
    # single line holding 3 hits claimed '2 more not listed' while every
    # matching line WAS on screen — a done-check that can never reach 0.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro Level_Bed]\n"
        "gcode:\n"
        "    RESPOND MSG='Level_Bed Level_Bed Level_Bed'\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "level_bed"})
    assert "references to 'level_bed' in this file: 3" in out
    assert "RESPOND MSG='Level_Bed Level_Bed Level_Bed'" in out
    assert "not listed" not in out  # nothing was withheld


def test_search_user_configs_occurrences_skip_save_config_tail(tmp_path):
    # Round-6 review (R6-C2): the checklist walked into the
    # '#*# <---- SAVE_CONFIG ---->' block, which Klipper rewrites itself
    # and the user may not edit — listing its lines attributed them to
    # the last real section and made the rename done-check unreachable.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[printer]\nmax_velocity: 300\nz_offset: 0\n"
        "#*# <---------------------- SAVE_CONFIG ---------------------->\n"
        "#*# DO NOT EDIT THIS BLOCK OR BELOW.\n"
        "#*#\n"
        "#*# [bed_mesh default]\n"
        "#*# z_offset = 1.35\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "z_offset"})
    assert "[printer] x1 (L3): z_offset: 0" in out
    # The checklist block (from 'references to' to its blank line) must
    # hold no '#*#' rows; the context SNIPPET may still show the banner,
    # that is the reader's view around the match, not a rename target.
    block = out[out.index("references to"):].split("\n\n")[0]
    assert "#*#" not in block
    assert "references to 'z_offset' in this file: 1" in out


def test_search_user_configs_snippet_anchored_to_match(tmp_path):
    # The snippet used to be the first 5 lines of the WHOLE file — in
    # printer.cfg always the [include ...] block, so every search returned
    # the same useless preview. It must show lines around the match.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[include very_unique_include_a.cfg]\n"
        "[include very_unique_include_b.cfg]\n"
        "[mcu]\nserial: /dev/ttyAMA0\n"
        "[virtual_sdcard]\npath: /tmp/gcode\n"
        "[pause_resume]\n"
        "[gcode_macro PRINT_END]\n"
        "gcode:\n"
        "    M117 printing macro done\n",
        encoding="utf-8",
    )
    # Multi-token query: matches via folded term 'macro'; the raw-query
    # occurrence list finds nothing (content has singular), so any 'macro'
    # text in the output must come from the anchored snippet.
    out = _call_tool(server, "search_user_configs", {"query": "macros"})
    assert "printing macro done" in out
    assert "very_unique_include" not in out


def test_search_user_configs_top_of_file(tmp_path):
    # A match in the file preamble (before any [section]) must be labelled
    # "(top of file)" — includes are directives, not sections.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[include moonraker_obico_macros.cfg]\n[mcu]\nserial: xyz\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "moonraker"})
    assert "printer.cfg (top of file)" in out
    assert "printer.cfg [mcu]" not in out  # include line is preamble, not a section


# ── list_user_configs ────────────────────────────────────────────────────


def test_list_user_configs_both_paths(tmp_path):
    server, root = _server(tmp_path)
    (root / "user_configs").mkdir(parents=True)
    (root / "user_configs" / "imported.cfg").write_text(
        "[mcu]\nserial: a\n", encoding="utf-8",
    )
    (root / "system_config").mkdir(parents=True)
    (root / "system_config" / "native.cfg").write_text(
        "[mcu]\nserial: b\n", encoding="utf-8",
    )
    out = _call_tool(server, "list_user_configs", {})
    assert "imported.cfg" in out
    assert "native.cfg" in out
    assert "pi-native" in out
    assert "imported" in out


def test_list_user_configs_empty(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "list_user_configs", {})
    assert "No user config files found" in out


def test_list_user_configs_nested(tmp_path):
    server, root = _server(tmp_path)
    nested = root / "user_configs" / "configs" / "my_extra_configs"
    nested.mkdir(parents=True)
    (nested / "config.cfg").write_text("[mcu]\nserial: a\n", encoding="utf-8")
    out = _call_tool(server, "list_user_configs", {})
    assert "configs/my_extra_configs/config.cfg" in out


def test_read_user_config_nested(tmp_path):
    server, root = _server(tmp_path)
    nested = root / "user_configs" / "configs" / "my_extra_configs"
    nested.mkdir(parents=True)
    (nested / "config.cfg").write_text("[mcu]\nserial: nested\n", encoding="utf-8")
    out = _call_tool(server, "read_user_config", {
        "filename": "configs/my_extra_configs/config.cfg",
    })
    assert "nested" in out


def test_search_user_configs_nested(tmp_path):
    server, root = _server(tmp_path)
    nested = root / "user_configs" / "configs" / "my_extra_configs"
    nested.mkdir(parents=True)
    (nested / "config.cfg").write_text(
        "[mcu]\nserial: /dev/serial/by-id/voron\n", encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"query": "voron"})
    assert "configs/my_extra_configs/config.cfg" in out


def test_read_user_config(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "[mcu]\nserial: xyz\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "read_user_config", {"filename": "my_printer.cfg"})
    assert "my_printer.cfg" in out
    assert "[mcu]" in out


def test_read_user_config_not_found(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "read_user_config", {"filename": "missing.cfg"})
    assert "not found" in out


def test_read_user_config_with_section(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "# Extruder tuning\n"
        "[extruder]\n"
        "pressure_advance: 0.05\n"
        "\n"
        "[heater_bed]\n"
        "heater_pin: PB1\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "section": "extruder",
    })
    assert "partial context" in out
    assert "# Extruder tuning" in out          # banner comment belongs to the section
    assert "[extruder]" in out
    assert "pressure_advance: 0.05" in out
    assert "[heater_bed]" not in out            # other sections excluded
    assert "heater_pin: PB1" not in out


def test_read_user_config_with_section_bracket_and_case(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "[gcode_macro FIX_ME]\n"
        "gcode:\n"
        "    M140 S60\n"
        "\n"
        "[heater_bed]\n"
        "heater_pin: PB1\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "section": "[GCODE_MACRO FIX_ME]",
    })
    assert "[gcode_macro FIX_ME]" in out
    assert "M140 S60" in out
    assert "heater_pin: PB1" not in out


def _write_batch_cfg(root):
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "# Extruder tuning\n"
        "[extruder]\n"
        "pressure_advance: 0.05\n"
        "\n"
        "[heater_bed]\n"
        "heater_pin: PB1\n"
        "\n"
        "[mcu]\n"
        "serial: /dev/serial/by-id/voron\n",
        encoding="utf-8",
    )
    return "my_printer.cfg"


def test_read_user_config_batch_sections_list(tmp_path):
    # Native function-calling style: `sections` arrives as a real JSON list.
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg",
        "sections": ["extruder", "heater_bed"],
    })
    assert "[extruder]" in out
    assert "pressure_advance: 0.05" in out
    assert "[heater_bed]" in out
    assert "heater_pin: PB1" in out
    assert "serial: /dev/serial/by-id/voron" not in out  # [mcu] not requested


def test_read_user_config_batch_sections_text_string(tmp_path):
    # Text-protocol style: `_parse_kwargs` yields a plain string arg; the
    # handler must split it itself.
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg",
        "sections": "extruder, heater_bed",
    })
    assert "[extruder]" in out
    assert "pressure_advance: 0.05" in out
    assert "[heater_bed]" in out
    assert "heater_pin: PB1" in out


def test_read_user_config_batch_sections_json_string(tmp_path):
    # Text-protocol style: a JSON-array-as-string (brackets + quotes must be
    # stripped per token).
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg",
        "sections": '["extruder", "[heater_bed]"]',
    })
    assert "[extruder]" in out
    assert "pressure_advance: 0.05" in out
    assert "[heater_bed]" in out
    assert "heater_pin: PB1" in out


def test_read_user_config_batch_sections_missing_reports(tmp_path):
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg",
        "sections": ["extruder", "[nope]"],
    })
    assert "pressure_advance: 0.05" in out          # valid section still returned
    assert "not found" in out.lower()               # missing section reported
    assert "nope" in out


def test_read_user_config_whole_file_native_bool(tmp_path):
    # Native style: `whole_file` arrives as a real boolean.
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "whole_file": True,
    })
    assert "whole file" in out
    assert "serial: /dev/serial/by-id/voron" in out


def test_read_user_config_whole_file_text_string(tmp_path):
    # Text-protocol style: `_coerce_args` must turn "true"/"false" strings
    # into booleans before the handler decides.
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "whole_file": "true",
    })
    assert "whole file" in out
    assert "serial: /dev/serial/by-id/voron" in out

    out_false = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "whole_file": "false",
    })
    # "false" must NOT be truthy — the default (omit-everything) label is
    # different from the explicit whole-file label.
    assert "whole file" not in out_false


def test_read_user_config_whole_file_truncates_large(tmp_path):
    # Huge whole-file reads are capped with a targeted-read notice (the real
    # Trident printer.cfg is ~20K chars, so the 32K cap never touches it;
    # this guards pathological multi-file dumps).
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    big = user_dir / "huge.cfg"
    big.write_text("[printer]\nkinematics: corexy\n" + ("# filler\n" * 12000), encoding="utf-8")
    assert big.stat().st_size > mcp_server.MAX_USER_CONFIG_READ_CHARS

    out = _call_tool(server, "read_user_config", {"filename": "huge.cfg", "whole_file": True})
    assert "truncated at" in out
    assert "section='...'" in out
    # Content beyond the cap must not leak into context.
    assert "filler" in out  # some content present
    assert len(out) < big.stat().st_size

    out_files = _call_tool(server, "read_user_config", {"files": ["huge.cfg"]})
    assert "truncated at" in out_files


def test_read_user_config_files_list(tmp_path):
    # Native style: `files` arrives as a real JSON list — read several WHOLE
    # files in one call.
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    aux = root / "user_configs" / "aux_fan.cfg"
    aux.write_text("[fan_generic Aux_Fan]\npin: PB9\n", encoding="utf-8")
    out = _call_tool(server, "read_user_config", {
        "files": ["my_printer.cfg", "aux_fan.cfg"],
    })
    assert "whole file" in out
    assert "pressure_advance: 0.05" in out       # printer.cfg content
    assert "[fan_generic Aux_Fan]" in out        # aux_fan.cfg content
    assert "pin: PB9" in out


def test_read_user_config_files_text_string(tmp_path):
    # Text-protocol style: comma/JSON-array string for `files`.
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    aux = root / "user_configs" / "aux_fan.cfg"
    aux.write_text("[fan_generic Aux_Fan]\npin: PB9\n", encoding="utf-8")
    out = _call_tool(server, "read_user_config", {
        "files": '["my_printer.cfg", "aux_fan.cfg"]',
    })
    assert "pressure_advance: 0.05" in out
    assert "pin: PB9" in out


def test_read_user_config_files_missing_reports(tmp_path):
    server, root = _server(tmp_path)
    _write_batch_cfg(root)
    out = _call_tool(server, "read_user_config", {
        "files": ["my_printer.cfg", "ghost.cfg"],
    })
    assert "pressure_advance: 0.05" in out
    assert "not found" in out.lower()
    assert "ghost.cfg" in out


def test_get_config_reference_section_batch_list(tmp_path):
    # Native style: `sections` list fetches several reference sections in one call.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "get_config_reference_section", {
        "sections": ["bed_mesh", "extruder"],
    })
    assert "[bed_mesh]" in out
    assert "horizontal_move_z" in out
    assert "[extruder]" in out
    assert "heater_pin" in out


def test_get_config_reference_section_batch_text_string(tmp_path):
    # Text-protocol style: comma string for `sections`.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "get_config_reference_section", {
        "sections": "bed_mesh, extruder",
    })
    assert "horizontal_move_z" in out
    assert "heater_pin" in out


def test_get_config_reference_section_list_sections(tmp_path):
    # `list_sections: true` returns ONLY the headers (lean index), like
    # read_user_config — so the model can discover what's available before
    # reading one section, without dumping the whole reference.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "get_config_reference_section", {
        "list_sections": True,
    })
    assert "[bed_mesh]" in out
    assert "[extruder]" in out
    assert "content not attached" in out
    assert "horizontal_move_z" not in out       # no section content leaked


def test_get_config_reference_section_list_sections_text_string(tmp_path):
    # Text-protocol style: "true" string coerced by _coerce_args.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "get_config_reference_section", {
        "list_sections": "true",
    })
    assert "[bed_mesh]" in out
    assert "[extruder]" in out


def test_doc_index_list_config_reference_sections(tmp_path):
    index = _index_for(tmp_path)
    _make_doc(tmp_path, "Config_Reference.md", (
        "# Config Reference\n\n"
        "### [bed_mesh]\nmesh_min: 10, 10\n\n"
        "### [extruder]\nheater_pin: PB6\n"
    ))
    index.load()
    assert index.list_config_reference_sections() == ["bed_mesh", "extruder"]


def test_read_user_config_with_section_not_found(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text("[extruder]\npressure_advance: 0.05\n", encoding="utf-8")
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "section": "no_such_section",
    })
    assert 'Section "no_such_section" not found' in out
    assert "read the whole file" in out


def test_read_user_config_list_sections(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "# banner\n"
        "[extruder]\n"
        "pressure_advance: 0.05\n"
        "\n"
        "[gcode_macro FIX_ME]\n"
        "gcode:\n"
        "    M140 S60\n"
        "\n"
        "[extruder]\n"
        "nozzle_diameter: 0.4\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "read_user_config", {
        "filename": "my_printer.cfg", "list_sections": True,
    })
    assert "section index" in out
    assert "file content not attached" in out
    assert "[extruder]" in out
    assert "[gcode_macro FIX_ME]" in out
    # Deduplicated: the second [extruder] does not repeat.
    assert out.count("[extruder]") == 1
    # No content is included.
    assert "pressure_advance" not in out
    assert "M140 S60" not in out


def test_read_user_config_list_sections_none(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "plain.cfg").write_text("no sections here\n", encoding="utf-8")
    out = _call_tool(server, "read_user_config", {
        "filename": "plain.cfg", "list_sections": True,
    })
    assert "No sections detected" in out


# ── list_user_config_sections ───────────────────────────────────────────


def test_list_user_config_sections(tmp_path):
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "my_printer.cfg").write_text(
        "# banner\n"
        "[extruder]\n"
        "pressure_advance: 0.05\n"
        "\n"
        "[gcode_macro FIX_ME]\n"
        "gcode:\n"
        "    M140 S60\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "list_user_config_sections", {"filename": "my_printer.cfg"})
    assert "section index" in out
    assert "file content not attached" in out
    assert "[extruder]" in out
    assert "[gcode_macro FIX_ME]" in out
    # Lean: headers only, no param values.
    assert "pressure_advance" not in out
    assert "M140 S60" not in out


def test_list_user_config_sections_missing_file(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "list_user_config_sections", {"filename": "nope.cfg"})
    assert "not found" in out


def test_list_user_config_sections_no_filename(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "list_user_config_sections", {})
    assert "filename" in out


def test_list_config_reference_sections(tmp_path):
    # The full manifest of Klipper-supported sections must be available as a
    # lean list so the model can discover the exact section name before
    # reading it — the ADD/SETUP discovery path.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "list_config_reference_sections", {})
    assert "Config Reference sections" in out
    assert "[bed_mesh]" in out
    assert "[extruder]" in out
    # Lean: headers only, no param content.
    assert "horizontal_move_z" not in out
    assert "heater_pin" not in out


def test_search_config_reference_anchors_correct_section(tmp_path):
    # Regression: a query token must anchor at ALPHANUMERIC word boundaries —
    # "g2" must NOT match inside "G28" in an unrelated [stepper] section, and
    # the result must anchor in the section that actually contains G2/G3.
    server, _ = _server(tmp_path)
    _make_doc(tmp_path / "docs", "Config_Reference.md", (
        "# Config Reference\n\n"
        "### [stepper]\n"
        "home: issue a G28 command to home.\n"
        "\n"
        "### [gcode_arcs]\n"
        "Support for gcode arc (G2/G3) commands.\n"
    ))
    server.index.load()
    out = _call_tool(server, "search_klipper_docs", {"query": "G2 G3 arcs", "limit": 3})
    assert "Config_Reference.md [gcode_arcs]" in out
    assert "Config_Reference.md [stepper]" not in out


# ── detect_board ────────────────────────────────────────────────────────


def test_detect_board(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "detect_board", {
        "config_text": "[mcu]\nserial: /dev/serial/by-id/usb-klipper\n",
    })
    assert "Board Detection Results" in out


def test_detect_board_empty(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "detect_board", {"config_text": ""})
    assert "Please provide config text" in out


# ── calculate_rotation_distance ─────────────────────────────────────────


def test_rotation_distance_leadscrew(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "calculate_rotation_distance", {"method": "leadscrew", "pitch": 2, "starts": 1})
    assert "rotation_distance: 2.0" in out
    assert "Formula" in out


def test_rotation_distance_belt(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "calculate_rotation_distance", {"method": "belt", "pulley_teeth": 20, "belt_pitch": 2})
    assert "rotation_distance: 40.0" in out


def test_rotation_distance_from_steps_per_mm(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "calculate_rotation_distance", {
        "method": "from_steps_per_mm", "steps_per_mm": 80, "microsteps": 16,
    })
    assert "rotation_distance: 40.0" in out


def test_rotation_distance_missing_method(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "calculate_rotation_distance", {})
    assert "Please specify a calculation method" in out


def test_rotation_distance_unknown_method(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "calculate_rotation_distance", {"method": "magic"})
    assert "Unknown method" in out


def test_rotation_distance_invalid_pitch(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "calculate_rotation_distance", {"method": "leadscrew", "pitch": 0})
    assert "valid leadscrew pitch" in out


# ── generate_macro_template ─────────────────────────────────────────────


def test_generate_macro_template_print_start(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "generate_macro_template", {"macro_name": "PRINT_START"})
    assert "## PRINT_START" in out
    assert "[gcode_macro PRINT_START]" in out


def test_generate_macro_template_print_start_with_bed_mesh(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "generate_macro_template", {
        "macro_name": "PRINT_START", "include_bed_mesh": True,
    })
    assert "BED_MESH_CALIBRATE" in out


def test_generate_macro_template_unknown(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "generate_macro_template", {"macro_name": "FOO"})
    assert "Unknown macro" in out


def test_generate_macro_template_pause_custom_values(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "generate_macro_template", {
        "macro_name": "PAUSE", "park_x": 10, "park_y": 20, "park_z": 5, "retract_distance": 3,
    })
    assert "## PAUSE" in out
    assert "default(10)" in out
    assert "default(20)" in out
    assert "default(5.0)" in out
    assert "default(3.0)" in out


# ── validate_macro ──────────────────────────────────────────────────────


def test_validate_macro_clean(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "description: A safe test macro\n"
        "gcode:\n"
        "    G28\n"
        "    G90\n"
    )})
    assert "No issues found" in out


def test_validate_macro_missing_header(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": "G28\n"})
    assert "Missing or invalid [gcode_macro" in out
    assert "issue(s) found" in out


def test_validate_macro_variable_lines_before_gcode(tmp_path):
    # The canonical toggle pattern puts variable_* lines between
    # description: and gcode:. The old gcode-key scan gave up at the
    # first non-description line, so this standard shape fired a bogus
    # "missing the 'gcode:' key" warning — MACRO-12 trace showed the
    # model loop-validating the same macro 4x chasing that phantom.
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TOGGLE_LEDS]\n"
        "description: toggle the chamber leds\n"
        "variable_leds_on: 0\n"
        "variable_last_red: 1\n"
        "gcode:\n"
        "    {% if printer['gcode_macro TOGGLE_LEDS'].leds_on %}\n"
        "        SET_LED LED=Chamber_LEDs RED=0 GREEN=0 BLUE=0\n"
        "    {% endif %}\n"
    )})
    assert "missing the 'gcode:' key" not in out


def test_validate_macro_gcode_really_missing_still_warns(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro NO_BODY]\n"
        "description: nothing to run\n"
        "variable_x: 1\n"
    )})
    assert "missing the 'gcode:' key" in out


def test_validate_macro_indented_gcode_still_warns(tmp_path):
    # Klipper section keys sit at column 0; an indented "gcode:" is not
    # a key, so the warning must still fire (the fix must not just
    # substring-search the whole text).
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro BAD_INDENT]\n"
        "description: wrong\n"
        "    gcode:\n"
        "        G28\n"
    )})
    assert "missing the 'gcode:' key" in out


def test_validate_macro_unbalanced_jinja(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "gcode:\n"
        "    {% if printer.bed_mesh %}\n"
        "    G28\n"
    )})
    # W1: verdict unchanged (error), wording now comes from the real Jinja
    # compiler instead of the old substring count.
    assert "Jinja syntax error" in out


def test_validate_macro_commented_jinja_not_counted(tmp_path):
    """A '#' comment containing '{% if %}' must not report an imbalance.

    The old substring counting scanned raw lines including comments and
    false-fired here; Klipper strips '#' before templating, so the real
    compiler sees clean Jinja.
    """
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "description: ok\n"
        "gcode:\n"
        "    # {% if printer.x %}\n"
        "    G28\n"
        "    G90\n"
    )})
    assert "Unbalanced" not in out
    assert "Jinja syntax error" not in out


def test_validate_macro_dashed_block_missing_endif(tmp_path):
    """'{%- if -%}' (dashed) with no '{% endif %}' is a real syntax error.

    The old check only matched '{% if '/'{%if ' literals and missed the
    dashed whitespace-control form entirely.
    """
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "gcode:\n"
        "    {%- if printer.x -%}\n"
        "    G28\n"
    )})
    assert "Jinja syntax error" in out
    assert "issue(s) found" in out


def test_validate_macro_stray_endraw(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "gcode:\n"
        "    {% endraw %}\n"
        "    G28\n"
    )})
    assert "endraw" in out
    assert "Jinja syntax error" in out


def test_validate_macro_reports_body_line_number(tmp_path):
    """The compiler's body-relative line rides in the finding."""
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "gcode:\n"
        "    G28\n"
        "    {% endif %}\n"
    )})
    assert "Jinja syntax error" in out
    assert "line 2" in out


@pytest.mark.parametrize("body,expect_error", [
    ("    G28\n    G90\n", False),
    ("    {% if printer.x %}\n    G28\n", True),
    ("    {%- if printer.x -%}\n    G28\n", True),
    ("    # {% if printer.x %}\n    G28\n", False),
    ("    {% for i in [1,2] %}\n    M117 hi\n", True),
    ("    {% raw %}\n    literal {brace}\n", True),
])
def test_validate_macro_parity_with_project_validator(tmp_path, body, expect_error):
    """validate_macro must reach the SAME Jinja verdict as the project
    validator (which gates save) — one engine, tool never weaker than gate."""
    from parser.config_parser import parse_config
    from parser.validator import validate_config

    server, _ = _server(tmp_path)
    macro_text = "[gcode_macro TEST]\ndescription: parity\n"
    tool_out = _call_tool(server, "validate_macro", {
        "macro_text": macro_text + "gcode:\n" + body})
    tool_bad = "Jinja syntax error" in tool_out

    cfg = parse_config(macro_text + "gcode:\n" + body)
    result = validate_config(cfg)
    proj_bad = any("Jinja template error" in e.message for e in result.errors)

    assert tool_bad is expect_error
    assert proj_bad is expect_error


# ── validate_macro: registry required-param presence ──


def test_validate_macro_flags_missing_required_param(tmp_path):
    """SET_LED without LED= is a runtime error in Klipper; the registry
    (schema v2) knows LED is required, so the tool must flag it with line."""
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "description: led ramp\n"
        "gcode:\n"
        "    G28\n"
        "    SET_LED RED=1 GREEN=1 BLUE=1\n"
    )})
    assert "missing required parameter" in out
    assert "LED" in out
    assert "Line 2" in out


def test_validate_macro_required_param_from_jinja_ok(tmp_path):
    """LED={led_name} keeps the literal 'LED=' after span stripping — the
    Jinja-supplied value must not be flagged."""
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "description: led\n"
        "gcode:\n"
        "    SET_LED LED={led_name} RED=1\n"
    )})
    assert "missing required parameter" not in out


def test_validate_macro_presence_check_optional_and_unknown(tmp_path):
    """Fully-specified registry commands, optional params omitted, and
    unknown/custom commands must all stay silent."""
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "description: fine\n"
        "gcode:\n"
        "    SET_GCODE_VARIABLE MACRO=OTHER VARIABLE=v VALUE=1\n"
        "    MY_CUSTOM_MACRO_NOARGS\n"
        "    M104 S200\n"
    )})
    assert "missing required parameter" not in out


def test_validate_macro_presence_check_gcode_variables(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "description: var\n"
        "gcode:\n"
        "    SET_GCODE_VARIABLE MACRO=OTHER VALUE=1\n"
    )})
    assert "missing required parameter" in out
    assert "VARIABLE" in out


def test_validate_macro_save_restore_state(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "gcode:\n"
        "    SAVE_GCODE_STATE NAME=X\n"
        "    G1 X10 Y10 F3000\n"
    )})
    assert "SAVE_GCODE_STATE" in out


def test_validate_macro_bed_bounds_warning(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": (
        "[gcode_macro TEST]\n"
        "gcode:\n"
        "    G90\n"
        "    G1 X500 Y500 F3000\n"
    ), "bed_x": 300, "bed_y": 300})
    assert "exceeds bed bounds" in out


def test_validate_macro_empty(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "validate_macro", {"macro_text": ""})
    assert "Please provide macro text" in out


# ── JSON-RPC protocol ───────────────────────────────────────────────────


def test_initialize_handshake(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({
        "jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {},
    })
    assert response["result"]["protocolVersion"] == mcp_server.MCP_PROTOCOL_VERSION
    assert response["result"]["serverInfo"]["name"] == mcp_server.SERVER_NAME


def test_notification_returns_none(tmp_path):
    server, _ = _server(tmp_path)
    assert server.handle_jsonrpc({
        "jsonrpc": "2.0", "method": "notifications/initialized", "params": {},
    }) is None


def test_tools_list(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}})
    names = {t["name"] for t in response["result"]["tools"]}
    assert "search_klipper_docs" in names
    assert "validate_klipper_config" in names
    assert "generate_macro_template" in names
    assert "list_user_configs" in names
    assert "list_config_reference_sections" in names
    assert "list_user_config_sections" in names
    assert "simulate_macro" in names  # W4R.3 on-demand simulation
    assert len(names) == 21  # +4 live-context tools (2026-09): validate_config_project,
    # list_connected_devices, get_section_schema (re-added with typed output —
    # the old prose-duplicate version was removed), get_klippy_status;
    # +1 simulate_macro (2026-11 W4R.3)


def test_tools_call_unknown_tool(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({
        "jsonrpc": "2.0", "id": 1, "method": "tools/call",
        "params": {"name": "not_a_tool", "arguments": {}},
    })
    assert response["result"]["isError"] is True
    assert "Unknown tool" in response["result"]["content"][0]["text"]


def test_resources_list(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "resources/list", "params": {}})
    assert response["result"]["resources"]
    assert response["result"]["resources"][0]["uri"].startswith("kwc://docs/")


def test_resources_read(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({
        "jsonrpc": "2.0", "id": 1, "method": "resources/read",
        "params": {"uri": "kwc://docs/Bed_Mesh"},
    })
    assert response["result"]["contents"][0]["uri"] == "kwc://docs/Bed_Mesh"
    assert "horizontal_move_z" in response["result"]["contents"][0]["text"]


def test_ping(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "ping", "params": {}})
    assert response["result"] == {}


def test_unknown_method_returns_error(tmp_path):
    server, _ = _server(tmp_path)
    response = server.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "bogus", "params": {}})
    assert "error" in response
    assert response["error"]["code"] == -32601


# ── Argument coercion ───────────────────────────────────────────────────


def test_coerce_args_types(tmp_path):
    server, _ = _server(tmp_path)
    coerced = server._coerce_args({
        "pitch": "2.5",
        "starts": "4",
        "include_bed_mesh": "true",
        "keep": "plain text",
    })
    assert coerced == {
        "pitch": 2.5,
        "starts": 4,
        "include_bed_mesh": True,
        "keep": "plain text",
    }


def test_coerce_args_leaves_real_types(tmp_path):
    server, _ = _server(tmp_path)
    coerced = server._coerce_args({"pitch": 2.5, "starts": 4, "flag": True})
    assert coerced == {"pitch": 2.5, "starts": 4, "flag": True}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("bed_mesh, input_shaper", ["bed_mesh", "input_shaper"]),
        ("bed_mesh\ninput_shaper", ["bed_mesh", "input_shaper"]),
        ("['bed_mesh', 'input_shaper']", ["bed_mesh", "input_shaper"]),
        ('["bed_mesh","input_shaper"]', ["bed_mesh", "input_shaper"]),
        ("  bed_mesh ,, input_shaper \n", ["bed_mesh", "input_shaper"]),
        (["bed_mesh", " input_shaper "], ["bed_mesh", "input_shaper"]),
        (["", "  ", "bed_mesh"], ["bed_mesh"]),
        ((42, "bed_mesh"), ["42", "bed_mesh"]),
        ([], []),
    ],
)
def test_coerce_name_list_shapes(tmp_path, raw, expected):
    # Parity pin for the batch name-list normaliser shared by the MCP
    # handlers' `sections`/`files`/`filenames` args.
    server, _ = _server(tmp_path)
    assert server._coerce_name_list(raw) == expected


# ── Klipper doc-source resolution (klipper_paths) ───────────────────────


def test_find_klipper_install_env_override_wins(tmp_path, monkeypatch):
    # KWC_KLIPPER_DIR always wins, even without the native-deployment marker.
    import klipper_paths

    fake = tmp_path / "klipper"
    (fake / "docs").mkdir(parents=True)
    monkeypatch.setenv("KWC_KLIPPER_DIR", str(fake))
    monkeypatch.setattr(klipper_paths, "DEPLOYMENT_CONFIG_PATH", tmp_path / "no-marker")
    assert klipper_paths.find_klipper_install() == fake


def test_find_klipper_install_requires_native_deployment(tmp_path, monkeypatch):
    # No env override: a ~/klipper checkout must NOT be picked up on a dev
    # box (no native deployment marker) — bundled docs stay the source.
    # The platform half of this gate is now a startup assertion, so the
    # marker directory is the only thing under test.
    import klipper_paths

    fake = tmp_path / "klipper"
    (fake / "docs").mkdir(parents=True)
    monkeypatch.delenv("KWC_KLIPPER_DIR", raising=False)
    monkeypatch.setattr(klipper_paths, "DEPLOYMENT_CONFIG_PATH", tmp_path / "no-marker")
    monkeypatch.setattr(klipper_paths, "_COMMON_KLIPPER_PATHS", (fake,))
    assert klipper_paths.find_klipper_install() is None


def test_find_klipper_install_uses_install_when_deployed(tmp_path, monkeypatch):
    # Native deployment marker present + klipper at a common path -> used.
    import klipper_paths

    fake = tmp_path / "klipper"
    (fake / "docs").mkdir(parents=True)
    marker = tmp_path / ".klipper" / "config"
    marker.mkdir(parents=True)
    monkeypatch.delenv("KWC_KLIPPER_DIR", raising=False)
    monkeypatch.setattr(klipper_paths, "DEPLOYMENT_CONFIG_PATH", marker)
    monkeypatch.setattr(klipper_paths, "_COMMON_KLIPPER_PATHS", (fake,))
    assert klipper_paths.find_klipper_install() == fake


def test_doc_index_load_dir_merges(tmp_path):
    # KWC custom docs load alongside the official docset via load_dir().
    _make_doc(tmp_path, "a.md", "# A\n\ncontent a")
    index = _index_for(tmp_path)
    assert index.get_doc_count() == 1
    other = tmp_path / "custom"
    other.mkdir()
    (other / "b.md").write_text("# B\n\ncontent b", encoding="utf-8")
    index.load_dir(other)
    assert index.get_doc_count() == 2
    assert index.list_docs()[0]["filename"] == "a.md"


def test_get_index_includes_kwc_custom_docs():
    # Production index: official docset + KWC-authored docs always present.
    import mcp_server

    idx = mcp_server.get_index()
    names = {d["filename"] for d in idx.list_docs()}
    assert "Klipper_GCode_Macro_AI_Summary.md" in names
    assert "Klipper_Docs_AI_Summary.md" in names
    assert "klippain_shaketune.md" in names


def test_list_klipper_docs_notes_source(tmp_path):
    server, _ = _server(tmp_path)
    out = _call_tool(server, "list_klipper_docs", {})
    assert "Source:" in out



# ── Step 3 (2026-10-16): keywords=[...] multi-keyword sweep ───────────
def test_search_user_configs_keywords_array_per_name_counts(tmp_path):
    # BULK family: 'rename Level_Bed and old_probe_home everywhere' must
    # give a PER-NAME checklist in ONE call — one merged total hides
    # which rename is still open.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro Level_Bed]\n"
        "gcode:\n"
        "    RESPOND TYPE=error MSG='Level_Bed'\n"
        "[gcode_macro old_probe_home]\n"
        "gcode:\n"
        "    RESPOND TYPE=echo MSG='old_probe_home'\n"
        "[gcode_macro PRINT_START]\n"
        "gcode:\n"
        "    Level_Bed\n"
        "    old_probe_home\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs",
                     {"keywords": ["Level_Bed", "old_probe_home"]})
    # Section-header lines never count as references (the header
    # enumeration covers them) — x2 each = the two body occurrences.
    assert "'level_bed' x2" in out
    assert "'old_probe_home' x2" in out
    # both occurrences of both names are listed with sections/lines
    assert "RESPOND TYPE=error MSG='Level_Bed'" in out
    assert "old_probe_home" in out


def test_search_user_configs_keywords_stringified_recovery(tmp_path):
    # Text-protocol emission: the array arrives as a JSON string (same
    # recovery family as the edit batch envelope).
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro Level_Bed]\ngcode:\n    Level_Bed\n"
        "[idle_timeout]\ngcode:\n    old_probe_home\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs",
                     {"keywords": '["level_bed", "old_probe_home"]'})
    assert "'level_bed' x1" in out
    assert "'old_probe_home' x1" in out


def test_search_user_configs_keywords_word_boundary_no_false_positive(tmp_path):
    # level_bed_extra is NOT an occurrence of level_bed ('_' is a word
    # char), even in keywords mode — the done-check stays exact.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro level_bed_extra]\n"
        "gcode:\n"
        "    Level_Bed\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"keywords": ["level_bed"]})
    assert "references to 'level_bed' in this file: 1" in out
    assert "(L3): Level_Bed" in out


def test_search_user_configs_keywords_case_insensitive(tmp_path):
    # Cliff's rule: names match case-insensitively onto the real
    # spelling — QUERY casing never hides a differently-cased occurrence.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro LEVEL_BED]\ngcode:\n    LEVEL_BED\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"keywords": ["level_bed"]})
    assert "references to 'level_bed' in this file: 1" in out
    out2 = _call_tool(server, "search_user_configs", {"query": "Level_Bed"})
    # The handler lowercases the query label; matching itself is
    # case-insensitive either way (the occurrence above proves it).
    assert "references to 'level_bed' in this file: 1" in out2


def test_search_user_configs_single_keyword_uses_singular_label(tmp_path):
    # One keyword reads like a plain query (no per-name clutter);
    # the multi-name label only appears for 2+ keywords.
    server, root = _server(tmp_path)
    user_dir = root / "user_configs"
    user_dir.mkdir(parents=True)
    (user_dir / "printer.cfg").write_text(
        "[gcode_macro Level_Bed]\ngcode:\n    Level_Bed\n",
        encoding="utf-8",
    )
    out = _call_tool(server, "search_user_configs", {"keywords": ["level_bed"]})
    assert "references to 'level_bed' in this file: 1" in out
    assert "references in this file —" not in out


def test_search_user_configs_empty_keywords_kickback(tmp_path):
    server, _root = _server(tmp_path)
    out = _call_tool(server, "search_user_configs", {"keywords": []})
    assert "keywords" in out  # actionable kickback names the shape


def test_search_user_configs_descriptions_advertise_checklist_and_keywords():
    # Both description surfaces (plan Step 3 / ref item 3): the native
    # MCP tool schema AND the chat-layer snippet must advertise the
    # REFERENCES checklist and keywords=[...] — models only use what the
    # surface they see names.
    from mcp_server import McpServer
    server = McpServer.__new__(McpServer)
    native = {t["name"]: t for t in server._list_tools()}
    desc = native["search_user_configs"]["description"]
    assert "REFERENCES" in desc and "keywords=" in desc
    assert "keywords" in native["search_user_configs"]["inputSchema"]["properties"]
    from api.ai_routes import _MCP_TOOL_SNIPPETS
    snip = _MCP_TOOL_SNIPPETS["search_user_configs"]
    assert "REFERENCES" in snip and "keywords=" in snip


# ── description: check must be section-bounded (found 2026-11-15) ──────────
# The check used to scan absolute lines 1..9 of the whole text, so any
# section ABOVE the macro pushed a real `description:` out of the window and
# reported the macro as missing one. [neopixel] is the trigger seen in the
# wild: it is what a real printer.cfg has above a chamber-light macro.

_PROBE_DESC_MACRO = ("[gcode_macro CHAMBER_ON]\n"
                     "description: turn the chamber lights full white\n"
                     "gcode:\n"
                     "    SET_LED LED=Chamber_LEDs RED=1 GREEN=1 BLUE=1\n")


def _desc_suggestion(out: str) -> bool:
    return "missing a 'description:'" in out


def test_facade_description_not_missing_when_hardware_precedes_the_macro():
    cfg = ("[printer]\nkinematics: cartesian\n"
           "\n[neopixel Chamber_LEDs]\npin: PB1\nchain_count: 30\n\n"
           + _PROBE_DESC_MACRO)
    assert not _desc_suggestion(McpServer()._handle_validate_macro(
        {"macro_text": cfg}))


def test_facade_description_still_missing_when_truly_absent():
    cfg = ("[printer]\nkinematics: cartesian\n\n"
           "[neopixel Chamber_LEDs]\npin: PB1\nchain_count: 30\n\n"
           "[gcode_macro CHAMBER_ON]\ngcode:\n"
           "    SET_LED LED=Chamber_LEDs RED=1 GREEN=1 BLUE=1\n")
    assert _desc_suggestion(McpServer()._handle_validate_macro(
        {"macro_text": cfg}))


def test_facade_indented_description_is_body_text_not_a_key():
    # A `description:` indented under gcode: is macro BODY (it becomes a
    # gcode line), not the section key — the old strip()-based scan
    # accepted it and suppressed a true finding.
    cfg = "[gcode_macro CHAMBER_ON]\ngcode:\n    description: not a key\n"
    assert _desc_suggestion(McpServer()._handle_validate_macro(
        {"macro_text": cfg}))


def test_facade_description_from_the_NEXT_macro_does_not_count():
    # Section-bounded also means the next macro's description cannot
    # satisfy this one's check.
    cfg = ("[gcode_macro A_MACRO]\ngcode:\n    M117 hi\n"
           "\n[gcode_macro B_MACRO]\ndescription: has one\n"
           "gcode:\n    M117 hi\n")
    out = McpServer()._handle_validate_macro({"macro_text": cfg})
    assert "Macro 'A_MACRO' is missing a 'description:'" in out


# ── W3: validate_macro runtime_error traceback ─────────────────────────────

_W3_TRACE_MACRO = (
    "[gcode_macro BLINK]\n"
    "description: blink\n"
    "gcode:\n"
    '    SET_LED LED=c RED={params.RED|default("")}\n'
)


def test_facade_validate_macro_runtime_error_attaches_provenance():
    out = McpServer()._handle_validate_macro({
        "macro_text": _W3_TRACE_MACRO,
        "runtime_error": ("Transitioning to shutdown:\n"
                          "Error on 'SET_LED LED=c RED=': unable to parse"),
    })
    assert "Runtime error traceback" in out
    assert "body line 1" in out
    assert "params.RED" in out  # quotes the SOURCE line, not the frame


def test_facade_validate_macro_runtime_error_no_match_says_so():
    out = McpServer()._handle_validate_macro({
        "macro_text": _W3_TRACE_MACRO,
        "runtime_error": "Error on 'G0 X999 F600': unable to parse X",
    })
    assert "Runtime error traceback" in out
    assert "No line of this macro renders" in out


def test_facade_validate_macro_without_runtime_error_unchanged():
    with_arg = McpServer()._handle_validate_macro({"macro_text": _W3_TRACE_MACRO})
    assert "Runtime error traceback" not in with_arg

# ── mcp_server.py coverage: validate, examples, project tools ──────


def test_validate_handler_full_parser_sections_and_includes():
    out = McpServer()._handle_validate({
        "config_text": "[include extras.cfg]\n\n[printer]\nkinematics: cartesian\n\n[stepper_x]\nstep_pin: PA0\n",
        "filename": "custom.cfg",
    })
    assert out.startswith("Validation result for: custom.cfg")
    assert "## Sections (3)" in out
    assert "- include extras.cfg = include (0 parameters)" in out
    assert "- printer (1 parameters)" in out
    assert "- stepper_x (1 parameters)" in out
    assert "Includes: extras.cfg" in out


def test_validate_handler_formats_errors_and_warnings(monkeypatch):
    class Err:
        severity = "error"
        section = "main"
        param = "x"
        message = "bad value"

    class Warn:
        severity = "warning"
        section = ""
        param = ""
        message = "just a warning"

    class Result:
        errors = [Err(), Warn()]

    import parser.validator as validator
    monkeypatch.setattr(validator, "validate_config", lambda parsed, gcode_registry=True: Result())

    out = McpServer()._handle_validate({"config_text": "[main]\nx: 1\n"})
    assert "## Errors (1)" in out
    assert "- [main] x: bad value" in out
    assert "## Warnings (1)" in out
    assert "- []: just a warning" in out


def test_validate_handler_clean_result_without_sections(monkeypatch):
    class Result:
        errors = []

    import parser.validator as validator
    monkeypatch.setattr(validator, "validate_config", lambda parsed, gcode_registry=True: Result())

    out = McpServer()._handle_validate({"config_text": "# only a comment\n"})
    assert "✅ Config is valid" in out
    assert "## Sections" not in out


def test_validate_handler_import_error_falls_back_to_basic_parse(monkeypatch):
    monkeypatch.setitem(sys.modules, "parser.config_parser", None)
    out = McpServer()._handle_validate({
        "config_text": "[main]\nx: 1\n# c\n\n[other]\ny = 2\n[include foo.cfg]\n",
        "filename": "fallback.cfg",
    })
    assert out.startswith("Basic analysis for: fallback.cfg")
    assert "[main], [other], [include foo.cfg]" in out


def test_basic_parse_reports_preamble_errors_and_empty_config():
    out = McpServer()._basic_parse("stray content\n[main]\nx: 1\n", "a.cfg")
    assert "Sections found: [main]" in out
    assert "Notes (1):" in out
    assert "Line 1: content before any section header: stray content" in out

    empty = McpServer()._basic_parse("# only comments\n\n", "b.cfg")
    assert "No recognizable Klipper sections found." in empty


def test_read_example_config_lookup_branches(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    base = tmp_path / "config"

    assert "Please provide a config filename." in server._handle_read_example_config({})

    monkeypatch.setattr(mcp_server, "CONFIG_EXAMPLES_DIR", tmp_path / "missing")
    assert "Example config directory not found." in server._handle_read_example_config({"filename": "x"})
    monkeypatch.setattr(mcp_server, "CONFIG_EXAMPLES_DIR", base)

    # Root-level file is skipped (not a category dir); real cfg lives in a category.
    (base / "stray.cfg").write_text("[stray]\n", encoding="utf-8")
    cat = base / "kits"
    cat.mkdir()
    (cat / "printer-mini-v1.cfg").write_text("[main]\nx: 1\n", encoding="utf-8")
    (cat / "printer-mini-v2.cfg").write_text("[main]\nx: 2\n", encoding="utf-8")

    # Exact filename match is case-insensitive.
    exact = server._handle_read_example_config({"filename": "PRINTER-MINI-V1.CFG"})
    assert exact.startswith("# printer-mini-v1.cfg  (kits)")
    assert "[main]" in exact

    # Partial token match with multiple candidates -> disambiguation list.
    multi = server._handle_read_example_config({"filename": "mini printer"})
    assert 'Multiple configs match "mini printer":' in multi
    assert "- printer-mini-v1.cfg  [kits]" in multi
    assert "- printer-mini-v2.cfg  [kits]" in multi

    # Partial-match tokens are checked against the filename stem only.
    assert 'Config file "kits v2" not found.' in server._handle_read_example_config(
        {"filename": "kits v2"},
    )
    boards = base / "boards"
    boards.mkdir()
    (boards / "octopus-v3.cfg").write_text("[board]\n", encoding="utf-8")
    assert "[board]" in server._handle_read_example_config({"filename": "octopus v3"})

    assert 'Config file "nothing-like-it" not found.' in server._handle_read_example_config(
        {"filename": "nothing-like-it"},
    )


def test_read_example_config_read_error(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    cat = tmp_path / "config" / "boards"
    cat.mkdir(parents=True)
    target = cat / "broken.cfg"
    target.write_text("[main]\n", encoding="utf-8")
    real_read_text = Path.read_text

    def fake_read_text(self, *args, **kwargs):
        if self.name == "broken.cfg":
            raise OSError("permission denied")
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fake_read_text)
    out = server._handle_read_example_config({"filename": "broken.cfg"})
    assert out == "Error reading broken.cfg: permission denied"


def test_find_macro_owner_prefers_local_and_skips_backups(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    local = tmp_path / "user_configs"
    local.mkdir(exist_ok=True)
    system = tmp_path / "system_config"
    system.mkdir(exist_ok=True)

    # Backup copy is ignored; a macro-less file is skipped; the real file wins.
    (local / "printer-20260101_120000.cfg").write_text("[gcode_macro WANTED]\ngcode:\n  G28\n", encoding="utf-8")
    (local / "plain.cfg").write_text("[printer]\n", encoding="utf-8")
    (local / "macros.cfg").write_text(
        "[gcode_macro WANTED]\ndescription: d\ngcode:\n  G28\n", encoding="utf-8",
    )
    assert server._find_macro_owner("wanted") == local / "macros.cfg"

    # Not in local -> falls through to the system config dir.
    (system / "sys.cfg").write_text("[gcode_macro SYS]\ngcode:\n  M106 S0\n", encoding="utf-8")
    assert server._find_macro_owner("sys") == system / "sys.cfg"
    assert server._find_macro_owner("nope") is None


def test_validate_config_project_missing_dir_and_no_files(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    out = server._handle_validate_config_project({})
    assert "No config directory found" in out

    sysdir = tmp_path / "system_config"
    sysdir.mkdir(exist_ok=True)
    assert server._handle_validate_config_project({}) == "No config files found to validate."


def test_validate_config_project_findings_and_filenames(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    sysdir = tmp_path / "system_config"
    sysdir.mkdir(exist_ok=True)
    (sysdir / "printer.cfg").write_text("[main]\nx: 1\n", encoding="utf-8")
    (sysdir / "clean.cfg").write_text("[other]\ny: 2\n", encoding="utf-8")

    class Result:
        def __init__(self, findings):
            self._findings = findings

        def to_dict(self):
            return {"errors": self._findings}

    import parser.validator as validator
    monkeypatch.setattr(validator, "validate_project_configs", lambda configs, gcode_registry=True: {
        "printer.cfg": Result([
            {"severity": "error", "section": "main", "param": "x", "line_number": 2, "message": "bad x"},
            {"severity": "warning", "section": "main", "message": "warn"},
            {"severity": "info", "section": "", "message": "info note"},
        ]),
        "clean.cfg": Result([]),
    })

    out = server._handle_validate_config_project({"filenames": "[printer.cfg], clean.cfg"})
    assert "## clean.cfg" in out
    assert "✅ No active errors, warnings, or info findings." in out
    assert "## printer.cfg" in out
    assert "### Errors (1)" in out
    assert "- [main] x (line 2): bad x" in out
    assert "### Warnings (1)" in out
    assert "- [main]: warn" in out
    assert "### Info (1)" in out
    assert "- []: info note" in out
    assert "Project summary: 2 file(s) validated, 1 with errors, 1 with warnings." in out


def test_validate_config_project_empty_and_skipped(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    sysdir = tmp_path / "system_config"
    sysdir.mkdir(exist_ok=True)
    (sysdir / "printer.cfg").write_text("[main]\nx: 1\n", encoding="utf-8")

    import services.native_services as ns
    monkeypatch.setattr(ns, "load_native_project", lambda base, seed: ({}, {}, []))
    assert "None of the requested files exist" in server._handle_validate_config_project({})

    monkeypatch.setattr(
        ns, "load_native_project",
        lambda base, seed: ({"printer.cfg": object()}, {}, ["bad*glob.cfg"]),
    )
    import parser.validator as validator
    monkeypatch.setattr(validator, "validate_project_configs", lambda configs, gcode_registry=True: {
        "printer.cfg": type("R", (), {"to_dict": lambda self: {"errors": []}})(),
    })
    out = server._handle_validate_config_project({"filenames": ["printer.cfg"]})
    assert "Include specs skipped (glob/escaping/missing on disk): bad*glob.cfg" in out


def test_validate_config_project_invalid_filename(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    sysdir = tmp_path / "system_config"
    sysdir.mkdir(exist_ok=True)
    (sysdir / "printer.cfg").write_text("[main]\n", encoding="utf-8")
    out = server._handle_validate_config_project({"filenames": ["../escape.cfg"]})
    assert "Invalid config filename" in out


def test_list_connected_devices_empty_and_populated(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    import services.native_services as ns

    monkeypatch.setattr(ns, "get_all_devices", lambda: {"usb_serial": [], "can": [], "uart": []})
    out = server._handle_list_connected_devices({})
    assert "## USB serial (0)" in out
    assert "## UART (0)" in out
    assert "## CAN interfaces (0)" in out
    assert "Set scan_can_uuids=true (default) to probe interfaces" in out

    monkeypatch.setattr(ns, "get_all_devices", lambda: {
        "usb_serial": [
            {"path": "/dev/ttyUSB0", "description": "USB adapter", "by_id": "/dev/serial/by-id/usb-1"},
            {"path": "/dev/ttyUSB1", "description": "No by-id", "by_id": ""},
        ],
        "uart": [{"path": "/dev/ttyAMA0", "description": "ttyAMA0", "by_id": ""}],
        "can": [
            {"name": "can0", "state": "up", "bitrate": 1000000},
            {"name": "can1", "state": "down", "bitrate": None},
        ],
    })

    def fake_query(name):
        if name == "can0":
            return {"uuids": ["f3cc6f667348", "001122334455"], "error": None}
        return {"uuids": [], "error": "CAN interface 'can1' does not exist."}

    monkeypatch.setattr(ns, "query_canbus_uuids", fake_query)
    populated = server._handle_list_connected_devices({"scan_can_uuids": True})
    assert "- USB adapter → /dev/serial/by-id/usb-1" in populated
    assert "- No by-id → /dev/ttyUSB1" in populated
    assert "Use the /dev/serial/by-id/ path" in populated
    assert "- /dev/ttyAMA0 (ttyAMA0)" in populated
    assert "- can0 (up, 1000000 bps)" in populated
    assert "  canbus_uuid: f3cc6f667348" in populated
    assert "  UUID scan: CAN interface 'can1' does not exist." in populated
    assert "For a [mcu_canbus]-style device use canbus_uuid: <uuid> with interface: <can0>." in populated

    monkeypatch.setattr(ns, "get_all_devices", lambda: {
        "usb_serial": [], "uart": [],
        "can": [{"name": "can0", "state": "down", "bitrate": None}],
    })
    monkeypatch.setattr(ns, "query_canbus_uuids", lambda name: {"uuids": [], "error": None})
    no_scan = server._handle_list_connected_devices({"scan_can_uuids": False})
    assert "- can0 (down)" in no_scan
    assert "Set scan_can_uuids=true" in no_scan

    empty_scan = server._handle_list_connected_devices({"scan_can_uuids": True})
    assert "  UUID scan: no Klipper CAN nodes answered" in empty_scan


def test_get_section_schema_ranges_and_unknown_sections(tmp_path):
    _server(tmp_path)
    server = McpServer()
    assert "Please provide a section" in server._handle_get_section_schema({})

    out = server._handle_get_section_schema({"sections": "bed_mesh, temperature_sensor", "section_name": "unknown_gizmo"})
    assert "## [bed_mesh]" in out
    assert "## [temperature_sensor]" in out
    assert "'unknown_gizmo' is not a known section type." in out
    assert "Parameters (" in out

    typo = server._handle_get_section_schema({"section": "bed_mes"})
    assert "Close matches:" in typo
    far = server._handle_get_section_schema({"section": "zzzzzzzzzz"})
    assert "Close matches:" not in far
    assert "is not a known section type." in far

    as_list = server._handle_get_section_schema({"sections": ["probe"]})
    assert "## [probe]" in as_list


def test_get_klippy_status_ready_and_printing_variants(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    import services.native_services as ns
    excerpt_calls = []

    def fake_excerpt(**kwargs):
        excerpt_calls.append(kwargs)
        return {"excerpt": "log line", "matched_on": "[main]", "log_path": "/tmp/klippy.log"}

    monkeypatch.setattr(ns, "get_klippy_log_excerpt", fake_excerpt)
    monkeypatch.setattr(ns, "query_klipper_status", lambda: {
        "state": "ready", "state_message": "", "is_printing": False,
        "recent_errors": [], "log_path": None,
    })
    out = server._handle_get_klippy_status({})
    assert out == "Klipper state: ready"
    assert excerpt_calls == []

    monkeypatch.setattr(ns, "query_klipper_status", lambda: {
        "state": "shutdown", "state_message": "ADC out of range",
        "is_printing": True, "print_filename": "part.gcode", "print_state": "printing",
        "recent_errors": ["Error 1", "Error 2"], "log_path": "/tmp/klippy.log",
    })
    out = server._handle_get_klippy_status({"include_log_excerpt": True})
    assert "Klipper state: shutdown" in out
    assert "State message: ADC out of range" in out
    assert "⚠️ An ACTIVE print is running (part.gcode, state: printing)." in out
    assert "## Recent klippy errors (2)" in out
    assert "- Error 1" in out
    assert "## klippy.log excerpt (matched: [main], from /tmp/klippy.log)" in out
    assert excerpt_calls[-1]["error_text"] == "ADC out of range"

    # Unavailable excerpt is announced, not fatal.
    monkeypatch.setattr(ns, "get_klippy_log_excerpt", lambda **kw: (_ for _ in ()).throw(OSError("unreadable")))
    out_err = server._handle_get_klippy_status({})
    assert "(klippy.log excerpt unavailable: unreadable)" in out_err

    # No excerpt returned -> no excerpt section.
    monkeypatch.setattr(ns, "get_klippy_log_excerpt", lambda **kw: {"excerpt": ""})
    out_empty = server._handle_get_klippy_status({"include_log_excerpt": True})
    assert "klippy.log excerpt" not in out_empty

    # Printing without filename falls back to "a job".
    monkeypatch.setattr(ns, "query_klipper_status", lambda: {
        "state": "ready", "state_message": "", "is_printing": True,
        "print_filename": None, "print_state": "printing",
    })
    assert "(a job, state: printing)" in server._handle_get_klippy_status({})


def test_get_klippy_status_socket_missing_and_query_failure(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()
    import services.native_services as ns

    monkeypatch.setattr(ns, "query_klipper_status", lambda: (_ for _ in ()).throw(FileNotFoundError("no socket")))
    monkeypatch.setattr(ns, "get_klippy_log_excerpt", lambda **kw: {"excerpt": "boom line"})
    out = server._handle_get_klippy_status({})
    assert "Klipper is not responding: no socket" in out
    assert "## klippy.log excerpt" in out
    assert "boom line" in out

    monkeypatch.setattr(ns, "get_klippy_log_excerpt", lambda **kw: (_ for _ in ()).throw(OSError("log gone")))
    no_excerpt = server._handle_get_klippy_status({})
    assert "Klipper is not responding: no socket" in no_excerpt
    assert "## klippy.log excerpt" not in no_excerpt

    monkeypatch.setattr(ns, "query_klipper_status", lambda: (_ for _ in ()).throw(RuntimeError("api down")))
    assert server._handle_get_klippy_status({}) == "Klipper status query failed: api down"


def test_run_stdio_processes_lines_and_errors(monkeypatch, tmp_path):
    _server(tmp_path)
    import services.native_services as ns
    monkeypatch.setattr(ns, "is_native_platform", lambda: False)

    class FakeIndex:
        def is_ready(self):
            return True

        def get_doc_count(self):
            return 3

    monkeypatch.setattr(mcp_server, "get_index", lambda: FakeIndex())
    orig_handle = McpServer.handle_jsonrpc

    def flaky_handle(self, request):
        if request.get("method") == "explode":
            raise RuntimeError("boom")
        return orig_handle(self, request)

    monkeypatch.setattr(McpServer, "handle_jsonrpc", flaky_handle)

    stdin = io.StringIO("\nnot-json\n"
                        '{"jsonrpc":"2.0","id":7,"method":"explode"}\n'
                        '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05"}}\n')
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)

    mcp_server.run_stdio()

    lines = [json.loads(line) for line in stdout.getvalue().splitlines()]
    assert lines[0]["error"]["code"] == -32700
    assert lines[1] == {"jsonrpc": "2.0", "id": 7, "error": {"code": -32603, "message": "Internal error: boom"}}
    assert lines[2]["id"] == 1 and "result" in lines[2]
    assert "MCP server: 3 docs indexed" in stderr.getvalue()
    assert "not running on a Linux printer host" in stderr.getvalue()


def test_run_stdio_warns_when_no_docs(monkeypatch, tmp_path):
    _server(tmp_path)
    import services.native_services as ns
    monkeypatch.setattr(ns, "is_native_platform", lambda: True)

    class FakeIndex:
        def is_ready(self):
            return False

    monkeypatch.setattr(mcp_server, "get_index", lambda: FakeIndex())
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    stdout = io.StringIO()
    stderr = io.StringIO()
    monkeypatch.setattr(sys, "stdout", stdout)
    monkeypatch.setattr(sys, "stderr", stderr)

    mcp_server.run_stdio()

    assert stdout.getvalue() == ""
    assert "MCP server: no documentation found at" in stderr.getvalue()


def test_validate_macro_accepts_fenced_code_block():
    fenced = "```cfg\n[gcode_macro FENCED]\ndescription: d\ngcode:\n    G28\n```"
    out = McpServer()._handle_validate_macro({"macro_text": fenced})
    assert "Missing or invalid [gcode_macro <name>] header" not in out
    assert "No issues found" in out

    # A fenced macro missing gcode: is still parsed and reported by name,
    # proving the fences themselves are stripped before validation.
    fenced_bad = "```cfg\n[gcode_macro FENCED]\ndescription: d\n```"
    bad_out = McpServer()._handle_validate_macro({"macro_text": fenced_bad})
    assert "FENCED" in bad_out
    assert "missing the 'gcode:' key" in bad_out

# ── validate_macro: remaining static / simulation / geometry checks ──


def test_validate_macro_save_restore_temp_and_move_checks():
    restore_only = (
        "[gcode_macro RESTORER]\n"
        "description: restores\n"
        "gcode:\n"
        "    RESTORE_GCODE_STATE NAME=x\n"
    )
    out = McpServer()._handle_validate_macro({"macro_text": restore_only})
    assert "RESTORE_GCODE_STATE is called 1 time(s) without a SAVE_GCODE_STATE" in out

    move_only = (
        "[gcode_macro MOVE_ONLY]\n"
        "description: moves\n"
        "gcode:\n"
        "    G1 X10 Y10 F300\n"
        "    M104\n"
        "    G1 E5\n"
        "    BED_MESH_CALIBRATE\n"
    )
    out = McpServer()._handle_validate_macro({"macro_text": move_only})
    assert "performs moves but does not use SAVE_GCODE_STATE / RESTORE_GCODE_STATE" in out
    assert "'M104' without 'S' temperature parameter" in out
    assert "Extrusion move without feedrate" in out
    assert "BED_MESH_CALIBRATE is called but this macro does not include G28" in out

    g28_in_save = (
        "[gcode_macro SAFE_HOME]\n"
        "description: homes inside saved state\n"
        "gcode:\n"
        "    SAVE_GCODE_STATE NAME=x\n"
        "    G28\n"
        "    RESTORE_GCODE_STATE NAME=x\n"
    )
    out = McpServer()._handle_validate_macro({"macro_text": g28_in_save})
    assert "G28 is used between SAVE_GCODE_STATE and RESTORE_GCODE_STATE" in out

    save_only = (
        "[gcode_macro SAVER]\n"
        "description: saves\n"
        "gcode:\n"
        "    SAVE_GCODE_STATE NAME=x\n"
    )
    out = McpServer()._handle_validate_macro({"macro_text": save_only})
    assert "SAVE_GCODE_STATE is called 1 time(s) but RESTORE_GCODE_STATE is only called 0 time(s)" in out


def test_validate_macro_render_default_invocation_with_declared_params():
    macro = (
        "[gcode_macro FAN_TOGGLE]\n"
        "description: toggle with declared default\n"
        "params_TEMP: 210\n"
        "variable_fan_on: False\n"
        "gcode:\n"
        "    M104 S{TEMP}\n"
        "    {% if fan_on %}\n"
        "    M106 S255\n"
        "    {% else %}\n"
        "    M106 S128\n"
        "    {% endif %}\n"
    )
    out = McpServer()._handle_validate_macro({"macro_text": macro})
    # The default invocation render runs the params_/variable_ defaults;
    # whichever arm renders, validation still returns a verdict.
    assert out.startswith("## Macro validation:")


def test_validate_macro_geometry_move_zone_and_probe_checks():
    macro = (
        "[gcode_macro GEOM]\n"
        "description: geometry checks\n"
        "gcode:\n"
        "    G90\n"
        "    G91\n"
        "    G1 X1 Y1 F300\n"
        "    G90\n"
        "    G28\n"
        "    G1 X10 Y20 F300\n"
        "    G1 X20 Y20 F300\n"
        "    G1 X40 Y20 F300\n"
        "    G1 X250 Y10\n"
        "    G1 Z300\n"
        "    G0 X20 Y20\n"
        "    PROBE\n"
    )
    out = McpServer()._handle_validate_macro({
        "macro_text": macro,
        "bed_x": 200,
        "bed_y": 200,
        "max_z": 200,
        "probe_offset_x": -5,
        "probe_offset_y": -5,
        "no_go_zones": [
            {"x": 15, "y": 15, "width": 10, "height": 10},
            "not-a-dict",
            {"x": "bad"},
        ],
    })
    assert "exceeds bed bounds" in out
    assert "Move ends inside a no-go zone" in out
    assert "Move path crosses a no-go zone" in out
    assert "exceeds configured Z range" in out
    assert "Probe offset" in out


@pytest.mark.parametrize(
    "x,y,expected_in_bounds",
    [
        (100, 100, True),
        (0, 0, True),
        (200, 200, True),
        (200.1, 100, False),
        (-1, 100, False),
        (100, -0.01, False),
        (100, 200.01, False),
    ],
)
def test_validate_macro_bed_bounds_boundary_table(x, y, expected_in_bounds):
    # The inclusive-boundary law pinned through the live validate_macro
    # entry (the retired macro_sim.is_point_in_move_bounds helper).
    macro = (
        "[gcode_macro B]\n"
        "description: d\n"
        "gcode:\n"
        "    G90\n"
        f"    G1 X{x} Y{y} F3000\n"
    )
    out = McpServer()._handle_validate_macro({
        "macro_text": macro, "bed_x": 200, "bed_y": 200,
    })
    assert ("exceeds bed bounds" in out) is (not expected_in_bounds)


def test_validate_macro_geometry_import_error_returns_skip_message(monkeypatch):
    monkeypatch.setitem(sys.modules, "services.macro_sim", None)
    macro = "[gcode_macro G]\ndescription: d\ngcode:\n    G28\n"
    out = McpServer()._handle_validate_macro({
        "macro_text": macro, "bed_x": 200, "bed_y": 200,
    })
    assert "geometry module unavailable" in out


def test_validate_macro_runtime_error_without_frames_ignored():
    macro = "[gcode_macro T]\ndescription: d\ngcode:\n    M106 S0\n"
    out = McpServer()._handle_validate_macro({
        "macro_text": macro,
        "runtime_error": "plain shutdown text with no quoted command",
    })
    assert "Runtime error traceback" not in out


# ── simulate_macro ──────────────────────────────────────────────────


_FAN_TEST_MACRO = (
    "[gcode_macro FAN_TEST]\n"
    "description: fan test\n"
    "gcode:\n"
    "    M106 S255\n"
    "    M140 S60\n"
    "    M190 S60\n"
    "    SET_LED LED=status RED=1.0 GREEN=0.5\n"
    "    G4 P500\n"
    "    M117 Printing\n"
    "variable_fan_on: False\n"
)


_TOGGLE_MACRO = (
    "[gcode_macro TOGGLE]\n"
    "description: toggle\n"
    "gcode:\n"
    "    {% if fan_on %}\n"
    "    M106 S0\n"
    "    SET_GCODE_VARIABLE MACRO=TOGGLE VARIABLE=fan_on VALUE=False\n"
    "    {% else %}\n"
    "    M106 S255\n"
    "    SET_GCODE_VARIABLE MACRO=TOGGLE VARIABLE=fan_on VALUE=True\n"
    "    {% endif %}\n"
    "variable_fan_on: False\n"
)


def test_simulate_macro_renders_commands_trace_and_effects(monkeypatch, tmp_path):
    _server(tmp_path)
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    server = McpServer()

    out = server._handle_simulate_macro({"macro_text": _FAN_TEST_MACRO})
    assert out.startswith("# simulate_macro gcode_macro FAN_TEST")
    assert "Source: provided text." in out
    assert "Rendered (1 path(s)):" in out
    assert "L1: M106 S255" in out
    assert "Execution trace (" in out
    assert "Expected effect (commanded, not observed):" in out
    assert "part-cooling fan ([fan]) commanded to 100%" in out
    assert "bed target 60C — Set (does not wait; heating not simulated)" in out
    assert "bed target 60C — Set and Wait" in out
    assert "LED 'status' set to RED=1.0 GREEN=0.5" in out
    assert "Wait (blocking) — dwell 500 ms" in out
    assert "display message: Printing" in out
    assert "Findings: none" in out
    assert "Limits: this renders the TEMPLATE only" in out


def test_simulate_macro_fenced_text_and_scenarios_json_string(monkeypatch, tmp_path):
    _server(tmp_path)
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    server = McpServer()

    scenarios = json.dumps([
        {"name": "custom", "params": {"S": "128"}, "variables": {"fan_on": "True", "ghost": "1"}},
        "not-an-object",
        {"name": "badfield", "params": "not-a-dict"},
    ])
    out = server._handle_simulate_macro({
        "macro_text": "```cfg\n" + _FAN_TEST_MACRO + "```",
        "scenarios": scenarios,
    })
    assert "## custom" in out
    assert "Declared: params: {'s': '128'}" in out
    assert "scenario variable 'ghost' is not declared by this macro" in out
    assert "declared here: fan_on" in out
    assert "ERROR: scenario #2 is str, expected an object" in out
    assert "ERROR: scenario #3 field 'params' is str, expected an object" in out


def test_simulate_macro_invocation_shape_errors(monkeypatch, tmp_path):
    _server(tmp_path)
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    server = McpServer()

    assert "Provide macro='NAME' for an existing macro" in server._handle_simulate_macro({})

    bare = server._handle_simulate_macro({"macro_text": "    M106 S255\n"})
    assert "must contain a complete [gcode_macro NAME] section" in bare

    bad_json = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO, "scenarios": "not-json",
    })
    assert "scenarios must be a JSON array" in bad_json

    bad_shorthand = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO, "params": "S=255",
    })
    assert "Top-level 'params' must be an object of key→value" in bad_shorthand

    both = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO,
        "params": {"S": "255"},
        "scenarios": [{}],
    })
    assert "not both — one invocation shape per call" in both

    empty = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO, "scenarios": [],
    })
    assert "scenarios must be a non-empty list" in empty

    bad_runs = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO, "runs": "many",
    })
    assert "runs must be an integer 1..6" in bad_runs

    runs_and_multi = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO, "runs": 2, "scenarios": [{}, {}],
    })
    assert "runs models CONSECUTIVE calls from ONE starting state" in runs_and_multi


def test_simulate_macro_shorthand_declares_invocation(monkeypatch, tmp_path):
    _server(tmp_path)
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    server = McpServer()

    out = server._handle_simulate_macro({
        "macro_text": _FAN_TEST_MACRO, "params": {"S": "255"},
        "printer_state": {"extruder.temperature": 200},
    })
    assert "Declared: params: {'s': '255'}; printer_state: {'extruder.temperature': 200}" in out


def test_simulate_macro_runs_threads_variables_and_reports_sequence(monkeypatch, tmp_path):
    _server(tmp_path)
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    server = McpServer()

    out = server._handle_simulate_macro({"macro_text": _TOGGLE_MACRO, "runs": 3})
    assert "## call 1" in out and "## call 3" in out
    assert "state after call 1: fan_on := True" in out
    assert "state after call 2: fan_on := False" in out
    assert "Sequence: call 2 vs call 1 -> commands differ: YES" in out

    stateless = server._handle_simulate_macro({"macro_text": _FAN_TEST_MACRO, "runs": 2})
    assert "state after call 1: unchanged — no SET_GCODE_VARIABLE" in stateless
    assert "Sequence: call 2 vs call 1 -> commands differ: NO" in stateless

    # SECURITY: no ambiguous-variant case here — the engine collapses an
    # unknown condition to the false arm (1 path), so multi-path emission is
    # pinned directly via _sim_emit_call below.


def test_simulate_macro_looks_up_working_state_and_disk(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()

    monkeypatch.setattr(
        mcp_server, "_working_scan_items",
        lambda: [(Path("draft.cfg"), _TOGGLE_MACRO)],
    )
    out = server._handle_simulate_macro({"macro": "[gcode_macro TOGGLE]"})
    assert "Source: working state (draft.cfg)." in out

    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    local = tmp_path / "user_configs"
    local.mkdir(exist_ok=True)
    (local / "printer.cfg").write_text(
        _TOGGLE_MACRO + "\n[printer]\nkinematics: cartesian\n", encoding="utf-8",
    )
    out = server._handle_simulate_macro({"macro": "TOGGLE"})
    assert "Source: disk (printer.cfg)." in out
    assert "NOTE: hardware sections came from THIS HOST's config mirror" in out

    missing = server._handle_simulate_macro({"macro": "gcode_macro NOPE"})
    assert "No [gcode_macro NOPE] found" in missing


def test_simulate_macro_host_inventory_skips_disk_backups(monkeypatch, tmp_path):
    _server(tmp_path)
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    server = McpServer()
    local = tmp_path / "user_configs"
    local.mkdir(exist_ok=True)
    (local / "printer-20260101_120000.cfg").write_text(
        "[gcode_macro BACKUP]\ngcode:\n    M106 S0\n", encoding="utf-8",
    )
    out = server._handle_simulate_macro({"macro": "BACKUP"})
    assert "No [gcode_macro BACKUP] found" in out


def test_sim_project_sections_and_motion_profile_diagnostics(monkeypatch, tmp_path):
    _server(tmp_path)
    server = McpServer()

    # Overlay includes a file we cannot see -> undecidable sections.
    monkeypatch.setattr(
        mcp_server, "_working_scan_items",
        lambda: [("draft.cfg", "[include ghost.cfg]\n[printer]\n")],
    )
    diag = {}
    assert server._sim_project_sections(diag) is None
    assert diag == {"inventory": "overlay"}

    # Overlay include resolving to another visible overlay file yields
    # lowercased headers; a disk-only include would stay undecidable.
    monkeypatch.setattr(
        mcp_server, "_working_scan_items",
        lambda: [
            ("draft.cfg", "[include local.cfg]\n[Printer]\n[Fan generic]\n"),
            ("local.cfg", "[stepper_x]\n"),
        ],
    )
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", tmp_path / "missing_local")
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: tmp_path / "missing_sys")
    diag = {}
    assert server._sim_project_sections(diag) == frozenset({"printer", "fan generic", "stepper_x"})
    assert diag == {"inventory": "overlay"}

    # Working overlay drives motion profile inventory.
    profile_diag = {}
    server._sim_motion_profile(profile_diag)
    assert profile_diag == {"inventory": "overlay"}

    # Empty overlay and no host files -> None sections and 'none' inventory.
    monkeypatch.setattr(mcp_server, "_working_scan_items", lambda: [])
    monkeypatch.setattr(mcp_server, "LOCAL_CONFIGS_DIR", tmp_path / "missing_local")
    diag = {}
    assert server._sim_project_sections(diag) is None
    profile_diag = {}
    server._sim_motion_profile(profile_diag)
    assert profile_diag == {"inventory": "none"}

    # Host file with an include to a sibling resolves against disk names.
    monkeypatch.setattr(mcp_server, "_system_config_path", lambda: tmp_path / "system_config")
    sysdir = tmp_path / "system_config"
    sysdir.mkdir(exist_ok=True)
    (sysdir / "main.cfg").write_text("[include child.cfg]\n[printer]\n", encoding="utf-8")
    (sysdir / "child.cfg").write_text("[stepper_x]\n", encoding="utf-8")
    diag = {}
    assert server._sim_project_sections(diag) == frozenset({"printer", "stepper_x"})
    assert diag == {"inventory": "host"}
    profile_diag = {}
    server._sim_motion_profile(profile_diag)
    assert profile_diag["inventory"] == "host"


def test_sim_extract_section_skips_commented_empty_and_filters_name(tmp_path):
    _server(tmp_path)
    server = McpServer()

    text = (
        "#[gcode_macro COMMENTED]\n"
        "#gcode:\n"
        "#  M106 S0\n"
        "[gcode_macro EMPTY]\n"
        "gcode:\n"
        "\n"
        "[gcode_macro REAL]\n"
        "params_S: 200\n"
        "variable_fan_on: False\n"
        "gcode:\n"
        "    M106 S{S}\n"
    )
    extracted = server._sim_extract_section(text, "real")
    assert extracted is not None
    header, body, params, variables = extracted
    assert header == "gcode_macro REAL"
    assert "M106 S{S}" in body
    assert params == {"s": "200"}
    assert variables == {"fan_on": "False"}
    assert server._sim_extract_section(text, "commented") is None
    assert server._sim_extract_section(text, "empty") is None
    assert server._sim_extract_section("not a valid [ config", None) is None


def test_sim_heat_effect_variants():
    assert McpServer._sim_heat_effect("hotend", False, "200") == (
        "hotend target 200C — Set (does not wait; heating not simulated)"
    )
    assert "Set and Wait, UNLESS the target resolves to 0" in McpServer._sim_heat_effect(
        "hotend", True, None,
    )
    assert "Set and Wait, UNLESS the target resolves to 0" in McpServer._sim_heat_effect(
        "hotend", True, "abc",
    )
    assert "Set (NO wait even though this is the waiting command" in McpServer._sim_heat_effect(
        "bed", True, "0",
    )
    assert "Set and Wait (the macro BLOCKS here" in McpServer._sim_heat_effect(
        "bed", True, "60",
    )


def test_sim_effect_lines_table():
    lines = [
        "M106 S128",
        "M106 Snotanumber",
        "M107",
        "SET_FAN_SPEED FAN=part SPEED=0.5",
        "SET_FAN_SPEED FAN=part SPEED=oops",
        "M104 S200",
        "M109 S215",
        "TEMPERATURE_WAIT SENSOR=e0 MINIMUM=100 MAXIMUM=120",
        "TEMPERATURE_WAIT SENSOR=e0",
        "G4 P1000",
        "G4 P1",
        "G4",
        "M400",
        "SET_LED LED=status RED=1",
        "SET_LED LED=status",
        "SET_GCODE_VARIABLE MACRO=X VARIABLE=flag VALUE=True",
        "M117 Hello world",
        "M117",
        'RESPOND MSG="done now"',
        "M106 S=255",
        "G4 P=100",
        "G4 P10=0",
        "UNKNOWN_CMD FOO=bar",
        "   ",
    ]
    effects = McpServer._sim_effect_lines(lines)
    joined = "\n".join(effects)
    assert "part-cooling fan ([fan]) commanded to 50%" in joined
    assert "commanded to an unknown speed" in joined
    assert "part-cooling fan ([fan]) commanded to 0%" in joined
    assert "fan 'part' commanded to 50%" in joined
    assert "fan 'part' commanded to an unknown speed" in joined
    assert "hotend target 200C — Set (does not wait" in joined
    assert "hotend target 215C — Set and Wait (the macro BLOCKS here" in joined
    assert "sensor 'e0' reaches MINIMUM=100, MAXIMUM=120" in joined
    assert "sensor 'e0' reaches the commanded bound" in joined
    assert "dwell 1000 ms" in joined
    assert "dwell 1 ms" in joined
    assert "dwell an unknown duration" in joined
    assert "all queued moves complete before the next command" in joined
    assert "LED 'status' set to RED=1" in joined
    assert "LED 'status' set to (no colour params)" in joined
    assert "per-macro state flag := True (applies to the NEXT call)" in joined
    assert "display message: Hello world" in joined
    assert "console message: done now" in joined
    assert "M106 WILL BE REJECTED on the real printer" in joined
    assert "write S255 not S=255" in joined
    assert "G4 WILL BE REJECTED on the real printer" in joined
    assert "spell the plain letter form" in joined


def test_sim_thread_variables_follows_and_reports_rejections():
    from types import SimpleNamespace

    def rendered(*commands):
        return SimpleNamespace(rendered=[SimpleNamespace(text=c) for c in commands])

    state = {"flag": "False"}
    declared = {"flag"}
    result = rendered(
        "SET_GCODE_VARIABLE MACRO=OTHER VARIABLE=flag VALUE=True",       # wrong macro
        "SET_GCODE_VARIABLE MACRO=TOGGLE VARIABLE=ghost VALUE=True",     # undeclared
        "SET_GCODE_VARIABLE MACRO=TOGGLE VARIABLE=flag",                  # no VALUE
        "SET_GCODE_VARIABLE MACRO=TOGGLE VARIABLE=flag VALUE=notint",     # non-literal
        "SET_GCODE_VARIABLE MACRO=TOGGLE VARIABLE=flag VALUE=True",       # accepted
        'SET_GCODE_VARIABLE MACRO="unterminated VARIABLE=flag VALUE=True',  # parse error
        "M106 S255",                                                      # ignored
    )
    changes, notes = McpServer._sim_thread_variables(result, "[gcode_macro TOGGLE]", declared, state)
    assert changes == ["flag := True"]
    assert state["flag"] == "True"
    joined = "\n".join(notes)
    assert "undeclared variable 'ghost'" in joined
    assert "rendered without VALUE" in joined
    assert "is not a literal" in joined
    assert "could not be parsed" in joined


def test_sim_emit_call_empty_and_multivariant_paths():
    from types import SimpleNamespace

    out = []
    syntax = SimpleNamespace(
        rendered=[], variants_rendered=1,
        findings=[SimpleNamespace(code="macro_jinja_syntax", severity="error", message="bad jinja", source_line=2)],
        unknown_accesses=["params.X"],
    )
    McpServer._sim_emit_call(out, "scenario-1", syntax, None, None, None, [], set())
    joined = "\n".join(out)
    assert "(nothing rendered — the body did NOT compile" in joined
    assert "ERROR: bad jinja (L2)" in joined
    assert "Still <unknown> (NOT simulated, never guessed): params.X" in joined

    out = []
    empty = SimpleNamespace(rendered=[], variants_rendered=1, findings=[], unknown_accesses=[])
    McpServer._sim_emit_call(out, "scenario-1", empty, None, None, None, [], set())
    assert "(0 commands on this invocation" in "\n".join(out)

    out = []
    lines = [
        SimpleNamespace(source_line=1, text="M106 S255", variant=0),
        SimpleNamespace(source_line=1, text="M106 S128", variant=1),
    ]
    multi = SimpleNamespace(rendered=lines, variants_rendered=2, findings=[], unknown_accesses=[])
    McpServer._sim_emit_call(out, "scenario-1", multi, {"s": "1"}, None, {"v": "1"}, ["ghost"], set(),
                             profile=object())
    joined = "\n".join(out)
    assert "[path 0]" in joined and "[path 1]" in joined
    assert "Execution trace skipped: 2 render paths" in joined
    assert "(paths are alternatives — only ONE executes" in joined
    assert "this macro declares no variable_* entries" in joined
    assert "M106 WILL BE REJECTED" not in joined


