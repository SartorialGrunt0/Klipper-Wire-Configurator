import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'backend'))

from services.flash_jobs import FlashJobRunner  # noqa: E402

_SLEEP_SCRIPT = "import time; time.sleep({seconds})"
_PRINT_SCRIPT = "import time; print('line-1', flush=True); time.sleep(0.2); print('line-2', flush=True)"


def _py(args: list[str]) -> list[str]:
    """Build a python invocation using the running interpreter."""
    return [sys.executable, '-c', *args]


def _wait_until(predicate, timeout: float = 10.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False


def test_start_returns_job_id_and_runs_to_completion(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'build', [_py(['print("hello stream")'])], str(tmp_path))

    assert isinstance(job_id, str) and job_id

    finished = _wait_until(lambda: not runner.status(job_id)['running'])
    assert finished, 'job did not finish in time'

    status = runner.status(job_id)
    assert status['running'] is False
    assert status['kind'] == 'build'
    assert status['target'] == 'klipper'
    assert status['returncode'] == 0
    assert status['log_tail'] == ['$ ' + ' '.join(_py(['print("hello stream")'])), 'hello stream']
    assert status['raw_result']['success'] is True
    assert 'hello stream' in status['raw_result']['log']


def test_job_children_do_not_inherit_srctree(monkeypatch, tmp_path):
    # _load_target_kconfig_state() parks `srctree` in os.environ (process-wide!)
    # while a Kconfig parse runs on a request thread. A build/flash job spawned
    # inside that window hands make/genconfig the OTHER checkout's srctree, and
    # genconfig silently resolves the wrong arch Kconfig files — the header
    # then lacks half the CONFIG_ macros and the build dies with 'undeclared
    # identifier' (Trident incident, 2026-12-13). Job children must never
    # inherit the ambient parse scratch.
    monkeypatch.setenv('srctree', str(tmp_path / 'poisoned-checkout'))
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    script = "import os; print('SRCTREE=' + repr(os.environ.get('srctree')))"

    job_id = runner.start('klipper', 'build', [_py([script])], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running']), 'job did not finish'
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert 'SRCTREE=None' in status['raw_result']['log']


def test_status_streams_tail_while_running(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'build', [_py([_PRINT_SCRIPT])], str(tmp_path))

    # The first line should appear while the command is still sleeping.
    saw_line = _wait_until(lambda: any('line-1' in line for line in runner.status(job_id)['log_tail']))
    assert saw_line, 'streamed output did not appear in the tail while running'

    finished = _wait_until(lambda: not runner.status(job_id)['running'])
    assert finished
    status = runner.status(job_id)
    assert 'line-2' in status['log_tail']


def test_cancel_terminates_a_running_job(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'flash', [_py([_SLEEP_SCRIPT.format(seconds=30)])], str(tmp_path))

    assert _wait_until(lambda: runner.status(job_id)['running'] is True)
    cancelled = runner.cancel(job_id)
    assert cancelled is True

    finished = _wait_until(lambda: not runner.status(job_id)['running'])
    assert finished, 'cancelled job did not stop'

    status = runner.status(job_id)
    assert status['running'] is False
    assert status['raw_result']['success'] is False
    assert 'Cancelled' in status['raw_result']['error']


def test_cancel_returns_false_for_unknown_or_finished_job(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    assert runner.cancel('nope') is False

    job_id = runner.start('klipper', 'build', [_py(['print("done")'])], str(tmp_path))
    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert runner.cancel(job_id) is False


def test_single_active_job_per_target(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'build', [_py([_SLEEP_SCRIPT.format(seconds=30)])], str(tmp_path))
    try:
        runner.start('klipper', 'flash', [_py(['print("second")'])], str(tmp_path))
        assert False, 'Expected a second concurrent job for the same target to be rejected'
    except ValueError as exc:
        assert 'already running' in str(exc)

    # A different target is unaffected.
    other_id = runner.start('katapult', 'build', [_py(['print("other")'])], str(tmp_path))
    assert other_id != job_id


def test_parallel_jobs_on_different_targets(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    klipper_id = runner.start('klipper', 'build', [_py([_SLEEP_SCRIPT.format(seconds=1)])], str(tmp_path))
    katapult_id = runner.start('katapult', 'flash', [_py([_SLEEP_SCRIPT.format(seconds=1)])], str(tmp_path))

    assert klipper_id != katapult_id
    assert _wait_until(lambda: not runner.status(klipper_id)['running'])
    assert _wait_until(lambda: not runner.status(katapult_id)['running'])


def test_command_failure_records_error_and_log(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'build', [_py(['import sys; print("boom"); sys.exit(3)'])], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert status['returncode'] == 3
    assert 'exit code 3' in status['raw_result']['error']
    assert 'boom' in status['raw_result']['log']


def test_sequential_commands_run_in_order(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start(
        'klipper',
        'build',
        [
            _py(['print("first")']),
            _py(['print("second")']),
        ],
        str(tmp_path),
    )

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    tail = status['log_tail']
    assert tail.index('first') < tail.index('second')
    assert status['raw_result']['success'] is True


def test_cleanup_commands_run_after_success(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start(
        'klipper',
        'flash',
        [_py(['print("main")'])],
        str(tmp_path),
        cleanup_commands=[_py(['print("cleanup")'])],
    )

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    tail = status['log_tail']
    assert tail.index('main') < tail.index('cleanup')
    assert status['raw_result']['success'] is True
    assert 'cleanup' in status['raw_result']['log']


def test_cleanup_commands_run_after_failure(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start(
        'klipper',
        'flash',
        [_py(['import sys; print("boom"); sys.exit(3)'])],
        str(tmp_path),
        cleanup_commands=[_py(['print("cleanup")'])],
    )

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'cleanup' in status['raw_result']['log']


def test_cleanup_commands_run_after_cancel(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start(
        'klipper',
        'flash',
        [_py([_SLEEP_SCRIPT.format(seconds=5)])],
        str(tmp_path),
        cleanup_commands=[_py(['print("cleanup")'])],
    )

    assert _wait_until(lambda: runner.status(job_id)['running'])
    runner.cancel(job_id)

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'Cancelled.' in status['raw_result']['error']
    assert 'cleanup' in status['raw_result']['log']


def test_cleanup_failure_does_not_flip_main_result(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start(
        'klipper',
        'flash',
        [_py(['print("main")'])],
        str(tmp_path),
        cleanup_commands=[_py(['import sys; sys.exit(9)'])],
    )

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert 'Cleanup command exited with code 9' in status['raw_result']['log']


def _fake_dfu_util_script(tmp_path: Path, marker: str, exit_code: int) -> list[str]:
    """Write an executable 'dfu-util' shim that prints marker and exits."""
    script = tmp_path / 'bin' / 'dfu-util'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f"#!/bin/sh\necho '{marker}'\nexit {exit_code}\n", encoding='utf-8')
    script.chmod(0o755)
    return [str(script)]


def test_dfu_util_nonzero_exit_with_success_marker_counts_as_success(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _fake_dfu_util_script(tmp_path, 'File downloaded successfully', 74)

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert 'downloaded successfully' in status['raw_result']['log']


def test_dfu_util_nonzero_exit_without_success_marker_still_fails(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _fake_dfu_util_script(tmp_path, 'dfu-util: error: something broke', 74)

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'failed with exit code 74' in status['raw_result']['error']


def _fake_make_script(tmp_path: Path, body: str) -> list[str]:
    """Write an executable 'make' shim that runs body and exits with its status."""
    script = tmp_path / 'bin' / 'make'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(f"#!/bin/sh\n{body}\n", encoding='utf-8')
    script.chmod(0o755)
    return [str(script), 'flash', 'NOSUDO=1']


def test_make_wrapped_dfu_util_nonzero_exit_with_marker_counts_as_success(tmp_path):
    """Katapult's `make flash` wraps dfu-util, so the exit-251 quirk must apply."""
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _fake_make_script(
        tmp_path,
        "echo 'Download done.'\n"
        "echo 'File downloaded successfully'\n"
        "echo 'Submitting leave request...'\n"
        "echo \"dfu-util: can't detach\"\n"
        'exit 251',
    )

    job_id = runner.start('katapult', 'flash', [command], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert 'downloaded successfully' in status['raw_result']['log']


def test_make_wrapped_dfu_util_nonzero_exit_without_marker_still_fails(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _fake_make_script(tmp_path, "echo 'make: *** No rule to make target flash'\nexit 2")

    job_id = runner.start('katapult', 'flash', [command], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'failed with exit code 2' in status['raw_result']['error']


# ---------------------------------------------------------------------------
# Phase 3 — success is a positive marker, not the exit code.
# `flashtool` exits 0 even when the board lands in the WRONG bootloader
# ("Device is not Katapult, exiting..."), so exit 0 alone cannot mean
# "firmware written". A real upload prints "Write complete: N pages".
# ---------------------------------------------------------------------------

def _markers_for(command: list[str]) -> dict[str, list[str]]:
    return {' '.join(command): ['Write complete']}


def test_exit_zero_without_success_marker_fails_the_job(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("Device is not Katapult, exiting...")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'did not confirm success' in status['raw_result']['error']
    assert 'did not confirm success' in status['raw_result']['log']


def test_exit_zero_with_success_marker_passes_the_job(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("Write complete: 128 pages")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True


def test_marker_failure_skips_remaining_commands(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    first = _py(['print("Device is not Katapult, exiting...")'])
    second = _py(['print("second-ran")'])

    job_id = runner.start('klipper', 'flash', [first, second], str(tmp_path),
                          success_markers=_markers_for(first))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'second-ran' not in status['raw_result']['log']


def test_markers_for_other_commands_do_not_affect_this_one(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("unrelated command")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers={'/some/other command': ['Nope']})

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert runner.status(job_id)['raw_result']['success'] is True


# ---------------------------------------------------------------------------
# Phase 4 — failure honesty: a marker failure that leaves the board in its
# ROM bootloader says so; a cancelled upload says the board may be left in
# its bootloader; a failed upload after a -r entry names DTR auto-reset.
# ---------------------------------------------------------------------------

def test_marker_failure_appends_dfu_landing_hint(tmp_path, monkeypatch):
    import services.flash_jobs as flash_jobs_module

    scans = [set(), {'0483:df11'}]
    monkeypatch.setattr(flash_jobs_module, '_bootloader_flash_device_ids',
                        lambda: scans.pop(0) if scans else set())

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("Device is not Katapult, exiting...")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    log = runner.status(job_id)['raw_result']['log']
    assert 'ROM bootloader' in log
    assert '0483:df11' in log


def test_marker_failure_without_new_bootloader_id_adds_no_hint(tmp_path, monkeypatch):
    import services.flash_jobs as flash_jobs_module

    monkeypatch.setattr(flash_jobs_module, '_bootloader_flash_device_ids', lambda: set())

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("Device is not Katapult, exiting...")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert 'ROM bootloader' not in runner.status(job_id)['raw_result']['log']


def test_landing_hint_diffs_against_preexisting_bootloader_ids(tmp_path, monkeypatch):
    # C-L2: a board ALREADY in its ROM bootloader before the job is not
    # evidence the job put it there — the hint must diff the post-failure
    # probe against the preexisting set, not just probe once.
    import services.flash_jobs as flash_jobs_module

    scans = [{'0483:df11'}, {'0483:df11'}]
    monkeypatch.setattr(flash_jobs_module, '_bootloader_flash_device_ids',
                        lambda: scans.pop(0) if scans else set())

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("Device is not Katapult, exiting...")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert 'ROM bootloader' not in runner.status(job_id)['raw_result']['log']


def test_nonzero_exit_after_upload_appends_dfu_landing_hint(tmp_path, monkeypatch):
    # A-G3: an upload that dies NON-ZERO (not a timeout, not a missing
    # marker) can still land the board in its ROM bootloader — the recovery
    # hint the timeout/marker-failure paths give must also fire here.
    import services.flash_jobs as flash_jobs_module

    scans = [set(), {'0483:df11'}]
    monkeypatch.setattr(flash_jobs_module, '_bootloader_flash_device_ids',
                        lambda: scans.pop(0) if scans else set())

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['raise SystemExit(1)'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    log = status['raw_result']['log']
    assert status['raw_result']['success'] is False
    assert 'failed with exit code 1' in (status['raw_result']['error'] or '')
    assert 'ROM bootloader' in log
    assert '0483:df11' in log


def test_cleanup_children_do_not_inherit_srctree(monkeypatch, tmp_path):
    # B-G1: cleanup (`systemctl start klipper`) spawns in the same request
    # window as the flash itself — the ambient srctree parse scratch must
    # not leak to it either.
    import subprocess as _sp
    import services.flash_jobs as flash_jobs_module

    monkeypatch.setenv('srctree', str(tmp_path / 'poisoned-checkout'))
    captured_envs = []
    real_run = _sp.run

    def fake_run(cmd, **kwargs):
        captured_envs.append(kwargs.get('env'))
        return real_run(cmd, **kwargs)

    monkeypatch.setattr(flash_jobs_module.subprocess, 'run', fake_run)
    script = "import os; print('SRCTREE=' + repr(os.environ.get('srctree')))"

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    job_id = runner.start('klipper', 'build', [_py([script])], str(tmp_path),
                          cleanup_commands=[_py([script])])

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    log = runner.status(job_id)['raw_result']['log']
    assert log.count('SRCTREE=None') == 2  # main child AND cleanup child
    assert captured_envs, 'cleanup never went through subprocess.run'
    for env in captured_envs:
        assert env is not None and 'srctree' not in env


def test_status_never_reports_finished_without_result(tmp_path, monkeypatch):
    # D-L1 (pre-existing on main, surfaced by PR #55 gating): _finish used to
    # clear running BEFORE publishing raw_result, with the log-file read in
    # between — a status() observer polling in that window saw a finished job
    # with raw_result None. The publish is now one critical section; this
    # test stretches the old window with a slow log read and asserts the
    # invariant holds for every observation.
    import pathlib
    import time as _time

    real_read_text = pathlib.Path.read_text

    def slow_read_text(self, *args, **kwargs):
        _time.sleep(0.4)  # the old window: this used to run after running=False
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(pathlib.Path, 'read_text', slow_read_text)

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    # The command's own delay guarantees the patch lands before _finish reads.
    command = _py(['import time; time.sleep(0.3); print("Write complete: 128 pages")'])
    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    violations = []
    finished = False
    deadline = _time.monotonic() + 6.0
    while _time.monotonic() < deadline:
        status = runner.status(job_id)
        if not status['running']:
            if status['raw_result'] is None:
                violations.append(status)
            finished = True
            break
        _time.sleep(0.005)

    assert finished, 'job did not finish in time'
    assert not violations, f'status reported a finished job with raw_result=None: {violations}'
    result = runner.status(job_id)['raw_result']
    assert result['success'] is True
    assert 'Write complete' in result['log']


def test_cancel_during_upload_adds_bootloader_recovery_hint(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['import time; print("uploading", flush=True); time.sleep(30)'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))
    assert _wait_until(lambda: any('uploading' in line for line in runner.status(job_id)['log_tail']))
    runner.cancel(job_id)

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    log = runner.status(job_id)['raw_result']['log']
    assert 'may be left in its bootloader' in log


def _fake_flashtool(tmp_path: Path, name: str, body: str) -> list[str]:
    script = tmp_path / name / 'flashtool.py'
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text('#!/bin/sh\n' + body + '\n', encoding='utf-8')
    script.chmod(0o755)
    return [str(script)]


def test_failed_upload_after_entry_names_dtr_auto_reset(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    entry = _fake_flashtool(tmp_path, 'entry', 'echo "Bootloader Request Complete"')
    upload = _fake_flashtool(tmp_path, 'upload', 'echo "boom"; exit 1')
    entry_cmd = entry + ['-r', '-d', '/dev/ttyUSB0']
    upload_cmd = upload + ['-d', '/dev/ttyUSB0', '-f', 'klipper.bin']

    job_id = runner.start('klipper', 'flash', [entry_cmd, upload_cmd], str(tmp_path),
                          success_markers={' '.join(upload_cmd): ['Write complete']})

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    log = runner.status(job_id)['raw_result']['log']
    assert 'CH340' in log or 'auto-reset' in log


# ---------------------------------------------------------------------------
# F2 TOCTOU — the runner re-reads print state immediately before the klipper
# stop command; F7 — the timeout landing hint and the DTR gate's negative;
# F6 — cancel landing after Popen still reports the between-modes window.
# ---------------------------------------------------------------------------

_STOP_ARGS = [sys.executable, '-c', 'pass', 'systemctl', 'stop', 'klipper']


def _stub_recheck(monkeypatch, error, log_line):
    # Patch the flash_jobs namespace: the runner resolved the helper via a
    # from-import, so the flash_jobs binding is what actually executes.
    import services.flash_jobs as flash_jobs_module

    monkeypatch.setattr(flash_jobs_module, '_print_recheck_before_stop',
                        lambda: (error, log_line))


def test_stop_command_aborts_job_when_a_print_started_after_confirmation(tmp_path, monkeypatch):
    _stub_recheck(monkeypatch,
                  'A print started after the flash was confirmed - aborting before Klipper is stopped.', None)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("upload-ran")'])

    job_id = runner.start('klipper', 'flash', [_STOP_ARGS, upload], str(tmp_path),
                          success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'print started after the flash was confirmed' in status['raw_result']['error']
    assert 'upload-ran' not in status['raw_result']['log']


def test_stop_command_records_the_blind_proceed_in_the_job_log(tmp_path, monkeypatch):
    _stub_recheck(monkeypatch, None,
                  'Print state could not be read before stopping Klipper - continuing the flash.')
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("Write complete: 1 pages")'])

    job_id = runner.start('klipper', 'flash', [_STOP_ARGS, upload], str(tmp_path),
                          success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert 'could not be read' in status['raw_result']['log']


def test_user_level_stop_script_gets_the_same_print_recheck(tmp_path, monkeypatch):
    """R10: the stopping_klipper rail has TWO command shapes — the systemctl
    stop (pinned above) and the user-level stop_klipper_port_holder.py step.
    The recheck is a safety property, not a predicate unit test: a runner
    refactor that routes only systemctl-shaped commands through the gate must
    turn THIS test red (upload would run while a print started after
    confirmation, klippy killed mid-print by the step the matcher missed)."""
    _stub_recheck(monkeypatch,
                  'A print started after the flash was confirmed - aborting before Klipper is stopped.', None)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("upload-ran")'])
    # python -c 'pass' ignores the trailing argv; the gate classifies by the
    # path token's basename, exactly as the planner emits it.
    port_stop = [sys.executable, '-c', 'pass',
                 '/opt/kwc/backend/services/stop_klipper_port_holder.py',
                 '/dev/serial/by-id/usb-Klipper_x-if00']

    job_id = runner.start('klipper', 'flash', [port_stop, upload], str(tmp_path),
                          success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'print started after the flash was confirmed' in status['raw_result']['error']
    assert 'upload-ran' not in status['raw_result']['log']


def test_recheck_never_fires_on_non_stop_commands(tmp_path, monkeypatch):
    def explode():
        raise AssertionError('_print_recheck_before_stop must only run before a klipper stop')
    import services.flash_jobs as flash_jobs_module

    monkeypatch.setattr(flash_jobs_module, '_print_recheck_before_stop', explode)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("hello")'])

    job_id = runner.start('klipper', 'build', [command], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert runner.status(job_id)['raw_result']['success'] is True


def test_upload_timeout_after_entry_appends_landing_hint(tmp_path, monkeypatch):
    """F7: the timeout branch shares the marker-failure landing-hint probe."""
    import services.flash_jobs as flash_jobs_module

    scans = [set(), {'0483:df11'}]
    monkeypatch.setattr(flash_jobs_module, '_bootloader_flash_device_ids',
                        lambda: scans.pop(0) if scans else set())
    runner = FlashJobRunner(log_dir=tmp_path / 'logs', command_timeout=1)
    upload = _py(['import time; time.sleep(30)'])

    job_id = runner.start('klipper', 'flash', [upload], str(tmp_path),
                          success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'], timeout=20.0)
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'timed out' in status['raw_result']['error']
    assert 'ROM bootloader' in status['raw_result']['log']


def test_failed_upload_without_entry_command_skips_dtr_hint(tmp_path):
    """F7 lock: the DTR line belongs ONLY to flashes that ran a -r entry."""
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _fake_flashtool(tmp_path, 'plain', 'echo "boom"; exit 1')

    job_id = runner.start('klipper', 'flash', [upload], str(tmp_path),
                          success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    log = runner.status(job_id)['raw_result']['log']
    assert 'may be left in its bootloader' in log
    assert 'CH340' not in log
    assert 'auto-reset' not in log


def test_cancel_landing_after_popen_still_adds_recovery_hint(tmp_path, monkeypatch):
    """F6: cancel between the loop-top check and the lock read must not skip
    the may-be-left hint the main cancel branch emits."""
    import services.flash_jobs as flash_jobs_module

    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['import time; time.sleep(30)'])
    real_popen = flash_jobs_module.subprocess.Popen

    def racing_popen(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        # Fire ONLY on the upload's Popen (the bootloader-id probe also
        # goes through subprocess.run -> Popen; cancelling on that one would
        # hit the pre-command loop-top branch, not this race window).
        argv = args[0] if args else kwargs.get("args") or kwargs.get("program")
        if list(argv) == command:
            for job in runner._jobs.values():
                with job.lock:
                    job.cancelled = True
        return process

    monkeypatch.setattr(flash_jobs_module.subprocess, 'Popen', racing_popen)
    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'], timeout=20.0)
    status = runner.status(job_id)
    assert status['raw_result']['success'] is False
    assert 'may be left in its bootloader' in status['raw_result']['log']


def test_plan_warnings_appear_in_the_job_log(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("ok")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          plan_warnings=['WARNING: old flash tool'])

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert runner.status(job_id)['raw_result']['log'].startswith('WARNING: old flash tool')



# ---------------------------------------------------------------------------
# Guided flash wizard, Phase 2 — structured step rows on the runner.
# The checklist derives from the planner's own commands; rows flip at the
# SUCCESS-DECISION branches (dfu-exit-251 continue, marker check), never at
# raw exit codes. Display-only rows (klipper_running) must never flip the
# job result.
# ---------------------------------------------------------------------------

import pytest  # noqa: E402

import services.flash_jobs as flash_jobs_module  # noqa: E402


@pytest.fixture(autouse=True)
def _stub_klipper_running_probe(monkeypatch):
    """The post-cleanup klipper_running probe is display-only but touches
    systemctl + Moonraker. Default-stub it UNKNOWN-fast (service inactive +
    moonraker None -> immediate 'skipped', zero sleep) so the pre-existing
    cleanup tests neither add probe latency nor hit a live Moonraker —
    conftest carries NO network guard (pitfall 14). Probe-behaviour tests
    below override these bindings explicitly."""
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: 'inactive')
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state', lambda *a, **k: None)


def _step_states(status):
    return {row['id']: row['state'] for row in status['steps']}


def _wait_steps_idle(job_id, runner, timeout=10.0):
    """Wait for the MAIN sequence to end (commands_done) — cleanup/probe
    may still be running, which is exactly the cancel-law window."""
    return _wait_until(
        lambda: runner._jobs[job_id].commands_done if job_id in runner._jobs else False,
        timeout=timeout,
    )


def test_steps_are_derived_and_all_done_after_a_successful_flash(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("Write complete: 2 pages")'])
    cleanup = _py(['print("cleanup-ran")', 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [_STOP_ARGS, upload], str(tmp_path),
                          cleanup_commands=[cleanup], success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    # status() exposes EXACTLY {id,label,state} per row (route contract).
    assert all(set(row) == {'id', 'label', 'state'} for row in status['steps'])
    states = _step_states(status)
    assert states == {
        'stopping_klipper': 'done',
        'flashing_board': 'done',
        'starting_klipper': 'done',
        'klipper_running': 'skipped',   # probe stubbed UNKNOWN -> skipped, never failed
    }
    assert status['steps'][0]['label'] == 'Stopping Klipper'


def test_step_row_is_running_while_its_command_executes(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'flash',
                          [_py(['import time; print("Write complete: 1 pages", flush=True); time.sleep(5)'])],
                          str(tmp_path),
                          success_markers={' '.join(['unused']): []})

    # The row must show 'running' while the upload streams — this is what
    # animates the checklist under the 1500 ms poll.
    saw_running = _wait_until(lambda: any(
        row['state'] == 'running' for row in runner.status(job_id)['steps']))
    assert saw_running, 'step row never entered running state'
    runner.cancel(job_id)
    assert _wait_until(lambda: not runner.status(job_id)['running'])


def test_dfu_util_tolerated_nonzero_exit_flips_step_done_not_failed(tmp_path):
    """THE dfu branch point: exit 74 WITH the download marker is SUCCESS —
    the row must be done, not failed (raw exit codes must not select this)."""
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _fake_dfu_util_script(tmp_path, 'File downloaded successfully', 74)

    job_id = runner.start('katapult', 'flash', [command], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert _step_states(status)['flashing_board'] == 'done'


def test_exit_zero_without_marker_flips_step_failed_not_done(tmp_path):
    """THE marker branch point: exit 0 WITHOUT the marker is FAILURE — a
    green flashing_board row here would be the wizard's worst lie."""
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    command = _py(['print("Device is not Katapult, exiting...")'])

    job_id = runner.start('klipper', 'flash', [command], str(tmp_path),
                          success_markers=_markers_for(command))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert _step_states(runner.status(job_id))['flashing_board'] == 'failed'


def test_remaining_steps_stay_pending_after_a_mid_sequence_failure(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    # An executable shim NAMED 'make' taking olddefconfig — the classifier
    # matches make by PATH BASENAME, so test shims claim the same rows the
    # real ["make", …] planner commands claim.
    build_shim = tmp_path / 'bin' / 'make'
    build_shim.parent.mkdir(parents=True, exist_ok=True)
    build_shim.write_text('#!/bin/sh\nexit 0\n', encoding='utf-8')
    build_shim.chmod(0o755)
    failing = _fake_dfu_util_script(tmp_path, 'dfu-util: error: nope', 74)

    job_id = runner.start('katapult', 'flash', [[str(build_shim), 'olddefconfig'], failing], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    states = _step_states(runner.status(job_id))
    assert states['building_firmware'] == 'done'
    assert states['flashing_board'] == 'failed'


def test_cancel_mid_command_marks_the_row_cancelled(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'flash', [_py([_SLEEP_SCRIPT.format(seconds=30)])], str(tmp_path))
    assert _wait_until(lambda: runner.status(job_id)['running'] is True)

    assert runner.cancel(job_id) is True
    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert _step_states(runner.status(job_id))['flashing_board'] == 'cancelled'


def test_cancel_returns_false_once_main_commands_are_done(tmp_path):
    """THE cancel law: cleanup ALWAYS completes — cancelling it would lie.
    Between main-sequence end and job finish, cancel() returns False
    (route maps that to 409) while the cleanup/probe rows still advance."""
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("Write complete: 1 pages")'])
    cleanup = _py([_SLEEP_SCRIPT.format(seconds=4), 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [upload], str(tmp_path),
                          cleanup_commands=[cleanup], success_markers=_markers_for(upload))

    assert _wait_steps_idle(job_id, runner), 'main sequence never ended'
    assert runner.status(job_id)['running'] is True, 'job should still be in cleanup'
    assert runner.cancel(job_id) is False, 'cancel during cleanup must refuse'

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True  # the refused cancel changed nothing
    assert _step_states(status)['starting_klipper'] == 'done'


def test_active_job_reports_the_live_job_then_goes_idle(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')

    job_id = runner.start('klipper', 'flash', [_py([_SLEEP_SCRIPT.format(seconds=30)])], str(tmp_path))

    # The wizard's reattach path: a client that lost the job id (reload,
    # second tab) must be able to rediscover it through the target.
    active = runner.active_job('klipper')
    assert active == {'job_id': job_id, 'kind': 'flash', 'running': True}
    assert runner.active_job('katapult') is None

    runner.cancel(job_id)
    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert runner.active_job('klipper') is None


def test_cleanup_nonzero_exit_fails_only_the_starting_klipper_row(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("Write complete: 1 pages")'])
    cleanup = _py(['raise SystemExit(3)', 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [upload], str(tmp_path),
                          cleanup_commands=[cleanup], success_markers=_markers_for(upload))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True   # display-only law
    states = _step_states(status)
    assert states['flashing_board'] == 'done'
    assert states['starting_klipper'] == 'failed'    # cleanup reflects cleanup
    assert states['klipper_running'] == 'skipped'    # probe never claims attention here


def test_klipper_running_probe_service_active_short_circuits_done(monkeypatch, tmp_path):
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: 'active')
    calls = []
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state',
                        lambda *a, **k: calls.append(1) or None)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    cleanup = _py(['pass', 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [_py(['print("hi")'])], str(tmp_path),
                          cleanup_commands=[cleanup])

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert _step_states(runner.status(job_id))['klipper_running'] == 'done'
    assert calls == [], 'Moonraker poll must not run when systemctl already says active'


def test_klipper_running_probe_polls_until_ready(monkeypatch, tmp_path):
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: 'inactive')
    states = ['startup', 'startup', 'ready']
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state',
                        lambda *a, **k: states.pop(0) if states else 'ready')
    monkeypatch.setattr(flash_jobs_module, '_KLIPPER_PROBE_INTERVAL_SECONDS', 0.01)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    cleanup = _py(['pass', 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [_py(['print("hi")'])], str(tmp_path),
                          cleanup_commands=[cleanup])

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert _step_states(runner.status(job_id))['klipper_running'] == 'done'


def test_klipper_running_probe_unknown_short_circuits_skipped(monkeypatch, tmp_path):
    """No Moonraker -> UNKNOWN -> skipped IMMEDIATELY (never polls, never
    'failed'): the row is display-only and an unreachable probe is not a
    failure signal."""
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: '')
    calls = []
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state',
                        lambda *a, **k: calls.append(1) or None)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    cleanup = _py(['pass', 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [_py(['print("hi")'])], str(tmp_path),
                          cleanup_commands=[cleanup])

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    assert _step_states(runner.status(job_id))['klipper_running'] == 'skipped'
    assert len(calls) <= 1, 'UNKNOWN must short-circuit, not poll'


def test_klipper_running_probe_deadline_is_attention_not_failed(monkeypatch, tmp_path):
    """klippy stuck in startup for the whole window -> attention (amber),
    NEVER failed — the flash itself succeeded."""
    monkeypatch.setattr('services.klipper_rpc.klipper_service_state', lambda: 'inactive')
    monkeypatch.setattr('services.moonraker_status._query_moonraker_klippy_state', lambda *a, **k: 'startup')
    monkeypatch.setattr(flash_jobs_module, '_KLIPPER_PROBE_TIMEOUT_SECONDS', 0.05)
    monkeypatch.setattr(flash_jobs_module, '_KLIPPER_PROBE_INTERVAL_SECONDS', 0.01)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    cleanup = _py(['pass', 'systemctl', 'start', 'klipper'])

    job_id = runner.start('klipper', 'flash', [_py(['print("hi")'])], str(tmp_path),
                          cleanup_commands=[cleanup])

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    status = runner.status(job_id)
    assert status['raw_result']['success'] is True
    assert _step_states(status)['klipper_running'] == 'attention'


def test_print_guard_abort_marks_stopping_row_failed(tmp_path, monkeypatch):
    _stub_recheck(monkeypatch, 'A print started after the flash was confirmed - aborting.', None)
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    upload = _py(['print("upload-ran")'])

    job_id = runner.start('klipper', 'flash', [_STOP_ARGS, upload], str(tmp_path))

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    states = _step_states(runner.status(job_id))
    assert states['stopping_klipper'] == 'failed'
    assert states['flashing_board'] == 'pending'  # never reached — stays pending


def test_explicit_steps_parameter_overrides_derivation(tmp_path):
    runner = FlashJobRunner(log_dir=tmp_path / 'logs')
    custom = [{'id': 'flashing_board', 'label': 'Custom upload', 'command_count': 1}]

    job_id = runner.start('klipper', 'flash', [_py(['print("hi")'])], str(tmp_path),
                          steps=custom)

    assert _wait_until(lambda: not runner.status(job_id)['running'])
    steps = runner.status(job_id)['steps']
    assert steps == [{'id': 'flashing_board', 'label': 'Custom upload', 'state': 'done'}]
