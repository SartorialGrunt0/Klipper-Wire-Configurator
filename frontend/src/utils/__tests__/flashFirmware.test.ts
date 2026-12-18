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
  firmwareButtonSeverity,
  firmwareCandidateValues,
  deviceNeedsAttention,
  deviceVersionLabel,
  getFlashButtonClass,
  pollKlipperAfterFlash,
  syncAffordanceLabel,
} from '../flashFirmware';
import type { FirmwareBoardRow, FirmwareStatusPayload } from '../../services/api';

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

describe('getFlashButtonClass — colour tokens only', () => {
  it('maps the four severities to the palette the Save button uses', () => {
    expect(getFlashButtonClass('up_to_date', 'green')).toContain('color-success-strong');
    expect(getFlashButtonClass('differs', 'yellow')).toContain('color-warning');
    expect(getFlashButtonClass(null, 'red')).toContain('color-danger-strong');
    expect(getFlashButtonClass(null, 'neutral')).toContain('color-bg-tertiary');
  });

  it('never emits a disabled: or structural class', () => {
    for (const severity of ['red', 'yellow', 'green', 'neutral'] as const) {
      const cls = getFlashButtonClass('differs', severity);
      expect(cls).not.toContain('disabled:');
      expect(cls).not.toContain('px-');
      expect(cls).not.toContain('rounded');
    }
  });

  it('a differing verdict never greens the button (no ordering claims)', () => {
    expect(getFlashButtonClass('differs', 'neutral')).not.toContain('color-success-strong');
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


describe('firmwareButtonSeverity — printer facts outrank board facts', () => {
  const payloadWith = (severity: 'red' | 'yellow' | 'green' | 'neutral'): FirmwareStatusPayload => ({
    host_version: '29d4ec2',
    severity,
    error: severity === 'red' ? 'connect' : null,
    culprit: [],
    boards: [],
    target: 'klipper',
    config_error: null,
  });

  it('a printer-global red outranks the selected board\'s healthy row', () => {
    // "Klipper won't start" is the fact the button must tell — a neutral
    // row on the SELECTED board (the culprit is some other board) may not
    // mask the printer-wide red.
    expect(firmwareButtonSeverity(row({ severity: 'neutral' }), payloadWith('red'), false)).toBe('red');
    expect(firmwareButtonSeverity(null, payloadWith('red'), false)).toBe('red');
  });

  it('the print guard keeps B-L1: Proceed stays GREEN over everything', () => {
    expect(firmwareButtonSeverity(row({ severity: 'red' }), payloadWith('red'), true)).toBe('green');
  });

  it('no data keeps today\'s green (no visual regression when the check never ran)', () => {
    expect(firmwareButtonSeverity(null, null, false)).toBe('green');
    expect(firmwareButtonSeverity(row({ severity: 'yellow', verdict: 'differs' }), null, false)).toBe('yellow');
  });

  it('board severity rides while the payload is not red', () => {
    expect(firmwareButtonSeverity(row({ severity: 'yellow', verdict: 'differs' }), payloadWith('yellow'), false)).toBe('yellow');
    expect(firmwareButtonSeverity(row({ severity: 'neutral', verdict: 'unknown' }), payloadWith('neutral'), false)).toBe('neutral');
    expect(firmwareButtonSeverity(row({ severity: 'green' }), payloadWith('green'), false)).toBe('green');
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
