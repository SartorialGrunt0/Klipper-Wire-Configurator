"""Kconfig engine (kconfiglib loading, tree cache, symbol fields, assignments); split out of flash_targets.py (LF-B4)."""
from __future__ import annotations

import functools
import importlib.util
import json
import os
import tempfile
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import services.flash_targets as flash_targets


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
    normalized_target = flash_targets._require_supported_target(target)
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
        name = flash_targets._TRISTATE_VALUE_NAMES.get(value)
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
