/**
 * Pure node-clone logic for graphStore.duplicateNode (CX-07).
 *
 * Split out of stores/graphStore.ts so the store action stays a thin
 * orchestrator (history, node ids, set() wiring, edges). This module never
 * imports a zustand store — that would create a stores↔utils import cycle —
 * so all config access flows through CloneConfigDeps: a one-shot snapshot of
 * `configFiles`/`schemas` plus the bound `getSection`/`addSection` actions,
 * exactly as duplicateNode captured them. The snapshot semantics matter:
 * uniqueness scans read the snapshot (sections added mid-batch do NOT join
 * them — headers added in a batch are instead tracked via the shared
 * allHeaders set), while `getSection`/`addSection` run live against the
 * config store. Behaviour here is byte-identical to the pre-split action.
 */

import type { AppNode } from '../types/graph';
import type { ConfigFile, ConfigSection, SectionSchema } from '../types/config';
import { updateAllSectionPins } from './pinUtils';
import { buildUniqueSectionDraft } from './sectionNaming';
import { isDynamicSubComponentType } from '../constants/sectionGroups';

/** Config-store seam (snapshot + bound actions); no store import. */
export interface CloneConfigDeps {
  /** Snapshot taken once at duplicate time (see module docblock). */
  configFiles: Record<string, ConfigFile>;
  schemas: Record<string, SectionSchema>;
  /** Live lookups/additions — same behaviour as the bound configStore actions. */
  getSection: (filename: string, fullHeader: string, lineNumber?: number) => ConfigSection | undefined;
  addSection: (filename: string, section: ConfigSection) => void;
}

export interface SectionRename {
  newSectionType: string;
  newName: string;
  newHeader: string;
}

/** One entry of a group node's data.children (fields consumed here). */
export interface GroupChildRef {
  sectionType: string;
  label: string;
  sectionHeader: string;
  sectionLineNumber?: number;
  configFile?: string;
  [key: string]: unknown;
}

/** Set of every section full_header across all config files (snapshot). */
export function buildAllSectionHeaders(configFiles: Record<string, ConfigFile>): Set<string> {
  const allHeaders = new Set<string>();
  for (const cfx of Object.values(configFiles)) {
    for (const s of cfx.sections) allHeaders.add(s.full_header);
  }
  return allHeaders;
}

/**
 * Generate a unique section name for a duplicated section:
 * dynamic sub-component types (steppers/extruders) go through
 * buildUniqueSectionDraft over every snapshot section; everything else
 * increments a `_2`/`_3`… counter until free. The shared allHeaders set is
 * updated on success so multiple children in one group batch don't collide.
 */
export function incrementSectionName(
  originalSection: Pick<ConfigSection, 'section_type' | 'section_name' | 'full_header'>,
  allHeaders: Set<string>,
  configFiles: Record<string, ConfigFile>,
): SectionRename {
  if (isDynamicSubComponentType(originalSection.section_type)) {
    const allSections = Object.values(configFiles).flatMap((configFile) => configFile.sections);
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
}

/** The ConfigSection payload handed to configStore.addSection for a rename. */
function clonedSectionPayload(originalSection: ConfigSection, rename: SectionRename): ConfigSection {
  return {
    ...originalSection,
    section_type: rename.newSectionType,
    section_name: rename.newName,
    full_header: rename.newHeader,
    line_number: 0,
    params: originalSection.params.map((p) => ({ ...p })),
  };
}

export interface HardwareClonePlan {
  newFilename: string;
  newMcuName: string;
  /** Payload for configStore.updateConfigFile(newFilename, newFile). */
  newFile: ConfigFile;
  /** Fields merged into the clone node's data. */
  cloneDataUpdates: { configFile: string; mcuName: string; label: string; isPrimary: boolean };
}

/**
 * Plan the hardware branch of a duplicate: unique MCU name + unique config
 * filename, sections copied from the source (renaming the mcu, dropping
 * [include] and [printer], cloning params) with pin prefixes rewritten to
 * the NEW mcu. Returns null when there is no source file to clone from —
 * the caller then falls through to the plain offset clone.
 */
export function planHardwareClone(
  nodeData: Record<string, unknown>,
  deps: Pick<CloneConfigDeps, 'configFiles' | 'schemas'>,
): HardwareClonePlan | null {
  const srcConfigFile = nodeData.configFile as string | undefined;
  const srcLabel = (nodeData.label as string) || '';
  const srcMcuName = (nodeData.mcuName as string) || '';

  if (!srcConfigFile) return null;
  const srcCf = deps.configFiles[srcConfigFile];
  if (!srcCf) return null;

  // Generate a unique MCU name
  const allMcuNames = new Set<string>();
  for (const cfx of Object.values(deps.configFiles)) {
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
  const existingFiles = new Set(Object.keys(deps.configFiles));
  const baseFilename = newMcuName.toLowerCase().replace(/\s+/g, '_');
  let newFilename = `${baseFilename}.cfg`;
  let fileCounter = 2;
  while (existingFiles.has(newFilename)) {
    newFilename = `${baseFilename}_${fileCounter}.cfg`;
    fileCounter++;
  }

  // Copy sections from source config, renaming MCU section. Drop
  // [include] (a clone shouldn't re-include the source's children) and
  // [printer] (unique to the primary board — duplicating it into a
  // non-primary file is invalid).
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
  const finalSections = updateAllSectionPins(newSections, srcMcuName, newMcuName, deps.schemas);

  return {
    newFilename,
    newMcuName,
    newFile: {
      filename: newFilename,
      sections: finalSections,
      includes: [],
      header_comments: [...srcCf.header_comments],
    },
    cloneDataUpdates: {
      configFile: newFilename,
      mcuName: newMcuName,
      label: newMcuName,
      isPrimary: false,
    },
  };
}

/**
 * Sub-component/feature branch: duplicate the config section and return the
 * cloneData field updates, or null when there is nothing to duplicate (the
 * caller falls through to the plain offset clone untouched).
 */
export function cloneSectionNodeData(
  nodeData: Record<string, unknown>,
  deps: CloneConfigDeps,
): Record<string, unknown> | null {
  const configFile = nodeData.configFile as string | undefined;
  const sectionHeader = nodeData.sectionHeader as string | undefined;
  const sectionLineNumber = nodeData.sectionLineNumber as number | undefined;
  if (!configFile || !sectionHeader) return null;
  const originalSection = deps.getSection(configFile, sectionHeader, sectionLineNumber);
  if (!originalSection) return null;

  const allHeaders = buildAllSectionHeaders(deps.configFiles);
  const rename = incrementSectionName(originalSection, allHeaders, deps.configFiles);
  deps.addSection(configFile, clonedSectionPayload(originalSection, rename));

  return {
    sectionType: rename.newSectionType,
    sectionHeader: rename.newHeader,
    sectionLineNumber: 0,
    label: rename.newName ? `${nodeData.label || originalSection.section_type}: ${rename.newName}` : rename.newHeader,
  };
}

/**
 * Group branch: duplicate every child's section (one shared allHeaders set,
 * so siblings in the batch don't collide) and return the children cloneData
 * update, or undefined when the node carries no children list. Children
 * whose section cannot be resolved are carried over unchanged.
 */
export function cloneGroupChildrenData(
  nodeData: Record<string, unknown>,
  deps: CloneConfigDeps,
): Record<string, unknown> | undefined {
  const children = nodeData.children as GroupChildRef[] | undefined;
  if (!children) return undefined;

  const allHeaders = buildAllSectionHeaders(deps.configFiles);
  const newChildren = children.map((child) => {
    const childFile = child.configFile || (nodeData.configFile as string);
    const originalSection = deps.getSection(childFile, child.sectionHeader, child.sectionLineNumber);
    if (!originalSection) return child;
    const rename = incrementSectionName(originalSection, allHeaders, deps.configFiles);
    deps.addSection(childFile, clonedSectionPayload(originalSection, rename));
    return {
      ...child,
      sectionType: rename.newSectionType,
      sectionHeader: rename.newHeader,
      sectionLineNumber: 0,
      label: rename.newName ? `${child.sectionType}: ${rename.newName}` : rename.newHeader,
    };
  });
  return { children: newChildren };
}

/** Generic duplicate: +40/+40 offset, never selected. */
export function buildClonedNode(node: AppNode, newId: string, data: Record<string, unknown>): AppNode {
  return {
    ...node,
    id: newId,
    position: { x: node.position.x + 40, y: node.position.y + 40 },
    data,
    selected: false,
  } as AppNode;
}

/**
 * Child node re-parented under a cloned hardware board: keeps its relative
 * position, retargets configFile to the clone's new file and (for
 * sub-components, features and groups) points parentHardwareId at the clone.
 */
export function buildHardwareChildClone(
  child: AppNode,
  newChildId: string,
  newParentId: string,
  newConfigFile: string,
): AppNode {
  const childData = { ...child.data } as Record<string, unknown>;
  childData.configFile = newConfigFile;
  if (child.type === 'subComponent' || child.type === 'feature') {
    childData.parentHardwareId = newParentId;
  } else if (child.type === 'group') {
    childData.parentHardwareId = newParentId;
  }
  return {
    ...child,
    id: newChildId,
    parentId: newParentId,
    position: { ...child.position },
    data: childData,
    selected: false,
  } as AppNode;
}
