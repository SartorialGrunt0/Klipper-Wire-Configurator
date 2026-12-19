"""Shared Kconfig-backed build and flash helpers for local firmware targets."""
from __future__ import annotations

import functools
import getpass
import importlib.util
import json
import os
import re
import shlex
import subprocess
import tempfile
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from services.flash_log import logger
from services.native_services import (
    get_default_config_path,
    klipper_port_holder_report,
    klipper_port_stop_command,
    klipper_service_can_control,
    klipper_service_start_command,
    klipper_service_state,
    klipper_service_stop_command,
    load_settings,
    save_settings,
    list_uart_devices,
    list_usb_serial_devices,
    list_can_interfaces,
    query_canbus_uuids,
    _query_moonraker_klippy_state,
    _query_moonraker_print_status,
)
from parser.config_parser import parse_config_file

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
        return not _is_usb_id(flash_device)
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


@functools.lru_cache(maxsize=8)
def _load_kconfiglib_module(module_path: str):
    spec = importlib.util.spec_from_file_location("kwc_target_kconfiglib", module_path)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load kconfiglib from {module_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@contextmanager
def _temporary_env(name: str, value: str):
    previous = os.environ.get(name)
    os.environ[name] = value
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = previous


def _hermetic_subprocess_env() -> dict[str, str]:
    """Environment for subprocesses, minus the srctree parse scratch.

    _temporary_env("srctree", ...) mutates os.environ PROCESS-WIDE while a
    request thread parses a checkout's Kconfig tree (kconfiglib resolves
    relative `source` paths through $srctree only). A build/flash subprocess
    spawned inside that window would inherit the OTHER checkout's srctree and
    make's genconfig step would silently read the wrong arch Kconfig files —
    an autoconf.h with half the CONFIG_ macros missing, i.e. 'undeclared
    identifier' build failures (Trident incident, 2026-12-13). Unset is the
    correct value: builds from a checkout root resolve relative sources via
    the cwd.
    """
    env = dict(os.environ)
    env.pop("srctree", None)
    return env


# Parsed Kconfig trees are expensive (Kconfig(...) walks the whole source
# tree). Cache the parsed tree per (target, checkout, src/Kconfig mtime), but
# NEVER the loaded config state: every request reloads .config fresh so cached
# trees cannot leak mutations from a previous request's assignment preview.
_KCONFIG_TREE_CACHE: dict[tuple[str, str, float], tuple[Any, Any, Path]] = {}
_KCONFIG_TREE_LOCK = threading.Lock()
_KCONFIG_TREE_CACHE_MAX = 8


def _kconfig_src_mtime(checkout_path: Path) -> float:
    try:
        return (checkout_path / "src" / "Kconfig").stat().st_mtime
    except OSError:
        return 0.0


def _invalidate_kconfig_tree_cache(target: str, checkout_path: Path) -> None:
    """Drop cached trees for a checkout (called after .config writes)."""
    prefix = (target, str(checkout_path))
    with _KCONFIG_TREE_LOCK:
        for key in [key for key in _KCONFIG_TREE_CACHE if key[:2] == prefix]:
            del _KCONFIG_TREE_CACHE[key]


def _load_target_kconfig_state(target: str, checkout_path: Path):
    normalized_target = _require_supported_target(target)
    cache_key = (normalized_target, str(checkout_path), _kconfig_src_mtime(checkout_path))

    with _KCONFIG_TREE_LOCK:
        cached = _KCONFIG_TREE_CACHE.get(cache_key)
        if cached is not None:
            kconfiglib, kconf, config_path = cached
        else:
            kconfiglib = _load_kconfiglib_module(str(checkout_path / "lib" / "kconfiglib" / "kconfiglib.py"))
            config_path = checkout_path / ".config"
            with _temporary_env("srctree", str(checkout_path)):
                kconf = kconfiglib.Kconfig(str(checkout_path / "src" / "Kconfig"))
            if len(_KCONFIG_TREE_CACHE) >= _KCONFIG_TREE_CACHE_MAX:
                _KCONFIG_TREE_CACHE.clear()
            _KCONFIG_TREE_CACHE[cache_key] = (kconfiglib, kconf, config_path)

    # Always reload config state fresh: the cached tree is shared and a prior
    # request may have mutated it via assignment previews. This also picks up
    # .config edits made outside the app. When no .config exists, reset the
    # tree to defaults so nothing leaks across requests.
    with _temporary_env("srctree", str(checkout_path)):
        if config_path.is_file():
            kconf.load_config(str(config_path))
        else:
            kconf.unset_values()
    return kconfiglib, kconf, config_path


def _prompt_text(kconfiglib, node) -> str | None:
    if not node.prompt:
        return None
    text, condition = node.prompt
    if condition is not None and not kconfiglib.expr_value(condition):
        return None
    return text


def _symbol_type_name(kconfiglib, symbol) -> str | None:
    mapping = {
        kconfiglib.BOOL: "bool",
        kconfiglib.TRISTATE: "tristate",
        kconfiglib.STRING: "string",
        kconfiglib.INT: "int",
        kconfiglib.HEX: "hex",
    }
    return mapping.get(symbol.orig_type)


def _menu_path(kconfiglib, node) -> list[str]:
    path: list[str] = []
    current = node.parent
    while current is not None:
        prompt = _prompt_text(kconfiglib, current)
        if prompt and (
            current.item is kconfiglib.MENU
            or current.item is kconfiglib.COMMENT
            or getattr(current, "is_menuconfig", False)
            or isinstance(current.item, kconfiglib.Choice)
        ):
            path.append(prompt)
        current = current.parent
    path.reverse()
    return path


def _serialize_assignable(symbol) -> list[str]:
    assignable = getattr(symbol, "assignable", ()) or ()
    values = []
    for value in assignable:
        name = _TRISTATE_VALUE_NAMES.get(value)
        if name is not None:
            values.append(name)
    return values


def _truncate_help(help_text: str, limit: int) -> str:
    if limit <= 0 or len(help_text) <= limit:
        return help_text
    return help_text[:limit].rstrip() + "…"


def _serialize_symbol_field(kconfiglib, node, help_limit: int = 0) -> dict[str, Any] | None:
    symbol = node.item
    if not isinstance(symbol, kconfiglib.Symbol):
        return None
    if symbol.choice is not None:
        return None
    prompt = _prompt_text(kconfiglib, node)
    if not prompt or not symbol.name:
        return None
    kind = _symbol_type_name(kconfiglib, symbol)
    if kind is None:
        return None
    return {
        "id": symbol.name,
        "kind": kind,
        "symbol": symbol.name,
        "prompt": prompt,
        "value": symbol.str_value,
        "help": _truncate_help(node.help or "", help_limit),
        "menu_path": _menu_path(kconfiglib, node),
        "assignable": _serialize_assignable(symbol),
    }


def _serialize_choice_field(kconfiglib, node, help_limit: int = 0) -> dict[str, Any] | None:
    choice = node.item
    if not isinstance(choice, kconfiglib.Choice):
        return None

    prompt = _prompt_text(kconfiglib, node)
    if not prompt:
        return None

    options = []
    child = node.list
    while child is not None:
        child_prompt = _prompt_text(kconfiglib, child)
        child_symbol = child.item
        if child_prompt and isinstance(child_symbol, kconfiglib.Symbol) and child_symbol.name:
            options.append({
                "symbol": child_symbol.name,
                "prompt": child_prompt,
                "selected": choice.selection is child_symbol,
            })
        child = child.next

    if not options:
        return None

    selected = choice.selection.name if choice.selection is not None else ""
    return {
        "id": f"choice:{node.filename}:{node.linenr}",
        "kind": "choice",
        "symbol": None,
        "prompt": prompt,
        "value": selected,
        "help": _truncate_help(node.help or "", help_limit),
        "menu_path": _menu_path(kconfiglib, node),
        "assignable": [option["symbol"] for option in options],
        "options": options,
    }


def _serialize_kconfig_fields(kconfiglib, kconf, help_limit: int = 0) -> list[dict[str, Any]]:
    fields: list[dict[str, Any]] = []
    for node in kconf.node_iter():
        item = node.item
        field: dict[str, Any] | None = None
        if isinstance(item, kconfiglib.Choice):
            field = _serialize_choice_field(kconfiglib, node, help_limit)
        elif isinstance(item, kconfiglib.Symbol):
            field = _serialize_symbol_field(kconfiglib, node, help_limit)
        if field is not None:
            fields.append(field)
    return fields


def _normalize_assignment_value(kconfiglib, symbol, raw_value: str) -> str:
    kind = _symbol_type_name(kconfiglib, symbol)
    value = str(raw_value).strip()
    if kind == "bool":
        return "y" if value.lower() in {"1", "true", "yes", "on", "y"} else "n"
    if kind == "tristate":
        lowered = value.lower()
        if lowered in {"m", "module"}:
            return "m"
        return "y" if lowered in {"1", "true", "yes", "on", "y"} else "n"
    if kind in {"string", "hex"} and len(value) >= 2 and value.startswith('"') and value.endswith('"'):
        # A value pasted in menuconfig shape ("PD3") arrives pre-quoted;
        # the config-line writer supplies the quotes, so keeping the raw
        # form double-escapes it in .config and the firmware build dies in
        # its compile-time-request step (bench repro, 2026-12-13).
        value = value[1:-1].replace('\\"', '"')
    return value


def _assignment_priority(symbol_name: str, kind: str | None) -> tuple[int, str]:
    if symbol_name == "LOW_LEVEL_OPTIONS":
        return (0, symbol_name)
    if kind in {"bool", "tristate"}:
        return (1, symbol_name)
    return (2, symbol_name)


def _assignment_to_config_line(kconfiglib, symbol_name: str, symbol, raw_value: str) -> str:
    kind = _symbol_type_name(kconfiglib, symbol)
    normalized = _normalize_assignment_value(kconfiglib, symbol, raw_value)

    if kind in {"bool", "tristate"}:
        if normalized == "n":
            return f"# CONFIG_{symbol_name} is not set"
        return f"CONFIG_{symbol_name}={normalized}"
    if kind == "string":
        return f"CONFIG_{symbol_name}={json.dumps(normalized)}"
    return f"CONFIG_{symbol_name}={normalized}"


def _apply_assignments_to_kconfig(kconfiglib, kconf, assignments: list[tuple[str, str]]) -> list[str]:
    if not assignments:
        return []

    issues: list[str] = []
    deduped: dict[str, str] = {}
    for symbol_name, raw_value in assignments:
        deduped[symbol_name] = raw_value

    lines: list[tuple[tuple[int, str], str]] = []
    for symbol_name, raw_value in deduped.items():
        symbol = kconf.syms.get(symbol_name)
        if symbol is None:
            issues.append(f"Unknown symbol: {symbol_name}")
            continue
        kind = _symbol_type_name(kconfiglib, symbol)
        lines.append((
            _assignment_priority(symbol_name, kind),
            _assignment_to_config_line(kconfiglib, symbol_name, symbol, raw_value),
        ))

    if not lines:
        return issues

    with tempfile.NamedTemporaryFile("w", delete=False, encoding="utf-8", newline="\n") as fh:
        for _, line in sorted(lines, key=lambda item: item[0]):
            fh.write(line)
            fh.write("\n")
        temp_path = fh.name

    try:
        kconf.load_config(temp_path)
    finally:
        try:
            os.unlink(temp_path)
        except OSError:
            pass

    return issues


def _current_symbol_value(kconf, symbol_name: str) -> str:
    symbol = kconf.syms.get(symbol_name)
    if symbol is None:
        return "n"
    return getattr(symbol, "str_value", "n")


def _enabled_machine_symbols(kconf) -> set[str]:
    candidates = (
        "MACH_RPXXXX",
        "MACH_ATSAM",
        "MACH_ATSAMD",
        "MACH_AVR",
        "MACH_LPC176X",
        "MACH_STM32",
    )
    return {symbol_name for symbol_name in candidates if _current_symbol_value(kconf, symbol_name) == "y"}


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
    match = _CAN_UUID_RE.fullmatch(value.strip())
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
    return _USB_ID_RE.fullmatch(value.strip()) is not None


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
    if not device or _MAKE_FLASH_DEVICE_ALLOWED_RE.fullmatch(device.strip()):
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
    if any(Path(str(token)).name == _STOP_PORT_HOLDER_SCRIPT_NAME for token in command):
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
            preferred_flash_method=_FLASH_METHOD_FLASHTOOL,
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
            preferred_flash_method=_FLASH_METHOD_FLASHTOOL,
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
            env=_hermetic_subprocess_env(),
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
        identifier_match = _DFU_UTIL_USB_ID_RE.search(line)
        if identifier_match is None:
            continue

        value = identifier_match.group(1).lower()
        label = f"DFU device: {value}"
        name_match = _DFU_UTIL_NAME_RE.search(line)
        serial_match = _DFU_UTIL_SERIAL_RE.search(line)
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
            preferred_flash_method=_FLASH_METHOD_DFU_UTIL,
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
        match = _LSUSB_ENTRY_RE.search(line)
        if match is None:
            continue

        value = match.group(1).lower()
        description = match.group(2).strip()
        description_lower = description.lower()
        is_rp2040_boot = _RP2_BOOT_HINT_RE.search(description) is not None
        is_stm32_dfu = _STM32_DFU_HINT_RE.search(description_lower) is not None
        if description and not (is_rp2040_boot or is_stm32_dfu or _DFU_HINT_RE.search(description)):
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
            preferred_flash_method=_FLASH_METHOD_MAKE_FLASH if is_rp2040_boot else _FLASH_METHOD_DFU_UTIL,
            mode="bootloader",
        )
    return candidates


def _dfu_candidates_from_lsusb() -> list[dict[str, str]]:
    return [
        candidate
        for candidate in _parse_lsusb_flash_candidates(_run_optional_text_command(["lsusb"]))
        if _RP2_BOOT_HINT_RE.search(candidate.get("label", "")) is None
    ]


def _rp2040_usb_flash_device_candidates() -> list[dict[str, str]]:
    return [
        candidate
        for candidate in _parse_lsusb_flash_candidates(_run_optional_text_command(["lsusb"]))
        if _RP2_BOOT_HINT_RE.search(candidate.get("label", "")) is not None
    ]


def _dfu_flash_device_candidates() -> list[dict[str, str]]:
    candidates = _parse_dfu_util_flash_candidates(_run_optional_text_command(["dfu-util", "-l"]))
    if candidates:
        return candidates
    return _dfu_candidates_from_lsusb()


def _katapult_flashtool_path(target: str, checkout_path: Path) -> Path | None:
    normalized_target = _require_supported_target(target)
    if normalized_target == "katapult":
        candidate = checkout_path / "scripts" / "flashtool.py"
        return candidate if candidate.is_file() else None

    # Read path of a GET-reachable chain: never persist (round-2).
    katapult_path, _ = resolve_flash_target_checkout("katapult", persist=False)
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
        match = _KATAPULT_QUERY_UUID_RE.search(line)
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
            preferred_flash_method=_FLASH_METHOD_FLASHTOOL,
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
                "preferred_flash_method": _FLASH_METHOD_FLASHTOOL,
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
            "preferred_flash_method": _FLASH_METHOD_FLASHTOOL,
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

    if _parse_can_flash_device(resolved_device) is not None and _FLASH_METHOD_FLASHTOOL in supported_methods:
        return _FLASH_METHOD_FLASHTOOL

    if resolved_device.startswith("/dev/"):
        if _FLASH_METHOD_FLASHTOOL in supported_methods:
            return _FLASH_METHOD_FLASHTOOL
        if _FLASH_METHOD_MAKE_FLASH in supported_methods:
            return _FLASH_METHOD_MAKE_FLASH

    if resolved_device == "first" and _FLASH_METHOD_MAKE_FLASH in supported_methods:
        return _FLASH_METHOD_MAKE_FLASH

    if _is_usb_id(resolved_device):
        if _FLASH_METHOD_DFU_UTIL in supported_methods:
            return _FLASH_METHOD_DFU_UTIL
        if _FLASH_METHOD_MAKE_FLASH in supported_methods:
            return _FLASH_METHOD_MAKE_FLASH

    if _FLASH_METHOD_MAKE_FLASH in supported_methods:
        return _FLASH_METHOD_MAKE_FLASH
    return method_candidates[0]["value"]


def _flash_device_candidates(target: str, kconf, katapult_script_path: Path | None) -> list[dict[str, str]]:
    """Return the static (config-driven) flash device candidates for a target.

    Slow device discovery (USB DFU, serial ports, CAN UUIDs) is performed
    separately via ``scan_flash_target_devices`` so it never blocks the initial
    state load.
    """
    normalized_target = _require_supported_target(target)
    machine_symbols = _enabled_machine_symbols(kconf)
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
    if _current_symbol_value(kconf, "MACH_RPXXXX") == "y":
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
    if any(_current_symbol_value(kconf, symbol_name) == "y" for symbol_name in supported_symbols):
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
    if _current_symbol_value(kconf, "MACH_STM32") == "y":
        return {
            "supported": True,
            "reason": None,
            "device_required": True,
            "device_placeholder": "USB VID:PID for dfu-util, e.g. 0483:df11",
            "default_device": "",
            "help": "Runs `make flash NOSUDO=1 FLASH_DEVICE=...` using Katapult's STM32 DFU flow or a serial flashtool target when a serial device path is selected.",
        }
    if _current_symbol_value(kconf, "MACH_RPXXXX") == "y":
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
    normalized_target = _require_supported_target(target)
    if normalized_target == "klipper":
        return _klipper_flash_capabilities(kconf)
    return _katapult_flash_capabilities(kconf)


def _dfu_util_flash_capabilities(kconf, device_candidates: list[dict[str, str]]) -> dict[str, Any]:
    if _current_symbol_value(kconf, "MACH_STM32") != "y":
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
    if not (_enabled_machine_symbols(kconf) & supported_symbols):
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
            "value": _FLASH_METHOD_MAKE_FLASH,
            "label": "make flash",
            "description": "Use the target Makefile's configured flash workflow.",
            **make_capabilities,
        })
    if dfu_capabilities["supported"]:
        candidates.append({
            "value": _FLASH_METHOD_DFU_UTIL,
            "label": "dfu-util",
            "description": "Run dfu-util directly for STM32 DFU targets.",
            **dfu_capabilities,
        })
    if flashtool_capabilities["supported"]:
        candidates.append({
            "value": _FLASH_METHOD_FLASHTOOL,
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
    if _FLASH_METHOD_MAKE_FLASH in values:
        return _FLASH_METHOD_MAKE_FLASH
    return method_candidates[0]["value"]


def _flash_reason(method_candidates: list[dict[str, Any]], make_capabilities: dict[str, Any]) -> str | None:
    if method_candidates:
        return None
    return make_capabilities.get("reason") or "No supported flash methods are available for the current target."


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

    kconfiglib, kconf, config_path = _load_target_kconfig_state(normalized_target, resolved_path)
    issues = _apply_assignments_to_kconfig(kconfiglib, kconf, assignments or [])
    artifacts = list_flash_target_artifacts(normalized_target, resolved_path)
    flash_capabilities = _flash_capabilities(normalized_target, kconf)
    katapult_script_path = _katapult_flashtool_path(normalized_target, resolved_path)
    flash_device_candidates = _flash_device_candidates(normalized_target, kconf, katapult_script_path)
    flash_method_candidates = _flash_method_candidates(
        normalized_target,
        kconf,
        flash_device_candidates,
        katapult_script_path,
    )
    default_flash_method = _default_flash_method(flash_method_candidates, flash_device_candidates)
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
        "fields": _serialize_kconfig_fields(kconfiglib, kconf, help_limit),
        "artifacts": artifacts,
        "primary_artifact": pick_primary_flash_target_artifact(normalized_target, artifacts),
        "flash_supported": bool(flash_method_candidates),
        "flash_reason": _flash_reason(flash_method_candidates, flash_capabilities),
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
        state["print_guard"] = _print_guard_value(print_status)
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

    kconfiglib, kconf, config_path = _load_target_kconfig_state(normalized_target, resolved_path)
    issues = _apply_assignments_to_kconfig(kconfiglib, kconf, assignments)
    kconf.write_config(str(config_path))
    logger.info("saved %s .config to %s (%d assignments)", normalized_target, config_path, len(assignments))
    state = get_flash_target_state(normalized_target, str(resolved_path), help_limit=help_limit)
    # The tree itself is unchanged by a .config write (fresh loads pick up the
    # new file), but drop the cached entry anyway so the next request re-parses
    # from the on-disk state without any doubt.
    _invalidate_kconfig_tree_cache(normalized_target, resolved_path)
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
    _kconfiglib, kconf, _config_path = _load_target_kconfig_state(normalized_target, resolved_path)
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

    kconfiglib, kconf, _config_path = _load_target_kconfig_state(normalized_target, resolved_path)
    katapult_script_path = _katapult_flashtool_path(normalized_target, resolved_path)

    candidates: list[dict[str, str]] = []
    seen_values: set[str] = set()

    # RP2040 USB bootloader devices (lsusb, fast). Listed for both targets
    # regardless of the checkout's current .config MCU: the dropdown shows what
    # is physically connected and flashable, and the user may reconfigure the
    # checkout for the discovered board (e.g. Katapult on an RP2040 EBB).
    if normalized_target in {"klipper", "katapult"}:
        for candidate in _rp2040_usb_flash_device_candidates():
            _append_flash_device_candidate(
                candidates, seen_values,
                candidate["value"], candidate["label"],
                transport=candidate.get("transport") or "usb_id",
                interface=candidate.get("interface"),
                mode=candidate.get("mode"),
            )

    # STM32 DFU devices (dfu-util -l or lsusb, fast). Same reasoning: both
    # targets can flash a board sitting in its STM32 ROM bootloader.
    for candidate in _dfu_flash_device_candidates():
        _append_flash_device_candidate(
            candidates, seen_values,
            candidate["value"], candidate["label"],
            transport=candidate.get("transport") or "usb_id",
            interface=candidate.get("interface"),
            mode=candidate.get("mode"),
        )

    # CAN UUIDs — the probe depends on bus ownership: flashtool -q starts
    # with a CLEAR_NODE_ID broadcast and would un-assign every node a
    # running klippy owns. See _can_flash_device_candidates.
    for candidate in _can_flash_device_candidates(katapult_script_path):
        _append_flash_device_candidate(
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
    for candidate in _serial_flash_device_candidates():
        _append_flash_device_candidate(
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
            env=_hermetic_subprocess_env(),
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
            env=_hermetic_subprocess_env(),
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
    if len(parts) > 1 and _is_klipper_stop_command(parts):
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
            if _is_klipper_stop_command(command):
                recheck_error, recheck_log = _print_recheck_before_stop()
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
                env=_hermetic_subprocess_env(),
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
    print_guard = _print_guard_value(print_status)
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
    resolved_method = requested_method or _preferred_flash_method_for_device(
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
    device_error = _flash_device_unsafe_error(resolved_device)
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
        if not _is_usb_id(resolved_device):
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
        katapult_script_path = _katapult_flashtool_path(normalized_target, resolved_path)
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
        can_device = _parse_can_flash_device(resolved_device)
        if can_device is not None:
            interface, uuid = can_device
            # flashtool swallows CAN send errors, so silence must never reach
            # the upload: verify the interface is usable first. Failing here
            # returns before the klipper-stop insert, so a precheck failure
            # never touches the service.
            precheck_error = _can_interface_precheck_error(interface)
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
            plan_warnings.extend(_flashtool_version_warnings(katapult_script_path))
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
        elif _is_usb_id(resolved_device):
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
        if can_device is None and _is_raw_uart_device(resolved_device):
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
                env=_hermetic_subprocess_env(),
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