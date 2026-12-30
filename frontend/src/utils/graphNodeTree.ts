/**
 * Parent/child structure operations on flat node arrays (LF-F4 split out of
 * stores/graphStore.ts). React Flow keeps nodes in one array and resolves
 * parents through parentId, so ordering and subtree removal live here.
 */

import type { AppNode, AppEdge } from '../types/graph';

/** Root + ALL transitive descendants of `id` — THE definition of what dies in
 *  a delete cascade (the #84 selection re-resolution and removeNodesFromGraph
 *  must agree; two BFS copies was the drift risk). */
export function collectDescendantIds(nodes: AppNode[], id: string): Set<string> {
  const removedIds = new Set<string>();
  const queue = [id];

  while (queue.length > 0) {
    const currentId = queue.shift()!;
    if (removedIds.has(currentId)) continue;
    removedIds.add(currentId);
    for (const node of nodes) {
      if (node.parentId === currentId && !removedIds.has(node.id)) {
        queue.push(node.id);
      }
    }
  }
  return removedIds;
}

export function removeNodesFromGraph(nodes: AppNode[], edges: AppEdge[], id: string) {
  const removedIds = collectDescendantIds(nodes, id);
  return {
    nodes: nodes.filter((node) => !removedIds.has(node.id)),
    edges: edges.filter((edge) => !removedIds.has(edge.source) && !removedIds.has(edge.target)),
  };
}

/**
 * Sort nodes so that parent nodes always appear before their children.
 * ReactFlow requires this ordering to avoid "Parent node not found" errors.
 */
export function sortNodesParentsFirst(nodes: AppNode[]): AppNode[] {
  const parentless: AppNode[] = [];
  const childrenByParent = new Map<string, AppNode[]>();
  for (const n of nodes) {
    if (!n.parentId) {
      parentless.push(n);
    } else {
      const list = childrenByParent.get(n.parentId) || [];
      list.push(n);
      childrenByParent.set(n.parentId, list);
    }
  }
  const result: AppNode[] = [];
  for (const n of parentless) {
    result.push(n);
    const children = childrenByParent.get(n.id);
    if (children) result.push(...children);
  }
  // Include orphans (parent not in current array) at the end
  const inResult = new Set(result.map((n) => n.id));
  for (const n of nodes) {
    if (!inResult.has(n.id)) result.push(n);
  }
  return result;
}
