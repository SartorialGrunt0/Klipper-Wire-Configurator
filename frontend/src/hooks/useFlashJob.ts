/**
 * useFlashJob — the flash-job lifecycle hook extracted from
 * FirmwareDialog's pollFlashJob closure (:698) + start/cancel handlers.
 *
 * Owning: polling (1.5 s), cancel, REATTACH (jobs/active on mount and
 * after a 409 at start — reload/second-tab never dead-end), the
 * immediate-failure branch (`'job_id' in started`), the post-flash
 * device rescan, and the D6 log slice writes (tail each poll, finalized
 * `result.log` at completion — the retention law lives in wizardStore).
 *
 * Mounted ONCE by FlashWizardDialog (not by StepProgress) so polling
 * survives step navigation; StepProgress consumes the store state.
 */
import { useCallback, useEffect, useRef } from 'react';
import * as api from '../services/api';
import type { FlashTargetKey, NativeFlashJobStatus } from '../services/api';
import { builtArtifactName, scanErrorToMessage } from '../utils/flashWizard';
import { firmwareCandidateValues, pollKlipperAfterFlash } from '../utils/flashFirmware';
import { useWizardStore } from '../stores/wizardStore';

const JOB_POLL_MS = 1500;

export type JobStartOutcome =
  | { started: true; jobId: string; kind: 'build' | 'flash' }
  /** Pre-job validation failure — the standard command result, shown on the summary. */
  | { started: false; failure: api.NativeFlashCommandResult }
  | { started: false; error: string };

interface FlashJobParams {
  checkoutPath: string;
  flashDevice: string;
  flashMethod: string;
}

export function useFlashJob() {
  const pollTimerRef = useRef<number | null>(null);
  const epochRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      // Unmount stops the poll chain; the JOB keeps running (server-side)
      // and jobs/active re-adopts it — never cancel on unmount.
      mountedRef.current = false;
      epochRef.current += 1;
      if (pollTimerRef.current !== null) {
        window.clearTimeout(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, []);

  const poll = useCallback((target: FlashTargetKey, jobId: string) => {
    const epoch = epochRef.current;
    const tick = async () => {
      if (!mountedRef.current || epochRef.current !== epoch) {
        return;
      }
      let status: api.NativeFlashJobStatus;
      try {
        status = await api.getNativeFlashJobStatus(target, jobId);
      } catch {
        // A vanished/unknown job must not strand the UI in Progress —
        // re-attach (live → adopt, idle → clear) instead of lying. The
        // "idle → clear" half used to be a bare `return false`, which
        // stranded the panel in Progress against a dead job (Cancel would
        // then 409). Clear only when THIS job is still the tracked one —
        // a newer job may have started during the await.
        const adopted = await reattachRef.current?.(target);
        if (!mountedRef.current || epochRef.current !== epoch) {
          return;
        }
        const store = useWizardStore.getState();
        if (!adopted && store.panels[target].activeJobId === jobId) {
          store.clearJob();
          store.setJobStatus(null);
          store.updatePanel(target, (current) => ({
            ...current,
            status: 'idle',
            activeJobId: null,
            message: 'The flash job ended or is no longer running.',
            messageTone: 'info',
          }));
        }
        return;
      }
      if (!mountedRef.current || epochRef.current !== epoch) {
        return;
      }
      const store = useWizardStore.getState();
      store.writeTail(status.log_tail);
      store.setJobStatus(status);
      if (status.running) {
        pollTimerRef.current = window.setTimeout(() => void tick(), JOB_POLL_MS);
        return;
      }
      finalize(target, jobId, status);
    };
    void tick();
  }, []);

  const finalize = useCallback((target: FlashTargetKey, jobId: string, status: NativeFlashJobStatus) => {
    const store = useWizardStore.getState();
    const panel = store.panels[target];
    // Ownership guard FIRST: finalizeJob writes the shared jobStatus/finalLog
    // slice, so a superseded/cross-target job must be rejected BEFORE that
    // write — otherwise a late finalize stamps the wrong owner's result.
    if (!panel.activeJobId || panel.activeJobId !== jobId) {
      return;
    }
    store.finalizeJob(status);
    const result = status.result;
    const kind = status.kind;
    // Names the NEWEST flashable image, not the name-ranked primary (see
    // `builtArtifactName`) — a build that wrote a .bin must not announce the
    // stale cross-family .uf2 sitting in out/.
    const builtName = builtArtifactName(result);
    store.updatePanel(target, (current) => ({
      ...current,
      status: 'idle',
      activeJobId: null,
      liveLog: null,
      checkoutPath: result?.checkout_path || current.checkoutPath,
      flashMethod: result?.flash_method || current.flashMethod,
      commandResult: result || current.commandResult,
      flashState: current.flashState && result
        ? {
            ...current.flashState,
            checkout_path: result.checkout_path || current.flashState.checkout_path,
            out_path: result.out_path || current.flashState.out_path,
            artifacts: result.artifacts,
            primary_artifact: result.primary_artifact,
          }
        : current.flashState,
      message: result?.success
        ? kind === 'build'
          ? builtName
            ? `Built ${builtName} in ${result.out_path}`
            : `Build completed in ${result.out_path}`
          : `${result.flash_method || current.flashMethod || 'Flash'} completed${result.flash_device ? ` using ${result.flash_device}` : ''}.`
        : result?.error || (kind === 'build' ? 'Build failed.' : 'Flash failed.'),
      messageTone: result?.success ? 'success' : 'error',
    }));
    if (kind === 'flash' && result?.success) {
      // USB enumeration changed after a flash — refresh candidates.
      // Round-2 B-8: BOTH targets, like the manual Refresh — a stale
      // devicesScanError on the other panel must not survive the flash.
      // Round-2 review: exactly ONE pair of force-refresh scans — the
      // awaited pair below also fulfills B-8; a second void pair would
      // double the 60 s hardware probes AND race on the candidate lists.
      // Refresh law: the version verdicts are about to be WRONG (the
      // board just changed firmware, klippy is restarting) — refetch
      // once klippy is back, never show pre-flash verdicts as current.
      const rescans = [scanDevices('klipper', true), scanDevices('katapult', true)];
      void refreshFirmwareAfterFlash(target, rescans);
    }
  }, []);

  const scanDevices = useCallback(async (target: FlashTargetKey, forceRefresh = false) => {
    const store = useWizardStore.getState();
    const checkoutPath = store.panels[target].checkoutPath.trim() || undefined;
    store.updatePanel(target, (panel) => ({ ...panel, devicesScanning: true, devicesScanError: null }));
    try {
      const result = await api.scanNativeFlashDevices(target, checkoutPath, forceRefresh);
      useWizardStore.getState().updatePanel(target, (panel) => ({
        ...panel,
        devicesScanning: false,
        // SETTLED (success or error) is what the Device step waits on —
        // "scanning" alone has a blind window before this call starts.
        devicesScanSettled: true,
        // Round-2 B-7: the route can settle 200-with-error (checkout
        // unresolved) with an empty candidate list — that in-band error
        // is a SETTLED FAILURE and must surface like a thrown one, not
        // become a false "No devices detected yet."
        devicesScanError: result.error ? scanErrorToMessage(result.error) : null,
        scannedDeviceCandidates: result.candidates,
      }));
    } catch (error) {
      // F7: a settled error must be VISIBLE. A hung scan is turned into
      // a settled error by the client-side timeout on the api call, and
      // every failure path lands here with a message the Device step
      // renders — no silent wedge, no false "No devices detected yet."
      useWizardStore.getState().updatePanel(target, (panel) => ({
        ...panel,
        devicesScanning: false,
        devicesScanSettled: true,
        devicesScanError: scanErrorToMessage(error),
      }));
    }
  }, []);

  const adopt = useCallback((job: { job_id: string; kind: 'build' | 'flash' }, target: FlashTargetKey, origin: 'started' | 'adopted') => {
    const store = useWizardStore.getState();
    store.beginJob({ jobId: job.job_id, kind: job.kind, target, origin });
    store.updatePanel(target, (panel) => ({
      ...panel,
      status: job.kind === 'build' ? 'building' : 'flashing',
      activeJobId: job.job_id,
      liveLog: null,
    }));
    poll(target, job.job_id);
  }, [poll]);

  const reattach = useCallback(async (target?: FlashTargetKey) => {
    const store = useWizardStore.getState();
    const resolved = target || store.target;
    try {
      const active = await api.getActiveNativeFlashJob(resolved);
      if ('running' in active && active.running) {
        // Reattach never started this job — job-identity law: origin
        // 'adopted' bars the Update success message below.
        adopt({ job_id: active.job_id, kind: active.kind }, resolved, 'adopted');
        return true;
      }
    } catch {
      // Discovery is best-effort; a failed probe never blocks the wizard.
    }
    return false;
  }, [adopt]);

  const reattachRef = useRef(reattach);
  reattachRef.current = reattach;

  const startBuild = useCallback(async (target: FlashTargetKey, params: FlashJobParams): Promise<JobStartOutcome> => {
    const store = useWizardStore.getState();
    try {
      const started = await api.startNativeFlashBuild(target, params.checkoutPath.trim() || undefined);
      if (!('job_id' in started)) {
        store.updatePanel(target, (current) => ({
          ...current,
          status: 'idle',
          commandResult: started,
          message: started.error || `${started.display_name} build failed.`,
          messageTone: 'error',
        }));
        return { started: false, failure: started };
      }
      adopt({ job_id: started.job_id, kind: 'build' }, target, 'started');
      return { started: true, jobId: started.job_id, kind: 'build' };
    } catch (error) {
      if (error instanceof api.ApiError && error.status === 409) {
        // Something is already running for this target — reattach, don't
        // dead-end (same law as the reload path).
        if (await reattach(target)) {
          const after = useWizardStore.getState().job;
          return after ? { started: true, jobId: after.jobId, kind: after.kind } : { started: false, error: 'A flash job is already running.' };
        }
      }
      const message = error instanceof Error ? error.message : 'Failed to build the selected target.';
      store.updatePanel(target, (current) => ({ ...current, status: 'idle', message, messageTone: 'error' }));
      return { started: false, error: message };
    }
  }, [adopt, reattach]);

  const startFlash = useCallback(async (target: FlashTargetKey, params: FlashJobParams): Promise<JobStartOutcome> => {
    const store = useWizardStore.getState();
    try {
      const started = await api.startNativeFlashFlash(
        target,
        params.checkoutPath.trim() || undefined,
        params.flashDevice.trim() || undefined,
        params.flashMethod || undefined,
      );
      if (!('job_id' in started)) {
        store.updatePanel(target, (current) => ({
          ...current,
          status: 'idle',
          commandResult: started,
          message: started.error || `${started.display_name} flash failed.`,
          messageTone: 'error',
        }));
        return { started: false, failure: started };
      }
      adopt({ job_id: started.job_id, kind: 'flash' }, target, 'started');
      return { started: true, jobId: started.job_id, kind: 'flash' };
    } catch (error) {
      if (error instanceof api.ApiError && error.status === 409) {
        if (await reattach(target)) {
          const after = useWizardStore.getState().job;
          return after ? { started: true, jobId: after.jobId, kind: after.kind } : { started: false, error: 'A flash job is already running.' };
        }
      }
      const message = error instanceof Error ? error.message : 'Failed to flash the selected target.';
      store.updatePanel(target, (current) => ({ ...current, status: 'idle', message, messageTone: 'error' }));
      return { started: false, error: message };
    }
  }, [adopt, reattach]);

  const cancel = useCallback(async (): Promise<{ ok: boolean; error?: string }> => {
    const store = useWizardStore.getState();
    const job = store.job;
    if (!job) {
      return { ok: false, error: 'No active job.' };
    }
    try {
      await api.cancelNativeFlashJob(job.target, job.jobId);
      store.updatePanel(job.target, (current) => ({
        ...current,
        message: current.status === 'building' ? 'Cancelling build...' : 'Cancelling flash...',
        messageTone: 'info',
      }));
      return { ok: true };
    } catch (error) {
      // 409 here means the main command sequence already ended — the
      // CANCEL LAW (cleanup always completes). Surface it, never pretend.
      const message = error instanceof Error ? error.message : 'Failed to cancel the running job.';
      store.updatePanel(job.target, (current) => ({ ...current, message, messageTone: 'error' }));
      return { ok: false, error: message };
    }
  }, []);

  return { startBuild, startFlash, cancel, reattach, scanDevices, adopt };
}

/**
 * Post-flash firmware re-check (plan refresh law): klippy restarts after
 * every flash, so poll klippy/status at 1 s x 20 — EARLY-EXIT on
 * state==='error' so a red version verdict renders immediately instead
 * of at try 20 — wait for the post-flash device RESCANS, then refetch
 * the verdicts for the CURRENT candidates. Budget exhaustion is never a
 * silent pretend-fresh: the current facts are fetched AND the slice is
 * tagged stale (Review-step Refresh affordance). beginJob cleared the
 * pre-flash verdicts (refresh law), so "keep the previous payload" is
 * not an available state here — honest current facts + the stale tag is
 * the reconciliation of the two laws.
 */
async function refreshFirmwareAfterFlash(
  target: FlashTargetKey,
  rescans: Promise<unknown>[],
): Promise<void> {
  const outcome = await pollKlipperAfterFlash(() => api.getKlipperStatus());
  // Candidates must be the POST-flash ones: wait for the rescans finalize
  // fired, or the fetch would join against stale device strings while the
  // dialog's settled-flag effect never re-fires to correct them.
  await Promise.allSettled(rescans);
  const settled = useWizardStore.getState();
  await settled.fetchFirmwareStatus(target, firmwareCandidateValues(settled.panels));
  const after = useWizardStore.getState();
  if (outcome === 'exhausted') {
    // Exhaustion vs the refresh law: beginJob already cleared the verdicts,
    // so "keep the previous ones" is not an available state — instead the
    // CURRENT facts are fetched (klippy-down rows honestly unknown) and the
    // slice is tagged stale: the Review callout says "check went stale"
    // with Refresh. Never a silent pretend-fresh.
    after.markFirmwareStale(target);
    return;
  }
  if (outcome === 'ready' && after.job?.origin === 'started' && after.job.target === target) {
    // Job-identity law: only a job THIS wizard started may be reported
    // as the update — an adopted/reattached job gets the plain
    // completion message finalize already wrote, no sync claim.
    after.updatePanel(target, (panel) => ({
      ...panel,
      message: 'Flash completed — board firmware is synced to the host version.',
      messageTone: 'success',
    }));
  }
}
