"""Transport scanners, device candidates and flash capabilities (dfu/lsusb/serial/CAN/katapult); split out of flash_targets.py (LF-B4)."""
from __future__ import annotations

import re
import subprocess
from pathlib import Path
from typing import Any

import services.flash_targets as flash_targets
from services import kconfig_io
from services.native_services import (
    _query_moonraker_klippy_state,
    _query_moonraker_print_status,
    get_default_config_path,
    klipper_service_state,
    list_can_interfaces,
    list_uart_devices,
    list_usb_serial_devices,
    load_settings,
    query_canbus_uuids,
)
from parser.config_parser import parse_config_file


def _append_flash_device_candidate(
    candidates: list[dict[str, str]],
    seen_values: set[str],
    value: str,
    label: str,
    *,
    transport: str | None = None,
    interface: str | None = None,
    preferred_flash_method: str | None = None,
    mode: str | None = None,
) -> None:
    normalized_value = value.strip()
    if not normalized_value or normalized_value in seen_values:
        return
    seen_values.add(normalized_value)
    candidate = {
        "value": normalized_value,
        "label": label.strip() or normalized_value,
    }
    if transport:
        candidate["transport"] = transport
    if interface:
        candidate["interface"] = interface.strip()
    if preferred_flash_method:
        candidate["preferred_flash_method"] = preferred_flash_method
    if mode:
        candidate["mode"] = mode
    candidates.append(candidate)


def _first_device_candidate(candidates: list[dict[str, str]], transport: str | None = None) -> str:
    for candidate in candidates:
        if transport is not None and candidate.get("transport") != transport:
            continue
        value = candidate.get("value", "").strip()
        if value:
            return value
    return ""


def _parse_can_flash_device(value: str, default_interface: str = "can0") -> tuple[str, str] | None:
    match = flash_targets._CAN_UUID_RE.fullmatch(value.strip())
    if match is None:
        return None
    interface = (match.group("interface") or default_interface).strip() or default_interface
    uuid = match.group("uuid").lower()
    return interface, uuid


def normalize_flash_device_key(device: str) -> str:
    """One canonical spelling per device, for keying profile lookups.

    The scanner emits CAN candidates as `can0:<uuid>` while the planner
    also accepts a bare 12-hex UUID (both route through
    `_parse_can_flash_device`) — keying a store on the raw string would
    fork one board into two entries. Everything non-CAN (serial paths,
    VID:PID pairs) passes through stripped, untouched. The frontend
    mirrors this rule in `utils/flashWizard.ts normalizeDeviceKey` —
    change it here first.
    """
    value = str(device or "").strip()
    parsed = _parse_can_flash_device(value)
    if parsed is not None:
        interface, uuid = parsed
        return f"{interface}:{uuid}"
    return value


def _is_usb_id(value: str) -> bool:
    return flash_targets._USB_ID_RE.fullmatch(value.strip()) is not None


def _flash_device_unsafe_error(device: str) -> str | None:
    """Error when a flash device string is unsafe to interpolate into a
    make command line (``FLASH_DEVICE=...``), else None.

    A-S1 (PR #55 round 2): the make_flash method and the dfu-util resolve
    preview both put the request-supplied device into a make invocation,
    and Klipper's Makefile expands it through make's variable machinery
    (``$(shell ...)`` runs at expansion time) and the recipe shell. Every
    legitimate device shape fits _MAKE_FLASH_DEVICE_ALLOWED_RE; anything
    else is rejected before any method builds a command from it.
    """
    if not device or flash_targets._MAKE_FLASH_DEVICE_ALLOWED_RE.fullmatch(device.strip()):
        return None
    return (
        "The flash device name contains characters that cannot be passed "
        "to make safely — allowed: letters, digits, and . _ / : - + = @."
    )


def _serial_device_mode(device_value: str) -> str | None:
    """Classify a serial device by the USB manufacturer in its by-id name.

    Klipper's USB CDC advertises "Klipper"; Katapult/canboot advertise
    "katapult"/"canboot" (klipper/klipper src/generic/usb_cdc.c:141 vs
    katapult src/generic/usb_cdc.c:136). This says which application the
    board is RUNNING right now — NOT whether a bootloader is installed:
    a board with Katapult flashes still enumerates as usb-Klipper_* while
    Klipper runs. Display/advisory only (D6); unknown → None (key absent).
    """
    name = Path(str(device_value or "").strip()).name.lower()
    if name.startswith("usb-klipper_"):
        return "app"
    if name.startswith("usb-katapult_") or name.startswith("usb-canboot_"):
        return "bootloader"
    return None


def _is_raw_uart_device(device_value: str) -> bool:
    """True when the serial device is (or plausibly is) a raw UART.

    Command-shape decision — unlike the display-only mode field (D6), this
    gates the `flashtool -r` entry step: raw UART app-mode flashes need it
    (`-f` alone never sends SERIAL_BL_REQ), genuine USB-CDC MCUs are entered
    by `-f` itself (DTR@1200). Only two signals prove a CDC MCU:
    the known by-id MCU names (usb-Klipper_*, usb-katapult_*, usb-canboot_*
    — NOT bridge adapters like usb-1a86_CH340/usb-10c4_CP210x, which are
    raw UART behind a USB serial chip) and bare ttyACM ports (cdc-acm binds
    only real USB CDC devices; bridges land on ttyUSB). by-path names carry
    `-usb-` for BRIDGES too and cannot prove CDC, so they fall through.
    Everything unrecognized defaults to raw: `-r` is idempotent against a
    board already in its bootloader, so over-preparing is the safe error.
    """
    raw = str(device_value or "").strip()
    if _serial_device_mode(raw) is not None:
        return False
    return not Path(raw).name.lower().startswith("ttyacm")


def _print_guard_value(print_status: dict[str, Any] | None = None) -> str:
    """Classify the Moonraker print state for guard decisions.

    'printing' blocks a flash; 'ok' lets it pass; 'unreadable' means the
    state COULD NOT BE READ (401/403/5xx/empty/unknown per PR #48 mapping,
    or Moonraker unreachable) — never presented as a fake "not printing".
    """
    status = _query_moonraker_print_status(timeout=1.0) if print_status is None else print_status
    if status.get("is_printing"):
        return "printing"
    state = status.get("print_state")
    if state == "unknown" or state is None or status.get("moonraker_auth_required"):
        return "unreadable"
    return "ok"


def _print_recheck_before_stop() -> tuple[str | None, str | None]:
    """Re-read print state immediately before Klipper is stopped.

    The plan-time guard only covers the instant of the POST; a print that
    starts between confirmation and the stop must abort the job. Returns
    (error, log_line): error set when a print started after confirmation;
    log_line set when the state is unreadable and the flash proceeds
    blind, so the job log records the skip.
    """
    status = _query_moonraker_print_status(timeout=1.0)
    if status.get("is_printing"):
        return ("A print started after the flash was confirmed — aborting before Klipper is stopped.", None)
    if _print_guard_value(status) == "unreadable":
        return (None, "Print state could not be read before stopping Klipper — continuing the flash.")
    return (None, None)


def _is_klipper_stop_command(command: list[str]) -> bool:
    # The user-level stop step (stop_klipper_port_holder.py) is a Klipper
    # stop too — the pre-stop print recheck and the stopping_klipper row
    # must fire for it exactly as for the systemctl shape.
    if any(Path(str(token)).name == flash_targets._STOP_PORT_HOLDER_SCRIPT_NAME for token in command):
        return True
    # The unit name is env-configurable (KWC_KLIPPER_SERVICE), so match the
    # bare unit or a dotted instance spelling — an override like
    # 'klipper.service' must not silently disable the pre-stop recheck.
    return (
        "systemctl" in command
        and "stop" in command
        and any(str(token).split(".", 1)[0] == "klipper" for token in command)
    )


def _can_application_mode(application: str | None) -> str | None:
    """Map flashtool -q's Application field to a display mode.

    Upstream only ever prints Klipper, Katapult or Unknown; anything else
    (incl. Unknown / a failed query) omits the key.
    """
    normalized = (application or "").strip().lower()
    if normalized == "klipper":
        return "app"
    if normalized == "katapult":
        return "bootloader"
    return None


def _can_interface_precheck_error(interface: str) -> str | None:
    """Reject a CAN flash when the interface is missing, down or bitrate-less.

    flashtool swallows CAN send errors (``_do_can_send`` catches socket.error
    and closes), so a down/wrong-bitrate interface would otherwise "succeed"
    without a single frame reaching the bus.
    """
    interfaces = {
        str(item.get("name") or "").strip(): item
        for item in list_can_interfaces()
        if isinstance(item, dict)
    }
    info = interfaces.get(interface)
    if info is None:
        return f"CAN interface {interface} was not found — bring it up before flashing."
    state = str(info.get("state") or "unknown").strip() or "unknown"
    bitrate = info.get("bitrate")
    if state != "up" or bitrate is None:
        bitrate_label = str(bitrate) if bitrate is not None else "unknown"
        return (
            f"CAN interface {interface} is {state} (bitrate {bitrate_label}) — "
            "bring the interface up before flashing."
        )
    return None


def _flashtool_version_warnings(script_path: Path) -> list[str]:
    """Warn (never block) when the flashtool predates the bridge hand-off.

    Usable-CAN support is ancient (2023-07), but the bridge → serial
    re-dispatch only arrived in Katapult b22330e (2025-03). Hard-failing old
    checkouts would regress demonstrably working plain-CAN flashes, so this
    is a job-log warning only.
    """
    try:
        script_text = script_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if "is_usb_can_bridge" in script_text:
        return []
    return [
        "WARNING: this flash tool predates 2025-03 (Katapult b22330e): "
        "USB-CAN-bridge boards may need a Katapult upgrade; plain CAN nodes unaffected."
    ]


def _bootloader_flash_device_ids() -> set[str]:
    """Boot-mode USB ids currently on the bus (best effort, dfu-util/lsusb)."""
    try:
        candidates = list(_dfu_flash_device_candidates()) + list(_rp2040_usb_flash_device_candidates())
    except Exception:  # pragma: no cover - defensive: a probe must never crash a job
        return set()
    ids = set()
    for candidate in candidates:
        value = str(candidate.get("value") or "").strip().lower()
        if value in {"0483:df11", "2e8a:0003"}:
            ids.add(value)
    return ids


def _serial_flash_device_candidates() -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()
    represented_paths: set[str] = set()

    for device in list_usb_serial_devices():
        device_path = str(device.get("path", "")).strip()
        device_value = str(device.get("by_id") or device_path).strip()
        description = str(device.get("description") or Path(device_value or device_path).name).strip()
        if device_path:
            represented_paths.add(device_path)
        label = f"USB serial: {description}"
        if device_path and device_path != device_value:
            label = f"{label} ({device_path})"
        _append_flash_device_candidate(
            candidates,
            seen_values,
            device_value,
            label,
            transport="serial",
            preferred_flash_method=flash_targets._FLASH_METHOD_FLASHTOOL,
            mode=_serial_device_mode(device_value),
        )

    for device in list_uart_devices():
        device_path = str(device.get("path", "")).strip()
        if not device_path or device_path in represented_paths:
            continue
        description = str(device.get("description") or Path(device_path).name).strip()
        _append_flash_device_candidate(
            candidates,
            seen_values,
            device_path,
            f"Serial: {description}",
            transport="serial",
            preferred_flash_method=flash_targets._FLASH_METHOD_FLASHTOOL,
        )

    return candidates


def _run_optional_text_command(command: list[str], timeout: int = 5) -> str:
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
            # B-G1: scan legs (lsusb, dfu-util -l, flashtool -q) can spawn
            # while a Kconfig parse holds `srctree` in os.environ
            # process-wide — same Trident window the build/flash spawns
            # close. canbus_query.py is NOT a leg of this helper: it is
            # spawned in native_services.query_canbus_uuids with the ambient
            # env (it does not read srctree, so the inheritance is inert
            # there; wrapping it would need the hermetic-env helper shared
            # out of flash_targets).
            env=kconfig_io._hermetic_subprocess_env(),
        )
    except (FileNotFoundError, OSError, subprocess.SubprocessError):
        return ""
    return "\n".join(chunk for chunk in (completed.stdout, completed.stderr) if chunk).strip()


def _parse_dfu_util_flash_candidates(output: str) -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        identifier_match = flash_targets._DFU_UTIL_USB_ID_RE.search(line)
        if identifier_match is None:
            continue

        value = identifier_match.group(1).lower()
        label = f"DFU device: {value}"
        name_match = flash_targets._DFU_UTIL_NAME_RE.search(line)
        serial_match = flash_targets._DFU_UTIL_SERIAL_RE.search(line)
        details = []
        if name_match is not None and name_match.group(1).strip():
            details.append(name_match.group(1).strip())
        if serial_match is not None and serial_match.group(1).strip():
            details.append(f"serial {serial_match.group(1).strip()}")
        if details:
            label = f"{label} ({', '.join(details)})"

        _append_flash_device_candidate(
            candidates,
            seen_values,
            value,
            label,
            transport="usb_id",
            preferred_flash_method=flash_targets._FLASH_METHOD_DFU_UTIL,
            mode="bootloader",
        )
    return candidates


def _parse_lsusb_flash_candidates(output: str) -> list[dict[str, str]]:
    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = flash_targets._LSUSB_ENTRY_RE.search(line)
        if match is None:
            continue

        value = match.group(1).lower()
        description = match.group(2).strip()
        description_lower = description.lower()
        is_rp2040_boot = flash_targets._RP2_BOOT_HINT_RE.search(description) is not None
        is_stm32_dfu = flash_targets._STM32_DFU_HINT_RE.search(description_lower) is not None
        if description and not (is_rp2040_boot or is_stm32_dfu or flash_targets._DFU_HINT_RE.search(description)):
            continue

        if is_rp2040_boot:
            label = f"RP2040 bootloader: {value}"
        elif is_stm32_dfu:
            label = f"STM32 DFU device: {value}"
        else:
            label = f"USB DFU candidate: {value}"
        if description:
            label = f"{label} ({description})"
        _append_flash_device_candidate(
            candidates,
            seen_values,
            value,
            label,
            transport="usb_id",
            preferred_flash_method=flash_targets._FLASH_METHOD_MAKE_FLASH if is_rp2040_boot else flash_targets._FLASH_METHOD_DFU_UTIL,
            mode="bootloader",
        )
    return candidates


def _dfu_candidates_from_lsusb() -> list[dict[str, str]]:
    return [
        candidate
        for candidate in _parse_lsusb_flash_candidates(_run_optional_text_command(["lsusb"]))
        if flash_targets._RP2_BOOT_HINT_RE.search(candidate.get("label", "")) is None
    ]


def _rp2040_usb_flash_device_candidates() -> list[dict[str, str]]:
    return [
        candidate
        for candidate in _parse_lsusb_flash_candidates(_run_optional_text_command(["lsusb"]))
        if flash_targets._RP2_BOOT_HINT_RE.search(candidate.get("label", "")) is not None
    ]


def _dfu_flash_device_candidates() -> list[dict[str, str]]:
    candidates = _parse_dfu_util_flash_candidates(_run_optional_text_command(["dfu-util", "-l"]))
    if candidates:
        return candidates
    return _dfu_candidates_from_lsusb()


def _katapult_flashtool_path(target: str, checkout_path: Path) -> Path | None:
    normalized_target = flash_targets._require_supported_target(target)
    if normalized_target == "katapult":
        candidate = checkout_path / "scripts" / "flashtool.py"
        return candidate if candidate.is_file() else None

    # Read path of a GET-reachable chain: never persist (round-2).
    katapult_path, _ = flash_targets.resolve_flash_target_checkout("katapult", persist=False)
    if katapult_path is None:
        return None
    candidate = katapult_path / "scripts" / "flashtool.py"
    return candidate if candidate.is_file() else None


def _katapult_can_flash_device_candidates(script_path: Path, interface: str = "can0") -> list[dict[str, str]]:
    output = _run_optional_text_command([
        "python3",
        str(script_path),
        "-i",
        interface,
        "-q",
    ], timeout=10)
    if not output:
        return []

    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = flash_targets._KATAPULT_QUERY_UUID_RE.search(line)
        if match is None:
            continue
        uuid = match.group(1).lower()
        # An OLD flashtool may print the UUID without the Application field:
        # that is UNKNOWN, never a default claim of Katapult (a 'bootloader'
        # mode would suppress the frontend's Katapult notice).
        application = (match.group(2) or "").strip() or None
        label = f"CAN UUID: {uuid} ({interface}, {application or 'Unknown'})"
        _append_flash_device_candidate(
            candidates,
            seen_values,
            # A-L2: carry a non-default interface in the VALUE so the plan
            # flashes the configured bus, not a can0 default.
            _can_candidate_value(interface, uuid),
            label,
            transport="can_uuid",
            interface=interface,
            preferred_flash_method=flash_targets._FLASH_METHOD_FLASHTOOL,
            mode=_can_application_mode(application),
        )
    return candidates


_CAN_CONFIG_UUID_RE = re.compile(r"[0-9a-f]{12}")


def _can_candidate_value(interface: str, uuid: str) -> str:
    """Device value for a CAN candidate: bare uuid on the default bus,
    ``<interface>:<uuid>`` elsewhere.

    A-L2 (PR #55 round 2): the configured canbus_interface must reach the
    PLAN — _parse_can_flash_device derives the flashtool ``-i`` argument
    from the device string alone, so a bare uuid on can1 would silently
    flash can0. Both the backend regex (_CAN_UUID_RE) and the frontend
    (CAN_UUID_PATTERN) already accept the optional prefix.
    """
    if interface and interface != "can0":
        return f"{interface}:{uuid}"
    return uuid


def _config_can_uuid_candidates(config_dir: str | Path | None = None) -> list[dict[str, Any]]:
    """CAN UUIDs from the Klipper config files on disk.

    A node bound through ``canbus_uuid`` answers no passive query whatsoever
    (QUERY_UNASSIGNED-style queries list only UNBOUND boards), and klipper
    derives each node's CANID from exactly these config values at connect —
    so while a klippy owns the bus, the config it loaded IS the live list of
    assigned nodes. Zero bus traffic, zero risk; the only staleness is an
    edit made since klipper's last start.

    Flat *.cfg glob by design (B-G4): a [mcu] section inside an INCLUDED
    file is not enumerated — the include-closure walk lives in
    load_native_project. A missed node degrades to manual UUID entry,
    never to a wrong flash.
    """
    if config_dir is None:
        config_dir = str(load_settings().get("config_path") or "").strip() or get_default_config_path()
    candidates: list[dict[str, Any]] = []
    try:
        paths = sorted(Path(config_dir).glob("*.cfg"))
    except OSError:
        return candidates
    for path in paths:
        try:
            parsed = parse_config_file(path)
        except Exception:
            continue  # one unreadable file must not hide the others
        for section in parsed.sections:
            if section.section_type != "mcu" or section.is_commented_out:
                continue
            uuid = ""
            interface = ""
            for param in section.params:
                if param.is_commented_out:
                    continue
                if param.key == "canbus_uuid":
                    uuid = str(param.value or "").strip().lower()
                elif param.key == "canbus_interface":
                    interface = str(param.value or "").strip()
            if not _CAN_CONFIG_UUID_RE.fullmatch(uuid) or uuid == "0" * 12:
                continue
            iface = interface or "can0"
            candidates.append({
                "value": _can_candidate_value(iface, uuid),
                "label": f"CAN UUID: {uuid} ({iface}, Klipper (config))",
                "transport": "can_uuid",
                "interface": iface,
                "preferred_flash_method": flash_targets._FLASH_METHOD_FLASHTOOL,
                # No mode key: a config line is an INFERENCE, not an
                # observation — the mode chip must only ever assert observed
                # state (PR #55 #10). The label carries "Klipper (config)",
                # and the frontend's Katapult notice still fires (it
                # triggers on mode !== 'bootloader').
            })
    return candidates


def _safe_can_device_candidates(interface: str = "can0") -> list[dict[str, Any]]:
    """CAN candidates from bus-safe sources: the UNASSIGNED-only query first
    (an observation beats an inference, so probe entries dedupe ahead of
    config entries), then the config-derived assigned UUIDs.

    A-L1 (PR #55 round 2): responders to the unassigned query are boards NO
    klippy owns, but that set is NOT "bootloaders only" — plain Klipper CAN
    firmware that is currently unbound answers the same query (canbus_query
    .py prints Application: Klipper for it). The mode therefore comes from
    the OBSERVED Application field (Klipper -> app, Katapult -> bootloader);
    CanBoot/Unknown/absent OMITS the key — never a default claim, which
    would suppress the frontend's Katapult notice.
    """
    candidates: list[dict[str, Any]] = []
    query = query_canbus_uuids(interface)
    applications = query.get("applications") or {}
    for raw_uuid in query.get("uuids", []):
        uuid = str(raw_uuid).strip().lower()
        if not _CAN_CONFIG_UUID_RE.fullmatch(uuid):
            continue
        application = applications.get(uuid)
        candidate: dict[str, Any] = {
            "value": _can_candidate_value(interface, uuid),
            "label": f"CAN UUID: {uuid} ({interface}, {application or 'Unassigned'})",
            "transport": "can_uuid",
            "interface": interface,
            "preferred_flash_method": flash_targets._FLASH_METHOD_FLASHTOOL,
        }
        mode = _can_application_mode(application)
        if mode is not None:
            candidate["mode"] = mode
        candidates.append(candidate)
    candidates.extend(_config_can_uuid_candidates())
    return candidates


def _can_broadcast_query_is_safe() -> bool:
    """True only when NOTHING can own the CAN bus. Moonraker's explicit
    'disconnected' wins; an UNKNOWN klippy state falls back to the klipper
    service probe (Moonraker-less benches); absent/unknown answers stay
    conservative — never gamble a CLEAR_NODE_ID broadcast on a bus that
    cannot be read."""
    state = _query_moonraker_klippy_state(timeout=1.0)
    if state is not None:
        return state == "disconnected"
    return klipper_service_state() in {"inactive", "failed"}


def _can_flash_device_candidates(script_path: Path | None, interface: str = "can0") -> list[dict[str, Any]]:
    """CAN UUID candidates, enumerated by a probe that fits bus ownership.

    ``flashtool -q`` enumerates EVERYTHING by first broadcasting
    CLEAR_NODE_ID — which un-assigns every node a running klippy owns and
    faults klippy out (self-healing only when klipper next starts). Run it
    only when the bus is provably idle; otherwise fall back to the two
    zero-impact sources (_safe_can_device_candidates)."""
    if script_path is not None and _can_broadcast_query_is_safe():
        return _katapult_can_flash_device_candidates(script_path, interface)
    return _safe_can_device_candidates(interface)


def _preferred_flash_method_for_device(
    flash_device: str,
    method_candidates: list[dict[str, Any]],
    device_candidates: list[dict[str, str]],
) -> str:
    resolved_device = flash_device.strip()
    if not resolved_device or not method_candidates:
        return ""

    supported_methods = {candidate["value"] for candidate in method_candidates}
    exact_candidate = next(
        (candidate for candidate in device_candidates if candidate.get("value", "").strip() == resolved_device),
        None,
    )
    if exact_candidate is not None:
        preferred_method = str(exact_candidate.get("preferred_flash_method") or "").strip()
        if preferred_method in supported_methods:
            return preferred_method

    if _parse_can_flash_device(resolved_device) is not None and flash_targets._FLASH_METHOD_FLASHTOOL in supported_methods:
        return flash_targets._FLASH_METHOD_FLASHTOOL

    if resolved_device.startswith("/dev/"):
        if flash_targets._FLASH_METHOD_FLASHTOOL in supported_methods:
            return flash_targets._FLASH_METHOD_FLASHTOOL
        if flash_targets._FLASH_METHOD_MAKE_FLASH in supported_methods:
            return flash_targets._FLASH_METHOD_MAKE_FLASH

    if resolved_device == "first" and flash_targets._FLASH_METHOD_MAKE_FLASH in supported_methods:
        return flash_targets._FLASH_METHOD_MAKE_FLASH

    if _is_usb_id(resolved_device):
        if flash_targets._FLASH_METHOD_DFU_UTIL in supported_methods:
            return flash_targets._FLASH_METHOD_DFU_UTIL
        if flash_targets._FLASH_METHOD_MAKE_FLASH in supported_methods:
            return flash_targets._FLASH_METHOD_MAKE_FLASH

    if flash_targets._FLASH_METHOD_MAKE_FLASH in supported_methods:
        return flash_targets._FLASH_METHOD_MAKE_FLASH
    return method_candidates[0]["value"]


def _flash_device_candidates(target: str, kconf, katapult_script_path: Path | None) -> list[dict[str, str]]:
    """Return the static (config-driven) flash device candidates for a target.

    Slow device discovery (USB DFU, serial ports, CAN UUIDs) is performed
    separately via ``scan_flash_target_devices`` so it never blocks the initial
    state load.
    """
    normalized_target = flash_targets._require_supported_target(target)
    machine_symbols = kconfig_io._enabled_machine_symbols(kconf)
    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()

    if normalized_target in {"klipper", "katapult"} and "MACH_RPXXXX" in machine_symbols:
        _append_flash_device_candidate(
            candidates,
            seen_values,
            "first",
            "Auto-detect the first RP2040 mass-storage target",
            transport="mass_storage",
        )

    return candidates


def _klipper_flash_capabilities(kconf) -> dict[str, Any]:
    if kconfig_io._current_symbol_value(kconf, "MACH_RPXXXX") == "y":
        return {
            "supported": True,
            "reason": None,
            "device_required": True,
            "device_placeholder": "first or /dev/serial/by-id/...",
            "default_device": "first",
            "help": "Runs `make flash NOSUDO=1 FLASH_DEVICE=...`. RP2040 builds commonly use `first`.",
        }

    supported_symbols = (
        "MACH_ATSAM",
        "MACH_ATSAMD",
        "MACH_AVR",
        "MACH_LPC176X",
        "MACH_STM32",
    )
    if any(kconfig_io._current_symbol_value(kconf, symbol_name) == "y" for symbol_name in supported_symbols):
        return {
            "supported": True,
            "reason": None,
            "device_required": True,
            "device_placeholder": "/dev/serial/by-id/... or USB VID:PID",
            "default_device": "",
            "help": "Runs `make flash NOSUDO=1 FLASH_DEVICE=...`. Some boards still require a manual SD-card or programmer workflow instead.",
        }

    return {
        "supported": False,
        "reason": "The current Klipper target does not expose a usable `make flash` workflow. Build the artifact and follow the board-specific flashing instructions instead.",
        "device_required": False,
        "device_placeholder": "",
        "default_device": "",
        "help": "Build the artifact and use your board's documented flashing process.",
    }


def _katapult_flash_capabilities(kconf) -> dict[str, Any]:
    if kconfig_io._current_symbol_value(kconf, "MACH_STM32") == "y":
        return {
            "supported": True,
            "reason": None,
            "device_required": True,
            "device_placeholder": "USB VID:PID for dfu-util, e.g. 0483:df11",
            "default_device": "",
            "help": "Runs `make flash NOSUDO=1 FLASH_DEVICE=...` using Katapult's STM32 DFU flow or a serial flashtool target when a serial device path is selected.",
        }
    if kconfig_io._current_symbol_value(kconf, "MACH_RPXXXX") == "y":
        return {
            "supported": True,
            "reason": None,
            "device_required": False,
            "device_placeholder": "",
            "default_device": "",
            "help": "Runs `make flash NOSUDO=1` using Katapult's rp2040_flash helper.",
        }
    return {
        "supported": False,
        "reason": "Katapult's built-in `make flash` support is currently available for STM32 DFU and RP2040/RP235x targets.",
        "device_required": False,
        "device_placeholder": "",
        "default_device": "",
        "help": "Build the Katapult artifact and flash it with your board's documented manual method if `make flash` is unavailable.",
    }


def _flash_capabilities(target: str, kconf) -> dict[str, Any]:
    normalized_target = flash_targets._require_supported_target(target)
    if normalized_target == "klipper":
        return _klipper_flash_capabilities(kconf)
    return _katapult_flash_capabilities(kconf)


def _dfu_util_flash_capabilities(kconf, device_candidates: list[dict[str, str]]) -> dict[str, Any]:
    if kconfig_io._current_symbol_value(kconf, "MACH_STM32") != "y":
        return {
            "supported": False,
            "reason": "dfu-util is only available for STM32 DFU targets.",
            "device_required": True,
            "device_placeholder": "USB VID:PID, e.g. 0483:df11",
            "default_device": "",
            "help": "Direct dfu-util flashing is only applicable to STM32 targets in DFU mode.",
        }

    default_device = _first_device_candidate(device_candidates, "usb_id")
    return {
        "supported": True,
        "reason": None,
        "device_required": True,
        "device_placeholder": "USB VID:PID, e.g. 0483:df11",
        "default_device": default_device,
        "help": "Runs the resolved `dfu-util` command for the active target using the selected USB VID:PID.",
    }


def _flashtool_flash_capabilities(
    kconf,
    katapult_script_path: Path | None,
    device_candidates: list[dict[str, str]],
) -> dict[str, Any]:
    supported_symbols = {"MACH_RPXXXX", "MACH_ATSAM", "MACH_ATSAMD", "MACH_LPC176X", "MACH_STM32"}
    if katapult_script_path is None:
        return {
            "supported": False,
            "reason": "Katapult is not installed on this SBC, so flashtool.py is unavailable.",
            "device_required": True,
            "device_placeholder": "/dev/serial/by-id/... or can0:<uuid>",
            "default_device": "",
            "help": "Install Katapult on this SBC to use flashtool.py flashing.",
        }
    if not (kconfig_io._enabled_machine_symbols(kconf) & supported_symbols):
        return {
            "supported": False,
            "reason": "flashtool.py is intended for Katapult-capable USB serial or CAN workflows.",
            "device_required": True,
            "device_placeholder": "/dev/serial/by-id/... or can0:<uuid>",
            "default_device": "",
            "help": "Use flashtool.py with a serial device path or a CAN UUID on can0.",
        }

    default_device = _first_device_candidate(device_candidates, "can_uuid") or _first_device_candidate(device_candidates, "serial")
    return {
        "supported": True,
        "reason": None,
        "device_required": True,
        "device_placeholder": "/dev/serial/by-id/... or can0:<uuid>",
        "default_device": default_device,
        "help": "Runs `python3 .../katapult/scripts/flashtool.py` with `-d` for serial devices or `-i can0 -u <uuid>` for CAN devices.",
    }


def _flash_method_candidates(
    target: str,
    kconf,
    device_candidates: list[dict[str, str]],
    katapult_script_path: Path | None,
) -> list[dict[str, Any]]:
    make_capabilities = _flash_capabilities(target, kconf)
    dfu_capabilities = _dfu_util_flash_capabilities(kconf, device_candidates)
    flashtool_capabilities = _flashtool_flash_capabilities(kconf, katapult_script_path, device_candidates)

    candidates: list[dict[str, Any]] = []
    if make_capabilities["supported"]:
        candidates.append({
            "value": flash_targets._FLASH_METHOD_MAKE_FLASH,
            "label": "make flash",
            "description": "Use the target Makefile's configured flash workflow.",
            **make_capabilities,
        })
    if dfu_capabilities["supported"]:
        candidates.append({
            "value": flash_targets._FLASH_METHOD_DFU_UTIL,
            "label": "dfu-util",
            "description": "Run dfu-util directly for STM32 DFU targets.",
            **dfu_capabilities,
        })
    if flashtool_capabilities["supported"]:
        candidates.append({
            "value": flash_targets._FLASH_METHOD_FLASHTOOL,
            "label": "flashtool.py",
            "description": "Run Katapult's flashtool over serial or CAN.",
            **flashtool_capabilities,
        })
    return candidates


def _default_flash_method(method_candidates: list[dict[str, Any]], device_candidates: list[dict[str, str]]) -> str:
    if not method_candidates:
        return ""

    for candidate in device_candidates:
        preferred_method = _preferred_flash_method_for_device(
            candidate.get("value", ""),
            method_candidates,
            device_candidates,
        )
        if preferred_method:
            return preferred_method

    values = {candidate["value"] for candidate in method_candidates}
    if flash_targets._FLASH_METHOD_MAKE_FLASH in values:
        return flash_targets._FLASH_METHOD_MAKE_FLASH
    return method_candidates[0]["value"]


def _flash_reason(method_candidates: list[dict[str, Any]], make_capabilities: dict[str, Any]) -> str | None:
    if method_candidates:
        return None
    return make_capabilities.get("reason") or "No supported flash methods are available for the current target."
