"""Firmware version correlation — PURE half of the firmware-status feature.

Compares each DETECTED board's flashed Klipper version (the ``mcu_version``
Klipper already reports on its MCU object) against the Klipper version
INSTALLED/RUNNING on the host (``software_version`` from the UDS ``info``
call, the checkout's ``git describe`` only as fallback), and folds in the
two signals klippy already emits for version trouble:

- ``configfile.warnings`` ``deprecated_mcu_code`` entries ("reflash
  recommended" — status-only, never logged);
- the hard ``state_message`` failures: the protocol error
  (``error_mcu._check_protocol_error`` — its body already lists the per-board
  versions and the culprit boards) and the mcu-connect error
  (``klippy.py`` "MCU error during connect", no version citation).

Design laws (plan 2026-12-17, D6/D7):
- rows exist ONLY for detected devices (scan candidates); undetected /
  profile-only devices get no version row and no last-known storage;
- verdict is ONE enum ``up_to_date | differs | unknown`` end to end —
  ``behind``/``ahead`` are banned, the payload carries no ordering;
- a trailing ``-dirty`` is stripped from BOTH sides before the inequality
  (empirically required: host ``29d4ec2-dirty`` vs board ``29d4ec2``);
- an unresolvable version is ``unknown`` — never a defaulted claim.

The live socket/git collectors live in native_services.py (additive); this
module takes their snapshot as plain data so every join/verdict/severity law
is unit-testable without a printer.
"""
from __future__ import annotations

import re
from typing import Any

from services.device_scan import normalize_flash_device_key  # LF-B4 owner module

# by-id spelling: ``<transport>-<vendor>_<product>_<serial...>`` — the ONLY
# structural form whose vendor token swaps between app and bootloader
# (usb-Klipper_* ↔ usb-katapult_*/usb-canboot_*). Anything that does not
# match this shape has no vendor token and is never collapsible, which is
# what keeps the collapse from sliding into a generic suffix comparison.
_BY_ID_VENDOR_RE = re.compile(r"^(?P<head>.*?/)?(?P<transport>usb|uart|hid|bluez)-(?P<vendor>[^-_]+)_(?P<rest>.*)$")


def _collapse_key(key: str) -> str | None:
    """Vendor-token-stripped comparison key, or None when there is no vendor
    token to collapse (CAN keys, tty paths, VID:PID, …)."""
    match = _BY_ID_VENDOR_RE.match(key)
    if match is None:
        return None
    return (
        f"{(match.group('head') or '').lower()}"
        f"{match.group('transport').lower()}-_{match.group('rest').lower()}"
    )


def _normalize_version(value: Any) -> str:
    version = str(value or "").strip()
    if version.endswith("-dirty"):
        version = version[: -len("-dirty")]
    return version


def version_verdict(mcu_version: Any, host_version: Any) -> str:
    """``up_to_date | differs | unknown`` — equality after -dirty normalisation.

    ``unknown`` when either side is missing: showing nothing is honest, a
    defaulted claim is not.
    """
    board = _normalize_version(mcu_version)
    host = _normalize_version(host_version)
    if not board or not host:
        return "unknown"
    return "up_to_date" if board == host else "differs"


def section_device_key(section: dict[str, Any]) -> str:
    """The join key for one config ``[mcu*]`` section.

    Keyed exclusively through ``normalize_flash_device_key`` — the same
    function the device-key law pins profile lookups to (`flash_targets.py`)
    and the one the frontend mirrors. CAN folds in ``canbus_interface`` so a
    board on can1 matches the scanner's A-L2 ``can1:<uuid>`` value instead of
    silently resolving to the can0 default; everything else (serial by-id
    paths, tty paths, VID:PID) passes through stripped.
    """
    canbus_uuid = str(section.get("canbus_uuid") or "").strip()
    if canbus_uuid:
        interface = str(section.get("canbus_interface") or "").strip() or "can0"
        return normalize_flash_device_key(f"{interface}:{canbus_uuid}")
    return normalize_flash_device_key(str(section.get("serial") or ""))


def _mcu_object_name(name: str) -> str:
    return "mcu" if not name else f"mcu {name}"


# The two hard-fail signatures Klipper writes into state_message. Both are
# case-sensitive on purpose: 'Internal error during connect' (klippy.py
# generic-exception arm) must not be read as the mcu.error connect arm.
_PROTOCOL_ERROR_MARK = "MCU Protocol error"
_CONNECT_ERROR_MARKS = ("MCU error during connect", "Error configuring printer")

# error_mcu._check_protocol_error splits the offending boards out with these
# two headers; the culprit lines live strictly between them.
_UPDATE_SECTION_HEAD = "MCU(s) which should be updated:"
_UPDATED_SECTION_HEAD = "Up-to-date MCU(s):"
_BOARD_LINE_RE = re.compile(r"^(?P<name>[^:]+): Current version (?P<version>\S+)\s*$")


def classify_klipper_error(state: str, state_message: str) -> str | None:
    """'protocol' | 'connect' | None — the MCU-attributable hard fails.

    None means "no MCU signature": shutdown / config error / heater faults
    land on the neutral default arm instead of borrowing red.
    """
    if str(state or "") != "error":
        return None
    message = str(state_message or "")
    if _PROTOCOL_ERROR_MARK in message:
        return "protocol"
    if any(mark in message for mark in _CONNECT_ERROR_MARKS):
        return "connect"
    return None


def parse_protocol_error_boards(state_message: str) -> list[dict[str, str]]:
    """Boards named in the protocol error's "should be updated" section.

    The message already lists every MCU's version (error_mcu.py:116-120);
    attribution parses it rather than inventing a heuristic. Lines are
    ``"<name>: Current version <ver>"`` with short names
    (``mcu_name.split()[-1]``); ``<none>`` means the list is empty. The
    "Up-to-date MCU(s)" section is deliberately excluded.
    """
    message = str(state_message or "")
    start = message.find(_UPDATE_SECTION_HEAD)
    if start < 0:
        return []
    end = message.find(_UPDATED_SECTION_HEAD, start)
    block = message[start + len(_UPDATE_SECTION_HEAD):end if end >= 0 else len(message)]
    boards: list[dict[str, str]] = []
    for raw_line in block.splitlines():
        line = raw_line.strip()
        if not line or line == "<none>":
            continue
        match = _BOARD_LINE_RE.match(line)
        if match is None:
            continue
        boards.append({"name": match.group("name").strip(),
                       "mcu_version": match.group("version").strip()})
    return boards


def enumerate_config_mcus(configs: dict[str, Any]) -> list[dict[str, Any]]:
    """The ``[mcu*]`` sections across an already-resolved set of parsed files.

    Names follow Klipper exactly: object ``'mcu'`` for ``[mcu]``,
    ``'mcu <name>'`` for ``[mcu <name>]`` (``mcu.py``
    ``add_printer_objects``); the SHORT name (what ``get_name()`` returns and
    what protocol-error lines / ``deprecated_mcu_code`` entries cite) rides
    along as ``name``. Commented-out sections and commented-out params are
    invisible, exactly like Klipper's parser. The include-closure walk lives
    in the caller (with glob expansion per D9) — this only consumes.
    """
    sections: list[dict[str, Any]] = []
    seen: set[str] = set()
    for parsed in configs.values():
        for section in getattr(parsed, "sections", []) or []:
            if section.section_type != "mcu" or section.is_commented_out:
                continue
            name = str(section.section_name or "").strip()
            object_name = _mcu_object_name(name)
            if object_name in seen:  # one section, one entry (a redefined
                continue             # header can only be a parse artifact)
            seen.add(object_name)
            sections.append({
                "name": name,
                "object_name": object_name,
                "serial": str(section.get_value("serial") or "").strip(),
                "canbus_uuid": str(section.get_value("canbus_uuid") or "").strip().lower(),
                "canbus_interface": str(section.get_value("canbus_interface") or "").strip(),
            })
    return sections


def match_candidate(candidate: Any, sections: list[dict[str, Any]]) -> dict[str, Any] | None:
    """The config section a scan candidate belongs to, or None.

    Exact key equality first; then the bootloader-spelling collapse — a
    candidate joins a section whose key differs ONLY in the by-id vendor
    token (usb-Klipper_* ↔ usb-katapult_*), never through a generic suffix
    comparison. An empty key never matches: a candidate or section that
    carries no address at all must not join to another one that also
    carries none.
    """
    key = normalize_flash_device_key(str(candidate or ""))
    if not key:
        return None
    for section in sections:
        if section_device_key(section) == key:
            return section
    collapsed = _collapse_key(key)
    if collapsed is not None:
        for section in sections:
            section_key = section_device_key(section)
            if not section_key or section_key == key:
                continue
            if _collapse_key(section_key) == collapsed:
                return section
    return None


def _short_mcu_name(name: str) -> str:
    """What warnings and protocol-error lines cite the MCU by: the bare
    section name, with the primary [mcu] section spelled 'mcu'
    (get_name() for the anonymous primary object)."""
    return name or "mcu"


def build_firmware_status(snapshot: dict[str, Any]) -> dict[str, Any]:
    """Fold one live snapshot into the wire payload (pure; no I/O).

    Snapshot fields: ``state``/``state_message`` (klippy), ``host_version``,
    ``mcu_versions`` (object name -> reported version), ``warnings``
    (raw ``configfile.warnings`` entries), ``config_mcus`` (from
    ``enumerate_config_mcus``), ``candidates`` (scan device values).

    Severity law (plan D6, deliberate about what red MEANS):
    - red: a version-attributable hard fail (protocol error naming this
      board as culprit, or any connect error — its "not responding" board
      has no version to gate on, so red is unconditional there);
    - yellow: ``deprecated_mcu_code`` warning, or ``differs`` while klippy
      still runs — the "reflash recommended" class;
    - green: klippy ready AND every detected row ``up_to_date`` with no
      deprecation — the ONLY shape that greens the Flash button;
    - neutral: everything else. Never green while klippy is down.
    """
    state = str(snapshot.get("state") or "")
    state_message = str(snapshot.get("state_message") or "")
    host_version = str(snapshot.get("host_version") or "")
    mcu_versions = snapshot.get("mcu_versions") or {}
    warnings = snapshot.get("warnings") or []
    config_mcus = snapshot.get("config_mcus") or []
    candidates = snapshot.get("candidates") or []

    error_kind = classify_klipper_error(state, state_message)
    deprecation_entries = [
        entry for entry in warnings
        if isinstance(entry, dict) and entry.get("type") == "deprecated_mcu_code"
    ]
    culprit = (
        [board["name"] for board in parse_protocol_error_boards(state_message)]
        if error_kind == "protocol" else []
    )

    boards: list[dict[str, Any]] = []
    seen_keys: set[str] = set()
    for candidate in candidates:
        key = normalize_flash_device_key(str(candidate or ""))
        if not key or key in seen_keys:  # same board scanned twice under two
            continue                      # spellings folds to one row
        seen_keys.add(key)
        section = match_candidate(candidate, config_mcus)
        short = _short_mcu_name(str(section.get("name") or "")) if section else ""
        object_name = _mcu_object_name(str(section.get("name") or "")) if section else ""
        mcu_version = str(mcu_versions.get(object_name, "")) if section else ""
        verdict = version_verdict(mcu_version, host_version)
        deprecations = [
            str(entry.get("message") or "") for entry in deprecation_entries
            if str(entry.get("mcu") or "") == short
        ] if section else []

        note = None
        if error_kind == "protocol":
            if short and short in culprit:
                severity = "red"
            elif not culprit and verdict != "up_to_date":
                # klippy's '<none>' arm (error_mcu.py) legitimately yields
                # no named culprits — a row whose version does not PROVE a
                # match is implicated; a row that proves up_to_date keeps
                # the honest fact (printer-global red is the payload's).
                severity = "red"
            else:
                severity = "neutral"
        elif error_kind == "connect":
            # Connect errors carry no per-board attribution (klippy's
            # message names no boards), so the ONLY per-row signal is the
            # unreadable version. Boards that DID identify keep their
            # honest verdicts — tinting them would make a healthy board's
            # chip lie; printer-global red lives on payload severity.
            if not mcu_version:
                severity = "red"  # "not responding, version unreadable"
                note = "unresponsive"
            else:
                severity = "neutral"
        elif state == "ready":
            if deprecations or verdict == "differs":
                severity = "yellow"
            elif verdict == "up_to_date":
                severity = "green"
            else:
                severity = "neutral"  # unknown shows nothing, tints nothing
        else:
            severity = "neutral"
        boards.append({
            "device": str(candidate),
            "mcu_name": object_name,
            "verdict": verdict,
            "mcu_version": mcu_version,
            "severity": severity,
            "note": note,
            "deprecations": deprecations,
        })

    if error_kind:
        severity = "red"
    elif state == "ready":
        if deprecation_entries or any(row["verdict"] == "differs" for row in boards):
            severity = "yellow"
        elif boards and all(row["verdict"] == "up_to_date" for row in boards) and not (
                snapshot.get("scan_error") or snapshot.get("config_error")):
            # Vacuous green banned at every door: an all-clear claim needs
            # an all-clear DETECTION — zero rows (nothing scanned), a
            # failed scan, or a failed config read cannot green the button.
            severity = "green"
        else:
            severity = "neutral"
    else:
        severity = "neutral"

    return {
        "host_version": host_version,
        "severity": severity,
        "error": error_kind,
        "culprit": culprit,
        "boards": boards,
    }
