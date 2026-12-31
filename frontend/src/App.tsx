import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ReactFlow,
  Background,
  Controls,
  MiniMap,
  BackgroundVariant,
  ConnectionMode,
  type NodeTypes,
  type EdgeTypes,
  Panel,
  useReactFlow,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { useGraphStore, selectCanUndo, selectCanRedo } from './stores/graphStore';
import { useConfigStore } from './stores/configStore';
import * as api from './services/api';
import { cssVar } from './utils/theme';
import HardwareNode from './components/nodes/HardwareNode';
import SubComponentNode from './components/nodes/SubComponentNode';
import FeatureNode from './components/nodes/FeatureNode';
import GroupNode from './components/nodes/GroupNode';
import CustomGroupNode from './components/nodes/CustomGroupNode';
import CommunicationEdge from './components/edges/CommunicationEdge';
import ConfigurationEdge from './components/edges/ConfigurationEdge';
import SettingsPanel from './components/SettingsPanel';
import { GraphLoadingOverlay } from './components/GraphLoadingOverlay';
import TextEditor from './components/TextEditor';
import Toolbar from './components/Toolbar';
import AddMenu from './components/AddMenu';
import MacroDesignerDialog from './components/dialogs/MacroDesignerDialog';

import type { AppNode, ValidationStatus } from './types/graph';
import { combineValidationStatuses } from './utils/validationStatus';
import { getDirectNodeStatus, getSectionStatus, getSectionValidationKey } from './utils/nodeStatus';
import { filterValidationMap } from './utils/validationVisibility';
import { useVisibility } from './stores/validationSettingsStore';
import { isSaveShortcut } from './utils/editorShortcuts';
import { useUiStore } from './stores/uiStore';
import { buildLayoutPayload } from './utils/layoutPersistence';
import { flushDraftsBeforeSave } from './utils/saveFlow';
import { useMacroDesignerStore } from './stores/macroDesignerStore';
import { useDialogMotion } from './hooks/useDialogMotion';
import { useThemeRevision } from './hooks/useThemeRevision';
import { useNodeDragPreview } from './hooks/useNodeDragPreview';
import { useProjectBoot } from './hooks/useProjectBoot';
import { MOTION } from './utils/motion';
import type { CSSProperties } from 'react';

const nodeTypes: NodeTypes = {
  hardware: HardwareNode,
  subComponent: SubComponentNode,
  feature: FeatureNode,
  group: GroupNode,
  customGroup: CustomGroupNode,
};

const edgeTypes: EdgeTypes = {
  communication: CommunicationEdge,
  configuration: ConfigurationEdge,
};

/** Sits inside <ReactFlow> and calls fitView whenever trigger increments. */
function AutoFitController({ trigger }: { trigger: number }) {
  const { fitView } = useReactFlow();
  const prevTrigger = useRef(trigger);
  useEffect(() => {
    if (trigger !== prevTrigger.current) {
      prevTrigger.current = trigger;
      // Small timeout to let ReactFlow finish positioning nodes before fitting
      const id = setTimeout(() => fitView({ padding: 0.12, duration: 400 }), 80);
      return () => clearTimeout(id);
    }
  }, [trigger, fitView]);
  return null;
}

export default function App() {
  const {
    nodes,
    edges,
    onNodesChange,
    onEdgesChange,
    onConnect,
    selectedNodeId,
    setSelectedNode,
    selectedEdgeId,
    setSelectedEdge,
    updateEdgeData,
    toggleHardwareCollapse,
    autoArrange,
    undo,
    redo,
    fitViewTrigger,
    setNodes,
  } = useGraphStore();
  // #89: toolbar availability is DERIVED from the undo/redo stacks — the store
  // keeps no canUndo/canRedo booleans to go stale.
  const canUndo = useGraphStore(selectCanUndo);
  const canRedo = useGraphStore(selectCanRedo);

  const { selectedSection, setSelectedSection, validation } = useConfigStore();
  const startupPhase = useConfigStore((s) => s.startupPhase);
  const visibility = useVisibility();
  const macroDesignerDrafts = useMacroDesignerStore((state) => state.drafts);
  const macroDesignerNoGoZones = useMacroDesignerStore((state) => state.noGoZones);
  const macroDesignerDockPosition = useMacroDesignerStore((state) => state.dockPosition);
  const macroDesignerRotation = useMacroDesignerStore((state) => state.rotation);
  const [showTextView, setShowTextView] = useState(false);
  // View swap is a cross-fade between two absolutely-stacked layers; both
  // stay mounted, exactly as the hidden-class swap did (viewport law, below).
  const viewMotionVars = { '--kl-view-ms': `${MOTION.panelMs}ms`, '--kl-view-exit-ms': `${MOTION.panelExitMs}ms` } as CSSProperties;
  // The dot-grid color reaches ReactFlow as a RESOLVED prop, so the canvas
  // must re-render on theme flips or the dots keep the old palette (PR #50 B8).
  useThemeRevision();
  const [showAddMenu, setShowAddMenu] = useState(false);
  const [showMacroDesigner, setShowMacroDesigner] = useState(false);
  // Enter/exit motion for the two overlay mounts in the canvas shell.
  const addMenuMotion = useDialogMotion(showAddMenu);
  // Inspector fold: the shell node rides the fold (width), the panel inside
  // keeps its fixed w-96 so the content clips rather than squashing.
  const inspectorMotion = useDialogMotion(
    !showTextView && Boolean(selectedNodeId || selectedEdgeId),
    { enterMs: MOTION.panelMs, exitMs: MOTION.panelExitMs },
  );
  const macroDesignerMotion = useDialogMotion(showMacroDesigner);

  // Load section schemas on mount
  useEffect(() => {
    api.getSchema().then((res) => {
      useConfigStore.getState().setSchemas(res.schemas);
    }).catch((err) => {
      console.error('Failed to load schemas:', err);
    });
  }, []);

  // Startup: read the config from the printer host, build the graph,
  // restore the saved layout — the whole boot effect lives in
  // hooks/useProjectBoot now (LF-F8a move, logic untouched). The
  // layout-read failure flag it returns still gates the autosave below.
  const { layoutReadBlocked } = useProjectBoot();

  // Auto-save layout (debounced) to layout.json on the printer host.
  // One canonical payload (id + position + logicalKey per node,
  // endpoint-bearing edges) so restore can key on content identity.
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const saveLayoutNow = useCallback((n: typeof nodes, e: typeof edges, keepalive = false) => {
    if (n.length === 0) return;
    if (layoutReadBlocked.current) return;
    const macroDesigner = useMacroDesignerStore.getState().exportPersistedState();
    const layout = buildLayoutPayload(n, e, macroDesigner);
    api.saveNativeLayout(layout, { keepalive }).catch(() => { /* ignore save errors */ });
  }, []);

  useEffect(() => {
    if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
    saveTimerRef.current = setTimeout(() => {
      saveLayoutNow(nodes, edges);
    }, 3000);

    return () => {
      if (saveTimerRef.current) clearTimeout(saveTimerRef.current);
    };
  }, [
    nodes,
    edges,
    macroDesignerDrafts,
    macroDesignerNoGoZones,
    macroDesignerDockPosition,
    macroDesignerRotation,
    saveLayoutNow,
  ]);

  // Flush any pending layout save when the page is being unloaded (refresh,
  // close, navigate away). The debounced save races a quick refresh — the
  // last card move / trace bend never reaches disk, which is why positions
  // and pathing only "stuck" when a config save happened to give the timer
  // time to fire. `keepalive` is what makes that work: a plain fetch is
  // aborted when the document dies, and there is no local copy to fall back on.
  useEffect(() => {
    const onUnload = (event: PageTransitionEvent) => {
      const graph = useGraphStore.getState();
      saveLayoutNow(graph.nodes, graph.edges, true);
      // #100 best-effort: start the text-draft flush chain so a parse that
      // is already in flight can land the debounce-window text into the
      // model. Honest limitation: unlike the layout keepalive POST above,
      // the flush is an async parse→write round-trip and the document may
      // die before it completes — there is no synchronous API to persist an
      // un-parsed buffer during unload, and nothing on this path writes the
      // model to disk anyway. The guarantee for typed text is the Save-path
      // flush in ApplyDialog (#100); this call only wins the races the
      // browser allows and is strictly no-worse-than-today.
      // Review R1-F3: SILENT + bfcache-gated + swallowed rejection. On
      // bfcache entry (persisted) the fetch is suspended, not failed — and
      // an aborted fetch is indistinguishable from a syntax error, so a
      // non-silent flush here would wake the RESTORED page with a phantom
      // parse error that hard-blocks its next save. Freezing is not dying:
      // skip the text flush when the page may come back.
      if (!event.persisted) {
        void flushDraftsBeforeSave({ silent: true }).catch(() => {});
      }
    };
    // pagehide ALONE: Chromium and Firefox fire beforeunload AND pagehide on a
    // navigation, so registering both flushed the identical keepalive POST
    // twice per reload. pagehide covers unload, bfcache entry, and the iOS
    // Safari case where beforeunload is unreliable.
    window.addEventListener('pagehide', onUnload);
    return () => {
      window.removeEventListener('pagehide', onUnload);
    };
  }, [saveLayoutNow]);

  useEffect(() => {
    const sectionStatuses = new Map<string, ValidationStatus>();
    // Settings > Validation: hidden findings (master off included) must not
    // color graph dots — statuses derive from the FILTERED findings map.
    const visibleValidation = filterValidationMap(validation, visibility);
    for (const [filename, result] of Object.entries(visibleValidation)) {
      for (const issue of result.errors) {
        if (!issue.section) continue;
        const sectionKey = getSectionValidationKey(filename, issue.section);
        const currentStatus = sectionStatuses.get(sectionKey) || 'valid';
        if (issue.severity === 'error') {
          sectionStatuses.set(sectionKey, 'error');
        } else if (issue.severity === 'warning' && currentStatus !== 'error') {
          sectionStatuses.set(sectionKey, 'warning');
        }
      }
    }

    const nodesById = new Map(nodes.map((node) => [node.id, node]));
    const childrenByParent = new Map<string, AppNode[]>();

    for (const node of nodes) {
      if (!node.parentId) continue;
      const siblings = childrenByParent.get(node.parentId) || [];
      siblings.push(node);
      childrenByParent.set(node.parentId, siblings);
    }

    const statusByNodeId = new Map<string, ValidationStatus>();
    const stack = new Set<string>();

    const computeNodeStatus = (nodeId: string): ValidationStatus => {
      const cached = statusByNodeId.get(nodeId);
      if (cached !== undefined) return cached;
      if (stack.has(nodeId)) return 'valid';

      stack.add(nodeId);
      const node = nodesById.get(nodeId);
      if (!node) {
        stack.delete(nodeId);
        return 'valid';
      }

      const directStatus = getDirectNodeStatus(node, sectionStatuses);
      const childNodes = childrenByParent.get(nodeId) || [];
      const childStatuses = childNodes.map((child) => computeNodeStatus(child.id));
      const nextStatus = combineValidationStatuses([directStatus, ...childStatuses]);

      stack.delete(nodeId);
      statusByNodeId.set(nodeId, nextStatus);
      return nextStatus;
    };

    let changed = false;
    const nextNodes = nodes.map((node) => {
      const nextStatus = computeNodeStatus(node.id);
      const currentData = node.data as Record<string, unknown>;
      const currentHasErrors = !!currentData.hasErrors;
      const currentStatus = (currentData.validationStatus as ValidationStatus | undefined) || 'valid';
      let nextChildren = currentData.children;

      if (node.type === 'group' && Array.isArray(currentData.children)) {
        const currentChildren = currentData.children as Array<Record<string, unknown>>;
        const fallbackConfigFile = typeof currentData.configFile === 'string' ? currentData.configFile : undefined;
        const updatedChildren = currentChildren.map((child) => {
          const sectionHeader = child.sectionHeader;
          const configFile = typeof child.configFile === 'string' ? child.configFile : fallbackConfigFile;
          const childStatus = typeof sectionHeader === 'string'
            ? getSectionStatus(sectionStatuses, configFile, sectionHeader)
            : 'valid';
          const childHasErrors = childStatus === 'error';
          if (child.validationStatus === childStatus && !!child.hasErrors === childHasErrors) {
            return child;
          }
          return {
            ...child,
            validationStatus: childStatus,
            hasErrors: childHasErrors,
          };
        });
        if (updatedChildren.some((child, index) => child !== currentChildren[index])) {
          nextChildren = updatedChildren;
        }
      }

      if (
        currentHasErrors === (nextStatus === 'error')
        && currentStatus === nextStatus
        && nextChildren === currentData.children
      ) {
        return node;
      }
      changed = true;
      return {
        ...node,
        data: {
          ...node.data,
          hasErrors: nextStatus === 'error',
          validationStatus: nextStatus,
          ...(nextChildren !== currentData.children ? { children: nextChildren } : {}),
        },
      } as AppNode;
    });

    if (changed) {
      setNodes(nextNodes);
    }
  }, [nodes, setNodes, validation, visibility]);

  // Keyboard shortcuts for undo/redo (graph only — let textarea handle its own undo)
  useEffect(() => {
    const handleKeyDown = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null;
      const isTextInput = !!target && (
        target.tagName === 'INPUT'
        || target.tagName === 'TEXTAREA'
        || target.tagName === 'SELECT'
        || target.isContentEditable
      );

      // When the text view is active or a text input has focus, let the browser handle undo/redo natively.
      if (showTextView || isTextInput) return;
      if ((e.ctrlKey || e.metaKey) && !e.shiftKey && e.key === 'z') {
        e.preventDefault();
        undo();
      } else if ((e.ctrlKey || e.metaKey) && (e.key === 'y' || (e.shiftKey && e.key === 'z') || (e.shiftKey && e.key === 'Z'))) {
        e.preventDefault();
        redo();
      }
    };
    window.addEventListener('keydown', handleKeyDown);
    return () => window.removeEventListener('keydown', handleKeyDown);
  }, [undo, redo, showTextView]);

  // Ctrl/Cmd+S opens the Save (Apply) dialog from anywhere, and always eats
  // the chord — the browser's own "Save page" is never what a user means
  // here. The Toolbar only honors the request when its Save button is
  // actually visible (see saveDialogNonce).
  useEffect(() => {
    const handleSaveKey = (e: KeyboardEvent) => {
      if (!isSaveShortcut(e)) return;
      e.preventDefault();
      useUiStore.getState().requestOpenSaveDialog();
    };
    window.addEventListener('keydown', handleSaveKey);
    return () => window.removeEventListener('keydown', handleSaveKey);
  }, []);

  // Node drag machinery (hover preview + drag handlers) moved to
  // hooks/useNodeDragPreview (LF-F8a move, bodies untouched).
  const { clearDragHoverPreview, onNodeDragStart, onNodeDrag, onNodeDragStop } =
    useNodeDragPreview();

  const onNodeClick = useCallback(
    (_: React.MouseEvent, node: AppNode) => {
      clearDragHoverPreview();
      setSelectedNode(node.id);
      setSelectedEdge(null);
      const data = node.data as Record<string, unknown>;
      if (data?.sectionHeader) {
        setSelectedSection(
          data.sectionHeader as string,
          data.configFile as string | undefined,
          typeof data.sectionLineNumber === 'number' ? data.sectionLineNumber as number : null,
        );
      } else {
        setSelectedSection(null);
      }
      // Expand collapsed hardware / customGroup nodes on click,
      // but skip SBC nodes that are not enabled as an MCU (they have no sub-components)
      const isSbcWithoutMcu = node.type === 'hardware' && data?.hardwareType === 'sbc' && !data?.isMcu;
      if (!isSbcWithoutMcu && (node.type === 'hardware' || node.type === 'customGroup') && data?.collapsed) {
        toggleHardwareCollapse(node.id);
      }
    },
    [clearDragHoverPreview, setSelectedNode, setSelectedEdge, setSelectedSection, toggleHardwareCollapse],
  );

  const onEdgeClick = useCallback(
    (_: React.MouseEvent, edge: { id: string }) => {
      setSelectedEdge(edge.id);
      setSelectedNode(null);
      setSelectedSection(null);
    },
    [setSelectedEdge, setSelectedNode, setSelectedSection],
  );

  const onPaneClick = useCallback(() => {
    clearDragHoverPreview();
    setSelectedNode(null);
    setSelectedEdge(null);
    setSelectedSection(null);
  }, [clearDragHoverPreview, setSelectedNode, setSelectedEdge, setSelectedSection]);

  return (
    <div className="flex flex-col h-screen w-screen">
      {/* Header */}
      <header className="flex items-center gap-4 h-12 px-4 border-b border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] shrink-0 overflow-hidden">
        <div className="flex items-center gap-3 shrink-0">
          <svg width="24" height="24" viewBox="0 0 32 32" fill="none">
            <rect width="32" height="32" rx="4" style={{ fill: 'var(--color-bg-secondary)' }} />
            <path d="M8 16h16M16 8v16" style={{ stroke: 'var(--color-accent)' }} strokeWidth="2" strokeLinecap="round" />
            <circle cx="8" cy="16" r="2.5" style={{ fill: 'var(--color-accent)' }} />
            <circle cx="24" cy="16" r="2.5" style={{ fill: 'var(--color-accent)' }} />
            <circle cx="16" cy="8" r="2.5" style={{ fill: 'var(--color-graph-hue-pink-light)' }} />
            <circle cx="16" cy="24" r="2.5" style={{ fill: 'var(--color-graph-hue-pink-light)' }} />
          </svg>
          <h1 className="text-sm font-semibold text-[var(--color-text-primary)]">
            Klipper Wire Configurator
          </h1>
        </div>
        <div className="flex-1 min-w-0 overflow-x-auto overflow-y-hidden">
          <div className="flex justify-end min-w-max pl-2">
            <Toolbar
              showTextView={showTextView}
              onToggleAddMenu={() => setShowAddMenu(!showAddMenu)}
              onOpenMacroDesigner={() => setShowMacroDesigner(true)}
              onShowTextView={() => setShowTextView(true)}
              onToggleTextView={() => {
                // Text edits apply to the model live, so switching views is
                // always safe — nothing to apply, nothing to lose.
                // Both views stay mounted; ReactFlow keeps viewport + selection.
                setShowTextView(!showTextView);
              }}
            />
          </div>
        </div>
      </header>

      {/* Main content */}
      <div className="flex flex-1 overflow-hidden">
        {/* Graph or Text view — both stay mounted so ReactFlow keeps its
            viewport/zoom/selection across toggles; only visibility flips. */}
        <div className="flex-1 relative">
          <div
            className="kl-view absolute inset-0"
            data-hidden={showTextView}
            style={viewMotionVars}
          >
            <ReactFlow
              nodes={nodes}
              edges={edges}
              onNodesChange={onNodesChange}
              onEdgesChange={onEdgesChange}
              onConnect={onConnect}
              onNodeClick={onNodeClick}
              onEdgeClick={onEdgeClick}
              onPaneClick={onPaneClick}
              onNodeDragStart={onNodeDragStart}
              onNodeDrag={onNodeDrag}
              onNodeDragStop={onNodeDragStop}
              nodeTypes={nodeTypes}
              edgeTypes={edgeTypes}
              fitView
              snapToGrid
              snapGrid={[20, 20]}
              connectionRadius={30}
              connectionMode={ConnectionMode.Loose}
              deleteKeyCode="Delete"
              className="bg-[var(--color-canvas-bg)]"
              elevateNodesOnSelect={false}
            >
              <AutoFitController trigger={fitViewTrigger} />
              <Background variant={BackgroundVariant.Dots} gap={20} size={1} color={cssVar('color-bg-tertiary', '#334155')} />
              <Controls />
              <MiniMap
                nodeStrokeWidth={3}
                pannable
                zoomable
              />
              <Panel position="top-left" className="flex gap-2">
                <button
                  onClick={undo}
                  disabled={!canUndo}
                  title="Undo (Ctrl+Z)"
                  className="flex items-center justify-center w-9 h-9 rounded-lg bg-[var(--color-bg-secondary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-tertiary)] transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
                >
                  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                    <path d="M3 6h7a3 3 0 010 6H8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                    <path d="M6 3L3 6l3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </button>
                <button
                  onClick={redo}
                  disabled={!canRedo}
                  title="Redo (Ctrl+Y)"
                  className="flex items-center justify-center w-9 h-9 rounded-lg bg-[var(--color-bg-secondary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-tertiary)] transition-colors disabled:opacity-30 disabled:cursor-not-allowed"
                >
                  <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                    <path d="M13 6H6a3 3 0 000 6h2" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                    <path d="M10 3l3 3-3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                </button>
                <button
                  onClick={autoArrange}
                  title="Auto-arrange layout"
                  className="flex items-center gap-1.5 px-3 h-9 rounded-lg bg-[var(--color-bg-secondary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-tertiary)] transition-colors text-xs font-medium"
                >
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                    <rect x="1" y="1" width="5" height="4" rx="1" stroke="currentColor" strokeWidth="1.2" />
                    <rect x="10" y="1" width="5" height="4" rx="1" stroke="currentColor" strokeWidth="1.2" />
                    <rect x="5.5" y="11" width="5" height="4" rx="1" stroke="currentColor" strokeWidth="1.2" />
                    <path d="M3.5 5v3h5v-3M8 8v3" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
                  </svg>
                  Arrange
                </button>
              </Panel>
            </ReactFlow>
          </div>
          <div
            className="kl-view absolute inset-0"
            data-hidden={!showTextView}
            style={viewMotionVars}
          >
            <TextEditor isActive={showTextView} />
          </div>

          {/* Startup loading indicator — covers the blank canvas while the
              config read / graph build is in flight (graph view only; the
              text view has its own content as soon as configs land). */}
          {!showTextView && <GraphLoadingOverlay active={startupPhase === 'loading'} />}

          {/* Add Menu Overlay */}
          {addMenuMotion.mounted && (
            <AddMenu motion={addMenuMotion} onClose={() => setShowAddMenu(false)} />
          )}
          {macroDesignerMotion.mounted && (
            <MacroDesignerDialog motion={macroDesignerMotion} onClose={() => setShowMacroDesigner(false)} />
          )}
        </div>

        {/* Settings Panel (right sidebar) — hidden when text view is active;
            folds by width so the canvas resizes fluidly (same law as the dock) */}
        {inspectorMotion.mounted && (
          <div
            className="kl-inspector shrink-0"
            data-phase={inspectorMotion.phase}
            inert={inspectorMotion.phase === 'closing'}
            style={inspectorMotion.vars}
          >
            <SettingsPanel />
          </div>
        )}
      </div>

    </div>
  );
}
