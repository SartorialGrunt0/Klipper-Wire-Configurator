/**
 * Shared state types for MacroDesignerDialog and the hooks extracted from it
 * (LF-F6 move-only extraction; bodies byte-identical to the originals).
 */
import type { MacroRuntimeState } from './macroDesigner';
import type { TrapezoidalProfile } from '../utils/gcodeSimulator';

export interface ToolheadPosition {
  x: number;
  y: number;
  z: number;
}

export interface MovementTrace {
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
}

export interface MoveAnimationState {
  fromX: number;
  fromY: number;
  toX: number;
  toY: number;
  fromZ: number;
  toZ: number;
  profile: TrapezoidalProfile;
  startTime: number;
  onComplete: () => void;
}

export interface DragState {
  type: 'toolhead' | 'dock' | 'zone' | 'zone-resize';
  zoneId?: string;
  fixedCornerX?: number;
  fixedCornerY?: number;
  offsetX: number;
  offsetY: number;
}

export interface ExactPositionDialogState {
  target: 'dock' | 'zone';
  zoneId?: string;
  x: string;
  y: string;
  width: string;
  height: string;
}

export interface SimulationLogEntry {
  id: string;
  raw: string;
  sourceName: string;
  lineNumber: number;
  timelineStepIndex: number;
  summary: string;
  warnings: string[];
}

export interface SimulationTimelineState {
  states: MacroRuntimeState[];
  logs: SimulationLogEntry[];
  lastTraceByStep: Array<MovementTrace | null>;
  zIndicatorByStep: Array<'up' | 'down' | null>;
}
