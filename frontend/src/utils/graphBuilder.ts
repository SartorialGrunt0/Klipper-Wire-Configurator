/**
 * Builds React Flow graph nodes and edges from parsed Klipper ConfigFiles.
 *
 * Two entry points:
 * - buildGraphFromConfig(): legacy single-file builder (creates one mainboard per file)
 * - buildProjectGraph(): project-aware builder that takes ALL config files,
 *   detects MCUs across files, resolves includes, and builds a unified graph.
 */

import type { ConfigFile, ConfigSection, ConfigParam, SectionSchema, ValidationResult } from '../types/config';
import type { HardwareType, CommunicationType } from '../types/config';
import { buildReachableIncludes, resolveIncludeKey } from './configReachability';
import { getBoardTypeMarker } from './boardTypeMarker';
import { filterValidationMap } from './validationVisibility';
import { useValidationSettingsStore } from '../stores/validationSettingsStore';
import {
  FEATURE_TYPES,
  GROUP_DISPLAY_NAMES,
  SUB_COMPONENT_TYPES,
  getComponentGroup,
  isDynamicSubComponentType,
} from '../constants/sectionGroups';

const TWO_ITEM_FEATURE_GROUPS = new Set(['bed_leveling', 'homing', 'resonance']);

interface GroupChildData {
  sectionType: string;
  label: string;
  sectionHeader: string;
  sectionLineNumber: number;
  isFeature: boolean;
  params: ConfigParam[];
  configFile: string;
}

interface GraphStore {
  addHardwareNode: (type: HardwareType, label: string, configFile: string, position?: { x: number; y: number }, mcuName?: string) => string;
  addSubComponentNode: (parentId: string, sectionType: string, label: string, sectionHeader: string, configFile?: string, sectionLineNumber?: number) => string;
  addFeatureNode: (parentId: string, sectionType: string, label: string, sectionHeader: string, configFile?: string, sectionLineNumber?: number) => string;
  addGroupNode: (parentId: string, componentGroup: string, label: string, children: GroupChildData[], isFeature: boolean, configFile?: string) => string;
  addConfigurationEdge: (sourceId: string, targetId: string, hwType: HardwareType, sourceHandle?: string, targetHandle?: string) => string;
  addCommunicationEdge: (sourceId: string, targetId: string, commType: CommunicationType, sourceHandle?: string, targetHandle?: string, isNotIncluded?: boolean) => string;
  updateNodeData: (id: string, data: Record<string, unknown>) => void;
  toggleHardwareCollapse: (id: string) => void;
  autoArrange: (recordHistory?: boolean) => void;
}

/** Info about a discovered MCU across the project */
interface McuInfo {
  /** The MCU name (empty string for unnamed/primary [mcu]) */
  name: string;
  /** Hardware type inferred from name */
  hwType: HardwareType;
  /** Which config file the [mcu] section lives in */
  sourceFile: string;
  /** The graph node ID once created */
  nodeId: string;
  /** Communication type detected from serial/canbus params */
  commType: CommunicationType;
  /** Whether this MCU section was fully commented out */
  isSuppressed: boolean;
}

/**
 * Classify an MCU name into a hardware type.
 */
function classifyMcuName(name: string): HardwareType {
  if (!name) return 'mainboard';
  const lower = name.toLowerCase();
  if (lower.includes('host') || lower.includes('rpi') || lower.includes('cb1') || lower.includes('linux')) return 'sbc';
  if (lower.includes('ebb') || lower.includes('toolhead') || lower.includes('th')) return 'toolhead';
  return 'expander';
}

/**
 * Detect the communication type from MCU section parameters.
 */
function detectCommType(section: ConfigSection): CommunicationType {
  for (const param of section.params) {
    if (param.is_commented_out) continue;
    if (param.key === 'canbus_uuid' || param.key === 'canbus_interface') return 'canbus';
    if (param.key === 'serial') {
      const val = param.value;
      if (val.includes('/dev/serial/by-id/usb-')) return 'usb';
      if (val.match(/\/dev\/tty(S|AMA|ACM|USB)/)) return 'uart';
      if (val.includes('/tmp/klipper_host_mcu')) return 'usb'; // SBC host MCU, virtual
    }
  }
  return 'usb'; // default
}

/**
 * Check if a section is fully commented out (suppressed).
 * The backend parser marks these with a _commented_section param.
 */
function isSectionSuppressed(section: ConfigSection): boolean {
  if (section.is_commented_out) return true;
  const realParams = section.params.filter((p) => p.key !== '_comment_');
  return realParams.length > 0 && realParams.every((p) => p.is_commented_out);
}

/**
 * Check if a section explicitly declares its parent MCU via sensor_mcu or mcu parameter.
 * Pin prefixes (e.g. "EBBCan:gpio18") indicate which MCU's GPIO pins are used but do NOT
 * determine ownership — the section belongs to the config file it's defined in.
 * Returns the MCU name if found, or empty string for primary MCU / no match.
 */
function detectMcuReference(section: ConfigSection, mcuNames: string[]): string {
  for (const param of section.params) {
    if (param.is_commented_out) continue;

    // Only explicit MCU ownership params determine parent assignment
    if ((param.key === 'sensor_mcu' || param.key === 'mcu') && param.value) {
      const refMcu = mcuNames.find((n) => n && param.value.trim() === n);
      if (refMcu) return refMcu;
    }
  }
  return '';
}

/**
 * Determine the main config file from a set of files.
 * Priority: printer.cfg > file with most [include] directives > file with unnamed [mcu] > first file.
 */
/** Strip any leading path components and return just the basename. */
function basename(filename: string): string {
  return filename.replace(/^.*[\\/]/, '');
}

function findMainFile(configs: Record<string, ConfigFile>): string {
  const filenames = Object.keys(configs);
  // 1. printer.cfg always wins (match by basename in case browser adds a path prefix)
  const printerKey = filenames.find((fn) => basename(fn) === 'printer.cfg');
  if (printerKey) return printerKey;
  // 2. File with the most includes (it's the root)
  let maxIncludes = -1;
  let maxFile = filenames[0];
  for (const [fn, cf] of Object.entries(configs)) {
    if (cf.includes.length > maxIncludes) {
      maxIncludes = cf.includes.length;
      maxFile = fn;
    }
  }
  if (maxIncludes > 0) return maxFile;
  // 3. File with unnamed [mcu] section
  for (const [fn, cf] of Object.entries(configs)) {
    if (cf.sections.some((s) => s.section_type === 'mcu' && !s.section_name)) {
      return fn;
    }
  }
  return filenames[0];
}

/**
 * Build a unified graph from multiple config files (a Klipper project).
 *
 * This is the primary builder for multi-file imports. It:
 * 1. Discovers all MCU definitions across ALL files
 * 2. Always creates an SBC node (host)
 * 3. Creates one hardware node per MCU (not per file)
 * 4. Assigns each config file to its "owner" hardware node
 * 5. Creates include-based edges between hardware nodes
 * 6. Creates sub-component/feature nodes, assigning each to the correct
 *    hardware via pin prefix / sensor_mcu detection
 * 7. Marks suppressed (commented-out) sections
 * 8. Starts all hardware nodes collapsed
 */
export function buildProjectGraph(
  configs: Record<string, ConfigFile>,
  graphStore: GraphStore,
  schemas: Record<string, SectionSchema>,
  validations?: Record<string, ValidationResult>,
): void {
  const filenames = Object.keys(configs);
  if (filenames.length === 0) return;

  // Filter out files that have no recognized Klipper sections (e.g. moonraker, crowsnest)
  const recognizedConfigs: Record<string, ConfigFile> = {};
  for (const [fn, cfg] of Object.entries(configs)) {
    const hasRecognized = cfg.sections.some((s) =>
      s.section_type === 'mcu'
      || s.section_type === 'include'
      || FEATURE_TYPES.has(s.section_type)
      || SUB_COMPONENT_TYPES.has(s.section_type)
      || isDynamicSubComponentType(s.section_type)
    );
    if (hasRecognized) {
      recognizedConfigs[fn] = cfg;
    }
  }
  // Replace configs with filtered set; use original if nothing passed the filter
  const activeConfigs = Object.keys(recognizedConfigs).length > 0 ? recognizedConfigs : configs;
  const activeFilenames = Object.keys(activeConfigs);

  // Build a set of section headers that have validation errors.
  // Settings > Validation: hidden severities must not seed the initial
  // error flags (the App.tsx status effect keeps this consistent when the
  // settings change afterwards).
  const sectionsWithErrors = new Set<string>();
  const visibleValidations = validations
    ? filterValidationMap(validations, useValidationSettingsStore.getState())
    : undefined;
  if (visibleValidations) {
    for (const v of Object.values(visibleValidations)) {
      for (const err of v.errors) {
        if (err.severity === 'error' && err.section) {
          sectionsWithErrors.add(err.section);
        }
      }
    }
  }

  const mainFile = findMainFile(activeConfigs);

  // Pre-compute included files set (files reachable from the main config via
  // active includes TRANSITIVELY — Klipper resolves [include] recursively, so
  // the flat main-file set under-reported and #78 disabled transitively-
  // included boards). Helper shared with the sync/memo consumers (#78).
  // Globs stay literal — documented conservative limit (rev-2 F14).
  // BASENAMES only, so path-prefixed filenames (webkitdirectory uploads) match.
  const includedBasenames = buildReachableIncludes(activeConfigs, mainFile);
  /** Returns true if the given filename is reachable from the main config. */
  const isIncluded = (filename: string): boolean => includedBasenames.has(basename(filename));

  // ── Phase 1: Discover all MCU sections across all files ──────────
  const mcuInfos: McuInfo[] = [];
  const mcuByName = new Map<string, McuInfo>(); // MCU name → info

  for (const [filename, config] of Object.entries(activeConfigs)) {
    for (const sec of config.sections) {
      if (sec.section_type !== 'mcu') continue;
      const name = sec.section_name || '';
      // Skip duplicates (same MCU defined in multiple files)
      if (mcuByName.has(name)) continue;
      const hwType = getBoardTypeMarker(sec.header_comments) || classifyMcuName(name);
      const commType = detectCommType(sec);
      const suppressed = isSectionSuppressed(sec);
      const info: McuInfo = {
        name,
        hwType,
        sourceFile: filename,
        nodeId: '', // filled in Phase 2
        commType,
        isSuppressed: suppressed,
      };
      mcuInfos.push(info);
      mcuByName.set(name, info);
    }
  }

  // If no MCU sections found at all, create a default mainboard for the main file
  if (mcuInfos.length === 0) {
    mcuInfos.push({
      name: '',
      hwType: 'mainboard',
      sourceFile: mainFile,
      nodeId: '',
      commType: 'usb',
      isSuppressed: false,
    });
    mcuByName.set('', mcuInfos[0]);
  }

  // Always ensure an SBC node exists
  const hasSbc = mcuInfos.some((m) => m.hwType === 'sbc');
  if (!hasSbc) {
    // Check if there's a host_mcu section that was classified as SBC
    const hostMcu = mcuByName.get('host_mcu');
    if (!hostMcu) {
      // Create a virtual SBC entry — it's always present as the Klipper host
      mcuInfos.push({
        name: 'host_mcu',
        hwType: 'sbc',
        sourceFile: mainFile,
        nodeId: '',
        commType: 'usb',
        isSuppressed: false,
      });
      mcuByName.set('host_mcu', mcuInfos[mcuInfos.length - 1]);
    }
  }

  // ── Phase 2: Create hardware nodes ───────────────────────────────
  // Place hardware nodes in a row with enough spacing to avoid overlap
  const HW_SPACING = 480; // wider than CONTAINER_WIDTH (400) + gap

  // Place SBC node to the left
  const sbcInfos = mcuInfos.filter((m) => m.hwType === 'sbc');
  const nonSbcInfos = mcuInfos.filter((m) => m.hwType !== 'sbc');

  for (let i = 0; i < sbcInfos.length; i++) {
    const mcu = sbcInfos[i];
    // Only label as the MCU name when [mcu host_mcu] with serial: /tmp/klipper_host_mcu is present
    const sbcMcuSection = activeConfigs[mcu.sourceFile]?.sections.find(
      (s) => s.section_type === 'mcu' && s.section_name === mcu.name,
    );
    const isActiveHostMcu = !!sbcMcuSection?.params.some(
      (p) => !p.is_commented_out && p.key === 'serial' && p.value.trim() === '/tmp/klipper_host_mcu',
    );
    const label = isActiveHostMcu ? mcu.name : 'SBC';
    const configFile = mcu.sourceFile;
    const x = 50 + i * HW_SPACING;
    mcu.nodeId = graphStore.addHardwareNode(mcu.hwType, label, configFile, { x, y: 100 }, mcu.name);
    // Mark as suppressed if the source file isn't reachable from printer.cfg
    if (!isIncluded(mcu.sourceFile) || mcu.isSuppressed) {
      graphStore.updateNodeData(mcu.nodeId, { isSuppressed: true });
    }
    // If this SBC has a real [mcu] section in its config, mark MCU-enabled
    if (sbcMcuSection) {
      graphStore.updateNodeData(mcu.nodeId, { isMcu: true });
    }
  }

  for (let i = 0; i < nonSbcInfos.length; i++) {
    const mcu = nonSbcInfos[i];
    const label = mcu.name || 'Mainboard';
    const configFile = mcu.sourceFile;
    const x = (sbcInfos.length > 0 ? 50 + sbcInfos.length * HW_SPACING : 50) + i * HW_SPACING;
    mcu.nodeId = graphStore.addHardwareNode(mcu.hwType, label, configFile, { x, y: 100 }, mcu.name);
    if (mcu.hwType === 'mainboard' && !mcu.name) {
      graphStore.updateNodeData(mcu.nodeId, { isPrimary: true });
    }
    // Mark as suppressed if the source file isn't reachable from printer.cfg
    if (!isIncluded(mcu.sourceFile) || mcu.isSuppressed) {
      graphStore.updateNodeData(mcu.nodeId, { isSuppressed: true });
    }
  }

  // ── Phase 3: Map files to owner hardware & create include edges ──
  const fileOwner = new Map<string, string>(); // filename → hardware nodeId

  // Primary MCU is the unnamed [mcu] or the first non-SBC by KLIPPER DECLARE
  // ORDER — include DFS from the root file. Klipper expands [include] IN
  // PLACE (configfile.py _parse_config buffers lines up to each include and
  // parses them as a unit), so a file's own sections written AFTER an include
  // parse after the include's contents; a file-granular DFS matches its linear
  // order exactly when includes trail the file's sections (the common
  // layout). An include placed above a file's remaining named MCU can
  // diverge — star is UI identity only, worst case benign. Object.entries
  // order is file-LISTING order (alphabetical on a host load), which let an
  // alphabetically-early include steal the star from the root board (#66 D2
  // tie-break: "first-declared named MCU").
  const declaredOrder = (() => {
    const order: string[] = [];
    const seen = new Set<string>();
    const keys = Object.keys(activeConfigs);
    const visit = (fileKey: string) => {
      if (seen.has(fileKey)) return;
      seen.add(fileKey);
      order.push(fileKey);
      for (const inc of activeConfigs[fileKey]?.includes ?? []) {
        const hit = resolveIncludeKey(keys, inc);
        if (hit) visit(hit);
      }
    };
    visit(mainFile);
    for (const k of keys) visit(k); // never-referenced files trail in listing order
    return order;
  })();
  const firstDeclaredNonSbc = declaredOrder
    .flatMap((f) => mcuInfos.filter((m) => m.sourceFile === f))
    .find((m) => m.hwType !== 'sbc');
  const primaryMcu = mcuByName.get('') || firstDeclaredNonSbc || nonSbcInfos[0] || mcuInfos[0];
  // #66: the star marks the node this resolution ALREADY picks — the flag
  // catches up to the de facto truth for named-only projects (idempotent with
  // the unnamed rule in the loop above; an SBC never wins, so an SBC-only
  // project keeps its flagless degenerate floor).
  if (primaryMcu.hwType !== 'sbc') {
    graphStore.updateNodeData(primaryMcu.nodeId, { isPrimary: true });
  }
  const sbcMcu = sbcInfos[0];

  // ── Nearest-MCU-ancestor resolution (#A3) ──────────────────────────
  // Reverse include graph over ALL files (every holderFile's ACTIVE [include]
  // patterns, resolved by exact key or basename). The old passes iterated only
  // printer.cfg's DIRECT includes / only files that DECLARE an MCU, so a board
  // hanging under an MCU-less middle file (printer.cfg → extras.cfg →
  // board.cfg) got neither a mirror edge nor the right file owner.
  const parentsOf = new Map<string, string[]>();
  for (const holderFile of activeFilenames) {
    for (const inc of activeConfigs[holderFile]?.includes ?? []) {
      // C-88: shared rule — exact key or basename equality (the old inline
      // endsWith('/base') clauses are a subset of basename equality).
      const matchedFile = resolveIncludeKey(activeFilenames, inc);
      if (!matchedFile || matchedFile === holderFile) continue;
      const list = parentsOf.get(matchedFile);
      if (list) list.push(holderFile);
      else parentsOf.set(matchedFile, [holderFile]);
    }
  }
  const mcusByFile = new Map<string, McuInfo[]>();
  for (const mcu of mcuInfos) {
    const list = mcusByFile.get(mcu.sourceFile);
    if (list) list.push(mcu);
    else mcusByFile.set(mcu.sourceFile, [mcu]);
  }
  /**
   * Node of the nearest ancestor file (BFS over reverse includes, cycle-safe)
   * that declares an MCU. The primary file is the chain ROOT: reaching it
   * resolves to the primary MCU node even when its [mcu] lives elsewhere
   * (named-mainboard projects, #66). Undefined = no chain reaches an MCU.
   */
  const nearestMcuHolderNode = (fromFile: string): string | undefined => {
    const visited = new Set<string>([fromFile]);
    const queue: string[] = [...(parentsOf.get(fromFile) ?? [])];
    while (queue.length > 0) {
      const file = queue.shift() as string;
      if (visited.has(file)) continue;
      visited.add(file);
      const candidates = mcusByFile.get(file);
      if (candidates && candidates.length > 0) {
        // Same holder resolution as the old mirror: filter-then-prefer-isPrimary.
        const holder =
          candidates.find((m) => m === primaryMcu) ??
          candidates.find((m) => m.hwType !== 'sbc') ??
          primaryMcu; // SBC-never-wins (#R2B): an SBC-only non-main file
        // falls to the primary, never to its own SBC candidate.
        return holder.nodeId;
      }
      if (file === mainFile) return primaryMcu.nodeId;
      queue.push(...(parentsOf.get(file) ?? []));
    }
    return undefined;
  };

  // First pass: files with MCU sections own themselves
  for (const mcu of mcuInfos) {
    if (mcu.hwType !== 'sbc' && !fileOwner.has(mcu.sourceFile)) {
      fileOwner.set(mcu.sourceFile, mcu.nodeId);
    }
  }

  // Second pass (#A3): every remaining file attaches to the NEAREST ancestor
  // file that declares an MCU — the same rule the mirror below uses — and to
  // the primary MCU node (not SBC) when no include chain reaches one.
  for (const fn of activeFilenames) {
    if (!fileOwner.has(fn)) {
      fileOwner.set(fn, nearestMcuHolderNode(fn) ?? primaryMcu.nodeId);
    }
  }

  // Create communication edges from SBC to each non-SBC hardware
  // Only show comm edges for MCUs that have actual config data imported
  if (sbcMcu) {
    for (const mcu of nonSbcInfos) {
      if (mcu.nodeId !== sbcMcu.nodeId) {
        // Only add comm edge if this MCU's source file was actually imported
        const hasConfigData = !!activeConfigs[mcu.sourceFile];
        if (hasConfigData) {
          // Mark as broken/not-included if the file isn't in printer.cfg's include chain
          // SBC is to the left of MCUs in initial layout → right / left
          // #91: no flag at build time — sync step 5 decides it via
          // isCommEdgeIncluded, which runs on every rebuild. The old static
          // !isIncluded(sourceFile) was a third predicate sync overwrote anyway.
          graphStore.addCommunicationEdge(sbcMcu.nodeId, mcu.nodeId, mcu.commType, 'right', 'left', undefined);
        }
      }
    }
  }

  const allMcuNames = mcuInfos.map((m) => m.name);

  // Create configuration edges mirroring the ACTIVE [include] directives of
  // the WHOLE project (#78 rev-2 F01 + review #A3): every file with an MCU
  // (reachable through MCU-less files or not) attaches to its NEAREST-ANCESTOR
  // file that declares an MCU — scanning only MCU-declaring holders left
  // chains like printer.cfg → extras.cfg(no MCU) → board.cfg with NO edge at
  // boot, so the node-level BFS missed the board and its comm line rendered
  // disabled. Direction is ALWAYS `included → holder` (plan law 4, mirrors
  // onConnect); primary-ness only picks WHICH node of the holder file carries
  // the edge, resolved by filter-then-prefer-isPrimary: the holder file may
  // host BOTH the primary mainboard and the SBC (graphBuilder inserts the SBC
  // first — never let it win the edge).
  {
    const mirroredPairs = new Set<string>();
    for (const includedMcu of mcuInfos) {
      if (includedMcu.hwType === 'sbc') continue;
      // One mirror per included FILE: its first non-SBC MCU (the old holder
      // loop resolved the same node when several MCUs share one file).
      const fileMcus = mcusByFile.get(includedMcu.sourceFile) ?? [];
      if (fileMcus.find((m) => m.hwType !== 'sbc') !== includedMcu) continue;
      const holderNodeId = nearestMcuHolderNode(includedMcu.sourceFile);
      if (!holderNodeId || holderNodeId === includedMcu.nodeId) continue;
      const pairKey = [includedMcu.nodeId, holderNodeId].sort().join('>');
      if (mirroredPairs.has(pairKey)) continue;
      mirroredPairs.add(pairKey);
      // Secondary MCUs sit right of their holder in the initial layout → left / right
      graphStore.addConfigurationEdge(includedMcu.nodeId, holderNodeId, includedMcu.hwType, 'left', 'right');
    }
  }

  // ── Phase 4: Create sub-component/feature nodes for all sections ─
  // Collect sections by parent+componentGroup for grouping
  const groupedSections: Map<string, Array<{
    sec: ConfigSection;
    sType: string;
    label: string;
    parentId: string;
    isFeature: boolean;
    componentGroup: string;
    isSuppressed: boolean;
    filename: string;
  }>> = new Map();

  for (const [filename, config] of Object.entries(activeConfigs)) {
    for (const sec of config.sections) {
      // MCU sections already created hardware nodes in Phase 2;
      // also create a sub-component node so they appear in the sidebar
      if (sec.section_type === 'mcu') {
        const mcuName = sec.section_name || '';
        const mcuInfo = mcuByName.get(mcuName);
        if (mcuInfo) {
          const displayName = schemas['mcu']?.display_name || 'MCU';
          const label = mcuName ? `${displayName}: ${mcuName}` : displayName;
          const suppressed = isSectionSuppressed(sec);
          const gKey = `${mcuInfo.nodeId}::mcu::sub`;
          if (!groupedSections.has(gKey)) groupedSections.set(gKey, []);
          groupedSections.get(gKey)!.push({
            sec, sType: 'mcu', label, parentId: mcuInfo.nodeId, isFeature: false,
            componentGroup: 'mcu', isSuppressed: suppressed, filename,
          });
        }
        continue;
      }

      const sType = sec.section_type;
      const suppressed = isSectionSuppressed(sec);

      // Include directives affect file relationships only; they should not create graph cards.
      if (sType === 'include') {
        continue;
      }

      // Build descriptive label: "Display Name: section_name"
      const displayName = schemas[sType]?.display_name || sType;
      const label = sec.section_name
        ? `${displayName}: ${sec.section_name}`
        : displayName;

      // Determine parent: check pin/sensor_mcu references to named MCUs first
      const referencedMcu = detectMcuReference(sec, allMcuNames);
      let parentId: string;
      if (referencedMcu) {
        const mcuInfo = mcuByName.get(referencedMcu);
        // If it references a SBC MCU (host_mcu), assign to the SBC node
        if (mcuInfo && mcuInfo.hwType === 'sbc') {
          parentId = mcuInfo.nodeId;
        } else if (mcuInfo) {
          parentId = mcuInfo.nodeId;
        } else {
          parentId = fileOwner.get(filename) || primaryMcu.nodeId;
        }
      } else {
        // No explicit MCU reference: use the file's owner (primary MCU for main file)
        parentId = fileOwner.get(filename) || primaryMcu.nodeId;
      }

      const isFeature = FEATURE_TYPES.has(sType);
      const componentGroup = getComponentGroup(sType, isFeature);

      // Group key: parent + group type + feature/sub distinction
      const groupKey = `${parentId}::${componentGroup}::${isFeature ? 'feat' : 'sub'}`;

      if (!groupedSections.has(groupKey)) {
        groupedSections.set(groupKey, []);
      }
      groupedSections.get(groupKey)!.push({
        sec, sType, label, parentId, isFeature, componentGroup, isSuppressed: suppressed, filename,
      });
    }
  }

  // Create nodes: groups of 3+ become collapsible groups, smaller sets stay individual
  for (const [, items] of groupedSections) {
    const first = items[0];
    const groupThreshold = first.isFeature && TWO_ITEM_FEATURE_GROUPS.has(first.componentGroup) ? 2 : 3;
    if (items.length >= groupThreshold) {
      // Create a group node with children collapsed inside
      const groupLabel = GROUP_DISPLAY_NAMES[first.componentGroup] || first.componentGroup;
      const childData = items.map((item) => ({
        sectionType: item.sType,
        label: item.label,
        sectionHeader: item.sec.full_header,
        sectionLineNumber: item.sec.line_number,
        isFeature: item.isFeature,
        isSuppressed: item.isSuppressed,
        params: item.sec.params.filter((p) => !p.is_commented_out),
        configFile: item.filename,
      }));
      const hasGroupErrors = items.some((item) => sectionsWithErrors.has(item.sec.full_header));
      const groupId = graphStore.addGroupNode(
        first.parentId,
        first.componentGroup,
        groupLabel,
        childData,
        first.isFeature,
        first.filename,
      );
      if (hasGroupErrors) {
        graphStore.updateNodeData(groupId, { hasErrors: true });
      }
    } else {
      // Create individual nodes
      for (const item of items) {
        let nodeId: string;
        if (item.isFeature) {
          nodeId = graphStore.addFeatureNode(item.parentId, item.sType, item.label, item.sec.full_header, item.filename, item.sec.line_number);
        } else if (SUB_COMPONENT_TYPES.has(item.sType) || isDynamicSubComponentType(item.sType)) {
          nodeId = graphStore.addSubComponentNode(item.parentId, item.sType, item.label, item.sec.full_header, item.filename, item.sec.line_number);
        } else {
          nodeId = graphStore.addSubComponentNode(item.parentId, item.sType, item.label, item.sec.full_header, item.filename, item.sec.line_number);
        }
        // Mark suppressed sections
        if (item.isSuppressed) {
          graphStore.updateNodeData(nodeId, { isSuppressed: true });
        }
        // Mark sections with validation errors
        if (sectionsWithErrors.has(item.sec.full_header)) {
          graphStore.updateNodeData(nodeId, { hasErrors: true });
        }
      }
    }
  }

  // ── Phase 5: Collapse all hardware nodes by default ──────────────
  for (const mcu of mcuInfos) {
    if (mcu.nodeId) {
      graphStore.toggleHardwareCollapse(mcu.nodeId);
    }
  }

  // ── Phase 6: Auto-arrange into radial layout ─────────────────────
  // #79: non-recording — boot build must not arm undo.
  graphStore.autoArrange(false);
}

/**
 * Legacy single-file builder. Creates one mainboard per file.
 * Use buildProjectGraph() for multi-file imports.
 */
export function buildGraphFromConfig(
  config: ConfigFile,
  graphStore: GraphStore,
  schemas: Record<string, SectionSchema>,
): void {
  buildProjectGraph({ [config.filename]: config }, graphStore, schemas);
}
