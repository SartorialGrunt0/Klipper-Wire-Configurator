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
import type { CommunicationType, ConfigFile, ConfigSection, HardwareType } from '../types/config';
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
  let fileNodes = updatedNodes.filter((n) => {
    const d = n.data as Record<string, unknown>;
    return d.configFile === filename && (n.type === 'subComponent' || n.type === 'feature');
  });
  let fileGroups = updatedNodes.filter((n) => {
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

  // ── 0. Line-shift reconciliation: a MOVED section is the SAME section ──
  // Node identity carries the parse-time line_number, and any text edit
  // above a section shifts every section below it (deleting a section,
  // adding a line inside a macro, even the text view's export+re-parse of a
  // graph-side delete). Matching on exact line identity alone reads those
  // cards as "section gone": step 1 deletes group nodes whole (ALL their
  // children look missing) and step 3 re-adds every shifted section as an
  // individual card — the expanded mainboard silently ungroups itself.
  // Same law as removeSection's stale-line fallback: exact identity first,
  // then re-attribute still-unmatched refs of surviving headers to the
  // remaining instances in document order. Only refs whose header has no
  // instance left are deletions.
  const freeInstances = new Map<string, ConfigSection[]>();
  for (const s of cf.sections) {
    const list = freeInstances.get(s.full_header);
    if (list) list.push(s);
    else freeInstances.set(s.full_header, [s]);
  }
  type SectionRefSite = {
    nodeId: string;
    childIndex?: number;
    header: string;
    line?: number;
    matched?: ConfigSection;
  };
  const refSites: SectionRefSite[] = [];
  for (const n of fileNodes) {
    const d = n.data as Record<string, unknown>;
    refSites.push({ nodeId: n.id, header: d.sectionHeader as string, line: d.sectionLineNumber as number | undefined });
  }
  for (const n of fileGroups) {
    const children = (n.data as Record<string, unknown>).children as
      | Array<{ sectionHeader: string; sectionLineNumber?: number; configFile?: string }>
      | undefined;
    if (!children) continue;
    children.forEach((c, i) => {
      if ((c.configFile || filename) !== filename) return; // other files' entries are untouched here
      refSites.push({ nodeId: n.id, childIndex: i, header: c.sectionHeader, line: c.sectionLineNumber });
    });
  }
  // Pass A: exact line identity claims its instance first, so a shifted card
  // can never steal the section a still-exact card already owns.
  const unmatchedSites: SectionRefSite[] = [];
  for (const site of refSites) {
    const list = freeInstances.get(site.header);
    const idx = list && site.line != null && site.line !== 0
      ? list.findIndex((s) => s.line_number === site.line)
      : -1;
    if (list && idx >= 0) site.matched = list.splice(idx, 1)[0];
    else unmatchedSites.push(site);
  }
  // Pass B: shifted or dangling (line 0/absent) refs take the remaining
  // instances in document order — the same FIFO rule removeSection applies
  // when its line number is stale.
  unmatchedSites.sort((a, b) => (a.line ?? 0) - (b.line ?? 0));
  for (const site of unmatchedSites) {
    const list = freeInstances.get(site.header);
    if (list && list.length > 0) site.matched = list.shift();
  }
  // Write the new line numbers back so steps 1-3 see consistent identity
  // (a line 0/absent ref also resolves here instead of being killed as
  // dangling by step 1's set comparison).
  const renumbered = new Map<string, { nodeLine?: number; children: Map<number, number> }>();
  for (const site of refSites) {
    if (!site.matched || site.line === site.matched.line_number) continue;
    let up = renumbered.get(site.nodeId);
    if (!up) {
      up = { children: new Map() };
      renumbered.set(site.nodeId, up);
    }
    if (site.childIndex == null) up.nodeLine = site.matched.line_number;
    else up.children.set(site.childIndex, site.matched.line_number);
  }
  if (renumbered.size > 0) {
    changed = true;
    updatedNodes = updatedNodes.map((un) => {
      const up = renumbered.get(un.id);
      if (!up) return un;
      const d = un.data as Record<string, unknown>;
      if (up.nodeLine != null) {
        const prev = un.data as { section?: ConfigSection } & Record<string, unknown>;
        return {
          ...un,
          data: {
            ...un.data,
            sectionLineNumber: up.nodeLine,
            ...(prev.section ? { section: { ...prev.section, line_number: up.nodeLine } } : {}),
          },
        } as AppNode;
      }
      const children = (d.children as Array<{ sectionLineNumber?: number }> | undefined) ?? [];
      return {
        ...un,
        data: { ...un.data, children: children.map((c, i) => (up.children.has(i) ? { ...c, sectionLineNumber: up.children.get(i) } : c)) },
      } as AppNode;
    });
    // Step 1 must see the RENUMBERED cards — the stale object references it
    // captured above would still report the old identities.
    fileNodes = updatedNodes.filter((n) => {
      const d = n.data as Record<string, unknown>;
      return d.configFile === filename && (n.type === 'subComponent' || n.type === 'feature');
    });
    fileGroups = updatedNodes.filter((n) => {
      const d = n.data as Record<string, unknown>;
      return d.configFile === filename && n.type === 'group';
    });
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
  // SBC-never-wins law: graphBuilder flags isPrimary only for an UNNAMED
  // [mcu], so a named primary in printer.cfg has no flag — fall to the
  // first NON-SBC candidate, never to array position 0 (the SBC).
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

    // Remove configuration edges no longer backed by an include directive
    const existingIncomingEdges = get().edges.filter(
      (e) =>
        (e.data as Record<string, unknown>)?.edgeType === 'configuration' &&
        e.target === thisHwNode.id,
    );
    for (const edge of existingIncomingEdges) {
      const srcNode = get().nodes.find((n) => n.id === edge.source);
      if (!srcNode) continue;
      const srcFile = (srcNode.data as Record<string, unknown>).configFile as string || '';
      const srcBasename = srcFile.replace(/^.*[\\/]/, '');
      const stillIncluded = includes.some((inc) => {
        const incBasename = inc.replace(/^.*[\\/]/, '');
        return incBasename === srcBasename || inc === srcFile;
      });
      if (!stillIncluded) {
        set((s) => ({ edges: s.edges.filter((e2) => e2.id !== edge.id) }));
      }
    }

    // Add configuration edges for newly-added include directives.
    // The include belongs to THIS hardware node's file, but the edge that
    // represents it must connect the two hardware nodes of the involved
    // files — resolved by filename, never by assuming thisHwNode is the
    // primary. When the include lives in printer.cfg (owned by the SBC
    // node), the edge must still land on the PRIMARY node so a redraw
    // doesn't spawn a duplicate phantom edge to the SBC.
    for (const inc of includes) {
      const incBasename = inc.replace(/^.*[\\/]/, '');
      const includedHwNode = get().nodes.find((n) => {
        if (n.type !== 'hardware') return false;
        const nodeFile = (n.data as Record<string, unknown>).configFile as string || '';
        const nodeBasename = nodeFile.replace(/^.*[\\/]/, '');
        return nodeBasename === incBasename || nodeFile === inc;
      });
      if (!includedHwNode || includedHwNode.id === thisHwNode.id) continue;
      // Resolve the include target: the primary (printer.cfg) node if one of
      // the pair is primary, otherwise thisHwNode (the file declaring it).
      const includedData = includedHwNode.data as Record<string, unknown>;
      const thisData = thisHwNode.data as Record<string, unknown>;
      const includedFile = includedData.configFile as string || '';
      const thisFile = thisData.configFile as string || '';
      const includedIsPrimary = Boolean(includedData.isPrimary) || includedFile === 'printer.cfg';
      const thisIsPrimary = Boolean(thisData.isPrimary) || thisFile === 'printer.cfg';
      const edgeSource = thisIsPrimary && !includedIsPrimary ? includedHwNode.id : thisHwNode.id;
      const edgeTarget = thisIsPrimary && !includedIsPrimary ? thisHwNode.id : includedHwNode.id;
      const edgeExists = get().edges.some((e) => isPairEdge(e, edgeSource, edgeTarget));
      if (!edgeExists) {
        const hwType = (includedHwNode.data as Record<string, unknown>).hardwareType as HardwareType;
        get().addConfigurationEdge(edgeSource, edgeTarget, hwType);
      }
    }

    // 5. Update isNotIncluded on all communication edges based on current graph state
    const sbcNode = get().nodes.find(
      (n) => n.type === 'hardware' && (n.data as Record<string, unknown>).hardwareType === 'sbc',
    );
    // SBC-shadowing fix: printer.cfg hosts BOTH the primary mainboard
    // [mcu] and the SBC host_mcu, and graphBuilder inserts the SBC
    // FIRST — the old find(configFile === 'printer.cfg') identity
    // lookup lost that tie to the SBC, so the include-edge check below
    // (edges step 4 correctly attaches to the PRIMARY node) could
    // never match, and genuinely included off-file boards were
    // mis-flagged isNotIncluded=true for the whole editing session.
    // Same filter-then-prefer-isPrimary idiom as step 4 above.
    const printerCfgHwNodes = get().nodes.filter((n) => {
      if (n.type !== 'hardware') return false;
      const nodeFile = (n.data as Record<string, unknown>).configFile as string || '';
      return nodeFile.replace(/^.*[\\/]/, '') === 'printer.cfg';
    });
    const printerHwNode =
      printerCfgHwNodes.find((n) => Boolean((n.data as Record<string, unknown>).isPrimary))
      ?? printerCfgHwNodes.find((n) => (n.data as Record<string, unknown>).hardwareType !== 'sbc')
      ?? printerCfgHwNodes[0];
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
        } else if (printerHwNode) {
          isNotIncluded = !get().edges.some(
            (e) =>
              (e.data as Record<string, unknown>)?.edgeType === 'configuration' &&
              e.source === hwNode.id &&
              e.target === printerHwNode.id,
          );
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
