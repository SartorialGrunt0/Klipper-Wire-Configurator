"""D-07 validator helper laws.

Pins the new shared helpers and — critically — the chosen empty-set
semantics of `_iter_live_sections`: `active_files=None` means "no closure
filter" (all files), while an EXPLICIT EMPTY SET is an empty closure and
yields nothing. Before consolidation two helpers used truthiness
(`if active_files:`), which silently treated an empty set as "all files".
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser.config_parser import parse_config  # noqa: E402
from parser import validator as v  # noqa: E402
from parser import hardware_checks as hc  # noqa: E402


def _proj(files: dict[str, str]) -> dict:
    return {name: parse_config(text, name) for name, text in files.items()}


def _pairs(iterator):
    return [(fn, sec.section_type) for fn, sec in iterator]


def test_iter_live_sections_empty_set_is_an_empty_closure():
    configs = _proj({
        'printer.cfg': '[printer]\nkinematics: none\n[fan]\npin: PA1\n',
        'other.cfg': '[heater_fan hotend_fan]\npin: PA2\n',
    })
    assert _pairs(hc._iter_live_sections(configs, active_files=None)) == [
        ('printer.cfg', 'printer'),
        ('printer.cfg', 'fan'),
        ('other.cfg', 'heater_fan'),
    ]
    assert _pairs(hc._iter_live_sections(configs, active_files={'printer.cfg'})) == [
        ('printer.cfg', 'printer'),
        ('printer.cfg', 'fan'),
    ]
    # The chosen law: an empty closure yields nothing — it is NOT "no filter".
    assert list(hc._iter_live_sections(configs, active_files=set())) == []


def test_iter_live_sections_excludes_commented_and_include_sections():
    config = parse_config(
        '[include other.cfg]\n'
        '[fan]\npin: PA1\n'
        '#[heater_fan hfan]\n#pin: PA2\n',
        'printer.cfg',
    )
    assert _pairs(hc._iter_live_sections({'printer.cfg': config}, active_files=None)) == [
        ('printer.cfg', 'fan'),
    ]


def test_empty_active_set_helpers_report_nothing():
    """The two truthiness sites became the same empty-closure reading."""
    configs = _proj({
        'printer.cfg': (
            '[stepper_z]\n'
            'endstop_pin: probe:z_virtual_endstop\n'
            '[bed_mesh]\n'
        ),
    })
    assert hc._check_virtual_endstop_without_probe(configs, active_files=set()) == []
    assert hc._check_cross_file_dependencies(configs, active_files=set()) == []
    # None = all files (single-file mode) still reports both findings.
    assert hc._check_virtual_endstop_without_probe(configs, active_files=None)
    assert hc._check_cross_file_dependencies(configs, active_files=None)


def test_collect_file_pin_occurrences_feeds_both_live_pin_collectors():
    config = parse_config('[fan]\npin: PA1\n[fan]\npin: PA2\n', 'printer.cfg')
    occurrences = hc._collect_file_pin_occurrences(config)
    assert occurrences == [
        (('fan', 'pin'), {'PA1'}),
        (('fan', 'pin'), {'PA2'}),
    ]
    expected = {('fan', 'pin'): {'PA2'}}
    assert hc._collect_live_pin_values_single_file(config) == expected
    assert hc._collect_live_pin_values({'printer.cfg': config}, {'printer.cfg'}) == expected


def test_scan_probe_endstops_accepted_set():
    configs = _proj({
        'printer.cfg': (
            '[stepper_z]\nendstop_pin: probe:z_virtual_endstop\n'
            '[stepper_z1]\nendstop_pin: probe:manually_set_z_virtual_endstop\n'
        ),
    })
    # Probe present: only z_virtual_endstop is accepted.
    probe_present = hc._scan_probe_endstops(
        configs, None, accepted={'z_virtual_endstop'})
    assert [e.section for _f, e in probe_present] == ['stepper_z1']
    assert "only 'z_virtual_endstop' is accepted" in probe_present[0][1].message

    # No probe: nothing is accepted; both values fail, each with its message.
    no_probe = hc._scan_probe_endstops(configs, None, accepted=set())
    assert [e.section for _f, e in no_probe] == ['stepper_z', 'stepper_z1']
    assert 'no probe section' in no_probe[0][1].message
    assert "'manually_set_z_virtual_endstop' does not exist" in no_probe[1][1].message


def test_emit_error_once_keys_on_severity_section_param_message():
    result = v.ValidationResult()
    err = v.ValidationError(
        severity='info', section='fan', param='', message='dup', line_number=3)
    assert hc.emit_error_once(result, err) is True
    assert hc.emit_error_once(result, v.ValidationError(
        severity='info', section='fan', param='', message='dup', line_number=9)) is False
    assert len(result.errors) == 1
    # Same message on another section/param/severity is a distinct finding.
    assert hc.emit_error_once(result, v.ValidationError(
        severity='info', section='heater_fan x', param='', message='dup')) is True
    assert hc.emit_error_once(result, v.ValidationError(
        severity='warning', section='fan', param='', message='dup')) is True
    assert hc.emit_error_once(result, v.ValidationError(
        severity='info', section='fan', param='pin', message='dup')) is True
