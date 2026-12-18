"""Pure correlation module tests — backend/services/firmware_status.py.

No sockets, no subprocesses, no filesystem beyond tmp_path. The live
collectors are pinned separately (monkeypatched _send_klipper_request) in
test_firmware_status_collectors.py; the route in test_firmware_status_route.py.

Verdict law (plan D6): the board's `mcu_version` vs the host's running
`software_version`, with a trailing `-dirty` stripped from BOTH sides before
the inequality — empirically required (this host reports '29d4ec2-dirty'
while the board reports '29d4ec2'; klippy appends -dirty for a modified tree,
the firmware build's `git describe --dirty` never sees untracked files).
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from services.firmware_status import (  # noqa: E402
    build_firmware_status,
    classify_klipper_error,
    enumerate_config_mcus,
    parse_protocol_error_boards,
    match_candidate,
    section_device_key,
    version_verdict,
)


def test_host_dirty_tree_against_clean_board_is_up_to_date():
    # The live-verified asymmetry on this host: 29d4ec2-dirty vs 29d4ec2.
    assert version_verdict('29d4ec2', '29d4ec2-dirty') == 'up_to_date'


def test_board_dirty_against_clean_host_is_up_to_date():
    assert version_verdict('29d4ec2-dirty', '29d4ec2') == 'up_to_date'


def test_tagged_describe_forms_normalize_on_both_sides():
    assert version_verdict('v0.12.0-38-g29d4ec2', 'v0.12.0-38-g29d4ec2-dirty') == 'up_to_date'


def test_real_inequality_is_differs_not_behind_or_ahead():
    # Single enum end to end: behind/ahead are BANNED (payload carries no ordering).
    assert version_verdict('9a0b1c2', '29d4ec2-dirty') == 'differs'


def test_missing_version_on_either_side_is_unknown_not_a_defaulted_claim():
    assert version_verdict('', '29d4ec2') == 'unknown'
    assert version_verdict('29d4ec2', '') == 'unknown'
    assert version_verdict(None, '29d4ec2') == 'unknown'


# ── device ↔ config-section join (normalize_flash_device_key law) ─────────

def _section(name='', serial='', canbus_uuid='', canbus_interface=''):
    return {'name': name, 'serial': serial, 'canbus_uuid': canbus_uuid,
            'canbus_interface': canbus_interface}


def test_serial_section_key_is_the_serial_stripped():
    assert section_device_key(_section(serial='/dev/serial/by-id/usb-Klipper_x-if00')) \
        == '/dev/serial/by-id/usb-Klipper_x-if00'


def test_bare_can_uuid_key_matches_bare_and_can0_prefixed_candidates():
    key = section_device_key(_section(canbus_uuid='AABBCCDDEEFF'))
    # The normalizer lowercases and pins the default bus, so both candidate
    # spellings (_can_candidate_value emits bare on can0) fold to one key.
    assert key == 'can0:aabbccddeeff'
    sections = [_section(canbus_uuid='AABBCCDDEEFF')]
    assert match_candidate('AABBCCDDEEFF', sections) is not None
    assert match_candidate('can0:aabbccddeeff', sections) is not None
    assert match_candidate('can1:aabbccddeeff', sections) is None


def test_non_default_canbus_interface_joins_its_prefixed_candidate():
    # A-L2 parity: the scanner carries a non-default bus IN the value, so the
    # section key must fold in canbus_interface or the join silently misses.
    sections = [_section(canbus_uuid='aabbccddeeff', canbus_interface='can1')]
    assert match_candidate('can1:aabbccddeeff', sections) is not None
    assert match_candidate('aabbccddeeff', sections) is None


def test_serial_candidate_joins_the_exact_key():
    sections = [_section(serial='/dev/ttyACM0')]
    assert match_candidate('/dev/ttyACM0', sections) is not None
    assert match_candidate('/dev/ttyUSB0', sections) is None


# ── bootloader-spelling collapse (usb-Klipper_* ↔ usb-katapult_*) ─────────

def test_katapult_spelled_candidate_joins_the_klipper_spelled_section():
    # Same physical board enumerated in bootloader mode: the ONLY difference
    # is the vendor token, so the row still resolves its [mcu] section.
    sections = [_section(serial='/dev/serial/by-id/usb-Klipper_stm32f446xx_123-if00')]
    assert match_candidate(
        '/dev/serial/by-id/usb-katapult_stm32f446xx_123-if00', sections) is not None
    assert match_candidate(
        '/dev/serial/by-id/usb-canboot_stm32f446xx_123-if00', sections) is not None


def test_collapse_never_becomes_a_generic_suffix_comparison():
    # A different board serial is a different board — no join.
    sections = [_section(serial='/dev/serial/by-id/usb-Klipper_stm32f446xx_123-if00')]
    assert match_candidate(
        '/dev/serial/by-id/usb-Klipper_stm32f446xx_999-if00', sections) is None
    # A different product is a different board — no join.
    assert match_candidate(
        '/dev/serial/by-id/usb-Klipper_rp2040_123-if00', sections) is None
    # A CAN key never collapses onto a USB path (or vice versa).
    can = [_section(canbus_uuid='aabbccddeeff')]
    assert match_candidate('/dev/serial/by-id/usb-Klipper_aabbccddeeff-if00', can) is None


def test_exact_match_wins_over_the_collapse():
    # Two sections spelling one board differently: the exact spelling joins
    # to its own section, not to whichever collapse matched first.
    sections = [
        _section(name='', serial='/dev/serial/by-id/usb-Klipper_stm32f446xx_123-if00'),
        _section(name='boot', serial='/dev/serial/by-id/usb-katapult_stm32f446xx_123-if00'),
    ]
    joined = match_candidate('/dev/serial/by-id/usb-katapult_stm32f446xx_123-if00', sections)
    assert joined is sections[1]


# ── [mcu*] enumeration from parsed config files ───────────────────────────

from parser.config_parser import parse_config  # noqa: E402


def test_enumerates_primary_and_named_mcus_with_the_mcu_name_key_law():
    # Object names mirror Klipper: 'mcu' for [mcu], 'mcu <name>' for
    # [mcu <name>] (mcu.py add_printer_objects); short names are what the
    # protocol-error lines and warning entries cite (mcu_name.split()[-1]).
    text = (
        "[mcu]\n"
        "serial: /dev/serial/by-id/usb-Klipper_stm32g070-board-if00\n"
        "[mcu rpi]\n"
        "serial: /tmp/klipper_host_mcu\n"
        "[mcu toolboard]\n"
        "canbus_uuid: aabbccddeeff\n"
    )
    configs = {'printer.cfg': parse_config(text, 'printer.cfg')}
    sections = enumerate_config_mcus(configs)
    by_name = {s['name']: s for s in sections}
    assert by_name['']['object_name'] == 'mcu'
    assert by_name['rpi']['object_name'] == 'mcu rpi'
    assert by_name['toolboard']['object_name'] == 'mcu toolboard'
    assert by_name['rpi']['serial'] == '/tmp/klipper_host_mcu'
    assert section_device_key(by_name['toolboard']) == 'can0:aabbccddeeff'


def test_commented_out_mcu_sections_and_params_are_not_enumerated():
    text = (
        "#[mcu hidden]\n"
        "#serial: /dev/ttyACM9\n"
        "[mcu]\n"
        "#serial: /dev/ttyACM0\n"
        "serial: /dev/ttyACM1\n"
    )
    configs = {'printer.cfg': parse_config(text, 'printer.cfg')}
    sections = enumerate_config_mcus(configs)
    assert [s['name'] for s in sections] == ['']
    assert sections[0]['serial'] == '/dev/ttyACM1'


def test_sections_from_every_supplied_file_are_enumerated():
    # The include closure walk feeds this — a [mcu] in an included file is
    # as real as one in printer.cfg (D9's whole point).
    main = parse_config("[include cfg/*.cfg]\n[mcu]\nserial: /dev/ttyACM0\n", 'printer.cfg')
    child = parse_config("[mcu sb]\nserial: /dev/ttyUSB0\n", 'cfg/sb.cfg')
    sections = enumerate_config_mcus({'printer.cfg': main, 'cfg/sb.cfg': child})
    assert sorted(s['name'] for s in sections) == ['', 'sb']


# ── state_message error classification + culprit attribution ──────────────

def _protocol_error_message(host_version, update_boards, updated_boards):
    # Assembled exactly like error_mcu._check_protocol_error:116-122.
    def lines(boards):
        return [f"{n}: Current version {v}" for n, v in boards] or ['<none>']
    parts = [
        'MCU Protocol error',
        '\nThis is frequently caused by running an older version of the\n'
        'firmware on the MCU(s). Fix by recompiling and flashing the\nfirmware.\n',
        f'Your Klipper version is: {host_version}',
        'MCU(s) which should be updated:',
        *lines(update_boards),
        'Up-to-date MCU(s):',
        *lines(updated_boards),
        '\nOnce the underlying issue is corrected, use the "RESTART"\n'
        'command to reload the config and restart the host software.\n',
        'Sequence error in data stream',
    ]
    return '\n'.join(parts)


def test_protocol_error_is_classified_and_its_culprits_parsed():
    msg = _protocol_error_message('29d4ec2-dirty', [('mcu', '9a0b1c2')], [('rpi', '29d4ec2')])
    assert classify_klipper_error('error', msg) == 'protocol'
    # Only the "should be updated" section names culprits — the up-to-date
    # list must NOT leak into them.
    assert parse_protocol_error_boards(msg) == [{'name': 'mcu', 'mcu_version': '9a0b1c2'}]


def test_protocol_error_none_arm_yields_no_boards():
    msg = _protocol_error_message('29d4ec2', [], [('mcu', '29d4ec2')])
    assert classify_klipper_error('error', msg) == 'protocol'
    assert parse_protocol_error_boards(msg) == []


def test_connect_error_signature_in_both_shapes():
    # Pre-replacement: klippy._set_state('MCU error during connect').
    # Post-replacement: error_mcu writes details['error'] + message whose
    # tail is 'Error configuring printer'.
    assert classify_klipper_error('error', 'MCU error during connect') == 'connect'
    assert classify_klipper_error(
        'error',
        "Unable to connect\nOnce the underlying issue is corrected, use the\n"
        '"FIRMWARE_RESTART" command ...\nError configuring printer\n') == 'connect'


def test_non_mcu_errors_are_not_mcu_attributable():
    assert classify_klipper_error('shutdown', 'Heater heater did not reach target temp\nPrinter is shutdown') is None
    assert classify_klipper_error('error', 'Config error\nPrinter is halted') is None
    # Case-sensitive law: 'Internal error during connect' is the generic
    # exception arm (klippy.py:154-158), NOT the mcu.error connect arm.
    assert classify_klipper_error('error', 'Internal error during connect: boom\nPrinter is halted') is None


def test_ready_state_is_never_an_error_signature():
    assert classify_klipper_error('ready', 'Printer is ready') is None


# ── build_firmware_status: rows, severity law, culprit ────────────────────

def _snapshot(**over):
    base = {
        'state': 'ready',
        'state_message': 'Printer is ready',
        'host_version': '29d4ec2-dirty',
        'mcu_versions': {'mcu': '29d4ec2'},
        'warnings': [],
        'config_mcus': [_section(name='', serial='/dev/ttyACM0')],
        'candidates': ['/dev/ttyACM0'],
    }
    return {**base, **over}


def test_happy_path_is_green_with_version_resolved_row():
    payload = build_firmware_status(_snapshot())
    assert payload['host_version'] == '29d4ec2-dirty'
    assert payload['severity'] == 'green'
    assert payload['culprit'] == []
    [row] = payload['boards']
    assert row['device'] == '/dev/ttyACM0'
    assert row['mcu_name'] == 'mcu'
    assert row['mcu_version'] == '29d4ec2'
    assert row['verdict'] == 'up_to_date'
    assert row['severity'] == 'green'


def test_differs_while_klipper_runs_is_yellow_on_board_and_printer():
    payload = build_firmware_status(_snapshot(mcu_versions={'mcu': '9a0b1c2'}))
    assert payload['severity'] == 'yellow'
    assert payload['boards'][0]['verdict'] == 'differs'
    assert payload['boards'][0]['severity'] == 'yellow'


def test_deprecation_warning_is_yellow_even_with_versions_matching():
    payload = build_firmware_status(_snapshot(warnings=[{
        'type': 'deprecated_mcu_code', 'mcu': 'mcu', 'feature': 'STEPPER_STEP_BOTH_EDGE',
        'message': "MCU 'mcu' has deprecated code (it is missing feature 'STEPPER_STEP_BOTH_EDGE').",
    }]))
    assert payload['severity'] == 'yellow'
    assert payload['boards'][0]['severity'] == 'yellow'
    assert payload['boards'][0]['deprecations'] == [
        "MCU 'mcu' has deprecated code (it is missing feature 'STEPPER_STEP_BOTH_EDGE')."
    ]
    # A runtime_warning entry is not a deprecation and must not tint anything.
    clean = build_firmware_status(_snapshot(warnings=[{'type': 'runtime_warning', 'message': 'x'}]))
    assert clean['severity'] == 'green'


def test_connect_error_is_red_unconditionally_and_flags_the_unresponsive_row():
    # The intersection 'connect error AND version resolvable' is EMPTY by
    # construction (a board that never connects never identifies), so red
    # must not be gated on a version.
    payload = build_firmware_status(_snapshot(
        state='error',
        state_message='MCU error during connect\nError configuring printer',
        mcu_versions={},
    ))
    assert payload['severity'] == 'red'
    [row] = payload['boards']
    assert row['verdict'] == 'unknown'
    assert row['severity'] == 'red'
    assert row['note'] == 'unresponsive'


def test_protocol_error_marks_only_the_named_culprit_red():
    msg = _protocol_error_message('29d4ec2-dirty', [('rpi', '9a0b1c2')], [('mcu', '29d4ec2')])
    payload = build_firmware_status(_snapshot(
        state='error', state_message=msg,
        mcu_versions={'mcu': '29d4ec2', 'mcu rpi': '9a0b1c2'},
        config_mcus=[_section(name='', serial='/dev/ttyACM0'),
                     _section(name='rpi', serial='/tmp/klipper_host_mcu')],
        candidates=['/dev/ttyACM0', '/tmp/klipper_host_mcu'],
    ))
    assert payload['severity'] == 'red'
    assert payload['culprit'] == ['rpi']
    rows = {r['device']: r for r in payload['boards']}
    assert rows['/tmp/klipper_host_mcu']['severity'] == 'red'
    assert rows['/tmp/klipper_host_mcu']['verdict'] == 'differs'
    # The healthy board is NOT painted red, and while klippy is down a
    # matching version is NOT all-clear green either (never green while down).
    assert rows['/dev/ttyACM0']['severity'] == 'neutral'


def test_shutdown_without_mcu_signature_lands_on_the_neutral_default_arm():
    payload = build_firmware_status(_snapshot(
        state='shutdown', state_message='Heater heater did not reach target temp'))
    assert payload['severity'] == 'neutral'
    assert payload['boards'][0]['severity'] == 'neutral'


def test_rows_exist_only_for_detected_devices():
    # config has [mcu] + [mcu sb]; the scan only sees the [mcu] board →
    # exactly one row (D7: no row, no version display for the undetected one).
    payload = build_firmware_status(_snapshot(
        mcu_versions={'mcu': '29d4ec2', 'mcu sb': '9a0b1c2'},
        config_mcus=[_section(name='', serial='/dev/ttyACM0'),
                     _section(name='sb', serial='/dev/ttyUSB7')],
        candidates=['/dev/ttyACM0'],
    ))
    assert [r['device'] for r in payload['boards']] == ['/dev/ttyACM0']
    # A stale board the scan does NOT see must not tint the printer either.
    assert payload['severity'] == 'green'


def test_detected_device_without_a_matching_mcu_section_is_unknown_and_shows_nothing():
    payload = build_firmware_status(_snapshot(candidates=['/dev/ttyACM0', '123456789abc']))
    rows = {r['device']: r for r in payload['boards']}
    assert rows['123456789abc']['verdict'] == 'unknown'
    assert rows['123456789abc']['mcu_version'] == ''
    assert rows['123456789abc']['severity'] == 'neutral'
    # The other board is still green — an unrelated stick does not tint it.
    assert rows['/dev/ttyACM0']['severity'] == 'green'


def test_no_candidates_yields_no_rows_but_still_host_level_severity():
    payload = build_firmware_status(_snapshot(candidates=[], state='shutdown',
                                              state_message='Printer is shutdown'))
    assert payload['boards'] == []
    assert payload['severity'] == 'neutral'


def test_duplicate_candidate_spellings_fold_to_one_row():
    payload = build_firmware_status(_snapshot(
        config_mcus=[_section(name='', serial='aabbccddeeff')],
        candidates=['aabbccddeeff', 'can0:aabbccddeeff'],
        mcu_versions={'mcu': '29d4ec2'},
    ))
    assert len(payload['boards']) == 1


def test_source_error_never_allows_the_all_clear_green():
    # Vacuous green is a lie: "all detected boards up to date" is only a
    # claim when the detection itself did not fail.
    assert build_firmware_status(_snapshot())['severity'] == 'green'
    degraded = build_firmware_status({**_snapshot(), 'scan_error': 'checkout not found'})
    assert degraded['severity'] == 'neutral'
    config_degraded = build_firmware_status({**_snapshot(), 'config_error': 'boom'})
    assert config_degraded['severity'] == 'neutral'
    # Yellow facts survive an unrelated source error — a known deprecation
    # is a known deprecation even if the scan died.
    deprecating = build_firmware_status({
        **_snapshot(), 'scan_error': 'x',
        'warnings': [{'type': 'deprecated_mcu_code', 'mcu': 'mcu', 'message': 'reflash'}],
    })
    assert deprecating['severity'] == 'yellow'


def test_payload_names_the_error_kind_so_the_ui_picks_its_callout():
    # 'protocol' and 'connect' need DIFFERENT remediation copy (reflash the
    # culprit vs. check the unresponsive board), so the kind rides the wire.
    assert build_firmware_status(_snapshot())['error'] is None
    protocol = build_firmware_status(_snapshot(
        state='error',
        state_message=_protocol_error_message('29d4ec2', [('mcu', '9a0b1c2')], [])))
    assert protocol['error'] == 'protocol'
    connect = build_firmware_status(_snapshot(
        state='error', state_message='MCU error during connect'))
    assert connect['error'] == 'connect'




# ── Round-1 review pins: per-row behaviour while klippy is hard down ──────

def test_connect_error_two_boards_flags_only_the_unresponsive_row():
    # Design pin (review round 1): while klippy cannot reach ONE board, the
    # boards that DID identify keep their honest version verdicts — a
    # healthy board's chip claiming "version mismatch" would be a lie. The
    # printer-global red lives on the payload severity (unconditional on
    # the connect signature); the per-row signal is the unreadable version.
    payload = build_firmware_status(_snapshot(
        state='error',
        state_message='MCU error during connect\nError configuring printer',
        config_mcus=[_section(name='', serial='/dev/ttyACM0'),
                     _section(name='sb', canbus_uuid='4d426c524230')],
        candidates=['/dev/ttyACM0', 'can0:4d426c524230'],
        mcu_versions={'mcu': '29d4ec2'},
    ))
    assert payload['severity'] == 'red'
    assert payload['error'] == 'connect'
    assert payload['culprit'] == []  # connect errors name no boards
    rows = {row['device']: row for row in payload['boards']}
    assert rows['/dev/ttyACM0']['severity'] == 'neutral'
    assert rows['/dev/ttyACM0']['verdict'] == 'up_to_date'
    assert rows['/dev/ttyACM0']['note'] is None
    assert rows['can0:4d426c524230']['severity'] == 'red'
    assert rows['can0:4d426c524230']['note'] == 'unresponsive'


def test_protocol_error_without_named_culprit_reds_unproven_rows():
    # klippy prints the '<none>' placeholder when its update list is empty
    # (error_mcu.py) — culprit attribution is then legitimately empty.
    # Leaving EVERY row neutral while the printer sits protocol-erroring
    # is useless: any row whose version does not PROVE a match is treated
    # as implicated; a row that proves up_to_date keeps the honest fact.
    msg = _protocol_error_message('29d4ec2-dirty', [], [('mcu', '29d4ec2')])
    payload = build_firmware_status(_snapshot(
        state='error', state_message=msg,
        config_mcus=[_section(name='', serial='/dev/ttyACM0'),
                     _section(name='sb', serial='/dev/ttyUSB1')],
        candidates=['/dev/ttyACM0', '/dev/ttyUSB1'],
        mcu_versions={'mcu': '29d4ec2'},  # sb never identified
    ))
    assert payload['severity'] == 'red'
    assert payload['error'] == 'protocol'
    assert payload['culprit'] == []
    rows = {row['device']: row for row in payload['boards']}
    assert rows['/dev/ttyACM0']['severity'] == 'neutral'
    assert rows['/dev/ttyACM0']['verdict'] == 'up_to_date'
    assert rows['/dev/ttyUSB1']['severity'] == 'red'
    assert rows['/dev/ttyUSB1']['verdict'] == 'unknown'


def test_deprecation_entry_names_the_short_mcu_name_and_tints_its_row():
    # Klipper stores deprecations keyed by MCU.get_name() — the SHORT name
    # ('sb', not 'mcu sb'): mcu.py strips the 'mcu ' prefix at init.
    payload = build_firmware_status(_snapshot(
        config_mcus=[_section(name='', serial='/dev/ttyACM0'),
                     _section(name='sb', serial='/dev/ttyUSB1')],
        candidates=['/dev/ttyACM0', '/dev/ttyUSB1'],
        mcu_versions={'mcu': '29d4ec2', 'mcu sb': '29d4ec2'},
        warnings=[{'type': 'deprecated_mcu_code', 'mcu': 'sb',
                   'message': 'Deprecated constant FREQ used by sb',
                   'feature': 'FREQ'}],
    ))
    assert payload['severity'] == 'yellow'
    rows = {row['device']: row for row in payload['boards']}
    assert rows['/dev/ttyUSB1']['severity'] == 'yellow'
    assert rows['/dev/ttyUSB1']['deprecations'] == ['Deprecated constant FREQ used by sb']
    assert rows['/dev/ttyACM0']['severity'] == 'green'
    assert rows['/dev/ttyACM0']['deprecations'] == []


def test_firmware_status_no_rows_never_claims_green():
    # Vacuous green banned at every door: ready + NO candidate rows (no
    # device= params, or a scan that detected nothing) has checked nothing
    # — an all-clear claim needs at least one all-clear board.
    payload = build_firmware_status(_snapshot(
        state="ready", state_message="Printer is ready",
        host_version="29d4ec2", mcu_versions={},
        config_mcus=[], candidates=[],
    ))
    assert payload["boards"] == []
    assert payload["severity"] == "neutral"
