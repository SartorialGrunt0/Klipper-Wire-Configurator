/**
 * Guided flash wizard store.
 *
 * Owns the wizard's navigation + device identity + the D6 command-log
 * slice. The per-target flash ENGINE state (fields, assignments,
 * preview status…) keeps the exact FlashPanelState shape FirmwareDialog
 * used — the wizard is a re-arrangement, not a new engine, so the pure
 * panel helpers here are ports, not forks (flashPanel.ts laws apply).
 *
 * D6 RETENTION LAW: the command log lives HERE, not in StepProgress.
 * liveTail is written by the job poll every tick, finalLog by the
 * finalize; both are cleared ONLY by a new job start (beginJob). Step
 * navigation and dialog-local unmounts must not be able to eat it.
 */
import { create } from 'zustand';
import { getFirmwareStatus } from '../services/api';
import type {
  FlashTargetKey,
  FirmwareStatusPayload,
  NativeFlashCommandResult,
  NativeFlashField,
  NativeFlashJobStatus,
  NativeFlashProfileAssignment,
  NativeFlashProfileSummary,
  NativeFlashState,
} from '../services/api';
import {
  carryForwardPrintGuard,
  cloneField,
  cloneFields,
  fieldAssignments,
  fieldRecord,
  resolveFlashDevice,
  resolveFlashMethod,
} from '../utils/flashPanel';
import {
  findProfileForDevice,
  normalizeDeviceKey,
} from '../utils/flashWizard';

export type DialogStatus = 'idle' | 'loading' | 'previewing' | 'saving' | 'building' | 'flashing';
export type MessageTone = 'info' | 'success' | 'error';

/** Same shape as FirmwareDialog's FlashPanelState (ported — engine reuse). */
export interface WizardPanelState {
  status: DialogStatus;
  message: string;
  messageTone: MessageTone;
  loaded: boolean;
  checkoutPath: string;
  flashDevice: string;
  flashMethod: string;
  stickyAssignments: NativeFlashProfileAssignment[];
  flashState: NativeFlashState | null;
  fields: NativeFlashField[];
  knownFields: Record<string, NativeFlashField>;
  assignmentValues: Record<string, string>;
  isDirty: boolean;
  commandResult: NativeFlashCommandResult | null;
  activeJobId: string | null;
  liveLog: string | null;
  scannedDeviceCandidates: import('../services/api').NativeFlashDeviceCandidate[];
  devicesScanning: boolean;
  /** Last device-scan failure for this panel (F7): set on a settled
   *  error (HTTP failure OR client timeout), cleared on start and on
   *  success. The Device step surfaces it instead of silently holding
   *  profiles back or claiming "No devices detected yet." */
  devicesScanError: string | null;
  /** Has a device scan SETTLED (success OR error) against this panel's
   *  fresh post-reset state? The Device step holds the saved-profile
   *  sections back until every target reports settled — "scanning"
   *  alone misses the window where profiles are already loaded but the
   *  scan (chained behind loadState) has not STARTED yet. Lives in the
   *  panel so resetWizard/createEmptyWizardPanel clear it for free. */
  devicesScanSettled: boolean;
}

export function createEmptyWizardPanel(target: FlashTargetKey): WizardPanelState {
  const displayName = target === 'klipper' ? 'Klipper' : 'Katapult';
  return {
    status: 'idle',
    message: `Load the active ${displayName} build configuration from this SBC.`,
    messageTone: 'info',
    loaded: false,
    checkoutPath: '',
    flashDevice: '',
    flashMethod: '',
    stickyAssignments: [],
    flashState: null,
    fields: [],
    knownFields: {},
    assignmentValues: {},
    isDirty: false,
    commandResult: null,
    activeJobId: null,
    liveLog: null,
    scannedDeviceCandidates: [],
    devicesScanning: false,
    devicesScanError: null,
    devicesScanSettled: false,
  };
}

/** createLoadedPanel port — same law: B-L1 print-guard carry-forward,
 *  method/device resolution via flashPanel resolvers. */
export function wizardLoadedPanel(
  previous: WizardPanelState,
  result: NativeFlashState,
  options: { message: string; messageTone: MessageTone; keepCommandResult?: boolean },
): WizardPanelState {
  const fields = cloneFields(result.fields);
  const flashMethod = resolveFlashMethod(previous, result, true);
  return {
    ...previous,
    status: 'idle',
    message: options.message,
    messageTone: options.messageTone,
    loaded: true,
    checkoutPath: result.checkout_path || previous.checkoutPath,
    flashMethod,
    flashDevice: resolveFlashDevice(previous, result, flashMethod, true),
    stickyAssignments: [],
    flashState: carryForwardPrintGuard(previous.flashState, result),
    fields,
    knownFields: fieldRecord(fields),
    assignmentValues: fieldAssignments(fields),
    isDirty: false,
    commandResult: options.keepCommandResult ? previous.commandResult : null,
  };
}

/** mergePreviewPanel port. */
export function wizardMergePreviewPanel(previous: WizardPanelState, result: NativeFlashState): WizardPanelState {
  if (!result.available) {
    return {
      ...previous,
      status: 'idle',
      loaded: true,
      flashState: carryForwardPrintGuard(previous.flashState, result),
      checkoutPath: result.checkout_path || previous.checkoutPath,
      message: result.error || `${result.display_name} is not available on this SBC.`,
      messageTone: 'error',
    };
  }
  const fields = cloneFields(result.fields);
  const nextKnownFields = { ...previous.knownFields };
  const nextAssignments = { ...previous.assignmentValues };
  for (const field of fields) {
    nextKnownFields[field.id] = cloneField(field);
    nextAssignments[field.id] = field.value;
  }
  const flashMethod = resolveFlashMethod(previous, result, false);
  return {
    ...previous,
    status: 'idle',
    loaded: true,
    checkoutPath: result.checkout_path || previous.checkoutPath,
    flashMethod,
    flashDevice: resolveFlashDevice(previous, result, flashMethod, false),
    flashState: carryForwardPrintGuard(previous.flashState, result),
    fields,
    knownFields: nextKnownFields,
    assignmentValues: nextAssignments,
    isDirty: true,
    message: result.error || previous.message,
    messageTone: result.error ? 'error' : previous.messageTone,
  };
}

export interface FlashJobRef {
  jobId: string;
  kind: 'build' | 'flash';
  target: FlashTargetKey;
  /** Job-identity law (plan Task 4.2): beginJob's shape alone cannot
   *  tell a wizard-started job from an adopted/reattached one — the
   *  Update success message may ONLY be reported for origin 'started'. */
  origin: 'started' | 'adopted';
}

/** Firmware-version slice (plan Task 2.2). REFRESH LAW: beginJob clears
 *  the slice (stale verdicts must not survive a job into the next
 *  view), a failed fetch is an honest unknown (payload null + error),
 *  and poll-BUDGET exhaustion tags the previous payload `stale` via
 *  markFirmwareStale — never a silent flip to unknown. */
export interface FirmwareSliceState {
  payload: FirmwareStatusPayload | null;
  loading: boolean;
  error: string | null;
  stale: boolean;
}

export const emptyFirmwareSlice = (): FirmwareSliceState => ({
  payload: null,
  loading: false,
  error: null,
  stale: false,
});

const emptyFirmwareStatus = (): Record<FlashTargetKey, FirmwareSliceState> => ({
  klipper: emptyFirmwareSlice(),
  katapult: emptyFirmwareSlice(),
});

// Stale-vs-fetch epoch (round-2 review): markFirmwareStale can land while
// an earlier fetchFirmwareStatus is still awaiting the backend. Each
// fetch records the epoch at issue; the success arm writes stale only if
// the epoch moved beneath it — a late response never un-stales the slice.
const firmwareStaleEpoch: Record<FlashTargetKey, number> = { klipper: 0, katapult: 0 };

interface WizardState {
  stepIndex: number;
  /** Highest step index reached — roadmap forward jumps may not skip ahead of it. */
  maxVisited: number;
  device: string;
  target: FlashTargetKey;
  panels: Record<FlashTargetKey, WizardPanelState>;
  profilesForTarget: NativeFlashProfileSummary[];
  /** Profile whose normalized flash_device matches `device` (D3 anchor). */
  profileName: string | null;
  /** Name typed in the params step's header before the auto-save —
   *  null until the user edits it. Cleared whenever its context changes
   *  (device/target switch, a save/apply resolving it into profileName,
   *  resetWizard); step navigation PRESERVES it. */
  profileNameDraft: string | null;
  /** The device-less profile being edited, keyed by NAME (its flash_device
   *  is empty — Cliff's device-less design). Set by selectDevicelessProfile;
   *  a detected-card pick drops it (last selection wins), manual device
   *  entry KEEPS it (re-key intent), target switch / resetWizard drop it. */
  selectedDevicelessName: string | null;
  job: FlashJobRef | null;
  jobStatus: NativeFlashJobStatus | null;
  /** D6 log slice — see file header law. */
  liveTail: string[] | null;
  finalLog: string | null;
  /** Per-target firmware-version verdicts — see FirmwareSliceState law. */
  firmwareStatus: Record<FlashTargetKey, FirmwareSliceState>;

  setStep: (index: number) => void;
  setDevice: (device: string, opts?: { fromCard?: boolean }) => void;
  /** Select a device-less profile for editing (keyed by NAME). */
  selectDevicelessProfile: (name: string) => void;
  /** Drop the device-less selection (e.g. the selected profile was deleted). */
  clearDevicelessSelection: () => void;
  setTarget: (target: FlashTargetKey) => void;
  updatePanel: (target: FlashTargetKey, updater: (panel: WizardPanelState) => WizardPanelState) => void;
  setProfilesForTarget: (profiles: NativeFlashProfileSummary[]) => void;
  setProfileName: (name: string | null) => void;
  setProfileNameDraft: (name: string | null) => void;
  /** New job starts HERE: log slice clears first (retention law). */
  beginJob: (job: FlashJobRef) => void;
  /** Fetch the version verdicts for the DETECTED candidates (the route
   *  runs no scan of its own — the caller passes its scan's devices). */
  fetchFirmwareStatus: (target: FlashTargetKey, devices: string[]) => Promise<void>;
  /** Poll-budget exhausted: keep the last verdicts, tag them stale. */
  markFirmwareStale: (target: FlashTargetKey) => void;
  writeTail: (tail: string[]) => void;
  setJobStatus: (status: NativeFlashJobStatus | null) => void;
  finalizeJob: (status: NativeFlashJobStatus | null) => void;
  clearJob: () => void;
  resetWizard: (keepDetectionFacts?: boolean) => void;
}

function matchProfileName(
  profiles: NativeFlashProfileSummary[],
  device: string,
): string | null {
  return findProfileForDevice(profiles, device)?.name ?? null;
}

export const useWizardStore = create<WizardState>((set) => ({
  stepIndex: 0,
  maxVisited: 0,
  device: '',
  target: 'klipper',
  panels: {
    klipper: createEmptyWizardPanel('klipper'),
    katapult: createEmptyWizardPanel('katapult'),
  },
  profilesForTarget: [],
  profileName: null,
  profileNameDraft: null,
  selectedDevicelessName: null,
  job: null,
  jobStatus: null,
  liveTail: null,
  finalLog: null,
  firmwareStatus: emptyFirmwareStatus(),

  setStep: (index) => set((state) => ({
    stepIndex: index,
    maxVisited: Math.max(state.maxVisited, index),
  })),
  setDevice: (device, opts) => set((state) => {
    const profileName = matchProfileName(state.profilesForTarget, device);
    return {
      device,
      profileName,
      // The draft belongs to the context it was typed in: a device
      // change drops it (profileNameDraft law).
      profileNameDraft: null,
      // Device-less selection (Cliff): a DETECTED-CARD pick is an explicit
      // board selection — it exits device-less editing (last selection
      // wins). Manual entry KEEPS the selection: typing a device onto a
      // device-less profile is the re-key intent, not a switch away.
      selectedDevicelessName: opts?.fromCard ? null : state.selectedDevicelessName,
    };
  }),
  selectDevicelessProfile: (name) => set({
    // Keyed by NAME (its flash_device is empty): clear the device + the
    // name draft and hold the profile name as the selection. The dialog
    // loads the profile body separately (applyProfileToPanel).
    device: '',
    profileName: null,
    profileNameDraft: null,
    selectedDevicelessName: name,
  }),
  clearDevicelessSelection: () => set({ selectedDevicelessName: null }),
  setTarget: (target) => set((state) => {
    const profileName = matchProfileName(state.profilesForTarget, state.device);
    return {
      target,
      profileName,
      // Profiles are per-target — the old target's draft is meaningless.
      profileNameDraft: null,
      // A device-less profile is per-target too — the selection dies here.
      selectedDevicelessName: null,
    };
  }),
  updatePanel: (target, updater) => set((state) => ({
    panels: { ...state.panels, [target]: updater(state.panels[target]) },
  })),
  setProfilesForTarget: (profiles) => set((state) => {
    const profileName = matchProfileName(profiles, state.device);
    return {
      profilesForTarget: profiles,
      profileName,
    };
  }),
  setProfileName: (profileName) => set({ profileName, profileNameDraft: null }),
  setProfileNameDraft: (profileNameDraft) => set({ profileNameDraft }),
  beginJob: (job) => {
    // Retention law: the PREVIOUS job's output dies exactly here.
    // Refresh law: so do the firmware verdicts — a stale version chip
    // surviving a flash into the next view would lie about the board.
    // Epoch law (round-4): move BOTH targets' epochs with the clear, so
    // an in-flight GET (issued before the job, e.g. the boot probe after
    // slow scans) lands tagged stale — pre-flash facts may not pose as
    // current just because the response arrives after the clear.
    firmwareStaleEpoch.klipper += 1;
    firmwareStaleEpoch.katapult += 1;
    set({
      job,
      jobStatus: null,
      liveTail: null,
      finalLog: null,
      firmwareStatus: emptyFirmwareStatus(),
    });
  },
  fetchFirmwareStatus: async (target, devices) => {
    const staleEpochAtIssue = firmwareStaleEpoch[target];
    set((state) => ({
      firmwareStatus: { ...state.firmwareStatus, [target]: { ...state.firmwareStatus[target], loading: true } },
    }));
    try {
      const payload = await getFirmwareStatus(target, devices);
      // A markFirmwareStale that landed while this request was in flight
      // outranks this response — the facts it describes predate the flash.
      const overwrittenByStaleMark = firmwareStaleEpoch[target] !== staleEpochAtIssue;
      set((state) => ({
        firmwareStatus: {
          ...state.firmwareStatus,
          [target]: { payload, loading: false, error: null, stale: overwrittenByStaleMark },
        },
      }));
    } catch (exc) {
      // Honest unknown: no payload, an error string the UI may surface.
      set((state) => ({
        firmwareStatus: {
          ...state.firmwareStatus,
          [target]: {
            payload: null,
            loading: false,
            error: exc instanceof Error ? exc.message : String(exc),
            stale: false,
          },
        },
      }));
    }
  },
  markFirmwareStale: (target) => {
    firmwareStaleEpoch[target] += 1;
    set((state) => ({
      firmwareStatus: {
        ...state.firmwareStatus,
        [target]: { ...state.firmwareStatus[target], stale: true, loading: false },
      },
    }));
  },
  writeTail: (liveTail) => set({ liveTail }),
  setJobStatus: (jobStatus) => set({ jobStatus }),
  finalizeJob: (jobStatus) => set({
    jobStatus,
    finalLog: jobStatus?.result?.log ?? null,
  }),
  clearJob: () => set({ job: null }),
  resetWizard: (keepDetectionFacts = false) => set((state) => {
    const emptyPanels: Record<FlashTargetKey, WizardPanelState> = {
      klipper: createEmptyWizardPanel('klipper'),
      katapult: createEmptyWizardPanel('katapult'),
    };
    // C-seeded reopen (Cliff, PR #59 dogfood): detection FACTS — scanned
    // candidates, their settle flag, and the verdict slices — survive the
    // blanking, because they are hardware facts the boot probe (or the
    // previous open) already established, not wizard state. Navigation,
    // selection and panel FIELD data blank as always; the open chain
    // refreshes the kept facts in place (payload-retention law keeps
    // that repaint-free, so nothing flickers).
    const keepPanel = (target: FlashTargetKey): WizardPanelState => ({
      ...emptyPanels[target],
      scannedDeviceCandidates: state.panels[target].scannedDeviceCandidates,
      devicesScanSettled: state.panels[target].devicesScanSettled,
    });
    return {
      stepIndex: 0,
      maxVisited: 0,
      device: '',
      target: 'klipper',
      profileName: null,
      profileNameDraft: null,
      selectedDevicelessName: null,
      panels: keepDetectionFacts
        ? { klipper: keepPanel('klipper'), katapult: keepPanel('katapult') }
        : emptyPanels,
      firmwareStatus: keepDetectionFacts ? state.firmwareStatus : emptyFirmwareStatus(),
    };
  }),
}));

export function deviceKey(state: Pick<WizardState, 'device'>): string {
  return normalizeDeviceKey(state.device);
}

/** For tests / callers that want the pure matcher without a hook. */
export { matchProfileName };
