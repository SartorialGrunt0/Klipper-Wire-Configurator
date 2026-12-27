/**
 * Simulation playback engine extracted verbatim from MacroDesignerDialog (LF-F6,
 * move-only): animation refs, step execution, timeline sync and their effects live
 * here while all React state stays owned by the dialog and is passed in.
 */
import { useCallback, useEffect } from 'react';
import type { Dispatch, RefObject, SetStateAction } from 'react';
import type { ConfigFile } from '../types/config';
import type {
  DockPosition,
  MachineProfile,
  MacroRuntimeState,
  MacroSourceItem,
  NoGoZone,
  SimulationStep,
} from '../types/macroDesigner';
import type {
  ExactPositionDialogState,
  MoveAnimationState,
  MovementTrace,
  SimulationLogEntry,
  SimulationTimelineState,
  ToolheadPosition,
} from '../types/macroDesignerDialog';
import {
  computeTrapezoidalProfile,
  createInitialRuntimeState,
  executeSimulationStep,
  trapezoidalPositionAtTime,
} from '../utils/gcodeSimulator';
import { createSimulationLogEntry } from '../utils/macroCanvas';

interface UseMacroPlaybackParams {
  animFrameRef: RefObject<number | null>;
  configFiles: Record<string, ConfigFile>;
  dockPosition: DockPosition | null;
  editDraft: MacroSourceItem | null;
  editMode: boolean;
  exactPositionDialog: ExactPositionDialogState | null;
  executionOutputRef: RefObject<HTMLDivElement | null>;
  isAnimating: boolean;
  isRunning: boolean;
  machineProfile: MachineProfile;
  moveAnimationRef: RefObject<MoveAnimationState | null>;
  noGoZones: NoGoZone[];
  runtime: MacroRuntimeState | null;
  selectedItem: MacroSourceItem | null;
  selectedKey: string | null;
  selectedZoneId: string | null;
  simulationLog: SimulationLogEntry[];
  simulationPlan: { steps: SimulationStep[]; warnings: string[] };
  simulationTimeline: SimulationTimelineState;
  stepIndex: number;
  toolheadDragPos: ToolheadPosition | null;
  toolheadPositionRef: RefObject<ToolheadPosition | null>;
  zWheelTimeoutRef: RefObject<number | null>;
  setEditDraft: Dispatch<SetStateAction<MacroSourceItem | null>>;
  setEditMode: Dispatch<SetStateAction<boolean>>;
  setExactPositionDialog: Dispatch<SetStateAction<ExactPositionDialogState | null>>;
  setIsAnimating: Dispatch<SetStateAction<boolean>>;
  setIsDockSelected: Dispatch<SetStateAction<boolean>>;
  setIsRunning: Dispatch<SetStateAction<boolean>>;
  setLastMovementTrace: Dispatch<SetStateAction<MovementTrace | null>>;
  setPlanWarnings: Dispatch<SetStateAction<string[]>>;
  setRuntime: Dispatch<SetStateAction<MacroRuntimeState | null>>;
  setRuntimeHistory: Dispatch<SetStateAction<MacroRuntimeState[]>>;
  setSeededRuntime: Dispatch<SetStateAction<MacroRuntimeState | null>>;
  setSelectedLogWarning: Dispatch<SetStateAction<string | null>>;
  setSelectedZoneId: Dispatch<SetStateAction<string | null>>;
  setSimulationLog: Dispatch<SetStateAction<SimulationLogEntry[]>>;
  setSimulationZIndicator: Dispatch<SetStateAction<'up' | 'down' | null>>;
  setStepIndex: Dispatch<SetStateAction<number>>;
  setToolheadDragPos: Dispatch<SetStateAction<ToolheadPosition | null>>;
}

export function useMacroPlayback({
  animFrameRef,
  configFiles,
  dockPosition,
  editDraft,
  editMode,
  exactPositionDialog,
  executionOutputRef,
  isAnimating,
  isRunning,
  machineProfile,
  moveAnimationRef,
  noGoZones,
  runtime,
  selectedItem,
  selectedKey,
  selectedZoneId,
  simulationLog,
  simulationPlan,
  simulationTimeline,
  stepIndex,
  toolheadDragPos,
  toolheadPositionRef,
  zWheelTimeoutRef,
  setEditDraft,
  setEditMode,
  setExactPositionDialog,
  setIsAnimating,
  setIsDockSelected,
  setIsRunning,
  setLastMovementTrace,
  setPlanWarnings,
  setRuntime,
  setRuntimeHistory,
  setSeededRuntime,
  setSelectedLogWarning,
  setSelectedZoneId,
  setSimulationLog,
  setSimulationZIndicator,
  setStepIndex,
  setToolheadDragPos,
}: UseMacroPlaybackParams) {
  const cancelAnimation = useCallback((skipCompletion = false) => {
    if (animFrameRef.current !== null) {
      cancelAnimationFrame(animFrameRef.current);
      animFrameRef.current = null;
    }
    const anim = moveAnimationRef.current;
    if (anim) {
      moveAnimationRef.current = null;
      setIsAnimating(false);
      if (!skipCompletion) {
        anim.onComplete();
      }
    }
  }, []);

  const syncSimulationPosition = useCallback((requestedStepIndex: number) => {
    cancelAnimation(true);
    setIsRunning(false);
    setToolheadDragPos(null);
    setSelectedLogWarning(null);

    if (!selectedItem || simulationTimeline.states.length === 0) {
      setRuntime(null);
      setRuntimeHistory([]);
      setSimulationLog([]);
      setLastMovementTrace(null);
      setSimulationZIndicator(null);
      setStepIndex(0);
      return;
    }

    const boundedStepIndex = Math.max(0, Math.min(simulationPlan.steps.length, Math.round(requestedStepIndex)));
    setRuntime(simulationTimeline.states[boundedStepIndex] || simulationTimeline.states[0] || null);
    setRuntimeHistory(simulationTimeline.states.slice(0, boundedStepIndex));
    setSimulationLog(simulationTimeline.logs.slice(0, boundedStepIndex));
    setLastMovementTrace(simulationTimeline.lastTraceByStep[boundedStepIndex] || null);
    setSimulationZIndicator(simulationTimeline.zIndicatorByStep[boundedStepIndex] || null);
    setStepIndex(boundedStepIndex);
  }, [cancelAnimation, selectedItem, simulationPlan.steps.length, simulationTimeline]);

  useEffect(() => {
    cancelAnimation(true);
    setPlanWarnings(simulationPlan.warnings);
    setRuntime(selectedItem ? (simulationTimeline.states[0] || createInitialRuntimeState(machineProfile, selectedItem.title)) : null);
    setRuntimeHistory([]);
    setSimulationLog([]);
    setLastMovementTrace(null);
    setSimulationZIndicator(null);
    setSelectedLogWarning(null);
    setStepIndex(0);
    setIsRunning(false);
  }, [cancelAnimation, machineProfile, selectedItem, simulationPlan.warnings, simulationTimeline.states]);

  useEffect(() => {
    setToolheadDragPos(null);
    setEditMode(false);
    setEditDraft(null);
    setSeededRuntime(null);
  }, [selectedKey]);

  useEffect(() => {
    if (editMode && selectedItem && !editDraft) {
      setEditDraft({ ...selectedItem });
    }
  }, [editDraft, editMode, selectedItem]);

  useEffect(() => {
    toolheadPositionRef.current = toolheadDragPos || (runtime ? { x: runtime.x, y: runtime.y, z: runtime.z } : null);
  }, [runtime, toolheadDragPos]);

  useEffect(() => {
    if (!selectedZoneId || noGoZones.some((zone) => zone.id === selectedZoneId)) return;
    setSelectedZoneId(noGoZones[0]?.id || null);
  }, [noGoZones, selectedZoneId]);

  useEffect(() => {
    const output = executionOutputRef.current;
    if (!output) return;
    output.scrollTop = output.scrollHeight;
  }, [simulationLog]);

  useEffect(() => {
    if (selectedZoneId) {
      setIsDockSelected(false);
    }
  }, [selectedZoneId]);

  useEffect(() => {
    if (!exactPositionDialog) {
      return;
    }
    if (exactPositionDialog.target === 'dock' && !dockPosition) {
      setExactPositionDialog(null);
      return;
    }
    if (exactPositionDialog.target === 'zone' && !noGoZones.some((zone) => zone.id === exactPositionDialog.zoneId)) {
      setExactPositionDialog(null);
    }
  }, [dockPosition, exactPositionDialog, noGoZones]);

  useEffect(() => () => {
    if (zWheelTimeoutRef.current !== null) {
      window.clearTimeout(zWheelTimeoutRef.current);
    }
    if (animFrameRef.current !== null) {
      cancelAnimationFrame(animFrameRef.current);
    }
  }, []);

  const animateTick = useCallback(() => {
    const anim = moveAnimationRef.current;
    if (!anim) return;
    const elapsed = (performance.now() - anim.startTime) / 1000;
    if (elapsed >= anim.profile.totalTime) {
      moveAnimationRef.current = null;
      animFrameRef.current = null;
      setIsAnimating(false);
      anim.onComplete();
      return;
    }
    const distanceCovered = trapezoidalPositionAtTime(anim.profile, elapsed);
    const fraction = anim.profile.totalDist > 0 ? distanceCovered / anim.profile.totalDist : 1;
    const x = anim.fromX + (anim.toX - anim.fromX) * fraction;
    const y = anim.fromY + (anim.toY - anim.fromY) * fraction;
    const z = anim.fromZ + (anim.toZ - anim.fromZ) * fraction;
    setToolheadDragPos({ x, y, z });
    animFrameRef.current = requestAnimationFrame(animateTick);
  }, []);

  const executeStepWithAnimation = useCallback((currentRuntime: MacroRuntimeState, currentStepIndex: number) => {
    const step = simulationPlan.steps[currentStepIndex];
    if (!step) {
      setIsRunning(false);
      return;
    }
    const result = executeSimulationStep(currentRuntime, step, machineProfile, configFiles);
    const xyMoved = Math.abs(result.nextState.x - currentRuntime.x) > 1e-6 || Math.abs(result.nextState.y - currentRuntime.y) > 1e-6;
    const zDelta = result.nextState.z - currentRuntime.z;
    const zIndicator: 'up' | 'down' | null = zDelta > 1e-6 ? 'up' : zDelta < -1e-6 ? 'down' : null;
    const logEntry = createSimulationLogEntry(step, currentStepIndex, result);
    const trace: MovementTrace | null = xyMoved ? {
      fromX: currentRuntime.x,
      fromY: currentRuntime.y,
      toX: result.nextState.x,
      toY: result.nextState.y,
    } : null;

    const applyFinalState = () => {
      setRuntimeHistory((prev) => [...prev, currentRuntime]);
      setRuntime(result.nextState);
      if (logEntry) {
        setSimulationLog((prev) => [...prev, logEntry]);
      }
      if (trace) setLastMovementTrace(trace);
      setSimulationZIndicator(zIndicator);
      setStepIndex(currentStepIndex + 1);
      setToolheadDragPos(null);
    };

    const distance = Math.sqrt(
      (result.nextState.x - currentRuntime.x) ** 2
      + (result.nextState.y - currentRuntime.y) ** 2
      + (result.nextState.z - currentRuntime.z) ** 2,
    );

    if (xyMoved && distance > 0.5) {
      const profile = computeTrapezoidalProfile(
        distance,
        result.nextState.feedRate,
        machineProfile.maxVelocity,
        machineProfile.maxAccel,
      );
      if (profile.totalTime > 0.016) {
        if (trace) setLastMovementTrace(trace);
        setSimulationZIndicator(zIndicator);
        setIsAnimating(true);
        moveAnimationRef.current = {
          fromX: currentRuntime.x,
          fromY: currentRuntime.y,
          toX: result.nextState.x,
          toY: result.nextState.y,
          fromZ: currentRuntime.z,
          toZ: result.nextState.z,
          profile,
          startTime: performance.now(),
          onComplete: applyFinalState,
        };
        animFrameRef.current = requestAnimationFrame(animateTick);
        return;
      }
    }
    applyFinalState();
  }, [animateTick, machineProfile, simulationPlan.steps]);

  // Auto-play: chain steps via animation-aware effect
  useEffect(() => {
    if (!isRunning || !runtime || isAnimating) return;
    if (stepIndex >= simulationPlan.steps.length) {
      setIsRunning(false);
      return;
    }
    const id = window.setTimeout(() => {
      executeStepWithAnimation(runtime, stepIndex);
    }, 50);
    return () => window.clearTimeout(id);
  }, [isRunning, runtime, stepIndex, isAnimating, executeStepWithAnimation, simulationPlan.steps.length]);

  return { cancelAnimation, syncSimulationPosition, executeStepWithAnimation };
}
