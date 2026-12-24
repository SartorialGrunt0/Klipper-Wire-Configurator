"""Background job runner for flash-target build/flash commands.

Runs a command sequence via Popen in a daemon thread, streaming stdout to a
rotating tail buffer (last ``_TAIL_LIMIT`` lines) and to a per-job log file
under ``~/.cache/kwc-flash-logs/``. Enforces one active job per target and
supports cancel via process-group termination.

The runner is intentionally decoupled from the flash service: it returns a
generic ``raw_result`` (``{success, error, log, returncode}``); the API layer
enriches it into the full command-result shape once the job finishes.
"""
from __future__ import annotations

import logging
import os
import signal
import subprocess
import threading
import time
import uuid
from collections import deque
from pathlib import Path

from services.flash_targets import (
    _flash_success_markers_error,
    _is_dfu_util_success,
    _wizard_step_for_command,
    derive_flash_steps,
)
# LF-B4: these moved out of flash_targets into their owner modules.
from services.device_scan import (
    _bootloader_flash_device_ids,
    _is_klipper_stop_command,
    _print_recheck_before_stop,
)
from services.kconfig_io import _hermetic_subprocess_env
from services.native_services import (
    _query_moonraker_klippy_state,
    klipper_service_state,
)

logger = logging.getLogger(__name__)

_TAIL_LIMIT = 200
_COMMAND_TIMEOUT_SECONDS = 900

# Display-only klipper_running probe window (guided flash wizard). The
# row NEVER flips the job result; UNKNOWN short-circuits to skipped so a
# host without Moonraker never sits in the loop.
_KLIPPER_PROBE_TIMEOUT_SECONDS = 30.0
_KLIPPER_PROBE_INTERVAL_SECONDS = 2.0

_SUPPORTED_TARGETS = {"klipper", "katapult"}

# Failure-honesty lines (plan Phase 4). Job-log only, never UI.
_BOOTLOADER_MAY_BE_LEFT_HINT = (
    "The board may be left in its bootloader — re-run the flash to recover."
)
_DTR_AUTO_RESET_HINT = (
    "Bootloader entry ran but the upload failed. USB-UART adapters that "
    "auto-reset on open (CH340/CP210x class) are not reliably enterable in "
    "software — retry via the bootloader method or enter bootloader mode "
    "manually."
)


def _command_mentions_flashtool(command: list[str]) -> bool:
    return any(Path(str(token)).name == "flashtool.py" for token in command)


def _is_flashtool_entry_command(command: list[str]) -> bool:
    return "-r" in command and _command_mentions_flashtool(command)


def _has_preceding_entry_command(commands: list[list[str]], index: int) -> bool:
    return any(_is_flashtool_entry_command(candidate) for candidate in commands[:index])



class FlashJob:
    def __init__(
        self,
        *,
        job_id: str,
        target: str,
        kind: str,
        commands: list[list[str]],
        checkout_path: str,
        log_path: Path,
        flash_device: str = "",
        flash_method: str = "",
        cleanup_commands: list[list[str]] | None = None,
        success_markers: dict[str, list[str]] | None = None,
        plan_warnings: list[str] | None = None,
        steps: list[dict] | None = None,
    ) -> None:
        self.job_id = job_id
        self.target = target
        self.kind = kind
        self.commands = commands
        self.cleanup_commands = cleanup_commands or []
        self.success_markers = success_markers or {}
        self.plan_warnings = plan_warnings or []
        # Wizard checklist rows: {id,label,command_count,completed_commands,
        # state}. state is pending|running|done|failed|cancelled|skipped|
        # attention; klipper_running is resolved by the post-cleanup probe.
        self.steps = [
            {
                "id": str(row.get("id", "")),
                "label": str(row.get("label") or row.get("id", "")),
                "command_count": int(row.get("command_count", 0)),
                "completed_commands": 0,
                "state": "pending",
            }
            for row in (steps or [])
        ]
        # True once the MAIN command sequence has ended (cleanup/probe may
        # still run). cancel() refuses from that point: cleanup always
        # completes, so cancelling it would report a stop that never lands.
        self.commands_done = False
        self.checkout_path = checkout_path
        self.log_path = log_path
        self.flash_device = flash_device
        self.flash_method = flash_method
        self.created_at = time.monotonic()
        self.tail: deque[str] = deque(maxlen=_TAIL_LIMIT)
        self.lock = threading.Lock()
        self.running = True
        self.cancelled = False
        self.timed_out = False
        self.process: subprocess.Popen | None = None
        self.returncode: int | None = None
        self.raw_result: dict | None = None
        self.finished_at: float | None = None


class FlashJobRunner:
    """Registry of running/finished flash jobs with streaming output."""

    def __init__(self, log_dir: Path | None = None, command_timeout: float = _COMMAND_TIMEOUT_SECONDS) -> None:
        self._jobs: dict[str, FlashJob] = {}
        self._active_by_target: dict[str, str] = {}
        self._lock = threading.Lock()
        self._log_dir = log_dir or (Path.home() / ".cache" / "kwc-flash-logs")
        self._command_timeout = command_timeout

    def start(
        self,
        target: str,
        kind: str,
        commands: list[list[str]],
        checkout_path: str,
        flash_device: str = "",
        flash_method: str = "",
        cleanup_commands: list[list[str]] | None = None,
        success_markers: dict[str, list[str]] | None = None,
        plan_warnings: list[str] | None = None,
        steps: list[dict] | None = None,
    ) -> str:
        """Start a job and return its id. Raises ValueError if the target is busy.

        `steps` defaults to derive_flash_steps(commands, cleanup_commands) —
        the wizard checklist derived from the very commands this job will
        run (one source of truth; passing it explicitly is a test hook).
        """
        normalized = str(target).strip().lower()
        if normalized not in _SUPPORTED_TARGETS:
            raise ValueError(f"Unsupported flash target: {target}")
        if not commands:
            raise ValueError("A flash job needs at least one command.")
        if steps is None:
            steps = derive_flash_steps(commands, cleanup_commands or [])

        job_id = uuid.uuid4().hex[:12]
        with self._lock:
            active_id = self._active_by_target.get(normalized)
            if active_id is not None:
                active = self._jobs.get(active_id)
                if active is not None and active.running:
                    raise ValueError(
                        f"A {active.kind} job is already running for the {normalized} target."
                    )
            self._log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self._log_dir / f"{normalized}-{kind}-{job_id}.log"
            job = FlashJob(
                job_id=job_id,
                target=normalized,
                kind=kind,
                commands=commands,
                checkout_path=str(checkout_path),
                log_path=log_path,
                flash_device=flash_device,
                flash_method=flash_method,
                cleanup_commands=cleanup_commands,
                success_markers=success_markers,
                plan_warnings=plan_warnings,
                steps=steps,
            )
            self._jobs[job_id] = job
            self._active_by_target[normalized] = job_id

        thread = threading.Thread(
            target=self._run,
            args=(job,),
            name=f"kwc-flash-{kind}-{job_id}",
            daemon=True,
        )
        thread.start()
        return job_id

    def status(self, job_id: str) -> dict:
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        with job.lock:
            return {
                "job_id": job.job_id,
                "target": job.target,
                "kind": job.kind,
                "checkout_path": job.checkout_path,
                "flash_device": job.flash_device,
                "flash_method": job.flash_method,
                "running": job.running,
                "returncode": job.returncode,
                "log_tail": list(job.tail),
                "raw_result": job.raw_result,
                # Wizard checklist rows (the ROUTE must forward this —
                # status() alone is invisible to the frontend).
                "steps": [
                    {"id": row["id"], "label": row["label"], "state": row["state"]}
                    for row in job.steps
                ],
            }

    def active_job(self, target: str) -> dict | None:
        """The live job for a target (wizard reattach after reload/second
        tab), or None when idle. _active_by_target already tracks this —
        no route used to expose it, so a lost job id dead-ended at 409."""
        normalized = str(target).strip().lower()
        with self._lock:
            job = self._jobs.get(self._active_by_target.get(normalized, ""))
            if job is None:
                return None
            with job.lock:
                if not job.running:
                    return None
                return {"job_id": job.job_id, "kind": job.kind, "running": True}

    def cancel(self, job_id: str) -> bool:
        """Terminate a running job. Returns False if it is unknown, already
        done, or past the main command sequence (cleanup always completes —
        cancelling it would lie; the route maps False to 409)."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            return False
        with job.lock:
            if not job.running or job.commands_done:
                return False
            job.cancelled = True
            process = job.process
        if process is not None:
            self._terminate(process)
        return True

    # ── internals ────────────────────────────────────────────────

    def _run(self, job: FlashJob) -> None:
        success, error = False, None
        # Baseline for the "board fell into its ROM bootloader" hint: only
        # flashtool uploads carry markers, so only they need the probe.
        preexisting_bootloader_ids: set[str] | None = None
        if job.success_markers:
            preexisting_bootloader_ids = _bootloader_flash_device_ids()
        try:
            for warning in job.plan_warnings:
                self._append(job, warning)
            for index, command in enumerate(job.commands):
                row = self._row_for_main_command(job, index)
                if self._is_cancelled(job):
                    success, error = False, "Cancelled."
                    self._abandon_step(job, row, "cancelled")
                    break
                self._append(job, f"$ {' '.join(command)}")
                self._begin_step(job, row)
                if _is_klipper_stop_command(command):
                    # TOCTOU gate: the plan-time check only covered the
                    # instant of the POST. A print that started after the
                    # user confirmed must abort before Klipper goes down;
                    # an unreadable state proceeds (already confirmed blind)
                    # with a job-log record.
                    recheck_error, recheck_log = _print_recheck_before_stop()
                    if recheck_log is not None:
                        self._append(job, recheck_log)
                    if recheck_error is not None:
                        success, error = False, recheck_error
                        self._abandon_step(job, row, "failed")
                        break
                try:
                    process = subprocess.Popen(
                        command,
                        cwd=job.checkout_path,
                        stdout=subprocess.PIPE,
                        stderr=subprocess.STDOUT,
                        text=True,
                        bufsize=1,
                        start_new_session=True,
                        env=_hermetic_subprocess_env(),
                    )
                except FileNotFoundError:
                    success, error = False, f"Command not found: {command[0]}"
                    self._abandon_step(job, row, "failed")
                    break
                with job.lock:
                    job.process = process
                    already_cancelled = job.cancelled
                if already_cancelled:
                    # Cancel landed between the loop-top check and Popen:
                    # terminate now, since the stdout reader would otherwise
                    # block forever waiting for output that never comes.
                    self._terminate(process)
                    process.wait()
                    success, error = False, "Cancelled."
                    self._abandon_step(job, row, "cancelled")
                    if " ".join(command) in job.success_markers:
                        # The command had already started — the same
                        # between-modes window the cancel branch below
                        # reports, so the hint must not be skipped here.
                        self._append(job, _BOOTLOADER_MAY_BE_LEFT_HINT)
                    break

                timer = threading.Timer(self._command_timeout, self._timeout_process, args=(job, process))
                timer.daemon = True
                timer.start()
                command_output: list[str] = []
                try:
                    if process.stdout is not None:
                        for raw_line in process.stdout:
                            if self._is_cancelled(job):
                                break
                            command_output.append(raw_line)
                            self._append(job, raw_line.rstrip("\n"))
                finally:
                    timer.cancel()
                process.wait()

                with job.lock:
                    job.process = None
                    job.returncode = process.returncode
                    returncode = process.returncode
                    timed_out = job.timed_out
                    cancelled = job.cancelled

                if cancelled:
                    success, error = False, "Cancelled."
                    self._abandon_step(job, row, "cancelled")
                    if " ".join(command) in job.success_markers:
                        # Entry/upload had begun: the board is between modes.
                        self._append(job, _BOOTLOADER_MAY_BE_LEFT_HINT)
                    break
                if timed_out:
                    success, error = False, f"{' '.join(command)} timed out."
                    self._abandon_step(job, row, "failed")
                    hint = self._bootloader_landing_hint(preexisting_bootloader_ids)
                    if hint is not None:
                        self._append(job, hint)
                    break
                if returncode != 0:
                    # dfu-util can exit non-zero *after* a successful download:
                    # the MCU immediately runs the uploaded code and stops
                    # enumerating as a DFU device, which dfu-util reports as an
                    # error. Detect success from the log, not the exit code.
                    if _is_dfu_util_success(command, "".join(command_output), returncode):
                        logger.info("dfu-util reported success for %s despite exit code %s", " ".join(command), returncode)
                    else:
                        success, error = False, f"{' '.join(command)} failed with exit code {returncode}."
                        # Step row flips HERE, at the success decision — raw
                        # exit codes must never select the row state.
                        self._abandon_step(job, row, "failed")
                        if " ".join(command) in job.success_markers:
                            self._append(job, _BOOTLOADER_MAY_BE_LEFT_HINT)
                            if _has_preceding_entry_command(job.commands, index):
                                self._append(job, _DTR_AUTO_RESET_HINT)
                            # A-G3: a failed upload can still land the board
                            # in its ROM bootloader — the same recovery hint
                            # the timeout and marker-failure paths give.
                            hint = self._bootloader_landing_hint(preexisting_bootloader_ids)
                            if hint is not None:
                                self._append(job, hint)
                        break
                # Exit 0 is not proof of a flash: flashtool exits 0 when the
                # board lands in the WRONG bootloader. Require the marker.
                marker_error = _flash_success_markers_error(
                    command, "".join(command_output), job.success_markers)
                if marker_error is not None:
                    self._append(job, marker_error)
                    success, error = False, marker_error
                    self._abandon_step(job, row, "failed")
                    hint = self._bootloader_landing_hint(preexisting_bootloader_ids)
                    if hint is not None:
                        self._append(job, hint)
                    self._append(job, _BOOTLOADER_MAY_BE_LEFT_HINT)
                    break
                # This command's success decision passed (clean exit, or
                # dfu-tolerated + marker): the row advances HERE, never on
                # the raw exit code.
                self._complete_step_command(job, row)
            else:
                success = True
        except Exception as exc:  # pragma: no cover - safety net for runaway jobs
            logger.exception("flash job %s crashed", job.job_id)
            success, error = False, f"Job crashed: {exc}"

        # Cancel law: the main sequence is over, cleanup always runs to
        # completion — from here on cancel() returns False (route: 409)
        # until the job finishes.
        with job.lock:
            job.commands_done = True
        self._run_cleanup(job)
        self._resolve_klipper_running_row(job)
        self._finish(job, success, error)

    def _run_cleanup(self, job: FlashJob) -> None:
        if not job.cleanup_commands:
            return
        # Cleanup rows are labeled starting_klipper EXPLICITLY (they are
        # never routed through the command matcher — a start-shaped
        # systemctl command falls to the default bucket there and would
        # render a phantom "Flashing board" row). The row reflects the
        # cleanup, not the main result — display-only either way.
        row = self._row_index_for_id(job, "starting_klipper")
        self._begin_step(job, row)
        for command in job.cleanup_commands:
            self._append(job, f"$ {' '.join(command)}")
            try:
                completed = subprocess.run(
                    command,
                    cwd=job.checkout_path,
                    capture_output=True,
                    text=True,
                    timeout=60,
                    check=False,
                    # B-G1: cleanup spawns in the same request window as the
                    # flash — never hand it the ambient srctree parse scratch.
                    env=_hermetic_subprocess_env(),
                )
            except FileNotFoundError:
                self._append(job, f"Cleanup command not found: {command[0]}")
                self._abandon_step(job, row, "failed")
                continue
            except subprocess.TimeoutExpired:
                self._append(job, f"Cleanup command timed out: {' '.join(command)}")
                self._abandon_step(job, row, "failed")
                continue
            output = "\n".join(chunk for chunk in (completed.stdout, completed.stderr) if chunk)
            if output:
                for raw_line in output.splitlines():
                    self._append(job, raw_line)
            if completed.returncode != 0:
                self._append(job, f"Cleanup command exited with code {completed.returncode}")
                self._abandon_step(job, row, "failed")
                continue
            self._complete_step_command(job, row)

    # ── wizard step rows ─────────────────────────────────────────

    def _row_index_for_id(self, job: FlashJob, step_id: str) -> int | None:
        for position, row in enumerate(job.steps):
            if row["id"] == step_id:
                return position
        return None

    def _row_for_main_command(self, job: FlashJob, index: int) -> int | None:
        if index >= len(job.commands) or not job.steps:
            return None
        return self._row_index_for_id(job, _wizard_step_for_command(job.commands[index]))

    def _begin_step(self, job: FlashJob, position: int | None) -> None:
        if position is None:
            return
        with job.lock:
            if job.steps[position]["state"] == "pending":
                job.steps[position]["state"] = "running"

    def _complete_step_command(self, job: FlashJob, position: int | None) -> None:
        if position is None:
            return
        with job.lock:
            row = job.steps[position]
            if row["state"] in {"failed", "cancelled", "skipped"}:
                return
            row["completed_commands"] += 1
            if row["completed_commands"] >= max(1, row["command_count"]):
                row["state"] = "done"

    def _abandon_step(self, job: FlashJob, position: int | None, state: str) -> None:
        """Move an open row (pending/running) to a terminal state; rows that
        already succeeded stay done — the failing command lives in another
        row, and 'done' rows are the honest history."""
        if position is None:
            return
        with job.lock:
            row = job.steps[position]
            if row["state"] in {"pending", "running"}:
                row["state"] = state

    def _resolve_klipper_running_row(self, job: FlashJob) -> None:
        """Display-only klipper_running: klipper_service_state() first
        (cheap local), then _query_moonraker_klippy_state polling. UNKNOWN
        short-circuits to skipped IMMEDIATELY (no network -> no polling);
        a stuck klippy ends 'attention', never 'failed' — the row can
        never flip the job verdict, and it only runs once cleanup ran."""
        position = self._row_index_for_id(job, "klipper_running")
        if position is None:
            return
        if not job.cleanup_commands:
            self._abandon_step(job, position, "skipped")
            return
        self._begin_step(job, position)
        if klipper_service_state() == "active":
            self._abandon_step(job, position, "done")
            return
        deadline = time.monotonic() + _KLIPPER_PROBE_TIMEOUT_SECONDS
        while True:
            klippy_state = _query_moonraker_klippy_state()
            if klippy_state is None:
                self._abandon_step(job, position, "skipped")
                return
            if klippy_state == "ready":
                self._abandon_step(job, position, "done")
                return
            if time.monotonic() >= deadline:
                self._abandon_step(job, position, "attention")
                return
            time.sleep(_KLIPPER_PROBE_INTERVAL_SECONDS)

    def _is_cancelled(self, job: FlashJob) -> bool:
        with job.lock:
            return job.cancelled

    @staticmethod
    def _bootloader_landing_hint(preexisting: set[str] | None) -> str | None:
        """Name newly-appeared ROM bootloaders after a marker failure/timeout."""
        if preexisting is None:
            return None
        new_ids = _bootloader_flash_device_ids() - preexisting
        if not new_ids:
            return None
        return (
            f"The board fell into its ROM bootloader ({', '.join(sorted(new_ids))}) "
            "(no Katapult installed) — flash it with the dfu-util method."
        )

    def _timeout_process(self, job: FlashJob, process: subprocess.Popen) -> None:
        with job.lock:
            job.timed_out = True
        self._terminate(process)

    @staticmethod
    def _terminate(process: subprocess.Popen) -> None:
        try:
            os.killpg(os.getpgid(process.pid), signal.SIGTERM)
        except (ProcessLookupError, PermissionError, OSError):
            try:
                process.terminate()
            except ProcessLookupError:
                pass

    def _append(self, job: FlashJob, line: str) -> None:
        with job.lock:
            job.tail.append(line)
        with job.log_path.open("a", encoding="utf-8") as handle:
            handle.write(line + "\n")

    def _finish(self, job: FlashJob, success: bool, error: str | None) -> None:
        # Publish raw_result and clear running in ONE critical section, with
        # the log read outside it: an observer (the frontend polls status())
        # must never see running=False while raw_result is still None. The
        # old order cleared running first and read the log file BETWEEN the
        # two flag updates — a polling client could read a finished job as
        # result-less (D-L1, pre-existing on main, surfaced by PR #55
        # gating under combined load).
        log = job.log_path.read_text(encoding="utf-8") if job.log_path.exists() else ""
        with job.lock:
            job.raw_result = {
                "success": success,
                "error": error,
                "log": log,
                "returncode": job.returncode,
            }
            job.running = False
            job.finished_at = time.monotonic()
        logger.info(
            "flash job %s (%s %s) finished: success=%s elapsed=%.1fs",
            job.job_id,
            job.target,
            job.kind,
            success,
            job.finished_at - job.created_at,
        )
