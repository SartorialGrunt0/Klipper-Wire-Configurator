/**
 * Pure logic of the flash wizard's display layer + store laws.
 * Component rendering is deliberately NOT tested here (deferred per
 * project test policy — pure utils and the zustand store first).
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { roadmapStates } from '../../components/flash-wizard/StepRoadmap';
import { cancellableFromRows, rowSublabel } from '../../components/flash-wizard/StepProgress';
import { createEmptyWizardPanel, useWizardStore, wizardLoadedPanel } from '../../stores/wizardStore';
import type { WizardStep } from '../../utils/flashWizard';
import * as api from '../../services/api';
import type { FirmwareStatusPayload, NativeFlashField, NativeFlashState } from '../../services/api';

vi.mock('../../services/api', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../services/api')>()),
  getFirmwareStatus: vi.fn(),
}));

const STEPS: WizardStep[] = [
  { id: 'device', label: 'Device', skipped: false },
  { id: 'target', label: 'Target', skipped: false },
  { id: 'params', label: 'Params', skipped: false },
  { id: 'summary', label: 'Review', skipped: false },
  { id: 'progress', label: 'Build / Flash', skipped: false },
];

const withSkipped = (index: number): WizardStep[] =>
  STEPS.map((step, i) => (i === index ? { ...step, skipped: true, auto: index === 1 ? 'klipper' as const : undefined } : step));

beforeEach(() => {
  useWizardStore.getState().resetWizard();
  useWizardStore.setState({ profilesForTarget: [], job: null, jobStatus: null, liveTail: null, finalLog: null });
});

describe('roadmapStates', () => {
  it('always yields five states (D5: skipped steps stay visible)', () => {
    expect(roadmapStates(STEPS, 2, false)).toEqual(['done', 'done', 'current', 'todo', 'todo']);
    expect(roadmapStates(withSkipped(1), 2, false)).toEqual(['done', 'skipped', 'current', 'todo', 'todo']);
  });

  it('marks the failed Progress bubble red only while it is current', () => {
    expect(roadmapStates(STEPS, 4, true)).toEqual(['done', 'done', 'done', 'done', 'failed']);
    expect(roadmapStates(STEPS, 3, true)).toEqual(['done', 'done', 'done', 'current', 'todo']);
  });

  it('re-entry into a skipped step renders current, not a hole', () => {
    expect(roadmapStates(withSkipped(1), 1, false)).toEqual(['done', 'current', 'todo', 'todo', 'todo']);
  });

  it('turns the CURRENT Progress bubble into a check once the job succeeds', () => {
    expect(roadmapStates(STEPS, 4, false, true)).toEqual(['done', 'done', 'done', 'done', 'done']);
    // Failed outranks succeeded in the (degenerate) both-set case.
    expect(roadmapStates(STEPS, 4, true, true)).toEqual(['done', 'done', 'done', 'done', 'failed']);
    // A past success must not light step 5 while the user is back on Review
    // (the same "only when current" law as the red failed bubble).
    expect(roadmapStates(STEPS, 3, false, true)).toEqual(['done', 'done', 'done', 'current', 'todo']);
    // The 4-arg call keeps the old behavior (succeeded defaults false).
    expect(roadmapStates(STEPS, 4, false)).toEqual(['done', 'done', 'done', 'done', 'current']);
  });
});

describe('StepProgress pure helpers', () => {
  it('sublabels the make_flash flashing row (compile happens inside `make flash`)', () => {
    const row = { id: 'flashing_board', label: 'Flashing board', state: 'running' as const };
    expect(rowSublabel(row, true)).toBe('Building & flashing');
    expect(rowSublabel(row, false)).toBeNull();
    expect(rowSublabel({ id: 'building_firmware', label: 'Building firmware', state: 'done' }, true)).toBeNull();
  });

  it('Cancel law: cancellable only while a command-derived row moves', () => {
    const commandRows = [
      { id: 'stopping_klipper', label: 'Stopping Klipper', state: 'done' as const },
      { id: 'flashing_board', label: 'Flashing board', state: 'done' as const },
    ];
    // All command rows terminal, job still "running" = cleanup/probe →
    // a Cancel there would 409, so the button must be disabled.
    expect(cancellableFromRows([...commandRows, { id: 'klipper_running', label: 'Klipper running', state: 'pending' }], true)).toBe(false);
    // Cleanup phase: the only live row is the cleanup's starting_klipper,
    // which is non-cancellable by law — Cancel must stay disabled even though
    // a row is "running" (the old code counted it and enabled Cancel, which
    // would 409 against a job with every command already done).
    expect(cancellableFromRows(
      [
        ...commandRows,
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'running' as const },
      ],
      true,
    )).toBe(false);
    expect(cancellableFromRows(
      [{ id: 'building_firmware', label: 'Building firmware', state: 'running' as const }],
      true,
    )).toBe(true);
    expect(cancellableFromRows(commandRows, false)).toBe(false);
  });
});

describe('wizardStore laws', () => {
  it('D6 retention: beginJob is the ONLY clear; finalize keeps the full log', () => {
    const store = useWizardStore.getState();
    store.writeTail(['a', 'b']);
    store.finalizeJob({
      job_id: 'j1', running: false, target: 'klipper', kind: 'flash',
      log_tail: ['a', 'b'], result: { log: 'FULL LOG' } as never, steps: null,
    });
    const after = useWizardStore.getState();
    expect(after.finalLog).toBe('FULL LOG');
    // Step navigation writes (other slices) never eat the log:
    after.setStep(2);
    expect(useWizardStore.getState().finalLog).toBe('FULL LOG');
    // A new job start DOES clear it (both halves).
    useWizardStore.getState().beginJob({ jobId: 'j2', kind: 'flash', target: 'klipper', origin: 'started' });
    expect(useWizardStore.getState().finalLog).toBeNull();
    expect(useWizardStore.getState().liveTail).toBeNull();
  });

  it('profile matching follows device AND target-scoped profile lists', () => {
    const store = useWizardStore.getState();
    store.setDevice('aabbccddeeff');
    expect(useWizardStore.getState().profileName).toBeNull();
    useWizardStore.getState().setProfilesForTarget([{
      name: 'Trident', target: 'klipper', checkout_path: '', flash_device: 'can0:aabbccddeeff',
      flash_method: 'katapult_can', assignment_count: 3, created: 0, modified: 0,
    }]);
    // Bare-UUID device vs can0:-profile is ONE device (key law):
    expect(useWizardStore.getState().profileName).toBe('Trident');
    // An EMPTY-profile-device never matches a real device.
    useWizardStore.getState().setDevice('');
    expect(useWizardStore.getState().profileName).toBeNull();
  });

  it('profile-name draft: typed in params, cleared when its context changes', () => {
    const store = useWizardStore.getState();
    store.setProfilesForTarget([{
      name: 'Trident', target: 'klipper', checkout_path: '', flash_device: 'can0:aabbccddeeff',
      flash_method: 'katapult_can', assignment_count: 3, created: 0, modified: 0,
    }]);
    store.setDevice('aabbccddeeff');
    expect(useWizardStore.getState().profileName).toBe('Trident');
    // The Params header edits the DRAFT, not the matched name:
    store.setProfileNameDraft('Toolhead');
    expect(useWizardStore.getState().profileNameDraft).toBe('Toolhead');
    expect(useWizardStore.getState().profileName).toBe('Trident');
    // Step navigation (params → summary) PRESERVES the draft:
    store.setStep(3);
    expect(useWizardStore.getState().profileNameDraft).toBe('Toolhead');
    // A device change drops it — a draft belongs to the device typed
    // for (the profileNameDraft law).
    store.setDevice('/dev/ttyUSB0');
    expect(useWizardStore.getState().profileNameDraft).toBeNull();
    store.setProfileNameDraft('Renamed');
    // A target switch drops it (profiles are per-target):
    store.setTarget('katapult');
    expect(useWizardStore.getState().profileNameDraft).toBeNull();
    // Saving/applying a profile resolves the draft into the name:
    store.setTarget('klipper');
    store.setProfileNameDraft('Renamed');
    store.setProfileName('Renamed');
    expect(useWizardStore.getState().profileNameDraft).toBeNull();
    expect(useWizardStore.getState().profileName).toBe('Renamed');
    // resetWizard clears both halves.
    store.setProfileNameDraft('Stale');
    useWizardStore.getState().resetWizard();
    expect(useWizardStore.getState().profileNameDraft).toBeNull();
    expect(useWizardStore.getState().profileName).toBeNull();
  });
});

describe('device-less selection (Cliff device-less design)', () => {
  it('selectDevicelessProfile keys by name: device + name draft clear', () => {
    useWizardStore.setState({ device: '/dev/ttyUSB0', profileName: 'Trident', profileNameDraft: 'x' });
    useWizardStore.getState().selectDevicelessProfile('bench');
    const s = useWizardStore.getState();
    expect(s.selectedDevicelessName).toBe('bench');
    expect(s.device).toBe('');
    expect(s.profileName).toBeNull();
    expect(s.profileNameDraft).toBeNull();
  });

  it('a detected-card pick (fromCard) drops the selection — last selection wins', () => {
    useWizardStore.getState().selectDevicelessProfile('bench');
    useWizardStore.getState().setDevice('/dev/ttyUSB0', { fromCard: true });
    const s = useWizardStore.getState();
    expect(s.selectedDevicelessName).toBeNull();
    expect(s.device).toBe('/dev/ttyUSB0');
  });

  it('manual device entry KEEPS the selection — typing a device is the re-key intent', () => {
    useWizardStore.getState().selectDevicelessProfile('bench');
    useWizardStore.getState().setDevice('/dev/ttyUSB0');
    const s = useWizardStore.getState();
    expect(s.selectedDevicelessName).toBe('bench');
    expect(s.device).toBe('/dev/ttyUSB0');
  });

  it('a target switch drops the selection (profiles are per-target)', () => {
    useWizardStore.getState().selectDevicelessProfile('bench');
    useWizardStore.getState().setTarget('katapult');
    expect(useWizardStore.getState().selectedDevicelessName).toBeNull();
  });

  it('resetWizard drops the selection', () => {
    useWizardStore.getState().selectDevicelessProfile('bench');
    useWizardStore.getState().resetWizard();
    expect(useWizardStore.getState().selectedDevicelessName).toBeNull();
  });

  it('clearDevicelessSelection drops only the selection', () => {
    useWizardStore.getState().selectDevicelessProfile('bench');
    useWizardStore.getState().clearDevicelessSelection();
    expect(useWizardStore.getState().selectedDevicelessName).toBeNull();
  });

  it('the selection SURVIVES setProfilesForTarget — the Review row reads it (trident dogfood)', () => {
    // The "Not saved yet" bug: autoSaveProfile called setProfileName(name)
    // and then setProfilesForTarget, whose device re-derivation nulled the
    // name for a device-less save. The save-side fix routes the identity
    // through the selection — which the profile-list setter never touches.
    useWizardStore.getState().selectDevicelessProfile('bench');
    useWizardStore.getState().setProfilesForTarget([{
      name: 'bench', target: 'klipper', checkout_path: '', flash_device: '',
      flash_method: 'make_flash', assignment_count: 3, created: 0, modified: 0,
    }]);
    const s = useWizardStore.getState();
    // Honestly null (no device to match)…
    expect(s.profileName).toBeNull();
    // …while the NAME identity holds the line the Review row reads.
    expect(s.selectedDevicelessName).toBe('bench');
  });

  it('a rename moves the selection — identity follows the saved name', () => {
    // planProfileSave's rename law at store level: after the file is
    // written under the new name, the selection must not stay pinned to
    // the deleted old name (or the next Device-Next would treat the
    // edited profile as its OWN conflict).
    useWizardStore.getState().selectDevicelessProfile('Old name');
    useWizardStore.getState().selectDevicelessProfile('New name');
    expect(useWizardStore.getState().selectedDevicelessName).toBe('New name');
  });
});

describe('clear-profile law (the params trash button)', () => {
  const makeState = (overrides: Partial<NativeFlashState> = {}): NativeFlashState => ({
    target: 'klipper',
    display_name: 'Klipper',
    available: true,
    error: null,
    checkout_path: '/home/pi/klipper',
    config_path: '/home/pi/klipper/.config',
    out_path: '/home/pi/klipper/out',
    config_exists: true,
    fields: [],
    artifacts: [],
    primary_artifact: null,
    flash_supported: true,
    flash_reason: null,
    flash_device_required: false,
    flash_device_placeholder: '',
    default_flash_device: '',
    flash_device_candidates: [],
    flash_method_candidates: [],
    default_flash_method: 'make_flash',
    flash_help: '',
    ...overrides,
  });

  it('wizardLoadedPanel resets a profile-dirty panel to the checkout state', () => {
    const field: NativeFlashField = {
      id: 'CONFIG_MACH_STM32', kind: 'bool', symbol: 'MACH_STM32', prompt: 'STM32',
      value: 'y', help: '', menu_path: [], assignable: ['y', 'n'],
    };
    const dirty = {
      ...createEmptyWizardPanel('klipper'),
      loaded: true,
      isDirty: true,
      flashMethod: 'flashtool',
      // What a loaded profile leaves behind: sticky assignments + edited values.
      stickyAssignments: [{ symbol: 'SOME_STICKY', value: 'y' }],
      assignmentValues: { CONFIG_MACH_STM32: 'n' },
      knownFields: { CONFIG_MACH_STM32: { ...field, value: 'n' } },
    };
    const cleared = wizardLoadedPanel(dirty, makeState({ fields: [field] }), {
      message: 'Loaded', messageTone: 'info',
    });
    expect(cleared.stickyAssignments).toEqual([]);
    expect(cleared.assignmentValues).toEqual({ CONFIG_MACH_STM32: 'y' });
    expect(cleared.knownFields.CONFIG_MACH_STM32.value).toBe('y');
    expect(cleared.isDirty).toBe(false);
    // The flash METHOD is not a build parameter — it survives the reset.
    expect(cleared.flashMethod).toBe('flashtool');
  });

  it('clearing drops the matched profile and blanks the name draft', () => {
    const store = useWizardStore.getState();
    store.setProfilesForTarget([{
      name: 'Trident', target: 'klipper', checkout_path: '', flash_device: 'can0:aabbccddeeff',
      flash_method: 'katapult_can', assignment_count: 3, created: 0, modified: 0,
    }]);
    store.setDevice('can0:aabbccddeeff');
    expect(useWizardStore.getState().profileName).toBe('Trident');
    // The trash button's store-side half: the cached list loses the
    // deleted entry (profileName re-derives to null) and the name draft
    // goes blank — resolveProfileSaveName resolves PAST a blank draft,
    // so the next auto-save re-derives the name (pinned in
    // flashWizard.test.ts).
    useWizardStore.getState().setProfilesForTarget([]);
    expect(useWizardStore.getState().profileName).toBeNull();
    useWizardStore.getState().setProfileNameDraft('');
    expect(useWizardStore.getState().profileNameDraft).toBe('');
  });
});

describe('device-scan settle flag — saved profiles wait for detection', () => {
  beforeEach(() => {
    useWizardStore.getState().resetWizard();
  });

  it('a fresh panel is UNSETTLED, so the Device step holds saved sections back', () => {
    expect(createEmptyWizardPanel('klipper').devicesScanSettled).toBe(false);
    expect(createEmptyWizardPanel('klipper').devicesScanError).toBeNull();
    expect(useWizardStore.getState().panels.klipper.devicesScanSettled).toBe(false);
  });

  it('settling latches per panel; a refresh keeps it; resetWizard re-arms it', () => {
    useWizardStore.getState().updatePanel('klipper', (panel) => ({ ...panel, devicesScanSettled: true }));
    useWizardStore.getState().updatePanel('katapult', (panel) => ({ ...panel, devicesScanSettled: true }));
    // A manual refresh looks like this in the store: scanning flips back
    // ON, the settled flag STAYS (useFlashJob only writes it true) — the
    // saved sections never hide again mid-session.
    useWizardStore.getState().updatePanel('klipper', (panel) => ({ ...panel, devicesScanning: true }));
    expect(useWizardStore.getState().panels.klipper.devicesScanSettled).toBe(true);
    // Re-opening the wizard rebuilds both panels empty: the hold is
    // re-armed for the new session's scans.
    useWizardStore.getState().resetWizard();
    expect(useWizardStore.getState().panels.klipper.devicesScanSettled).toBe(false);
    expect(useWizardStore.getState().panels.katapult.devicesScanSettled).toBe(false);
  });
});


// ── firmware-status slice (plan Task 2.2 refresh law) ──────────────────

const FIRMWARE_PAYLOAD: FirmwareStatusPayload = {
  host_version: '29d4ec2-dirty',
  severity: 'yellow',
  error: null,
  culprit: [],
  boards: [{
    device: '/dev/ttyACM0',
    mcu_name: 'mcu',
    verdict: 'differs',
    mcu_version: '9a0b1c2',
    severity: 'yellow',
    note: null,
    deprecations: [],
  }],
  target: 'klipper',
  config_error: null,
};

const emptyFirmware = () => ({
  payload: null, loading: false, error: null, stale: false,
});

describe('firmware-status slice — refresh law pins', () => {
  beforeEach(() => {
    vi.mocked(api.getFirmwareStatus).mockReset();
  });

  it('defaults quiet for both targets', () => {
    const slice = useWizardStore.getState().firmwareStatus;
    expect(slice.klipper).toEqual(emptyFirmware());
    expect(slice.katapult).toEqual(emptyFirmware());
  });

  it('fetch forwards the detected candidates and stores the payload', async () => {
    vi.mocked(api.getFirmwareStatus).mockResolvedValue(FIRMWARE_PAYLOAD);
    await useWizardStore.getState().fetchFirmwareStatus('klipper', ['/dev/ttyACM0']);
    expect(api.getFirmwareStatus).toHaveBeenCalledWith('klipper', ['/dev/ttyACM0']);
    const slice = useWizardStore.getState().firmwareStatus.klipper;
    expect(slice.payload).toEqual(FIRMWARE_PAYLOAD);
    expect(slice.loading).toBe(false);
    expect(slice.stale).toBe(false);
    expect(slice.error).toBeNull();
  });

  it('a failed fetch is an honest unknown — error set, NO payload kept', async () => {
    vi.mocked(api.getFirmwareStatus).mockResolvedValue(FIRMWARE_PAYLOAD);
    await useWizardStore.getState().fetchFirmwareStatus('klipper', []);
    vi.mocked(api.getFirmwareStatus).mockRejectedValue(new Error('backend down'));
    await useWizardStore.getState().fetchFirmwareStatus('klipper', []);
    const slice = useWizardStore.getState().firmwareStatus.klipper;
    expect(slice.payload).toBeNull();
    expect(slice.error).toContain('backend down');
    expect(slice.stale).toBe(false);
  });

  it('beginJob CLEARS firmware status (refresh law: stale verdicts must not survive a job)', () => {
    useWizardStore.setState((state) => ({
      firmwareStatus: { ...state.firmwareStatus, klipper: { payload: FIRMWARE_PAYLOAD, loading: false, error: null, stale: false } },
    }));
    useWizardStore.getState().beginJob({ jobId: 'job-1', kind: 'flash', target: 'klipper', origin: 'started' });
    expect(useWizardStore.getState().firmwareStatus.klipper).toEqual(emptyFirmware());
  });

  it('markFirmwareStale keeps the LAST verdicts and tags them (budget exhaustion ≠ unknown)', () => {
    useWizardStore.setState((state) => ({
      firmwareStatus: { ...state.firmwareStatus, klipper: { payload: FIRMWARE_PAYLOAD, loading: false, error: null, stale: false } },
    }));
    useWizardStore.getState().markFirmwareStale('klipper');
    const slice = useWizardStore.getState().firmwareStatus.klipper;
    expect(slice.payload).toEqual(FIRMWARE_PAYLOAD);
    expect(slice.stale).toBe(true);
  });

  it('resetWizard clears the slice', () => {
    useWizardStore.setState((state) => ({
      firmwareStatus: { ...state.firmwareStatus, katapult: { payload: FIRMWARE_PAYLOAD, loading: true, error: 'x', stale: true } },
    }));
    useWizardStore.getState().resetWizard();
    expect(useWizardStore.getState().firmwareStatus.katapult).toEqual(emptyFirmware());
  });
});


describe('firmware-status slice — stale-vs-fetch epoch (round-2 review)', () => {
  beforeEach(() => {
    vi.mocked(api.getFirmwareStatus).mockReset();
    useWizardStore.getState().resetWizard();
  });

  it('a stale mark landing while a fetch is in flight survives the response', async () => {
    // The poll-budget markFirmwareStale can land WHILE an earlier fetch
    // (effect or manual Refresh) is still awaiting the backend. That
    // response must not silently un-stale the slice — pretending facts
    // older than the flash are fresh is exactly what the refresh law bans.
    let release!: (value: FirmwareStatusPayload) => void;
    vi.mocked(api.getFirmwareStatus).mockReturnValueOnce(
      new Promise<FirmwareStatusPayload>((resolve) => {
        release = resolve;
      }),
    );
    const inFlight = useWizardStore.getState().fetchFirmwareStatus('klipper', ['/dev/ttyACM0']);
    useWizardStore.getState().markFirmwareStale('klipper');
    release(FIRMWARE_PAYLOAD);
    await inFlight;
    const slice = useWizardStore.getState().firmwareStatus.klipper;
    expect(slice.payload).toEqual(FIRMWARE_PAYLOAD);
    expect(slice.stale).toBe(true);
  });

  for (const target of ['klipper', 'katapult'] as const) {
    it(`beginJob during an in-flight GET tags that response stale (pre-flash facts, ${target})`, async () => {
      // Round-4 warning / round-5 pin: the boot probe's GET can still be
      // in flight when a flash starts (scans delay its issue by seconds)
      // — for EITHER target's panel. beginJob clears the slice, so BOTH
      // epochs must move too; a response describing the board BEFORE the
      // flash may never land untagged as current.
      let release!: (value: FirmwareStatusPayload) => void;
      vi.mocked(api.getFirmwareStatus).mockReturnValueOnce(
        new Promise<FirmwareStatusPayload>((resolve) => {
          release = resolve;
        }),
      );
      const inFlight = useWizardStore.getState().fetchFirmwareStatus(target, ['/dev/ttyACM0']);
      useWizardStore.getState().beginJob({ jobId: 'job-1', kind: 'flash', target: 'klipper', origin: 'started' });
      release(FIRMWARE_PAYLOAD);
      await inFlight;
      const slice = useWizardStore.getState().firmwareStatus[target];
      expect(slice.payload).toEqual(FIRMWARE_PAYLOAD);
      expect(slice.stale).toBe(true);
    });
  }

  it('a success with no newer stale mark clears staleness', async () => {
    useWizardStore.getState().markFirmwareStale('klipper');
    vi.mocked(api.getFirmwareStatus).mockResolvedValue(FIRMWARE_PAYLOAD);
    await useWizardStore.getState().fetchFirmwareStatus('klipper', ['/dev/ttyACM0']);
    const slice = useWizardStore.getState().firmwareStatus.klipper;
    expect(slice.payload).toEqual(FIRMWARE_PAYLOAD);
    expect(slice.stale).toBe(false);
  });
});

describe('resetWizard(true) — a reopen keeps detection facts (C-seeded open)', () => {
  const seedFacts = () => {
    useWizardStore.setState((s) => ({
      firmwareStatus: {
        ...s.firmwareStatus,
        klipper: { payload: FIRMWARE_PAYLOAD, loading: false, error: null, stale: false },
        katapult: { payload: FIRMWARE_PAYLOAD, loading: false, error: null, stale: false },
      },
      panels: {
        ...s.panels,
        klipper: {
          ...s.panels.klipper,
          scannedDeviceCandidates: [{ value: '/dev/ttyACM0', label: '' }],
          devicesScanSettled: true,
        },
        katapult: { ...s.panels.katapult, devicesScanSettled: true },
      },
      stepIndex: 3,
      device: '/dev/ttyACM0',
      target: 'katapult',
    }));
  };
  // Cliff (PR #59 dogfood): the boot probe already answered every question
  // the open chain is about to re-ask — blanking those facts makes the user
  // WATCH the re-derivation (the progressive load). resetWizard(true) keeps
  // the facts so the dialog paints fully populated once, while the open
  // chain refreshes in place.
  it('keeps verdict slices, scanned candidates and the settle flag', () => {
    seedFacts();
    useWizardStore.getState().resetWizard(true);
    const s = useWizardStore.getState();
    expect(s.firmwareStatus.klipper.payload).toEqual(FIRMWARE_PAYLOAD);
    expect(s.firmwareStatus.katapult.payload).toEqual(FIRMWARE_PAYLOAD);
    expect(s.panels.klipper.scannedDeviceCandidates).toHaveLength(1);
    expect(s.panels.klipper.devicesScanSettled).toBe(true);
    expect(s.panels.katapult.devicesScanSettled).toBe(true);
  });
  it('still blanks navigation, selection and panel data', () => {
    seedFacts();
    useWizardStore.getState().resetWizard(true);
    const s = useWizardStore.getState();
    expect(s.stepIndex).toBe(0);
    expect(s.device).toBe('');
    expect(s.target).toBe('klipper');
    expect(s.panels.klipper.loaded).toBe(false);
  });
  it('the default call still wipes everything (existing mount law unchanged)', () => {
    seedFacts();
    useWizardStore.getState().resetWizard();
    const s = useWizardStore.getState();
    expect(s.firmwareStatus.klipper).toEqual(emptyFirmware());
    expect(s.panels.klipper.scannedDeviceCandidates).toEqual([]);
    expect(s.panels.klipper.devicesScanSettled).toBe(false);
  });
});

  // Integrity audit: maxVisited had zero assertions despite the wizard
  // UI gating "seen" affordances on it — a flip of Math.max to
  // assignment (losing the deepest-step memory on going back) changed
  // nothing.
  describe('maxVisited (integrity-audit pins)', () => {
  beforeEach(() => {
    // Standalone determinism: don't rely on the previous describe's
    // final resetWizard() having zeroed maxVisited.
    useWizardStore.getState().resetWizard();
  });
  it('maxVisited tracks the deepest step reached, not the current one', () => {
    useWizardStore.getState().setStep(3);
    useWizardStore.getState().setStep(0);
    expect(useWizardStore.getState().stepIndex).toBe(0);
    expect(useWizardStore.getState().maxVisited).toBe(3);
    useWizardStore.getState().setStep(2);
    expect(useWizardStore.getState().maxVisited).toBe(3);
  });

  it('maxVisited resets with the wizard, not with navigation', () => {
    useWizardStore.getState().setStep(4);
    expect(useWizardStore.getState().maxVisited).toBe(4);
    useWizardStore.getState().resetWizard();
    expect(useWizardStore.getState().maxVisited).toBe(0);
  });
  });
