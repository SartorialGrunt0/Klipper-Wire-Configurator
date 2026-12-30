/**
 * Undo/redo history for the graph editor (LF-F4 split out of
 * stores/graphStore.ts).
 *
 * #89: the stacks moved INTO the graph store state (undoStack / redoStack
 * fields on useGraphStore). Keeping them module-level singletons forced every
 * mutation site to mirror their emptiness into canUndo/canRedo booleans, and
 * any path that emptied a stack without resetting the flags left an armed
 * Undo button whose undo() early-returns — a silently dead control. With the
 * stacks in state, toolbar availability is a pure derivation (selectCanUndo /
 * selectCanRedo) and cannot drift. The store owns the pushHistory / undo /
 * redo wiring; this module owns only the entry shape and the cap. Entries
 * snapshot the graph AND the config files: an undo restores both sides
 * together, so the entry shape must keep carrying configFiles / activeFile.
 */

import type { AppNode, AppEdge } from '../types/graph';
import type { ConfigFile } from '../types/config';

// ── History for undo/redo ─────────────────────────────────────────
export interface HistoryEntry {
  nodes: AppNode[];
  edges: AppEdge[];
  configFiles: Record<string, ConfigFile>;
  activeFile: string;
}
export const MAX_HISTORY = 50;
