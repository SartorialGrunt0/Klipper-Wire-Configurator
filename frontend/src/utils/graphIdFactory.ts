/**
 * Node/edge id factories (LF-F4 split out of stores/graphStore.ts).
 *
 * Monotonic module-level counters, exactly as the store kept them: ids are
 * unique per page session and never reused.
 */

export let nodeIdCounter = 0;
export let edgeIdCounter = 0;

export function nextNodeId(): string {
  return `node_${++nodeIdCounter}`;
}
export function nextEdgeId(): string {
  return `edge_${++edgeIdCounter}`;
}
