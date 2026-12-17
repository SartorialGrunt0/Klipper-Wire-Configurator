/**
 * Pure logic of the flash wizard's display layer + store laws.
 * Component rendering is deliberately NOT tested here (deferred per
 * project test policy — pure utils and the zustand store first).
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { roadmapStates } from '../../components/flash-wizard/StepRoadmap';
import { cancellableFromRows, rowSublabel } from '../../components/flash-wizard/StepProgress';
import { createEmptyWizardPanel, useWizardStore, wizardLoadedPanel } from '../../stores/wizardStore';
import { aliasForDevice } from '../../utils/flashWizard';
import type { WizardStep } from '../../utils/flashWizard';
import type { NativeFlashField, NativeFlashState } from '../../services/api';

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
  useWizardStore.setState({ aliasStore: {}, profilesForTarget: [], job: null, jobStatus: null, liveTail: null, finalLog: null });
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
    useWizardStore.getState().beginJob({ jobId: 'j2', kind: 'flash', target: 'klipper' });
    expect(useWizardStore.getState().finalLog).toBeNull();
    expect(useWizardStore.getState().liveTail).toBeNull();
  });

  it('alias memory keys through normalizeDeviceKey (store + lookup spellings agree)', () => {
    const store = useWizardStore.getState();
    store.rememberDeviceAlias('aabbCCddeeff', 'toolhead');
    // Store side AND lookup side must land on the SAME key — both
    // spellings are one entry (the device-key law).
    expect(Object.keys(useWizardStore.getState().aliasStore)).toEqual(['can0:aabbccddeeff']);
    expect(aliasForDevice(useWizardStore.getState().aliasStore, 'can0:AABBCCDDEEFF')).toBe('toolhead');
    // Empty alias never writes.
    useWizardStore.getState().rememberDeviceAlias('/dev/ttyUSB0', '   ');
    expect(useWizardStore.getState().aliasStore['/dev/ttyUSB0']).toBeUndefined();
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
    // for (same law as the alias draft).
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

  it('alias draft: typed on the device step, never commits until saved', () => {
    const store = useWizardStore.getState();
    // The prompt's input edits the DRAFT — typing must NOT touch the
    // committed alias store (the eager-mirror bug: one keystroke made
    // the prompt's own visibility condition flip and unmounted it).
    store.setAliasDraft('toolhead');
    expect(useWizardStore.getState().aliasDraft).toBe('toolhead');
    expect(useWizardStore.getState().aliasStore).toEqual({});
    // Step navigation PRESERVES the draft (typed values live in the
    // store so a step remount cannot eat them).
    store.setStep(2);
    expect(useWizardStore.getState().aliasDraft).toBe('toolhead');
    // A device change drops it — the draft belongs to the board it was
    // typed for (the law the profileNameDraft test cites).
    store.setDevice('/dev/ttyUSB0');
    expect(useWizardStore.getState().aliasDraft).toBe('');
    // A target switch PRESERVES it — aliases are device-scoped, not
    // per-target (the contrast with profileNameDraft above).
    store.setAliasDraft('toolhead');
    store.setTarget('katapult');
    expect(useWizardStore.getState().aliasDraft).toBe('toolhead');
    // Committing (resolve-by-save) clears the draft.
    store.setAliasDraft('');
    expect(useWizardStore.getState().aliasDraft).toBe('');
    // resetWizard clears it.
    store.setAliasDraft('Stale');
    useWizardStore.getState().resetWizard();
    expect(useWizardStore.getState().aliasDraft).toBe('');
  });

  it('board-name unification: the matched profile name adopts into the alias display', () => {
    // Selecting the device adopts a matched profile's name for DISPLAY
    // (store-side only — persistence rides the explicit saves).
    useWizardStore.getState().setProfilesForTarget([{
      name: 'Trident', target: 'klipper', checkout_path: '', flash_device: 'can0:aabbccddeeff',
      flash_method: 'katapult_can', assignment_count: 3, created: 0, modified: 0,
    }]);
    useWizardStore.getState().setDevice('aabbccddeeff');
    expect(aliasForDevice(useWizardStore.getState().aliasStore, 'can0:AABBCCDDEEFF')).toBe('Trident');
    // An existing alias is never clobbered by adoption…
    useWizardStore.getState().rememberDeviceAlias('can0:aabbccddeeff', 'Typed');
    useWizardStore.getState().setProfilesForTarget([{
      name: 'Trident', target: 'klipper', checkout_path: '', flash_device: 'can0:aabbccddeeff',
      flash_method: 'katapult_can', assignment_count: 3, created: 0, modified: 0,
    }]);
    expect(aliasForDevice(useWizardStore.getState().aliasStore, 'can0:aabbccddeeff')).toBe('Typed');
    // …a target switch re-matches without clobbering…
    useWizardStore.getState().setTarget('katapult');
    expect(aliasForDevice(useWizardStore.getState().aliasStore, 'can0:aabbccddeeff')).toBe('Typed');
    // …and a server-alias replacement re-adopts when the map loses the
    // entry (mount race: setAliasStore can land after an adoption).
    useWizardStore.getState().setAliasStore({});
    expect(aliasForDevice(useWizardStore.getState().aliasStore, 'can0:aabbccddeeff')).toBe('Trident');
  });
});

describe('device-less selection (Cliff device-less design)', () => {
  it('selectDevicelessProfile keys by name: device + both drafts clear', () => {
    useWizardStore.setState({ device: '/dev/ttyUSB0', profileName: 'Trident', profileNameDraft: 'x', aliasDraft: 'y' });
    useWizardStore.getState().selectDevicelessProfile('bench');
    const s = useWizardStore.getState();
    expect(s.selectedDevicelessName).toBe('bench');
    expect(s.device).toBe('');
    expect(s.profileName).toBeNull();
    expect(s.profileNameDraft).toBeNull();
    expect(s.aliasDraft).toBe('');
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
