/**
 * Unit tests for the pure Macro Designer canvas helpers (LF-F6 extraction).
 * The helpers moved verbatim out of MacroDesignerDialog.tsx into utils/macroCanvas;
 * these tests pin their behaviour so the coverage glob (src/utils/**) stays green.
 */
import { describe, expect, it } from 'vitest';
import {
  clamp,
  clientToMachine,
  createSimulationLogEntry,
  formatCoordinate,
  formatNumber,
  getRotatedBounds,
  getStepSource,
  rotatePoint,
  unrotatePoint,
} from '../macroCanvas';
import type {
  MachineProfile,
  SimulationStep,
  SimulationTickResult,
} from '../../types/macroDesigner';

const profile = { centerX: 100, centerY: 100 } as MachineProfile;

const commandStep = {
  kind: 'command',
  command: { command: 'G1', raw: 'G1 X10 Y20', params: {}, sourceName: 'printer.cfg', lineNumber: 42 },
} as unknown as SimulationStep;

const moveStep = (raw: string) => ({
  kind: 'move',
  x: 1,
  y: 2,
  label: raw,
  raw,
  sourceName: 'printer.cfg',
  lineNumber: 7,
}) as unknown as SimulationStep;

describe('formatNumber', () => {
  it('renders integers bare and decimals with two places', () => {
    expect(formatNumber(5)).toBe('5');
    expect(formatNumber(2.5)).toBe('2.50');
    expect(formatNumber(0)).toBe('0');
  });
  it('degrades non-finite values to 0', () => {
    expect(formatNumber(Number.NaN)).toBe('0');
    expect(formatNumber(Number.POSITIVE_INFINITY)).toBe('0');
    expect(formatNumber(null as unknown as number)).toBe('0');
  });
});

describe('formatCoordinate', () => {
  it('always renders two decimal places', () => {
    expect(formatCoordinate(2.5)).toBe('2.50');
    expect(formatCoordinate(-12)).toBe('-12.00');
  });
  it('snaps sub-centimillion noise to zero and guards non-finite input', () => {
    expect(formatCoordinate(0.004)).toBe('0.00');
    expect(formatCoordinate(-0.004)).toBe('0.00');
    expect(formatCoordinate(Number.NaN)).toBe('0.00');
    expect(formatCoordinate(undefined as unknown as number)).toBe('0.00');
  });
});

describe('clamp', () => {
  it('bounds values on both ends and passes interior values through', () => {
    expect(clamp(5, 0, 10)).toBe(5);
    expect(clamp(-5, 0, 10)).toBe(0);
    expect(clamp(50, 0, 10)).toBe(10);
  });
});

describe('rotatePoint / unrotatePoint', () => {
  it('identity rotation leaves the point alone', () => {
    expect(rotatePoint(30, 40, profile, 0)).toEqual({ x: 30, y: 40 });
  });
  it('round-trips through unrotatePoint at every quarter turn', () => {
    for (const rotation of [90, 180, 270] as const) {
      const rotated = rotatePoint(30, 160, profile, rotation);
      const back = unrotatePoint(rotated.x, rotated.y, profile, rotation);
      expect(back.x, `x at ${rotation}`).toBeCloseTo(30, 9);
      expect(back.y, `y at ${rotation}`).toBeCloseTo(160, 9);
    }
  });
  it('90° maps a point about the profile centre as expected', () => {
    // (30,160): dx=-70, dy=+60 -> (cx - dy, cy + dx) = (40, 30)
    expect(rotatePoint(30, 160, profile, 90)).toEqual({ x: 40, y: 30 });
  });
});

describe('getRotatedBounds', () => {
  it('keeps the box unchanged at 0°', () => {
    const b = getRotatedBounds(0, 10, 0, 10, profile, 0);
    expect(b).toEqual({ minX: 0, maxX: 10, minY: 0, maxY: 10 });
  });
  it('rotates the corner box at 90° about the centre', () => {
    const b = getRotatedBounds(0, 10, 0, 10, profile, 90);
    expect(b.minX).toBeCloseTo(190, 9);
    expect(b.maxX).toBeCloseTo(200, 9);
    expect(b.minY).toBeCloseTo(0, 9);
    expect(b.maxY).toBeCloseTo(10, 9);
  });
});

describe('clientToMachine', () => {
  const identityCtm = { inverse: () => null };
  function fakeSvgEl(withCtm: boolean): SVGSVGElement {
    return {
      createSVGPoint() {
        return {
          x: 0,
          y: 0,
          matrixTransform() {
            // identity CTM: the machine-space svg point equals the client point
            return { x: this.x, y: this.y };
          },
        };
      },
      getScreenCTM() {
        return withCtm ? identityCtm : null;
      },
    } as unknown as SVGSVGElement;
  }

  it('flips Y against viewMaxY at 0° rotation', () => {
    const p = clientToMachine({ clientX: 30, clientY: 40 }, fakeSvgEl(true), profile, 0, 200);
    expect(p.x).toBeCloseTo(30, 9);
    expect(p.y).toBeCloseTo(160, 9);
  });
  it('un-rotates screen space back into machine space at 90°', () => {
    const p = clientToMachine({ clientX: 40, clientY: 40 }, fakeSvgEl(true), profile, 90, 200);
    // svgPt (40,40) -> rotated (40,160); unrotate90 == rotate270 about centre
    const roundTrip = rotatePoint(p.x, p.y, profile, 90);
    expect(roundTrip.x).toBeCloseTo(40, 9);
    expect(roundTrip.y).toBeCloseTo(160, 9);
  });
  it('returns the origin when the SVG has no screen CTM yet', () => {
    expect(clientToMachine({ clientX: 30, clientY: 40 }, fakeSvgEl(false), profile, 0, 200))
      .toEqual({ x: 0, y: 0 });
  });
});

describe('getStepSource', () => {
  it('reads command steps from the nested command record', () => {
    expect(getStepSource(commandStep)).toEqual({
      raw: 'G1 X10 Y20',
      sourceName: 'printer.cfg',
      lineNumber: 42,
    });
  });
  it('reads move steps from the flat step record', () => {
    expect(getStepSource(moveStep('travel to X1'))).toEqual({
      raw: 'travel to X1',
      sourceName: 'printer.cfg',
      lineNumber: 7,
    });
  });
});

describe('createSimulationLogEntry', () => {
  const result = { eventSummary: 'Moved to X10 Y20', warnings: ['crossed a zone'] } as SimulationTickResult;

  it('drops probe travel/retract move steps from the log', () => {
    expect(createSimulationLogEntry(moveStep('travel to X1'), 0, result)).toBeNull();
    expect(createSimulationLogEntry(moveStep('sample retract'), 1, result)).toBeNull();
    expect(createSimulationLogEntry(moveStep('Sample Return'), 2, result)).toBeNull();
  });

  it('keeps other move steps and derives id/timeline fields from the step index', () => {
    const entry = createSimulationLogEntry(moveStep('Probe at 10 20'), 4, result);
    expect(entry).not.toBeNull();
    expect(entry!.id).toBe('4-printer.cfg-7');
    expect(entry!.timelineStepIndex).toBe(5);
    expect(entry!.raw).toBe('Probe at 10 20');
    expect(entry!.summary).toBe('Moved to X10 Y20');
    expect(entry!.warnings).toEqual(['crossed a zone']);
  });

  it('logs command steps from the nested command source', () => {
    const entry = createSimulationLogEntry(commandStep, 0, result);
    expect(entry!.id).toBe('0-printer.cfg-42');
    expect(entry!.raw).toBe('G1 X10 Y20');
    expect(entry!.timelineStepIndex).toBe(1);
  });
});
