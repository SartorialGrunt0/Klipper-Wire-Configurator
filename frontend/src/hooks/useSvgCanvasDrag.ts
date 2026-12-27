/**
 * SVG build-volume pointer handlers extracted verbatim from
 * MacroDesignerDialog (LF-F6, move-only): toolhead/dock/zone drag + zone-resize
 * and the edit-mode click-to-move path. State stays in the dialog.
 */
import type { Dispatch, RefObject, SetStateAction } from 'react';
import type { DockPosition, MachineProfile, MacroRuntimeState, MacroSourceItem, NoGoZone } from '../types/macroDesigner';
import type { DragState, ToolheadPosition } from '../types/macroDesignerDialog';
import { clamp, clientToMachine, formatNumber } from '../utils/macroCanvas';

interface UseSvgCanvasDragParams {
  activeMoveMode: 'absolute' | 'relative';
  appendGcodeLines: (lines: string[]) => void;
  buildMoveLines: (from: ToolheadPosition, to: ToolheadPosition, mode: 'absolute' | 'relative') => string[];
  dockPosition: DockPosition | null;
  dragState: DragState | null;
  editMode: boolean;
  getCurrentToolheadPosition: () => ToolheadPosition | null;
  machineProfile: MachineProfile;
  noGoZones: NoGoZone[];
  rotation: 0 | 90 | 180 | 270;
  runtime: MacroRuntimeState | null;
  selectedItem: MacroSourceItem | null;
  setMessage: Dispatch<SetStateAction<string | null>>;
  setDockPosition: (position: DockPosition | null) => void;
  setDragState: Dispatch<SetStateAction<DragState | null>>;
  setIsDockSelected: Dispatch<SetStateAction<boolean>>;
  setSelectedZoneId: Dispatch<SetStateAction<string | null>>;
  setToolheadDragPos: Dispatch<SetStateAction<ToolheadPosition | null>>;
  svgRef: RefObject<SVGSVGElement | null>;
  toolheadDragPos: ToolheadPosition | null;
  toolheadPositionRef: RefObject<ToolheadPosition | null>;
  updateNoGoZone: (id: string, updates: Partial<NoGoZone>) => void;
  validateToolheadMove: (from: ToolheadPosition, to: ToolheadPosition) => string | null;
  viewBounds: { viewMaxY: number };
}

export function useSvgCanvasDrag({
  activeMoveMode,
  appendGcodeLines,
  buildMoveLines,
  dockPosition,
  dragState,
  editMode,
  getCurrentToolheadPosition,
  machineProfile,
  noGoZones,
  rotation,
  runtime,
  selectedItem,
  setMessage,
  setDockPosition,
  setDragState,
  setIsDockSelected,
  setSelectedZoneId,
  setToolheadDragPos,
  svgRef,
  toolheadDragPos,
  toolheadPositionRef,
  updateNoGoZone,
  validateToolheadMove,
  viewBounds,
}: UseSvgCanvasDragParams) {
  // --- SVG drag handlers ---
  const handleSvgPointerDown = (event: React.PointerEvent<SVGSVGElement>) => {
    if (!svgRef.current) return;
    const target = event.target as SVGElement;
    const dragType = target.closest('[data-drag]')?.getAttribute('data-drag');

    if (dragType === 'toolhead' && editMode && selectedItem) {
      event.preventDefault();
      setSelectedZoneId(null);
      const machine = clientToMachine(event, svgRef.current, machineProfile, rotation, viewBounds.viewMaxY);
      setDragState({ type: 'toolhead', offsetX: 0, offsetY: 0 });
      setToolheadDragPos({ x: machine.x, y: machine.y, z: toolheadDragPos?.z ?? runtime?.z ?? Math.max(machineProfile.minZ, 0) });
      svgRef.current.setPointerCapture(event.pointerId);
      return;
    }

    if (dragType === 'dock') {
      event.preventDefault();
      setIsDockSelected(true);
      setSelectedZoneId(null);
      const machine = clientToMachine(event, svgRef.current, machineProfile, rotation, viewBounds.viewMaxY);
      setDragState({ type: 'dock', offsetX: (dockPosition?.x ?? 0) - machine.x, offsetY: (dockPosition?.y ?? 0) - machine.y });
      svgRef.current.setPointerCapture(event.pointerId);
      return;
    }

    const zoneResizeEl = target.closest('[data-zone-resize]');
    if (zoneResizeEl) {
      event.preventDefault();
      const zoneId = zoneResizeEl.getAttribute('data-zone-id')!;
      setSelectedZoneId(zoneId);
      const fixX = Number(zoneResizeEl.getAttribute('data-fix-x'));
      const fixY = Number(zoneResizeEl.getAttribute('data-fix-y'));
      setDragState({ type: 'zone-resize', zoneId, fixedCornerX: fixX, fixedCornerY: fixY, offsetX: 0, offsetY: 0 });
      svgRef.current.setPointerCapture(event.pointerId);
      return;
    }

    const zoneEl = target.closest('[data-zone-id]');
    if (zoneEl) {
      event.preventDefault();
      const zoneId = zoneEl.getAttribute('data-zone-id')!;
      setIsDockSelected(false);
      setSelectedZoneId(zoneId);
      const zone = noGoZones.find(z => z.id === zoneId);
      if (zone) {
        const machine = clientToMachine(event, svgRef.current, machineProfile, rotation, viewBounds.viewMaxY);
        setDragState({ type: 'zone', zoneId, offsetX: zone.x - machine.x, offsetY: zone.y - machine.y });
        svgRef.current.setPointerCapture(event.pointerId);
      }
      return;
    }

    // Click on the grid to add a move (only if in edit mode and not dragging)
    if (editMode && selectedItem) {
      setIsDockSelected(false);
      setSelectedZoneId(null);
      const machine = clientToMachine(event, svgRef.current, machineProfile, rotation, viewBounds.viewMaxY);
      const x = clamp(machine.x, machineProfile.moveMinX, machineProfile.moveMaxX);
      const y = clamp(machine.y, machineProfile.moveMinY, machineProfile.moveMaxY);
      const currentPosition = getCurrentToolheadPosition();
      if (!currentPosition) {
        setMessage('No toolhead position is available yet.');
        return;
      }
      const nextPosition = { x, y, z: toolheadDragPos?.z ?? runtime?.z ?? Math.max(machineProfile.minZ, 0) };
      const moveValidation = validateToolheadMove(currentPosition, nextPosition);
      if (moveValidation) {
        setMessage(moveValidation);
        return;
      }
      const moveLines = buildMoveLines(currentPosition, nextPosition, activeMoveMode);
      if (!moveLines.length) return;
      appendGcodeLines(moveLines);
      setToolheadDragPos(nextPosition);
      setMessage(`Added move to X${formatNumber(x)} Y${formatNumber(y)}.`);
    }
  };

  const handleSvgPointerMove = (event: React.PointerEvent<SVGSVGElement>) => {
    if (!dragState || !svgRef.current) return;
    const machine = clientToMachine(event, svgRef.current, machineProfile, rotation, viewBounds.viewMaxY);

    if (dragState.type === 'toolhead') {
      const x = clamp(machine.x, machineProfile.moveMinX, machineProfile.moveMaxX);
      const y = clamp(machine.y, machineProfile.moveMinY, machineProfile.moveMaxY);
      setToolheadDragPos({ x, y, z: toolheadDragPos?.z ?? runtime?.z ?? Math.max(machineProfile.minZ, 0) });
      return;
    }

    if (dragState.type === 'dock') {
      const x = clamp(machine.x + dragState.offsetX, machineProfile.moveMinX, machineProfile.moveMaxX);
      const y = clamp(machine.y + dragState.offsetY, machineProfile.moveMinY, machineProfile.moveMaxY);
      setDockPosition({ x, y });
      return;
    }

    if (dragState.type === 'zone' && dragState.zoneId) {
      const zone = noGoZones.find((z) => z.id === dragState.zoneId);
      if (!zone) return;
      const x = clamp(machine.x + dragState.offsetX, machineProfile.moveMinX, machineProfile.moveMaxX - zone.width);
      const y = clamp(machine.y + dragState.offsetY, machineProfile.moveMinY, machineProfile.moveMaxY - zone.height);
      updateNoGoZone(dragState.zoneId, { x, y });
      return;
    }

    if (dragState.type === 'zone-resize' && dragState.zoneId && dragState.fixedCornerX != null && dragState.fixedCornerY != null) {
      const fixX = dragState.fixedCornerX;
      const fixY = dragState.fixedCornerY;
      const rawX = Math.min(machine.x, fixX);
      const rawY = Math.min(machine.y, fixY);
      const rawW = Math.max(1, Math.abs(machine.x - fixX));
      const rawH = Math.max(1, Math.abs(machine.y - fixY));
      const newX = clamp(rawX, machineProfile.moveMinX, machineProfile.moveMaxX - rawW);
      const newY = clamp(rawY, machineProfile.moveMinY, machineProfile.moveMaxY - rawH);
      const newW = Math.min(rawW, machineProfile.moveMaxX - newX);
      const newH = Math.min(rawH, machineProfile.moveMaxY - newY);
      updateNoGoZone(dragState.zoneId, { x: newX, y: newY, width: newW, height: newH });
    }
  };

  const handleSvgPointerUp = (event: React.PointerEvent<SVGSVGElement>) => {
    if (!dragState) return;
    if (svgRef.current) {
      svgRef.current.releasePointerCapture(event.pointerId);
    }

    if (dragState.type === 'toolhead' && toolheadDragPos && selectedItem) {
      const currentPosition = runtime ? { x: runtime.x, y: runtime.y, z: runtime.z } : toolheadPositionRef.current;
      if (!currentPosition) {
        setDragState(null);
        return;
      }
      const x = clamp(toolheadDragPos.x, machineProfile.moveMinX, machineProfile.moveMaxX);
      const y = clamp(toolheadDragPos.y, machineProfile.moveMinY, machineProfile.moveMaxY);
      const nextPosition = { x, y, z: toolheadDragPos.z };
      const moveValidation = validateToolheadMove(currentPosition, nextPosition);
      if (moveValidation) {
        setMessage(moveValidation);
        setDragState(null);
        return;
      }
      const moveLines = buildMoveLines(currentPosition, nextPosition, activeMoveMode);
      if (moveLines.length) {
        appendGcodeLines(moveLines);
      }
      setToolheadDragPos(nextPosition);
      setMessage(`Added move to X${formatNumber(x)} Y${formatNumber(y)}.`);
    }

    setDragState(null);
  };

  return { handleSvgPointerDown, handleSvgPointerMove, handleSvgPointerUp };
}
