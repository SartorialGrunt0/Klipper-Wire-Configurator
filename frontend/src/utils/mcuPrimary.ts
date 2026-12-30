import type { ConfigFile, ConfigSection, SectionSchema } from '../types/config';
import { updateAllSectionPins, updateSectionPins } from './pinUtils';

/**
 * Pure helpers for the MCU rename / primary promotion flow.
 *
 * The SettingsPanel orchestrates these against the stores; the file/name/pin
 * math lives here so it's unit-testable and identical across every caller
 * (MCU rename dialog, primary toggle, demote-with-name flow).
 */

/**
 * The Set-as-Primary button's presentation (#66 follow-up, Cliff 2026-12-28):
 * the label NEVER changes and carries no star — the PRIMARY chip already says
 * it, twice. The primary card's copy is only greyed/disabled: the old
 * demote-only click renamed printer.cfg away with no promote counterpart,
 * leaving a project with NO printer.cfg, which Klipper cannot load.
 */
export function primaryButtonState(isPrimary: boolean): { label: string; disabled: boolean } {
  return { label: 'Set as Primary', disabled: isPrimary };
}

/** Demoted primary's config file name: "Main Board" → "main_board.cfg". */
export function demotedConfigFilename(mcuName: string): string {
  return `${mcuName.toLowerCase().replace(/\s+/g, '_')}.cfg`;
}

/** Section header for an MCU: "mcu" (primary/unnamed) or "mcu <name>". */
export function mcuHeaderFor(mcuName: string): string {
  return mcuName ? `mcu ${mcuName}` : 'mcu';
}

/**
 * Rename an MCU section ([mcu old] → [mcu new]) and rewrite pin prefixes on
 * every section in the list (updateAllSectionPins handles the stepper/extruder
 * etc. pin params). Returns a new sections array; inputs are untouched.
 */
export function renameMcuSections(
  sections: ConfigSection[],
  oldMcuName: string,
  newMcuName: string,
  schemas?: Record<string, SectionSchema>,
): ConfigSection[] {
  const oldHeader = mcuHeaderFor(oldMcuName);
  const newHeader = mcuHeaderFor(newMcuName);
  const renamed = sections.map((sec) => {
    if (sec.full_header === oldHeader) {
      return { ...sec, section_name: newMcuName, full_header: newHeader };
    }
    return sec;
  });
  return updateAllSectionPins(renamed, oldMcuName, newMcuName, schemas);
}

/**
 * Swap the [mcu] headers of a same-file promote (#95) without touching any
 * file name: sections under [mcu promotedMcuName] take the bare [mcu] and
 * the bare [mcu] (the old primary) becomes [mcu demotedMcuName], keeping a
 * valid [mcu] in the main file. Pin prefixes follow: the demoted MCU's bare
 * pins are prefixed FIRST, then the promoted MCU's prefix is stripped — the
 * reverse order would re-prefix the promoted MCU's freshly-stripped pins.
 *
 * The header match is against the INPUT headers (atomic — no intermediate
 * two-[mcu] state) and the swap is idempotent: with the promoted header
 * absent the swap has already been applied and the list is returned
 * unchanged. Returns a new array; inputs are untouched.
 */
export function swapMcuHeadersInPlace(
  sections: ConfigSection[],
  promotedMcuName: string,
  demotedMcuName: string,
  schemas?: Record<string, SectionSchema>,
): ConfigSection[] {
  if (!promotedMcuName || !demotedMcuName) return sections;
  const promotedHeader = mcuHeaderFor(promotedMcuName);
  if (!sections.some((s) => s.full_header === promotedHeader)) return sections;

  const swapped = sections.map((sec) => {
    if (sec.full_header === promotedHeader) {
      return { ...sec, section_name: '', full_header: 'mcu' };
    }
    if (sec.full_header === 'mcu') {
      return { ...sec, section_name: demotedMcuName, full_header: mcuHeaderFor(demotedMcuName) };
    }
    return sec;
  });

  let next = swapped;
  if (sections.some((s) => s.full_header === 'mcu')) {
    next = updateAllSectionPins(next, '', demotedMcuName, schemas);
  }
  return updateAllSectionPins(next, promotedMcuName, '', schemas);
}

/**
 * Apply a same-file headerSwap plan (#95) to the config store: swap the two
 * [mcu] headers inside ONE file via swapMcuHeadersInPlace and write the file
 * back through updateConfigFile. No-ops when the plan carries no headerSwap,
 * the file is gone, or the swap is already applied (helper returns identity).
 * The sibling of applyRenames — same-file promotes have empty renames, so
 * this is the call that makes them do anything.
 */
export function applyHeaderSwap(
  plan: PrimarySwapPlan,
  configFiles: Record<string, ConfigFile>,
  updateConfigFile: (filename: string, cf: ConfigFile) => void,
  schemas?: Record<string, SectionSchema>,
): void {
  const hs = plan.headerSwap;
  if (!hs) return;
  const cf = configFiles[hs.file];
  if (!cf) return;
  const next = swapMcuHeadersInPlace(cf.sections, hs.promotedMcuName, hs.demotedMcuName, schemas);
  if (next === cf.sections) return;
  updateConfigFile(hs.file, { ...cf, sections: next });
}

/**
 * Apply an MCU rename across a target file plus any child config files that
 * may reference the MCU's pins. Returns a NEW configFiles record (only the
 * affected files replaced); inputs are untouched.
 */
export function applyMcuRenameToFiles(
  configFiles: Record<string, ConfigFile>,
  targetFile: string,
  childFiles: string[],
  oldMcuName: string,
  newMcuName: string,
  schemas?: Record<string, SectionSchema>,
): Record<string, ConfigFile> {
  const filesToUpdate = new Set([targetFile, ...childFiles]);
  const next: Record<string, ConfigFile> = {};
  for (const filename of Object.keys(configFiles)) {
    next[filename] = configFiles[filename];
  }
  for (const filename of filesToUpdate) {
    const cf = configFiles[filename];
    if (!cf) continue;
    next[filename] = { ...cf, sections: renameMcuSections(cf.sections, oldMcuName, newMcuName, schemas) };
  }
  return next;
}

/**
 * Strip every `mcuName:` pin reference across the WHOLE project
 * (Cliff dogfood bug 2026-12-29): promoting an MCU to primary replaces
 * [mcu name] with a bare [mcu], so the NAME disappears from the project —
 * any prefixed reference left in ANOTHER file (the demoted file's
 * stepper/extruder pin maps, e.g. step_pin: EBBCan:gpio18 in the old
 * printer.cfg) dangles and Klipper refuses to load. The token is
 * unambiguous, so the sweep may and must cover every file; pin params
 * only, commented pins never participate, modifiers preserved
 * (pinUtils law). Unchanged files keep object identity so callers can
 * write + revalidate only the diff. Ordering law (same as
 * swapMcuHeadersInPlace): run AFTER the demote side has prefixed the
 * old primary's bare pins — stripping first would let the prefix pass
 * re-qualify the freshly-stripped pins with the demoted name.
 */
export function stripMcuPrefixProjectWide(
  configFiles: Record<string, ConfigFile>,
  mcuName: string,
  schemas?: Record<string, SectionSchema>,
): Record<string, ConfigFile> {
  if (!mcuName) return configFiles;
  const next: Record<string, ConfigFile> = {};
  for (const [filename, cf] of Object.entries(configFiles)) {
    let changed = false;
    const sections = cf.sections.map((sec) => {
      const updated = updateSectionPins(sec, mcuName, '', schemas);
      if (updated.params.every((p, i) => p === sec.params[i])) return sec;
      changed = true;
      return updated;
    });
    next[filename] = changed ? { ...cf, sections } : cf;
  }
  return next;
}

export interface FileRename {
  from: string;
  to: string;
}

export interface NodeFileUpdate {
  nodeId: string;
  configFile: string;
}

/** Repoint every child inside a group node whose configFile === from → to. */
export interface GroupChildRename {
  nodeId: string;
  from: string;
  to: string;
}

/**
 * In-place [mcu] header swap for the SAME-FILE promote (#95): when the old
 * primary and the promoted MCU's sections live in one file, no file rename
 * may happen (renaming printer.cfg away leaves a project with NO
 * printer.cfg, which Klipper cannot load — the valid-[mcu]-in-the-main-file
 * law). Instead the promoted MCU's sections take the bare [mcu] header and
 * the demoted primary's become [mcu demotedMcuName], inside the same file.
 */
export interface McuHeaderSwap {
  file: string;
  promotedMcuName: string;
  demotedMcuName: string;
}

export interface PrimarySwapPlan {
  renames: FileRename[];
  nodeUpdates: NodeFileUpdate[];
  groupChildRenames: GroupChildRename[];
  /** Present ONLY for a same-file swap — the renames array is then empty. */
  headerSwap?: McuHeaderSwap;
}

export interface PlanNode {
  id: string;
  parentId?: string | null;
  type?: string;
  data?: unknown;
}

/**
 * Compute the file renames + node configFile updates needed to make a new
 * primary MCU: the old primary's printer.cfg → {oldMcuName}.cfg, the new
 * primary's file → printer.cfg, and every affected node (hardware + its
 * children) repointed. Group nodes also carry a children array whose entries
 * each record their own configFile — those are repointed via
 * groupChildRenames so sidebar section resolution never hits a stale
 * filename. Pure — returns a plan for the caller to apply via store actions.
 *
 * Same-file exception (#95): when the old primary and the promoted MCU live
 * in the SAME file, no rename may fire — renaming printer.cfg to
 * {oldName}.cfg while nothing takes the name leaves a project with NO
 * printer.cfg. The plan then carries an empty renames list plus a
 * headerSwap for swapMcuHeadersInPlace to apply in place. Renames are for
 * cross-file swaps only.
 */
export function planPrimarySwap(opts: {
  oldPrimaryId: string | null;
  oldMcuName: string;
  newPrimaryId: string;
  newConfigFile: string;
  nodes: PlanNode[];
}): PrimarySwapPlan {
  const renames: FileRename[] = [];

  const fileOf = (n: PlanNode | undefined): string | undefined =>
    (n?.data as { configFile?: string } | undefined)?.configFile;
  const mcuNameOf = (n: PlanNode | undefined): string =>
    (n?.data as { mcuName?: string } | undefined)?.mcuName ?? '';

  // Same-file promote (#95): both endpoints share one file → swap the [mcu]
  // headers in place instead of renaming anything. The old primary's file is
  // its node's configFile (printer.cfg by convention when unknown).
  const isSwap = !!(opts.oldPrimaryId && opts.oldMcuName);
  const oldPrimaryNode = opts.oldPrimaryId
    ? opts.nodes.find((n) => n.id === opts.oldPrimaryId)
    : undefined;
  if (isSwap && opts.newConfigFile && opts.newConfigFile === (fileOf(oldPrimaryNode) ?? 'printer.cfg')) {
    return {
      renames: [],
      nodeUpdates: [],
      groupChildRenames: [],
      headerSwap: {
        file: opts.newConfigFile,
        promotedMcuName: mcuNameOf(opts.nodes.find((n) => n.id === opts.newPrimaryId)),
        demotedMcuName: opts.oldMcuName,
      },
    };
  }

  // Old primary: printer.cfg → {oldMcuName}.cfg
  if (opts.oldPrimaryId && opts.oldMcuName) {
    renames.push({ from: 'printer.cfg', to: demotedConfigFilename(opts.oldMcuName) });
  }

  // New primary: {newConfigFile} → printer.cfg
  if (opts.newConfigFile && opts.newConfigFile !== 'printer.cfg') {
    renames.push({ from: opts.newConfigFile, to: 'printer.cfg' });
  }

  // Repoint every node whose configFile matches a renamed file (top-level
  // hardware + sub-component/feature/group nodes). Group nodes also carry a
  // children array whose entries each record their own configFile — those are
  // repointed via groupChildRenames so sidebar section resolution never hits
  // a stale filename.
  const nodeUpdates: NodeFileUpdate[] = [];
  const groupChildRenames: GroupChildRename[] = [];
  for (const r of renames) {
    for (const n of opts.nodes) {
      if (fileOf(n) === r.from) {
        nodeUpdates.push({ nodeId: n.id, configFile: r.to });
      }
      if (n.type === 'group') {
        const children = (n.data as { children?: Array<{ configFile?: string }> } | undefined)?.children;
        if (!Array.isArray(children)) continue;
        if (children.some((c) => c.configFile === r.from)) {
          groupChildRenames.push({ nodeId: n.id, from: r.from, to: r.to });
        }
      }
    }
  }

  return { renames, nodeUpdates, groupChildRenames };
}

/** Apply a plan's file renames via a renameConfigFile-style callback. */
export function applyRenames(
  plan: PrimarySwapPlan,
  renameConfigFile: (from: string, to: string) => void,
): void {
  for (const r of plan.renames) renameConfigFile(r.from, r.to);
}

/**
 * Apply a plan's node configFile updates via an updateNodeData-style
 * callback (top-level hardware + sub-component/feature/group nodes).
 */
export function applyNodeUpdates(
  plan: PrimarySwapPlan,
  updateNodeData: (nodeId: string, data: { configFile: string }) => void,
): void {
  for (const u of plan.nodeUpdates) updateNodeData(u.nodeId, { configFile: u.configFile });
}

/**
 * Apply a plan's group-child repoints: for each group node listed, rewrite
 * every child entry whose configFile matches the renamed source file.
 */
export function applyGroupChildRenames(
  plan: PrimarySwapPlan,
  nodes: PlanNode[],
  updateNodeData: (nodeId: string, data: { children: unknown }) => void,
): void {
  for (const g of plan.groupChildRenames) {
    const groupNode = nodes.find((n) => n.id === g.nodeId);
    if (!groupNode) continue;
    const children = (groupNode.data as { children?: Array<{ configFile?: string; [k: string]: unknown }> } | undefined)?.children;
    if (!Array.isArray(children)) continue;
    const updated = children.map((c) =>
      c.configFile === g.from ? { ...c, configFile: g.to } : c,
    );
    updateNodeData(g.nodeId, { children: updated });
  }
}
