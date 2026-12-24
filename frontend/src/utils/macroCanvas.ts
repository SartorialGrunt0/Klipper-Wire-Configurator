/**
 * Pure Macro Designer canvas/format/log helpers, extracted verbatim from
 * MacroDesignerDialog.tsx (LF-F6, move-only; bodies byte-identical).
 */
import type { MachineProfile, SimulationStep, SimulationTickResult } from '../types/macroDesigner';
import type { SimulationLogEntry } from '../types/macroDesignerDialog';

export function formatNumber(value: number): string {
  if (value == null || !Number.isFinite(value)) return '0';
  return Number.isInteger(value) ? `${value}` : value.toFixed(2);
}

export function formatCoordinate(value: number): string {
  if (value == null || !Number.isFinite(value)) return '0.00';
  const normalized = Math.abs(value) < 0.005 ? 0 : value;
  return normalized.toFixed(2);
}

export function clamp(value: number, min: number, max: number): number {
  return Math.max(min, Math.min(max, value));
}

export function rotatePoint(x: number, y: number, profile: MachineProfile, rotation: 0 | 90 | 180 | 270) {
  const dx = x - profile.centerX;
  const dy = y - profile.centerY;
  switch (rotation) {
    case 90:
      return { x: profile.centerX - dy, y: profile.centerY + dx };
    case 180:
      return { x: profile.centerX - dx, y: profile.centerY - dy };
    case 270:
      return { x: profile.centerX + dy, y: profile.centerY - dx };
    default:
      return { x, y };
  }
}

export function unrotatePoint(x: number, y: number, profile: MachineProfile, rotation: 0 | 90 | 180 | 270) {
  const reverse = rotation === 90 ? 270 : rotation === 270 ? 90 : rotation;
  return rotatePoint(x, y, profile, reverse);
}

export function getRotatedBounds(
  rMinX: number, rMaxX: number, rMinY: number, rMaxY: number,
  profile: MachineProfile, rotation: 0 | 90 | 180 | 270,
) {
  const corners = [
    rotatePoint(rMinX, rMinY, profile, rotation),
    rotatePoint(rMaxX, rMinY, profile, rotation),
    rotatePoint(rMaxX, rMaxY, profile, rotation),
    rotatePoint(rMinX, rMaxY, profile, rotation),
  ];
  return {
    minX: Math.min(...corners.map(c => c.x)),
    maxX: Math.max(...corners.map(c => c.x)),
    minY: Math.min(...corners.map(c => c.y)),
    maxY: Math.max(...corners.map(c => c.y)),
  };
}

export function clientToMachine(
  event: { clientX: number; clientY: number },
  svgEl: SVGSVGElement,
  profile: MachineProfile,
  rotation: 0 | 90 | 180 | 270,
  viewMaxY: number,
): { x: number; y: number } {
  const pt = svgEl.createSVGPoint();
  pt.x = event.clientX;
  pt.y = event.clientY;
  const ctm = svgEl.getScreenCTM();
  if (!ctm) return { x: 0, y: 0 };
  const svgPt = pt.matrixTransform(ctm.inverse());
  const rotatedX = svgPt.x;
  const rotatedY = viewMaxY - svgPt.y;
  return unrotatePoint(rotatedX, rotatedY, profile, rotation);
}

export function getStepSource(step: SimulationStep): { raw: string; sourceName: string; lineNumber: number } {
  if (step.kind === 'command') {
    return {
      raw: step.command.raw,
      sourceName: step.command.sourceName,
      lineNumber: step.command.lineNumber,
    };
  }
  return {
    raw: step.raw,
    sourceName: step.sourceName,
    lineNumber: step.lineNumber,
  };
}

export function createSimulationLogEntry(
  step: SimulationStep,
  currentStepIndex: number,
  result: SimulationTickResult,
): SimulationLogEntry | null {
  if (step.kind === 'move' && /^(travel to|sample retract|sample return)/i.test(step.raw)) {
    return null;
  }
  const source = getStepSource(step);
  return {
    id: `${currentStepIndex}-${source.sourceName}-${source.lineNumber}`,
    raw: source.raw,
    sourceName: source.sourceName,
    lineNumber: source.lineNumber,
    timelineStepIndex: currentStepIndex + 1,
    summary: result.eventSummary,
    warnings: result.warnings,
  };
}
