import { create } from 'zustand';
import {
  applyNodeChanges,
  applyEdgeChanges,
  type NodeChange,
  type EdgeChange,
  type Connection,
  type Node,
  type Edge,
} from '@xyflow/react';
import type { AppNode, AppEdge, GroupNodeData } from '../types/graph';
import type { HardwareType, CommunicationType, ConfigFile, ConfigSection } from '../types/config';
import { useConfigStore } from './configStore';
import { updateSectionPins } from '../utils/pinUtils';
import {
  CONTAINER_WIDTH,
  CONTAINER_HEADER_HEIGHT,
  CHILD_SLOT_HEIGHT,
  CONTAINER_PADDING_BOTTOM,
  CHILD_LEFT_X,
  CHILD_RIGHT_X,
  COLLAPSED_HEIGHT,
  COLLAPSED_WIDTH,
  HARDWARE_Z_INDEX,
  SELECTED_PARENT_Z_INDEX,
  CHILD_NODE_Z_INDEX,
  ACTIVE_CHILD_Z_INDEX,
} from '../constants/graphLayout';
import { getHardwareHexColor } from '../constants/graphColors';
import { getComponentGroup } from '../constants/sectionGroups';
import { cloneSnapshot } from '../utils/cloneSnapshot';
import { arrangeGraphLayout } from '../utils/graphAutoArrange';
import {
  buildClonedNode,
  buildHardwareChildClone,
  cloneGroupChildrenData,
  cloneSectionNodeData,
  planHardwareClone,
  type CloneConfigDeps,
} from '../utils/graphClone';
import { syncGraphWithConfigFile } from '../utils/graphConfigSync';
import { nextEdgeId, nextNodeId } from '../utils/graphIdFactory';
import { computeHardwareSize, getNodeSlotHeight } from '../utils/graphLayoutMath';
import { collectDescendantIds, removeNodesFromGraph, sortNodesParentsFirst } from '../utils/graphNodeTree';
import { basenameOf } from '../utils/pathName';
import { resolveIncludeKey, resolvePrimaryHardwareNode } from '../utils/configReachability';
import { MAX_HISTORY, type HistoryEntry } from '../utils/graphHistory';
import { matchesSectionRef, sectionIdentity, type SectionRef } from '../utils/graphSectionIdentity';

/**
 * Detect the communication type for a hardware node by inspecting its MCU section
 * in the config store. Returns the comm type if determinable, or 'usb' as fallback.
 */
function detectNodeCommType(nodeData: Record<string, unknown>): CommunicationType {
  const configFile = nodeData.configFile as string;
  const mcuName = (nodeData.mcuName as string) ?? '';
  if (!configFile) return 'usb';
  const config = useConfigStore.getState().configFiles[configFile];
  if (!config) return 'usb';
  const mcuSection = config.sections.find(
    (s) => s.section_type === 'mcu' && s.section_name === mcuName,
  );
  if (!mcuSection) return 'usb';
  for (const param of mcuSection.params) {
    if (param.is_commented_out) continue;
    if (param.key === 'canbus_uuid' || param.key === 'canbus_interface') return 'canbus';
    if (param.key === 'serial') {
      const val = param.value;
      if (val.includes('/dev/serial/by-id/usb-')) return 'usb';
      if (/\/dev\/tty(S|AMA|ACM|USB)/.test(val)) return 'uart';
      if (val.includes('/tmp/klipper_host_mcu')) return 'usb';
    }
  }
  return 'usb';
}

function revalidateConfigFiles(configFiles: Record<string, ConfigFile>): void {
  const configStore = useConfigStore.getState();
  for (const filename of Object.keys(configFiles)) {
    void configStore.revalidateFile(filename);
  }
}

function getSectionSnapshot(
  configFile: string,
  sectionHeader: string,
  sectionType: string,
  sectionLineNumber?: number,
): ConfigSection {
  const section = useConfigStore.getState().getSection(configFile, sectionHeader, sectionLineNumber);
  if (section) {
    return cloneSnapshot(section);
  }

  return {
    section_type: sectionType,
    section_name: '',
    full_header: sectionHeader,
    line_number: sectionLineNumber ?? 0,
    params: [],
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
  };
}

interface GraphState {
  nodes: AppNode[];
  edges: AppEdge[];
  selectedNodeId: string | null;
  dragHoverHardwareId: string | null;

  /* React Flow callbacks */
  onNodesChange: (changes: NodeChange[]) => void;
  onEdgesChange: (changes: EdgeChange[]) => void;
  onConnect: (connection: Connection) => void;

  /* Node operations */
  /** Test scaffolding (DC-13): no production caller — exercised by
   *  graphStore.test.ts / graphSync.test.ts only. Grouped with addEdge and
   *  addCustomGroupNode (LF-F4). */
  addNode: (node: AppNode) => void;
  removeNode: (id: string) => void;
  removeNodeFromGraph: (id: string) => void;
  duplicateNode: (id: string) => void;
  updateNodeData: (id: string, data: Partial<AppNode['data']>) => void;
  /** Repoint every graph reference (node-level AND group children) from one
   *  file name to another — the rename law, review R1-F5. */
  renameFileOnGraph: (oldName: string, newName: string) => void;
  setSelectedNode: (id: string | null) => void;
  setDragHoverHardwareId: (id: string | null) => void;

  /* Edge operations */
  /** Test scaffolding (DC-13): no production caller — exercised by
   *  graphStore.test.ts only. */
  addEdge: (edge: AppEdge) => void;
  removeEdge: (id: string) => void;
  updateEdgeData: (id: string, data: Partial<AppEdge['data']>) => void;
  repointConfigEdge: (id: string, newSourceId: string, newTargetId: string) => void;
  selectedEdgeId: string | null;
  setSelectedEdge: (id: string | null) => void;

  /* Hardware node helpers */
  addHardwareNode: (
    type: HardwareType,
    label: string,
    configFile: string,
    position?: { x: number; y: number },
    mcuName?: string,
  ) => string;

  toggleHardwareCollapse: (id: string) => void;

  /** Test scaffolding (DC-13): no production caller — exercised by
   *  graphStore.test.ts only. */
  addCustomGroupNode: (
    label: string,
    color: string,
    position?: { x: number; y: number },
    parentId?: string,
  ) => string;

  reparentNode: (
    nodeId: string,
    newParentId: string | null,
    absolutePos?: { x: number; y: number },
  ) => void;

  snapChildrenToColumns: (
    parentId: string,
    draggedNodeId: string,
    draggedY: number,
  ) => void;

  reflowParentChildren: (parentId: string) => void;

  addSubComponentNode: (
    parentId: string,
    sectionType: string,
    label: string,
    sectionHeader: string,
    configFile?: string,
    sectionLineNumber?: number,
  ) => string;

  addFeatureNode: (
    parentId: string,
    sectionType: string,
    label: string,
    sectionHeader: string,
    configFile?: string,
    sectionLineNumber?: number,
  ) => string;

  addGroupNode: (
    parentId: string,
    componentGroup: string,
    label: string,
    children: Array<{
      sectionType: string;
      label: string;
      sectionHeader: string;
      sectionLineNumber?: number;
      isFeature: boolean;
      params: Array<{ key: string; value: string }>;
      configFile?: string;
    }>,
    isFeature: boolean,
    configFile?: string,
  ) => string;

  removeFromGroup: (groupNodeId: string, childIndex: number) => void;

  addCommunicationEdge: (sourceId: string, targetId: string, commType: CommunicationType, sourceHandle?: string, targetHandle?: string, isNotIncluded?: boolean) => string;
  addConfigurationEdge: (sourceId: string, targetId: string, hwType: HardwareType, sourceHandle?: string, targetHandle?: string) => string;

  /* Bulk */
  setNodes: (nodes: AppNode[]) => void;
  setEdges: (edges: AppEdge[]) => void;
  clearGraph: () => void;

  /* Sync graph with config store after text edits */
  syncGraphWithConfig: (filename: string) => void;

  /* Auto-arrange */
  /** Toolbar arrange: a structural user gesture, so it records history. */
  autoArrange: () => void;
  /**
   * Builder/sync-driven arrange (#89): layout-only — renames the old
   * autoArrange(false) positional and never touches history.
   */
  arrangeStructurally: () => void;
  fitViewTrigger: number;

  /* Undo / Redo — #89: the stacks are store state and toolbar availability is
     DERIVED from them (selectCanUndo / selectCanRedo). Do not reintroduce
     canUndo/canRedo mirror flags. */
  undoStack: HistoryEntry[];
  redoStack: HistoryEntry[];
  undo: () => void;
  redo: () => void;
  pushHistory: () => void;
}

/** Derived toolbar availability (#89) — single source of truth is the stacks. */
export const selectCanUndo = (s: { undoStack: unknown[] }): boolean => s.undoStack.length > 0;
export const selectCanRedo = (s: { redoStack: unknown[] }): boolean => s.redoStack.length > 0;

/**
 * Remove the config-model sections (or config file for hardware) backing a
 * node. Shared by removeNode and onNodesChange so the Delete key and the ✕
 * button can't drift apart. Does NOT touch the graph store — callers decide
 * when to pushHistory and how to apply the node removal.
 *
 * For hardware nodes the config FILE is only deleted when no other hardware
 * node still references it — two boards can share one multi-MCU file, and
 * deleting one board must not delete the other's sections.
 */
function cleanupRemovedNodeConfig(
  node: AppNode,
  configStore: ReturnType<typeof useConfigStore.getState>,
  allNodes: AppNode[],
): void {
  const d = node.data as Record<string, unknown>;
  const configFile = d.configFile as string | undefined;
  if (!configFile) return;

  if (node.type === 'subComponent' || node.type === 'feature') {
    const sectionHeader = d.sectionHeader as string | undefined;
    if (sectionHeader) {
      configStore.removeSection(configFile, sectionHeader, d.sectionLineNumber as number | undefined);
    }
  } else if (node.type === 'group') {
    const children = d.children as Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string }> | undefined;
    if (children) {
      for (const child of children) {
        const childFile = child.configFile || configFile;
        if (child.sectionHeader) {
          configStore.removeSection(childFile, child.sectionHeader, child.sectionLineNumber);
        }
      }
    }
  } else if (node.type === 'hardware') {
    // Only delete the config file if no OTHER hardware node references it
    const stillReferenced = allNodes.some(
      (n) => n.id !== node.id && n.type === 'hardware'
        && (n.data as Record<string, unknown>).configFile === configFile,
    );
    if (!stillReferenced) {
      configStore.removeConfigFile(configFile);
    }
  }
}

// #84: selection must never reference a deleted node. Walk up the pre-removal parent chain and
// land on the first ancestor that SURVIVED (never a removed one — rev-2 F02: picking `parentId`
// from the removed-node list itself can select a node that died in the same cascade).
function firstSurvivingAncestor(nodesBefore: AppNode[], removedIds: Set<string>, fromId: string): string | null {
  let cur: string | null = fromId;
  const seen = new Set<string>();
  while (cur && removedIds.has(cur) && !seen.has(cur)) {
    seen.add(cur);
    cur = nodesBefore.find((n) => n.id === cur)?.parentId ?? null;
  }
  return cur && !removedIds.has(cur) ? cur : null;
}

// Full cascade closure (root + ALL transitive descendants) — the shared
// definition in utils/graphNodeTree, the same closure removeNodesFromGraph
// applies. The removedNodes list removeNode builds is root+direct children
// only — never trust it for selection: grandchildren under removed
// containers die in the same cascade.
function cascadeRemovedIds(nodesBefore: AppNode[], rootId: string): Set<string> {
  return collectDescendantIds(nodesBefore, rootId);
}

/** Module-level flag: deleteElements fires edge removes before node removes in
 *  the same batch. Set while that batch is in flight so onNodesChange skips its
 *  duplicate history push (the edge push already captured the full state). */
let edgeRemoveBatchPending = false;

/** Mirror law for wholesale snapshot restores (R3-F1): every restored file's
 *  mirror is co-written to the restored raw_text (the model is speaking);
 *  mirrors for files the snapshot no longer holds are dropped; a restored
 *  file with no raw_text (never fetched) keeps its mirror (edit-ahead
 *  semantics for textless models are unchanged). A restored file that never
 *  HAD a mirror still gets one: without a key, the save flush falls back to
 *  editTextByFilename — a mounted-inactive textarea holding pre-undo text —
 *  which would silently undo the restore at the next Save. */
function coWriteMirrors(
  live: Record<string, string>,
  restored: Record<string, { raw_text?: string }>,
): Record<string, string> {
  const next: Record<string, string> = {};
  for (const [file, cf] of Object.entries(restored)) {
    if (typeof cf.raw_text === 'string') next[file] = cf.raw_text;
    else if (file in live) next[file] = live[file];
  }
  return next;
}

export const useGraphStore = create<GraphState>((set, get) => ({
  nodes: [],
  edges: [],
  selectedNodeId: null,
  dragHoverHardwareId: null,
  selectedEdgeId: null,
  fitViewTrigger: 0,
  undoStack: [],
  redoStack: [],

  onNodesChange: (changes) => {
    // ReactFlow dispatches Delete-key node removals through onNodesChange as
    // { type: 'remove' } changes. Route them through the same config cleanup
    // as removeNode so the section is deleted from the config model (not just
    // the graph) and the action is undoable — otherwise the section
    // resurrects on the next syncGraphWithConfig and Ctrl+Z does nothing.
    //
    // deleteElements fires edge removes BEFORE node removes (same batch), and
    // onEdgesChange already pushed a full history snapshot that includes the
    // edges. Pushing again here would snapshot the POST-edge-removal state,
    // so Ctrl+Z would restore the node but not its connection lines. Skip the
    // duplicate push when an edge-remove batch is pending; trash-can deletes
    // (removeNode) are unaffected (single push).
    const removes = changes.filter((c) => c.type === 'remove');
    // #84: set only when the batch kills the selected node — undefined = leave selection alone.
    let reResolvedSelection: string | null | undefined;
    if (removes.length > 0) {
      if (!edgeRemoveBatchPending) {
        get().pushHistory();
      }
      edgeRemoveBatchPending = false;
      const configStore = useConfigStore.getState();
      const nodesSnapshot = get().nodes;
      const removedIds = new Set<string>();
      for (const change of removes) {
        const id = (change as { id: string }).id;
        const node = nodesSnapshot.find((n) => n.id === id);
        if (node) cleanupRemovedNodeConfig(node, configStore, nodesSnapshot);
        for (const deadId of cascadeRemovedIds(nodesSnapshot, id)) removedIds.add(deadId);
      }
      // Re-resolve once for the whole batch (#84): the selection may sit on a
      // transitive descendant of a removed root, not just a removed id itself.
      const sel = get().selectedNodeId;
      if (sel && removedIds.has(sel)) {
        reResolvedSelection = firstSurvivingAncestor(nodesSnapshot, removedIds, sel);
      }
    }
    set((s) => ({
      nodes: sortNodesParentsFirst(applyNodeChanges(changes, s.nodes) as AppNode[]),
    }));
    if (reResolvedSelection !== undefined) set({ selectedNodeId: reResolvedSelection });
  },

  onEdgesChange: (changes) => {
    // Clean up includes for removed configuration edges between hardware nodes
    const removes = changes.filter((c) => c.type === 'remove');
    if (removes.length > 0) {
      // Mark this batch so onNodesChange (fired later by deleteElements) knows
      // the history push already captured the full pre-delete state. Cleared
      // on a microtask: deleteElements fires edge+node triggers synchronously,
      // so the flag is only visible to that same batch — a standalone edge
      // delete (no node changes follow) must not leak the flag forward.
      edgeRemoveBatchPending = true;
      queueMicrotask(() => { edgeRemoveBatchPending = false; });
      get().pushHistory();
      const { nodes, edges } = get();
      removes.forEach((c) => {
        const edge = edges.find((e) => e.id === (c as { id: string }).id);
        if (!edge || (edge.data as Record<string, unknown>)?.edgeType !== 'configuration') return;
        const srcNode = nodes.find((n) => n.id === edge.source);
        const tgtNode = nodes.find((n) => n.id === edge.target);
        if (srcNode?.type !== 'hardware' || tgtNode?.type !== 'hardware') return;
        const srcFile = (srcNode.data as Record<string, unknown>).configFile as string;
        const tgtFile = (tgtNode.data as Record<string, unknown>).configFile as string;
        // Mirror onConnect's include direction: the include always lives in the
        // primary (printer.cfg) file, NOT determined by edge drag direction.
        // A redrawn edge can flip source/target, so keying off direction here
        // would try to comment an include inside the wrong file and silently
        // leave [include toolhead_board.cfg] active.
        const srcIsPrimary = Boolean((srcNode.data as Record<string, unknown>).isPrimary) || basenameOf(srcFile) === 'printer.cfg';
        const tgtIsPrimary = Boolean((tgtNode.data as Record<string, unknown>).isPrimary) || basenameOf(tgtFile) === 'printer.cfg';
        if (srcIsPrimary && !tgtIsPrimary) {
          useConfigStore.getState().removeInclude(srcFile, tgtFile);
        } else {
          useConfigStore.getState().removeInclude(tgtFile, srcFile);
        }
      });
    }
    set((s) => {
      const edges = applyEdgeChanges(changes, s.edges) as AppEdge[];
      // A6: never leave selectedEdgeId pointing at an edge this batch removed.
      return {
        edges,
        ...(s.selectedEdgeId !== null && !edges.some((e) => e.id === s.selectedEdgeId)
          ? { selectedEdgeId: null }
          : {}),
      };
    });
  },

  onConnect: (connection) => {
    if (!connection.source || !connection.target) return;
    // #75: a rejected drop must never arm undo — both guards below sit ABOVE
    // pushHistory (a late guard snapshots the drop and breaks its own pin).
    // Same-node drop: nothing to connect.
    if (connection.source === connection.target) return;
    const { nodes, edges } = get();
    const sourceNode = nodes.find((n) => n.id === connection.source);
    const targetNode = nodes.find((n) => n.id === connection.target);
    if (!sourceNode || !targetNode) return;

    const srcType = sourceNode.type;
    const tgtType = targetNode.type;
    const srcData = sourceNode.data as Record<string, unknown>;
    const tgtData = targetNode.data as Record<string, unknown>;

    // rev-2 F09 + rev-3 R2-4: node identity is NOT enough. Two hardware cards
    // sharing one config file (the named-mainboard [mcu] + [mcu x] shape) would
    // write [include printer.cfg] INTO printer.cfg — a file-level self-include
    // the re-home scan below cannot catch. SBC pairs sharing printer.cfg still
    // pass: they belong to the comm branch, where they legitimately cohabit.
    if (srcType === 'hardware' && tgtType === 'hardware' &&
      srcData.hardwareType !== 'sbc' && tgtData.hardwareType !== 'sbc') {
      const srcFileBase = basenameOf((srcData.configFile as string) || '');
      const tgtFileBase = basenameOf((tgtData.configFile as string) || '');
      if (srcFileBase !== '' && srcFileBase === tgtFileBase) return;
    }

    get().pushHistory();

    // Sub-component/feature → hardware: relationship is now established via parentId, ignore
    if ((srcType === 'subComponent' || srcType === 'feature') && tgtType === 'hardware') {
      return;
    }

    // Hardware ↔ hardware
    if (srcType === 'hardware' && tgtType === 'hardware') {
      const srcHwType = srcData.hardwareType as string;
      const tgtHwType = tgtData.hardwareType as string;
      const involvesSbc = srcHwType === 'sbc' || tgtHwType === 'sbc';

      // Remove any existing edge between this pair
      const existing = edges.filter(
        (e) =>
          (e.source === connection.source && e.target === connection.target) ||
          (e.source === connection.target && e.target === connection.source)
      );

      const id = nextEdgeId();

      if (involvesSbc) {
        // Communication edge (USB/CAN/UART) between SBC and hardware.
        // Default to the comm type already defined in the non-SBC node's MCU config.
        const hwNodeData = srcHwType === 'sbc' ? tgtData : srcData;
        const detectedCommType = detectNodeCommType(hwNodeData);
        const newEdge: AppEdge = {
          id,
          source: connection.source,
          target: connection.target,
          sourceHandle: connection.sourceHandle ?? undefined,
          targetHandle: connection.targetHandle ?? undefined,
          data: { edgeType: 'communication', commType: detectedCommType },
          type: 'communication',
        };
        set((s) => ({
          edges: [...s.edges.filter((e) => !existing.some((ex) => ex.id === e.id)), newEdge],
        }));
      } else {
        // Configuration edge (import relationship) between non-SBC hardware components
        // The source node's configFile gets included into the target's configFile.
        // Find which node is the main file's (primary) to add the include there
        // — main-file detection by BASENAME, like every other consumer (#R2A).
        const srcConfigFile = srcData.configFile as string;
        const tgtConfigFile = tgtData.configFile as string;
        const srcIsPrimary = Boolean(srcData.isPrimary) || basenameOf(srcConfigFile) === 'printer.cfg';
        const tgtIsPrimary = Boolean(tgtData.isPrimary) || basenameOf(tgtConfigFile) === 'printer.cfg';
        const color = getHardwareHexColor(srcHwType);
        // Normalize direction: the edge always points FROM the included
        // (non-primary) node TO the including (primary) node, mirroring
        // graphBuilder's convention. Draw direction is arbitrary; showing it
        // verbatim would label the primary as "source" half the time.
        // When the primary was drawn as source, swap so the non-primary
        // (included) node becomes the source.
        const swapDirection = srcIsPrimary && !tgtIsPrimary;
        const normalizedSource = swapDirection ? connection.target : connection.source;
        const normalizedTarget = swapDirection ? connection.source : connection.target;
        const newEdge: AppEdge = {
          id,
          source: normalizedSource,
          target: normalizedTarget,
          sourceHandle: connection.sourceHandle ?? undefined,
          targetHandle: connection.targetHandle ?? undefined,
          data: { edgeType: 'configuration', sourceHardwareType: srcHwType as HardwareType, color },
          type: 'configuration',
        };
        set((s) => ({
          edges: [...s.edges.filter((e) => !existing.some((ex) => ex.id === e.id)), newEdge],
        }));
        // Only touch the include relationship when this pair wasn't already
        // connected. Redrawing an existing edge (e.g. toolhead↔mainboard)
        // would otherwise remove→re-add the identical include, marking the
        // config dirty with a blank diff. Direction never matters here: the
        // include target is decided by which node holds printer.cfg, so
        // redrawing the same pair in either direction changes nothing.
        if (existing.length === 0) {
          // Include handling:
          // - If one side is primary/printer.cfg, always include non-primary in printer.cfg.
          // - Otherwise preserve drag direction (target includes source).
          // #75: ONE FILE, ONE HOLDER. Decide the pair ONCE here so the re-home
          // scan below and the addInclude write cannot diverge.
          const swapPair = srcIsPrimary && !tgtIsPrimary;
          const holderFile = swapPair ? srcConfigFile : tgtConfigFile;
          const includedFile = swapPair ? tgtConfigFile : srcConfigFile;
          // #75: re-home like a wire move — comment the included file out of
          // every holder that still lists it (removeInclude idiom = comment,
          // undo re-activates in place) and drop the now-stale configuration
          // edges, BEFORE writing the new include.
          const configStore = useConfigStore.getState();
          for (const [holderPath, holderCfg] of Object.entries(configStore.configFiles)) {
            // rev-2 F11: NO skip for the destination file — a different path
            // spelling of the same basename ('./sub/A.cfg' vs 'sub/A.cfg')
            // there would survive a string-keyed dedupe and leave TWO active
            // includes in one file. Comment every basename match EVERYWHERE,
            // then addInclude re-activates/writes exactly ONE in the new holder.
            const holderSec = holderCfg.sections.find((sec) =>
              sec.section_type === 'include' && !sec.is_commented_out &&
              resolveIncludeKey([sec.section_name], includedFile) !== undefined);
            if (!holderSec) continue;
            // removeInclude matches the holder's OWN stored pattern string,
            // which may differ from the new holder's spelling — pass section_name.
            configStore.removeInclude(holderPath, holderSec.section_name);
            // rev-3 R2-5: basename filter-then-prefer-isPrimary — a variable-
            // equality find can return the SBC on printer.cfg (the builder
            // inserts it FIRST).
            const holderBase = basenameOf(holderPath);
            const holderCands = get().nodes.filter((n) => n.type === 'hardware' &&
              (basenameOf(((n.data as Record<string, unknown>).configFile as string) || '') === holderBase));
            const holderId = resolvePrimaryHardwareNode(holderCands)?.id;
            if (holderId) set((s) => ({ edges: s.edges.filter((e) =>
              // Either direction of the stale pair dies; the edge just written
              // for the NEW holder is not stale — the mirror must stay
              // complete for it (law 4).
              e.id === id || (e.data as Record<string, unknown>)?.edgeType !== 'configuration' ||
              !((e.source === normalizedSource && e.target === holderId) ||
                (e.source === holderId && e.target === normalizedSource))) }));
          }
          useConfigStore.getState().addInclude(holderFile, includedFile);
        }
      }
      return;
    }

    // Default: configuration edge
    const id = nextEdgeId();
    const color = getHardwareHexColor((tgtData?.hardwareType as string) || (srcData?.hardwareType as string) || 'other');
    const newEdge: AppEdge = {
      id,
      source: connection.source,
      target: connection.target,
      sourceHandle: connection.sourceHandle ?? undefined,
      targetHandle: connection.targetHandle ?? undefined,
      data: { edgeType: 'configuration', sourceHardwareType: 'other', color },
      type: 'configuration',
    };
    set((s) => ({ edges: [...s.edges, newEdge] }));
  },

  addNode: (node) => { get().pushHistory(); set((s) => ({ nodes: sortNodesParentsFirst([...s.nodes, node]) })); },
  removeNode: (id) => {
    get().pushHistory();
    const state = get();
    const node = state.nodes.find((n) => n.id === id);

    // Collect all nodes being removed (the target + its children)
    const childNodes = state.nodes.filter((n) => n.parentId === id);
    const removedNodes = node ? [node, ...childNodes] : childNodes;

    // Remove corresponding config sections for each removed node
    const configStore = useConfigStore.getState();
    const allNodes = state.nodes;
    for (const rn of removedNodes) {
      cleanupRemovedNodeConfig(rn, configStore, allNodes);
    }

    set((s) => {
      const removedIds = new Set(removedNodes.map((n) => n.id));
      const keptEdges = s.edges.filter((e) => !removedIds.has(e.source) && !removedIds.has(e.target));
      return {
        nodes: s.nodes.filter((n) => !removedIds.has(n.id)),
        edges: keptEdges,
        // A6: the cascade can filter away the selected edge — never let it dangle.
        ...(s.selectedEdgeId !== null && !keptEdges.some((e) => e.id === s.selectedEdgeId)
          ? { selectedEdgeId: null }
          : {}),
      };
    });

    // #84: never leave selectedNodeId pointing at a node this cascade deleted.
    // Use the FULL transitive closure of the pre-removal snapshot (removedNodes
    // above is root+direct children only), then walk the parent chain to the
    // first ancestor that survived — null if the whole chain died.
    const sel = state.selectedNodeId;
    if (sel) {
      const closure = cascadeRemovedIds(state.nodes, id);
      if (closure.has(sel)) {
        set({ selectedNodeId: firstSurvivingAncestor(state.nodes, closure, sel) });
      }
    }
  },

  removeNodeFromGraph: (id) => {
    set((s) => removeNodesFromGraph(s.nodes, s.edges, id));
  },

  duplicateNode: (id) => {
    get().pushHistory();
    const state = get();
    const node = state.nodes.find((n) => n.id === id);
    if (!node) return;
    const newId = nextNodeId();

    const configStore = useConfigStore.getState();
    const d = node.data as Record<string, unknown>;
    const cloneData: Record<string, unknown> = { ...node.data };

    // Config seam for the pure clone helpers (utils/graphClone.ts): the
    // snapshot + bound actions captured once, exactly as the pre-split
    // action did — uniqueness scans see the snapshot, reads/writes run live.
    const cloneDeps: CloneConfigDeps = {
      configFiles: configStore.configFiles,
      schemas: configStore.schemas,
      getSection: configStore.getSection,
      addSection: configStore.addSection,
    };

    if (node.type === 'hardware') {
      const hwType = (d.hardwareType as string) || 'other';
      const plan = planHardwareClone(d, cloneDeps);
      if (plan) {
        // Create the new config file FIRST so every later read (including
        // detectNodeCommType) sees the clone's sections.
        configStore.updateConfigFile(plan.newFilename, plan.newFile);
        Object.assign(cloneData, plan.cloneDataUpdates);

        // Clone the hardware node first
        set((s) => ({ nodes: sortNodesParentsFirst([...s.nodes, buildClonedNode(node, newId, cloneData)]) }));

        // Copy child nodes (sub-components, features, groups) from the original hardware node
        const childNodes = state.nodes.filter((n) => n.parentId === id);
        for (const child of childNodes) {
          const childId = nextNodeId();
          set((s) => ({
            nodes: sortNodesParentsFirst([...s.nodes, buildHardwareChildClone(child, childId, newId, plan.newFilename)]),
          }));
        }

        // Add communication edge from SBC if one exists for the original
        const sbcNode = state.nodes.find(
          (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).hardwareType === 'sbc',
        );
        if (sbcNode && hwType !== 'sbc') {
          const commType = detectNodeCommType(cloneData);
          get().addCommunicationEdge(sbcNode.id, newId, commType);
        }

        return;
      }
    } else if (node.type === 'subComponent' || node.type === 'feature') {
      // Duplicate the config section too; a null result (no file/header or
      // unresolvable section) leaves cloneData untouched, as before.
      const updates = cloneSectionNodeData(d, cloneDeps);
      if (updates) Object.assign(cloneData, updates);
    } else if (node.type === 'group') {
      const updates = cloneGroupChildrenData(d, cloneDeps);
      if (updates) Object.assign(cloneData, updates);
    }

    const clone: AppNode = buildClonedNode(node, newId, cloneData);
    set((s) => ({ nodes: sortNodesParentsFirst([...s.nodes, clone]) }));
  },

  updateNodeData: (id, data) =>
    set((s) => ({
      nodes: s.nodes.map((n) =>
        n.id === id ? { ...n, data: { ...n.data, ...data } } : n,
      ) as AppNode[],
    })),

  renameFileOnGraph: (oldName, newName) =>
    // Review R1-F5: a file rename must repoint BOTH identity families —
    // node-level data.configFile AND group children's configFile. graphSync
    // step 3 keys membership `configFile|header#line`; a child left on the
    // old path keys the OLD string while the sections key the NEW one, so
    // every section of a renamed file inside an expanded group loses its
    // suppression and gets a duplicate card. (mcuPrimary has the same law
    // as applyGroupChildRenames; this is the rename-path twin.)
    set((s) => ({
      nodes: s.nodes.map((n) => {
        const d = n.data as Record<string, unknown>;
        const touches = d.configFile === oldName;
        const ch = d.children as Array<Record<string, unknown>> | undefined;
        const childHits = Array.isArray(ch) && ch.some((c) => c.configFile === oldName);
        if (!touches && !childHits) return n;
        const nextData: Record<string, unknown> = touches ? { ...d, configFile: newName } : { ...d };
        if (childHits) {
          nextData.children = (ch as Array<Record<string, unknown>>).map((c) =>
            c.configFile === oldName ? { ...c, configFile: newName } : c,
          );
        }
        return { ...n, data: nextData } as AppNode;
      }) as AppNode[],
    })),

  setSelectedNode: (id) => {
    const prevId = get().selectedNodeId;
    set({ selectedNodeId: id });

    const prevNode = get().nodes.find((n) => n.id === prevId);
    const newNode = id ? get().nodes.find((n) => n.id === id) : null;
    const prevParentId = prevNode?.parentId;
    const newParentId = newNode?.parentId;

    set((s) => ({
      nodes: s.nodes.map((n) => {
        const isChildNode = n.type === 'subComponent' || n.type === 'feature' || n.type === 'group' || n.type === 'customGroup';
        if (isChildNode && n.id === prevId && n.id !== id) return { ...n, zIndex: CHILD_NODE_Z_INDEX };
        if (isChildNode && n.id === id) return { ...n, zIndex: ACTIVE_CHILD_Z_INDEX };
        if (n.id === prevParentId && n.id !== newParentId) return { ...n, zIndex: HARDWARE_Z_INDEX };
        if (n.id === newParentId) return { ...n, zIndex: SELECTED_PARENT_Z_INDEX };
        return n;
      }) as AppNode[],
    }));

    // Reflow the parent of the old selection
    if (prevId && prevId !== id) {
      if (prevParentId) get().reflowParentChildren(prevParentId);
    }
    // Reflow the parent of the new selection
    if (id) {
      if (newParentId) get().reflowParentChildren(newParentId);
    }
  },

  setDragHoverHardwareId: (id) => set({ dragHoverHardwareId: id }),

  addEdge: (edge) => set((s) => ({ edges: [...s.edges, edge] })),
  removeEdge: (id) => {
    get().pushHistory();
    set((s) => ({ edges: s.edges.filter((e) => e.id !== id) }));
  },
  setSelectedEdge: (id) => set({ selectedEdgeId: id }),

  updateEdgeData: (id, data) =>
    set((s) => ({
      edges: s.edges.map((e) =>
        e.id === id ? { ...e, data: { ...e.data, ...data } } : e,
      ) as AppEdge[],
    })),

  repointConfigEdge: (id, newSourceId, newTargetId) => {
    const { edges, nodes } = get();
    const edge = edges.find((e) => e.id === id);
    if (!edge) return;
    const configStore = useConfigStore.getState();

    // Snapshot BEFORE any mutation so one undo restores edge + includes.
    get().pushHistory();

    // Resolve the file include that the OLD edge represents, then comment it out
    const oldSrc = nodes.find((n) => n.id === edge.source);
    const oldTgt = nodes.find((n) => n.id === edge.target);
    const oldSrcFile = (oldSrc?.data as Record<string, unknown> | undefined)?.configFile as string | undefined;
    const oldTgtFile = (oldTgt?.data as Record<string, unknown> | undefined)?.configFile as string | undefined;
    if (oldSrcFile && oldTgtFile && oldSrcFile !== oldTgtFile) {
      const oldSrcPrimary = Boolean((oldSrc?.data as Record<string, unknown> | undefined)?.isPrimary) || basenameOf(oldSrcFile) === 'printer.cfg';
      if (oldSrcPrimary) {
        configStore.removeInclude(oldSrcFile, oldTgtFile);
      } else {
        configStore.removeInclude(oldTgtFile, oldSrcFile);
      }
    }

    // Update the edge to point at the new pair (normalized: included → holder,
    // i.e. exactly one primary involved ⇒ source = NON-primary, target = the
    // PRIMARY — the same law the builder, onConnect and the sync mirror use).
    const newSrc = nodes.find((n) => n.id === newSourceId);
    const newTgt = nodes.find((n) => n.id === newTargetId);
    const newSrcFile = (newSrc?.data as Record<string, unknown> | undefined)?.configFile as string | undefined;
    const newTgtFile = (newTgt?.data as Record<string, unknown> | undefined)?.configFile as string | undefined;
    const newSrcPrimary = Boolean((newSrc?.data as Record<string, unknown> | undefined)?.isPrimary) || basenameOf(newSrcFile ?? '') === 'printer.cfg';
    const newTgtPrimary = Boolean((newTgt?.data as Record<string, unknown> | undefined)?.isPrimary) || basenameOf(newTgtFile ?? '') === 'printer.cfg';
    // Neither/neither (or both) keeps the drawn direction — the include branch
    // below already writes the include into the TARGET's file for that shape.
    const swapDirection = newSrcPrimary && !newTgtPrimary;
    const normalizedSource = swapDirection ? newTargetId : newSourceId;
    const normalizedTarget = swapDirection ? newSourceId : newTargetId;

    set((s) => ({
      edges: s.edges.map((e) =>
        e.id === id ? { ...e, source: normalizedSource, target: normalizedTarget } : e,
      ) as AppEdge[],
    }));

    // Add the include for the new pair (primary includes non-primary)
    if (newSrcFile && newTgtFile && newSrcFile !== newTgtFile) {
      if (newSrcPrimary && !newTgtPrimary) {
        configStore.addInclude(newSrcFile, newTgtFile);
      } else {
        configStore.addInclude(newTgtFile, newSrcFile);
      }
    }
  },

  addHardwareNode: (hwType, label, configFile, position, mcuName) => {
    const id = nextNodeId();
    const pos = position || { x: Math.random() * 600, y: Math.random() * 400 };
    const { width, height } = computeHardwareSize(0, 0);
    const node: Node = {
      id,
      type: 'hardware',
      position: pos,
      zIndex: HARDWARE_Z_INDEX,
      style: { width, height },
      data: {
        label,
        hardwareType: hwType,
        configFile,
        mcuName: mcuName ?? '',
        sections: [],
        hasErrors: false,
        validationStatus: 'valid',
      },
    };
    set((s) => ({ nodes: [...s.nodes, node as AppNode] }));
    return id;
  },

  addSubComponentNode: (parentId, sectionType, label, sectionHeader, configFile, sectionLineNumber) => {
    const id = nextNodeId();

    // Resolve config file from parent hardware node if not provided
    const resolvedFile = configFile || (() => {
      if (!parentId) return '';
      const parent = get().nodes.find((n) => n.id === parentId);
      return (parent?.data as Record<string, unknown>)?.configFile as string || '';
    })();

    // Determine component group from section type
    const componentGroup = getComponentGroup(sectionType);
    const sectionSnapshot = getSectionSnapshot(resolvedFile, sectionHeader, sectionType, sectionLineNumber);

    // If no parent, place as standalone top-level node
    if (!parentId) {
      const node: Node = {
        id,
        type: 'subComponent',
        position: { x: 100 + Math.random() * 400, y: 100 + Math.random() * 300 },
        zIndex: CHILD_NODE_Z_INDEX,
        data: {
          label,
          sectionType,
          sectionHeader,
          sectionLineNumber,
          componentGroup,
          section: sectionSnapshot,
          parentHardwareId: null,
          configFile: resolvedFile,
          hasErrors: false,
          validationStatus: 'valid',
          isStandalone: true,
        },
      };
      set((s) => ({ nodes: [...s.nodes, node as AppNode] }));
      return id;
    }

    // Count current right-side children (sub-components + non-feature groups)
    const rightChildren = get().nodes.filter((n) => {
      if (n.parentId !== parentId) return false;
      const d = n.data as Record<string, unknown>;
      return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
    });
    const rightIdx = rightChildren.length;

    // Position is relative to the parent hardware node
    const pos = { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT + rightIdx * CHILD_SLOT_HEIGHT };

    const node: Node = {
      id,
      type: 'subComponent',
      position: pos,
      parentId,
      zIndex: CHILD_NODE_Z_INDEX,
      data: {
        label,
        sectionType,
        sectionHeader,
        sectionLineNumber,
        componentGroup,
        section: sectionSnapshot,
        parentHardwareId: parentId,
        configFile: resolvedFile,
        hasErrors: false,
          validationStatus: 'valid',
      },
    };

    set((s) => {
      // Recompute parent container size
      const leftCount = s.nodes.filter((n) => {
        if (n.parentId !== parentId) return false;
        const d = n.data as Record<string, unknown>;
        return n.type === 'feature' || (n.type === 'group' && d.isFeature);
      }).length;
      const newRightCount = rightIdx + 1;
      const { width, height } = computeHardwareSize(leftCount, newRightCount);

      return {
        nodes: sortNodesParentsFirst([
          ...s.nodes.map((n) =>
            n.id === parentId ? { ...n, style: { ...n.style, width, height } } : n,
          ),
          node as AppNode,
        ]),
        // No edge — parent relationship is established via parentId
      };
    });
    return id;
  },

  addFeatureNode: (parentId, sectionType, label, sectionHeader, configFile, sectionLineNumber) => {
    const id = nextNodeId();
    const componentGroup = getComponentGroup(sectionType, true);

    // Resolve config file from parent hardware node if not provided
    const resolvedFile = configFile || (() => {
      if (!parentId) return '';
      const parent = get().nodes.find((n) => n.id === parentId);
      return (parent?.data as Record<string, unknown>)?.configFile as string || '';
    })();
    const sectionSnapshot = getSectionSnapshot(resolvedFile, sectionHeader, sectionType, sectionLineNumber);

    // If no parent, place as standalone top-level node
    if (!parentId) {
      const node: Node = {
        id,
        type: 'feature',
        position: { x: 100 + Math.random() * 400, y: 100 + Math.random() * 300 },
        zIndex: CHILD_NODE_Z_INDEX,
        data: {
          label,
          sectionType,
          componentGroup,
          sectionHeader,
          sectionLineNumber,
          section: sectionSnapshot,
          parentId: null,
          configFile: resolvedFile,
          hasErrors: false,
          validationStatus: 'valid',
          isStandalone: true,
        },
      };
      set((s) => ({ nodes: [...s.nodes, node as AppNode] }));
      return id;
    }

    // Count current left-side children (features + feature groups)
    const leftChildren = get().nodes.filter((n) => {
      if (n.parentId !== parentId) return false;
      const d = n.data as Record<string, unknown>;
      return n.type === 'feature' || (n.type === 'group' && d.isFeature);
    });
    const leftIdx = leftChildren.length;

    // Position is relative to the parent hardware node
    const pos = { x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT + leftIdx * CHILD_SLOT_HEIGHT };

    const node: Node = {
      id,
      type: 'feature',
      position: pos,
      parentId,
      zIndex: CHILD_NODE_Z_INDEX,
      data: {
        label,
        sectionType,
        componentGroup,
        sectionHeader,
        sectionLineNumber,
        section: sectionSnapshot,
        parentId,
        configFile: resolvedFile,
        hasErrors: false,
          validationStatus: 'valid',
      },
    };

    set((s) => {
      // Recompute parent container size
      const rightCount = s.nodes.filter((n) => {
        if (n.parentId !== parentId) return false;
        const d = n.data as Record<string, unknown>;
        return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
      }).length;
      const newLeftCount = leftIdx + 1;
      const { width, height } = computeHardwareSize(newLeftCount, rightCount);

      return {
        nodes: sortNodesParentsFirst([
          ...s.nodes.map((n) =>
            n.id === parentId ? { ...n, style: { ...n.style, width, height } } : n,
          ),
          node as AppNode,
        ]),
      };
    });
    return id;
  },

  addGroupNode: (parentId, componentGroup, label, children, isFeature, configFile) => {
    const id = nextNodeId();

    // Resolve config file from parent hardware node if not provided
    const resolvedFile = configFile || (() => {
      const parent = get().nodes.find((n) => n.id === parentId);
      return (parent?.data as Record<string, unknown>)?.configFile as string || '';
    })();

    // Count siblings in the same column
    const sameColumnChildren = get().nodes.filter((n) => {
      if (n.parentId !== parentId) return false;
      const d = n.data as Record<string, unknown>;
      return isFeature
        ? n.type === 'feature' || (n.type === 'group' && d.isFeature)
        : n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
    });
    const colIdx = sameColumnChildren.length;

    // Position relative to parent hardware node
    const pos = {
      x: isFeature ? CHILD_LEFT_X : CHILD_RIGHT_X,
      y: CONTAINER_HEADER_HEIGHT + colIdx * CHILD_SLOT_HEIGHT,
    };

    const node: Node = {
      id,
      type: 'group',
      position: pos,
      parentId,
      zIndex: CHILD_NODE_Z_INDEX,
      data: {
        label,
        componentGroup,
        isFeature,
        children,
        parentHardwareId: parentId,
        configFile: resolvedFile,
        hasErrors: false,
        validationStatus: 'valid',
      },
    };

    set((s) => {
      // Recompute parent container size
      const leftCount = s.nodes.filter((n) => {
        if (n.parentId !== parentId) return false;
        const d = n.data as Record<string, unknown>;
        return n.type === 'feature' || (n.type === 'group' && d.isFeature);
      }).length;
      const rightCount = s.nodes.filter((n) => {
        if (n.parentId !== parentId) return false;
        const d = n.data as Record<string, unknown>;
        return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
      }).length;

      const newLeftCount = isFeature ? leftCount + 1 : leftCount;
      const newRightCount = isFeature ? rightCount : rightCount + 1;
      const { width, height } = computeHardwareSize(newLeftCount, newRightCount);

      return {
        nodes: sortNodesParentsFirst([
          ...s.nodes.map((n) =>
            n.id === parentId ? { ...n, style: { ...n.style, width, height } } : n,
          ),
          node as AppNode,
        ]),
      };
    });
    return id;
  },

  removeFromGroup: (groupNodeId, childIndex) => {
    // #79 law (same as reparentNode): the no-op guards return BEFORE
    // pushHistory — a rejected drop must never arm a no-op undo.
    const nodesBefore = get().nodes;
    const groupNode = nodesBefore.find((n) => n.id === groupNodeId);
    if (!groupNode || groupNode.type !== 'group') return;
    const groupData = groupNode.data as GroupNodeData;
    const parentId = groupNode.parentId as string | undefined;
    const children = [...(groupData.children || [])];
    const [removedChild] = children.splice(childIndex, 1);
    if (!removedChild) return;
    get().pushHistory();

    if (children.length <= 1) {
      // Dissolve the group: remove it, add remaining + removed as standalone nodes
      set((s) => ({ nodes: s.nodes.filter((n) => n.id !== groupNodeId) as AppNode[] }));
      // #84: dissolving deletes the group node itself — if it was selected,
      // re-resolve to the first ancestor that survived the dissolve (the parent
      // hardware node, else null) instead of leaving the selection dangling.
      if (get().selectedNodeId === groupNodeId) {
        set({ selectedNodeId: firstSurvivingAncestor(nodesBefore, new Set([groupNodeId]), groupNodeId) });
      }
      if (parentId) {
        if (children.length === 1) {
          const remaining = children[0];
          if (remaining.isFeature) {
            get().addFeatureNode(parentId, remaining.sectionType, remaining.label, remaining.sectionHeader, remaining.configFile, remaining.sectionLineNumber);
          } else {
            get().addSubComponentNode(parentId, remaining.sectionType, remaining.label, remaining.sectionHeader, remaining.configFile, remaining.sectionLineNumber);
          }
        }
        if (removedChild.isFeature) {
          get().addFeatureNode(parentId, removedChild.sectionType, removedChild.label, removedChild.sectionHeader, removedChild.configFile, removedChild.sectionLineNumber);
        } else {
          get().addSubComponentNode(parentId, removedChild.sectionType, removedChild.label, removedChild.sectionHeader, removedChild.configFile, removedChild.sectionLineNumber);
        }
        get().reflowParentChildren(parentId);
      }
    } else {
      // Remove child from group and add as standalone node
      set((s) => ({
        nodes: s.nodes.map((n) =>
          n.id === groupNodeId ? { ...n, data: { ...n.data, children } } : n
        ) as AppNode[],
      }));
      if (parentId) {
        if (removedChild.isFeature) {
          get().addFeatureNode(parentId, removedChild.sectionType, removedChild.label, removedChild.sectionHeader, removedChild.configFile, removedChild.sectionLineNumber);
        } else {
          get().addSubComponentNode(parentId, removedChild.sectionType, removedChild.label, removedChild.sectionHeader, removedChild.configFile, removedChild.sectionLineNumber);
        }
        get().reflowParentChildren(parentId);
      }
    }
  },

  toggleHardwareCollapse: (id) => {
    let isExpanding = false;
    set((s) => {
      const hwNode = s.nodes.find((n) => n.id === id);
      if (!hwNode) return s;
      const currentData = hwNode.data as Record<string, unknown>;
      const isCollapsed = !(currentData.collapsed as boolean);
      if (!isCollapsed) isExpanding = true; // isCollapsed=false means result is expanded

      // Compute expanded size based on current children
      const children = s.nodes.filter((n) => n.parentId === id);
      const leftCount = children.filter((n) => {
        const d = n.data as Record<string, unknown>;
        return n.type === 'feature' || (n.type === 'group' && d.isFeature);
      }).length;
      const rightCount = children.filter((n) => {
        const d = n.data as Record<string, unknown>;
        return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
      }).length;
      const expandedSize = computeHardwareSize(leftCount, rightCount);

      const newW = isCollapsed ? COLLAPSED_WIDTH : expandedSize.width;
      const newH = isCollapsed ? COLLAPSED_HEIGHT : expandedSize.height;

      // After changing this node's size, push other hardware nodes away to prevent overlap
      const GAP = 20;
      const otherHardware = s.nodes.filter(
        (n) => n.type === 'hardware' && n.id !== id && !n.parentId,
      );
      const newHwPos = { ...hwNode.position };

      // Build updated peer list with their current sizes so we can nudge them
      const peerPositions = new Map<string, { x: number; y: number }>();
      for (const peer of otherHardware) {
        const pw = (peer.style?.width as number) || COLLAPSED_WIDTH;
        const ph = (peer.style?.height as number) || COLLAPSED_HEIGHT;
        let px = peer.position.x;
        let py = peer.position.y;

        // Simple axis-aligned push: find if this peer overlaps the expanded node
        let iterations = 0;
        while (iterations++ < 50) {
          const overlapX =
            px < newHwPos.x + newW + GAP &&
            px + pw > newHwPos.x - GAP &&
            py < newHwPos.y + newH + GAP &&
            py + ph > newHwPos.y - GAP;

          if (!overlapX) break;
          // Push rightward (same strategy as drag-stop resolveOverlap)
          px = newHwPos.x + newW + GAP;
        }
        peerPositions.set(peer.id, { x: px, y: py });
      }

      return {
        nodes: s.nodes.map((n) => {
          if (n.id === id) {
            return {
              ...n,
              data: { ...n.data, collapsed: isCollapsed },
              style: {
                ...n.style,
                width: newW,
                height: newH,
              },
            };
          }
          if (n.parentId === id) {
            return { ...n, hidden: isCollapsed };
          }
          const newPos = peerPositions.get(n.id);
          if (newPos) {
            return { ...n, position: newPos };
          }
          return n;
        }) as AppNode[],
      };
    });
    // When expanding, reflow children back to their canonical column positions
    if (isExpanding) {
      get().reflowParentChildren(id);
    }
  },

  snapChildrenToColumns: (parentId, draggedNodeId, draggedY) => {
    set((s) => {
      const newNodes = [...s.nodes] as AppNode[];
      const selectedId = s.selectedNodeId;

      // Classify children into left (features) and right (components) columns
      const leftChildren: AppNode[] = [];
      const rightChildren: AppNode[] = [];
      for (const n of newNodes) {
        if (n.parentId !== parentId) continue;
        const d = n.data as Record<string, unknown>;
        const isFeatureCol = n.type === 'feature' || (n.type === 'group' && !!d.isFeature);
        if (isFeatureCol) {
          leftChildren.push(n);
        } else if (n.type === 'subComponent' || (n.type === 'group' && !d.isFeature)) {
          rightChildren.push(n);
        }
      }

      // For the column containing the dragged node, sort by Y but use the
      // dragged node's new Y to determine its insertion position. Positions
      // accumulate variable slot heights (getNodeSlotHeight) so expanded
      // groups don't overlap the tiles stacked after them — mirroring
      // reflowParentChildren instead of the fixed CHILD_SLOT_HEIGHT.
      const sortColumn = (col: AppNode[]) => {
        col.sort((a, b) => {
          const ay = a.id === draggedNodeId ? draggedY : a.position.y;
          const by = b.id === draggedNodeId ? draggedY : b.position.y;
          return ay - by;
        });
        let yOffset = CONTAINER_HEADER_HEIGHT;
        for (const child of col) {
          const idx = newNodes.findIndex((n) => n.id === child.id);
          if (idx >= 0) {
            const isLeft = leftChildren.includes(child);
            newNodes[idx] = {
              ...newNodes[idx],
              position: {
                x: isLeft ? CHILD_LEFT_X : CHILD_RIGHT_X,
                y: yOffset,
              },
            };
            yOffset += getNodeSlotHeight(newNodes[idx], selectedId);
          }
        }
      };

      sortColumn(leftChildren);
      sortColumn(rightChildren);

      // Resize parent to fit the taller column (variable heights, like reflow)
      const totalLeft = leftChildren.reduce(
        (acc, child) => acc + getNodeSlotHeight(child, selectedId),
        CONTAINER_HEADER_HEIGHT,
      ) - CONTAINER_HEADER_HEIGHT;
      const totalRight = rightChildren.reduce(
        (acc, child) => acc + getNodeSlotHeight(child, selectedId),
        CONTAINER_HEADER_HEIGHT,
      ) - CONTAINER_HEADER_HEIGHT;
      const pIdx = newNodes.findIndex((n) => n.id === parentId);
      if (pIdx >= 0) {
        const pData = newNodes[pIdx].data as Record<string, unknown>;
        const isCollapsed = !!pData.collapsed;
        if (!isCollapsed) {
          const newHeight = CONTAINER_HEADER_HEIGHT + Math.max(totalLeft, totalRight, 0) + CONTAINER_PADDING_BOTTOM;
          newNodes[pIdx] = {
            ...newNodes[pIdx],
            style: { ...newNodes[pIdx].style, width: CONTAINER_WIDTH, height: Math.max(newHeight, 160) },
          };
        }
      }

      return { nodes: newNodes };
    });
  },

  reflowParentChildren: (parentId) => {
    set((s) => {
      const selectedId = s.selectedNodeId;
      const newNodes = [...s.nodes] as AppNode[];

      const children = newNodes.filter((n) => n.parentId === parentId);
      const leftChildren = children
        .filter((n) => {
          const d = n.data as Record<string, unknown>;
          return n.type === 'feature' || (n.type === 'group' && !!d.isFeature);
        })
        .sort((a, b) => a.position.y - b.position.y);
      const rightChildren = children
        .filter((n) => {
          const d = n.data as Record<string, unknown>;
          return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
        })
        .sort((a, b) => a.position.y - b.position.y);

      const getSlotH = (node: AppNode) => getNodeSlotHeight(node, selectedId);

      // Reposition left column with variable heights
      let yOffset = CONTAINER_HEADER_HEIGHT;
      for (const child of leftChildren) {
        const idx = newNodes.findIndex((n) => n.id === child.id);
        if (idx >= 0) {
          newNodes[idx] = { ...newNodes[idx], position: { x: CHILD_LEFT_X, y: yOffset } };
          yOffset += getSlotH(newNodes[idx]);
        }
      }
      const leftTotal = yOffset - CONTAINER_HEADER_HEIGHT;

      // Reposition right column with variable heights
      yOffset = CONTAINER_HEADER_HEIGHT;
      for (const child of rightChildren) {
        const idx = newNodes.findIndex((n) => n.id === child.id);
        if (idx >= 0) {
          newNodes[idx] = { ...newNodes[idx], position: { x: CHILD_RIGHT_X, y: yOffset } };
          yOffset += getSlotH(newNodes[idx]);
        }
      }
      const rightTotal = yOffset - CONTAINER_HEADER_HEIGHT;

      // Resize parent to fit the taller column
      const pIdx = newNodes.findIndex((n) => n.id === parentId);
      if (pIdx >= 0) {
        const pData = newNodes[pIdx].data as Record<string, unknown>;
        if (!pData.collapsed) {
          const newHeight = CONTAINER_HEADER_HEIGHT + Math.max(leftTotal, rightTotal, 0) + CONTAINER_PADDING_BOTTOM;
          newNodes[pIdx] = {
            ...newNodes[pIdx],
            style: { ...newNodes[pIdx].style, height: Math.max(newHeight, 160) },
          };
        }
      }

      return { nodes: newNodes };
    });
  },

  addCustomGroupNode: (label, color, position, parentId) => {
    const id = nextNodeId();
    const pos = position || { x: Math.random() * 500 + 100, y: Math.random() * 300 + 100 };
    const { width, height } = computeHardwareSize(0, 0);
    const node: Node = {
      id,
      type: 'customGroup',
      position: pos,
      parentId: parentId ?? undefined,
      style: { width, height },
      data: {
        label,
        color,
        collapsed: false,
        hasErrors: false,
        validationStatus: 'valid',
      },
    };
    set((s) => ({ nodes: [...s.nodes, node as AppNode] }));
    return id;
  },

  reparentNode: (nodeId, newParentId, absolutePos) => {
    const currentState = get();
    const node = currentState.nodes.find((n) => n.id === nodeId);
    if (!node) return;

    const oldParentId = node.parentId ?? null;
    if (oldParentId === newParentId) return;

    // #79: no-op drops (node not found, same-parent drag-in-place/snap-back) return above —
    // only a real reparent arms undo.
    get().pushHistory();

    const oldParentNode = oldParentId ? currentState.nodes.find((n) => n.id === oldParentId) || null : null;
    const newParentNode = newParentId ? currentState.nodes.find((n) => n.id === newParentId) || null : null;

    // Compute new position
    let newX = absolutePos ? absolutePos.x : node.position.x;
    let newY = absolutePos ? absolutePos.y : node.position.y;

    if (newParentNode) {
      // Snap to grid: determine column and row based on node type
      const nodeData = node.data as Record<string, unknown>;
      const isFeatureColumn = node.type === 'feature' || (node.type === 'group' && !!nodeData.isFeature);
      const existingSiblings = currentState.nodes.filter((n) => {
        if (n.parentId !== newParentId || n.id === nodeId) return false;
        const d = n.data as Record<string, unknown>;
        if (isFeatureColumn) {
          return n.type === 'feature' || (n.type === 'group' && !!d.isFeature);
        }
        return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
      });
      const slotIdx = existingSiblings.length;
      newX = isFeatureColumn ? CHILD_LEFT_X : CHILD_RIGHT_X;
      newY = CONTAINER_HEADER_HEIGHT + slotIdx * CHILD_SLOT_HEIGHT;
    } else if (absolutePos) {
      newX = absolutePos.x;
      newY = absolutePos.y;
    }

    // Gather config info before state update
    const nodeData = node.data as Record<string, unknown>;
    const sectionHeader = nodeData.sectionHeader as string | undefined;
    const sectionLineNumber = nodeData.sectionLineNumber as number | undefined;

    const resolveConfigFile = (parentNode: AppNode | null, fallbackConfigFile?: string) => (
      parentNode
        ? ((parentNode.data as Record<string, unknown>).configFile as string | undefined)
        : fallbackConfigFile
    );

    const resolveMcuName = (parentNode: AppNode | null, configFile?: string) => {
      if (parentNode) {
        return ((parentNode.data as Record<string, unknown>).mcuName as string) || '';
      }
      if (!configFile) return '';
      const ownerNode = currentState.nodes.find(
        (candidate) => candidate.type === 'hardware' && ((candidate.data as Record<string, unknown>).configFile as string | undefined) === configFile,
      );
      return ownerNode ? (((ownerNode.data as Record<string, unknown>).mcuName as string) || '') : '';
    };

    // Resolve old config file: from old parent, or from node's own configFile (standalone case)
    const oldConfigFile = resolveConfigFile(oldParentNode, nodeData.configFile as string | undefined);

    // Orphaned child nodes stay in their existing config file; only reparenting to
    // another major component should move sections between files.
    const newConfigFile = newParentNode
      ? resolveConfigFile(newParentNode)
      : oldConfigFile;

    // Determine MCU context change for pin prefix updates
    const oldMcuName = resolveMcuName(oldParentNode, oldConfigFile);
    const newMcuName = newParentNode
      ? resolveMcuName(newParentNode, newConfigFile)
      : oldMcuName;
    const movedAcrossFiles = !!oldConfigFile && !!newConfigFile && oldConfigFile !== newConfigFile;

    // Collect all section headers to move (single node or group with children).
    // #85: each ref carries the file its section ACTUALLY lives in — the child's
    // own configFile, never the hardware parent's file.
    const sectionRefs: SectionRef[] = [];
    if (node.type === 'group' && Array.isArray(nodeData.children)) {
      for (const child of nodeData.children as Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string }>) {
        if (child.sectionHeader) sectionRefs.push({ sectionHeader: child.sectionHeader, sectionLineNumber: child.sectionLineNumber, configFile: child.configFile });
      }
    } else if (sectionHeader) {
      sectionRefs.push({ sectionHeader, sectionLineNumber, configFile: nodeData.configFile as string | undefined });
    }

    // #85 (rev-2): per-ref DECISION MAP built BEFORE the set() block. The children
    // stamp below runs INSIDE set(), which executes before the move loop — "stamp only
    // what actually moved" must therefore be decided up front. Keyed by identity,
    // never by array index: headerless children are skipped above, so index parity
    // between children and refs cannot be trusted. Review A4: the key ALSO carries
    // the resolved source file — two children with equal header+line in DIFFERENT
    // files must not shadow each other (graphSectionIdentity itself stays put).
    const reparentSource = new Map<string, { srcFile: string; found: boolean }>();
    const reparentKey = (srcFile: string, header: string, line?: number) => `${srcFile}|${sectionIdentity(header, line)}`;
    const reparentEntry = (header: string | undefined, line: number | undefined, file: string | undefined) =>
      header && file ? reparentSource.get(reparentKey(file, header, line)) : undefined;
    for (const ref of sectionRefs) {
      const srcFile = ref.configFile || oldConfigFile;
      if (!srcFile) continue;
      reparentSource.set(reparentKey(srcFile, ref.sectionHeader, ref.sectionLineNumber), {
        srcFile,
        found: Boolean(useConfigStore.getState().getSection(srcFile, ref.sectionHeader, ref.sectionLineNumber)),
      });
    }

    set((s) => {
      const updatedNode: AppNode = {
        ...node,
        position: { x: newX, y: newY },
        parentId: newParentId ?? undefined,
      } as AppNode;

      const newNodes = s.nodes.map((n) => (n.id === nodeId ? updatedNode : n)) as AppNode[];

      // Helper to reposition children in their two-column grid
      const repositionChildren = (parentId: string) => {
        const children = newNodes.filter((n) => n.parentId === parentId);
        const leftChildren = children.filter((n) => {
          const d = n.data as Record<string, unknown>;
          return n.type === 'feature' || (n.type === 'group' && !!d.isFeature);
        });
        const rightChildren = children.filter((n) => {
          const d = n.data as Record<string, unknown>;
          return n.type === 'subComponent' || (n.type === 'group' && !d.isFeature);
        });
        leftChildren.forEach((child, i) => {
          const idx = newNodes.findIndex((n) => n.id === child.id);
          if (idx >= 0) newNodes[idx] = { ...newNodes[idx], position: { x: CHILD_LEFT_X, y: CONTAINER_HEADER_HEIGHT + i * CHILD_SLOT_HEIGHT } };
        });
        rightChildren.forEach((child, i) => {
          const idx = newNodes.findIndex((n) => n.id === child.id);
          if (idx >= 0) newNodes[idx] = { ...newNodes[idx], position: { x: CHILD_RIGHT_X, y: CONTAINER_HEADER_HEIGHT + i * CHILD_SLOT_HEIGHT } };
        });
        // Resize parent
        const sz = computeHardwareSize(leftChildren.length, rightChildren.length);
        const pIdx = newNodes.findIndex((n) => n.id === parentId);
        if (pIdx >= 0) {
          const pData = newNodes[pIdx].data as Record<string, unknown>;
          const isCollapsed = !!pData.collapsed;
          newNodes[pIdx] = { ...newNodes[pIdx], style: { ...newNodes[pIdx].style, width: isCollapsed ? COLLAPSED_WIDTH : sz.width, height: isCollapsed ? COLLAPSED_HEIGHT : sz.height } };
        }
      };

      if (oldParentId) repositionChildren(oldParentId);
      if (newParentId) repositionChildren(newParentId);

      // Update data to reflect new parent + configFile
      const movedIdx = newNodes.findIndex((n) => n.id === nodeId);
      if (movedIdx >= 0) {
        const movedData = { ...newNodes[movedIdx].data } as Record<string, unknown>;
        if ('parentHardwareId' in movedData) {
          movedData.parentHardwareId = newParentId;
        }
        if (newNodes[movedIdx].type === 'feature') {
          movedData.parentId = newParentId;
        }
        // Update configFile on the node
        if (newConfigFile) {
          movedData.configFile = newConfigFile;
        }
        if (movedAcrossFiles && 'sectionLineNumber' in movedData) {
          movedData.sectionLineNumber = 0;
        }
        if (Array.isArray(movedData.children)) {
          // #85: stamp a child ONLY when its decision-map entry exists and found —
          // a section that could not be moved keeps its TRUE file+line stamp. A card
          // stamped into a file it was never written to is the silent divergence #85
          // installs the law against. Keyed by identity, never array index.
          movedData.children = movedData.children.map((child) => {
            const entry = reparentEntry(child.sectionHeader as string | undefined, child.sectionLineNumber as number | undefined, (child.configFile as string | undefined) || oldConfigFile);
            if (!entry?.found) return child;
            return {
              ...child,
              ...(newConfigFile ? { configFile: newConfigFile } : {}),
              ...(movedAcrossFiles ? { sectionLineNumber: 0 } : {}),
            };
          });
        }
        newNodes[movedIdx] = { ...newNodes[movedIdx], data: movedData } as AppNode;
      }

      return { nodes: sortNodesParentsFirst(newNodes) };
    });

    // Move sections between config files and update pin prefixes
    if (sectionRefs.length > 0 && oldConfigFile && newConfigFile && oldConfigFile !== newConfigFile) {
      const configState = useConfigStore.getState();
      const schemas = configState.schemas;

      // Ensure target config file exists
      if (!configState.configFiles[newConfigFile]) {
        configState.updateConfigFile(newConfigFile, {
          filename: newConfigFile,
          sections: [],
          includes: [],
          header_comments: [],
        });
      }

      // Move each section FROM ITS OWN SOURCE FILE (the decision map above).
      // #85: a section moves from the file it actually lives in — the child's
      // configFile — never from the hardware parent's file. A miss is loud and
      // leaves the section (and the child's stamp) exactly where truth has them.
      const sourcesUsed = new Set<string>([oldConfigFile]);
      for (const ref of sectionRefs) {
        const entry = reparentEntry(ref.sectionHeader, ref.sectionLineNumber, ref.configFile || oldConfigFile);
        if (!entry) continue;
        if (!entry.found) {
          console.warn(`[graph] reparent: "${ref.sectionHeader}" not found in ${entry.srcFile} — left in place (#85)`);
          continue;
        }
        const section = configState.getSection(entry.srcFile, ref.sectionHeader, ref.sectionLineNumber);
        if (section) {
          // Update pin prefixes if MCU context changed
          let updatedSection = section;
          if (oldMcuName !== newMcuName) {
            updatedSection = updateSectionPins(section, oldMcuName, newMcuName, schemas);
          }
          const movedSection = cloneSnapshot(updatedSection);
          movedSection.line_number = 0;
          configState.addSection(newConfigFile, movedSection);
          configState.removeSection(entry.srcFile, ref.sectionHeader, ref.sectionLineNumber);
          sourcesUsed.add(entry.srcFile);
        }
      }

      // Empty-file + reference cleanup, per file actually touched (printer.cfg exempt)
      const cleanupIfEmpty = (file: string) => {
        const usedFile = useConfigStore.getState().configFiles[file];
        if (usedFile && usedFile.sections.length === 0 && basenameOf(file) !== 'printer.cfg') {
          // Check no hardware nodes still reference this file
          const stillReferenced = get().nodes.some(
            (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).configFile === file,
          );
          if (!stillReferenced) {
            configState.removeConfigFile(file);
          }
        }
      };
      for (const file of sourcesUsed) cleanupIfEmpty(file);
    } else if (sectionRefs.length > 0 && oldConfigFile && oldMcuName !== newMcuName) {
      // Same config file but MCU context changed — update pin prefixes in place
      // (#85: read/write the ref's OWN resolved source file, not the parent's).
      const configState = useConfigStore.getState();
      const schemas = configState.schemas;
      for (const ref of sectionRefs) {
        const srcFile = reparentEntry(ref.sectionHeader, ref.sectionLineNumber, ref.configFile || oldConfigFile)?.srcFile || oldConfigFile;
        const section = configState.getSection(srcFile, ref.sectionHeader, ref.sectionLineNumber);
        if (section) {
          const updatedSection = updateSectionPins(section, oldMcuName, newMcuName, schemas);
          const cf = configState.configFiles[srcFile];
          if (cf) {
            configState.updateConfigFile(srcFile, {
              ...cf,
              sections: cf.sections.map((s) => matchesSectionRef(s, ref) ? updatedSection : s),
            });
          }
        }
      }
    }

    // Sync group children's params with updated config store data
    if (node.type === 'group' && Array.isArray(nodeData.children) && (oldMcuName !== newMcuName || movedAcrossFiles)) {
      const freshConfigs = useConfigStore.getState().configFiles;
      const updatedChildren = (nodeData.children as Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string; [key: string]: unknown }>).map((child) => {
        // #85 (rev-2 F03): route params by OUTCOME — a MOVED child reads the DESTINATION
        // file (the section now lives there, post pin-rewrite), a MISSED child reads its
        // TRUE file. Child-wins on the stamp alone reads stale params after a cross-file
        // drag + MCU change. Misses also keep their true file+line stamp here.
        const entry = reparentEntry(child.sectionHeader, child.sectionLineNumber, (child.configFile as string | undefined) || oldConfigFile);
        const moved = Boolean(entry?.found);
        const childFile = moved
          ? (newConfigFile || oldConfigFile || '')
          : ((child.configFile as string) || oldConfigFile || '');
        const cfData = freshConfigs[childFile];
        const childRef = {
          sectionHeader: child.sectionHeader,
          sectionLineNumber: moved && movedAcrossFiles ? 0 : child.sectionLineNumber,
        };
        const matchedSection = cfData?.sections.find((s: { full_header: string; line_number: number }) => matchesSectionRef(s, childRef));
        return {
          ...child,
          ...(moved && newConfigFile ? { configFile: newConfigFile } : {}),
          ...(moved && movedAcrossFiles ? { sectionLineNumber: 0 } : {}),
          params: matchedSection
            ? matchedSection.params.filter((p: { is_commented_out?: boolean }) => !p.is_commented_out)
            : child.params,
        };
      });
      get().updateNodeData(nodeId, { children: updatedChildren });
    }
  },

  addCommunicationEdge: (sourceId, targetId, commType, sourceHandle?, targetHandle?, isNotIncluded?) => {
    const id = nextEdgeId();
    const edge: Edge = {
      id,
      source: sourceId,
      target: targetId,
      ...(sourceHandle ? { sourceHandle } : {}),
      ...(targetHandle ? { targetHandle } : {}),
      type: 'communication',
      data: { commType, edgeType: 'communication', isNotIncluded: !!isNotIncluded },
    };
    set((s) => ({ edges: [...s.edges, edge as AppEdge] }));
    return id;
  },

  addConfigurationEdge: (sourceId, targetId, hwType, sourceHandle?, targetHandle?) => {
    const id = nextEdgeId();
    const color = getHardwareHexColor(hwType);
    const edge: Edge = {
      id,
      source: sourceId,
      target: targetId,
      ...(sourceHandle ? { sourceHandle } : {}),
      ...(targetHandle ? { targetHandle } : {}),
      type: 'configuration',
      data: { edgeType: 'configuration', sourceHardwareType: hwType, color },
    };
    set((s) => ({ edges: [...s.edges, edge as AppEdge] }));
    return id;
  },

  setNodes: (nodes) => set({ nodes: sortNodesParentsFirst(nodes) }),
  setEdges: (edges) => set({ edges }),
  clearGraph: () => {
    // #79 (D1): a wholesale rebuild boundary is a NEW baseline — undo across it is never
    // meaningful (and a boot build used to leave a line-up snapshot behind). All rebuild call
    // sites (graphSync/useProjectBoot catch/Generate/OpenFromPi/Revert/Import/useEditorFileOps)
    // funnel through here. #89: draining the stacks IN STATE is the flag reset — no mirror
    // writes needed; selectCanUndo/selectCanRedo re-derive to false.
    set({ nodes: [], edges: [], selectedNodeId: null, selectedEdgeId: null, dragHoverHardwareId: null, undoStack: [], redoStack: [] });
  },

  syncGraphWithConfig: (filename) => {
    const configStore = useConfigStore.getState();
    const cf = configStore.configFiles[filename];
    if (!cf) return;

    syncGraphWithConfigFile(filename, cf, { get, set, detectNodeCommType });
  },

  autoArrange: () => {
    get().pushHistory();   // #79: a toolbar arrange is a structural user gesture
    set((s) => arrangeGraphLayout(s.nodes, s.edges));
    // Increment to signal that a fitView should be triggered
    set((s) => ({ fitViewTrigger: s.fitViewTrigger + 1 }));
  },

  arrangeStructurally: () => {
    // #79/#89: builder-driven arrange — layout-only, NEVER records history.
    set((s) => arrangeGraphLayout(s.nodes, s.edges));
    set((s) => ({ fitViewTrigger: s.fitViewTrigger + 1 }));
  },

  pushHistory: () => {
    const { nodes, edges, undoStack } = get();
    const { configFiles, activeFile } = useConfigStore.getState();
    const entry: HistoryEntry = {
      nodes: cloneSnapshot(nodes),
      edges: cloneSnapshot(edges),
      configFiles: cloneSnapshot(configFiles),
      activeFile,
    };
    const nextUndo = [...undoStack, entry];
    if (nextUndo.length > MAX_HISTORY) nextUndo.shift();
    // #89: stack changes ARE the flag changes — pushing a snapshot drains redo
    // by returning a new empty array; no mirror writes.
    set({ undoStack: nextUndo, redoStack: [] });
  },

  undo: () => {
    const { undoStack, redoStack, nodes, edges } = get();
    if (undoStack.length === 0) return;
    const configState = useConfigStore.getState();
    const prev = undoStack[undoStack.length - 1];
    const redoEntry: HistoryEntry = {
      nodes: cloneSnapshot(nodes),
      edges: cloneSnapshot(edges),
      configFiles: cloneSnapshot(configState.configFiles),
      activeFile: configState.activeFile,
    };
    useConfigStore.setState((state) => ({
      ...state,
      configFiles: cloneSnapshot(prev.configFiles),
      activeFile: prev.activeFile,
      // Mirror law (R3-F1): a wholesale snapshot restore is the model
      // speaking — every surviving mirror would LEAD the restored raw_text,
      // and the save-path flush would read that lead as a draft and REVERT
      // the undo at the next Save. The queue twin is equally stale: queued
      // text ops describe the undone world.
      liveTexts: coWriteMirrors(state.liveTexts, prev.configFiles),
      pendingTextOps: {},
      validation: {},
      isDirty: true,
    }));
    set({
      undoStack: undoStack.slice(0, -1),
      redoStack: [...redoStack, redoEntry],
      nodes: prev.nodes,
      edges: prev.edges,
      dragHoverHardwareId: null,
    });
    revalidateConfigFiles(prev.configFiles);
  },

  redo: () => {
    const { undoStack, redoStack, nodes, edges } = get();
    if (redoStack.length === 0) return;
    const configState = useConfigStore.getState();
    const next = redoStack[redoStack.length - 1];
    const undoEntry: HistoryEntry = {
      nodes: cloneSnapshot(nodes),
      edges: cloneSnapshot(edges),
      configFiles: cloneSnapshot(configState.configFiles),
      activeFile: configState.activeFile,
    };
    useConfigStore.setState((state) => ({
      ...state,
      configFiles: cloneSnapshot(next.configFiles),
      activeFile: next.activeFile,
      // Mirror law (R3-F1), see undo.
      liveTexts: coWriteMirrors(state.liveTexts, next.configFiles),
      pendingTextOps: {},
      validation: {},
      isDirty: true,
    }));
    set({
      undoStack: [...undoStack, undoEntry],
      redoStack: redoStack.slice(0, -1),
      nodes: next.nodes,
      edges: next.edges,
      dragHoverHardwareId: null,
    });
    revalidateConfigFiles(next.configFiles);
  },
}));
