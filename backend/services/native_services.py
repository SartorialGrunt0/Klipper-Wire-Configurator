"""Native (printer-host) services — device detection, config file I/O, layout persistence."""
from __future__ import annotations

import getpass
import glob
import logging
import os
import json
import re
import platform
import socket
import subprocess
import time
import httpx
from pathlib import Path
from typing import Any, Iterator, TypedDict

from services import stop_klipper_port_holder
from services.secure_state import write_private_json
from urllib.parse import quote, unquote

# Regex for extracting CAN bus UUIDs from canbus_query.py output
# canbus_query.py prints "Found canbus_uuid=XXXXXXXXXXXX, Application: Klipper".
# The Application field is OPTIONAL (older klipper trees omit it): capture it
# when present so callers can classify the responder; absent/blank stays None
# — never a default claim (PR #55 A-L1).
_CANBUS_UUID_RE = re.compile(
    r"canbus_uuid=([0-9a-fA-F]+)(?:,\s*Application:\s*([^,\r\n]+))?"
)
_KLIPPY_SECTION_RE = re.compile(r"section ['\"]?([^'\"]+)['\"]?", re.IGNORECASE)
_KLIPPY_OPTION_RE = re.compile(r"option ['\"]?([^'\"]+)['\"]?", re.IGNORECASE)


# ── Platform detection ──────────────────────────────────────────


OFF_HOST_WARNING = (
    "KWC is not running on a Linux printer host - device lists, the Klipper "
    "socket, and firmware tooling will find nothing here."
)


def is_native_platform() -> bool:
    """True on Linux (Raspberry Pi / SBC) - a plain platform fact.

    There is no override variable: the backend boots on every OS and the
    native services degrade defensively off-host (empty device lists, 503
    from the missing Klipper socket). The only consumers are the two boot
    warnings (`main._warn_off_host`, `mcp_server.run_stdio`); no request
    path may call this (locked by tests/test_no_platform_guards.py).
    """
    return platform.system() == "Linux"


# ── Device detection ────────────────────────────────────────────


class DeviceInfo(TypedDict):
    path: str
    description: str
    by_id: str  # symlink under /dev/serial/by-id (USB only)


def list_usb_serial_devices() -> list[DeviceInfo]:
    """List USB serial devices via /dev/serial/by-id/."""
    by_id_dir = Path("/dev/serial/by-id")
    devices: list[DeviceInfo] = []
    if not by_id_dir.is_dir():
        return devices
    for link in sorted(by_id_dir.iterdir()):
        try:
            real = link.resolve()
            devices.append({
                "path": str(real),
                "description": link.name,
                "by_id": str(link),
            })
        except OSError:
            continue
    return devices


def list_can_interfaces() -> list[dict]:
    """List CAN network interfaces."""
    interfaces: list[dict] = []
    net_dir = Path("/sys/class/net")
    if not net_dir.is_dir():
        return interfaces
    for iface in sorted(net_dir.iterdir()):
        type_file = iface / "type"
        try:
            iface_type = type_file.read_text().strip()
            # ARPHRD_CAN = 280
            if iface_type == "280":
                operstate_file = iface / "operstate"
                state = "unknown"
                if operstate_file.exists():
                    state = operstate_file.read_text().strip()
                # Try to get bitrate
                bitrate = None
                try:
                    result = subprocess.run(
                        ["ip", "-details", "link", "show", iface.name],
                        capture_output=True, text=True, timeout=5,
                    )
                    for line in result.stdout.splitlines():
                        if "bitrate" in line:
                            parts = line.split()
                            idx = parts.index("bitrate") + 1
                            if idx < len(parts):
                                bitrate = int(parts[idx])
                except (subprocess.SubprocessError, ValueError, IndexError):
                    pass
                interfaces.append({
                    "name": iface.name,
                    "state": state,
                    "bitrate": bitrate,
                })
        except (OSError, ValueError):
            continue
    return interfaces


def list_uart_devices() -> list[DeviceInfo]:
    """List UART/serial devices (/dev/ttyAMA*, /dev/ttyS*, /dev/ttyUSB*)."""
    patterns = ["/dev/ttyAMA*", "/dev/ttyS*", "/dev/ttyUSB*", "/dev/ttyACM*"]
    seen: set[str] = set()
    devices: list[DeviceInfo] = []
    for pattern in patterns:
        for path_str in sorted(glob.glob(pattern)):
            path = Path(path_str)
            real = str(path.resolve())
            if real in seen:
                continue
            seen.add(real)
            devices.append({
                "path": path_str,
                "description": path.name,
                "by_id": "",
            })
    return devices


def get_all_devices() -> dict:
    """Return all detected devices grouped by type."""
    return {
        "usb_serial": list_usb_serial_devices(),
        "can": list_can_interfaces(),
        "uart": list_uart_devices(),
    }


def query_canbus_uuids(interface: str = "can0") -> dict:
    """Query CAN bus for device UUIDs using Klipper's canbus_query.py.

    First checks if the CAN interface exists and is up, then runs the query script.
    Returns a dict with 'uuids' list, an 'applications' map (lowercased
    uuid -> the OBSERVED Application field canbus_query.py printed beside it,
    or None when absent/blank — never a default claim, PR #55 A-L1), and an
    optional 'error' message.
    """
    result: dict = {"uuids": [], "applications": {}, "interface": interface, "error": None}

    # Check if interface exists using ip command
    try:
        check = subprocess.run(
            ["ip", "-s", "-d", "link", "show", interface],
            capture_output=True, text=True, timeout=5,
        )
        if check.returncode != 0 or "does not exist" in check.stderr:
            result["error"] = f"CAN interface '{interface}' does not exist. " \
                              f"Ensure the CAN interface is configured and up."
            return result
    except (subprocess.SubprocessError, OSError) as exc:
        result["error"] = f"Failed to check CAN interface: {exc}"
        return result

    # Find the canbus_query.py script
    user = getpass.getuser()
    script_candidates = [
        Path(f"/home/{user}/klipper/scripts/canbus_query.py"),
        Path("/home/pi/klipper/scripts/canbus_query.py"),
    ]
    klippy_env_candidates = [
        Path(f"/home/{user}/klippy-env/bin/python"),
        Path("/home/pi/klippy-env/bin/python"),
    ]

    script_path = None
    for candidate in script_candidates:
        if candidate.is_file():
            script_path = candidate
            break

    python_path = None
    for candidate in klippy_env_candidates:
        if candidate.is_file():
            python_path = candidate
            break

    if not script_path:
        result["error"] = "Klipper canbus_query.py script not found. " \
                          "Ensure Klipper is installed."
        return result

    if not python_path:
        # Fall back to system python
        python_path = Path("python3")

    # Run the canbus query
    try:
        query = subprocess.run(
            [str(python_path), str(script_path), interface],
            capture_output=True, text=True, timeout=10,
        )
        # Parse output for UUIDs — format: "Found canbus_uuid=XXXXXXXXXXXX, Application: Klipper".
        # The Application field is optional: record it per-uuid when present
        # (None otherwise) so callers can classify the responder honestly.
        for line in query.stdout.splitlines():
            match = _CANBUS_UUID_RE.search(line)
            if match:
                result["uuids"].append(match.group(1))
                result["applications"][match.group(1).lower()] = (match.group(2) or "").strip() or None
        if query.returncode != 0 and not result["uuids"]:
            stderr_msg = query.stderr.strip()
            if stderr_msg:
                result["error"] = f"CAN bus query failed: {stderr_msg}"
            else:
                result["error"] = "CAN bus query returned no devices."
    except subprocess.TimeoutExpired:
        result["error"] = "CAN bus query timed out. Check that the CAN interface is active."
    except (subprocess.SubprocessError, OSError) as exc:
        result["error"] = f"Failed to run CAN bus query: {exc}"

    return result


# ── Config file I/O ────────────────────────────────────────────


def get_default_config_path() -> str:
    """Return the default Klipper config directory."""
    user = getpass.getuser()
    return f"/home/{user}/printer_data/config"


# Klipper's SAVE_CONFIG writes timestamped backups (printer-YYYYMMDD_HHMMSS.cfg)
# into the config dir. KWC treats those as noise: they must never appear in
# config listings, get auto-opened, or be offered to the AI as editable files.
# The pattern is deliberately narrow — 8-digit date + underscore + digits —
# so example configs named printer-<model>-<year>.cfg never match.
_BACKUP_CONFIG_RE = re.compile(r"^printer-\d{8}_\d+\.cfg$", re.IGNORECASE)


def is_backup_config_file(name: str) -> bool:
    """Return True when ``name`` is a Klipper SAVE_CONFIG backup file.

    Applies to the basename so paths like ``backups/printer-20250810_142619.cfg``
    are matched the same as the bare filename.
    """
    return bool(_BACKUP_CONFIG_RE.match(Path(name).name))


def iter_user_config_files(
    *,
    scan_dir: Path | None,
    system_path: Path | None = None,
    label: str = "imported",
) -> Iterator[tuple[Path, str, str]]:
    """Yield ``(cfg_file, rel_path, label)`` for every user-config .cfg file.

    THE single user-config inventory iterator — one place owns:

    * **root precedence**: ``scan_dir`` (the imported/local dir, labelled
      ``label``) FIRST, then ``system_path`` (always labelled ``"pi-native"``).
      Local-first is the order ``mcp_server._resolve_user_config_file`` serves
      reads in, so listing, search, mirror and resolution agree on which file
      owns a duplicated name.
    * the Klipper SAVE_CONFIG backup filter (``is_backup_config_file``);
    * OSError skipping for missing/unreadable roots;
    * deterministic sorted order within each root.

    Pure over its injected paths: callers resolve their own module constants
    (``LOCAL_CONFIGS_DIR`` / ``_system_config_path()``) at call time so tests
    that patch those stay live. ``None`` for a root skips it.
    """
    roots: list[tuple[Path | None, str]] = [
        (scan_dir, label),
        (system_path, "pi-native"),
    ]
    for root, root_label in roots:
        if root is None:
            continue
        try:
            if not root.is_dir():
                continue
        except OSError:
            logging.getLogger(__name__).warning(
                "iter_user_config_files: skipping unreadable root %s",
                root, exc_info=True,
            )
            continue
        # os.walk (not Path.rglob) because pathlib's rglob SWALLOWS
        # PermissionError and returns [], so an unreadable root/subdir
        # would silently yield nothing with no diagnostics; os.walk's
        # onerror surfaces it. Same deterministic sorted-path order as
        # the old sorted(root.rglob("*.cfg")).
        candidates: list[Path] = []

        def _on_walk_error(exc: OSError, _root: Path = root) -> None:
            logging.getLogger(__name__).warning(
                "iter_user_config_files: skipping unreadable path %s under %s: %s",
                getattr(exc, "filename", None) or _root, _root, exc,
            )

        for dirpath, _dirnames, filenames in os.walk(root, onerror=_on_walk_error):
            base = Path(dirpath)
            for name in filenames:
                if name.endswith(".cfg"):
                    candidates.append(base / name)
        candidates.sort()
        for cfg_file in candidates:
            if is_backup_config_file(cfg_file.name):
                continue
            try:
                rel = cfg_file.relative_to(root).as_posix()
            except ValueError:
                continue
            yield cfg_file, rel, root_label


def load_native_project(base: Path, seed_files: list[str]) -> tuple[dict, dict, list[str]]:
    """Read seed config files from ``base`` and expand to the ON-DISK include
    closure, mirroring Klipper's configfile.py _resolve_include.

    Shared by the /api/native/config-files/read route and the MCP
    validate_config_project tool so the V2.6.0 symlink-closure semantics
    (third-party .cfg files symlinked INTO the config dir are followed even
    though list_config_files hides them behind the traversal guard; include
    specs resolve relative to the INCLUDING file; only ACTIVE includes are
    followed; globs are skipped) can never fork between the two surfaces.

    Returns ``(configs, raw_texts, skipped_includes)``:
      - configs: filename -> parsed ConfigFile (keys are POSIX relative paths)
      - raw_texts: filename -> file text
      - skipped_includes: include specs skipped as glob/escaping/missing
    Raises ValueError on a requested filename that escapes the config dir.
    """
    # Validate requested paths stay under base (don't resolve symlinks).
    for fn in seed_files:
        if '..' in fn or fn.startswith('/'):
            raise ValueError(f"Invalid filename: {fn}")
        candidate = base / fn
        try:
            candidate.relative_to(base)
        except ValueError:
            raise ValueError(f"Invalid filename: {fn}")

    from parser.config_parser import parse_config

    configs: dict = {}
    raw_texts: dict[str, str] = {}
    skipped: list[str] = []
    for fn in seed_files:
        file_path = base / fn
        if not file_path.exists():
            continue
        text = read_config_file(str(file_path))
        configs[fn] = parse_config(text, fn)
        raw_texts[fn] = text

    pending = list(configs)
    while pending:
        fn = pending.pop()
        for include_spec in configs[fn].includes:
            spec = include_spec.strip()
            if not spec:
                continue
            inc_dir = os.path.dirname(fn.replace("\\", "/"))
            rel = os.path.normpath(
                os.path.join(inc_dir, spec) if inc_dir else spec
            )
            # The include ENTRY must stay lexically inside the config dir (the
            # same boundary the requested-name check enforces); its symlink
            # target may live anywhere, exactly like Klipper.
            if os.path.isabs(rel) or Path(rel).parts[0] == "..":
                skipped.append(spec)
                continue
            if rel in configs:
                continue
            if glob.has_magic(rel):
                # Globs are never resolvable in-memory; legal when empty.
                skipped.append(spec)
                continue
            file_path = base / rel
            if not file_path.exists():  # follows symlinks
                skipped.append(spec)
                continue
            text = read_config_file(str(file_path))
            configs[rel] = parse_config(text, rel)
            raw_texts[rel] = text
            pending.append(rel)

    return configs, raw_texts, skipped


def list_config_files(config_dir: str) -> list[dict]:
    """List .cfg files in the given directory and its subdirectories.

    Follows symlinks for the root directory itself but skips any discovered
    file whose resolved path escapes the resolved config directory root,
    preventing symlink-based directory traversal.
    """
    path = Path(config_dir)
    if not path.is_dir():
        return []
    resolved_base = path.resolve()
    files = []
    for f, rel_posix, _label in iter_user_config_files(scan_dir=path):
        if not f.is_file():
            continue
        # Klipper SAVE_CONFIG backups are excluded by the inventory iterator
        # so no UI or AI surface ever offers them.
        # Guard against symlinks inside the config dir pointing outside it.
        # Resolve once and reuse for both the containment check and stat calls.
        resolved_f = f.resolve()
        try:
            resolved_f.relative_to(resolved_base)
        except ValueError:
            continue
        stat = resolved_f.stat()
        files.append({
            "name": rel_posix,
            "path": str(f),
            "size": stat.st_size,
            "modified": stat.st_mtime,
        })
    return files


def read_config_file(file_path: str) -> str:
    """Read a config file's contents. Path must be under the allowed config dir."""
    path = Path(file_path)
    if not path.is_file():
        raise FileNotFoundError(f"Config file not found: {file_path}")
    return path.read_text(encoding="utf-8", errors="replace")


def write_config_file(file_path: str, content: str) -> None:
    """Write content to a config file."""
    path = Path(file_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


# ── Layout persistence ─────────────────────────────────────────

_LAYOUT_DIR = Path(os.environ.get(
    "KWC_LAYOUT_DIR",
    os.path.expanduser("~/.config/klipper-wire-configurator"),
))


def _layout_file() -> Path:
    _LAYOUT_DIR.mkdir(parents=True, exist_ok=True)
    return _LAYOUT_DIR / "layout.json"


def save_layout(data: dict) -> None:
    """Persist the UI layout to disk."""
    _layout_file().write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_layout() -> dict | None:
    """Load the persisted UI layout, or None if none exists."""
    lf = _layout_file()
    if not lf.exists():
        return None
    try:
        return json.loads(lf.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None


def delete_layout() -> bool:
    """Delete the persisted layout file."""
    lf = _layout_file()
    if lf.exists():
        lf.unlink()
        return True
    return False


# ── Settings persistence ───────────────────────────────────────


def _settings_file() -> Path:
    _LAYOUT_DIR.mkdir(parents=True, exist_ok=True)
    return _LAYOUT_DIR / "settings.json"


def load_settings() -> dict:
    """Load native settings (config path, etc.)."""
    sf = _settings_file()
    defaults = {"config_path": get_default_config_path()}
    if not sf.exists():
        return defaults
    try:
        data = json.loads(sf.read_text(encoding="utf-8"))
        return {**defaults, **data}
    except (json.JSONDecodeError, OSError):
        return defaults


def save_settings(data: dict) -> None:
    """Save native settings.

    settings.json can carry the Moonraker token, so it gets the same
    owner-only mode api_keys.json promises (PR #48 B-08). Written through
    the shared secure_state writer — temp file created 0600 + os.replace,
    mode verified — the pattern A-05 retired for api_keys.json.
    """
    write_private_json(
        _settings_file(), data,
        logger=logging.getLogger(__name__), label="settings.json")


# ── Flash profile persistence ─────────────────────────────────


def _validated_flash_profile_target(target: str) -> str:
    normalized = str(target).strip().lower()
    if normalized not in {"klipper", "katapult"}:
        raise ValueError(f"Unsupported flash profile target: {target}")
    return normalized


def _normalize_flash_profile_name(name: str) -> str:
    normalized = str(name).strip()
    if not normalized:
        raise ValueError("Flash profile name cannot be empty")
    if len(normalized) > 120:
        raise ValueError("Flash profile name must be 120 characters or fewer")
    return normalized


def _flash_profiles_dir(target: str | None = None) -> Path:
    base = _LAYOUT_DIR / "flash_profiles"
    base.mkdir(parents=True, exist_ok=True)
    if target is None:
        return base
    target_dir = base / _validated_flash_profile_target(target)
    target_dir.mkdir(parents=True, exist_ok=True)
    return target_dir


def _flash_profile_file(target: str, name: str) -> Path:
    normalized_name = _normalize_flash_profile_name(name)
    filename = f"{quote(normalized_name, safe='')}.json"
    return _flash_profiles_dir(target) / filename


def _normalize_flash_profile_assignments(assignments: Any) -> list[dict[str, str]]:
    if not isinstance(assignments, list):
        return []

    result: list[dict[str, str]] = []
    for item in assignments:
        if not isinstance(item, dict):
            continue
        symbol = item.get("symbol")
        value = item.get("value")
        if not isinstance(symbol, str) or not isinstance(value, str):
            continue
        normalized_symbol = symbol.strip()
        if not normalized_symbol:
            continue
        result.append({
            "symbol": normalized_symbol,
            "value": value,
        })
    return result


def _flash_profile_payload(target: str, name: str, data: dict[str, Any]) -> dict[str, Any]:
    normalized_target = _validated_flash_profile_target(target)
    normalized_name = _normalize_flash_profile_name(name)
    return {
        "version": 1,
        "name": normalized_name,
        "target": normalized_target,
        "checkout_path": str(data.get("checkout_path") or ""),
        "flash_device": str(data.get("flash_device") or ""),
        "flash_method": str(data.get("flash_method") or ""),
        "assignments": _normalize_flash_profile_assignments(data.get("assignments")),
    }


def load_flash_profile(target: str, name: str) -> dict[str, Any]:
    normalized_target = _validated_flash_profile_target(target)
    profile_path = _flash_profile_file(normalized_target, name)
    if not profile_path.is_file():
        raise FileNotFoundError(f"Flash profile not found: {name}")

    try:
        raw_data = json.loads(profile_path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        raise ValueError(f"Flash profile is invalid: {name}") from exc

    if not isinstance(raw_data, dict):
        raise ValueError(f"Flash profile is invalid: {name}")

    payload = _flash_profile_payload(normalized_target, str(raw_data.get("name") or unquote(profile_path.stem)), raw_data)
    stat = profile_path.stat()
    return {
        **payload,
        "created": stat.st_ctime,
        "modified": stat.st_mtime,
    }


def list_flash_profiles(target: str) -> list[dict[str, Any]]:
    normalized_target = _validated_flash_profile_target(target)
    profiles: list[dict[str, Any]] = []
    for profile_path in _flash_profiles_dir(normalized_target).glob("*.json"):
        try:
            payload = load_flash_profile(normalized_target, unquote(profile_path.stem))
        except (FileNotFoundError, ValueError, OSError):
            continue
        profiles.append({
            "name": payload["name"],
            "target": normalized_target,
            "checkout_path": payload["checkout_path"],
            "flash_device": payload["flash_device"],
            "flash_method": payload["flash_method"],
            "assignment_count": len(payload["assignments"]),
            "created": payload["created"],
            "modified": payload["modified"],
        })

    profiles.sort(key=lambda item: (-item["modified"], item["name"].lower()))
    return profiles


def save_flash_profile(target: str, name: str, data: dict[str, Any], overwrite: bool = False) -> dict[str, Any]:
    normalized_target = _validated_flash_profile_target(target)
    payload = _flash_profile_payload(normalized_target, name, data)
    profile_path = _flash_profile_file(normalized_target, payload["name"])
    if profile_path.exists() and not overwrite:
        raise FileExistsError(f"Flash profile already exists: {payload['name']}")
    if overwrite and profile_path.exists():
        # Atomic replace: write to a temp file in the same directory, then rename.
        temp_path = profile_path.with_name(f"{profile_path.name}.tmp")
        temp_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        temp_path.replace(profile_path)
    else:
        profile_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return load_flash_profile(normalized_target, payload["name"])


def delete_flash_profile(target: str, name: str) -> bool:
    normalized_target = _validated_flash_profile_target(target)
    profile_path = _flash_profile_file(normalized_target, name)
    if not profile_path.exists():
        return False
    profile_path.unlink()
    return True


# ── Klipper API helpers ───────────────────────────────────────


def _klipper_socket_candidates() -> list[Path]:
    """Return possible Klipper API socket paths (first existing path is used)."""
    env_socket = os.environ.get("KWC_KLIPPER_SOCKET")
    candidates = [
        env_socket,
        "/tmp/klippy_uds",
        "/home/pi/printer_data/comms/klippy.sock",
        f"/home/{getpass.getuser()}/printer_data/comms/klippy.sock",
    ]
    paths: list[Path] = []
    seen: set[str] = set()
    for value in candidates:
        if not value:
            continue
        if value in seen:
            continue
        seen.add(value)
        paths.append(Path(value))
    return paths


def _send_klipper_request(method: str, params: dict[str, Any] | None = None, timeout: float = 10.0) -> dict:
    """Send a single request to Klipper's Unix socket API and return its result."""
    payload = {"id": 1, "method": method, "params": params or {}}
    frame = (json.dumps(payload, separators=(",", ":")) + "\x03").encode("utf-8")

    existing_paths = [p for p in _klipper_socket_candidates() if p.exists()]
    if not existing_paths:
        raise FileNotFoundError("Klipper API socket not found. Set KWC_KLIPPER_SOCKET if your socket path is custom.")

    last_error: Exception | None = None
    for socket_path in existing_paths:
        try:
            with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as client:
                client.settimeout(timeout)
                client.connect(str(socket_path))
                client.sendall(frame)

                buffer = b""
                while True:
                    chunk = client.recv(4096)
                    if not chunk:
                        break
                    buffer += chunk
                    while b"\x03" in buffer:
                        raw, buffer = buffer.split(b"\x03", 1)
                        if not raw:
                            continue
                        response = json.loads(raw.decode("utf-8", errors="replace"))
                        if response.get("id") != payload["id"]:
                            continue
                        if "error" in response:
                            error = response["error"]
                            if isinstance(error, dict):
                                message = error.get("message", str(error))
                            else:
                                message = str(error)
                            raise RuntimeError(f"Klipper API error: {message}")
                        return {
                            "socket_path": str(socket_path),
                            "result": response.get("result", {}),
                        }
        except (OSError, TimeoutError, ValueError, RuntimeError) as exc:
            last_error = exc
            continue

    raise RuntimeError(f"Unable to communicate with Klipper API: {last_error}")


def firmware_restart_klipper() -> dict:
    """Request FIRMWARE_RESTART from Klipper via the API socket."""
    response = _send_klipper_request("gcode/firmware_restart")
    return {
        "status": "ok",
        "method": "gcode/firmware_restart",
        "socket_path": response["socket_path"],
    }


# ── Klipper service control (systemctl) ────────────────────────

_KLIPPER_SERVICE_NAME = os.environ.get("KWC_KLIPPER_SERVICE", "klipper")


def _klipper_service_command(action: str) -> list[str]:
    """Build a systemctl command for the Klipper service."""
    if os.geteuid() == 0:
        return ["systemctl", action, _KLIPPER_SERVICE_NAME]
    # `sudo -n` fails fast instead of hanging on a password prompt; the flash
    # job surfaces the error if the user lacks passwordless sudo.
    return ["sudo", "-n", "systemctl", action, _KLIPPER_SERVICE_NAME]


def klipper_service_state() -> str:
    """Return 'active', 'inactive', 'failed', or '' (no such service)."""
    try:
        completed = subprocess.run(
            ["systemctl", "is-active", _KLIPPER_SERVICE_NAME],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    state = (completed.stdout or completed.stderr or "").strip()
    return state if state in {"active", "inactive", "failed"} else ""


def klipper_service_can_control() -> bool:
    """True when the backend can stop/start the Klipper service itself.

    Root can always control it; a non-root backend needs passwordless sudo
    (`sudo -n true`), otherwise the orchestrated stop/start would fail mid-job
    with ``sudo: a password is required``.
    """
    if os.geteuid() == 0:
        return True
    try:
        completed = subprocess.run(
            ["sudo", "-n", "true"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


def klipper_service_stop_command() -> list[str] | None:
    """Return the stop command when the service is active, else None.

    Returns None on hosts without a running Klipper service so flash jobs
    there (e.g. the dev Pi) skip orchestration entirely.
    """
    if klipper_service_state() != "active":
        return None
    return _klipper_service_command("stop")


def klipper_service_start_command() -> list[str] | None:
    """Return the start command; callers only invoke it after a stop ran."""
    return _klipper_service_command("start")


# ── User-level Klipper (process holding a serial device) ─────────
#
# Hosts where Klipper is NOT a systemd service (manual klippy.py launches,
# user-scoped units, dev boxes) still run a klippy that holds the serial
# port flashtool needs. These plan-time helpers detect exactly that holder;
# the kill/wait loop itself lives in stop_klipper_port_holder.py, which the
# job runner executes as the plan's stop step (fresh discovery at run time,
# never a planned PID).

_STOP_PORT_HOLDER_SCRIPT = Path(__file__).resolve().parent / "stop_klipper_port_holder.py"


def klipper_port_holder_report(device: str) -> dict[str, list[dict]] | None:
    """Plan-time scan of a serial flash device's process holders.

    None when `device` is not an existing /dev/tty path (CAN id, USB
    VID:PID, absent device) — callers keep the service-only behavior for
    those shapes. Otherwise {"klipper": [row...], "other": [row...]}.
    Same-user holders only; a service-managed (other-user) klippy is the
    systemctl path's job and shows here as no holder at all.
    """
    if not stop_klipper_port_holder.is_serial_device_path(device):
        return None
    holders = stop_klipper_port_holder.scan_port_holders(device)
    return {
        "klipper": [row for row in holders if row["is_klipper"]],
        "other": [row for row in holders if not row["is_klipper"]],
    }


def klipper_port_stop_command(device: str) -> list[str]:
    """The job-runner step that frees `device` from a user-level Klipper."""
    return ["python3", str(_STOP_PORT_HOLDER_SCRIPT), device]


def _klippy_log_candidates() -> list[Path]:
    """Return likely klippy.log file locations."""
    env_log = os.environ.get("KWC_KLIPPY_LOG")
    user = getpass.getuser()
    candidates = [
        env_log,
        f"/home/{user}/printer_data/logs/klippy.log",
        "/home/pi/printer_data/logs/klippy.log",
        "/tmp/klippy.log",
    ]
    paths: list[Path] = []
    seen: set[str] = set()
    for value in candidates:
        if not value or value in seen:
            continue
        seen.add(value)
        paths.append(Path(value))
    return paths


def _read_log_tail(path: Path, max_bytes: int = 240_000) -> str:
    """Read the tail of a log file without loading the entire file into memory."""
    with path.open("rb") as fh:
        fh.seek(0, os.SEEK_END)
        size = fh.tell()
        start = max(0, size - max_bytes)
        fh.seek(start)
        raw = fh.read()
    return raw.decode("utf-8", errors="replace")


def _extract_recent_klippy_errors(log_text: str, max_entries: int = 12) -> list[str]:
    """Extract likely error lines from klippy.log tail."""
    patterns = [
        r"\berror\b",
        r"\bshutdown\b",
        r"\btraceback\b",
        r"\bconfig\s+error\b",
        r"\bunable\s+to\b",
        r"\bunknown\s+option\b",
        r"\bunknown\s+command\b",
    ]
    matcher = re.compile("|".join(patterns), re.IGNORECASE)

    picked: list[str] = []
    seen: set[str] = set()
    for raw_line in reversed(log_text.splitlines()):
        line = raw_line.strip()
        if not line or line in seen:
            continue
        if matcher.search(line):
            picked.append(line)
            seen.add(line)
            if len(picked) >= max_entries:
                break
    picked.reverse()
    return picked


def _get_recent_klippy_errors(max_entries: int = 12) -> tuple[list[str], str | None]:
    """Return recent log error lines and the log path used."""
    for path in _klippy_log_candidates():
        if not path.is_file():
            continue
        try:
            tail = _read_log_tail(path)
            return _extract_recent_klippy_errors(tail, max_entries=max_entries), str(path)
        except OSError:
            continue
    return [], None


def _moonraker_base_urls() -> list[str]:
    env_url = os.environ.get("KWC_MOONRAKER_URL")
    candidates = [
        env_url,
        "http://127.0.0.1:7125",
        "http://localhost:7125",
    ]
    urls: list[str] = []
    seen: set[str] = set()
    for candidate in candidates:
        if not candidate:
            continue
        normalized = candidate.rstrip("/")
        if normalized in seen:
            continue
        seen.add(normalized)
        urls.append(normalized)
    return urls


def _moonraker_api_key() -> str:
    """The Moonraker auth token: env override first, settings second."""
    env_key = os.environ.get("KWC_MOONRAKER_API_KEY", "").strip()
    if env_key:
        return env_key
    key = load_settings().get("moonraker_api_key")
    return key.strip() if isinstance(key, str) else ""


def _query_moonraker_print_status(timeout: float = 2.0) -> dict[str, Any]:
    """Query Moonraker for the active print state.

    Honesty rules (security-work 2.0/2.1), all measured failure modes:
    - 401 (locked-down Moonraker, [authorization] with trusted_clients
      not covering us) → print_state 'unknown' + moonraker_auth_required;
      attaching the configured X-Api-Key avoids this on healthy setups.
    - EMPTY status dict, an empty print_stats, a non-401 HTTP error
      (403/5xx from a fronting proxy), or a non-JSON body → 'unknown':
      Moonraker ANSWERED and the state is unreadable, which is never a
      fake not-printing (PR #48).
    - Unreachable BY NETWORK (no Moonraker at all — standalone installs)
      → the not-printing FALLBACK stays at THIS layer (is_printing False,
      print_state None): a missing Moonraker is never faked as printing.
      Downstream, the flash guard classifies print_state None as
      'unreadable' — an explicit Proceed/Cancel confirmation, never a
      silent proceed (PR #55 F2). SECURITY.md "Print state honesty"
      describes both layers.
    """
    fallback = {
        "is_printing": False,
        "print_state": None,
        "print_filename": None,
    }
    auth_required = False
    misconfigured = False

    api_key = _moonraker_api_key()
    headers = {"X-Api-Key": api_key} if api_key else None

    for base_url in _moonraker_base_urls():
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.get(
                    f"{base_url}/printer/objects/query?print_stats",
                    headers=headers,
                )
                response.raise_for_status()
            try:
                payload = response.json()
            except ValueError:
                # Answered with a non-JSON body (WAF/proxy HTML): an
                # ANSWERED call whose shape we can't read must never land
                # in the not-printing fallback (PR #48: only 401 got the
                # honesty fix; 403/5xx/malformed still lied 'not
                # printing'). Unreachable-by-network stays the fallback.
                misconfigured = True
                continue
            result = payload.get("result", {}) if isinstance(payload, dict) else {}
            status = result.get("status", {}) if isinstance(result, dict) else {}
            if not status:
                # Moonraker answered but klippy gave it nothing.
                misconfigured = True
                continue
            print_stats = status.get("print_stats")
            if not isinstance(print_stats, dict) or not print_stats:
                # An EMPTY print_stats object is klippy saying nothing,
                # not klippy saying "idle" (round-2: the docstring
                # claimed unknown; the code said not-printing).
                misconfigured = True
                continue

            raw_state = print_stats.get("state")
            print_state = str(raw_state).strip().lower() if raw_state is not None else None
            filename = print_stats.get("filename")
            return {
                "is_printing": print_state in {"printing", "paused"},
                "print_state": print_state or None,
                "print_filename": str(filename).strip() or None if filename is not None else None,
            }
        except httpx.HTTPStatusError as exc:
            if exc.response is not None and exc.response.status_code == 401:
                auth_required = True
            else:
                # 403/5xx: Moonraker (or something in front of it)
                # answered — an unreadable print state is 'unknown', not
                # a fake 'not printing' (PR #48 L-01).
                misconfigured = True
            continue
        except (httpx.HTTPError, ValueError, TypeError):
            continue

    if auth_required or misconfigured:
        unknown: dict[str, Any] = {
            "is_printing": False,
            "print_state": "unknown",
            "print_filename": None,
        }
        if auth_required:
            unknown["moonraker_auth_required"] = True
        return unknown
    return fallback


def _query_moonraker_klippy_state(timeout: float = 1.0) -> str | None:
    """klippy's connection state as Moonraker reports it ('ready',
    'startup', 'disconnected', ...), or None when UNKNOWN.

    Deliberately stricter than _query_moonraker_print_status's
    unreachable-fallback: an unreachable Moonraker stays UNKNOWN here. The
    only current caller (the CAN scan leg) treats unknown as "klippy might
    own the bus", because what it prevents — a CLEAR_NODE_ID broadcast on a
    live bus — is disruptive, while the cost of being conservative is only
    a thinner candidate list.
    """
    api_key = _moonraker_api_key()
    headers = {"X-Api-Key": api_key} if api_key else None

    for base_url in _moonraker_base_urls():
        try:
            with httpx.Client(timeout=timeout) as client:
                response = client.get(f"{base_url}/printer/info", headers=headers)
                response.raise_for_status()
            state = response.json().get("result", {}).get("state")
        except (httpx.HTTPError, ValueError, AttributeError):
            continue
        if isinstance(state, str) and state.strip():
            return state.strip().lower()
    return None


def _build_klippy_log_search_terms(section_name: str | None = None, error_text: str | None = None) -> list[str]:
    """Build a small list of useful search fragments for a klippy log excerpt."""
    terms: list[str] = []

    def add_term(value: str | None) -> None:
        if not value:
            return
        normalized = value.strip().lower()
        if not normalized or normalized in terms:
            return
        terms.append(normalized)

    add_term(section_name)
    if section_name:
        add_term(f"[{section_name}]")
        add_term(f"section '{section_name}'")

    if error_text:
        for raw_line in error_text.splitlines():
            cleaned = raw_line.strip()
            if not cleaned:
                continue
            if ":" in cleaned and cleaned.lower().startswith("restart failed"):
                cleaned = cleaned.split(":", 1)[1].strip()
            add_term(cleaned)

            option_match = _KLIPPY_OPTION_RE.search(cleaned)
            if option_match:
                option_name = option_match.group(1).strip()
                add_term(option_name)
                add_term(f"option '{option_name}'")

            section_match = _KLIPPY_SECTION_RE.search(cleaned)
            if section_match:
                matched_section = section_match.group(1).strip()
                add_term(matched_section)
                add_term(f"[{matched_section}]")
                add_term(f"section '{matched_section}'")

    return terms


def _extract_klippy_log_excerpt(
    log_text: str,
    search_terms: list[str],
    context_lines: int = 40,
    fallback_lines: int = 80,
) -> tuple[str, str | None]:
    """Return a relevant log excerpt and the matched search term, if any."""
    lines = log_text.splitlines()
    if not lines:
        return "", None

    normalized_context_lines = max(5, min(context_lines, 200))
    normalized_fallback_lines = max(normalized_context_lines, min(fallback_lines, 200))
    matched_index: int | None = None
    matched_term: str | None = None

    for index in range(len(lines) - 1, -1, -1):
        lowered = lines[index].lower()
        for term in search_terms:
            if term and term in lowered:
                matched_index = index
                matched_term = term
                break
        if matched_index is not None:
            break

    if matched_index is None:
        fallback_matcher = re.compile(
            r"\b(config\s+error|traceback|error|shutdown|unable\s+to|unknown\s+option|unknown\s+command)\b",
            re.IGNORECASE,
        )
        for index in range(len(lines) - 1, -1, -1):
            if fallback_matcher.search(lines[index]):
                matched_index = index
                break

    if matched_index is None:
        excerpt_lines = lines[-normalized_fallback_lines:]
        return "\n".join(excerpt_lines).strip(), matched_term

    start = max(0, matched_index - normalized_context_lines)
    end = min(len(lines), matched_index + normalized_context_lines + 1)
    excerpt_lines = lines[start:end]
    return "\n".join(excerpt_lines).strip(), matched_term


def get_klippy_log_excerpt(
    section_name: str | None = None,
    error_text: str | None = None,
    context_lines: int = 40,
) -> dict[str, Any]:
    """Return a targeted klippy.log excerpt for a restart failure analysis request."""
    search_terms = _build_klippy_log_search_terms(section_name, error_text)

    for path in _klippy_log_candidates():
        if not path.is_file():
            continue
        try:
            tail = _read_log_tail(path)
            excerpt, matched_on = _extract_klippy_log_excerpt(
                tail,
                search_terms,
                context_lines=context_lines,
            )
            return {
                "status": "ok",
                "log_path": str(path),
                "excerpt": excerpt,
                "matched_on": matched_on,
            }
        except OSError:
            continue

    return {
        "status": "ok",
        "log_path": None,
        "excerpt": "",
        "matched_on": None,
    }


def query_klipper_status() -> dict:
    """Query Klipper status via webhooks object and include recent log errors when not ready."""
    response = _send_klipper_request("objects/query", {"objects": {"webhooks": None}})
    result = response.get("result", {})
    status_data = result.get("status", {})
    webhooks = status_data.get("webhooks", {}) if isinstance(status_data, dict) else {}

    state = str(webhooks.get("state", "unknown")) if isinstance(webhooks, dict) else "unknown"
    state_message = str(webhooks.get("state_message", "")) if isinstance(webhooks, dict) else ""

    payload: dict[str, Any] = {
        "status": "ok",
        "socket_path": response["socket_path"],
        "state": state,
        "state_message": state_message,
        "recent_errors": [],
        "log_path": None,
        "is_printing": False,
        "print_state": None,
        "print_filename": None,
    }

    if state != "ready":
        recent_errors, log_path = _get_recent_klippy_errors()
        payload["recent_errors"] = recent_errors
        payload["log_path"] = log_path

    payload.update(_query_moonraker_print_status())

    return payload


# ── Firmware-status signals (flash wizard version check) ─────────


# Probe budget (plan 1.2): each collector read gets its own short socket
# timeout so a wedged klippy cannot sit on the default 10 s per call; a
# ROUTE deadline additionally bounds the whole request — once it expires
# the remaining reads degrade to None instead of stacking their budgets.
_FIRMWARE_PROBE_TIMEOUT = 3.0
FIRMWARE_STATUS_ROUTE_BUDGET = 10.0


def _probe_timeout(deadline: float | None) -> float:
    if deadline is None:
        return _FIRMWARE_PROBE_TIMEOUT
    return max(0.0, min(_FIRMWARE_PROBE_TIMEOUT, deadline - time.monotonic()))


def _send_klipper_request_safe(
    method: str,
    params: dict[str, Any] | None = None,
    deadline: float | None = None,
) -> dict | None:
    """A collector read that degrades to None instead of crashing the route.

    (Plan honesty law: every probe wrapped — a socket error is an ABSENCE of
    information, never a 500 and never a defaulted claim. An expired route
    deadline is the same kind of absence: the read is skipped, not guessed.)
    """
    timeout = _probe_timeout(deadline)
    if timeout <= 0.0:
        return None
    try:
        return _send_klipper_request(method, params, timeout=timeout)
    except (OSError, RuntimeError, ValueError):
        # OSError covers FileNotFoundError/TimeoutError/ConnectionError;
        # RuntimeError keeps today's wrapped-socket failures. Probe must
        # never crash the route (degrade to absence of information).
        return None


def collect_live_mcu_versions(deadline: float | None = None) -> dict[str, Any]:
    """``{state, state_message, host_version, mcu_versions}`` from klippy.

    - ``info`` carries the RUNNING host's ``software_version``
      (webhooks.py _handle_info_request) — the string the protocol error
      itself cites, so it is authoritative over any checkout describe.
    - ``objects/list`` discovers the ``mcu``/``mcu <name>`` objects (mirrors
      klippy.py lookup_objects). Current Klipper resolves an unknown object
      name in objects/query to an EMPTY entry rather than failing, so the
      filter is a payload-and-correctness measure against loose prefixes
      (``mcu_stats``-style names), not a query-survival requirement.
    - the query uses ITEM LISTS (``['mcu_version']``) — None fields would
      ship every MCU's ``mcu_constants``/``mcu_kconfig`` on each wizard open.
    - ``deadline`` (monotonic, set by the route): each remaining read is
      capped by what's left; once it expires the reads degrade to absent.
    """
    state = ""
    state_message = ""
    host_version = ""
    mcu_versions: dict[str, str] = {}

    info_response = _send_klipper_request_safe("info", deadline=deadline)
    if info_response is not None:
        info = info_response.get("result", {}) or {}
        state = str(info.get("state") or "")
        state_message = str(info.get("state_message") or "")
        host_version = str(info.get("software_version") or "")

    mcu_object_names: list[str] = []
    list_response = _send_klipper_request_safe("objects/list", deadline=deadline)
    if list_response is not None:
        for name in (list_response.get("result", {}) or {}).get("objects", []) or []:
            name = str(name or "")
            # Klipper MCU objects are 'mcu' and 'mcu <suffix>' (mcu.py
            # registers one object per [mcu...] section). Prefix-only
            # matching would drag in decoys klipper really registers —
            # 'mcu_simulator' (extras/mcu_simulator.py), 'mcu_stats' —
            # none of which carries mcu_version; querying them as item-
            # lists adds nothing and risks a spurious query error.
            # Pinned by decoy test.
            if name == "mcu" or name.startswith("mcu "):
                mcu_object_names.append(name)

    if mcu_object_names:
        status_response = _send_klipper_request_safe(
            "objects/query",
            {"objects": {name: ["mcu_version"] for name in mcu_object_names}},
            deadline=deadline)
        if status_response is not None:
            status = (status_response.get("result", {}) or {}).get("status", {}) or {}
            for name in mcu_object_names:
                obj = status.get(name)
                if isinstance(obj, dict):
                    version = str(obj.get("mcu_version") or "")
                    if version:
                        mcu_versions[name] = version

    return {
        "state": state,
        "state_message": state_message,
        "host_version": host_version,
        "mcu_versions": mcu_versions,
    }


def collect_deprecation_warnings(deadline: float | None = None) -> list[Any]:
    """Raw ``configfile.warnings`` entries (configfile.py status_warnings).

    Includes the ``deprecated_mcu_code`` dicts — the "reflash recommended"
    signal that is otherwise only visible in the klippy log. Filtering by
    type is the pure module's law; the collector passes entries through.
    """
    response = _send_klipper_request_safe(
        "objects/query", {"objects": {"configfile": ["warnings"]}}, deadline=deadline)
    if response is None:
        return []
    status = (response.get("result", {}) or {}).get("status", {}) or {}
    configfile_status = status.get("configfile")
    if not isinstance(configfile_status, dict):
        return []
    return list(configfile_status.get("warnings") or [])


def resolve_checkout_version(checkout_path: str, deadline: float | None = None) -> str:
    """``git describe`` of a checkout — klippy's exact build argv
    (scripts/buildcommands.py), so the fallback string is shaped identically
    to a reported version. Fallback ONLY (running info is authoritative);
    failure yields '' (unknown), never a guessed version.

    ``deadline`` (monotonic) caps the SUBPROCESS like the UDS probes: the
    route-total budget must bound every read, not just gate this call's
    start — a wedged git could otherwise run its full timeout on top of an
    already-spent budget."""
    timeout = 10.0
    if deadline is not None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return ""
        timeout = min(10.0, remaining)
    try:
        completed = subprocess.run(
            ["git", "-C", str(checkout_path), "describe", "--always", "--tags", "--long", "--dirty"],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return ""
    if completed.returncode != 0:
        return ""
    return (completed.stdout or "").strip()


def load_project_with_glob_includes(base: Path, seed_files: list[str]) -> dict:
    """``load_native_project`` with GLOB include specs expanded (plan D9).

    The in-memory loader mirrors Klipper's include walk but skips glob specs
    (``[include cfg/*.cfg]``) — a ``[mcu]`` behind one would be invisible
    here while Klipper itself loads it (configfile.py _resolve_include
    globs). Each round feeds the glob matches back in as extra seeds; the
    per-file non-glob closure is still walked by load_native_project, so
    this stays a thin expansion, not a second loader. The round budget
    bounds any include cycle.
    """
    seeds = list(dict.fromkeys(seed_files))
    configs: dict = {}
    for _round in range(16):
        if not seeds:
            break
        # Load ONLY the pending seeds: load_native_project walks each
        # seed's full non-glob closure, so re-feeding the old seeds every
        # round would re-read the whole tree per nesting level.
        round_configs, _raw_texts, _skipped = load_native_project(base, seeds)
        configs.update(round_configs)
        extra: list[str] = []
        for fn, parsed in configs.items():
            for include_spec in getattr(parsed, "includes", []) or []:
                spec = str(include_spec or "").strip()
                if not spec:
                    continue
                inc_dir = os.path.dirname(fn.replace("\\", "/"))
                rel = os.path.normpath(os.path.join(inc_dir, spec) if inc_dir else spec)
                if os.path.isabs(rel) or Path(rel).parts and Path(rel).parts[0] == "..":
                    # Deliberate containment limitation (mirrors
                    # load_native_project's own guard): absolute specs are
                    # Klipper-honoured but load OUTSIDE the config root,
                    # which this in-memory reader never walks anyway.
                    continue
                if not glob.has_magic(rel):
                    continue
                for match in sorted(glob.glob(str(base / rel))):
                    try:
                        match_rel = Path(os.path.relpath(match, base)).as_posix()
                    except ValueError:
                        continue
                    if os.path.isfile(match) and match_rel not in configs and match_rel not in extra:
                        extra.append(match_rel)
        seeds = [entry for entry in extra if entry not in configs]
    return configs
