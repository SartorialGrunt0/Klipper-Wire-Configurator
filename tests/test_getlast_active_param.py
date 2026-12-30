"""One getlast accessor behind every active-param resolution (#93).

Kipper law (configfile.py, RawConfigParser strict=False): for a duplicated
key the LAST non-commented assignment wins — commented lines never
participate, and an earlier active line never wins just because it came
first. Two definitions of that rule existed:

  - `ConfigSection.get_param/get_value` returned the FIRST active
    occurrence (used by nearly every check), while
  - `_check_mcu_communication` (#76) built a private
    `{p.key: p for p in params if not commented}` dict, which happens to be
    getlast.

So the same duplicated `[mcu] serial:` line pair anchored the comm error at
line N while every first-wins consumer read line N-1 — and a duplicate
where the FIRST value is valid and the LAST is invalid (neopixel
`color_order`) produced NO finding at all, though Klipper refuses to load.

Contract pinned here:
  - `ConfigSection.get_param` (and `get_value` through it) is THE getlast
    accessor: last non-commented occurrence wins, commented lines never
    participate, None when no active occurrence exists.
  - `ConfigSection.active_param_map` is the bulk form and resolves every
    key THROUGH `get_param` (one rule, not two).
  - The comm check consumes the shared accessor for its line anchors
    (blanking the accessor moves anchors to the header — proof there is no
    private copy left).
  - Line anchors for duplicate-key findings land on the LAST active line
    (the line Klipper's override actually reads), never the section header,
    when an active occurrence exists.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser.config_parser import parse_config  # noqa: E402
from parser.validator import validate_config  # noqa: E402


def _section(text: str, index: int = 0):
    return parse_config(text, "printer.cfg").sections[index]


def _findings(cfg_text: str, code_or_param: str):
    result = validate_config(parse_config(cfg_text, "printer.cfg"))
    return [e for e in result.errors if e.param == code_or_param]


# ── the accessor rule itself ─────────────────────────────────────────────

def test_get_param_returns_last_active_occurrence():
    s = _section("[mcu]\nserial: /dev/a\nserial: /dev/b\n")
    p = s.get_param("serial")
    assert (p.value, p.line_number) == ("/dev/b", 3), \
        "getlast: Klipper reads the LAST assignment of a duplicated key"


def test_get_value_follows_get_param():
    s = _section("[mcu]\nserial: /dev/a\nserial: /dev/b\n")
    assert s.get_value("serial") == "/dev/b"


def test_commented_occurrences_never_participate():
    # Commented AFTER the active one: the earlier active line still wins.
    s = _section("[mcu]\nserial: /dev/a\n# serial: /dev/b\n")
    p = s.get_param("serial")
    assert (p.value, p.line_number) == ("/dev/a", 2)
    # Commented in the middle: only the actives compete.
    s = _section("[mcu]\nserial: /dev/a\n# serial: /dev/b\nserial: /dev/c\n")
    assert s.get_value("serial") == "/dev/c"
    # All commented: no active occurrence exists at all.
    s = _section("[mcu]\n# serial: /dev/a\n# serial: /dev/b\n")
    assert s.get_param("serial") is None
    assert s.get_value("serial", "DEFAULT") == "DEFAULT"


def test_active_param_map_is_the_bulk_form_of_the_same_rule():
    s = _section("[mcu]\nbaud: 1\nserial: /dev/a\nbaud: 2\n")
    m = s.active_param_map()
    assert list(m) == ["baud", "serial"]  # key order = first-seen, like params order
    assert (m["serial"].line_number, m["baud"].line_number) == (3, 4)
    assert (m["serial"].value, m["baud"].value) == ("/dev/a", "2")


def test_active_param_map_resolves_every_key_through_get_param(monkeypatch):
    from parser import config_parser

    calls: list[str] = []
    real = config_parser.ConfigSection.get_param

    def counting(self, key):
        calls.append(key)
        return real(self, key)

    monkeypatch.setattr(config_parser.ConfigSection, "get_param", counting)
    s = _section("[mcu]\nserial: /dev/a\nbaud: 250000\n")
    m = s.active_param_map()
    assert set(calls) >= {"serial", "baud"}
    assert all(m[k] is s.get_param(k) or m[k] == s.get_param(k) for k in m)


# ── consumers share it: no private getlast copy left ─────────────────────

def test_comm_check_anchors_come_from_the_shared_accessor(monkeypatch):
    from parser import config_parser

    monkeypatch.setattr(config_parser.ConfigSection, "active_param_map",
                        lambda self: {})
    r = validate_config(parse_config("[mcu]\nserial:\n", "printer.cfg"))
    e = next(e for e in r.errors if e.param == "serial" and "Empty value" in e.message)
    # With the accessor blanked the check has NO line to point at and falls
    # back to the header line — proof the anchors come from the accessor,
    # not a private scan of section.params.
    assert e.line_number == 1


def test_duplicate_mcu_comm_params_anchor_on_the_active_line():
    # Pin (pre-existing getlast behavior in _check_mcu_communication):
    # serial+canbus both active, serial duplicated → anchor the LAST serial.
    r = validate_config(parse_config(
        "[mcu]\nserial: /dev/a\ncanbus_uuid: abcd1234abcd\nserial: /dev/b\n",
        "printer.cfg"))
    e = next(e for e in r.errors
             if "both 'serial' and 'canbus_uuid'" in e.message)
    assert e.line_number == 4
    # No active communication param (only commented ones) → header anchor.
    r = validate_config(parse_config("[mcu]\n# serial: /dev/a\n", "printer.cfg"))
    e = next(e for e in r.errors if "requires either 'serial'" in e.message)
    assert e.line_number == 1


# ── first-wins consumers must follow getlast too ─────────────────────────

def test_duplicate_color_order_validates_the_line_klipper_reads():
    # Klipper reads the LAST color_order; a valid-first/invalid-last
    # duplicate is a hard startup failure, anchored on the invalid line.
    findings = _findings(
        "[neopixel t]\nchain_count: 1\npin: PB0\ncolor_order: GRB\n"
        "color_order: RGBY\n", "color_order")
    assert findings, "last color_order is invalid (not an RGB/RGBW permutation) — Klipper refuses to load"
    assert all(f.line_number == 5 for f in findings)


def test_duplicate_color_order_last_valid_suppresses_first_invalid():
    # Inverse direction: invalid first, valid last → Klipper loads fine.
    findings = _findings(
        "[neopixel t]\nchain_count: 1\npin: PB0\ncolor_order: RGBY\n"
        "color_order: GRB\n", "color_order")
    assert findings == []
