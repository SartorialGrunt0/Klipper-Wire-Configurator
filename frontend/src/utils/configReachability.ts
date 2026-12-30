/**
 * Transitive include reachability for a Klipper project (#78).
 *
 * Klipper resolves [include] recursively (klippy configfile.py
 * _resolve_include), so "is this board/config included?" is always a graph
 * walk — never a direct pair check. Three consumers share these walks so the
 * builder, the text-sync recompute and the comm-edge memo cannot drift apart
 * (plan law 4: configuration edges mirror include text; reachability is
 * transitive).
 *
 * Known limitation, deliberate (rev-2 F14): glob patterns
 * (`[include boards/*.cfg]`) match LITERALLY — a board reachable only through
 * a glob include stays flagged, exactly as every other include consumer does
 * today. Widening it here would desync the mirror; fix it everywhere or
 * nowhere.
 */

import type { AppEdge, AppNode } from '../types/graph';
import { basenameOf } from './pathName';

/**
 * File-level: basenames reachable from the main file via ACTIVE includes,
 * transitively (Klipper resolves [include] recursively). Cycle-safe; keys
 * may carry path prefixes (webkitdirectory imports), patterns match on exact
 * string or basename. Returns BASENAMES so callers compare without path noise.
 */
/**
 * Resolve an include PATTERN to a project file KEY (C-88): exact string, or
 * basename equality. THE one rule every include consumer shares — the
 * builder's declaredOrder DFS + parentsOf matcher, the sync commented-include
 * filter, and the store's re-home scan each used to hand-roll their own
 * spelling; all four accepted the same {exact, basename} set (the
 * endsWith('/base') variant was a subset of basename equality). Precedence
 * is EXACT-FIRST — Klipper's glob matches the exactly-named file, and the
 * builder DFS this absorbed was exact-first; single-pass find would let a
 * basename twin earlier in the key list steal the tie (review FC-1).
 */
/**
 * THE comm-edge display predicate (#91): one law that previously lived as
 * three divergent predicates — the builder's static include-set flag, sync
 * step 5's literal-plus-reachability recompute, and CommunicationEdge's
 * render memo. Law: SBC endpoints and the primary never gray (isPrimary flag
 * or a main-file basename match, prefix-safe for webkitdirectory imports);
 * everything else is transitive CONFIG-edge reachability from the resolved
 * primary, which is what keeps graying reactive to trace-line edits.
 * Sync step 5 writes the flag through this (source of truth for persisted
 * state); the component memo re-reads it through this (freshness between
 * syncs). The builder no longer invents a flag at all — sync decides.
 */
export function isCommEdgeIncluded(
  hwNode: AppNode,
  nodes: AppNode[],
  edges: AppEdge[],
): boolean {
  const d = hwNode.data as Record<string, unknown>;
  if (d.hardwareType === 'sbc' || d.isPrimary === true) return true;
  const file = (d.configFile as string) || '';
  if (file && basenameOf(file) === 'printer.cfg') return true;
  return reachableViaConfigEdges(hwNode.id, nodes, edges);
}

export function resolveIncludeKey(
  keys: readonly string[],
  pattern: string,
): string | undefined {
  // Exact key first, then basename — Klipper resolves a bare pattern to the
  // exactly-named file, and the builder DFS this helper absorbed had the same
  // precedence. A single-pass find would let an earlier twin win.
  const exact = keys.find((k) => k === pattern);
  if (exact !== undefined) return exact;
  const base = basenameOf(pattern);
  return keys.find((k) => basenameOf(k) === base);
}

export function buildReachableIncludes(
  configFiles: Record<string, { includes: string[] }>,
  mainFile: string,
): Set<string> {
  const keys = Object.keys(configFiles);
  const resolve = (pattern: string): string | undefined => resolveIncludeKey(keys, pattern);
  const reachable = new Set<string>([basenameOf(mainFile)]);
  const start = resolve(mainFile);
  const visited = new Set<string>(start === undefined ? [] : [start]);
  const queue: string[] = start === undefined ? [] : [start];
  while (queue.length > 0) {
    const key = queue.shift() as string;
    for (const inc of configFiles[key]?.includes ?? []) {
      reachable.add(basenameOf(inc));
      const next = resolve(inc);
      if (next !== undefined && !visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }
  return reachable;
}

/**
 * The primary hardware node by the PR #65 read-site order: isPrimary flag →
 * first non-SBC → position. Flag-INDEPENDENT by design (D2): a named-mainboard
 * project carries NO flag (#66) and must still resolve a root — never fall
 * through to position 0 while an SBC sits first (SBC-never-wins law).
 */
export function resolvePrimaryHardwareNode(nodes: AppNode[]): AppNode | undefined {
  const hardware = nodes.filter((n) => n.type === 'hardware');
  const dataOf = (n: AppNode) => n.data as Record<string, unknown>;
  return (
    hardware.find((n) => dataOf(n).isPrimary === true)
    ?? hardware.find((n) => dataOf(n).hardwareType !== 'sbc')
    ?? hardware[0]
  );
}

/**
 * Node-level: is `nodeId` connected to the primary hardware node via ANY chain
 * of configuration edges (undirected BFS — a mirror chain counts whichever
 * direction each link was stored in)? Fail-OPEN: with no hardware node to root
 * a walk at all, nothing gets disabled (the memo's pre-#78 behavior).
 * Same-FILE law (review A2): a second hardware card living in the PRIMARY's
 * file (the named-mainboard [mcu x] shape) gets NO config edge — the mirror
 * never draws edges inside one file — so co-located files short-circuit to
 * reachable, matching the builder's transitive `included` and sync step 5's
 * printer.cfg rule.
 */
export function reachableViaConfigEdges(
  nodeId: string,
  nodes: AppNode[],
  edges: AppEdge[],
): boolean {
  const root = resolvePrimaryHardwareNode(nodes);
  if (!root) return true;
  if (root.id === nodeId) return true;
  const fileOf = (n: AppNode) => basenameOf(String((n.data as Record<string, unknown> | undefined)?.configFile ?? ''));
  const rootFile = fileOf(root);
  if (rootFile !== '') {
    const self = nodes.find((n) => n.id === nodeId);
    if (self && fileOf(self) === rootFile) return true;
  }
  const adjacency = new Map<string, string[]>();
  const link = (a: string, b: string) => {
    const list = adjacency.get(a);
    if (list) list.push(b);
    else adjacency.set(a, [b]);
  };
  for (const edge of edges) {
    if ((edge.data as Record<string, unknown> | undefined)?.edgeType !== 'configuration') continue;
    link(edge.source, edge.target);
    link(edge.target, edge.source);
  }
  const visited = new Set<string>([root.id]);
  const queue: string[] = [root.id];
  while (queue.length > 0) {
    for (const next of adjacency.get(queue.shift() as string) ?? []) {
      if (next === nodeId) return true;
      if (!visited.has(next)) {
        visited.add(next);
        queue.push(next);
      }
    }
  }
  return false;
}
