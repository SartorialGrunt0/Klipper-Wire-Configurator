/**
 * Text-editor to graph reconciliation for one config file (LF-F4 split out of
 * stores/graphStore.ts).
 *
 * Same five steps as the store action that still owns them: drop nodes whose
 * sections are gone, refresh group children, refresh suppressed flags, add
 * nodes for new sections, then mirror include directives into configuration
 * edges and recompute isNotIncluded / commType on communication edges.
 *
 * NOT pure: get is the live graph-store read (steps 4 and 5 deliberately
 * re-read state the writes above changed) and the graph actions it calls
 * mutate state. Keep it that way — reading a snapshot instead of the live
 * store was the original SBC-shadowing bug class.
 *
 * The service-level text-to-graph entry point lives in services/graphSync.ts.
 */

import type { AppNode, AppEdge } from '../types/graph';
import type { CommunicationType, ConfigFile, HardwareType } from '../types/config';
import { CHILD_NODE_Z_INDEX } from '../constants/graphLayout';
import {
  FEATURE_TYPES,
  SUB_COMPONENT_TYPES,
  getComponentGroup,
  isDynamicSubComponentType,
} from '../constants/sectionGroups';
import {
  matchesSectionRef,
  sectionIdentity,
  sectionIdentityForSection,
} from './graphSectionIdentity';
import { reachableViaConfigEdges } from './configReachability';
import { sortNodesParentsFirst } from './graphNodeTree';
import { nextNodeId } from './graphIdFactory';

export interface GraphSyncStore {
  nodes: AppNode[];
  edges: AppEdge[];
  toggleHardwareCollapse: (id: string) => void;
  reflowParentChildren: (parentId: string) => void;
  addConfigurationEdge: (
    sourceId: string,
    targetId: string,
    hwType: HardwareType,
    sourceHandle?: string,
    targetHandle?: string,
  ) => string;
  updateEdgeData: (id: string, data: Partial<AppEdge['data']>) => void;
}

export interface GraphSyncDeps {
  /** Live graph-store read — later steps must see earlier writes. */
  get: () => GraphSyncStore;
  set: (
    partial:
      | Partial<Pick<GraphSyncStore, 'nodes' | 'edges'>>
      | ((state: GraphSyncStore) => Partial<Pick<GraphSyncStore, 'nodes' | 'edges'>>),
  ) => void;
  detectNodeCommType: (nodeData: Record<string, unknown>) => CommunicationType;
}

export function syncGraphWithConfigFile(
  filename: string,
  cf: ConfigFile,
  deps: GraphSyncDeps,
): void {
  const { get, set, detectNodeCommType } = deps;

  const state = get();
  let updatedNodes = [...state.nodes] as AppNode[];
  let changed = false;

  // Build a set of all section headers in this config file
  const configSectionHeaders = new Set(cf.sections.map((s) => sectionIdentityForSection(s)));

  // Find all nodes that belong to this config file
  const fileNodes = updatedNodes.filter((n) => {
    const d = n.data as Record<string, unknown>;
    return d.configFile === filename && (n.type === 'subComponent' || n.type === 'feature');
  });
  const fileGroups = updatedNodes.filter((n) => {
    const d = n.data as Record<string, unknown>;
    return d.configFile === filename && n.type === 'group';
  });

  // Track which section headers have graph nodes
  const graphSectionHeaders = new Set<string>();
  for (const n of fileNodes) {
    const d = n.data as Record<string, unknown>;
    graphSectionHeaders.add(sectionIdentity(d.sectionHeader as string, d.sectionLineNumber as number | undefined));
  }
  for (const n of fileGroups) {
    const d = n.data as Record<string, unknown>;
    const children = d.children as Array<{ sectionHeader: string; sectionLineNumber?: number }> | undefined;
    if (children) {
      for (const c of children) {
        graphSectionHeaders.add(sectionIdentity(c.sectionHeader, c.sectionLineNumber));
      }
    }
  }

  // 1. Remove nodes for sections that no longer exist in config
  const removedIds = new Set<string>();
  for (const n of fileNodes) {
    const d = n.data as Record<string, unknown>;
    const sectionHeader = d.sectionHeader as string;
    const sectionLineNumber = d.sectionLineNumber as number | undefined;
    if (!configSectionHeaders.has(sectionIdentity(sectionHeader, sectionLineNumber))) {
      removedIds.add(n.id);
      changed = true;
    }
  }
  // Update groups: remove children whose sections no longer exist
  for (const n of fileGroups) {
    const d = n.data as Record<string, unknown>;
    const children = d.children as Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string }> | undefined;
    if (children) {
      const filtered = children.filter((c) => {
        const childFile = c.configFile || filename;
        if (childFile !== filename) return true;
        return configSectionHeaders.has(sectionIdentity(c.sectionHeader, c.sectionLineNumber));
      });
      if (filtered.length !== children.length) {
        changed = true;
        if (filtered.length === 0) {
          removedIds.add(n.id);
        } else {
          updatedNodes = updatedNodes.map((un) =>
            un.id === n.id ? { ...un, data: { ...un.data, children: filtered } } as AppNode : un,
          );
        }
      }
    }
  }

  if (removedIds.size > 0) {
    updatedNodes = updatedNodes.filter((n) => !removedIds.has(n.id));
  }

  // 2. Update suppressed state: check if all non-comment params are commented out
  for (let i = 0; i < updatedNodes.length; i++) {
    const n = updatedNodes[i];
    const d = n.data as Record<string, unknown>;
    if (d.configFile !== filename) continue;

    if (n.type === 'subComponent' || n.type === 'feature') {
      const sectionHeader = d.sectionHeader as string;
      const section = cf.sections.find((s) => matchesSectionRef(s, { sectionHeader, sectionLineNumber: d.sectionLineNumber as number | undefined }));
      if (section) {
        const realParams = section.params.filter((p) => p.key !== '_comment_');
        const allCommented = realParams.length > 0 && realParams.every((p) => p.is_commented_out);
        const wasSuppressed = !!d.isSuppressed;
        if (allCommented !== wasSuppressed) {
          updatedNodes[i] = { ...n, data: { ...n.data, isSuppressed: allCommented } } as AppNode;
          changed = true;
        }
      }
    } else if (n.type === 'group') {
      const children = d.children as Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string; isSuppressed?: boolean }> | undefined;
      if (children) {
        const updatedChildren = children.map((c) => {
          const childFile = c.configFile || filename;
          if (childFile !== filename) return c;
          const section = cf.sections.find((s) => matchesSectionRef(s, c));
          if (section) {
            const realParams = section.params.filter((p) => p.key !== '_comment_');
            const allCommented = realParams.length > 0 && realParams.every((p) => p.is_commented_out);
            if (allCommented !== !!c.isSuppressed) {
              changed = true;
              return { ...c, isSuppressed: allCommented };
            }
          }
          return c;
        });
        if (changed) {
          updatedNodes[i] = { ...n, data: { ...n.data, children: updatedChildren } } as AppNode;
        }
      }
    }
  }

  // 3. Add nodes for new sections that don't have graph nodes
  // Find the parent hardware node for this file. printer.cfg can host BOTH
  // the SBC node and the primary mainboard node, and graphBuilder inserts
  // the SBC FIRST — a bare find() parented every sync-added section to the
  // SBC card. Mirror the include-edge resolution in step 4: among the
  // file's hardware nodes prefer isPrimary.
  const parentCandidates = updatedNodes.filter(
    (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).configFile === filename,
  );
  let parentNode = parentCandidates.find(
    (n) => Boolean((n.data as Record<string, unknown>).isPrimary),
  ) ?? parentCandidates[0];
  // Fallback: match by basename in case the path format differs
  if (!parentNode) {
    const bn = filename.replace(/^.*[\\/]/, '');
    const byBasename = updatedNodes.filter(
      (n) => n.type === 'hardware' && ((n.data as Record<string, unknown>).configFile as string || '').replace(/^.*[\\/]/, '') === bn,
    );
    parentNode = byBasename.find(
      (n) => Boolean((n.data as Record<string, unknown>).isPrimary),
    ) ?? byBasename[0];
  }
  const parentId = parentNode?.id;

  if (parentId) {
    // Rebuild set of current graph headers after removals
    const currentGraphHeaders = new Set<string>();
    for (const n of updatedNodes) {
      const nd = n.data as Record<string, unknown>;
      if (n.type === 'subComponent' || n.type === 'feature') {
        currentGraphHeaders.add(sectionIdentity(nd.sectionHeader as string, nd.sectionLineNumber as number | undefined));
      } else if (n.type === 'group') {
        const ch = nd.children as Array<{ sectionHeader: string; sectionLineNumber?: number }> | undefined;
        if (ch) for (const c of ch) currentGraphHeaders.add(sectionIdentity(c.sectionHeader, c.sectionLineNumber));
      }
    }

    for (const sec of cf.sections) {
      if (sec.section_type === 'include') continue;
      if (currentGraphHeaders.has(sectionIdentityForSection(sec))) continue;

      const isFeature = FEATURE_TYPES.has(sec.section_type);
      const isSub = SUB_COMPONENT_TYPES.has(sec.section_type) || isDynamicSubComponentType(sec.section_type);
      if (!isFeature && !isSub) continue;

      const label = sec.section_name
        ? `${sec.section_type}: ${sec.section_name}`
        : sec.section_type;

      const componentGroup = getComponentGroup(sec.section_type, isFeature);

      const suppressed = sec.params.filter((p) => p.key !== '_comment_').every((p) => p.is_commented_out) &&
        sec.params.filter((p) => p.key !== '_comment_').length > 0;

      const newNode: AppNode = {
        id: nextNodeId(),
        type: isFeature ? 'feature' : 'subComponent',
        position: { x: isFeature ? 12 : 208, y: 0 },
        parentId,
        zIndex: CHILD_NODE_Z_INDEX,
        data: {
          sectionType: sec.section_type,
          sectionHeader: sec.full_header,
          sectionLineNumber: sec.line_number,
          label,
          componentGroup,
          section: sec,
          configFile: filename,
          hasErrors: false,
          isSuppressed: suppressed,
          ...(isFeature
            ? { parentId }
            : { parentHardwareId: parentId }),
        },
      } as unknown as AppNode;

      updatedNodes.push(newNode);
      changed = true;
    }
  }

  if (changed) {
    set({ nodes: sortNodesParentsFirst(updatedNodes) });
    // Reflow parent's children to fix positions
    if (parentId) {
      // Expand the parent hardware node if it's collapsed so new children are visible
      const parentNow = get().nodes.find((n) => n.id === parentId);
      if (parentNow && (parentNow.data as Record<string, unknown>).collapsed) {
        get().toggleHardwareCollapse(parentId);
      }
      get().reflowParentChildren(parentId);
    }
  }

  // 4. Sync include directives → configuration edges
  // Find the hardware node for this config file. printer.cfg can host BOTH the
  // primary mainboard [mcu] and the SBC host_mcu — when multiple hardware
  // nodes share the file, the include edge must attach to the PRIMARY node
  // (isPrimary), not whichever node happens to appear first (graphBuilder
  // inserts the SBC first, which caused phantom edges to the SBC).
  const matchingHwNodes = get().nodes.filter((n) => {
    if (n.type !== 'hardware') return false;
    const nodeFile = (n.data as Record<string, unknown>).configFile as string || '';
    const nodeBasename = nodeFile.replace(/^.*[\\/]/, '');
    const filenameBasename = filename.replace(/^.*[\\/]/, '');
    return nodeFile === filename || nodeBasename === filenameBasename;
  });
  const thisHwNode = matchingHwNodes.find(
    (n) => Boolean((n.data as Record<string, unknown>).isPrimary),
  )
  // SBC-never-wins law: the builder flags the resolved primary (#66), but a
  // layout restored over flagless nodes or a pre-flag save can still arrive
  // without one — fall to the first NON-SBC candidate, never to array
  // position 0 (the SBC).
  ?? matchingHwNodes.find((n) => (n.data as Record<string, unknown>).hardwareType !== 'sbc')
  ?? matchingHwNodes[0];

  if (thisHwNode) {
    const includes = cf.includes || [];

    // Helper: is this edge a config edge connecting the same two hardware nodes
    // (either direction)? Mirrors onConnect's pair normalization — direction
    // never matters, the include always lives in the primary file.
    const isPairEdge = (e: AppEdge, aId: string, bId: string) =>
      (e.data as Record<string, unknown>)?.edgeType === 'configuration' &&
      ((e.source === aId && e.target === bId) || (e.source === bId && e.target === aId));

    // Remove configuration edges no longer backed by an active include in
    // THIS file. Pair-based (#78 F05): the edge is matched in EITHER stored
    // direction, because pre-fix syncs wrote `holder → included` for non-
    // primary holders and a direction-blind removal must still retire them.
    // Ownership guard: an edge is THIS file's declaration only when the arrow
    // points INTO this node (`included → holder`, holder = this file's node)
    // or this file still names the other file in a COMMENTED include (the
    // comment that deactivated it). An edge where this node is the INCLUDED
    // side belongs to the other file's declaration and must survive this sync.
    const commentedIncludes = (cf.sections || [])
      .filter((s) => s.section_type === 'include' && s.is_commented_out)
      .map((s) => s.section_name);
    const matchesAnyInclude = (file: string, patterns: string[]) => {
      const fileBase = file.replace(/^.*[\\/]/, '');
      return patterns.some((inc) => inc === file || inc.replace(/^.*[\\/]/, '') === fileBase);
    };
    const adjacentConfigEdges = get().edges.filter(
      (e) =>
        (e.data as Record<string, unknown>)?.edgeType === 'configuration' &&
        (e.source === thisHwNode.id || e.target === thisHwNode.id),
    );
    for (const edge of adjacentConfigEdges) {
      const otherId = edge.source === thisHwNode.id ? edge.target : edge.source;
      const otherNode = get().nodes.find((n) => n.id === otherId);
      if (!otherNode) continue;
      const otherFile = (otherNode.data as Record<string, unknown>).configFile as string || '';
      if (matchesAnyInclude(otherFile, includes)) continue; // still an active include
      // (#R2C) A LEGACY holder→included edge (holder sits on the SOURCE side,
      // which only the holder-primary orientation ever produced) IS this
      // file's declaration: the primary/root file's include line is what the
      // edge described, and its absence above means that declaration is gone.
      const legacyHolderSideEdge =
        edge.source === thisHwNode.id &&
        (Boolean((thisHwNode.data as Record<string, unknown>).isPrimary) ||
          cf.filename.replace(/^.*[\\/]/, '') === 'printer.cfg') &&
        !Boolean((otherNode.data as Record<string, unknown>).isPrimary);
      const declaredByThisFile =
        edge.target === thisHwNode.id || matchesAnyInclude(otherFile, commentedIncludes) || legacyHolderSideEdge;
      if (declaredByThisFile) {
        set((s) => ({ edges: s.edges.filter((e2) => e2.id !== edge.id) }));
      }
    }

    // Add configuration edges for newly-added include directives.
    // The include belongs to THIS hardware node's file, but the edge that
    // represents it must connect the two hardware nodes of the involved
    // files — resolved by filename, never by assuming thisHwNode is the
    // primary. thisHwNode is already resolved filter-then-prefer-isPrimary,
    // so an include declared in printer.cfg lands on the PRIMARY node (never
    // the SBC that graphBuilder inserted first). #78 F05 direction law: the
    // arrow is ALWAYS `included → holder`, exactly like the builder and
    // onConnect — primary-ness picks WHICH node holds the edge, never the
    // direction (a holder→included arrow disagreed with both and made step 5
    // and the comm-edge memo disagree with the text).
    for (const inc of includes) {
      const incBasename = inc.replace(/^.*[\\/]/, '');
      const includedHwNode = get().nodes.find((n) => {
        if (n.type !== 'hardware') return false;
        const nodeFile = (n.data as Record<string, unknown>).configFile as string || '';
        const nodeBasename = nodeFile.replace(/^.*[\\/]/, '');
        return nodeBasename === incBasename || nodeFile === inc;
      });
      if (!includedHwNode || includedHwNode.id === thisHwNode.id) continue;
      const edgeExists = get().edges.some((e) => isPairEdge(e, includedHwNode.id, thisHwNode.id));
      if (!edgeExists) {
        const hwType = (includedHwNode.data as Record<string, unknown>).hardwareType as HardwareType;
        get().addConfigurationEdge(includedHwNode.id, thisHwNode.id, hwType);
      }
    }

    // 5. Update isNotIncluded on all communication edges based on current graph state
    const sbcNode = get().nodes.find(
      (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).hardwareType === 'sbc',
    );
    // #78: the retired shape here checked a DIRECT pair edge
    // (`source === hw && target === printerNode`), which disagreed with the
    // comm-edge memo and missed every transitive include chain. The recompute
    // now walks ANY chain of configuration edges (undirected BFS rooted at
    // resolvePrimaryHardwareNode — flag → first non-SBC → position, the same
    // SBC-never-wins resolution this step used after the shadowing fix).
    if (sbcNode) {
      const allCommEdges = get().edges.filter(
        (e) => (e.data as Record<string, unknown>)?.edgeType === 'communication',
      );
      for (const commEdge of allCommEdges) {
        const nonSbcId = commEdge.source === sbcNode.id ? commEdge.target : commEdge.source;
        const hwNode = get().nodes.find((n) => n.id === nonSbcId);
        if (!hwNode) continue;
        // Basename-normalized (graphSync.ts: webkitdirectory imports carry
        // path prefixes in configFile) — the raw compare here was the same
        // shadowing pattern step 5 just had, one line deeper.
        const hwConfigFile = ((hwNode.data as Record<string, unknown>).configFile as string || '').replace(/^.*[\\/]/, '');
        let isNotIncluded = true;
        if (hwConfigFile === 'printer.cfg' || hwNode.id === sbcNode.id) {
          isNotIncluded = false;
        } else {
          isNotIncluded = !reachableViaConfigEdges(hwNode.id, get().nodes, get().edges);
        }
        const prevData = commEdge.data as Record<string, unknown>;
        if (!!prevData.isNotIncluded !== isNotIncluded) {
          get().updateEdgeData(commEdge.id, { isNotIncluded });
        }
      }

      // Update commType for this file's communication edge if MCU params changed
      if ((thisHwNode.data as Record<string, unknown>).hardwareType !== 'sbc') {
        const commEdge = get().edges.find(
          (e) =>
            (e.data as Record<string, unknown>)?.edgeType === 'communication' &&
            ((e.source === sbcNode.id && e.target === thisHwNode.id) ||
              (e.source === thisHwNode.id && e.target === sbcNode.id)),
        );
        if (commEdge) {
          const newCommType = detectNodeCommType(thisHwNode.data as Record<string, unknown>);
          const prevCommType = (commEdge.data as Record<string, unknown>).commType as string;
          if (prevCommType !== newCommType) {
            get().updateEdgeData(commEdge.id, { commType: newCommType });
          }
        }
      }
    }
  }
}
