/**
 * Guided flash wizard — pure logic (plan Phase 3, Task 3.1).
 *
 * Every rule pinned here mirrors a backend law (the file cites each);
 * command→step classification deliberately lives BACKEND-side so the
 * legacy log-tail view and the wizard can never disagree.
 */
import { describe, expect, it } from 'vitest';
import {
  buildWizardProfilePayload,
  builtArtifactName,
  commandLogView,
  downloadableArtifacts,
  devicelessProfileLabel,
  devicelessProfiles,
  findProfileForDevice,
  formatDeviceLabel,
  normalizeDeviceKey,
  planDeviceAssignment,
  planProfileSave,
  planWizardSteps,
  profileLabelForDevice,
  profileNameForDevice,
  resolveProfileSaveName,
  scanErrorToMessage,
  stepRowsFromStatus,
  undetectedSavedProfiles,
} from '@/utils/flashWizard';
import type { NativeFlashArtifact, NativeFlashField, NativeFlashJobStatus, NativeFlashProfileSummary } from '@/services/api';

function makeStatus(overrides: Partial<NativeFlashJobStatus>): NativeFlashJobStatus {
  return {
    job_id: 'job-1',
    running: true,
    target: 'klipper',
    kind: 'flash',
    log_tail: [],
    result: null,
    ...overrides,
  };
}

function makeProfile(overrides: Partial<NativeFlashProfileSummary>): NativeFlashProfileSummary {
  return {
    name: 'Profile',
    target: 'klipper',
    checkout_path: '/home/pi/klipper',
    flash_device: '',
    flash_method: 'make_flash',
    assignment_count: 0,
    created: 0,
    modified: 0,
    ...overrides,
  };
}

describe('planWizardSteps', () => {
  it('always returns five steps for the roadmap (D5)', () => {
    const steps = planWizardSteps({ katapultAvailable: true, hasProfileForDevice: false });
    expect(steps.map((step) => step.id)).toEqual(['device', 'target', 'params', 'summary', 'progress']);
    expect(steps.map((step) => step.label)).toEqual(['Device', 'Target', 'Params', 'Review', 'Build / Flash']);
    expect(steps.every((step) => !step.skipped)).toBe(true);
  });

  it('marks target auto-skipped when Katapult is not installed', () => {
    const steps = planWizardSteps({ katapultAvailable: false, hasProfileForDevice: false });
    const target = steps.find((step) => step.id === 'target');
    expect(target?.skipped).toBe(true);
    expect(target?.auto).toBe('klipper');
    // Skipped steps stay in the list (D5: checked bubbles, never hidden).
    expect(steps).toHaveLength(5);
  });

  it('marks params skipped when a profile already exists for the device', () => {
    const steps = planWizardSteps({ katapultAvailable: true, hasProfileForDevice: true });
    expect(steps.find((step) => step.id === 'params')?.skipped).toBe(true);
  });
});

describe('normalizeDeviceKey — THE device-key law (mirrors backend normalize_flash_device_key)', () => {
  it('folds the two CAN spellings into one key', () => {
    expect(normalizeDeviceKey('aabbccddeeff')).toBe('can0:aabbccddeeff');
    expect(normalizeDeviceKey('AABBCCDDEEFF')).toBe('can0:aabbccddeeff');
    expect(normalizeDeviceKey('  can0:AABBCCDDEEFF  ')).toBe('can0:aabbccddeeff');
    expect(normalizeDeviceKey('aabbccddeeff')).toBe(normalizeDeviceKey('can0:aabbccddeeff'));
  });

  it('keeps other interfaces distinct (can1 is NOT can0)', () => {
    expect(normalizeDeviceKey('can1:aabbccddeeff')).toBe('can1:aabbccddeeff');
    // Faithful to the backend: only the UUID half folds case — an
    // uppercase interface name is LITERALLY that (nonexistent) interface
    // (backend: _parse_can_flash_device keeps the interface text as-is).
    expect(normalizeDeviceKey('CAN0:aabbccddeeff')).toBe('CAN0:aabbccddeeff');
  });

  it('passes serial paths and VID:PID pairs through untouched', () => {
    expect(normalizeDeviceKey('/dev/serial/by-id/usb-Klipper_STM32F446_if00')).toBe('/dev/serial/by-id/usb-Klipper_STM32F446_if00');
    expect(normalizeDeviceKey(' 2e3c:f008 ')).toBe('2e3c:f008');
    expect(normalizeDeviceKey('')).toBe('');
    // A colon path is not a CAN candidate just because it has a colon.
    expect(normalizeDeviceKey('/dev:tty')).toBe('/dev:tty');
  });
});

describe('findProfileForDevice', () => {
  const profiles = [
    makeProfile({ name: 'Trident', flash_device: 'can0:aabbccddeeff' }),
    makeProfile({ name: 'Blank', flash_device: '' }),
  ];

  it('matches across both CAN spellings', () => {
    expect(findProfileForDevice(profiles, 'aabbccddeeff')?.name).toBe('Trident');
    expect(findProfileForDevice(profiles, 'can0:AABBCCDDEEFF')?.name).toBe('Trident');
    expect(findProfileForDevice(profiles, 'can0:aabbccddeeff')?.name).toBe('Trident');
  });

  it('never matches a profile with an empty flash_device', () => {
    // The harness-verified law: flash_device:'' vs /dev/ttyUSB0 is NO match —
    // an unconfigured profile must never adopt a random device. The law is
    // structural: an empty device normalizes to '' and can never equal a
    // non-empty key, so toBeNull() (not merely "not Blank") is the honest pin.
    expect(findProfileForDevice(profiles, '/dev/ttyUSB0')).toBeNull();
    expect(findProfileForDevice(profiles, '')).toBeNull();
  });

  it('returns null when nothing matches', () => {
    expect(findProfileForDevice([], 'can0:aabbccddeeff')).toBeNull();
  });
});

describe('devicelessProfiles — the name-keyed class (Cliff device-less design)', () => {
  const profiles = [
    makeProfile({ name: 'Trident', flash_device: 'can0:aabbccddeeff' }),
    makeProfile({ name: 'Bench config', flash_device: '' }),
    makeProfile({ name: 'Spare', flash_device: '   ' }),
  ];

  it('keeps only profiles whose flash_device is empty or whitespace', () => {
    expect(devicelessProfiles(profiles).map((p) => p.name)).toEqual(['Bench config', 'Spare']);
  });

  it('never treats a device-keyed profile as device-less', () => {
    expect(devicelessProfiles(profiles).some((p) => p.name === 'Trident')).toBe(false);
  });

  it('empty input is an empty list', () => {
    expect(devicelessProfiles([])).toEqual([]);
  });
});

describe('devicelessProfileLabel — "<name> — Unknown" (Cliff: "Profile - Unknown")', () => {
  it('labels a device-less profile with the Unknown device half', () => {
    expect(devicelessProfileLabel('Bench config')).toBe('Bench config — Unknown');
  });

  it('trims the name', () => {
    expect(devicelessProfileLabel('  Bench  ')).toBe('Bench — Unknown');
  });

  it('degrades to a bare Unknown for a blank name (the name gate owns naming)', () => {
    expect(devicelessProfileLabel('')).toBe('Unknown');
    expect(devicelessProfileLabel('   ')).toBe('Unknown');
  });
});

describe('undetectedSavedProfiles — the saved-but-undetected class (Cliff trident dogfood)', () => {
  const profiles = [
    makeProfile({ name: 'Trident', flash_device: 'can0:aabbccddeeff', modified: 30 }),
    makeProfile({ name: 'Bench config', flash_device: '', modified: 25 }),
    makeProfile({ name: 'Spiders', flash_device: '/dev/serial/by-id/usb-Klipper_stm32f446_if00', modified: 20 }),
  ];

  it('lists device-keyed profiles whose device the scan does not list', () => {
    expect(undetectedSavedProfiles(profiles, new Set()).map((p) => p.name)).toEqual(['Trident', 'Spiders']);
  });

  it('drops profiles whose device IS detected — either CAN spelling (key law)', () => {
    // The candidate value is a bare UUID; the profile stores can0:<uuid>.
    // The helper normalizes BOTH sides (the device-key law), so caller
    // spellings can never double-list one board as detected AND not.
    expect(undetectedSavedProfiles(profiles, ['can0:aabbccddeeff']).map((p) => p.name)).toEqual(['Spiders']);
    expect(undetectedSavedProfiles(profiles, ['aabbccddeeff']).map((p) => p.name)).toEqual(['Spiders']);
  });

  it('excludes the device-less class (they are NAME-keyed, own section)', () => {
    expect(undetectedSavedProfiles(profiles, new Set()).some((p) => p.name === 'Bench config')).toBe(false);
  });

  it('keeps ONE entry per device — the first (newest, list is modified-desc)', () => {
    const doubled = [
      makeProfile({ name: 'Trident newer', flash_device: 'can0:aabbccddeeff', modified: 30 }),
      makeProfile({ name: 'Trident older', flash_device: 'aabbccddeeff', modified: 10 }),
    ];
    expect(undetectedSavedProfiles(doubled, new Set()).map((p) => p.name)).toEqual(['Trident newer']);
  });

  it('empty input is an empty list', () => {
    expect(undetectedSavedProfiles([], new Set(['can0:aabbccddeeff']))).toEqual([]);
  });
});

describe('planDeviceAssignment — rekey / conflict / no-device (Cliff device-less design)', () => {
  const profiles = [
    makeProfile({ name: 'Trident', flash_device: 'can0:aabbccddeeff' }),
    makeProfile({ name: 'Bench config', flash_device: '' }),
  ];

  it('nothing typed → stay device-less (the Params name gate owns the save)', () => {
    expect(planDeviceAssignment(profiles, '')).toEqual({ kind: 'no-device' });
    expect(planDeviceAssignment(profiles, '   ')).toEqual({ kind: 'no-device' });
  });

  it('a device no profile claims → rekey (write it into flash_device)', () => {
    expect(planDeviceAssignment(profiles, '/dev/ttyUSB0')).toEqual({ kind: 'rekey' });
  });

  it('a device an existing profile claims → conflict naming the clash', () => {
    const result = planDeviceAssignment(profiles, 'can0:AABBCCDDEEFF');
    expect(result.kind).toBe('conflict');
    expect(result.kind === 'conflict' && result.conflict.name).toBe('Trident');
  });

  it('finds the clash across CAN spellings (normalizeDeviceKey law)', () => {
    expect(planDeviceAssignment(profiles, 'AABBCCDDEEFF').kind).toBe('conflict');
  });

  it('the profile being edited never clashes with itself (F5 stale list)', () => {
    // A stale profile list can already carry the selected profile's
    // server-side re-key. Without self-exclusion the conflict popup
    // would name the user's OWN config and [Keep] would delete it —
    // a clash with the edit target is a rekey confirmation.
    const stale = [...profiles, makeProfile({ name: 'Own config', flash_device: '/dev/ttyACM0' })];
    expect(planDeviceAssignment(stale, '/dev/ttyACM0', 'Own config')).toEqual({ kind: 'rekey' });
    // Another profile's device STILL conflicts when editing a different one.
    expect(planDeviceAssignment(profiles, 'can0:AABBCCDDEEFF', 'Bench config').kind).toBe('conflict');
  });
});

describe('device label — the alias sunset (profile name IS the label)', () => {
  // The alias map, its store, routes, and unification sync are all gone
  // (Cliff, 2026-12-17): a deleted profile must not keep naming its
  // board through a second store. Labels read the LIVE profile list.
  const profiles = [
    makeProfile({ name: 'Trident', flash_device: 'can0:aabbccddeeff' }),
    makeProfile({ name: 'Bench', flash_device: '/dev/ttyS0' }),
    makeProfile({ name: 'No-device', flash_device: '' }),
    makeProfile({ name: '/dev/ttyUSB9', flash_device: '/dev/ttyUSB9' }),
  ];

  it('formats the label as profile — device', () => {
    expect(formatDeviceLabel('/dev/ttyUSB0', 'Toolhead')).toBe('Toolhead — /dev/ttyUSB0');
    expect(formatDeviceLabel('/dev/ttyUSB0', undefined)).toBe('/dev/ttyUSB0');
    expect(formatDeviceLabel('can0:aabbccddeeff', 'Trident')).toBe('Trident — can0:aabbccddeeff');
  });

  it('a saved profile names its board with NO selection state', () => {
    expect(profileLabelForDevice(profiles, 'aabbccddeeff')).toBe('Trident');
    expect(profileLabelForDevice(profiles, '/dev/ttyS0')).toBe('Bench');
  });

  it('resolves across CAN spellings (one-key law)', () => {
    expect(profileLabelForDevice(profiles, 'can0:AABBCCDDEEFF')).toBe('Trident');
  });

  it('falls to undefined when no profile owns the device (deleted or never saved)', () => {
    expect(profileLabelForDevice(profiles, '/dev/serial/by-id/usb-new_board-if00')).toBeUndefined();
    expect(profileLabelForDevice([], 'can0:aabbccddeeff')).toBeUndefined();
  });

  it('a device-less profile never lends its name to a device', () => {
    expect(profileLabelForDevice(profiles, '')).toBeUndefined();
    expect(profileLabelForDevice(profiles, '   ')).toBeUndefined();
  });

  it('skips a profile name equal to the device string (no "X — X")', () => {
    expect(profileLabelForDevice(profiles, '/dev/ttyUSB9')).toBeUndefined();
    // The skip law is in formatDeviceLabel itself, so surfaces that
    // resolve the name OUTSIDE profileLabelForDevice (Params/Summary
    // headers via store.profileName) inherit it (round-2 A-2).
    expect(formatDeviceLabel('/dev/ttyUSB9', '/dev/ttyUSB9')).toBe('/dev/ttyUSB9');
    expect(formatDeviceLabel('/dev/ttyUSB9', ' /dev/ttyUSB9 ')).toBe('/dev/ttyUSB9');
  });
});

describe('scanErrorToMessage — one visible message for every scan failure (F7/B-9)', () => {
  it('maps the client-side timeout (AbortSignal DOMException)', () => {
    expect(scanErrorToMessage(new DOMException('timeout', 'TimeoutError')))
      .toBe('Device scan timed out — hit Refresh to try again.');
  });

  it('carries a thrown Error message', () => {
    expect(scanErrorToMessage(new Error('Network request failed')))
      .toBe('Device scan failed: Network request failed');
  });

  it("carries the route's in-band error STRING (200-with-error)", () => {
    // B-7: the scan route answers 200 {candidates: [], error: text} when
    // the checkout cannot resolve — that text IS the visible error.
    expect(scanErrorToMessage('Flash checkout path could not be resolved.'))
      .toBe('Device scan failed: Flash checkout path could not be resolved.');
  });

  it('blank unknowns degrade to the retry prompt', () => {
    expect(scanErrorToMessage(undefined)).toBe('Device scan failed — hit Refresh to try again.');
    expect(scanErrorToMessage(new Error(''))).toBe('Device scan failed — hit Refresh to try again.');
    expect(scanErrorToMessage('   ')).toBe('Device scan failed — hit Refresh to try again.');
  });
});

describe('profileNameForDevice — 1:1 profiles per device (dedupe law)', () => {
  it('dedupes name, name (2), name (3) without overwriting by name', () => {
    expect(profileNameForDevice([], 'Trident')).toBe('Trident');
    expect(profileNameForDevice(['Trident'], 'Trident')).toBe('Trident (2)');
    expect(profileNameForDevice(['Trident', 'Trident (2)'], 'Trident')).toBe('Trident (3)');
    // An unrelated profile never blocks the plain name.
    expect(profileNameForDevice(['Other board'], 'Trident')).toBe('Trident');
  });
});

describe('planProfileSave — the W2 save-path branch (device re-dedupe vs device-less overwrite-by-name)', () => {
  it('device save, no existing profile → create (no overwrite, no delete)', () => {
    const plan = planProfileSave({
      existing: [],
      device: '/dev/ttyUSB0',
      selectedDevicelessName: null,
      draftName: null,
      baseName: '/dev/ttyUSB0',
    });
    expect(plan).toEqual({ mode: 'device', name: '/dev/ttyUSB0', overwrite: false, deleteName: null, blockedByDevice: null, blockedByName: null, matchedName: null, clearsSelection: false });
  });

  it('device save re-matching its own profile → overwrite, nothing deleted', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: '/dev/ttyUSB0', flash_device: '/dev/ttyUSB0' })],
      device: '/dev/ttyUSB0',
      selectedDevicelessName: null,
      draftName: null,
      baseName: '/dev/ttyUSB0',
    });
    expect(plan.mode).toBe('device');
    expect(plan.name).toBe('/dev/ttyUSB0');
    expect(plan.overwrite).toBe(true);
    expect(plan.deleteName).toBeNull();
  });

  it('device save RENAMED → deleteName is the old-named profile (D3 rename law)', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'old', flash_device: '/dev/ttyUSB0' })],
      device: '/dev/ttyUSB0',
      selectedDevicelessName: null,
      draftName: 'new',
      baseName: '/dev/ttyUSB0',
    });
    expect(plan.mode).toBe('device');
    expect(plan.name).toBe('new');
    expect(plan.overwrite).toBe(true);
    expect(plan.deleteName).toBe('old');
    // A-6 surface: the caller sees WHICH profile the device matched (the
    // stale-list gate race is detectable: matchedName null + no draft).
    expect(plan.matchedName).toBe('old');
  });

  it('device-less save with NO selection onto a TAKEN name → refused (round-2 A-1)', () => {
    // The old overwrite-by-name leg double-failed here: typing an
    // existing device-less profile's name without selecting it silently
    // replaced that profile's CONTENTS with this wizard state. The
    // unified law: a device-less save may overwrite ONLY the selected
    // profile edited in place — any other holder of the name blocks.
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'bench', flash_device: '' })],
      device: '',
      selectedDevicelessName: null,
      draftName: 'bench',
      baseName: 'flash',
    });
    expect(plan).toEqual({ mode: 'deviceless', name: 'bench', overwrite: false, deleteName: null, blockedByDevice: null, blockedByName: makeProfile({ name: 'bench', flash_device: '' }), matchedName: null, clearsSelection: false });
  });

  it('device-less save with NO selection onto a FREE name → plain create', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'bench', flash_device: '' })],
      device: '',
      selectedDevicelessName: null,
      draftName: 'workbench',
      baseName: 'flash',
    });
    expect(plan).toEqual({ mode: 'deviceless', name: 'workbench', overwrite: false, deleteName: null, blockedByDevice: null, blockedByName: null, matchedName: null, clearsSelection: false });
  });

  it('the block compares TRIMMED (draft "B " editing "B" is an edit, not a rename)', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'bench', flash_device: '' })],
      device: '',
      selectedDevicelessName: 'bench',
      draftName: 'bench  ',
      baseName: 'flash',
    });
    expect(plan.blockedByName).toBeNull();
    expect(plan.overwrite).toBe(true);
    expect(plan.deleteName).toBeNull(); // name unchanged → nothing to delete
  });

  it('device-less save NEVER dedupes — a same-name save overwrites, not " (2)"', () => {
    const plan = planProfileSave({
      existing: [
        makeProfile({ name: 'bench', flash_device: '' }),
        makeProfile({ name: 'bench (2)', flash_device: '' }),
      ],
      device: '',
      selectedDevicelessName: 'bench',
      draftName: null,
      baseName: 'flash',
    });
    expect(plan.name).toBe('bench');
    expect(plan.overwrite).toBe(true);
  });

  it('editing a selected device-less profile → overwrite its own name, no rename', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'bench', flash_device: '' })],
      device: '',
      selectedDevicelessName: 'bench',
      draftName: null,
      baseName: 'flash',
    });
    expect(plan.mode).toBe('deviceless');
    expect(plan.name).toBe('bench');
    expect(plan.overwrite).toBe(true);
    expect(plan.deleteName).toBeNull();
    // No device typed → the profile STAYS device-less; the selection
    // stands (the card list keeps it selected for the next edit).
    expect(plan.clearsSelection).toBe(false);
  });

  it('renaming a device-less profile → deleteName is the OLD name', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'bench', flash_device: '' })],
      device: '',
      selectedDevicelessName: 'bench',
      draftName: 'workbench',
      baseName: 'flash',
    });
    expect(plan.name).toBe('workbench');
    expect(plan.overwrite).toBe(false);
    expect(plan.deleteName).toBe('bench');
  });

  it('re-key (device-less profile + typed device) → STILL device-less branch, overwrite by name', () => {
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'bench', flash_device: '' })],
      device: '/dev/ttyUSB0',
      selectedDevicelessName: 'bench',
      draftName: null,
      baseName: '/dev/ttyUSB0',
    });
    expect(plan.mode).toBe('deviceless');
    expect(plan.name).toBe('bench');
    expect(plan.overwrite).toBe(true);
    expect(plan.deleteName).toBeNull();
    // Re-key law: after this save the profile OWNS a device — the
    // device-less selection is stale and the caller must drop it (A-2,
    // round-2 review: a stale selection makes the next Device-Next
    // treat the edited profile as its OWN re-key conflict, and [Keep]
    // would delete the config in hand).
    expect(plan.clearsSelection).toBe(true);
  });

  it('device-less save named after a DEVICE-keyed profile → REFUSED (never clobber the board profile)', () => {
    // A-1 (round-2 review, HIGH): the by-name overwrite law is for
    // device-less profiles. A name OWNED by a device-keyed profile is
    // not this branch to overwrite — saving would blank that board's
    // flash_device (D3). Refuse; the caller surfaces a rename prompt.
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'Trident', flash_device: 'can0:aabbccddeeff' })],
      device: '',
      selectedDevicelessName: null,
      draftName: 'Trident',
      baseName: 'flash',
    });
    expect(plan.blockedByDevice?.name).toBe('Trident');
    expect(plan.overwrite).toBe(false);
    expect(plan.deleteName).toBeNull();
  });

  it('renaming a device-less profile ONTO a device-profile name → REFUSED, old name survives', () => {
    // The refusal must also withhold the rename-delete: a refused save
    // writes and deletes NOTHING.
    const plan = planProfileSave({
      existing: [
        makeProfile({ name: 'bench', flash_device: '' }),
        makeProfile({ name: 'pi', flash_device: '/dev/ttyUSB0' }),
      ],
      device: '',
      selectedDevicelessName: 'bench',
      draftName: 'pi',
      baseName: 'flash',
    });
    expect(plan.blockedByDevice?.name).toBe('pi');
    expect(plan.overwrite).toBe(false);
    expect(plan.deleteName).toBeNull();
  });

  it('a device-less save whose name is free → not blocked (the by-name overwrite stands)', () => {
    // Guards against over-blocking: the refusal is for device-KEYED
    // owners only — a free name saves as usual, rename-delete included.
    const plan = planProfileSave({
      existing: [
        makeProfile({ name: 'bench', flash_device: '' }),
        makeProfile({ name: 'pi', flash_device: '/dev/ttyUSB0' }),
      ],
      device: '',
      selectedDevicelessName: 'bench',
      draftName: 'workbench',
      baseName: 'flash',
    });
    expect(plan.blockedByDevice).toBeNull();
    expect(plan.name).toBe('workbench');
    expect(plan.overwrite).toBe(false);
    expect(plan.deleteName).toBe('bench');
  });

  it("device-less RENAME onto another device-less profile's name → REFUSED (F3)", () => {
    // The clobber the rename leg missed: renaming A onto B's name used
    // to fall into overwrite-by-name — B's contents destroyed, then A
    // deleted as the rename source. Refused like the device-keyed case;
    // nothing writes, nothing deletes.
    const plan = planProfileSave({
      existing: [
        makeProfile({ name: 'A', flash_device: '' }),
        makeProfile({ name: 'B', flash_device: '' }),
      ],
      device: '',
      selectedDevicelessName: 'A',
      draftName: 'B',
      baseName: 'flash',
    });
    expect(plan.blockedByName?.name).toBe('B');
    expect(plan.overwrite).toBe(false);
    expect(plan.deleteName).toBeNull();
  });

  it('device-less edit-in-place keeps overwrite-by-name (rename block is rename-only)', () => {
    // Over-blocking guard: saving under the SELECTED name is the edit
    // case the by-name law always allowed — no block, no delete.
    const plan = planProfileSave({
      existing: [makeProfile({ name: 'B', flash_device: '' })],
      device: '',
      selectedDevicelessName: 'B',
      draftName: 'B',
      baseName: 'flash',
    });
    expect(plan.blockedByName).toBeNull();
    expect(plan.overwrite).toBe(true);
    expect(plan.deleteName).toBeNull();
  });

  it('device-keyed owner still wins the block (blockedByDevice precedence)', () => {
    // Name owned by a DEVICE-keyed profile: that refusal names the
    // device; blockedByName stays empty (one error per save).
    const plan = planProfileSave({
      existing: [
        makeProfile({ name: 'A', flash_device: '' }),
        makeProfile({ name: 'B', flash_device: '/dev/ttyUSB0' }),
      ],
      device: '',
      selectedDevicelessName: 'A',
      draftName: 'B',
      baseName: 'flash',
    });
    expect(plan.blockedByDevice?.name).toBe('B');
    expect(plan.blockedByName).toBeNull();
  });
});

describe('resolveProfileSaveName — editable profile name over the dedupe law', () => {
  it('keeps the matched profile name when the user did not rename', () => {
    // The matched name lives in existingNames but must NOT dedupe
    // against itself — editing without renaming keeps the name.
    expect(resolveProfileSaveName({
      existingNames: ['Trident'], matchedName: 'Trident', baseName: 'can0:aabbccddeeff',
    })).toBe('Trident');
  });

  it('falls back to the derived base (deduped) when no profile matched', () => {
    expect(resolveProfileSaveName({
      existingNames: ['Trident'], matchedName: null, baseName: 'Trident',
    })).toBe('Trident (2)');
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: null, baseName: 'Toolhead',
    })).toBe('Toolhead');
  });

  it('honours a typed draft', () => {
    expect(resolveProfileSaveName({
      existingNames: ['Trident'], matchedName: null, baseName: 'can0:aabbccddeeff', draftName: 'Toolhead',
    })).toBe('Toolhead');
  });

  it('dedupes a draft colliding with ANOTHER profile — never a silent overwrite', () => {
    expect(resolveProfileSaveName({
      existingNames: ['Other'], matchedName: null, baseName: 'base', draftName: 'Other',
    })).toBe('Other (2)');
  });

  it('a draft equal to the matched name is not a collision (no suffix bump)', () => {
    expect(resolveProfileSaveName({
      existingNames: ['Trident'], matchedName: 'Trident', baseName: 'base', draftName: 'Trident',
    })).toBe('Trident');
  });

  it('whitespace-only draft falls back to matched/base', () => {
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: 'Trident', baseName: 'base', draftName: '   ',
    })).toBe('Trident');
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: null, baseName: 'Trident', draftName: null,
    })).toBe('Trident');
    // The clear-profile flow blanks the draft to '' — it must resolve
    // exactly like an untouched field (matched name first, then base).
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: 'Trident', baseName: 'base', draftName: '',
    })).toBe('Trident');
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: null, baseName: 'Trident', draftName: '',
    })).toBe('Trident');
  });

  it('trims the draft (mirrors the backend strip)', () => {
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: null, baseName: 'base', draftName: '  Toolhead  ',
    })).toBe('Toolhead');
  });

  it('an empty base still yields a non-empty name (backend rejects blanks)', () => {
    expect(resolveProfileSaveName({
      existingNames: [], matchedName: null, baseName: '',
    })).toBe('flash');
  });
});

describe('stepRowsFromStatus', () => {
  it('maps backend rows and inserts the derived flash_successful row', () => {
    const status = makeStatus({
      running: true,
      steps: [
        { id: 'stopping_klipper', label: 'Stopping Klipper', state: 'done' },
        { id: 'building_firmware', label: 'Building firmware', state: 'done' },
        { id: 'flashing_board', label: 'Flashing board', state: 'running' },
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'pending' },
        { id: 'klipper_running', label: 'Klipper running', state: 'pending' },
      ],
    });
    const rows = stepRowsFromStatus(status);
    expect(rows.map((row) => row.id)).toEqual([
      'stopping_klipper', 'building_firmware', 'flashing_board',
      'flash_successful', 'starting_klipper', 'klipper_running',
    ]);
    // While running, the mirror row is pending — it must never run ahead
    // of the finalized result.
    expect(rows.find((row) => row.id === 'flash_successful')?.state).toBe('pending');
    expect(rows.find((row) => row.id === 'flashing_board')?.state).toBe('running');
  });

  it('mirrors the finalized result into flash_successful — success AND failure', () => {
    const success = makeStatus({
      running: false,
      result: { success: true } as NativeFlashJobStatus['result'],
      steps: [
        { id: 'flashing_board', label: 'Flashing board', state: 'done' },
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'running' },
      ],
    });
    expect(stepRowsFromStatus(success).find((row) => row.id === 'flash_successful')?.state).toBe('done');

    const failure = makeStatus({
      running: false,
      result: { success: false } as NativeFlashJobStatus['result'],
      steps: [{ id: 'flashing_board', label: 'Flashing board', state: 'failed' }],
    });
    expect(stepRowsFromStatus(failure).find((row) => row.id === 'flash_successful')?.state).toBe('failed');
  });

  it('never hides a skipped row (klipper_running attention passes through)', () => {
    const status = makeStatus({
      running: false,
      result: { success: true } as NativeFlashJobStatus['result'],
      steps: [
        { id: 'flashing_board', label: 'Flashing board', state: 'done' },
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'done' },
        { id: 'klipper_running', label: 'Klipper running', state: 'attention' },
      ],
    });
    expect(stepRowsFromStatus(status).find((row) => row.id === 'klipper_running')?.state).toBe('attention');
  });

  it('enforces the monotonic display cursor (the T6 fix)', () => {
    // A row that matched zero commands could sit 'pending' AFTER a done
    // row; the fixed rule renders everything before the advanced cursor
    // as skipped, never stuck pending.
    const status = makeStatus({
      steps: [
        { id: 'weird_gap', label: 'Zero-command row', state: 'pending' },
        { id: 'flashing_board', label: 'Flashing board', state: 'done' },
      ],
    });
    const rows = stepRowsFromStatus(status);
    expect(rows[0].state).toBe('skipped');
    expect(rows.find((row) => row.id === 'flashing_board')?.state).toBe('done');
  });

  it('returns no rows for a missing status', () => {
    expect(stepRowsFromStatus(null)).toEqual([]);
    expect(stepRowsFromStatus(makeStatus({ steps: undefined }))).toEqual([]);
  });

  it('cascades a failed row downstream — later pending rows render grey – (cancelled), not empty circles', () => {
    // Cliff 2026-12-16: with "Entering bootloader" failed, "Flashing board"
    // sat as an empty circle as if it were next in line. It never got to
    // run — that is the grey – treatment; the red × stays on the row that
    // actually stopped the plan.
    const failure = makeStatus({
      running: false,
      result: { success: false } as NativeFlashJobStatus['result'],
      steps: [
        { id: 'building_firmware', label: 'Building firmware', state: 'done' },
        { id: 'entering_bootloader', label: 'Entering bootloader', state: 'failed' },
        { id: 'flashing_board', label: 'Flashing board', state: 'pending' },
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'pending' },
        { id: 'klipper_running', label: 'Klipper running', state: 'pending' },
      ],
    });
    const rows = stepRowsFromStatus(failure);
    expect(rows.find((row) => row.id === 'building_firmware')?.state).toBe('done');
    expect(rows.find((row) => row.id === 'entering_bootloader')?.state).toBe('failed');
    expect(rows.find((row) => row.id === 'flashing_board')?.state).toBe('cancelled');
    expect(rows.find((row) => row.id === 'flash_successful')?.state).toBe('failed');
    expect(rows.find((row) => row.id === 'starting_klipper')?.state).toBe('cancelled');
    expect(rows.find((row) => row.id === 'klipper_running')?.state).toBe('cancelled');
  });

  it('a cancelled row cascades the same way (cleanup rows that still ran keep their own state)', () => {
    const status = makeStatus({
      running: false,
      result: { success: false } as NativeFlashJobStatus['result'],
      steps: [
        { id: 'flashing_board', label: 'Flashing board', state: 'cancelled' },
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'done' },
        { id: 'klipper_running', label: 'Klipper running', state: 'pending' },
      ],
    });
    const rows = stepRowsFromStatus(status);
    expect(rows.find((row) => row.id === 'starting_klipper')?.state).toBe('done');
    expect(rows.find((row) => row.id === 'klipper_running')?.state).toBe('cancelled');
  });

  it('never cascades a running job — downstream pending rows stay honest empty circles', () => {
    const status = makeStatus({
      running: true,
      steps: [
        { id: 'building_firmware', label: 'Building firmware', state: 'done' },
        { id: 'flashing_board', label: 'Flashing board', state: 'running' },
        { id: 'starting_klipper', label: 'Starting Klipper', state: 'pending' },
      ],
    });
    const rows = stepRowsFromStatus(status);
    expect(rows.find((row) => row.id === 'starting_klipper')?.state).toBe('pending');
    expect(rows.find((row) => row.id === 'flash_successful')?.state).toBe('pending');
  });
});

describe('commandLogView — D6 log-source precedence (pins FirmwareDialog liveLog ?? commandResult?.log)', () => {
  it('while running, streams the joined live tail', () => {
    expect(commandLogView({ running: true, liveTail: ['$ make', 'gcc ...'], result: null }))
      .toBe('$ make\ngcc ...');
  });

  it('after finish, the FINALIZED full log wins over the stale tail', () => {
    expect(commandLogView({
      running: false,
      liveTail: ['last', '200', 'lines'],
      result: { log: 'the complete job log\nwith every line' } as NativeFlashJobStatus['result'],
    })).toBe('the complete job log\nwith every line');
  });

  it('returns null when neither source has content (fold renders the empty state)', () => {
    expect(commandLogView({ running: true, liveTail: [], result: null })).toBeNull();
    expect(commandLogView({ running: false, liveTail: [], result: null })).toBeNull();
    expect(commandLogView({ running: false, liveTail: [], result: { log: '' } as NativeFlashJobStatus['result'] })).toBeNull();
  });

  it('falls back to the tail when a finished job carries no finalized result yet', () => {
    // The one-poll race between running=false and result arriving — the
    // tail keeps the output on screen instead of flashing the empty state.
    expect(commandLogView({ running: false, liveTail: ['$ make'], result: null })).toBe('$ make');
  });
});

describe('downloadableArtifacts — the post-build download list (Cliff 2026-12-15)', () => {
  function makeArtifact(overrides: Partial<NativeFlashArtifact>): NativeFlashArtifact {
    return {
      name: 'klipper.bin',
      path: `/home/pi/klipper/out/${overrides.name ?? 'klipper.bin'}`,
      size: 44508,
      modified: 1797332177,
      ...overrides,
    };
  }

  it('lists BOTH flashable formats — no single "primary" guess', () => {
    const list = downloadableArtifacts([
      makeArtifact({ name: 'klipper.bin' }),
      makeArtifact({ name: 'klipper.uf2', size: 88064, modified: 1797332178 }),
    ]);
    expect(list.map((a) => a.name)).toEqual(['klipper.uf2', 'klipper.bin']);
  });

  it('never offers a debug ELF — it is not flashable firmware', () => {
    const list = downloadableArtifacts([
      makeArtifact({ name: 'klipper.elf', size: 1435444 }),
      makeArtifact({ name: 'klipper.bin' }),
    ]);
    expect(list.map((a) => a.name)).toEqual(['klipper.bin']);
  });

  it('THE STALE-FAMILY CASE: a months-old .uf2 cannot lead the list ahead of the file this build produced', () => {
    // ~/klipper/out reality on an STM32F446 checkout: klipper.uf2 from the
    // Aug-16 Pico test, klipper.bin from today's build. Newest first puts the
    // current firmware in front and leaves the stale one downloadable below.
    const list = downloadableArtifacts([
      makeArtifact({ name: 'klipper.uf2', modified: 1786907983 }),
      makeArtifact({ name: 'klipper.bin', modified: 1797332177 }),
      makeArtifact({ name: 'klipper.elf', size: 1435444, modified: 1797332177 }),
    ]);
    expect(list.map((a) => a.name)).toEqual(['klipper.bin', 'klipper.uf2']);
  });

  it('THE SAME TRAP ON KATAPULT: rebuilding the F042 after a Pico build lists all images, fresh ones first', () => {
    // ~/katapult/out after Katapult is built for an RP2040 part and then
    // rebuilt for stm32f042x6 without cleaning — the backend table crowns
    // katapult.uf2 (priority 0) over katapult.bin (priority 2), exactly the
    // klipper case. The ELF is noise; both .bin images are real choices.
    const list = downloadableArtifacts([
      makeArtifact({ name: 'katapult.uf2', modified: 1786907983 }),
      makeArtifact({ name: 'katapult.withclear.uf2', modified: 1786907983 }),
      makeArtifact({ name: 'katapult.bin', modified: 1797332177 }),
      makeArtifact({ name: 'canboot.bin', modified: 1797332177 }),
      makeArtifact({ name: 'katapult.elf', size: 617872, modified: 1797332177 }),
    ]);
    expect(list.map((a) => a.name)).toEqual(['canboot.bin', 'katapult.bin', 'katapult.uf2', 'katapult.withclear.uf2']);
    expect(builtArtifactName({ artifacts: list, primary_artifact: { name: 'katapult.uf2', path: '/o/katapult.uf2', size: 1, modified: 1786907983 } })).toBe('canboot.bin');
  });

  it('keeps every flashable format Klipper emits (.bin / .uf2 / .hex)', () => {
    const list = downloadableArtifacts([
      makeArtifact({ name: 'klipper.elf.hex', modified: 100 }),
      makeArtifact({ name: 'ar100.bin', modified: 100 }),
      makeArtifact({ name: 'pru0.elf', size: 999, modified: 100 }),
    ]);
    expect(list.map((a) => a.name)).toEqual(['ar100.bin', 'klipper.elf.hex']);
  });

  it('is deterministic on equal mtimes (name ascending, never list order)', () => {
    const list = downloadableArtifacts([
      makeArtifact({ name: 'katapult.withclear.uf2', modified: 500 }),
      makeArtifact({ name: 'canboot.bin', modified: 500 }),
      makeArtifact({ name: 'katapult.bin', modified: 500 }),
    ]);
    expect(list.map((a) => a.name)).toEqual(['canboot.bin', 'katapult.bin', 'katapult.withclear.uf2']);
  });

  it('empty / missing input is an empty list, never an error', () => {
    expect(downloadableArtifacts([])).toEqual([]);
    expect(downloadableArtifacts(undefined as unknown as NativeFlashArtifact[])).toEqual([]);
  });
});

describe('builtArtifactName — what the build-complete message names (same law as the list)', () => {
  const bin: NativeFlashArtifact = { name: 'klipper.bin', path: '/o/klipper.bin', size: 44508, modified: 1797332177 };
  const staleUf2: NativeFlashArtifact = { name: 'klipper.uf2', path: '/o/klipper.uf2', size: 88064, modified: 1786907983 };

  it('names the file THIS build wrote, not the stale cross-family .uf2 the priority table crowns', () => {
    expect(builtArtifactName({ artifacts: [staleUf2, bin], primary_artifact: staleUf2 })).toBe('klipper.bin');
  });

  it('falls back to the primary only when nothing carries a flashable suffix', () => {
    const elf: NativeFlashArtifact = { name: 'klipper.elf', path: '/o/klipper.elf', size: 1435444, modified: 1797332177 };
    expect(builtArtifactName({ artifacts: [elf], primary_artifact: elf })).toBe('klipper.elf');
    expect(builtArtifactName({ artifacts: [], primary_artifact: staleUf2 })).toBe('klipper.uf2');
  });

  it('empty / missing result is null (the message says "Build completed in …")', () => {
    expect(builtArtifactName({ artifacts: [], primary_artifact: null })).toBeNull();
    expect(builtArtifactName(null)).toBeNull();
    expect(builtArtifactName(undefined)).toBeNull();
  });
});

describe('buildWizardProfilePayload', () => {
  function makeField(overrides: Partial<NativeFlashField>): NativeFlashField {
    return {
      id: 'FIELD',
      kind: 'bool',
      symbol: 'FIELD',
      prompt: 'Field',
      value: 'n',
      help: '',
      menu_path: ['Menu'],
      assignable: [],
      ...overrides,
    };
  }

  it('names the profile, keys the device, and carries assignments', () => {
    const payload = buildWizardProfilePayload({
      name: 'Trident (2)',
      target: 'katapult',
      checkoutPath: '/home/pi/katapult',
      flashDevice: 'can0:aabbccddeeff',
      flashMethod: 'flashtool',
      assignmentValues: { MCU: 'stm32f446' },
      knownFields: {
        MCU: makeField({ id: 'MCU', kind: 'string', symbol: 'MCU', value: 'stm32f446' }),
      },
      stickyAssignments: [{ symbol: 'MACH_STM32F446', value: 'y' }],
    });
    expect(payload).toEqual({
      version: 1,
      name: 'Trident (2)',
      target: 'katapult',
      checkout_path: '/home/pi/katapult',
      flash_device: 'can0:aabbccddeeff',
      flash_method: 'flashtool',
      assignments: [
        { symbol: 'MACH_STM32F446', value: 'y' },
        { symbol: 'MCU', value: 'stm32f446' },
      ],
    });
  });

  it('fields WIN over sticky assignments (reuse law — precedence pinned by flashPanel tests)', () => {
    const payload = buildWizardProfilePayload({
      name: 'X',
      target: 'klipper',
      checkoutPath: '/home/pi/klipper',
      flashDevice: '/dev/ttyUSB0',
      flashMethod: 'make_flash',
      assignmentValues: { MACH_AVR: 'n' },
      knownFields: { MACH_AVR: makeField({ id: 'MACH_AVR', symbol: 'MACH_AVR' }) },
      stickyAssignments: [{ symbol: 'MACH_AVR', value: 'y' }],
    });
    expect(payload.assignments).toEqual([{ symbol: 'MACH_AVR', value: 'n' }]);
  });
});
