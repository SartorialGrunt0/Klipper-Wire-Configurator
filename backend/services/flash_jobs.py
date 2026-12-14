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
    _bootloader_flash_device_ids,
    _flash_success_markers_error,
    _hermetic_subprocess_env,
    _is_dfu_util_success,
    _is_klipper_stop_command,
    _print_recheck_before_stop,
)

logger = logging.getLogger(__name__)

_TAIL_LIMIT = 200
_COMMAND_TIMEOUT_SECONDS = 900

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
    ) -> None:
        self.job_id = job_id
        self.target = target
        self.kind = kind
        self.commands = commands
        self.cleanup_commands = cleanup_commands or []
        self.success_markers = success_markers or {}
        self.plan_warnings = plan_warnings or []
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
    ) -> str:
        """Start a job and return its id. Raises ValueError if the target is busy."""
        normalized = str(target).strip().lower()
        if normalized not in _SUPPORTED_TARGETS:
            raise ValueError(f"Unsupported flash target: {target}")
        if not commands:
            raise ValueError("A flash job needs at least one command.")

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
            }

    def cancel(self, job_id: str) -> bool:
        """Terminate a running job. Returns False if it is unknown or already done."""
        with self._lock:
            job = self._jobs.get(job_id)
        if job is None:
            return False
        with job.lock:
            if not job.running:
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
                if self._is_cancelled(job):
                    success, error = False, "Cancelled."
                    break
                self._append(job, f"$ {' '.join(command)}")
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
                    if " ".join(command) in job.success_markers:
                        # Entry/upload had begun: the board is between modes.
                        self._append(job, _BOOTLOADER_MAY_BE_LEFT_HINT)
                    break
                if timed_out:
                    success, error = False, f"{' '.join(command)} timed out."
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
                    hint = self._bootloader_landing_hint(preexisting_bootloader_ids)
                    if hint is not None:
                        self._append(job, hint)
                    self._append(job, _BOOTLOADER_MAY_BE_LEFT_HINT)
                    break
            else:
                success = True
        except Exception as exc:  # pragma: no cover - safety net for runaway jobs
            logger.exception("flash job %s crashed", job.job_id)
            success, error = False, f"Job crashed: {exc}"

        # Cleanup commands (e.g. `systemctl start klipper`) always run after
        # the main sequence, even on failure/cancel/timeout, so services the
        # job stopped are guaranteed to come back.
        self._run_cleanup(job)
        self._finish(job, success, error)

    def _run_cleanup(self, job: FlashJob) -> None:
        if not job.cleanup_commands:
            return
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
                continue
            except subprocess.TimeoutExpired:
                self._append(job, f"Cleanup command timed out: {' '.join(command)}")
                continue
            output = "\n".join(chunk for chunk in (completed.stdout, completed.stderr) if chunk)
            if output:
                for raw_line in output.splitlines():
                    self._append(job, raw_line)
            if completed.returncode != 0:
                self._append(job, f"Cleanup command exited with code {completed.returncode}")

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
