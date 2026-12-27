/**
 * Macro library + edit/apply handlers extracted verbatim from
 * MacroDesignerDialog (LF-F6, move-only): draft CRUD, playback-file load/unload,
 * edit-mode toggles, gcode append helpers and move-line builders. All state stays
 * in the dialog and is passed in; the step/timeline handlers delegate to the
 * playback hook's executors.
 */
import { useCallback } from 'react';
import type { Dispatch, RefObject, SetStateAction } from 'react';
import { useMacroDesignerStore } from '../stores/macroDesignerStore';
import type { MacroDraft } from '../types/macroDesigner';
import type {
  MachineProfile,
  MacroRuntimeState,
  MacroSourceItem,
  SimulationStep,
} from '../types/macroDesigner';
import type { ToolheadPosition } from '../types/macroDesignerDialog';
import {
  findPathZoneHit,
  findZoneHit,
  isPointInMoveBounds,
  sanitizeMacroName,
} from '../utils/macroDesigner';
import { formatNumber } from '../utils/macroCanvas';

const PLAYBACK_ITEM_KEY = 'playback:loaded';

interface UseMacroLibraryActionsParams {
  allMacroItems: MacroSourceItem[];
  createDraft: (name?: string, seed?: Partial<MacroDraft>) => MacroDraft;
  deleteDraft: (id: string) => void;
  displayedItem: MacroSourceItem | null;
  duplicateDraft: (id: string) => MacroDraft | null;
  editDraft: MacroSourceItem | null;
  editMode: boolean;
  executeStepWithAnimation: (currentRuntime: MacroRuntimeState, currentStepIndex: number) => void;
  extrudeDistance: string;
  extrudeFeedRate: string;
  isAnimating: boolean;
  machineProfile: MachineProfile;
  moveFeedRate: string;
  onClose: () => void;
  persistCurrentEditDraft: () => boolean;
  playbackFileInputRef: RefObject<HTMLInputElement | null>;
  runtime: MacroRuntimeState | null;
  runtimeMoveMode: 'absolute' | 'relative';
  selectedDraftId: string | null;
  selectedItem: MacroSourceItem | null;
  selectedKey: string | null;
  setMessage: Dispatch<SetStateAction<string | null>>;
  setEditDraft: Dispatch<SetStateAction<MacroSourceItem | null>>;
  setEditMode: Dispatch<SetStateAction<boolean>>;
  setMoveMode: Dispatch<SetStateAction<'absolute' | 'relative'>>;
  setPlaybackItem: Dispatch<SetStateAction<MacroSourceItem | null>>;
  setSelectedKey: Dispatch<SetStateAction<string | null>>;
  setShowExitDialog: Dispatch<SetStateAction<boolean>>;
  setToolheadDragPos: Dispatch<SetStateAction<ToolheadPosition | null>>;
  simulationPlan: { steps: SimulationStep[]; warnings: string[] };
  stepIndex: number;
  syncSimulationPosition: (requestedStepIndex: number) => void;
  toolheadPositionRef: RefObject<ToolheadPosition | null>;
  updateEditedItem: (updates: Partial<MacroSourceItem>) => void;
}

export function useMacroLibraryActions({
  allMacroItems,
  createDraft,
  deleteDraft,
  displayedItem,
  duplicateDraft,
  editDraft,
  editMode,
  executeStepWithAnimation,
  extrudeDistance,
  extrudeFeedRate,
  isAnimating,
  machineProfile,
  moveFeedRate,
  onClose,
  persistCurrentEditDraft,
  playbackFileInputRef,
  runtime,
  runtimeMoveMode,
  selectedDraftId,
  selectedItem,
  selectedKey,
  setMessage,
  setEditDraft,
  setEditMode,
  setMoveMode,
  setPlaybackItem,
  setSelectedKey,
  setShowExitDialog,
  setToolheadDragPos,
  simulationPlan,
  stepIndex,
  syncSimulationPosition,
  toolheadPositionRef,
  updateEditedItem,
}: UseMacroLibraryActionsParams) {
  const handleSaveEdit = () => {
    persistCurrentEditDraft();
  };

  const handleCancelEdit = () => {
    setEditMode(false);
    setEditDraft(null);
    setMessage(null);
  };

  const handleToggleEdit = () => {
    if (!selectedItem) return;
    if (selectedItem.source === 'playback') {
      setMessage('Loaded G-code files are playback-only. Copy them to a draft if you want to edit them.');
      return;
    }
    if (editMode) {
      handleSaveEdit();
      return;
    }
    setMoveMode(runtimeMoveMode);
    setEditDraft({ ...selectedItem });
    setEditMode(true);
    setMessage(null);
  };

  const handleCloseRequest = useCallback(() => {
    if (editMode) {
      persistCurrentEditDraft();
    }

    if (useMacroDesignerStore.getState().drafts.length > 0) {
      setShowExitDialog(true);
      return;
    }

    onClose();
  }, [editMode, onClose, persistCurrentEditDraft]);

  const handleSetMoveMode = (nextMode: 'absolute' | 'relative') => {
    if (!editMode || !displayedItem) {
      return;
    }
    appendGcode(nextMode === 'absolute' ? 'G90' : 'G91');
    setMoveMode(nextMode);
  };

  const appendGcodeLines = (lines: string[]) => {
    if (!editMode || !editDraft) return;
    const prefix = editDraft.gcode.replace(/\r\n?/g, '\n').replace(/\n+$/, '');
    const nextBlock = lines.filter(Boolean).join('\n');
    updateEditedItem({
      gcode: prefix ? `${prefix}\n${nextBlock}` : nextBlock,
    });
  };

  const appendGcode = (line: string) => {
    appendGcodeLines([line]);
  };

  const appendExtrusionCommand = (direction: 1 | -1) => {
    const distance = Number(extrudeDistance);
    const feed = Number(extrudeFeedRate);
    if (!Number.isFinite(distance) || distance <= 0) {
      setMessage(`${direction > 0 ? 'Extruder' : 'Retract'} distance must be greater than 0.`);
      return;
    }
    const signedDistance = direction > 0 ? distance : -distance;
    appendGcode(`G1 E${formatNumber(signedDistance)}${Number.isFinite(feed) && feed > 0 ? ` F${formatNumber(feed)}` : ''}`);
  };

  const getCurrentToolheadPosition = (): ToolheadPosition | null => toolheadPositionRef.current;

  const validateToolheadMove = (from: ToolheadPosition, to: ToolheadPosition): string | null => {
    if (!isPointInMoveBounds(machineProfile, to.x, to.y)) {
      return 'That move exceeds the configured moveable area.';
    }
    const endZone = findZoneHit(machineProfile, to.x, to.y);
    if (endZone) {
      return `That move enters no-go zone ${endZone.name}.`;
    }
    const pathZone = findPathZoneHit(machineProfile, from.x, from.y, to.x, to.y);
    if (pathZone) {
      return `That move passes through no-go zone ${pathZone.name}.`;
    }
    if (to.z < machineProfile.minZ || to.z > machineProfile.maxZ) {
      return 'That move exceeds the configured Z range.';
    }
    return null;
  };

  const buildMoveLines = (
    from: ToolheadPosition,
    to: ToolheadPosition,
    mode: 'absolute' | 'relative',
  ): string[] => {
    const feedRate = Number(moveFeedRate.trim());
    const feedSuffix = Number.isFinite(feedRate) && feedRate > 0 ? ` F${formatNumber(feedRate)}` : '';
    const isChanged = (left: number, right: number) => Math.abs(left - right) > 1e-6;
    if (mode === 'relative') {
      const deltas = [
        isChanged(from.x, to.x) ? `X${formatNumber(to.x - from.x)}` : null,
        isChanged(from.y, to.y) ? `Y${formatNumber(to.y - from.y)}` : null,
        isChanged(from.z, to.z) ? `Z${formatNumber(to.z - from.z)}` : null,
      ].filter(Boolean);
      if (!deltas.length) return [];
      return [`G0 ${deltas.join(' ')}${feedSuffix}`];
    }

    const axes = [
      isChanged(from.x, to.x) ? `X${formatNumber(to.x)}` : null,
      isChanged(from.y, to.y) ? `Y${formatNumber(to.y)}` : null,
      isChanged(from.z, to.z) ? `Z${formatNumber(to.z)}` : null,
    ].filter(Boolean);
    if (!axes.length) return [];
    return [`G0 ${axes.join(' ')}${feedSuffix}`];
  };

  const handleCreateDraft = () => {
    const draft = createDraft('NEW_MACRO', {
      title: 'NEW_MACRO',
      renameExisting: '',
      description: '',
      variables: '',
      gcode: '',
    });
    setSelectedKey(`draft:${draft.id}`);
    setEditMode(true);
    setEditDraft({
      key: `draft:${draft.id}`,
      source: 'draft',
      title: draft.title,
      renameExisting: draft.renameExisting,
      description: draft.description,
      variables: draft.variables,
      gcode: draft.gcode,
      draftId: draft.id,
      isDraft: true,
    });
  };

  const handleCopy = (itemKey?: string) => {
    const item = itemKey ? allMacroItems.find(i => i.key === itemKey) || selectedItem : selectedItem;
    if (!item) return;
    const draftId = item.source === 'draft' ? item.key.replace(/^draft:/, '') : null;
    if (item.source === 'draft' && draftId) {
      const duplicate = duplicateDraft(draftId);
      if (duplicate) {
        setSelectedKey(`draft:${duplicate.id}`);
        setEditMode(true);
      }
      return;
    }
    const draft = createDraft(`${sanitizeMacroName(item.title)}_COPY`, {
      renameExisting: item.renameExisting,
      description: item.description,
      variables: item.variables,
      gcode: item.gcode,
    });
    setSelectedKey(`draft:${draft.id}`);
    setEditMode(true);
  };

  const handleDelete = (draftId?: string) => {
    const id = draftId || selectedDraftId;
    if (!id) return;
    deleteDraft(id);
    if (selectedDraftId === id && selectedItem?.source === 'draft') {
      setSelectedKey(null);
    }
  };

  const handleRename = (itemKey?: string) => {
    const key = itemKey || selectedKey;
    if (!key) return;
    const item = allMacroItems.find((entry) => entry.key === key);
    if (item?.source === 'playback') {
      setMessage('Loaded G-code files are playback-only.');
      return;
    }
    setSelectedKey(key);
    setEditMode(true);
  };

  const handleLoadPlaybackClick = () => {
    playbackFileInputRef.current?.click();
  };

  const handleLoadPlaybackFile = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    if (!file) return;

    try {
      const rawText = await file.text();
      const normalizedText = rawText.replace(/\r\n?/g, '\n').trim();
      if (!normalizedText) {
        setMessage(`${file.name} is empty.`);
        return;
      }

      setPlaybackItem({
        key: PLAYBACK_ITEM_KEY,
        source: 'playback',
        title: file.name.replace(/\.[^.]+$/, '') || file.name,
        renameExisting: '',
        description: `Loaded from ${file.name} for playback only.`,
        variables: '',
        gcode: normalizedText,
        readOnly: true,
      });
      setSelectedKey(PLAYBACK_ITEM_KEY);
      setEditMode(false);
      setEditDraft(null);
      setMessage(`Loaded ${file.name} for playback.`);
    } catch {
      setMessage(`Failed to read ${file.name}.`);
    } finally {
      event.target.value = '';
    }
  };

  const handleRemovePlayback = () => {
    setPlaybackItem(null);
    setSelectedKey((current) => (current === PLAYBACK_ITEM_KEY ? null : current));
    setEditMode(false);
    setEditDraft(null);
    setMessage('Playback file removed.');
  };

  const handleStep = () => {
    if (!runtime || isAnimating) return;
    setToolheadDragPos(null);
    const step = simulationPlan.steps[stepIndex];
    if (!step) return;
    executeStepWithAnimation(runtime, stepIndex);
  };

  const handleStepBack = () => {
    if (stepIndex === 0) return;
    syncSimulationPosition(stepIndex - 1);
  };

  const handleReset = () => {
    if (!selectedItem) return;
    syncSimulationPosition(0);
  };

  const handleTimelineScrub = (event: React.ChangeEvent<HTMLInputElement>) => {
    syncSimulationPosition(Number(event.target.value));
  };

  return {
    appendGcode,
    appendGcodeLines,
    appendExtrusionCommand,
    buildMoveLines,
    getCurrentToolheadPosition,
    handleCancelEdit,
    handleCloseRequest,
    handleCopy,
    handleCreateDraft,
    handleDelete,
    handleLoadPlaybackClick,
    handleLoadPlaybackFile,
    handleRemovePlayback,
    handleRename,
    handleReset,
    handleSaveEdit,
    handleSetMoveMode,
    handleStep,
    handleStepBack,
    handleTimelineScrub,
    handleToggleEdit,
    validateToolheadMove,
  };
}
