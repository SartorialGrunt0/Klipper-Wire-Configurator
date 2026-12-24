"""Klipper service, port, and socket control helpers.

Split out of ``services/native_services.py`` (LF-B6): the systemctl service state /
stop-start commands, the user-level port-holder helpers, and the Unix-socket command
channel. Tests patch these symbols HERE.
"""
from __future__ import annotations

import getpass
import json
import os
import socket
import subprocess
from pathlib import Path
from typing import Any

from services import stop_klipper_port_holder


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
