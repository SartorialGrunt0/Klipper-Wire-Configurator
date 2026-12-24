"""Shared Kconfig-backed build and flash helpers for local firmware targets."""
from __future__ import annotations

import getpass
import os
import re
import shlex
import subprocess
import time
from pathlib import Path
from typing import Any

from services.flash_log import logger
from services.native_services import (
    klipper_port_holder_report,
    klipper_port_stop_command,
    klipper_service_can_control,
    klipper_service_start_command,
    klipper_service_stop_command,
    load_settings,
    save_settings,
    _query_moonraker_print_status,
)

_SUPPORTED_TARGETS = {"klipper", "katapult"}

_TARGET_DISPLAY_NAMES = {
    "klipper": "Klipper",
    "katapult": "Katapult",
}

_TARGET_SETTINGS_KEYS = {
    "klipper": "klipper_path",
    "katapult": "katapult_path",
}

_TARGET_ENV_VARS = {
    "klipper": "KWC_KLIPPER_PATH",
    "katapult": "KWC_KATAPULT_PATH",
}

_TARGET_DEFAULT_PATHS = {
    "klipper": ("/home/{user}/klipper", "/home/pi/klipper"),
    "katapult": ("/home/{user}/katapult", "/home/pi/katapult"),
}

_TARGET_REQUIRED_FILES = {
    "klipper": (
        ("Makefile",),
        ("src", "Kconfig"),
        ("lib", "kconfiglib", "kconfiglib.py"),
    ),
    "katapult": (
        ("Makefile",),
        ("src", "Kconfig"),
        ("lib", "kconfiglib", "kconfiglib.py"),
    ),
}

_TARGET_ARTIFACT_PRIORITY = {
    "klipper": {
        "klipper.uf2": 0,
        "klipper.bin": 1,
        "klipper.elf.hex": 2,
        "ar100.bin": 3,
        "pru0.elf": 4,
        "pru1.elf": 5,
        "klipper.elf": 6,
    },
    "katapult": {
        "katapult.uf2": 0,
        "katapult.withclear.uf2": 1,
        "katapult.bin": 2,
        "canboot.uf2": 3,
        "canboot.bin": 4,
        "deployer.bin": 5,
        "katapult.elf": 6,
        "deployer.elf": 7,
    },
}

_TRISTATE_VALUE_NAMES = {
    0: "n",
    1: "m",
    2: "y",
}

_FLASH_METHOD_MAKE_FLASH = "make_flash"
_FLASH_METHOD_DFU_UTIL = "dfu_util"
_FLASH_METHOD_FLASHTOOL = "flashtool"

# Basename of the user-level Klipper stop step (native_services builds the
# command from its own file location; the cross-check test pins the two).
_STOP_PORT_HOLDER_SCRIPT_NAME = "stop_klipper_port_holder.py"

# Positive success marker for a real flashtool upload. flashtool.py exits 0 in
# several NON-upload outcomes too ("Device is not Katapult, exiting...", a
# timed-out bootloader request, the -r entry-only path), so exit 0 alone can
# report a green flash with unchanged firmware. "Write complete: %d pages" is
# printed only after SEND_EOF on an actual upload (katapult
# scripts/flashtool.py:457), and a later verify failure still exits non-zero —
# so exit-0 + marker is a sound success pair.
_FLASHTOOL_UPLOAD_SUCCESS_MARKER = "Write complete"


def _flash_method_needs_klipper_stop(method: str, flash_device: str) -> bool:
    """True when the flash method needs Klipper stopped first.

    Klippy holds the USB-ACM serial port and CAN node that flashtool (serial
    or CAN) and `make flash` with a serial by-id device talk to, so those
    paths require the service to be stopped. Direct dfu-util and `make flash`
    with a USB VID:PID (DFU mode or RP2040 bootrom) use a separate USB
    interface and do not need it.
    """
    if method == _FLASH_METHOD_FLASHTOOL:
        return True
    if method == _FLASH_METHOD_MAKE_FLASH:
        return not device_scan._is_usb_id(flash_device)
    return False

_DFU_UTIL_USB_ID_RE = re.compile(r"\[([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\]")
_DFU_UTIL_NAME_RE = re.compile(r'name="([^"]+)"')
_DFU_UTIL_SERIAL_RE = re.compile(r'serial="([^"]+)"')
_LSUSB_ENTRY_RE = re.compile(r"ID\s+([0-9a-fA-F]{4}:[0-9a-fA-F]{4})\s+(.+)$")
_DFU_HINT_RE = re.compile(r"\b(dfu|bootloader)\b", re.IGNORECASE)
_RP2_BOOT_HINT_RE = re.compile(r"\brp2\s+boot\b", re.IGNORECASE)
_STM32_DFU_HINT_RE = re.compile(r"\bstm device in dfu mode\b", re.IGNORECASE)
_USB_ID_RE = re.compile(r"^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$")
_CAN_UUID_RE = re.compile(r"^(?:(?P<interface>[A-Za-z0-9_-]+):)?(?P<uuid>[0-9a-fA-F]{12})$")
# A-S1: Klipper's Makefile expands FLASH_DEVICE through make's variable
# machinery — $(shell ...) in the value runs AT EXPANSION TIME and the
# recipe line runs through /bin/sh at execution — so a request-supplied
# device string must never carry shell/make metacharacters. Legitimate
# values (serial by-id/by-path paths, VID:PID, `first`/`second`, CAN
# `iface:uuid`) all fit this conservative set.
_MAKE_FLASH_DEVICE_ALLOWED_RE = re.compile(r"^[A-Za-z0-9._/:=+@-]+$")
_KATAPULT_QUERY_UUID_RE = re.compile(
    r"Detected UUID:\s*([0-9a-fA-F]{12})(?:,\s*Application:\s*([^,]+))?",
    re.IGNORECASE,
)

# In-memory cache for device scan results.  Key: (target, resolved_checkout_path).
# Each entry: {"candidates": list[dict], "timestamp": float}.
_DEVICE_SCAN_CACHE: dict[tuple[str, str], dict[str, Any]] = {}
_DEVICE_SCAN_CACHE_TTL = 30  # seconds


def _require_supported_target(target: str) -> str:
    normalized = target.strip().lower()
    if normalized not in _SUPPORTED_TARGETS:
        raise ValueError(f"Unsupported flash target: {target}")
    return normalized


def _target_display_name(target: str) -> str:
    return _TARGET_DISPLAY_NAMES[_require_supported_target(target)]


def _target_settings_key(target: str) -> str:
    return _TARGET_SETTINGS_KEYS[_require_supported_target(target)]


def _target_env_var(target: str) -> str:
    return _TARGET_ENV_VARS[_require_supported_target(target)]


def _target_required_files(target: str) -> tuple[tuple[str, ...], ...]:
    return _TARGET_REQUIRED_FILES[_require_supported_target(target)]


def _target_default_paths(target: str) -> list[str]:
    user = getpass.getuser()
    return [path.format(user=user) for path in _TARGET_DEFAULT_PATHS[_require_supported_target(target)]]


def _candidate_checkout_paths(target: str) -> list[Path]:
    # A request-supplied checkout path is NEVER a candidate (PR #48
    # round-4; round-5 review removed the dead parameters that made
    # this look bypassable). Custom checkouts are REGISTERED, not
    # passed: the FirmwareDialog flow goes through the sanctioned
    # PUT /flash/{target}/checkout-path registrar, which validates
    # identity before storing. Everything downstream resolves from
    # settings/env/defaults — which is what killed the POST /apply
    # plant -> exec_module/make chain on every leg.
    normalized_target = _require_supported_target(target)
    settings = load_settings()
    values = [
        settings.get(_target_settings_key(normalized_target)),
        os.environ.get(_target_env_var(normalized_target)),
        *_target_default_paths(normalized_target),
    ]

    result: list[Path] = []
    seen: set[str] = set()
    for value in values:
        if not value:
            continue
        normalized = os.path.expanduser(str(value)).strip()
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        result.append(Path(normalized))
    return result


def _makefile_is_kconfig_project(makefile: Path) -> bool:
    """A genuine Klipper/katapult-family Makefile wires KCONFIG_CONFIG and
    builds into out/. Existence of Makefile + src/Kconfig + a vendored
    kconfiglib was the ONLY checkout gate — an unauthenticated caller
    could plant those three files (apply writes any file type) and the
    first state read would exec_module() the planted kconfiglib.py and
    `make` the planted tree (PR #48 B-01). The signatures live in the
    real project's own Makefile, so a planted stub fails the identity
    test before anything in the tree is executed. Round-2 sharpening:
    the OLD test ("KCONFIG_CONFIG" anywhere + "out/" anywhere) was
    spoofed by a 3-line plant; these patterns match the real Makefile's
    SHAPE — the KCONFIG_CONFIG assignment and the out/ build rule."""
    try:
        text = makefile.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    # Shapes from BOTH trees: KCONFIG_CONFIG assignment (with the
    # optional `export` prefix and any spacing upstream uses) and a
    # build rule writing into out/ — `$(OUT)`/`$(KCONFIG_OUTPUT)`/
    # literal `out/` at line start (round-3 regression: stock Klipper
    # and katapult Makefiles say `export KCONFIG_CONFIG := ...` and
    # rule lines starting `$(OUT)` — the column-0-only patterns
    # rejected them and disabled the flash UI on real installs).
    return bool(re.search(r"^(?:export\s+)?KCONFIG_CONFIG\s*:\s*=\s*\S", text, re.M)
                and re.search(r"^(?:\$\((?:OUT|KCONFIG_OUTPUT)\)|out/)", text, re.M))


def _is_flash_target_checkout(target: str, path: Path) -> bool:
    if not path.is_dir():
        return False
    try:
        # A symlink swapped in for the checkout (or for the tree above
        # it) defeats every in-tree check: identity is about THIS path.
        if path.resolve(strict=True) != path.absolute():
            return False
    except OSError:
        return False
    if not (path / "src").is_dir():
        return False
    for parts in _target_required_files(target):
        if not path.joinpath(*parts).is_file():
            return False
    try:
        # Both real trees' src/Kconfig declares a mainmenu; a lazy
        # plant stub usually forgets it. Heuristic only — NOT a
        # security boundary (see set_flash_target_checkout_path).
        if 'mainmenu' not in (path / 'src' / 'Kconfig').read_text(
                encoding='utf-8', errors='replace'):
            return False
    except OSError:
        return False
    return _makefile_is_kconfig_project(path / "Makefile")


def _persist_checkout_path(target: str, path: Path) -> None:
    settings = load_settings()
    settings_key = _target_settings_key(target)
    value = str(path)
    if settings.get(settings_key) == value:
        return
    settings[settings_key] = value
    save_settings(settings)


def set_flash_target_checkout_path(target: str, checkout_path: str | None) -> dict[str, Any]:
    """Persist a custom checkout location for a flash target.

    This is the ONE sanctioned writer of a request-supplied checkout
    path (PR #48 round-4, Host-guarded mutation): the path is run
    through the full identity check BEFORE anything is stored, so a
    POST /apply-planted tree can never become the resolved checkout.
    An empty/None path clears the override back to auto-detection.
    """
    normalized_target = _require_supported_target(target)
    settings_key = _target_settings_key(normalized_target)
    settings = load_settings()
    normalized = (checkout_path or '').strip()
    if not normalized:
        settings.pop(settings_key, None)
        save_settings(settings)
        return {"ok": True, "checkout_path": None, "cleared": True}
    candidate = Path(os.path.expanduser(normalized))
    if not _is_flash_target_checkout(normalized_target, candidate):
        return {
            "ok": False,
            "error": (
                f"{_target_display_name(normalized_target)} checkout not found at "
                f"{candidate}. Expected Makefile, src/Kconfig, and "
                "lib/kconfiglib/kconfiglib.py."
            ),
        }
    settings[settings_key] = str(candidate)
    save_settings(settings)
    return {"ok": True, "checkout_path": str(candidate)}


def resolve_flash_target_checkout(target: str, requested_path: str | None = None,
                                  persist: bool = True) -> tuple[Path | None, str | None]:
    # requested_path/persist are kept for call-site compatibility and
    # the persist=False settings-write guard ONLY: the path takes no
    # part in resolution (see _candidate_checkout_paths).
    normalized_target = _require_supported_target(target)
    candidates = _candidate_checkout_paths(normalized_target)
    for candidate in candidates:
        if _is_flash_target_checkout(normalized_target, candidate):
            # READ paths must not write settings: two GET routes mutated
            # settings.json through here while the Host guard exempts GET
            # (PR #48 L-03).
            if persist:
                _persist_checkout_path(normalized_target, candidate)
            logger.info("resolved %s checkout: %s", normalized_target, candidate)
            return candidate, None

    display_name = _target_display_name(normalized_target)
    # No requested_path branch: the path took no part in resolution,
    # so error text lists what WAS checked (settings/env/defaults).
    attempted = ", ".join(str(path) for path in candidates) or "no candidate paths"
    logger.warning("%s checkout not found; attempted: %s", normalized_target, attempted)
    return None, (
        f"{display_name} is not installed on this SBC or its checkout could not be auto-detected. "
        f"Checked: {attempted}."
    )


from services import device_scan, kconfig_io


def _empty_flash_target_state(target: str, requested_path: str | None, error: str | None) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    return {
        "target": normalized_target,
        "display_name": _target_display_name(normalized_target),
        "available": False,
        "error": error,
        "checkout_path": requested_path or "",
        "config_path": "",
        "out_path": "",
        "config_exists": False,
        "fields": [],
        "artifacts": [],
        "primary_artifact": None,
        "flash_supported": False,
        "flash_reason": error,
        "flash_device_required": False,
        "flash_device_placeholder": "",
        "default_flash_device": "",
        "flash_device_candidates": [],
        "flash_method_candidates": [],
        "default_flash_method": "",
        "flash_help": "",
    }


def _is_flash_target_artifact(target: str, path: Path) -> bool:
    normalized_target = _require_supported_target(target)
    if not path.is_file():
        return False
    if path.name in _TARGET_ARTIFACT_PRIORITY[normalized_target]:
        return True
    if normalized_target == "klipper":
        return path.name.startswith("klipper.") and path.suffix in {".bin", ".hex", ".uf2", ".elf"}
    return path.name.startswith(("katapult.", "canboot.", "deployer.")) and path.suffix in {".bin", ".uf2", ".elf"}


_RP_MACH_CONFIG_RE = re.compile(r"^CONFIG_MACH_RP\w+=y", re.MULTILINE)


def _checkout_targets_rp_part(checkout_path: Path) -> bool:
    """True when the checkout's .config selects an RP part (MACH_RPXXXX,
    MACH_RP2040 or MACH_RP2350) — the only machine family whose builds emit
    .uf2 artifacts (the RP bootrom flashes via BOOTSEL UF2). A .uf2 sitting
    in a non-RP checkout's out/ is stale output from an earlier family's
    build and must not win the primary-artifact slot."""
    try:
        config_text = (checkout_path / ".config").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return _RP_MACH_CONFIG_RE.search(config_text) is not None


def list_flash_target_artifacts(target: str, checkout_path: str | Path) -> list[dict[str, Any]]:
    normalized_target = _require_supported_target(target)
    root = Path(checkout_path)
    out_dir = root / "out"
    if not out_dir.is_dir():
        return []

    artifacts = []
    for artifact in out_dir.iterdir():
        if not _is_flash_target_artifact(normalized_target, artifact):
            continue
        stat = artifact.stat()
        artifacts.append({
            "name": artifact.name,
            "path": str(artifact),
            "size": stat.st_size,
            "modified": stat.st_mtime,
        })

    rp_part = _checkout_targets_rp_part(root)

    def _sort_priority(item: dict[str, Any]) -> int:
        priority = _TARGET_ARTIFACT_PRIORITY[normalized_target].get(item["name"], 100)
        if item["name"].endswith(".uf2") and not rp_part:
            # Stale-family guard: a .uf2 in a non-RP checkout can only be an
            # earlier family's build output — demote it below every other
            # artifact instead of letting it win the primary slot. Demoted
            # artifacts stay listed (download/delete still work).
            return 1000
        return priority

    artifacts.sort(
        key=lambda item: (
            _sort_priority(item),
            -item["modified"],
            item["name"],
        ),
    )
    return artifacts


def pick_primary_flash_target_artifact(target: str, artifacts: list[dict[str, Any]]) -> dict[str, Any] | None:
    _require_supported_target(target)
    return artifacts[0] if artifacts else None


def get_flash_target_state(
    target: str,
    checkout_path: str | None = None,
    assignments: list[tuple[str, str]] | None = None,
    help_limit: int = 0,
    print_status: dict[str, Any] | None = None,
    include_print_guard: bool = False,
) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    _start = time.monotonic()
    # READ path: a caller-supplied checkout_path is NOT consulted (it
    # arrives on GETs, which the Host guard exempts — round-2 planted-
    # checkout chain). Resolution uses settings/env/defaults only; a
    # custom checkout is persisted first through a Host-guarded save.
    resolved_path, error = resolve_flash_target_checkout(
        normalized_target, None, persist=False)
    if resolved_path is None:
        return _empty_flash_target_state(normalized_target, checkout_path, error)

    kconfiglib, kconf, config_path = kconfig_io._load_target_kconfig_state(normalized_target, resolved_path)
    issues = kconfig_io._apply_assignments_to_kconfig(kconfiglib, kconf, assignments or [])
    artifacts = list_flash_target_artifacts(normalized_target, resolved_path)
    flash_capabilities = device_scan._flash_capabilities(normalized_target, kconf)
    katapult_script_path = device_scan._katapult_flashtool_path(normalized_target, resolved_path)
    flash_device_candidates = device_scan._flash_device_candidates(normalized_target, kconf, katapult_script_path)
    flash_method_candidates = device_scan._flash_method_candidates(
        normalized_target,
        kconf,
        flash_device_candidates,
        katapult_script_path,
    )
    default_flash_method = device_scan._default_flash_method(flash_method_candidates, flash_device_candidates)
    default_method_state = next(
        (candidate for candidate in flash_method_candidates if candidate["value"] == default_flash_method),
        None,
    )

    state = {
        "target": normalized_target,
        "display_name": _target_display_name(normalized_target),
        "available": True,
        "error": None,
        "checkout_path": str(resolved_path),
        "config_path": str(config_path),
        "out_path": str(resolved_path / "out"),
        "config_exists": config_path.is_file(),
        "fields": kconfig_io._serialize_kconfig_fields(kconfiglib, kconf, help_limit),
        "artifacts": artifacts,
        "primary_artifact": pick_primary_flash_target_artifact(normalized_target, artifacts),
        "flash_supported": bool(flash_method_candidates),
        "flash_reason": device_scan._flash_reason(flash_method_candidates, flash_capabilities),
        "flash_device_required": bool(default_method_state and default_method_state["device_required"]),
        "flash_device_placeholder": default_method_state["device_placeholder"] if default_method_state else "",
        "default_flash_device": default_method_state["default_device"] if default_method_state else "",
        "flash_device_candidates": flash_device_candidates,
        "flash_method_candidates": flash_method_candidates,
        "default_flash_method": default_flash_method,
        "flash_help": default_method_state["help"] if default_method_state else flash_capabilities["help"],
    }
    if include_print_guard:
        # Print guard value for the flash dialog: 'ok' | 'printing' |
        # 'unreadable'. 'unreadable' drives the explicit Proceed/Cancel
        # confirmation (an active state KWC cannot read is not a license
        # to flash silently). Opt-in so preview/save/legacy reads never pay
        # a Moonraker round trip for a value they do not consume.
        state["print_guard"] = device_scan._print_guard_value(print_status)
    if issues:
        state["error"] = "; ".join(issues)
    logger.debug(
        "state %s: %d fields, %d artifacts, flash_supported=%s (%.0f ms)",
        normalized_target,
        len(state["fields"]),
        len(state["artifacts"]),
        state["flash_supported"],
        (time.monotonic() - _start) * 1000,
    )
    return state


def preview_flash_target_config(
    target: str,
    assignments: list[tuple[str, str]],
    checkout_path: str | None = None,
    help_limit: int = 0,
) -> dict[str, Any]:
    return get_flash_target_state(target, checkout_path, assignments, help_limit)


def save_flash_target_config(
    target: str,
    assignments: list[tuple[str, str]],
    checkout_path: str | None = None,
    help_limit: int = 0,
) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    resolved_path, error = resolve_flash_target_checkout(normalized_target, checkout_path)
    if resolved_path is None:
        return _empty_flash_target_state(normalized_target, checkout_path, error)

    kconfiglib, kconf, config_path = kconfig_io._load_target_kconfig_state(normalized_target, resolved_path)
    issues = kconfig_io._apply_assignments_to_kconfig(kconfiglib, kconf, assignments)
    kconf.write_config(str(config_path))
    logger.info("saved %s .config to %s (%d assignments)", normalized_target, config_path, len(assignments))
    state = get_flash_target_state(normalized_target, str(resolved_path), help_limit=help_limit)
    # The tree itself is unchanged by a .config write (fresh loads pick up the
    # new file), but drop the cached entry anyway so the next request re-parses
    # from the on-disk state without any doubt.
    kconfig_io._invalidate_kconfig_tree_cache(normalized_target, resolved_path)
    if issues:
        state["error"] = "; ".join(issues)
    return state


def _find_kconfig_node(kconf, field_id: str):
    """Locate the menu node for a serialized field id (symbol or choice:id)."""
    if field_id.startswith("choice:"):
        parts = field_id.split(":", 2)
        if len(parts) != 3:
            return None
        _prefix, filename, linenr_text = parts
        try:
            linenr = int(linenr_text)
        except ValueError:
            return None
        for node in kconf.node_iter():
            if node.filename == filename and node.linenr == linenr:
                return node
        return None
    symbol = kconf.syms.get(field_id)
    if symbol is None:
        return None
    for node in symbol.nodes:
        if node.prompt is not None:
            return node
    return symbol.nodes[0] if symbol.nodes else None


def get_flash_field_help(target: str, field_id: str, checkout_path: str | None = None) -> dict[str, Any]:
    """Return the FULL (uncapped) help text for one menuconfig field.

    The parsed tree is cached, so this is a cheap in-memory lookup. Used by the
    frontend to lazy-load help that was truncated by ``help_limit``.
    """
    normalized_target = _require_supported_target(target)
    # READ path: a caller-supplied checkout_path is NOT consulted (it
    # arrives on GETs, which the Host guard exempts — round-2 planted-
    # checkout chain). Resolution uses settings/env/defaults only; a
    # custom checkout is persisted first through a Host-guarded save.
    resolved_path, error = resolve_flash_target_checkout(
        normalized_target, None, persist=False)
    if resolved_path is None:
        return {"field_id": field_id, "help": ""}
    _kconfiglib, kconf, _config_path = kconfig_io._load_target_kconfig_state(normalized_target, resolved_path)
    node = _find_kconfig_node(kconf, field_id)
    if node is None:
        return {"field_id": field_id, "help": ""}
    return {"field_id": field_id, "help": node.help or ""}


def scan_flash_target_devices(
    target: str,
    checkout_path: str | None = None,
    force_refresh: bool = False,
) -> dict[str, Any]:
    """Run slow device discovery (USB DFU, serial, CAN) and return candidates.

    Results are cached in-process for ``_DEVICE_SCAN_CACHE_TTL`` seconds so
    repeated calls while the dialog is open are instant.  Pass
    ``force_refresh=True`` to bypass the cache (e.g. from the Refresh button).

    Read path: the checkout resolve must not persist settings from a GET.
    """
    normalized_target = _require_supported_target(target)
    # READ path: a caller-supplied checkout_path is NOT consulted (it
    # arrives on GETs, which the Host guard exempts — round-2 planted-
    # checkout chain). Resolution uses settings/env/defaults only; a
    # custom checkout is persisted first through a Host-guarded save.
    resolved_path, error = resolve_flash_target_checkout(
        normalized_target, None, persist=False)
    if resolved_path is None:
        return {"target": normalized_target, "candidates": [], "error": error, "cached": False}

    cache_key = (normalized_target, str(resolved_path))
    now = time.monotonic()
    if not force_refresh:
        cached = _DEVICE_SCAN_CACHE.get(cache_key)
        if cached is not None and now - cached["timestamp"] < _DEVICE_SCAN_CACHE_TTL:
            logger.debug("scan %s: served %d cached candidates", normalized_target, len(cached["candidates"]))
            return {
                "target": normalized_target,
                "candidates": cached["candidates"],
                "error": None,
                "cached": True,
            }

    kconfiglib, kconf, _config_path = kconfig_io._load_target_kconfig_state(normalized_target, resolved_path)
    katapult_script_path = device_scan._katapult_flashtool_path(normalized_target, resolved_path)

    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()

    # RP2040 USB bootloader devices (lsusb, fast). Listed for both targets
    # regardless of the checkout's current .config MCU: the dropdown shows what
    # is physically connected and flashable, and the user may reconfigure the
    # checkout for the discovered board (e.g. Katapult on an RP2040 EBB).
    if normalized_target in {"klipper", "katapult"}:
        for candidate in device_scan._rp2040_usb_flash_device_candidates():
            device_scan._append_flash_device_candidate(
                candidates, seen_values,
                candidate["value"], candidate["label"],
                transport=candidate.get("transport") or "usb_id",
                interface=candidate.get("interface"),
                mode=candidate.get("mode"),
            )

    # STM32 DFU devices (dfu-util -l or lsusb, fast). Same reasoning: both
    # targets can flash a board sitting in its STM32 ROM bootloader.
    for candidate in device_scan._dfu_flash_device_candidates():
        device_scan._append_flash_device_candidate(
            candidates, seen_values,
            candidate["value"], candidate["label"],
            transport=candidate.get("transport") or "usb_id",
            interface=candidate.get("interface"),
            mode=candidate.get("mode"),
        )

    # CAN UUIDs — the probe depends on bus ownership: flashtool -q starts
    # with a CLEAR_NODE_ID broadcast and would un-assign every node a
    # running klippy owns. See _can_flash_device_candidates.
    for candidate in device_scan._can_flash_device_candidates(katapult_script_path):
        device_scan._append_flash_device_candidate(
            candidates, seen_values,
            candidate["value"], candidate["label"],
            transport=candidate.get("transport") or "can_uuid",
            interface=candidate.get("interface") or "can0",
            preferred_flash_method=candidate.get("preferred_flash_method"),
            mode=candidate.get("mode"),
        )

    # Serial / UART devices (fast filesystem walk of /dev/serial/by-id — zero
    # device I/O). Listed for both targets regardless of the checkout's current
    # .config MCU, the same rule as the USB legs above: the dropdown shows what
    # is physically connected, and the user may reconfigure the checkout for it.
    # The old gate (MCU families whose `make flash` uses a serial port) never
    # covered MACH_RPXXXX, so a Katapult-capable RP2040 running Klipper vanished
    # from the dropdown exactly when the checkout was configured to build for
    # it (2026-12-13, live on the Trident).
    for candidate in device_scan._serial_flash_device_candidates():
        device_scan._append_flash_device_candidate(
            candidates, seen_values,
            candidate["value"], candidate["label"],
            transport=candidate.get("transport") or "serial",
            interface=candidate.get("interface"),
            mode=candidate.get("mode"),
        )

    _DEVICE_SCAN_CACHE[cache_key] = {"candidates": candidates, "timestamp": now}
    logger.info(
        "scan %s: %d candidates (fresh, %.0f ms)",
        normalized_target,
        len(candidates),
        (time.monotonic() - now) * 1000,
    )
    return {"target": normalized_target, "candidates": candidates, "error": None, "cached": False}


def _command_log(command: list[str], completed: subprocess.CompletedProcess[str]) -> str:
    stdout = completed.stdout.strip()
    stderr = completed.stderr.strip()
    lines = [f"$ {' '.join(command)}"]
    if stdout:
        lines.append(stdout)
    if stderr:
        lines.append(stderr)
    return "\n".join(lines).strip()


def _command_result(
    target: str,
    success: bool,
    error: str | None,
    log: str,
    checkout_path: Path | str,
    flash_device: str | None = None,
    flash_method: str | None = None,
) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    path = Path(checkout_path)
    artifacts = list_flash_target_artifacts(normalized_target, path)
    return {
        "target": normalized_target,
        "display_name": _target_display_name(normalized_target),
        "success": success,
        "error": error,
        "log": log,
        "checkout_path": str(path),
        "out_path": str(path / "out"),
        "artifacts": artifacts,
        "primary_artifact": pick_primary_flash_target_artifact(normalized_target, artifacts),
        "flash_device": flash_device or "",
        "flash_method": flash_method or "",
    }


def _build_artifact_path(target: str, checkout_path: Path) -> Path | None:
    normalized_target = _require_supported_target(target)
    artifacts = list_flash_target_artifacts(normalized_target, checkout_path)
    for artifact in artifacts:
        artifact_path = Path(artifact["path"])
        if artifact_path.suffix.lower() == ".bin" and artifact_path.is_file():
            return artifact_path
    primary_artifact = pick_primary_flash_target_artifact(normalized_target, artifacts)
    if primary_artifact is None:
        return None
    artifact_path = Path(primary_artifact["path"])
    return artifact_path if artifact_path.is_file() else None


# Direct dfu-util fallback, used when `make -n flash` output cannot be parsed
# into a dfu-util command. On a real Klipper checkout that is the common case:
# `make -n flash` prints a flash_usb.py invocation (or an avrdude line when no
# .config exists yet), never a literal dfu-util token — so this fallback is
# effectively the primary direct-dfu-util path.
#
# The address MUST come from the parsed kconf (CONFIG_FLASH_APPLICATION_ADDRESS)
# and carry the DfuSe `:leave` modifier, otherwise the STM32 ROM bootloader
# re-enters DFU mode after the flash and the board appears dead. Klipper's own
# flash_usb.py pattern: dfu-util -d ,<VID:PID> -R -a 0 -s <addr>:leave -D out/klipper.bin
_DEFAULT_FLASH_APPLICATION_ADDRESS = "0x08000000"
_DFU_UTIL_SUCCESS_MARKER = "downloaded successfully"


def _dfu_util_app_address(checkout_path: Path) -> str:
    """Read CONFIG_FLASH_APPLICATION_ADDRESS from the checkout's .config."""
    try:
        for raw_line in (checkout_path / ".config").read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if line.startswith("CONFIG_FLASH_APPLICATION_ADDRESS="):
                value = line.split("=", 1)[1].strip()
                if value:
                    return value
    except OSError:
        pass
    return _DEFAULT_FLASH_APPLICATION_ADDRESS


def _is_dfu_util_success(command: list[str], output: str, returncode: int | None = None) -> bool:
    """True when a dfu-util flash succeeded despite a non-zero exit code.

    The Voron Klipper_Expander guide documents dfu-util exiting non-zero
    *after* a successful download: the MCU immediately runs the uploaded code
    and stops enumerating as a DFU device, which dfu-util reports as an error.
    Detect success from the log instead of the exit code.

    Katapult's own STM32 `make flash` rule wraps dfu-util, so the same quirk
    surfaces through make — but only the DETACH quirk is tolerated there: the
    log must carry the "dfu-util: can't detach" line or make's own
    "Error 251" report (make PRINTS Error 251 but EXITS 2). A marker plus
    some OTHER make failure (a build error, a later recipe line) is not
    proof of a completed flash.
    """
    if not command:
        return False
    output_lower = output.lower()
    if _DFU_UTIL_SUCCESS_MARKER not in output_lower:
        return False
    name = os.path.basename(command[0])
    if name == "dfu-util":
        return True
    return (
        name == "make"
        and "dfu-util" in output_lower
        and (
            returncode == 251
            or "can't detach" in output_lower
            or "error 251" in output_lower
        )
    )


def _try_dfu_util_fallback(
    checkout_path: Path,
    flash_device: str,
    artifact_path: Path | None,
    make_log: str,
) -> tuple[list[str] | None, str | None, str]:
    if artifact_path is None or not artifact_path.is_file():
        return None, "No flashable .bin artifact was found. Build the target before flashing with dfu-util.", make_log
    try:
        completed = subprocess.run(
            ["dfu-util", "-l"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
            # B-G1 sibling (round 3, F-NEW1): same request window as the
            # job-runner scan legs — never hand it the ambient srctree.
            env=kconfig_io._hermetic_subprocess_env(),
        )
    except FileNotFoundError:
        return None, "dfu-util is not available on this SBC.", make_log
    except subprocess.TimeoutExpired:
        return None, "Timed out while listing dfu-util devices.", make_log

    device_listing = "\n".join(chunk for chunk in (completed.stdout, completed.stderr) if chunk)
    if flash_device.lower() not in device_listing.lower():
        logger.warning(
            "dfu-util fallback skipped: %s not present in `dfu-util -l` output",
            flash_device,
        )
        return None, f"dfu-util does not list {flash_device}. Enter DFU/bootloader mode and try again.", make_log

    fallback_log = make_log + ("\n\n" if make_log else "") + _command_log(["dfu-util", "-l"], completed)
    app_addr = _dfu_util_app_address(checkout_path)
    command = [
        "dfu-util",
        "-d",
        f",{flash_device}",
        "-R",
        "-a",
        "0",
        "-s",
        f"{app_addr}:leave",
        "-D",
        str(artifact_path),
    ]
    logger.info("using direct dfu-util fallback for %s: %s", flash_device, " ".join(command))
    return command, None, fallback_log


def _resolve_dfu_util_flash_command(
    checkout_path: Path,
    flash_device: str,
    artifact_path: Path | None = None,
) -> tuple[list[str] | None, str | None, str]:
    preview_command = ["make", "-n", "flash", "NOSUDO=1", f"FLASH_DEVICE={flash_device}"]
    try:
        completed = subprocess.run(
            preview_command,
            cwd=checkout_path,
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
            env=kconfig_io._hermetic_subprocess_env(),
        )
    except FileNotFoundError:
        return None, "The `make` command is not available on this SBC.", ""
    except subprocess.TimeoutExpired:
        return None, "Timed out while resolving the dfu-util flash command.", ""

    log = _command_log(preview_command, completed)
    if completed.returncode != 0:
        return _try_dfu_util_fallback(checkout_path, flash_device, artifact_path, log)

    output = "\n".join(chunk for chunk in (completed.stdout, completed.stderr) if chunk)
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if "dfu-util" not in line:
            continue
        start = line.find("dfu-util")
        if start < 0:
            continue
        try:
            tokens = shlex.split(line[start:], posix=True)
        except ValueError:
            continue
        if tokens and tokens[0] == "dfu-util":
            logger.info("resolved dfu-util command for %s: %s", flash_device, " ".join(tokens))
            return tokens, None, log

    logger.warning("dfu-util flash command could not be resolved for %s via `make -n flash`", flash_device)
    return _try_dfu_util_fallback(checkout_path, flash_device, artifact_path, log)


# ── Wizard step derivation (guided flash wizard, Phase 2) ─────
#
# The checklist is DERIVED from the commands the planners already emit —
# one source of truth, zero new command semantics. A row appears ONLY if
# a matching command exists (klipper_running excepted: command_count 0,
# resolved by the runner's post-cleanup probe). First matching pattern
# wins, so stop/build/entry/upload rows stay disjoint; unknown shapes
# default INTO flashing_board so a command is never dropped. CLEANUP LAW:
# cleanup commands are labeled starting_klipper EXPLICITLY here and are
# never routed through the matcher (a start-shaped systemctl command
# falls to the default bucket there and renders a phantom "Flashing
# board" row).

_WIZARD_STEP_LABELS = {
    "stopping_klipper": "Stopping Klipper",
    "building_firmware": "Building firmware",
    "entering_bootloader": "Entering bootloader",
    "flashing_board": "Flashing board",
    "starting_klipper": "Starting Klipper",
    "klipper_running": "Klipper running",
}


def _wizard_step_for_command(command: list[str]) -> str:
    """First matching pattern wins (order matters); never raises."""
    parts = [str(token) for token in command]
    if not parts:
        return "flashing_board"
    if len(parts) > 1 and device_scan._is_klipper_stop_command(parts):
        # _is_klipper_stop_command already requires "stop"; the explicit
        # branch keeps the intent readable if the classifier ever widens.
        # The port-holder script carries no bare "stop" token, so it routes
        # by script name.
        if any(Path(str(token)).name == _STOP_PORT_HOLDER_SCRIPT_NAME for token in parts):
            return "stopping_klipper"
        return "stopping_klipper" if "stop" in parts else "starting_klipper"
    if parts[0] == "make" or Path(str(parts[0])).name == "make":
        # `make flash` compiles INSIDE the recipe (no separate -j row) —
        # the frontend sublabels that row "Building & flashing".
        return "flashing_board" if "flash" in parts[1:2] else "building_firmware"
    if len(parts) > 1 and any(Path(str(token)).name == "flashtool.py" for token in parts):
        # -f uploads (CAN uploads fold entry into the SAME call — no
        # bootloader row); a bare -r entry command gets its own row.
        return "flashing_board" if "-f" in parts else "entering_bootloader"
    if Path(str(parts[0])).name == "dfu-util":
        return "flashing_board"
    return "flashing_board"


def derive_flash_steps(commands: list[list[str]], cleanup_commands: list[list[str]]) -> list[dict]:
    """Ordered wizard rows [{id, label, command_count}] for a job plan.

    Rows appear in order of first command claim; commands claiming the
    same step merge into one row. Cleanup maps to starting_klipper, and
    the klipper_running row rides the post-cleanup probe (command_count
    0) — it exists exactly when there is a Klipper start to confirm.
    """
    rows: dict[str, dict] = {}
    order: list[str] = []
    for command in commands:
        step_id = _wizard_step_for_command(command)
        row = rows.get(step_id)
        if row is None:
            row = rows[step_id] = {
                "id": step_id,
                "label": _WIZARD_STEP_LABELS[step_id],
                "command_count": 0,
            }
            order.append(step_id)
        row["command_count"] += 1
    steps = [rows[step_id] for step_id in order]
    if cleanup_commands:
        steps.append({
            "id": "starting_klipper",
            "label": _WIZARD_STEP_LABELS["starting_klipper"],
            "command_count": len(cleanup_commands),
        })
        steps.append({
            "id": "klipper_running",
            "label": _WIZARD_STEP_LABELS["klipper_running"],
            "command_count": 0,
        })
    return steps


def _plan_success_markers(commands: list[list[str]]) -> dict[str, list[str]]:
    """Attach positive success markers to flashtool UPLOAD commands.

    Keyed by command CONTENT (joined), never by list index: the klipper-stop
    command is inserted at position 0 after the command list is built, so
    index-keyed metadata silently points at the wrong command. Only uploads
    (``-f <artifact>``) get a marker — -r entry-only and gate commands keep
    plain exit-code semantics.
    """
    markers: dict[str, list[str]] = {}
    for command in commands:
        if len(command) < 2 or "-f" not in command:
            continue
        if Path(str(command[1])).name != "flashtool.py":
            continue
        markers[" ".join(command)] = [_FLASHTOOL_UPLOAD_SUCCESS_MARKER]
    return markers


def _flash_success_markers_error(
    command: list[str],
    output: str,
    success_markers: dict[str, list[str]] | None,
) -> str | None:
    """Return an error when a command exited 0 without every required marker.

    ``success_markers`` maps ``" ".join(command)`` → required output
    substrings. Commands without an entry keep plain exit-code semantics
    (entry-only and gate commands, make, dfu-util).
    """
    if not success_markers:
        return None
    required = success_markers.get(" ".join(command))
    if not required:
        return None
    missing = [marker for marker in required if marker not in output]
    if not missing:
        return None
    looked_for = ", ".join(f"`{marker}`" for marker in required)
    return (
        "Flash command completed but did not confirm success "
        f"(look for {looked_for} in the log)."
    )


def _run_commands(
    target: str,
    checkout_path: Path,
    commands: list[list[str]],
    timeout: int,
    *,
    success_markers: dict[str, list[str]] | None = None,
    plan_warnings: list[str] | None = None,
) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    logs: list[str] = list(plan_warnings or [])
    try:
        for command in commands:
            if device_scan._is_klipper_stop_command(command):
                recheck_error, recheck_log = device_scan._print_recheck_before_stop()
                if recheck_log is not None:
                    logs.append(recheck_log)
                if recheck_error is not None:
                    return _command_result(
                        normalized_target,
                        False,
                        recheck_error,
                        "\n\n".join(chunk for chunk in logs if chunk),
                        checkout_path,
                    )
            completed = subprocess.run(
                command,
                cwd=checkout_path,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=kconfig_io._hermetic_subprocess_env(),
            )
            logs.append(_command_log(command, completed))
            if completed.returncode != 0:
                if _is_dfu_util_success(command, completed.stdout + "\n" + completed.stderr, completed.returncode):
                    logger.info(
                        "dfu-util reported success for %s despite exit code %s",
                        " ".join(command),
                        completed.returncode,
                    )
                    continue
                return _command_result(
                    normalized_target,
                    False,
                    f"{' '.join(command)} failed with exit code {completed.returncode}.",
                    "\n\n".join(chunk for chunk in logs if chunk),
                    checkout_path,
                )
            marker_error = _flash_success_markers_error(
                command,
                completed.stdout + "\n" + completed.stderr,
                success_markers,
            )
            if marker_error is not None:
                logs.append(marker_error)
                return _command_result(
                    normalized_target,
                    False,
                    marker_error,
                    "\n\n".join(chunk for chunk in logs if chunk),
                    checkout_path,
                )

    except FileNotFoundError:
        return _command_result(
            normalized_target,
            False,
            "The `make` command is not available on this SBC.",
            "\n\n".join(chunk for chunk in logs if chunk),
            checkout_path,
        )
    except subprocess.TimeoutExpired:
        return _command_result(
            normalized_target,
            False,
            f"{_target_display_name(normalized_target)} command timed out.",
            "\n\n".join(chunk for chunk in logs if chunk),
            checkout_path,
        )

    return _command_result(
        normalized_target,
        True,
        None,
        "\n\n".join(chunk for chunk in logs if chunk),
        checkout_path,
    )


def finalize_flash_job_result(
    raw_result: dict,
    target: str,
    kind: str,
    checkout_path: str,
    flash_device: str = "",
    flash_method: str = "",
) -> dict[str, Any]:
    """Enrich a raw job outcome into the standard command-result shape.

    Used by the streaming job status route once a job finishes, and by the
    synchronous build/flash helpers. ``kind`` is 'build' or 'flash'; build
    results are additionally checked for a produced artifact.
    """
    normalized_target = _require_supported_target(target)
    result = _command_result(
        normalized_target,
        bool(raw_result.get("success", False)),
        raw_result.get("error"),
        raw_result.get("log", ""),
        checkout_path,
        flash_device,
        flash_method,
    )
    if kind == "build" and result["success"] and result["primary_artifact"] is None:
        result["success"] = False
        result["error"] = (
            f"{_target_display_name(normalized_target)} build completed but no artifact was found in the out directory."
        )
    return result


def plan_build_flash_job(target: str, checkout_path: str | None = None) -> dict[str, Any]:
    """Resolve a build request into either an immediate result or job commands."""
    normalized_target = _require_supported_target(target)
    resolved_path, error = resolve_flash_target_checkout(normalized_target, checkout_path)
    if resolved_path is None:
        return {
            "immediate": True,
            "result": _command_result(normalized_target, False, error, "", checkout_path or "."),
            "commands": None,
            "checkout_path": None,
            "flash_device": "",
            "flash_method": "",
        }
    return {
        "immediate": False,
        "result": None,
        "commands": [
            # `make clean` first: out/ must never carry artifacts from an
            # earlier MCU-family build into this one (stale .uf2 from an
            # RP2040 build ranked itself primary on an STM32 checkout).
            # `clean:` is `rm -rf $(OUT)` in both Makefiles — .config survives.
            ["make", "clean"],
            ["make", "olddefconfig"],
            ["make", f"-j{max(1, os.cpu_count() or 1)}"],
        ],
        "checkout_path": str(resolved_path),
        "flash_device": "",
        "flash_method": "",
    }


def plan_flash_flash_job(
    target: str,
    checkout_path: str | None = None,
    flash_device: str | None = None,
    flash_method: str | None = None,
) -> dict[str, Any]:
    """Resolve a flash request into either an immediate result or job commands.

    Every validation failure returns ``immediate: True`` with the same
    command-result dict the synchronous path produced; the happy path returns
    the exact command sequence the job runner should execute.
    """
    normalized_target = _require_supported_target(target)
    resolved_path, error = resolve_flash_target_checkout(normalized_target, checkout_path)
    if resolved_path is None:
        return {
            "immediate": True,
            "result": _command_result(
                normalized_target, False, error, "", checkout_path or ".", flash_device, flash_method
            ),
            "commands": None,
            "checkout_path": None,
            "flash_device": flash_device or "",
            "flash_method": flash_method or "",
        }

    def immediate(result: dict[str, Any]) -> dict[str, Any]:
        return {
            "immediate": True,
            "result": result,
            "commands": None,
            "checkout_path": str(resolved_path),
            "flash_device": flash_device or "",
            "flash_method": flash_method or "",
        }

    # Print guard (Cliff's D2 ruling, 2026-12-10): the Pi lives INSIDE the
    # printer, so no flash method is safe mid-print — including dfu-util or
    # USB-bootloader flashes (a human is still near moving parts). Deliberately
    # method-INDEPENDENT, so it runs before the expensive state read.
    # ``print_state == "unknown"`` is Moonraker answering unreadably, never a
    # fake "not printing" (PR #48 posture): it proceeds WITH a plan warning,
    # and the dialog gates it behind an explicit Proceed/Cancel. The
    # network-fallback dict survives for the is_printing check but is
    # classified 'unreadable' here, so unreachable Moonraker confirms too.
    # The 1.0 s timeout keeps a blackholed :7125 from delaying every flash
    # POST.
    print_status = _query_moonraker_print_status(timeout=1.0)
    print_guard = device_scan._print_guard_value(print_status)
    if print_guard == "printing":
        state_label = print_status.get("print_state") or "active"
        return immediate(_command_result(
            normalized_target,
            False,
            f"A print is active (state={state_label}) — stop or cancel it before flashing.",
            "",
            resolved_path,
            flash_device,
            flash_method,
        ))

    state = get_flash_target_state(normalized_target, str(resolved_path), print_status=print_status)
    if not state["flash_supported"]:
        return immediate(_command_result(
            normalized_target,
            False,
            state["flash_reason"] or "Flashing is not supported for this target.",
            "",
            resolved_path,
            flash_device,
            flash_method,
        ))

    method_candidates_list = state.get("flash_method_candidates", [])
    method_candidates = {
        candidate["value"]: candidate
        for candidate in method_candidates_list
    }
    initial_device = (flash_device or "").strip() or state.get("default_flash_device", "")
    requested_method = (flash_method or "").strip()
    resolved_method = requested_method or device_scan._preferred_flash_method_for_device(
        initial_device,
        method_candidates_list,
        state.get("flash_device_candidates", []),
    ) or state.get("default_flash_method", "")
    method_state = method_candidates.get(resolved_method)
    if method_state is None:
        return immediate(_command_result(
            normalized_target,
            False,
            "A supported flash method must be selected for the current target.",
            "",
            resolved_path,
            flash_device,
            flash_method,
        ))

    resolved_device = (flash_device or "").strip() or method_state.get("default_device", "") or state.get("default_flash_device", "")
    # A-S1: resolved_device reaches `make ... FLASH_DEVICE=<device>` (and the
    # dfu-util resolve preview) — reject shell/make metacharacters before ANY
    # method builds a command from it.
    device_error = device_scan._flash_device_unsafe_error(resolved_device)
    if device_error is not None:
        return immediate(_command_result(
            normalized_target,
            False,
            device_error,
            "",
            resolved_path,
            flash_device,
            resolved_method,
        ))
    if method_state["device_required"] and not resolved_device:
        return immediate(_command_result(
            normalized_target,
            False,
            "A flash device is required for the current target.",
            "",
            resolved_path,
            flash_device,
            resolved_method,
        ))

    make_jobs = f"-j{max(1, os.cpu_count() or 1)}"
    plan_warnings: list[str] = []
    if print_guard == "unreadable":
        # The dialog gates this with an explicit confirmation; the job log
        # records it for every path (including the legacy sync route).
        plan_warnings.append(
            "WARNING: print state could not be read — confirm the printer is not actively printing before proceeding."
        )

    if resolved_method == _FLASH_METHOD_DFU_UTIL:
        if not device_scan._is_usb_id(resolved_device):
            return immediate(_command_result(
                normalized_target,
                False,
                "dfu-util requires a USB VID:PID flash device such as 0483:df11.",
                "",
                resolved_path,
                resolved_device,
                resolved_method,
            ))
        flash_command, resolve_error, resolve_log = _resolve_dfu_util_flash_command(
            resolved_path,
            resolved_device,
            _build_artifact_path(normalized_target, resolved_path),
        )
        if flash_command is None:
            return immediate(_command_result(
                normalized_target,
                False,
                resolve_error,
                resolve_log,
                resolved_path,
                resolved_device,
                resolved_method,
            ))
        commands = [
            ["make", "clean"],
            ["make", "olddefconfig"],
            ["make", make_jobs],
            flash_command,
        ]
    elif resolved_method == _FLASH_METHOD_FLASHTOOL:
        katapult_script_path = device_scan._katapult_flashtool_path(normalized_target, resolved_path)
        if katapult_script_path is None:
            return immediate(_command_result(
                normalized_target,
                False,
                "Katapult is not installed on this SBC, so flashtool.py is unavailable.",
                "",
                resolved_path,
                resolved_device,
                resolved_method,
            ))
        artifact_path = _build_artifact_path(normalized_target, resolved_path)
        if artifact_path is None:
            return immediate(_command_result(
                normalized_target,
                False,
                "No flashable build artifact was found. Build the target before flashing with flashtool.py.",
                "",
                resolved_path,
                resolved_device,
                resolved_method,
            ))
        can_device = device_scan._parse_can_flash_device(resolved_device)
        if can_device is not None:
            interface, uuid = can_device
            # flashtool swallows CAN send errors, so silence must never reach
            # the upload: verify the interface is usable first. Failing here
            # returns before the klipper-stop insert, so a precheck failure
            # never touches the service.
            precheck_error = device_scan._can_interface_precheck_error(interface)
            if precheck_error is not None:
                return immediate(_command_result(
                    normalized_target,
                    False,
                    precheck_error,
                    "",
                    resolved_path,
                    resolved_device,
                    resolved_method,
                ))
            plan_warnings.extend(device_scan._flashtool_version_warnings(katapult_script_path))
            flash_command = [
                "python3",
                str(katapult_script_path),
                "-i",
                interface,
                "-f",
                str(artifact_path),
                "-u",
                uuid,
            ]
        elif device_scan._is_usb_id(resolved_device):
            return immediate(_command_result(
                normalized_target,
                False,
                "flashtool.py requires a serial device path or a CAN UUID, not a USB VID:PID.",
                "",
                resolved_path,
                resolved_device,
                resolved_method,
            ))
        else:
            flash_command = [
                "python3",
                str(katapult_script_path),
                "-d",
                resolved_device,
                "-f",
                str(artifact_path),
            ]
        commands = [
            ["make", "clean"],
            ["make", "olddefconfig"],
            ["make", make_jobs],
            flash_command,
        ]
        # Raw UART app-mode needs an explicit entry step: `-f` on a non-USB
        # serial device opens the Katapult protocol WITHOUT ever sending the
        # magic string (SERIAL_BL_REQ is gated behind -r). USB devices
        # (by-id usb-*, by-path *-usb-*, ttyACM) are entered by `-f` itself
        # via DTR@1200 and keep the unchanged single-command shape — a board
        # already in Katapult likewise needs no entry. Decided by CDC-proof
        # device names (MCU by-id names, ttyACM), never by the display-only
        # mode field (D6); USB-UART bridges (CH340/CP210x by-id names) are
        # raw UART and DO get the entry step.
        if can_device is None and device_scan._is_raw_uart_device(resolved_device):
            commands.insert(-1, [
                "python3",
                str(katapult_script_path),
                "-r",
                "-d",
                resolved_device,
            ])
    else:
        flash_command = ["make", "flash", "NOSUDO=1"]
        if resolved_device:
            flash_command.append(f"FLASH_DEVICE={resolved_device}")
        commands = [
            ["make", "clean"],
            ["make", "olddefconfig"],
            flash_command,
        ]

    # Stop Klipper before flashing and restart it afterwards — but only for
    # methods that actually need it. Research matrix (docs/flash-post-flash-research.md):
    # - flashtool serial/CAN and make flash with a serial by-id device: klippy
    #   holds the port the flash tool talks to -> stop REQUIRED.
    # - direct dfu-util (device already in DFU mode) and make flash with a USB
    #   VID:PID (DFU or RP2040 bootrom): separate USB interface -> no stop.
    # When the service is active but the backend can't control it (no
    # passwordless sudo), fail fast with a clear message instead of letting the
    # job die on `sudo: a password is required`.
    cleanup_commands: list[list[str]] = []
    if _flash_method_needs_klipper_stop(resolved_method, resolved_device):
        klipper_stop = klipper_service_stop_command()
        if klipper_stop is not None and not klipper_service_can_control():
            return immediate(_command_result(
                normalized_target,
                False,
                "Klipper is running and this host has no passwordless sudo, so the flash "
                "cannot stop it automatically. Stop Klipper manually "
                "(`sudo systemctl stop klipper`), run the flash, then start it again.",
                "",
                resolved_path,
                resolved_device,
                resolved_method,
            ))
        if klipper_stop is not None:
            commands.insert(0, klipper_stop)
            klipper_start = klipper_service_start_command()
            if klipper_start is not None:
                cleanup_commands.append(klipper_start)
        else:
            # No controllable Klipper SERVICE — but Klipper may still run as
            # a USER-LEVEL process (manual klippy.py, user-scoped unit, dev
            # host) holding the port, which would leave flashtool dying on
            # "Serial device ... in use". Stop exactly the Klipper holder;
            # foreign holders are reported, never killed. KWC cannot restart
            # a process it did not start, so there is no cleanup start —
            # the plan warning says so out loud.
            holder_report = klipper_port_holder_report(resolved_device)
            if holder_report is not None and holder_report["other"]:
                names = ", ".join(
                    f"PID {row['pid']} ({row['cmdline']})" for row in holder_report["other"]
                )
                return immediate(_command_result(
                    normalized_target,
                    False,
                    f"The flash device is held by {names}, which is not Klipper and will not "
                    "be stopped automatically. Stop that process, then flash again.",
                    "",
                    resolved_path,
                    resolved_device,
                    resolved_method,
                ))
            if holder_report is not None and holder_report["klipper"]:
                commands.insert(0, klipper_port_stop_command(resolved_device))
                plan_warnings.append(
                    "Klipper runs as a user-level process and will be stopped for the flash; "
                    "KWC cannot restart it automatically — restart Klipper after the flash finishes."
                )

    return {
        "immediate": False,
        "result": None,
        "commands": commands,
        "checkout_path": str(resolved_path),
        "flash_device": resolved_device,
        "flash_method": resolved_method,
        "cleanup_commands": cleanup_commands,
        "success_markers": _plan_success_markers(commands),
        "plan_warnings": plan_warnings,
    }


def build_flash_target(target: str, checkout_path: str | None = None) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    planned = plan_build_flash_job(normalized_target, checkout_path)
    if planned["immediate"]:
        return planned["result"]

    _start = time.monotonic()
    logger.info("build %s starting at %s", normalized_target, planned["checkout_path"])
    result = _run_commands(
        normalized_target,
        Path(planned["checkout_path"]),
        planned["commands"],
        timeout=900,
    )
    result = finalize_flash_job_result(
        result,
        normalized_target,
        "build",
        planned["checkout_path"],
    )
    logger.info(
        "build %s finished: success=%s artifact=%s (%.0f s)",
        normalized_target,
        result["success"],
        (result.get("primary_artifact") or {}).get("name"),
        time.monotonic() - _start,
    )
    return result


def flash_flash_target(
    target: str,
    checkout_path: str | None = None,
    flash_device: str | None = None,
    flash_method: str | None = None,
) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    planned = plan_flash_flash_job(normalized_target, checkout_path, flash_device, flash_method)
    if planned["immediate"]:
        return planned["result"]

    _start = time.monotonic()
    logger.info(
        "flash %s requested: method=%s device=%s",
        normalized_target,
        flash_method or "(auto)",
        flash_device or "(default)",
    )
    result = _run_commands(
        normalized_target,
        Path(planned["checkout_path"]),
        planned["commands"],
        timeout=900,
        success_markers=planned.get("success_markers"),
        plan_warnings=planned.get("plan_warnings"),
    )
    # Mirror the job runner's semantics: cleanup (e.g. `systemctl start
    # klipper`) always runs after the main sequence — even on failure — so
    # services the flash stopped are guaranteed to come back.
    for command in planned.get("cleanup_commands") or []:
        try:
            cleanup = subprocess.run(
                command,
                cwd=planned["checkout_path"],
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
                # B-G1 sibling (round 3, F-NEW1): the sync-path mirror of
                # the job runner's cleanup — same hermetic env, no ambient
                # srctree.
                env=kconfig_io._hermetic_subprocess_env(),
            )
        except (FileNotFoundError, subprocess.TimeoutExpired):
            continue
        if cleanup.returncode != 0:
            result = _command_result(
                normalized_target,
                False,
                f"Flash completed but cleanup failed: {' '.join(command)} exited with code {cleanup.returncode}.",
                result.get("log", ""),
                planned["checkout_path"],
                planned["flash_device"],
                planned["flash_method"],
            )
            break
    result = finalize_flash_job_result(
        result,
        normalized_target,
        "flash",
        planned["checkout_path"],
        planned["flash_device"],
        planned["flash_method"],
    )
    logger.info(
        "flash %s finished: method=%s device=%s success=%s (%.0f s)",
        normalized_target,
        planned["flash_method"],
        planned["flash_device"],
        result["success"],
        time.monotonic() - _start,
    )
    return result


def get_flash_target_artifact_path(target: str, filename: str, checkout_path: str | None = None) -> Path:
    normalized_target = _require_supported_target(target)
    if not filename or Path(filename).name != filename:
        raise ValueError("Invalid artifact filename")

    # READ path: a caller-supplied checkout_path is NOT consulted (it
    # arrives on GETs, which the Host guard exempts — round-2 planted-
    # checkout chain). Resolution uses settings/env/defaults only; a
    # custom checkout is persisted first through a Host-guarded save.
    resolved_path, error = resolve_flash_target_checkout(
        normalized_target, None, persist=False)
    if resolved_path is None:
        raise FileNotFoundError(error or f"{_target_display_name(normalized_target)} checkout not found")

    artifact_path = resolved_path / "out" / filename
    if not _is_flash_target_artifact(normalized_target, artifact_path):
        raise FileNotFoundError(f"Artifact not found: {filename}")
    return artifact_path


def delete_flash_target_artifact(target: str, filename: str, checkout_path: str | None = None) -> dict[str, Any]:
    normalized_target = _require_supported_target(target)
    artifact_path = get_flash_target_artifact_path(normalized_target, filename, checkout_path)
    checkout_root = artifact_path.parent.parent
    artifact_path.unlink()
    artifacts = list_flash_target_artifacts(normalized_target, checkout_root)
    return {
        "status": "deleted",
        "target": normalized_target,
        "display_name": _target_display_name(normalized_target),
        "filename": filename,
        "checkout_path": str(checkout_root),
        "out_path": str(checkout_root / "out"),
        "artifacts": artifacts,
        "primary_artifact": pick_primary_flash_target_artifact(normalized_target, artifacts),
    }