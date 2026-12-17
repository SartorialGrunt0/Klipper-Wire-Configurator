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
import type {
  FlashTargetKey,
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
  adoptProfileAlias,
  aliasForDevice,
  findProfileForDevice,
  normalizeDeviceKey,
  rememberAlias,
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
}

interface WizardState {
  stepIndex: number;
  /** Highest step index reached — roadmap forward jumps may not skip ahead of it. */
  maxVisited: number;
  device: string;
  aliasStore: Record<string, string>;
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
  /** Name typed in the device step's alias prompt — the prompt's DRAFT,
   *  never the committed aliasStore (the prompt's visibility keys on the
   *  committed alias, so a keystroke that committed would unmount the
   *  prompt mid-typing — the eager-mirror bug). A device change drops
   *  it (the draft belongs to the board it was typed for); step
   *  navigation and target switches PRESERVE it (aliases are
   *  device-scoped, not per-target). The resolve-by-save commit
   *  (rememberDeviceAlias + PUT + clear) lives in handleDeviceNext. */
  aliasDraft: string;
  job: FlashJobRef | null;
  jobStatus: NativeFlashJobStatus | null;
  /** D6 log slice — see file header law. */
  liveTail: string[] | null;
  finalLog: string | null;

  setStep: (index: number) => void;
  setDevice: (device: string, opts?: { fromCard?: boolean }) => void;
  /** Select a device-less profile for editing (keyed by NAME). */
  selectDevicelessProfile: (name: string) => void;
  /** Drop the device-less selection (e.g. the selected profile was deleted). */
  clearDevicelessSelection: () => void;
  setTarget: (target: FlashTargetKey) => void;
  setAliasStore: (store: Record<string, string>) => void;
  rememberDeviceAlias: (device: string, alias: string) => void;
  updatePanel: (target: FlashTargetKey, updater: (panel: WizardPanelState) => WizardPanelState) => void;
  setProfilesForTarget: (profiles: NativeFlashProfileSummary[]) => void;
  setProfileName: (name: string | null) => void;
  setProfileNameDraft: (name: string | null) => void;
  setAliasDraft: (alias: string) => void;
  /** New job starts HERE: log slice clears first (retention law). */
  beginJob: (job: FlashJobRef) => void;
  writeTail: (tail: string[]) => void;
  setJobStatus: (status: NativeFlashJobStatus | null) => void;
  finalizeJob: (status: NativeFlashJobStatus | null) => void;
  clearJob: () => void;
  resetWizard: () => void;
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
  aliasStore: {},
  target: 'klipper',
  panels: {
    klipper: createEmptyWizardPanel('klipper'),
    katapult: createEmptyWizardPanel('katapult'),
  },
  profilesForTarget: [],
  profileName: null,
  profileNameDraft: null,
  selectedDevicelessName: null,
  aliasDraft: '',
  job: null,
  jobStatus: null,
  liveTail: null,
  finalLog: null,

  setStep: (index) => set((state) => ({
    stepIndex: index,
    maxVisited: Math.max(state.maxVisited, index),
  })),
  setDevice: (device, opts) => set((state) => {
    const profileName = matchProfileName(state.profilesForTarget, device);
    return {
      device,
      profileName,
      // Both drafts belong to the context they were typed in: a device
      // change drops them (alias-draft law).
      profileNameDraft: null,
      aliasDraft: '',
      // Unification (display): a matched profile's name adopts into
      // the alias map when the board has no alias of its own.
      aliasStore: adoptProfileAlias(state.aliasStore, device, profileName),
      // Device-less selection (Cliff): a DETECTED-CARD pick is an explicit
      // board selection — it exits device-less editing (last selection
      // wins). Manual entry KEEPS the selection: typing a device onto a
      // device-less profile is the re-key intent, not a switch away.
      selectedDevicelessName: opts?.fromCard ? null : state.selectedDevicelessName,
    };
  }),
  selectDevicelessProfile: (name) => set({
    // Keyed by NAME (its flash_device is empty): clear the device + both
    // drafts and hold the profile name as the selection. The dialog loads
    // the profile body separately (applyProfileToPanel).
    device: '',
    profileName: null,
    profileNameDraft: null,
    aliasDraft: '',
    selectedDevicelessName: name,
  }),
  clearDevicelessSelection: () => set({ selectedDevicelessName: null }),
  setTarget: (target) => set((state) => {
    const profileName = matchProfileName(state.profilesForTarget, state.device);
    return {
      target,
      profileName,
      // Profiles are per-target — the old target's draft is meaningless.
      // aliasDraft deliberately SURVIVES: aliases are device-scoped.
      profileNameDraft: null,
      // A device-less profile is per-target too — the selection dies here.
      selectedDevicelessName: null,
      aliasStore: adoptProfileAlias(state.aliasStore, state.device, profileName),
    };
  }),
  setAliasStore: (aliasStore) => set((state) => {
    const profileName = matchProfileName(state.profilesForTarget, state.device);
    return {
      // Aliases arriving after the device was picked still resolve the
      // display label — but the KEY law runs through normalizeDeviceKey.
      device: state.device,
      // Unification (display): the server map can land AFTER an
      // adoption (mount race) — re-adopt so a profile-named board
      // never flashes its raw device string.
      aliasStore: adoptProfileAlias(aliasStore, state.device, profileName),
    };
  }),
  rememberDeviceAlias: (device, alias) => set((state) => ({
    aliasStore: rememberAlias(state.aliasStore, device, alias),
  })),
  updatePanel: (target, updater) => set((state) => ({
    panels: { ...state.panels, [target]: updater(state.panels[target]) },
  })),
  setProfilesForTarget: (profiles) => set((state) => {
    const profileName = matchProfileName(profiles, state.device);
    return {
      profilesForTarget: profiles,
      profileName,
      aliasStore: adoptProfileAlias(state.aliasStore, state.device, profileName),
    };
  }),
  setProfileName: (profileName) => set({ profileName, profileNameDraft: null }),
  setProfileNameDraft: (profileNameDraft) => set({ profileNameDraft }),
  setAliasDraft: (aliasDraft) => set({ aliasDraft }),
  beginJob: (job) => {
    // Retention law: the PREVIOUS job's output dies exactly here.
    set({ job, jobStatus: null, liveTail: null, finalLog: null });
  },
  writeTail: (liveTail) => set({ liveTail }),
  setJobStatus: (jobStatus) => set({ jobStatus }),
  finalizeJob: (jobStatus) => set({
    jobStatus,
    finalLog: jobStatus?.result?.log ?? null,
  }),
  clearJob: () => set({ job: null }),
  resetWizard: () => set({
    stepIndex: 0,
    maxVisited: 0,
    device: '',
    target: 'klipper',
    profileName: null,
    profileNameDraft: null,
    selectedDevicelessName: null,
    aliasDraft: '',
    panels: {
      klipper: createEmptyWizardPanel('klipper'),
      katapult: createEmptyWizardPanel('katapult'),
    },
  }),
}));

/** Display name for the picked device: `alias — device` when aliased. */
export function deviceDisplayName(state: Pick<WizardState, 'device' | 'aliasStore'>): string {
  const alias = aliasForDevice(state.aliasStore, state.device);
  return alias ? `${alias} — ${state.device}` : state.device;
}

export function deviceKey(state: Pick<WizardState, 'device'>): string {
  return normalizeDeviceKey(state.device);
}

/** For tests / callers that want the pure matcher without a hook. */
export { matchProfileName };
