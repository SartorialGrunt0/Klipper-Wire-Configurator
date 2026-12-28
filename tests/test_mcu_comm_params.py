"""#76: the four silent MCU comm startup-fails must be ERRORS.

Klipper ground truth (executed live against klippy b13ae529 in #76 — reuse as-is):
a present-but-empty option IS specified ('' is not None), so emptiness is judged
in whichever branch is LIVE. The CAN branch takes over whenever `canbus_uuid` is
PRESENT (even empty) and then never reads `serial`/`baud`/`restart_method`; unread
options die at check_unused ("Option '...' is not valid in section 'mcu'"), and
`restart_method` is read only under `if baud:` → invalid for any CAN mcu.

Shapes 1-4 are the silent startup-fails: Klipper refuses to start yet KWC shipped
them clean. Shapes 5-6 are the healthy shapes the fix must NOT touch (USB with
restart_method is LEGAL; a healthy CAN mcu has no restart_method).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from parser.config_parser import parse_config  # noqa: E402
from parser.validator import validate_config  # noqa: E402


def _validate(text: str):
    return validate_config(parse_config(text, 'printer.cfg'))


def _comm_errors(result, param):
    """Findings on `param` raised by the comm-link checks (param-line anchored;
    only the "neither serial nor canbus_uuid" finding stays section-anchored)."""
    return [
        e for e in result.errors
        if e.param == param and e.severity == 'error'
    ]


# --- shape 1: empty `serial` (serial branch live, port cannot open) --------

def test_empty_serial_is_error():
    result = _validate('[mcu]\nserial:\n')
    hits = _comm_errors(result, 'serial')
    assert hits, (
        'present-but-empty serial must be an error, got: '
        f'{[(e.param, e.message) for e in result.errors]}'
    )
    assert any('Empty value for \'serial\'' in e.message for e in hits)


# --- shape 2: present-but-empty `canbus_uuid` (CAN branch still takes over) -

def test_empty_canbus_uuid_is_error():
    result = _validate('[mcu EBBCan]\ncanbus_uuid:\n')
    hits = _comm_errors(result, 'canbus_uuid')
    assert hits, (
        'present-but-empty canbus_uuid must be an error, got: '
        f'{[(e.param, e.message) for e in result.errors]}'
    )
    assert any('Empty value for \'canbus_uuid\'' in e.message for e in hits)


# --- shape 3: present-but-empty `canbus_interface` (CAN port cannot open) ---

def test_empty_canbus_interface_is_error():
    result = _validate(
        '[mcu EBBCan]\n'
        'canbus_uuid: 4d5a231d3a96\n'
        'canbus_interface:\n'
    )
    hits = _comm_errors(result, 'canbus_interface')
    assert hits, (
        'present-but-empty canbus_interface must be an error, got: '
        f'{[(e.param, e.message) for e in result.errors]}'
    )
    assert any('Empty value for \'canbus_interface\'' in e.message for e in hits)


# --- shape 4: `restart_method` on a CAN mcu (never read → startup fail) -----

def test_restart_method_with_canbus_is_error():
    result = _validate(
        '[mcu EBBCan]\n'
        'canbus_uuid: 4d5a231d3a96\n'
        'restart_method: command\n'
    )
    hits = _comm_errors(result, 'restart_method')
    assert hits, (
        'restart_method alongside canbus_uuid must be an error, got: '
        f'{[(e.param, e.message) for e in result.errors]}'
    )
    assert any(
        'restart_method' in e.message and 'canbus_uuid' in e.message
        for e in hits
    )


# --- the CAN+serial collision yields BOTH findings (intentional, no dedupe) -

def test_canbus_and_serial_collision_reports_xor_and_empty_uuid():
    result = _validate(
        '[mcu EBBCan]\n'
        'serial:\n'
        'canbus_uuid:\n'
    )
    assert _comm_errors(result, 'serial'), 'collision must keep the XOR error'
    assert _comm_errors(result, 'canbus_uuid'), (
        'collision must ALSO flag the empty canbus_uuid — both are true '
        'failures of the same config'
    )


# --- commented-out comm params stay silent ----------------------------------

def test_commented_out_comm_params_are_not_flagged():
    # A commented-out param is ABSENT to Klipper. The old fixture (active
    # serial + commented canbus params) was UNFALSIFIABLE — with no live CAN
    # branch, no filter could light up. Re-cut into a CAN-live section, both
    # is_commented_out guards are load-bearing here: the active_params filter
    # keeps '#serial:' from arming the serial branch / the XOR collision, and
    # the active_values filter keeps the commented empty 'canbus_interface'
    # out of the CAN-branch empty check. (Both verified by mutation.)
    result = _validate(
        '[mcu EBBCan]\n'
        'canbus_uuid: 4d5a231d3a96\n'
        '#serial:\n'
        '#canbus_interface:\n'
    )
    assert not _comm_errors(result, 'serial')
    assert not _comm_errors(result, 'canbus_uuid')
    assert not _comm_errors(result, 'canbus_interface')
    assert not result.has_errors
    assert not result.has_warnings


# --- keep-green pins: the healthy shapes ------------------------------------

def test_usb_mcu_with_restart_method_is_valid():
    result = _validate(
        '[mcu]\n'
        'serial: /dev/serial/by-id/usb-Klipper_stm32f446xx-if00\n'
        'baud: 250000\n'
        'restart_method: command\n'
    )
    assert not result.has_errors
    assert not result.has_warnings


def test_healthy_canbus_mcu_has_no_comm_errors():
    result = _validate(
        '[mcu EBBCan]\n'
        'canbus_uuid: 4d5a231d3a96\n'
        'canbus_interface: can0\n'
    )
    assert not result.has_errors
    assert not result.has_warnings


# --- anchoring: param findings point at THEIR line (house pattern:
#     validator._unknown_param_finding, gcode_scan, hardware_checks all pass
#     param.line_number; resolveIssueLine trusts any backend line > 0, so a
#     section-number here permanently pins the dot to the header). -----------

def test_empty_serial_anchors_on_serial_line():
    result = _validate('[mcu hotkey]\nserial:\n')
    hits = _comm_errors(result, 'serial')
    assert hits and hits[0].line_number == 2, [(e.param, e.line_number) for e in result.errors]


def test_empty_canbus_findings_anchor_on_their_own_lines():
    result = _validate(
        '[mcu toolhead]\n'
        'canbus_uuid:\n'
        'canbus_interface:\n'
        'restart_method: command\n'
    )
    for param, line in (('canbus_uuid', 2), ('canbus_interface', 3), ('restart_method', 4)):
        hits = _comm_errors(result, param)
        assert hits and hits[0].line_number == line, (param, [(e.param, e.line_number) for e in result.errors])


def test_serial_canbus_collision_anchors_on_serial_line():
    result = _validate(
        '[mcu toolhead]\n'
        'serial: /dev/ttyAMA0\n'
        'canbus_uuid: 4d5a231d3a96\n'
    )
    xor = [e for e in result.errors if 'both' in e.message]
    assert xor and xor[0].line_number == 2, [(e.param, e.line_number) for e in result.errors]


def test_baud_conflict_anchors_on_baud_line():
    result = _validate(
        '[mcu toolhead]\n'
        'canbus_uuid: 4d5a231d3a96\n'
        'baud: 250000\n'
    )
    hits = _comm_errors(result, 'baud')
    assert hits and hits[0].line_number == 3, [(e.param, e.line_number) for e in result.errors]


def test_api_payload_param_line_survives_into_findings():
    # The UI validates via POST /validate, whose model conversion rebuilds
    # ConfigParams: the param's line_number must ride through, or every API-
    # driven finding collapses back onto the section header line.
    from api.routes import _config_update_to_config_file
    from models.config_models import ConfigUpdate, ParamUpdate, SectionUpdate
    data = ConfigUpdate(
        filename='printer.cfg',
        sections=[SectionUpdate(
            full_header='mcu toolhead', section_type='mcu', section_name='toolhead',
            line_number=1,
            params=[
                ParamUpdate(key='serial', value='', is_commented_out=True, line_number=2),
                ParamUpdate(key='canbus_uuid', value='', line_number=3),
            ],
        )],
    )
    result = validate_config(_config_update_to_config_file(data))
    hits = _comm_errors(result, 'canbus_uuid')
    assert hits and hits[0].line_number == 3, [(e.param, e.line_number) for e in result.errors]


def test_neither_comm_finding_stays_section_anchored():
    # Nothing exists to point AT — the header line is the honest anchor.
    result = _validate('[mcu orphan]\n')
    hits = _comm_errors(result, 'serial')
    assert hits and hits[0].line_number == 1, [(e.param, e.line_number) for e in result.errors]
