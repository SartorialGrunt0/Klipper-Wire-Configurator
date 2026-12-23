/**
 * flashFirmware — pure helpers for the flash wizard's firmware-version
 * surface (plan Task 2.1). Laws pinned here:
 * - colour tokens ONLY: never structural classes, never a `disabled:` class
 *   (StepSummary owns its disabled arm);
 * - the single-enum law: the chip never says newer/older/behind/ahead —
 *   only that a version DIFFERS;
 * - D7: unknown shows NOTHING version-wise.
 */
import { describe, expect, it, vi, afterEach } from 'vitest';

import {
  boardStatusChip,
  culpritDisplayNames,
  findBoardRow,
  firmwareCandidateValues,
  firmwareCandidateValuesFromScans,
  firmwareToolbarSeverity,
  firmwareVerdictsPending,
  getFirmwareStatusButtonClass,
  deviceNeedsAttention,
  deviceVersionLabel,
  pollKlipperAfterFlash,
  syncAffordanceLabel,
} from '../flashFirmware';
import type { FirmwareBoardRow, FirmwareStatusPayload } from '../../services/api';
import { getSaveButtonClass } from '../saveButtonClass';
import type { ValidationResult } from '../../types/config';

const row = (over: Partial<FirmwareBoardRow> = {}): FirmwareBoardRow => ({
  device: '/dev/ttyACM0',
  mcu_name: 'mcu',
  verdict: 'up_to_date',
  mcu_version: '29d4ec2',
  severity: 'green',
  note: null,
  deprecations: [],
  ...over,
});

describe('getFirmwareStatusButtonClass — the Save button vocabulary, on the toolbar', () => {
  it('maps severities to the EXACT classes the Save button uses', () => {
    // Shared vocabulary for warning/error — the strings are the save
    // button's, verbatim. GREEN is the deliberate asymmetry (Cliff 2026-12):
    // "everything up to date" must NOT paint the actionable dirty-green the
    // Save button uses for "there are changes", so it renders neutral.
    expect(getFirmwareStatusButtonClass('green')).toBe(
      'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]',
    );
    expect(getFirmwareStatusButtonClass('yellow')).toBe(
      'bg-[var(--color-warning)] text-[var(--color-on-warning)] hover:opacity-90',
    );
    expect(getFirmwareStatusButtonClass('red')).toBe(
      'bg-[var(--color-danger-strong)] text-white hover:bg-[var(--color-danger-hover)]',
    );
  });

  it('the vocabulary IS the Save button function\'s output, per state', () => {
    // Drift law: if saveButtonClass.ts ever repaints, the equivalence test
    // here goes red — the BUTTON_COLORS copy may not rot silently.
    const warn: ValidationResult = {
      has_errors: false, has_warnings: true,
      errors: [{ severity: 'warning', section: 's', param: 'p', message: 'm', line_number: 1 }],
    };
    const err: ValidationResult = {
      has_errors: true, has_warnings: false,
      errors: [{ severity: 'error', section: 's', param: 'p', message: 'm', line_number: 1 }],
    };
    expect(getFirmwareStatusButtonClass(null)).toBe(getSaveButtonClass(false, {}));
    expect(getFirmwareStatusButtonClass('neutral')).toBe(getSaveButtonClass(false, {}));
    // green = up-to-date = nothing-to-do grey, NOT Save's dirty-green (see above).
    expect(getFirmwareStatusButtonClass('green')).toBe(getSaveButtonClass(false, {}));
    expect(getFirmwareStatusButtonClass('green')).not.toBe(getSaveButtonClass(true, {}));
    expect(getFirmwareStatusButtonClass('yellow')).toBe(getSaveButtonClass(true, { a: warn }));
    expect(getFirmwareStatusButtonClass('red')).toBe(getSaveButtonClass(true, { a: err }));
  });

  it('a check that never ran is the Save button\'s resting grey — never green', () => {
    expect(getFirmwareStatusButtonClass(null)).toContain('color-bg-tertiary');
    expect(getFirmwareStatusButtonClass('neutral')).toContain('color-bg-tertiary');
  });

  it('emits colour tokens only — no structure, no disabled arm', () => {
    for (const severity of ['red', 'yellow', 'green', 'neutral', null] as const) {
      const cls = getFirmwareStatusButtonClass(severity);
      expect(cls).not.toContain('disabled:');
      expect(cls).not.toContain('px-');
      expect(cls).not.toContain('rounded');
    }
  });
});

describe('deviceVersionLabel / syncAffordanceLabel / boardStatusChip', () => {
  it('shows the board version when it resolved', () => {
    expect(deviceVersionLabel(row())).toBe('29d4ec2');
    expect(deviceVersionLabel(row({ verdict: 'differs', mcu_version: '9a0b1c2' }))).toBe('9a0b1c2');
  });

  it('shows NOTHING version-wise when the version is unknown (D7)', () => {
    expect(deviceVersionLabel(row({ verdict: 'unknown', mcu_version: '' }))).toBe('');
    expect(boardStatusChip(row({ verdict: 'unknown', mcu_version: '', severity: 'neutral' }))).toBeNull();
    expect(syncAffordanceLabel(row({ verdict: 'unknown', mcu_version: '', severity: 'neutral' }), '29d4ec2')).toBe('');
  });

  it('names the sync affordance directionally: sync to the HOST version', () => {
    const label = syncAffordanceLabel(row({ verdict: 'differs', mcu_version: '9a0b1c2', severity: 'yellow' }), '29d4ec2');
    expect(label).toContain('sync');
    expect(label).toContain('29d4ec2');
    expect(label.toLowerCase()).not.toMatch(/newer|older|behind|ahead/);
  });

  it('the chip never claims newer or older — only differs / up to date', () => {
    for (const r of [
      row({ severity: 'green' }),
      row({ verdict: 'differs', mcu_version: '9a0b1c2', severity: 'yellow' }),
      row({ verdict: 'differs', mcu_version: '9a0b1c2', severity: 'red' }),
    ]) {
      const chip = boardStatusChip(r);
      expect(chip).not.toBeNull();
      expect(chip!.label.toLowerCase()).not.toMatch(/newer|older|behind|ahead/);
    }
    expect(boardStatusChip(row())!.label.toLowerCase()).toContain('up to date');
    expect(boardStatusChip(row({ verdict: 'differs', mcu_version: '9a0b1c2', severity: 'red' }))).toBeTruthy();
  });

  it('deviceNeedsAttention is true exactly for red/yellow rows', () => {
    expect(deviceNeedsAttention(row({ severity: 'red' }))).toBe(true);
    expect(deviceNeedsAttention(row({ severity: 'yellow', verdict: 'differs' }))).toBe(true);
    expect(deviceNeedsAttention(row({ severity: 'green' }))).toBe(false);
    expect(deviceNeedsAttention(row({ severity: 'neutral', verdict: 'unknown' }))).toBe(false);
  });
});

describe('pollKlipperAfterFlash — 1 s x 20, early-exit on error, exhausted ≠ unknown', () => {
  afterEach(() => {
    vi.useRealTimers();
  });

  async function run(fetchState: () => Promise<{ state: string }>, triesToAdvance: number) {
    vi.useFakeTimers();
    const promise = pollKlipperAfterFlash(fetchState);
    for (let i = 0; i < triesToAdvance + 2 && i < 40; i += 1) {
      await vi.advanceTimersByTimeAsync(1000);
    }
    return await promise;
  }

  it('resolves ready once klippy is back', async () => {
    let calls = 0;
    const outcome = await run(async () => {
      calls += 1;
      return { state: calls >= 3 ? 'ready' : 'startup' };
    }, 3);
    expect(outcome).toBe('ready');
    expect(calls).toBe(3);
  });

  it('aborts early when klippy comes up in state=error (severity must render now, not at try 20)', async () => {
    let calls = 0;
    const outcome = await run(async () => {
      calls += 1;
      return { state: calls >= 2 ? 'error' : 'startup' };
    }, 20);
    expect(outcome).toBe('error');
    // Never polled past the error.
    expect(calls).toBe(2);
  });

  it('reports exhausted after the 20 s budget, never silently unknown', async () => {
    let calls = 0;
    const outcome = await run(async () => {
      calls += 1;
      return { state: 'startup' };
    }, 30);
    expect(outcome).toBe('exhausted');
    expect(calls).toBe(20);
  });
});


describe('findBoardRow / firmwareCandidateValues — the join + the payload contract', () => {
  const payload = (boards: FirmwareBoardRow[]): FirmwareStatusPayload => ({
    host_version: '29d4ec2',
    severity: 'yellow',
    error: null,
    culprit: [],
    boards,
    target: 'klipper',
    config_error: null,
  });

  it('joins a card to its row through the CAN key mirror (can0:<uuid> ≡ <uuid>)', () => {
    const boards = [row({ device: 'can0:4d426c524230' })];
    expect(findBoardRow(payload(boards), '4D426C524230')).not.toBeNull();
    expect(findBoardRow(payload(boards), 'can1:4d426c524230')).toBeNull();
    expect(findBoardRow(payload(boards), '/dev/ttyUSB7')).toBeNull();
    expect(findBoardRow(null, '/dev/ttyACM0')).toBeNull();
  });

  it('sends only DEDUPED SCANNED device values — static keywords would forge unknown rows', () => {
    const panels = {
      klipper: {
        scannedDeviceCandidates: [
          { value: '/dev/ttyACM0', label: 'ttyACM0' },
          { value: 'can0:aabbccddeeff', label: 'CAN' },
        ],
      },
      katapult: {
        // Duplicate spelling of the CAN board — must fold to one value.
        scannedDeviceCandidates: [{ value: 'AABBCCDDEEFF', label: 'CAN bare' }],
      },
    } as unknown as Parameters<typeof firmwareCandidateValues>[0];
    expect(firmwareCandidateValues(panels)).toEqual(['/dev/ttyACM0', 'can0:aabbccddeeff']);
  });
});


describe('firmwareToolbarSeverity — worst of the two panels, honest silence', () => {
  const payloadWith = (
    severity: 'red' | 'yellow' | 'green' | 'neutral',
    over: Partial<FirmwareStatusPayload> = {},
  ): FirmwareStatusPayload => ({
    host_version: '29d4ec2',
    severity,
    error: null,
    culprit: [],
    boards: [],
    target: 'klipper',
    config_error: null,
    ...over,
  });

  it('red outranks yellow outranks green outranks neutral', () => {
    expect(firmwareToolbarSeverity(payloadWith('red'), payloadWith('green'))).toBe('red');
    expect(firmwareToolbarSeverity(payloadWith('green'), payloadWith('yellow'))).toBe('yellow');
    expect(firmwareToolbarSeverity(payloadWith('neutral'), payloadWith('green'))).toBe('green');
    expect(firmwareToolbarSeverity(payloadWith('neutral'), payloadWith('neutral'))).toBe('neutral');
  });

  it('a panel that never answered is silent, not alarming', () => {
    expect(firmwareToolbarSeverity(null, payloadWith('green'))).toBe('green');
    expect(firmwareToolbarSeverity(payloadWith('yellow'), null)).toBe('yellow');
    expect(firmwareToolbarSeverity(null, null)).toBeNull();
  });

  it('a degraded panel never drowns out a panel with facts', () => {
    // A backend-side probe failure reads neutral (the severity law keeps
    // error facts out of the button's input); severity is the ONLY input.
    expect(firmwareToolbarSeverity(payloadWith('neutral', { error: 'connect' }), payloadWith('green'))).toBe('green');
    expect(firmwareToolbarSeverity(payloadWith('yellow'), payloadWith('neutral', { error: 'protocol' }))).toBe('yellow');
  });
});

describe('firmwareCandidateValuesFromScans — the boot probe candidates', () => {
  it('dedupes device strings across targets by device key', () => {
    const values = firmwareCandidateValuesFromScans([
      { candidates: [{ value: 'can0:f3cc6f667348', label: 'can0:f3cc6f667348' }, { value: '/dev/serial/by-id/usb-A-if00', label: '/dev/serial/by-id/usb-A-if00' }] },
      { candidates: [{ value: 'f3cc6f667348', label: 'f3cc6f667348' }, { value: 'can1:aa55aa55aa55', label: 'can1:aa55aa55aa55' }] },
    ]);
    // bare UUID ≡ can0: spelling (the key mirror); can1: is a DIFFERENT
    // device and must stay.
    expect(values).toEqual(['can0:f3cc6f667348', '/dev/serial/by-id/usb-A-if00', 'can1:aa55aa55aa55']);
  });

  it('a target whose scan failed contributes nothing and breaks nothing', () => {
    const values = firmwareCandidateValuesFromScans([
      null,
      { candidates: [{ value: '/dev/serial/by-id/usb-B-if00', label: '/dev/serial/by-id/usb-B-if00' }] },
    ]);
    expect(values).toEqual(['/dev/serial/by-id/usb-B-if00']);
  });

  it('blank values are dropped', () => {
    expect(firmwareCandidateValuesFromScans([{ candidates: [{ value: '  ', label: '  ' }] }])).toEqual([]);
  });
});

describe('deviceNeedsAttention — the card label gate', () => {
  it('flags exactly the red/yellow severities', () => {
    expect(deviceNeedsAttention(row({ severity: 'red', verdict: 'differs' }))).toBe(true);
    expect(deviceNeedsAttention(row({ severity: 'yellow', verdict: 'differs' }))).toBe(true);
    expect(deviceNeedsAttention(row({ severity: 'green', verdict: 'up_to_date' }))).toBe(false);
    expect(deviceNeedsAttention(row({ severity: 'neutral', verdict: 'unknown' }))).toBe(false);
    expect(deviceNeedsAttention(row({ severity: 'neutral' }))).toBe(false);
  });
});

describe('firmwareVerdictsPending — the Device step holds cards until verdicts settle', () => {
  // The grey→yellow flash: candidates used to paint the moment the scan
  // landed, then REPAINT a beat later when the version check resolved.
  // The list now waits on the check, exactly like the saved-profile
  // sections wait on the scan (Cliff, round-6 dogfood).
  it('pends before the first check has any result at all', () => {
    expect(firmwareVerdictsPending({ payload: null, error: null })).toBe(true);
  });
  it('pends for a scan-settled panel whose fetch has not landed', () => {
    expect(firmwareVerdictsPending({ payload: null, error: null, loading: true })).toBe(true);
  });
  it('is NOT pending once a payload settles — even stale (refresh keeps cards lit)', () => {
    const payload = { host_version: 'a', severity: 'yellow', error: null, culprit: [], boards: [], target: 'klipper', config_error: null } as FirmwareStatusPayload;
    expect(firmwareVerdictsPending({ payload, error: null })).toBe(false);
    expect(firmwareVerdictsPending({ payload, error: null, stale: true })).toBe(false);
  });
  it('is NOT pending on an honest error — the check ran and failed, show the cards', () => {
    expect(firmwareVerdictsPending({ payload: null, error: 'Klipper API socket not found.' })).toBe(false);
  });
});

describe('culpritDisplayNames — the callout must name what the user sees', () => {
  // The backend names culprits with klipper's short MCU names
  // (mcu_name.split()[-1] — error_mcu.py); users know the board by its
  // DETECTED device string. Map short name -> row (last token of the
  // row's object name), fall back to the raw name when no row matches.
  const rowsPayload = (culprit: string[]): FirmwareStatusPayload => ({
    host_version: '29d4ec2',
    severity: 'red',
    error: 'protocol',
    culprit,
    boards: [
      row({ device: '/dev/ttyACM0', mcu_name: 'mcu' }),
      row({ device: 'can0:11223344556677889900112233445566', mcu_name: 'mcu sb' }),
    ],
    target: 'klipper',
    config_error: null,
  });

  it('a short culprit name maps to the matching board\'s device string', () => {
    expect(culpritDisplayNames(rowsPayload(['sb']))).toEqual([
      'can0:11223344556677889900112233445566',
    ]);
    expect(culpritDisplayNames(rowsPayload(['mcu']))).toEqual(['/dev/ttyACM0']);
  });

  it('all culprits map, and an unmatched name stays the raw name (never dropped)', () => {
    expect(culpritDisplayNames(rowsPayload(['sb', 'mcu', 'risky']))).toEqual([
      'can0:11223344556677889900112233445566',
      '/dev/ttyACM0',
      'risky',
    ]);
  });

  it('no payload / no culprits yields nothing to name', () => {
    expect(culpritDisplayNames(null)).toEqual([]);
    expect(culpritDisplayNames(rowsPayload([]))).toEqual([]);
  });
});
