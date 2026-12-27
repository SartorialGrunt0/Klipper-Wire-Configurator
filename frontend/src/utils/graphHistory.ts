/**
 * Undo/redo history for the graph editor (LF-F4 split out of
 * stores/graphStore.ts).
 *
 * The stacks are module-level singletons — one history per page session, the
 * same lifetime the store gave them. Entries snapshot the graph AND the config
 * files: an undo restores both sides together, so the entry shape must keep
 * carrying configFiles / activeFile. The store owns the pushHistory / undo /
 * redo wiring; this module owns only the storage.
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
export const undoStack: HistoryEntry[] = [];
export const redoStack: HistoryEntry[] = [];
