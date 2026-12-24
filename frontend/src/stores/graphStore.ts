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
import { updateSectionPins, updateAllSectionPins } from '../utils/pinUtils';
import { buildUniqueSectionDraft } from '../utils/sectionNaming';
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
import { getComponentGroup, isDynamicSubComponentType } from '../constants/sectionGroups';
import { cloneSnapshot } from '../utils/cloneSnapshot';
import { arrangeGraphLayout } from '../utils/graphAutoArrange';
import { syncGraphWithConfigFile } from '../utils/graphConfigSync';
import { nextEdgeId, nextNodeId } from '../utils/graphIdFactory';
import { computeHardwareSize, getNodeSlotHeight } from '../utils/graphLayoutMath';
import { removeNodesFromGraph, sortNodesParentsFirst } from '../utils/graphNodeTree';
import { MAX_HISTORY, redoStack, undoStack } from '../utils/graphHistory';
import { matchesSectionRef, type SectionRef } from '../utils/graphSectionIdentity';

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
  autoArrange: () => void;
  fitViewTrigger: number;

  /* Undo / Redo */
  undo: () => void;
  redo: () => void;
  canUndo: boolean;
  canRedo: boolean;
  pushHistory: () => void;
}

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

/** Module-level flag: deleteElements fires edge removes before node removes in
 *  the same batch. Set while that batch is in flight so onNodesChange skips its
 *  duplicate history push (the edge push already captured the full state). */
let edgeRemoveBatchPending = false;

export const useGraphStore = create<GraphState>((set, get) => ({
  nodes: [],
  edges: [],
  selectedNodeId: null,
  dragHoverHardwareId: null,
  selectedEdgeId: null,
  fitViewTrigger: 0,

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
    if (removes.length > 0) {
      if (!edgeRemoveBatchPending) {
        get().pushHistory();
      }
      edgeRemoveBatchPending = false;
      const configStore = useConfigStore.getState();
      const nodesSnapshot = get().nodes;
      for (const change of removes) {
        const id = (change as { id: string }).id;
        const node = nodesSnapshot.find((n) => n.id === id);
        if (node) cleanupRemovedNodeConfig(node, configStore, nodesSnapshot);
      }
    }
    set((s) => ({
      nodes: sortNodesParentsFirst(applyNodeChanges(changes, s.nodes) as AppNode[]),
    }));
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
        const srcIsPrimary = Boolean((srcNode.data as Record<string, unknown>).isPrimary) || srcFile === 'printer.cfg';
        const tgtIsPrimary = Boolean((tgtNode.data as Record<string, unknown>).isPrimary) || tgtFile === 'printer.cfg';
        if (srcIsPrimary && !tgtIsPrimary) {
          useConfigStore.getState().removeInclude(srcFile, tgtFile);
        } else {
          useConfigStore.getState().removeInclude(tgtFile, srcFile);
        }
      });
    }
    set((s) => ({
      edges: applyEdgeChanges(changes, s.edges) as AppEdge[],
    }));
  },

  onConnect: (connection) => {
    if (!connection.source || !connection.target) return;
    get().pushHistory();
    const { nodes, edges } = get();
    const sourceNode = nodes.find((n) => n.id === connection.source);
    const targetNode = nodes.find((n) => n.id === connection.target);
    if (!sourceNode || !targetNode) return;

    const srcType = sourceNode.type;
    const tgtType = targetNode.type;
    const srcData = sourceNode.data as Record<string, unknown>;
    const tgtData = targetNode.data as Record<string, unknown>;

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
        // Find which node is printer.cfg (primary/target) to add the include there.
        const srcConfigFile = srcData.configFile as string;
        const tgtConfigFile = tgtData.configFile as string;
        const srcIsPrimary = Boolean(srcData.isPrimary) || srcConfigFile === 'printer.cfg';
        const tgtIsPrimary = Boolean(tgtData.isPrimary) || tgtConfigFile === 'printer.cfg';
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
          if (srcIsPrimary && !tgtIsPrimary) {
            useConfigStore.getState().addInclude(srcConfigFile, tgtConfigFile);
          } else {
            useConfigStore.getState().addInclude(tgtConfigFile, srcConfigFile);
          }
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
      return {
        nodes: s.nodes.filter((n) => !removedIds.has(n.id)),
        edges: s.edges.filter((e) => !removedIds.has(e.source) && !removedIds.has(e.target)),
      };
    });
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

    // For sub-components, features, and groups: duplicate config sections too
    const configStore = useConfigStore.getState();
    const d = node.data as Record<string, unknown>;
    let cloneData = { ...node.data };

    // Helper: build set of all existing section headers across all config files
    const buildAllHeaders = () => {
      const allHeaders = new Set<string>();
      for (const cfx of Object.values(configStore.configFiles)) {
        for (const s of cfx.sections) allHeaders.add(s.full_header);
      }
      return allHeaders;
    };

    // Helper: generate a unique section name by incrementing a counter suffix
    const incrementSectionName = (originalSection: { section_type: string; section_name: string; full_header: string }, allHeaders: Set<string>) => {
      if (isDynamicSubComponentType(originalSection.section_type)) {
        const allSections = Object.values(configStore.configFiles).flatMap((configFile) => configFile.sections);
        const draft = buildUniqueSectionDraft(
          originalSection.section_type,
          originalSection.full_header,
          undefined,
          allSections,
        );
        allHeaders.add(draft.fullHeader);
        return {
          newSectionType: draft.sectionType,
          newName: draft.sectionName,
          newHeader: draft.fullHeader,
        };
      }

      const baseName = originalSection.section_name || originalSection.section_type;
      let counter = 2;
      let newName = `${baseName}_${counter}`;
      let newHeader = `${originalSection.section_type} ${newName}`;
      while (allHeaders.has(newHeader)) {
        counter++;
        newName = `${baseName}_${counter}`;
        newHeader = `${originalSection.section_type} ${newName}`;
      }
      // Add to set so subsequent calls within same batch don't collide
      allHeaders.add(newHeader);
      return { newSectionType: originalSection.section_type, newName, newHeader };
    };

    if (node.type === 'hardware') {
      // Duplicate hardware node: create a new config file, copy all sections with incremented names
      const srcConfigFile = d.configFile as string | undefined;
      const srcLabel = (d.label as string) || '';
      const srcMcuName = (d.mcuName as string) || '';
      const hwType = (d.hardwareType as string) || 'other';

      if (srcConfigFile) {
        // Generate a unique MCU name
        const allMcuNames = new Set<string>();
        for (const cfx of Object.values(configStore.configFiles)) {
          for (const s of cfx.sections) {
            if (s.section_type === 'mcu') allMcuNames.add(s.section_name);
          }
        }
        const baseMcuName = srcMcuName || srcLabel.toLowerCase().replace(/\s+/g, '_') || 'mcu';
        let mcuCounter = 2;
        let newMcuName = `${baseMcuName}_${mcuCounter}`;
        while (allMcuNames.has(newMcuName)) {
          mcuCounter++;
          newMcuName = `${baseMcuName}_${mcuCounter}`;
        }

        // Generate a unique config filename
        const existingFiles = new Set(Object.keys(configStore.configFiles));
        const baseFilename = newMcuName.toLowerCase().replace(/\s+/g, '_');
        let newConfigFile = `${baseFilename}.cfg`;
        let fileCounter = 2;
        while (existingFiles.has(newConfigFile)) {
          newConfigFile = `${baseFilename}_${fileCounter}.cfg`;
          fileCounter++;
        }

        // Copy sections from source config, renaming MCU section. Drop
        // [include] (a clone shouldn't re-include the source's children) and
        // [printer] (unique to the primary board — duplicating it into a
        // non-primary file is invalid).
        const srcCf = configStore.configFiles[srcConfigFile];
        if (srcCf) {
          const newSections = srcCf.sections
            .filter((s) => s.section_type !== 'include' && s.section_type !== 'printer')
            .map((s) => {
              if (s.section_type === 'mcu') {
                return {
                  ...s,
                  section_name: newMcuName,
                  full_header: `mcu ${newMcuName}`,
                  params: s.params.map((p) => ({ ...p })),
                };
              }
              return {
                ...s,
                params: s.params.map((p) => ({ ...p })),
              };
            });

          // Rewrite pin prefixes (step_pin: mainboard:PA0 → mainboard_2:PA0)
          // so the clone references the NEW mcu, not a stale pointer to the
          // source board. Mirrors reparentNode's MCU-context change.
          const finalSections = updateAllSectionPins(newSections, srcMcuName, newMcuName, configStore.schemas);

          // Create the new config file
          configStore.updateConfigFile(newConfigFile, {
            filename: newConfigFile,
            sections: finalSections,
            includes: [],
            header_comments: [...srcCf.header_comments],
          });

          // Update clone data
          (cloneData as Record<string, unknown>).configFile = newConfigFile;
          (cloneData as Record<string, unknown>).mcuName = newMcuName;
          (cloneData as Record<string, unknown>).label = newMcuName;
          (cloneData as Record<string, unknown>).isPrimary = false;

          // Clone the hardware node first
          const clone: AppNode = {
            ...node,
            id: newId,
            position: { x: node.position.x + 40, y: node.position.y + 40 },
            data: cloneData,
            selected: false,
          } as AppNode;
          set((s) => ({ nodes: sortNodesParentsFirst([...s.nodes, clone]) }));

          // Copy child nodes (sub-components, features, groups) from the original hardware node
          const childNodes = state.nodes.filter((n) => n.parentId === id);
          for (const child of childNodes) {
            const childId = nextNodeId();
            const childData = { ...child.data } as Record<string, unknown>;
            childData.configFile = newConfigFile;
            if (child.type === 'subComponent' || child.type === 'feature') {
              childData.parentHardwareId = newId;
            } else if (child.type === 'group') {
              childData.parentHardwareId = newId;
            }
            const childClone: AppNode = {
              ...child,
              id: childId,
              parentId: newId,
              position: { ...child.position },
              data: childData,
              selected: false,
            } as AppNode;
            set((s) => ({ nodes: sortNodesParentsFirst([...s.nodes, childClone]) }));
          }

          // Add communication edge from SBC if one exists for the original
          const sbcNode = state.nodes.find(
            (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).hardwareType === 'sbc',
          );
          if (sbcNode && hwType !== 'sbc') {
            const commType = detectNodeCommType(cloneData as Record<string, unknown>);
            get().addCommunicationEdge(sbcNode.id, newId, commType);
          }

          return;
        }
      }
    } else if (node.type === 'subComponent' || node.type === 'feature') {
      const configFile = d.configFile as string | undefined;
      const sectionHeader = d.sectionHeader as string | undefined;
      const sectionLineNumber = d.sectionLineNumber as number | undefined;
      if (configFile && sectionHeader) {
        const originalSection = configStore.getSection(configFile, sectionHeader, sectionLineNumber);
        if (originalSection) {
          const allHeaders = buildAllHeaders();
          const { newSectionType, newName, newHeader } = incrementSectionName(originalSection, allHeaders);
          // Add the duplicated section to the config store
          configStore.addSection(configFile, {
            ...originalSection,
            section_type: newSectionType,
            section_name: newName,
            full_header: newHeader,
            line_number: 0,
            params: originalSection.params.map((p) => ({ ...p })),
          });
          (cloneData as Record<string, unknown>).sectionType = newSectionType;
          (cloneData as Record<string, unknown>).sectionHeader = newHeader;
          (cloneData as Record<string, unknown>).sectionLineNumber = 0;
          (cloneData as Record<string, unknown>).label = newName ? `${d.label || originalSection.section_type}: ${newName}` : newHeader;
        }
      }
    } else if (node.type === 'group') {
      const children = d.children as Array<{ sectionType: string; label: string; sectionHeader: string; sectionLineNumber?: number; configFile?: string }> | undefined;
      if (children) {
        const allHeaders = buildAllHeaders();
        const newChildren = children.map((child) => {
          const childFile = child.configFile || (d.configFile as string);
          const originalSection = configStore.getSection(childFile, child.sectionHeader, child.sectionLineNumber);
          if (originalSection) {
            const { newSectionType, newName, newHeader } = incrementSectionName(originalSection, allHeaders);
            configStore.addSection(childFile, {
              ...originalSection,
              section_type: newSectionType,
              section_name: newName,
              full_header: newHeader,
              line_number: 0,
              params: originalSection.params.map((p) => ({ ...p })),
            });
            return {
              ...child,
              sectionType: newSectionType,
              sectionHeader: newHeader,
              sectionLineNumber: 0,
              label: newName ? `${child.sectionType}: ${newName}` : newHeader,
            };
          }
          return child;
        });
        (cloneData as Record<string, unknown>).children = newChildren;
      }
    }

    const clone: AppNode = {
      ...node,
      id: newId,
      position: { x: node.position.x + 40, y: node.position.y + 40 },
      data: cloneData,
      selected: false,
    } as AppNode;
    set((s) => ({ nodes: sortNodesParentsFirst([...s.nodes, clone]) }));
  },

  updateNodeData: (id, data) =>
    set((s) => ({
      nodes: s.nodes.map((n) =>
        n.id === id ? { ...n, data: { ...n.data, ...data } } : n,
      ) as AppNode[],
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
      const oldSrcPrimary = Boolean((oldSrc?.data as Record<string, unknown> | undefined)?.isPrimary) || oldSrcFile === 'printer.cfg';
      if (oldSrcPrimary) {
        configStore.removeInclude(oldSrcFile, oldTgtFile);
      } else {
        configStore.removeInclude(oldTgtFile, oldSrcFile);
      }
    }

    // Update the edge to point at the new pair (normalized: included → primary)
    const newSrc = nodes.find((n) => n.id === newSourceId);
    const newTgt = nodes.find((n) => n.id === newTargetId);
    const newSrcFile = (newSrc?.data as Record<string, unknown> | undefined)?.configFile as string | undefined;
    const newTgtFile = (newTgt?.data as Record<string, unknown> | undefined)?.configFile as string | undefined;
    const newSrcPrimary = Boolean((newSrc?.data as Record<string, unknown> | undefined)?.isPrimary) || newSrcFile === 'printer.cfg';
    const newTgtPrimary = Boolean((newTgt?.data as Record<string, unknown> | undefined)?.isPrimary) || newTgtFile === 'printer.cfg';
    const normalizedSource = newTgtPrimary && !newSrcPrimary ? newTargetId : newSourceId;
    const normalizedTarget = newTgtPrimary && !newSrcPrimary ? newSourceId : newTargetId;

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
    get().pushHistory();
    const groupNode = get().nodes.find((n) => n.id === groupNodeId);
    if (!groupNode || groupNode.type !== 'group') return;
    const groupData = groupNode.data as GroupNodeData;
    const parentId = groupNode.parentId as string | undefined;
    const children = [...(groupData.children || [])];
    const [removedChild] = children.splice(childIndex, 1);
    if (!removedChild) return;

    if (children.length <= 1) {
      // Dissolve the group: remove it, add remaining + removed as standalone nodes
      set((s) => ({ nodes: s.nodes.filter((n) => n.id !== groupNodeId) as AppNode[] }));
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
    get().pushHistory();
    const currentState = get();
    const node = currentState.nodes.find((n) => n.id === nodeId);
    if (!node) return;

    const oldParentId = node.parentId ?? null;
    if (oldParentId === newParentId) return;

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

    // Collect all section headers to move (single node or group with children)
    const sectionRefs: SectionRef[] = [];
    if (node.type === 'group' && Array.isArray(nodeData.children)) {
      for (const child of nodeData.children as Array<{ sectionHeader: string; sectionLineNumber?: number }>) {
        if (child.sectionHeader) sectionRefs.push({ sectionHeader: child.sectionHeader, sectionLineNumber: child.sectionLineNumber });
      }
    } else if (sectionHeader) {
      sectionRefs.push({ sectionHeader, sectionLineNumber });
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
          movedData.children = movedData.children.map((child) => ({
            ...child,
            ...(newConfigFile ? { configFile: newConfigFile } : {}),
            ...(movedAcrossFiles ? { sectionLineNumber: 0 } : {}),
          }));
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

      // Move each section
      for (const ref of sectionRefs) {
        const section = configState.getSection(oldConfigFile, ref.sectionHeader, ref.sectionLineNumber);
        if (section) {
          // Update pin prefixes if MCU context changed
          let updatedSection = section;
          if (oldMcuName !== newMcuName) {
            updatedSection = updateSectionPins(section, oldMcuName, newMcuName, schemas);
          }
          const movedSection = cloneSnapshot(updatedSection);
          movedSection.line_number = 0;
          configState.addSection(newConfigFile, movedSection);
          configState.removeSection(oldConfigFile, ref.sectionHeader, ref.sectionLineNumber);
        }
      }

      // Clean up old config file if it's now empty and not a standard file
      const oldFile = useConfigStore.getState().configFiles[oldConfigFile];
      if (oldFile && oldFile.sections.length === 0 && oldConfigFile !== 'printer.cfg') {
        // Check no hardware nodes still reference this file
        const stillReferenced = get().nodes.some(
          (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).configFile === oldConfigFile,
        );
        if (!stillReferenced) {
          configState.removeConfigFile(oldConfigFile);
        }
      }
    } else if (sectionRefs.length > 0 && oldConfigFile && oldMcuName !== newMcuName) {
      // Same config file but MCU context changed — update pin prefixes in place
      const configState = useConfigStore.getState();
      const schemas = configState.schemas;
      for (const ref of sectionRefs) {
        const section = configState.getSection(oldConfigFile, ref.sectionHeader, ref.sectionLineNumber);
        if (section) {
          const updatedSection = updateSectionPins(section, oldMcuName, newMcuName, schemas);
          const cf = configState.configFiles[oldConfigFile];
          if (cf) {
            configState.updateConfigFile(oldConfigFile, {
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
      const targetFile = newConfigFile || oldConfigFile || '';
      const updatedChildren = (nodeData.children as Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string; [key: string]: unknown }>).map((child) => {
        const childFile = targetFile || (child.configFile as string) || '';
        const cfData = freshConfigs[childFile];
        const childRef = {
          sectionHeader: child.sectionHeader,
          sectionLineNumber: movedAcrossFiles ? 0 : child.sectionLineNumber,
        };
        const matchedSection = cfData?.sections.find((s: { full_header: string; line_number: number }) => matchesSectionRef(s, childRef));
        return {
          ...child,
          configFile: newConfigFile || child.configFile,
          sectionLineNumber: movedAcrossFiles ? 0 : child.sectionLineNumber,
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
  clearGraph: () => set({ nodes: [], edges: [], selectedNodeId: null, dragHoverHardwareId: null }),

  syncGraphWithConfig: (filename) => {
    const configStore = useConfigStore.getState();
    const cf = configStore.configFiles[filename];
    if (!cf) return;

    syncGraphWithConfigFile(filename, cf, { get, set, detectNodeCommType });
  },

  autoArrange: () => {
    get().pushHistory();
    set((s) => arrangeGraphLayout(s.nodes, s.edges));
    // Increment to signal that a fitView should be triggered
    set((s) => ({ fitViewTrigger: s.fitViewTrigger + 1 }));
  },

  canUndo: false,
  canRedo: false,

  pushHistory: () => {
    const { nodes, edges } = get();
    const { configFiles, activeFile } = useConfigStore.getState();
    undoStack.push({
      nodes: cloneSnapshot(nodes),
      edges: cloneSnapshot(edges),
      configFiles: cloneSnapshot(configFiles),
      activeFile,
    });
    if (undoStack.length > MAX_HISTORY) undoStack.shift();
    redoStack.length = 0;
    set({ canUndo: true, canRedo: false });
  },

  undo: () => {
    if (undoStack.length === 0) return;
    const { nodes, edges } = get();
    const configState = useConfigStore.getState();
    redoStack.push({
      nodes: cloneSnapshot(nodes),
      edges: cloneSnapshot(edges),
      configFiles: cloneSnapshot(configState.configFiles),
      activeFile: configState.activeFile,
    });
    const prev = undoStack.pop()!;
    useConfigStore.setState((state) => ({
      ...state,
      configFiles: cloneSnapshot(prev.configFiles),
      activeFile: prev.activeFile,
      validation: {},
      isDirty: true,
    }));
    set({
      nodes: prev.nodes,
      edges: prev.edges,
      dragHoverHardwareId: null,
      canUndo: undoStack.length > 0,
      canRedo: true,
    });
    revalidateConfigFiles(prev.configFiles);
  },

  redo: () => {
    if (redoStack.length === 0) return;
    const { nodes, edges } = get();
    const configState = useConfigStore.getState();
    undoStack.push({
      nodes: cloneSnapshot(nodes),
      edges: cloneSnapshot(edges),
      configFiles: cloneSnapshot(configState.configFiles),
      activeFile: configState.activeFile,
    });
    const next = redoStack.pop()!;
    useConfigStore.setState((state) => ({
      ...state,
      configFiles: cloneSnapshot(next.configFiles),
      activeFile: next.activeFile,
      validation: {},
      isDirty: true,
    }));
    set({
      nodes: next.nodes,
      edges: next.edges,
      dragHoverHardwareId: null,
      canUndo: true,
      canRedo: redoStack.length > 0,
    });
    revalidateConfigFiles(next.configFiles);
  },
}));
