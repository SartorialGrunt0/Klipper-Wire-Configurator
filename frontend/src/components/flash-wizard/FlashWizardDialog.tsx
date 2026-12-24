/**
 * FlashWizardDialog — the guided flash flow (device → target → params →
 * summary → progress), replacing FirmwareDialog entirely (D2,
 * permanent-adoption: the old flat two-panel dialog is DELETED on this
 * branch, not dual-pathed).
 *
 * ENGINE REUSE LAW: everything still flows through the same
 * /native/flash/{target}* routes with the same panel-state machine —
 * this file re-arranges the CHROME, not the machinery. The command→step
 * classification lives backend-side; the log retention lives in
 * wizardStore (D6).
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import * as api from '../../services/api';
import type { NativeFlashProfileSummary } from '../../services/api';
import { useFlashJob } from '../../hooks/useFlashJob';
import { TARGETS, useFlashPanelApi } from '../../hooks/useFlashPanelApi';
import {
  cloneField,
  flashMethodRecord,
  inferFlashMethodForDevice,
} from '../../utils/flashPanel';
import { firmwareCandidateValues, firmwareVerdictsPending } from '../../utils/flashFirmware';
import {
  findProfileForDevice,
  planDeviceAssignment,
  planWizardSteps,
} from '../../utils/flashWizard';
import { useWizardStore } from '../../stores/wizardStore';
import Modal, { DialogHeader } from '../Modal';
import StepRoadmap from './StepRoadmap';
import StepDevice from './StepDevice';
import StepTarget from './StepTarget';
import StepParams from './StepParams';
import StepSummary from './StepSummary';
import StepProgress from './StepProgress';
import type { WizardEngine } from './wizardEngine';
import { errorMessage } from '../../utils/errorMessage';

interface FlashWizardDialogProps {
  /** Parent's useDialogMotion result; omitted = snap (unwired). */
  motion?: import('../../hooks/useDialogMotion').DialogMotion;
  onClose: () => void;
}

const STEP_TITLES = ['Flash a board', 'Choose target', 'Configure the build', 'Review', 'Flashing…'];

export default function FlashWizardDialog({ onClose, motion }: FlashWizardDialogProps) {
  const store = useWizardStore();
  const job = useFlashJob();

  // The profile-name alert is NOT a paramsError popup (Cliff): it arms
  // on a Next pressed with a blank name and shows IN the field (red
  // border + the guidance text as the grey placeholder). Disarmed by
  // any typed value or the next Next.
  const [profileNameAlert, setProfileNameAlert] = useState(false);
  const [deviceError, setDeviceError] = useState<string | null>(null);
  const [startError, setStartError] = useState<string | null>(null);

  // Re-key conflict (D3): a device-less profile being re-keyed onto a
  // device another profile already owns. Non-null = the resolve popup is
  // open; Keep moves this config onto the device and deletes the old
  // owner, Cancel aborts and leaves the config device-less.
  const [rekeyConflict, setRekeyConflict] = useState<NativeFlashProfileSummary | null>(null);
  // Error inside the conflict popup: a failed [Keep] delete keeps the
  // popup OPEN and surfaces here — paramsError only renders on the Params
  // step, and the user is still on Device when the delete is attempted.
  const [rekeyError, setRekeyError] = useState<string | null>(null);
  // In-flight guard so a double-clicked [Keep] can't fire two deletes.
  const rekeyBusyRef = useRef(false);

  const setStep = useCallback((index: number) => {
    useWizardStore.getState().setStep(index);
  }, []);

  // The panel API machinery (load/preview/save, profiles, jobs, mount
  // effects) lives in useFlashPanelApi (LF-F8b move-only extraction); step
  // navigation stays here and is handed to the hook.
  const {
    panelsRef,
    updatePanel,
    beginTargetMutation,
    loadState,
    previewNow,
    schedulePreview,
    persistConfig,
    applyCheckoutPath,
    autoSaveProfile,
    handleClearProfile,
    applyProfileToPanel,
    loadFieldHelp,
    runJob,
    paramsError,
    setParamsError,
    startBusy,
    clearingProfile,
  } = useFlashPanelApi({ job, setStep });

  const steps = useMemo(() => planWizardSteps({
    // An "unavailable" claim needs EVIDENCE: a loaded flashState whose
    // available === false. A load ERROR is not evidence — the error path
    // sets loaded:true but leaves flashState null, so keying on flashState
    // (not loaded) keeps the Target step visible instead of auto-skipping
    // it on a config-load blip.
    katapultAvailable: store.panels.katapult.flashState ? Boolean(store.panels.katapult.flashState.available) : true,
    // Device-match law: Params is "skipped" only when a profile matches a
    // REAL device. A device-less selection (device='') must keep Params
    // available — its profile is keyed by name, never auto-loaded by device.
    hasProfileForDevice: Boolean(store.profileName) && Boolean(store.device.trim()),
  }), [store.panels.katapult.flashState, store.profileName, store.device]);

  const panel = store.panels[store.target];
  // What the params header shows: the typed draft, else a REAL saved
  // name (matched profile or device-less selection), else BLANK. A raw
  // device string never pre-fills the name (Cliff,
  // 2026-12-17): with the Device-step alias prompt gone, letting
  // `can0:<uuid>` auto-name a profile would silently ship a profile
  // named after a device string — the field blanks instead and the
  // Params Next gate forces the user to define the name.
  const paramsProfileName = store.profileNameDraft
    ?? store.profileName
    // Device-less identity is NAME (Cliff): before the panel load settles
    // (or if it fails), fall back to the selected device-less profile's
    // name — never a device-derived preview, which would mislabel the
    // config the user just picked. (The committed-alias arm is GONE with
    // the alias sunset: an alias that outlived its profile used to
    // pre-fill deleted names here, and its proposer call could fabricate
    // an "X (2)" no human typed.)
    ?? store.selectedDevicelessName
    ?? '';
  const anyPanelBusy = TARGETS.some((target) => store.panels[target].status !== 'idle');
  const previewPending = panel.status === 'previewing';
  const jobFailed = Boolean(store.jobStatus && !store.jobStatus.running && store.jobStatus.result && !store.jobStatus.result.success);
  const jobSucceeded = Boolean(store.jobStatus && !store.jobStatus.running && store.jobStatus.result?.success);

  const handleDeviceNext = useCallback(async () => {
    const state = useWizardStore.getState();
    const device = state.device.trim();
    // Re-key conflict (D3) is checked FIRST (B-6, round-2 review):
    // [Cancel] must not leave any state committed for the device the
    // user just abandoned. Keep moves this config onto the device and
    // deletes the old owner; Cancel aborts and leaves the config
    // device-less. (Board naming is the Params profile name's job — the
    // saved profile IS the board's label now; the alias map and the
    // device-step prompt are both sunset, 2026-12-17.)
    if (state.selectedDevicelessName && device) {
      const decision = planDeviceAssignment(state.profilesForTarget, device, state.selectedDevicelessName);
      if (decision.kind === 'conflict') {
        setRekeyError(null);
        setRekeyConflict(decision.conflict);
        return;
      }
    }
    const nextSkipped = steps[1]?.skipped;
    setStep(nextSkipped ? 2 : 1);
  }, [steps, setStep]);

  const handleRekeyKeep = useCallback(async () => {
    if (!rekeyConflict || rekeyBusyRef.current) return;
    const state = useWizardStore.getState();
    const target = state.target;
    const conflictName = rekeyConflict.name;
    rekeyBusyRef.current = true;
    setRekeyError(null);
    beginTargetMutation(target);
    try {
      // [Keep] moves the device-less config onto this device: the
      // existing owner (the unpicked one) is deleted so exactly one
      // profile maps to the board. The re-key itself saves on Params
      // Next (planProfileSave re-keys by name).
      await api.deleteNativeFlashProfile(target, conflictName);
      const profiles = await api.listNativeFlashProfiles(target);
      useWizardStore.getState().setProfilesForTarget(profiles);
      // Success closes the popup and advances.
      setRekeyConflict(null);
      const nextSkipped = steps[1]?.skipped;
      setStep(nextSkipped ? 2 : 1);
    } catch (error) {
      // Failure keeps the popup OPEN with the error inline — closing it
      // would strand the message on a step that can't show paramsError.
      setRekeyError(errorMessage(error, 'Failed to delete the existing profile.'));
    } finally {
      rekeyBusyRef.current = false;
    }
  }, [rekeyConflict, steps, setStep]);

  const handleRekeyCancel = useCallback(() => {
    // [Cancel] aborts the re-key — the device-less config stays
    // device-less. Clear the typed device; the selection survives
    // (a manual setDevice keeps it), so the user is back where they were.
    useWizardStore.getState().setDevice('');
    setRekeyError(null);
    setRekeyConflict(null);
  }, []);

  const handleTargetNext = useCallback(async () => {
    const state = useWizardStore.getState();
    let profiles = state.profilesForTarget;
    try {
      profiles = await api.listNativeFlashProfiles(state.target);
      state.setProfilesForTarget(profiles);
    } catch {
      // fall back to whatever's cached
    }
    const matched = findProfileForDevice(profiles, state.device);
    if (matched) {
      const applied = await applyProfileToPanel(state.target, matched.name);
      if ('error' in applied) {
        // Profile load failed — DON'T skip params on a broken seed.
        setParamsError(applied.error);
        setStep(2);
        return;
      }
      setStep(3);
      return;
    }
    setStep(2);
  }, [applyProfileToPanel, setStep]);

  // ── firmware-version wiring (plan Task 3.3) ──────────────────────────
  const scanSettledAll = store.panels.klipper.devicesScanSettled && store.panels.katapult.devicesScanSettled;
  const firmwareFetchSigRef = useRef('');
  useEffect(() => {
    // Fetch AFTER the mount scans settle — the route runs no scan of
    // its own (CLEAR_NODE_ID law), so the candidates ride as params.
    // The signature guard makes the AUTO fetch idempotent: target flips
    // and post-flash rescan settles that end at the SAME candidate set
    // must not fire a second identical GET racing (and late-overwriting)
    // the first. A real change — target or candidate set — changes the
    // signature and fetches. Explicit Refresh is user intent and bypasses
    // this ref by design.
    if (!scanSettledAll) {
      // A scan has not settled yet (mount/reopen window) — invalidate the
      // signature so the first settle always fetches. Manual RESCANS keep
      // the settled flag true by law, so they zero the signature at their
      // call site instead (the onScan link, round-2 nit).
      firmwareFetchSigRef.current = '';
      return;
    }
    const state = useWizardStore.getState();
    const candidates = firmwareCandidateValues(state.panels);
    const signature = `${state.target}|${candidates.join(',')}`;
    // beginJob's retention law CLEARS the verdicts at job start without
    // moving the signature — re-issue the check for a cleared slice (the
    // Device step now waits on verdicts, and held cards would otherwise
    // wait behind a fetch nobody starts). In-flight or settled counts as
    // handled; explicit Refresh still bypasses this ref by design.
    const slice = state.firmwareStatus[state.target];
    const handled = slice.loading || slice.payload !== null || slice.error !== null;
    if (signature === firmwareFetchSigRef.current && handled) {
      return;
    }
    firmwareFetchSigRef.current = signature;
    void state.fetchFirmwareStatus(state.target, candidates);
  }, [scanSettledAll, store.target, store.panels, store.firmwareStatus]);

  const handleFirmwareRefresh = useCallback(() => {
    const state = useWizardStore.getState();
    void state.fetchFirmwareStatus(state.target, firmwareCandidateValues(state.panels));
  }, []);

  function handleFirmwareUpdate(boardDevice: string) {
    // Task 4.1: run the SAME handler a card click runs — beginTargetMutation
    // + the device-inferred method sync (a bare setDevice would leave the
    // PREVIOUS board's flashMethod in the panel, and the Params-Next save
    // would persist it onto this board). Then ride the existing
    // handleTargetNext branch: profile applies → Review, no match →
    // Params. NEVER a bare setStep(Review) — that would PUT the wrong
    // board's assignments.
    handleDeviceChange(boardDevice, true);
    void handleTargetNext();
  }

  const handleParamsNext = useCallback(async () => {
    setParamsError(null);
    // Every Next re-arms the name alert from scratch: it means "the
    // LAST Next was pressed against a blank name".
    setProfileNameAlert(false);
    const state = useWizardStore.getState();
    const device = state.device.trim();
    // Name gate (decision #5 + Cliff's blank-until-named law,
    // 2026-12-17): the profile is keyed by its NAME, and NOTHING may
    // auto-name one any more — neither the device-less 'flash' fallback
    // nor a raw device string behind a fresh board. A save needs a REAL
    // name: an existing profile the selection carries or a typed draft.
    // (The alias arm is gone with the sunset — an alias outliving its
    // profile resurrected deleted names through this very arm.) Params
    // Next blocks until one exists.
    const hasCommittedName = Boolean(
      state.profileName
        || state.selectedDevicelessName,
    );
    if (!hasCommittedName && !state.profileNameDraft?.trim()) {
      // No popup (Cliff): the flag renders the alert IN the field —
      // red border + the sentence as the grey placeholder.
      setProfileNameAlert(true);
      return;
    }
    // D3 guard (save-time backstop — the Device-step conflict popup is
    // the primary resolve; this fires only when the profile list changed
    // between that check and this save, e.g. another tab created a
    // profile): re-keying a device-less profile onto a device ANOTHER
    // profile owns would put two profiles on one board — refuse rather
    // than corrupt the one-device law.
    if (state.selectedDevicelessName && device) {
      const owner = findProfileForDevice(state.profilesForTarget, device);
      if (owner && owner.name !== state.selectedDevicelessName) {
        setParamsError(`"${device}" already has a profile ("${owner.name}"). Clear the device to keep this config device-less, or delete the other profile first.`);
        return;
      }
    }
    const outcome = await autoSaveProfile(store.target);
    if ('error' in outcome) {
      setParamsError(outcome.error);
      return;
    }
    setStep(3);
  }, [autoSaveProfile, setStep, store.target]);

  const handleStart = useCallback(async (kind: 'build' | 'flash') => {
    setStartError(null);
    const outcome = await runJob(store.target, kind);
    if (!outcome.started) {
      setStartError('failure' in outcome ? (outcome.failure.error || 'The job could not start.') : outcome.error);
    }
  }, [runJob, store.target]);

  function handleFieldChange(fieldId: string, value: string, previewImmediately: boolean) {
    const target = store.target;
    // The edit itself outranks any response still in flight (an earlier
    // preview, a slow GET); stale responses must not overwrite it.
    beginTargetMutation(target);
    const panelState = panelsRef.current[target];
    const nextFields = panelState.fields.map((field) => (field.id === fieldId ? { ...field, value } : field));
    const changedField = nextFields.find((field) => field.id === fieldId);
    const nextKnownFields = { ...panelState.knownFields };
    if (changedField) {
      nextKnownFields[fieldId] = cloneField(changedField);
    }
    const nextAssignments = { ...panelState.assignmentValues, [fieldId]: value };
    updatePanel(target, (current) => ({
      ...current,
      fields: nextFields,
      knownFields: nextKnownFields,
      assignmentValues: nextAssignments,
      isDirty: true,
      // The killed in-flight preview would have been the only thing to
      // settle 'previewing'; text edits settle it on blur instead.
      status: previewImmediately ? current.status : 'idle',
    }));
    if (previewImmediately) {
      schedulePreview(target);
    }
  }

  function handleFieldBlur() {
    beginTargetMutation(store.target);
    void previewNow(store.target);
  }

  function handleDeviceChange(value: string, fromCard?: boolean) {
    setDeviceError(null);
    // Device/method picks live in the panel too — a late loadState would
    // otherwise resolve the method back over the user's pick.
    beginTargetMutation(store.target);
    // setDevice drops the profile-name draft — it belongs to the board
    // it was typed for, so changing the device without pressing Next must
    // not carry it onto the next board (the store's law; nothing to clear here).
    const target = store.target;
    // fromCard (a detected-card pick) is a device intent: it drops the
    // device-less selection — last selection wins. Manual entry leaves
    // the flag unset, keeping the selection as the re-key intent (the
    // store's law). With no device-less selection either way, this is a
    // no-op on the selection.
    store.setDevice(value, { fromCard });
    updatePanel(target, (current) => {
      const inferredMethod = inferFlashMethodForDevice(value, current.flashState);
      const fallbackMethod = !value.trim()
        ? current.flashState?.default_flash_method || current.flashMethod
        : current.flashMethod;
      return { ...current, flashDevice: value, flashMethod: inferredMethod || fallbackMethod };
    });
  }

  function handleSelectDeviceless(name: string) {
    const state = useWizardStore.getState();
    setDeviceError(null);
    state.selectDevicelessProfile(name);
    // Load the config's fields so Params can edit them. A load failure
    // drops the selection AND surfaces on the Device step (B-2, round-2
    // review): paramsError only renders on Params, and keeping the
    // selection would let the next Params Next overwrite the config with
    // whatever stale fields the panel happens to hold.
    void applyProfileToPanel(state.target, name).then((applied) => {
      if ('error' in applied) {
        const fresh = useWizardStore.getState();
        if (fresh.selectedDevicelessName === name) fresh.clearDevicelessSelection();
        setDeviceError(applied.error);
      }
    });
  }

  function handleDeleteProfile(name: string) {
    const state = useWizardStore.getState();
    const target = state.target;
    beginTargetMutation(target);
    setDeviceError(null);
    void (async () => {
      try {
        await api.deleteNativeFlashProfile(target, name);
        const profiles = await api.listNativeFlashProfiles(target);
        const fresh = useWizardStore.getState();
        fresh.setProfilesForTarget(profiles);
        // Every card that owns a profile — detected, not-detected, or
        // device-less — routes here (Cliff: all saved profiles are
        // deletable from the Device step). Deleting the config that was
        // being edited drops the selection too — otherwise the next save
        // would silently resurrect it. For a DEVICE-keyed deletion the
        // device string STAYS selected (it is the board's identity, and
        // an unplugged board may come back); setProfilesForTarget re-
        // derives profileName to null, so the profile — not the board —
        // is what the delete removed.
        if (fresh.selectedDevicelessName === name) fresh.clearDevicelessSelection();
      } catch (error) {
        // B-2 (round-2 review): the error renders on the Device step,
        // where the delete was attempted — paramsError is invisible here.
        setDeviceError(errorMessage(error, 'Failed to delete the saved config.'));
      }
    })();
  }

  function handleMethodChange(method: string) {
    beginTargetMutation(store.target);
    updatePanel(store.target, (current) => {
      const currentMethod = current.flashMethod || current.flashState?.default_flash_method || '';
      const currentMethodState = flashMethodRecord(current.flashState, currentMethod);
      const nextMethodState = flashMethodRecord(current.flashState, method);
      const currentDefaultDevice = currentMethodState?.default_device || '';
      const nextDefaultDevice = nextMethodState?.default_device || '';
      const nextFlashDevice = !current.flashDevice || current.flashDevice === currentDefaultDevice
        ? nextDefaultDevice
        : current.flashDevice;
      return { ...current, flashMethod: method, flashDevice: nextFlashDevice };
    });
  }

  const engine: WizardEngine = useMemo(() => ({
    loadState,
    scanDevices: job.scanDevices,
    schedulePreview,
    previewNow,
    persistConfig,
    autoSaveProfile,
    applyProfileToPanel,
    runJob,
    loadFieldHelp,
    applyCheckoutPath,
    cancelJob: job.cancel,
  }), [loadState, job, schedulePreview, previewNow, persistConfig, autoSaveProfile, applyProfileToPanel, runJob, loadFieldHelp, applyCheckoutPath]);

  // ONE-PAINT gate (Cliff): the body shows once this open's facts have
  // settled — panel state, both device scans, and both verdict sets
  // (success OR error: settle always frees the gate, the same law the
  // profiles wait and the scan flag follow). A seeded open satisfies it
  // on frame one; an unseeded one (first click before the boot probe
  // lands) holds a single spinner for the ~300ms the facts take. The
  // latch is per-mount — the dialog unmounts on close, so every open
  // re-arms it, and a mid-session verdict clear (beginJob's retention
  // law) can never hide an already-shown body.
  const factsSettledNow =
    store.panels.klipper.loaded && store.panels.katapult.loaded &&
    store.panels.klipper.devicesScanSettled && store.panels.katapult.devicesScanSettled &&
    !firmwareVerdictsPending(store.firmwareStatus.klipper) &&
    !firmwareVerdictsPending(store.firmwareStatus.katapult);
  const bodyShownRef = useRef(false);
  if (!bodyShownRef.current && factsSettledNow) {
    bodyShownRef.current = true;
  }
  const stepBody = bodyShownRef.current ? (() => {
    switch (store.stepIndex) {
      case 0:
        return (
          <StepDevice
            device={store.device}
            panels={store.panels}
            activeTarget={store.target}
            profiles={store.profilesForTarget}
            selectedDevicelessName={store.selectedDevicelessName}
            hasProfileForDevice={Boolean(store.profileName)}
            devicesScanning={store.panels.klipper.devicesScanning || store.panels.katapult.devicesScanning}
            devicesScanSettled={store.panels.klipper.devicesScanSettled && store.panels.katapult.devicesScanSettled}
            devicesScanError={store.panels.klipper.devicesScanError || store.panels.katapult.devicesScanError}
            onDeviceChange={handleDeviceChange}
            onSelectDeviceless={handleSelectDeviceless}
            onDeleteProfile={handleDeleteProfile}
            firmwareStatus={store.firmwareStatus[store.target]}
            onFirmwareUpdate={(board) => void handleFirmwareUpdate(board)}
            error={deviceError}
            onScan={() => {
              // Manual rescan link (round-2 nit): devicesScanSettled
              // deliberately stays true through a refresh, so the effect's
              // invalidation arm cannot fire here — zero the signature
              // instead and the next settle re-runs the version check even
              // when the candidate set lands unchanged.
              firmwareFetchSigRef.current = '';
              TARGETS.forEach((target) => void job.scanDevices(target, true));
            }}
            engine={engine}
          />
        );
      case 1:
        return (
          <StepTarget
            target={store.target}
            panels={store.panels}
            onSelect={(next) => store.setTarget(next)}
          />
        );
      case 2:
        return (
          <StepParams
            target={store.target}
            panel={panel}
            device={store.device}
            deviceProfileName={store.profileName ?? ''}
            profileName={paramsProfileName}
            nameAlert={profileNameAlert}
            previewPending={previewPending}
            onProfileNameChange={(name) => {
              store.setProfileNameDraft(name);
              // Typing ANY value disarms the alert (Cliff): the field
              // reverts to its default color while the flag is set; a
              // later Next re-evaluates the real name anyway.
              if (name.trim()) {
                setProfileNameAlert(false);
              }
            }}
            onFieldChange={handleFieldChange}
            onFieldBlur={handleFieldBlur}
            onEditDevice={() => setStep(0)}
            onClearProfile={() => void handleClearProfile()}
            clearingProfile={clearingProfile}
            onMethodChange={handleMethodChange}
            error={paramsError}
            engine={engine}
          />
        );
      case 3:
        return (
          <StepSummary
            target={store.target}
            device={store.device}
            deviceProfileName={store.profileName ?? ''}
            panel={panel}
            profileName={store.profileName}
            selectedDevicelessName={store.selectedDevicelessName}
            onEditParams={() => setStep(2)}
            onStart={(kind) => void handleStart(kind)}
            busy={startBusy || anyPanelBusy}
            startError={startError}
            firmwareStatus={store.firmwareStatus[store.target]}
            onRefreshFirmware={handleFirmwareRefresh}
            engine={engine}
          />
        );
      default:
        return (
          <StepProgress
            panel={panel}
            jobStatus={store.jobStatus}
            liveTail={store.liveTail}
            finalLog={store.finalLog}
            kind={store.job?.kind ?? store.jobStatus?.kind ?? null}
            target={store.target}
            onDone={onClose}
            onBack={() => setStep(3)}
            onCancel={async () => {
              await job.cancel();
            }}
          />
        );
    }
  })() : (
    <div className="flex items-center justify-center gap-3 py-10">
      <span className="h-6 w-6 animate-spin rounded-full border-2 border-[var(--color-accent)] border-t-transparent" aria-hidden />
      <span className="text-xs text-[var(--color-text-secondary)]">Checking devices and firmware versions…</span>
    </div>
  );

  const footerLeft = (() => {
    if (store.stepIndex === 0) {
      return (
        <button
          type="button"
          onClick={onClose}
          className="rounded-md bg-[var(--color-bg-tertiary)] px-4 py-2 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-bg-primary)]"
        >
          Cancel
        </button>
      );
    }
    if (store.stepIndex === 4) {
      return null; // StepProgress renders its own action footer.
    }
    const backTarget = store.stepIndex === 1
      ? 0
      : store.stepIndex === 2
        ? (steps[1]?.skipped ? 0 : 1)
        : (steps[2]?.skipped ? 1 : 2);
    return (
      <button
        type="button"
        onClick={() => setStep(backTarget)}
        className="rounded-md bg-[var(--color-bg-tertiary)] px-4 py-2 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-bg-primary)]"
      >
        Back
      </button>
    );
  })();

  const footerRight = (() => {
    if (store.stepIndex === 0) {
      return (
        <button
          type="button"
          onClick={() => void handleDeviceNext()}
          className="rounded-md bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-on-accent)] transition-colors hover:bg-[var(--color-accent-hover)] disabled:opacity-50"
        >
          Next
        </button>
      );
    }
    if (store.stepIndex === 1) {
      return (
        <button
          type="button"
          onClick={() => void handleTargetNext()}
          className="rounded-md bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-on-accent)] transition-colors hover:bg-[var(--color-accent-hover)]"
        >
          Next
        </button>
      );
    }
    if (store.stepIndex === 2) {
      return (
        <button
          type="button"
          onClick={() => void handleParamsNext()}
          className="rounded-md bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-on-accent)] transition-colors hover:bg-[var(--color-accent-hover)]"
        >
          Next
        </button>
      );
    }
    return null;
  })();

  return (
    <>
    <Modal
      motion={motion}
      onClose={onClose}
      label="Flash"
      panelClassName="flex max-h-[92vh] w-[880px] max-w-[96vw] flex-col overflow-hidden rounded-2xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] shadow-2xl"
    >
      <DialogHeader
        onClose={onClose}
        className="flex items-start justify-between border-b border-[var(--color-bg-tertiary)] px-5 py-4"
        closeClassName="rounded p-1 text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)]"
        leading={(
          <div className="min-w-0">
            <h2 className="text-base font-semibold text-[var(--color-text-primary)]">{STEP_TITLES[store.stepIndex] || 'Flash'}</h2>
            <div className="mt-2">
              <StepRoadmap
                steps={steps}
                current={store.stepIndex}
                failed={jobFailed}
                succeeded={jobSucceeded}
                maxVisited={store.maxVisited}
                onJump={setStep}
              />
            </div>
          </div>
        )}
      />

      <div className="min-h-0 flex-1 overflow-y-auto px-5 py-4">{stepBody}</div>

      {(footerLeft || footerRight) && (
        <div className="flex items-center justify-between gap-3 border-t border-[var(--color-bg-tertiary)] px-5 py-3">
          <div className="min-w-0 flex-1">
            <p className={`truncate text-xs ${
              panel.messageTone === 'error'
                ? 'text-[var(--color-danger-text)]'
                : panel.messageTone === 'success'
                  ? 'text-[var(--color-success-text)]'
                  : 'text-[var(--color-text-secondary)]'
            }`}>
              {store.stepIndex === 4 ? '' : panel.message}
            </p>
          </div>
          {footerLeft}
          {footerRight}
        </div>
      )}
    </Modal>

    {rekeyConflict && (
      <Modal
        motion={motion}
        onClose={handleRekeyCancel}
        label="Device conflict"
        panelClassName="w-[460px] max-w-[92vw] rounded-2xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] p-5 shadow-2xl"
      >
        <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">
          This device already has a profile
        </h3>
        <p className="mt-2 text-xs leading-relaxed text-[var(--color-text-secondary)]">
          <span className="font-mono text-[var(--color-text-primary)]">{store.device.trim()}</span> is
          already saved as{' '}
          <span className="font-mono text-[var(--color-text-primary)]">{rekeyConflict.name}</span>.
          Keeping the config you selected here moves it onto this device and deletes{' '}
          <span className="font-mono text-[var(--color-text-primary)]">{rekeyConflict.name}</span> —
          one device maps to one profile.
        </p>
        {rekeyError && (
          <p className="mt-2 text-xs text-[var(--color-danger-text)]">{rekeyError}</p>
        )}
        <div className="mt-4 flex items-center justify-end gap-2">
          <button
            type="button"
            onClick={handleRekeyCancel}
            className="rounded-md bg-[var(--color-bg-tertiary)] px-4 py-2 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-bg-primary)]"
          >
            Cancel
          </button>
          <button
            type="button"
            onClick={() => void handleRekeyKeep()}
            className="rounded-md bg-[var(--color-danger)] px-4 py-2 text-xs font-semibold text-white transition-opacity hover:opacity-90"
          >
            Keep this config, delete {rekeyConflict.name}
          </button>
        </div>
      </Modal>
    )}
    </>
  );
}