/**
 * Pure logic of the flash wizard's display layer + store laws.
 * Component rendering is deliberately NOT tested here (deferred per
 * project test policy — pure utils and the zustand store first).
 */
import { beforeEach, describe, expect, it } from 'vitest';
import { roadmapStates } from '../../components/flash-wizard/StepRoadmap';
import { cancellableFromRows, rowSublabel } from '../../components/flash-wizard/StepProgress';
import { useWizardStore } from '../../stores/wizardStore';
import { aliasForDevice } from '../../utils/flashWizard';
import type { WizardStep } from '../../utils/flashWizard';

const STEPS: WizardStep[] = [
  { id: 'device', label: 'Device', skipped: false },
  { id: 'target', label: 'Target', skipped: false },
  { id: 'params', label: 'Params', skipped: false },
  { id: 'summary', label: 'Summary', skipped: false },
  { id: 'progress', label: 'Progress', skipped: false },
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
