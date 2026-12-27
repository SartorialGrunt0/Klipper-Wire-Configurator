/**
 * useFlashPanelApi — the flash-panel API machinery extracted VERBATIM from
 * FlashWizardDialog (LF-F8b move-only extraction, plan LF-F8 part B). Owns
 * the per-target panel load/preview/save plumbing, profile
 * save/apply/clear, checkout-path application, field-help caching, job
 * start (persist-before-run), and the mount/profiles/timer effects — same
 * effect order, refs, guards, and dependency arrays as before the move.
 * Step navigation is NOT here: setStep is passed in from the dialog, which
 * keeps nav state, the step handlers, and all UI wiring.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import * as api from '../services/api';
import type { FlashTargetKey, NativeFlashProfile, NativeFlashProfileSummary, NativeFlashState } from '../services/api';
import type { JobStartOutcome } from './useFlashJob';
import {
  buildPanelAssignments,
  carryForwardPrintGuard,
  flashMethodRecord,
  inferFlashMethodForDevice,
  normalizeProfileAssignments,
  PreviewEpoch,
  resolveMethodDefaultDevice,
} from '../utils/flashPanel';
import {
  buildWizardProfilePayload,
  findProfileForDevice,
  planProfileSave,
} from '../utils/flashWizard';
import {
  useWizardStore,
  wizardLoadedPanel,
  wizardMergePreviewPanel,
  type WizardPanelState,
} from '../stores/wizardStore';
import { errorMessage } from '../utils/errorMessage';

export const TARGETS: FlashTargetKey[] = ['klipper', 'katapult'];
const PREVIEW_DEBOUNCE_MS = 180;

/** Per-session lazy help cache (same pattern as the old dialog). */
const fieldHelpCache = new Map<string, string>();

export type FlashJobApi = ReturnType<typeof import('./useFlashJob').useFlashJob>;

interface UseFlashPanelApiArgs {
  job: FlashJobApi;
  /** Dialog-owned step navigation (LF-F8b: nav logic stays in the dialog). */
  setStep: (index: number) => void;
}

export function useFlashPanelApi({ job, setStep }: UseFlashPanelApiArgs) {
  const store = useWizardStore();
  const panelsRef = useRef(store.panels);
  const previewTimeoutsRef = useRef<Partial<Record<FlashTargetKey, number>>>({});
  const previewRequestIdsRef = useRef<Record<FlashTargetKey, number>>({ klipper: 0, katapult: 0 });
  const previewEpochsRef = useRef<Record<FlashTargetKey, PreviewEpoch>>({
    klipper: new PreviewEpoch(),
    katapult: new PreviewEpoch(),
  });
  const [paramsError, setParamsError] = useState<string | null>(null);
  const [startBusy, setStartBusy] = useState(false);
  const [clearingProfile, setClearingProfile] = useState(false);

  useEffect(() => {
    panelsRef.current = store.panels;
  }, [store.panels]);

  const updatePanel = store.updatePanel;

  function beginTargetMutation(target: FlashTargetKey) {
    const timeoutId = previewTimeoutsRef.current[target];
    if (timeoutId !== undefined) {
      window.clearTimeout(timeoutId);
      delete previewTimeoutsRef.current[target];
    }
    previewEpochsRef.current[target].beginMutation();
  }

  const loadState = useCallback(async (target: FlashTargetKey, overridePath?: string) => {
    const requestedPath = overridePath?.trim();
    // A slow GET may land AFTER the user applied a profile or edited a
    // field (the Pi-class hosts take seconds). Its response describes the
    // bare .config, so if any panel mutation started while this fetch was
    // in flight, the response must be dropped, not merged — otherwise the
    // freshly applied profile silently reverts to disk state.
    const capturedEpoch = previewEpochsRef.current[target].current;
    updatePanel(target, (panel) => ({
      ...panel,
      status: 'loading',
      message: `Loading ${target === 'klipper' ? 'Klipper' : 'Katapult'} build configuration...`,
      messageTone: 'info',
      checkoutPath: requestedPath ?? panel.checkoutPath,
    }));
    try {
      const result = await api.getNativeFlashState(target, requestedPath || undefined);
      updatePanel(target, (panel) => {
        if (previewEpochsRef.current[target].isStale(capturedEpoch)) {
          return panel;
        }
        if (!result.available) {
          return wizardLoadedPanel(panel, result, {
            message: result.error || `${result.display_name} is not available on this SBC.`,
            messageTone: 'error',
          });
        }
        const message = result.config_exists
          ? `Loaded active ${result.display_name} build config from ${result.config_path}`
          : `No existing .config was found. Defaults from ${result.checkout_path} are ready to edit.`;
        return wizardLoadedPanel(panel, result, { message, messageTone: 'info' });
      });
    } catch (error) {
      updatePanel(target, (panel) => {
        if (previewEpochsRef.current[target].isStale(capturedEpoch)) {
          return panel;
        }
        return {
          ...panel,
          status: 'idle',
          loaded: true,
          message: errorMessage(error, 'Failed to load the flash target configuration.'),
          messageTone: 'error',
        };
      });
    }
  }, [updatePanel]);

  const previewNow = useCallback(async (target: FlashTargetKey) => {
    const panel = panelsRef.current[target];
    const requestId = previewRequestIdsRef.current[target] + 1;
    previewRequestIdsRef.current[target] = requestId;
    const capturedEpoch = previewEpochsRef.current[target].current;
    updatePanel(target, (current) => ({ ...current, status: 'previewing' }));
    try {
      const result = await api.previewNativeFlashConfig(
        target,
        buildPanelAssignments(panel.assignmentValues, panel.knownFields, panel.stickyAssignments),
        panel.checkoutPath.trim() || undefined,
      );
      const live = useWizardStore.getState();
      if (
        previewRequestIdsRef.current[target] !== requestId ||
        previewEpochsRef.current[target].isStale(capturedEpoch)
      ) {
        return;
      }
      live.updatePanel(target, (current) => wizardMergePreviewPanel(current, result));
    } catch (error) {
      if (
        previewRequestIdsRef.current[target] !== requestId ||
        previewEpochsRef.current[target].isStale(capturedEpoch)
      ) {
        return;
      }
      updatePanel(target, (current) => ({
        ...current,
        status: 'idle',
        message: errorMessage(error, 'Failed to refresh the menuconfig preview.'),
        messageTone: 'error',
      }));
    }
  }, [updatePanel]);

  const schedulePreview = useCallback((target: FlashTargetKey) => {
    const timeoutId = previewTimeoutsRef.current[target];
    if (timeoutId !== undefined) {
      window.clearTimeout(timeoutId);
    }
    previewTimeoutsRef.current[target] = window.setTimeout(() => {
      delete previewTimeoutsRef.current[target];
      void previewNow(target);
    }, PREVIEW_DEBOUNCE_MS);
  }, [previewNow]);

  const persistConfig = useCallback(async (target: FlashTargetKey, showSuccessMessage = false): Promise<boolean> => {
    beginTargetMutation(target);
    const panel = panelsRef.current[target];
    if (!panel.flashState?.available) {
      updatePanel(target, (current) => ({
        ...current,
        message: `${target === 'klipper' ? 'Klipper' : 'Katapult'} is not available on this SBC.`,
        messageTone: 'error',
      }));
      return false;
    }
    updatePanel(target, (current) => ({
      ...current,
      status: 'saving',
      message: `Saving ${current.flashState?.display_name || 'flash target'} build configuration...`,
      messageTone: 'info',
    }));
    try {
      const result = await api.updateNativeFlashConfig(
        target,
        buildPanelAssignments(panel.assignmentValues, panel.knownFields, panel.stickyAssignments),
        panel.checkoutPath.trim() || undefined,
      );
      updatePanel(target, (current) => {
        if (!result.available) {
          return wizardLoadedPanel(current, result, {
            message: result.error || `${result.display_name} is not available on this SBC.`,
            messageTone: 'error',
            keepCommandResult: true,
          });
        }
        return wizardLoadedPanel(current, result, {
          message: result.error
            ? result.error
            : showSuccessMessage
              ? `Saved ${result.display_name} build configuration to ${result.config_path}`
              : current.message,
          messageTone: result.error ? 'error' : showSuccessMessage ? 'success' : current.messageTone,
          keepCommandResult: true,
        });
      });
      return result.available && !result.error;
    } catch (error) {
      updatePanel(target, (current) => ({
        ...current,
        status: 'idle',
        message: errorMessage(error, 'Failed to save the build configuration.'),
        messageTone: 'error',
      }));
      return false;
    }
  }, [updatePanel]);

  const applyCheckoutPath = useCallback(async (target: FlashTargetKey, path: string): Promise<string | null> => {
    TARGETS.forEach(beginTargetMutation);
    const requestedPaths: Record<FlashTargetKey, string> = {
      // The settings panel PUT BOTH targets (mirrored) — keep that law:
      // an unset katapult path must not silently inherit the old value.
      klipper: target === 'klipper' ? path : panelsRef.current.klipper.checkoutPath.trim(),
      katapult: target === 'katapult' ? path : panelsRef.current.katapult.checkoutPath.trim(),
    };
    let firstError: string | null = null;
    await Promise.all(TARGETS.map((eachTarget) =>
      api.setNativeFlashCheckoutPath(eachTarget, requestedPaths[eachTarget] || null)
        .then((res) => {
          if (!res.ok && res.error) {
            firstError = firstError || res.error || 'Checkout path rejected.';
            updatePanel(eachTarget, (current) => ({ ...current, message: res.error || current.message, messageTone: 'error' }));
          } else {
            updatePanel(eachTarget, (current) => ({
              ...current,
              checkoutPath: (res.checkout_path ?? requestedPaths[eachTarget]) || '',
            }));
          }
        })
        .catch(() => undefined)));
    await Promise.all(TARGETS.map((eachTarget) => loadState(eachTarget)));
    void Promise.all(TARGETS.map((eachTarget) => job.scanDevices(eachTarget, true)));
    return firstError;
  }, [loadState, updatePanel, job]);

  const autoSaveProfile = useCallback(async (target: FlashTargetKey): Promise<{ name: string } | { error: string }> => {
    const state = useWizardStore.getState();
    const panel = state.panels[target];
    const device = state.device.trim();
    let existing: api.NativeFlashProfileSummary[];
    try {
      existing = await api.listNativeFlashProfiles(target);
    } catch (error) {
      return { error: errorMessage(error, 'Failed to read saved profiles.') };
    }
    // W2 save-path fork: device saves re-dedupe by device and delete the
    // old name on rename (D3); device-less saves overwrite BY NAME (never
    // a " (2)"). planProfileSave encodes both laws + the re-key rule.
    const plan = planProfileSave({
      existing,
      device,
      selectedDevicelessName: state.selectedDevicelessName,
      draftName: state.profileNameDraft,
      baseName: (device || 'flash').trim(),
    });
    // A-1 (round-2 review): a device-less save whose name a DEVICE-keyed
    // profile owns is REFUSED — overwriting it would blank the board's
    // flash_device (D3). Nothing is written or deleted; the error surfaces
    // on Params (the only step that can render it, and the only caller).
    if (plan.blockedByDevice) {
      return {
        error: `A profile named "${plan.name}" already owns ${plan.blockedByDevice.flash_device.trim()} — pick a different name for this device-less config.`,
      };
    }
    // F3 (round-2 unified): the name is held by ANOTHER device-less
    // profile — a rename onto it (or an unselected typed collision) used
    // to clobber that profile and delete this one. Refused; nothing
    // written or deleted.
    if (plan.blockedByName) {
      return {
        error: `A profile named "${plan.name}" already exists — pick a different name (or open "${plan.blockedByName.name}" from the Device step to edit it).`,
      };
    }
    // Round-2 B-2: the SELECTED device-less row may have been saved onto
    // a device in another tab (fresh row carries flash_device). A
    // device-less save from this stale state would strip that binding
    // and delete the re-keyed file — refuse; reopening the wizard shows
    // the truth.
    if (!device && state.selectedDevicelessName) {
      const selectedRow = existing.find((profile) => profile.name === state.selectedDevicelessName);
      if (selectedRow && selectedRow.flash_device.trim() !== '') {
        return {
          error: `"${selectedRow.name}" is now saved onto ${selectedRow.flash_device.trim()} — close and reopen the wizard before editing it.`,
        };
      }
    }
    // Round-2 A-6: the blank-until-named gate judged the STORE's cached
    // list; this plan reads the fresh one. If the matched profile died in
    // between, the name would fall through to the raw device string —
    // refuse exactly like the gate instead of saving under it.
    if (plan.mode === 'device' && plan.matchedName === null && !state.profileNameDraft) {
      return {
        error: 'The profile this board matched no longer exists — name this config in the Profile field.',
      };
    }
    // The alias sunset (Cliff, 2026-12-17): the board's label IS its
    // saved profile's name — the profile list is the only identity
    // store, so there is nothing else to sync here. (The old
    // syncBoardAlias PUT is what let a deleted profile's name survive
    // in a parallel alias map and resurrect on the next save.)
    const name = plan.name;
    const payload = buildWizardProfilePayload({
      name,
      target,
      checkoutPath: panel.checkoutPath.trim(),
      flashDevice: device,
      flashMethod: panel.flashMethod || panel.flashState?.default_flash_method || '',
      assignmentValues: panel.assignmentValues,
      knownFields: panel.knownFields,
      stickyAssignments: panel.stickyAssignments,
    });
    try {
      await api.saveNativeFlashProfile(target, {
        name: payload.name,
        checkoutPath: payload.checkout_path || undefined,
        flashDevice: payload.flash_device || undefined,
        flashMethod: payload.flash_method || undefined,
        assignments: payload.assignments,
        overwrite: plan.overwrite,
      });
      // Rename law: a device gets ONE profile (D3), a device-less profile
      // is keyed by NAME — when the saved name moved off the old one, the
      // OLD-named file goes too. Best-effort: a failed delete only leaves
      // a stale extra (device matching lists by modified-desc, so the
      // fresh copy wins).
      if (plan.deleteName) {
        await api.deleteNativeFlashProfile(target, plan.deleteName).catch(() => undefined);
      }
      state.setProfileName(name);
      // A-2 (round-2 review): a re-key save makes the profile device-KEYED
      // — the device-less selection is stale. Drop it here, or the next
      // Device-Next would treat the edited profile as its OWN conflict
      // and [Keep] would delete the config in hand.
      if (plan.clearsSelection) {
        state.clearDevicelessSelection();
      } else if (plan.mode === 'deviceless') {
        // Device-less identity is NAME (Cliff, trident dogfood): the save
        // made this config exactly the profile it just wrote, so the
        // selection FOLLOWS the resolved name (a rename included). Without
        // this the name-only identity has no slot the labels can read —
        // setProfilesForTarget below re-derives profileName from DEVICE
        // matching (null here), which rendered Review as "Not saved yet"
        // for a save that had already hit disk.
        state.selectDevicelessProfile(name);
      }
      // The fresh summary replaces BOTH name slots so the device can
      // never match a stale old-named entry.
      state.setProfilesForTarget([
        ...existing.filter((profile) => profile.name !== name && profile.name !== plan.deleteName),
        {
          name,
          target,
          checkout_path: payload.checkout_path,
          flash_device: device,
          flash_method: payload.flash_method,
          assignment_count: payload.assignments.length,
          created: Math.floor(Date.now() / 1000),
          modified: Math.floor(Date.now() / 1000),
        },
      ]);
      return { name };
    } catch (error) {
      if (error instanceof api.ApiError && error.status === 409) {
        // Name raced (another tab saved). Round-2 B-3: do NOT blind
        // overwrite — that skips the rename leg's delete and can write
        // over a profile the current laws would refuse to touch. Re-read
        // and RE-PLAN; a blocked re-plan writes nothing.
        try {
          const refreshed = await api.listNativeFlashProfiles(target);
          const replan = planProfileSave({
            existing: refreshed,
            device,
            selectedDevicelessName: state.selectedDevicelessName,
            draftName: state.profileNameDraft,
            baseName: (device || 'flash').trim(),
          });
          if (replan.blockedByDevice) {
            return {
              error: `A profile named "${replan.name}" already owns ${replan.blockedByDevice.flash_device.trim()} — pick a different name.`,
            };
          }
          if (replan.blockedByName) {
            return {
              error: `A profile named "${replan.name}" already exists (saved in another tab) — pick a different name.`,
            };
          }
          await api.saveNativeFlashProfile(target, {
            name: payload.name,
            checkoutPath: payload.checkout_path || undefined,
            flashDevice: payload.flash_device || undefined,
            flashMethod: payload.flash_method || undefined,
            assignments: payload.assignments,
            overwrite: replan.overwrite,
          });
          // The re-plan's rename leg runs here too (the pre-race
          // deleteName may no longer exist; the fresh one is authoritative).
          if (replan.deleteName) {
            await api.deleteNativeFlashProfile(target, replan.deleteName).catch(() => undefined);
          }
          state.setProfileName(name);
          // A-2: the re-key succeeded on the retry path too — the
          // device-less selection is stale (same law as the main path).
          if (plan.clearsSelection) {
            state.clearDevicelessSelection();
          } else if (plan.mode === 'deviceless') {
            // Name identity follows the saved name (same law as the
            // main path) — the retry must not leave the Review row
            // "Not saved yet" on a profile this call just wrote.
            state.selectDevicelessProfile(name);
          }
          return { name };
        } catch (retryError) {
          return { error: errorMessage(retryError, 'Failed to store the flash profile.') };
        }
      }
      return { error: errorMessage(error, 'Failed to store the flash profile.') };
    }
  }, []);

  // CLEAR-PROFILE (Cliff, 2026-12-15): the trash button beside the params
  // name blanks the profile and puts every field back to the checkout's
  // own state. The DELETE goes first and aborts the whole clear on
  // failure — a surviving profile would auto-load on the next open
  // (device-keyed branch) or be resurrected by the next name-keyed save
  // (device-less branch — the selection drop below IS that branch's
  // delete), so a half-clear is worse than none.
  const handleClearProfile = useCallback(async () => {
    const state = useWizardStore.getState();
    const target = state.target;
    const device = state.device.trim();
    setClearingProfile(true);
    // A clear IS a panel mutation: a slow mount GET or in-flight preview
    // must not land afterwards and re-apply the profile's values.
    beginTargetMutation(target);
    try {
      const existing = await api.listNativeFlashProfiles(target);
      const matched = findProfileForDevice(existing, device);
      if (matched) {
        await api.deleteNativeFlashProfile(target, matched.name);
      }
      // B-5 (round-2 review): a device-less selection can never match by
      // device (findProfileForDevice excludes empty flash_device), so
      // "clear" would be a silent half-clear — the selection survived and
      // the next save resurrected the config by name. Drop the selection;
      // the card list's TrashIcon owns deleting the file itself.
      if (state.selectedDevicelessName) {
        state.clearDevicelessSelection();
      }
      // The cached list loses the deleted entry, which re-derives
      // profileName to null (nothing matches any more).
      state.setProfilesForTarget(existing.filter((profile) => profile.name !== matched?.name));
      // Blank the name: the field renders blank with the placeholder,
      // and under the blank-until-named law Params Next BLOCKS on the
      // blank — the user defines the new name before anything saves.
      // (resolveProfileSaveName still resolves PAST a blank draft, but
      // the gate is what stands between a blank and a silent name.)
      state.setProfileNameDraft('');
      // Fields back to the checkout: loadState's wizardLoadedPanel resets
      // sticky assignments, field values, and isDirty in one pass.
      await loadState(target);
    } catch (error) {
      setParamsError(errorMessage(error, 'Failed to clear the saved profile.'));
    } finally {
      setClearingProfile(false);
    }
  }, [loadState]);

  const applyProfileToPanel = useCallback(async (target: FlashTargetKey, name: string): Promise<NativeFlashProfile | { error: string }> => {
    // Applying a profile IS a panel mutation: anything already in flight for
    // this target (the mount-time GET especially) must not land afterwards
    // and overwrite the profile's fields with bare .config state.
    beginTargetMutation(target);
    let loadedProfile: NativeFlashProfile;
    try {
      loadedProfile = await api.loadNativeFlashProfile(target, name);
    } catch (error) {
      return { error: errorMessage(error, 'Failed to load the saved flash profile.') };
    }
    const requestedPath = loadedProfile.checkout_path.trim();
    const normalizedAssignments = normalizeProfileAssignments(loadedProfile.assignments);
    try {
      const baseState = await api.getNativeFlashState(target, requestedPath || undefined);
      if (!baseState.available) {
        return { error: baseState.error || `${baseState.display_name} is not available on this SBC.` };
      }
      let resultState: NativeFlashState = baseState;
      if (normalizedAssignments.length > 0) {
        resultState = await api.previewNativeFlashConfig(target, normalizedAssignments, requestedPath || undefined);
      }
      const state = useWizardStore.getState();
      state.setProfileName(loadedProfile.name);
      state.updatePanel(target, (current) => {
        const inferredMethod = inferFlashMethodForDevice(loadedProfile.flash_device, resultState);
        const seeded: WizardPanelState = {
          ...current,
          status: 'idle',
          checkoutPath: requestedPath || current.checkoutPath,
          flashMethod: inferredMethod || loadedProfile.flash_method || current.flashMethod,
          flashDevice: loadedProfile.flash_device || current.flashDevice,
          stickyAssignments: normalizedAssignments,
        };
        const loaded = wizardLoadedPanel(seeded, resultState, {
          message: resultState.error || `Loaded flash profile "${loadedProfile.name}"`,
          messageTone: resultState.error ? 'error' : 'info',
        });
        const preferredMethod = inferredMethod
          || (loadedProfile.flash_method && flashMethodRecord(resultState, loadedProfile.flash_method)
            ? loadedProfile.flash_method
            : loaded.flashMethod);
        const preferredDevice = loadedProfile.flash_device
          || resolveMethodDefaultDevice(resultState, preferredMethod)
          || state.device;
        return {
          ...loaded,
          flashMethod: preferredMethod,
          flashDevice: preferredDevice || loaded.flashDevice,
          stickyAssignments: normalizedAssignments,
          // Profile-loaded fields are DIRTY BY DEFINITION — the
          // persist-before-run law then PUTs them at run time.
          isDirty: true,
          flashState: carryForwardPrintGuard(loaded.flashState, resultState),
        };
      });
      return loadedProfile;
    } catch (error) {
      return { error: errorMessage(error, 'Failed to apply the saved flash profile.') };
    }
  }, []);

  const loadFieldHelp = useCallback(async (target: FlashTargetKey, fieldId: string): Promise<string> => {
    const cacheKey = `${target}:${fieldId}`;
    const cached = fieldHelpCache.get(cacheKey);
    if (cached !== undefined) {
      return cached;
    }
    try {
      const result = await api.getNativeFlashFieldHelp(target, fieldId, panelsRef.current[target]?.checkoutPath.trim() || undefined);
      if (result.help) {
        fieldHelpCache.set(cacheKey, result.help);
      }
      return result.help;
    } catch {
      return '';
    }
  }, []);

  const runJob = useCallback(async (target: FlashTargetKey, kind: 'build' | 'flash'): Promise<JobStartOutcome> => {
    const state = useWizardStore.getState();
    const panel = state.panels[target];
    const method = panel.flashMethod || panel.flashState?.default_flash_method || '';
    const methodState = flashMethodRecord(panel.flashState, method);
    if (kind === 'flash') {
      if (!panel.flashState?.flash_supported) {
        return { started: false, error: panel.flashState?.flash_reason || 'Flashing is not supported for the current target.' };
      }
      if (!methodState) {
        return { started: false, error: 'Select a supported flash method before flashing.' };
      }
      if (methodState.device_required && !state.device.trim()) {
        return { started: false, error: 'This method needs a flash device — go back to step 1.' };
      }
    }
    // PERSIST-BEFORE-RUN LAW: always PUT /config first — the job reads
    // the on-disk .config, never the profile JSON.
    setStartBusy(true);
    try {
      const saved = await persistConfig(target, false);
      if (!saved) {
        return { started: false, error: panelsRef.current[target].message || 'Failed to save the build configuration.' };
      }
      const params = {
        checkoutPath: panelsRef.current[target].checkoutPath.trim(),
        flashDevice: state.device.trim(),
        flashMethod: method,
      };
      const outcome = kind === 'build'
        ? await job.startBuild(target, params)
        : await job.startFlash(target, params);
      if (outcome.started) {
        setStep(4);
      }
      return outcome;
    } finally {
      setStartBusy(false);
    }
  }, [persistConfig, job]);

  // ---- mount: load both targets, scan, profiles, reattach ----
  const didMountRef = useRef(false);
  useEffect(() => {
    if (didMountRef.current) {
      return;
    }
    didMountRef.current = true;
    // The store is module-level (it must outlive StepProgress unmounts —
    // D6), so an OPENED dialog re-seeds navigation on mount instead of
    // on close: closing mid-exit-animation must not blank the dying
    // panel (PR #50 A3 content-retention law).
    // C-seeded open (Cliff, PR #59 dogfood): blank the WIZARD, keep the
    // hardware FACTS — boot-probe (or previous-open) verdicts and scanned
    // candidates carry across, so the body paints once, populated, while
    // the chain below refreshes them in place.
    useWizardStore.getState().resetWizard(true);
    TARGETS.forEach((target) => {
      void loadState(target).then(() => {
        void job.scanDevices(target);
      });
    });
    void api.listNativeFlashProfiles('klipper').then((profiles) => {
      useWizardStore.getState().setProfilesForTarget(profiles);
    }).catch(() => undefined);
    // Reattach: a job already running for either target (page reload,
    // second tab) jumps straight to Progress — never a dead-end 409.
    void (async () => {
      for (const target of TARGETS) {
        if (await job.reattach(target)) {
          useWizardStore.getState().setTarget(target);
          useWizardStore.getState().setStep(4);
          return;
        }
      }
    })();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Profiles follow the chosen target (device-keyed matching is per-target
  // because profiles are stored per target).
  const profilesForTargetKey = `${store.target}:${store.profilesForTarget.length}`;
  useEffect(() => {
    void api.listNativeFlashProfiles(store.target).then((profiles) => {
      useWizardStore.getState().setProfilesForTarget(profiles);
    }).catch(() => undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profilesForTargetKey, store.target]);

  useEffect(() => () => {
    TARGETS.forEach((target) => {
      const timeoutId = previewTimeoutsRef.current[target];
      if (timeoutId !== undefined) {
        window.clearTimeout(timeoutId);
      }
    });
  }, []);

  return {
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
  };
}
