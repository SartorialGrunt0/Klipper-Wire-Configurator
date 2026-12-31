import { create } from 'zustand';
import type { ConfigFile, ConfigSection, ConfigParam, ValidationResult, SectionSchema } from '../types/config';
import { useValidationSettingsStore } from './validationSettingsStore';
import { useChangeSetStore } from './changeSetStore';
import { sectionMatchesAnyLine as matchesSectionIdentity } from '../utils/graphSectionIdentity';
import {
  appendSectionBlock,
  materializeFileText,
  removeSectionFromText,
  replaceSectionInText,
  sectionHeaderOccurrences,
  sectionTextBlock,
} from '../utils/addMaterialize';

/** Master validation switch (Settings menu). Read lazily so toggling takes
 *  effect immediately without store subscriptions; the validationSettings
 *  store only imports this module dynamically, so no load-time cycle. */
function isValidationEnabled(): boolean {
  return useValidationSettingsStore.getState().enabled;
}

/** Debounced revalidation timer — shared across all mutation methods. */
let _revalidateTimer: ReturnType<typeof setTimeout> | null = null;

// matchesSectionIdentity is the shared any-line rule (graphSectionIdentity),
// imported aliased — L7 dedupe, do not restate the predicate here.

async function _revalidateFile(
  filename: string,
  get: () => ConfigState,
  set: (partial: Partial<ConfigState> | ((s: ConfigState) => Partial<ConfigState>)) => void,
) {
  const cf = get().configFiles[filename];
  if (!cf) return;
  if (!isValidationEnabled()) return; // master switch off — skip the API call
  const api = await import('../services/api');
  try {
    const result = await api.validateConfig(cf);
    // Deadline check: the master toggle may have flipped OFF while the
    // request was in flight (setEnabled clears the maps); a late response
    // must not resurrect findings the user just hid.
    if (!isValidationEnabled()) return;
    set((state) => ({
      validation: { ...state.validation, [filename]: result },
      validationText: { ...state.validationText, [filename]: cf.raw_text ?? '' },
    }));
  } catch {
    // Validation API unavailable — skip silently
  }
}

async function _revalidateAll(get: () => ConfigState, set: (partial: Partial<ConfigState> | ((s: ConfigState) => Partial<ConfigState>)) => void) {
  const { configFiles } = get();
  const filenames = Object.keys(configFiles);
  if (filenames.length === 0) return;
  if (!isValidationEnabled()) return; // master switch off — skip the API call

  if (filenames.length === 1) {
    await _revalidateFile(filenames[0], get, set);
    return;
  }

  const api = await import('../services/api');
  try {
    const results = await api.validateProject(configFiles);
    if (!isValidationEnabled()) return; // master flipped OFF mid-flight — discard
    set((state) => ({
      validation: { ...state.validation, ...results },
      validationText: {
        ...state.validationText,
        ...Object.fromEntries(filenames.map((fn) => [fn, configFiles[fn]?.raw_text ?? ''])),
      },
    }));
  } catch {
    for (const filename of filenames) {
      await _revalidateFile(filename, get, set);
    }
  }
}

function scheduleRevalidation(get: () => ConfigState, set: (partial: Partial<ConfigState> | ((s: ConfigState) => Partial<ConfigState>)) => void) {
  if (_revalidateTimer) clearTimeout(_revalidateTimer);
  _revalidateTimer = setTimeout(() => _revalidateAll(get, set), 500);
}

/** Shared scaffold for the per-section param mutators: locate the file +
 *  section (exact header/line identity) and replace its params with the
 *  transform's result, marking the project dirty. Missing file → state
 *  unchanged (the caller's `s` is returned as-is). */
function mutateSectionParams(
  s: ConfigState,
  filename: string,
  fullHeader: string,
  lineNumber: number | undefined,
  transform: (params: ConfigParam[]) => ConfigParam[],
): Partial<ConfigState> | ConfigState {
  const cf = s.configFiles[filename];
  if (!cf) return s;
  return {
    isDirty: true,
    configFiles: {
      ...s.configFiles,
      [filename]: {
        ...cf,
        sections: cf.sections.map((sec) => {
          if (!matchesSectionIdentity(sec, fullHeader, lineNumber)) return sec;
          return {
            ...sec,
            params: transform(sec.params),
          };
        }),
      },
    },
  };
}

/* ── #74 part 2: the pending-TEXT-ops queue ──────────────────────────────
 *
 * The law: a section is never in a file's MODEL without also being in that
 * file's TEXT, and it lands in the text AT CLICK. Most of the time the store
 * can write the text half right there. Two states make a direct write a lie
 * in waiting:
 *   • the file's text has never been fetched (`raw_text` absent) — appending
 *     "just the section" would truncate the real file at save;
 *   • the text editor holds a buffer AHEAD of the model (inside the parse
 *     debounce, or an unparsable buffer) — writing into `raw_text` now gets
 *     CLOBBERED by that buffer's next parse.
 * In both cases the op is QUEUED per file and applied, IN ORDER, by
 * `flushPendingTextOps` the moment the text lands (setConfigFile /
 * updateConfigFile) or the save path exports the file. Ordering law: a queued
 * update whose section is not in the text yet applies AFTER the pending add
 * ahead of it lands.
 *
 * Delete is the one-way door: it PURGES pending adds/updates for its header
 * (a deleted section can never resurrect from a queue) and, when the text
 * isn't writable, queues its own removal.
 */
export type PendingTextOp =
  | { kind: 'add'; section: ConfigSection }
  | { kind: 'updateText'; header: string; text: string }
  | { kind: 'delete'; header: string };

function headerCount(sections: ConfigSection[], fullHeader: string): number {
  let n = 0;
  for (const s of sections) if (s.full_header === fullHeader) n += 1;
  return n;
}

/** True while the file's text must NOT be written directly: the editor holds
 *  a buffer ahead of the model, or that buffer currently fails to parse (so
 *  the model is the stale half and any write races it). */
/** The fields the queue/merge helpers actually read — the narrow contract
 *  withSectionTextOp needs, so callers never fabricate a full state. */
type TextOpState = Pick<ConfigState, 'configFiles' | 'pendingTextOps' | 'liveTexts' | 'textParseErrors'>;

function textBufferIsAhead(s: TextOpState, filename: string): boolean {
  if (s.textParseErrors[filename] != null) return true;
  const live = s.liveTexts[filename];
  if (live == null) return false;
  const norm = (t: string) => t.replace(/\r\n?/g, '\n').replace(/\s+$/, '');
  return norm(live) !== norm(s.configFiles[filename]?.raw_text ?? '');
}

/** Apply one op to a KNOWN text. Returns the new text, or null when the text
 *  needs nothing. The `add` landing law: a section is LANDED only when its
 *  header APPEARS in the text AND the text never carries MORE copies than the
 *  model has (duplicate headers are legal in Klipper, so presence alone
 *  cannot size a duplicate — a bare count check cannot size the parse
 *  replace: model-0/text-0 is NOT "landed", it is the queued add about to be
 *  murdered, see flushPendingTextOps' model repair). A `delete` for text that
 *  never carried the header and an `updateText` neither side carries also
 *  need nothing. */
function applyTextOpToText(text: string, op: PendingTextOp, sections: ConfigSection[]): string | null {
  if (op.kind === 'add') {
    const header = op.section.full_header;
    const occurrences = sectionHeaderOccurrences(text, header);
    if (occurrences > 0 && occurrences >= headerCount(sections, header)) return null;
    return materializeFileText(text, op.section);
  }
  if (op.kind === 'updateText') {
    if (sectionHeaderOccurrences(text, op.header) > 0) return replaceSectionInText(text, op.header, op.text);
    if (headerCount(sections, op.header) > 0) return appendSectionBlock(text, op.text.replace(/\s+$/, ''));
    return null;
  }
  return sectionHeaderOccurrences(text, op.header) > 0 ? removeSectionFromText(text, op.header) : null;
}

/** Merge a model change with its TEXT half: write the text directly when it
 *  is writable, otherwise queue the op behind anything already pending.
 *  `nextFile` MUST already carry the model change (the text law reads it). */
function withSectionTextOp(
  s: TextOpState,
  filename: string,
  nextFile: ConfigFile,
  op: PendingTextOp,
): Partial<ConfigState> {
  const prevOps = s.pendingTextOps[filename];
  const base = { configFiles: { ...s.configFiles, [filename]: nextFile } };
  if (nextFile.raw_text == null || textBufferIsAhead(s, filename) || (prevOps?.length ?? 0) > 0) {
    return { ...base, pendingTextOps: { ...s.pendingTextOps, [filename]: [...(prevOps ?? []), op] } };
  }
  const applied = applyTextOpToText(nextFile.raw_text, op, nextFile.sections);
  if (applied === null) return base;
  // The mirror tracks the model here (contract changeSetReview's path
  // already honours): we got here because textBufferIsAhead said the buffer
  // was NOT ahead — it equaled the old text — so leaving it behind would
  // silently turn a synced mirror into a LAGGING one. A lagging mirror reads
  // as "draft pending" to flushDraftsBeforeSave (#100), whose flush would
  // then parse the old buffer over this very edit — graph-side section ops
  // would roll back at the next save. Mirrorless files (editor never opened)
  // get no key: absence is unambiguous, a stale value is not.
  return {
    configFiles: { ...s.configFiles, [filename]: { ...nextFile, raw_text: applied } },
    ...(filename in s.liveTexts ? { liveTexts: { ...s.liveTexts, [filename]: applied } } : {}),
  };
}

/** Drop the queued ops for one header — the one-way door's purge. */
function purgeOpsForHeader(ops: PendingTextOp[] | undefined, fullHeader: string): PendingTextOp[] {
  if (!ops || ops.length === 0) return [];
  return ops.filter((op) => opHeader(op) !== fullHeader);
}

function opHeader(op: PendingTextOp): string {
  return op.kind === 'add' ? op.section.full_header : op.header;
}

interface ConfigState {
  /* ── Data ─────────────────────────────────────────── */
  configFiles: Record<string, ConfigFile>;
  activeFile: string;
  validation: Record<string, ValidationResult>;
  /** Per-file text snapshot the current validation result was computed
   *  against (the model's raw_text at revalidation time). The text editor
   *  compares this to the live textarea text: when the user has typed ahead,
   *  a finding's backend line_number is stale and the editor re-resolves the
   *  line locally instead of painting a dot on the wrong line. */
  validationText: Record<string, string>;
  schemas: Record<string, SectionSchema>;
  /**
   * Page-load startup state, driving the graph view's loading indicator.
   * 'loading' from first render until the startup read + graph build settle;
   * 'ready' when the graph was built; 'empty' when the host has no configs
   * (or the startup read failed and state was rolled back). Deliberately NOT
   * part of clearAll — the startup failure path calls clearAll and THEN
   * decides the phase itself.
   */
  startupPhase: 'loading' | 'ready' | 'empty';
  selectedSection: string | null; // full_header of selected section
  selectedSectionFile: string | null; // config file owning the selected section (duplicate-header safe)
  selectedSectionLine: number | null; // line number of the selected section (duplicate-header safe)
  originalTexts: Record<string, string>; // original exported text at import time
  /**
   * file → the text the TEXT EDITOR currently holds, kept fresh on every
   * keystroke. The post-hoc review's ledger diffs the frame against this, and
   * `configFiles[file].raw_text` cannot serve: it lags the textarea by the
   * parse debounce, so a marker would trail the typing. A file with no entry
   * (never opened in the text view) falls back to raw_text/originalTexts.
   */
  liveTexts: Record<string, string>;
  /**
   * file → section TEXT changes that could not be written into `raw_text`
   * yet (#74: never in the model without being in the text). Applied in order
   * by `flushPendingTextOps` when the file's text lands, or when the save path
   * exports the file. Empty arrays are never stored.
   */
  pendingTextOps: Record<string, PendingTextOp[]>;
  isDirty: boolean; // true when config has unsaved changes
  textParseErrors: Record<string, string>; // per-file parse failures in the text view (last-good model is held)
  /** One-shot "go to this line" request set by another surface (e.g. the
   *  save dialog's findings list). The text editor consumes it once the
   *  target file's text is in the textarea, then clears it. */
  pendingLineJump: { file: string; line: number } | null;

  /* ── Actions ──────────────────────────────────────── */
  setConfigFile: (filename: string, config: ConfigFile) => void;
  /** Replace a file's config AND mark the project dirty + schedule revalidation.
   *  Use this for user-driven mutations (graph edits, duplicate, panel saves).
   *  Use setConfigFile for load paths, which manage dirty state explicitly. */
  updateConfigFile: (filename: string, config: ConfigFile) => void;
  removeConfigFile: (filename: string) => void;
  setActiveFile: (filename: string) => void;
  /** Request a one-shot jump to a line in a file (the text editor consumes
   *  it when the target file's text is loaded into the textarea). */
  requestLineJump: (file: string, line: number) => void;
  /** Clear a pending line-jump request (called by the editor once consumed). */
  consumeLineJump: () => void;
  setValidation: (filename: string, result: ValidationResult) => void;
  setSchemas: (schemas: Record<string, SectionSchema>) => void;
  setStartupPhase: (phase: 'loading' | 'ready' | 'empty') => void;
  setSelectedSection: (header: string | null, configFile?: string | null, lineNumber?: number | null) => void;

  /* Section operations
   * Each of the three below carries its TEXT half (#74): it writes the file's
   * raw_text at call time, or queues the op when the text is not writable. */
  addSection: (filename: string, section: ConfigSection) => void;
  upsertSection: (
    filename: string,
    section: ConfigSection,
    previousFullHeader?: string,
    previousLineNumber?: number,
  ) => void;
  removeSection: (filename: string, fullHeader: string, lineNumber?: number) => void;
  updateSectionParam: (
    filename: string,
    fullHeader: string,
    key: string,
    value: string,
    lineNumber?: number,
  ) => void;
  addParam: (
    filename: string,
    fullHeader: string,
    param: ConfigParam,
    lineNumber?: number,
  ) => void;
  removeParam: (filename: string, fullHeader: string, key: string, lineNumber?: number) => void;
  toggleParamCommented: (
    filename: string,
    fullHeader: string,
    key: string,
    lineNumber?: number,
  ) => void;

  /* Bulk */
  clearAll: () => void;
  /** Test scaffolding (DC-13): no production caller — exercised by
   *  configStore.test.ts and layoutPersistence.test.ts only. */
  loadConfigs: (configs: Record<string, ConfigFile>) => void;

  /* Original text tracking */
  setOriginalText: (filename: string, text: string) => void;
  /** Publish the text editor's current buffer for a file (ledger input). */
  setLiveText: (filename: string, text: string) => void;
  removeOriginalTexts: (filenames: string[]) => void;

  /* File operations */
  renameConfigFile: (oldName: string, newName: string) => void;
  copyConfigFile: (sourceName: string, newName: string) => void;

  /* Include directives */
  addInclude: (filename: string, includePath: string) => void;
  removeInclude: (filename: string, includePath: string) => void;

  /* Dirty tracking */
  /** Apply a file's queued section-text ops (#74) in order onto its raw_text.
   *  A no-op while the text is unknown or an editor buffer is still ahead. */
  flushPendingTextOps: (filename: string) => void;
  /** Drop queued text ops — one file (a per-file save) or all (wholesale
   *  save / project switch). Call it AFTER flushing what goes to disk. */
  clearPendingTextOps: (filename?: string) => void;
  markDirty: () => void;
  markClean: () => void;
  /** Clear the dirty flag only when every file matches its on-disk text. */
  markCleanIfMatchesDisk: () => void;
  setTextParseError: (filename: string, message: string | null) => void;

  /* Helpers */
  getSection: (filename: string, fullHeader: string, lineNumber?: number) => ConfigSection | undefined;
  /** Test scaffolding (DC-13): no production caller — exercised by
   *  configStore.test.ts only. */
  getSectionErrors: (fullHeader: string) => string[];
  revalidateFile: (filename: string) => Promise<void>;
  /** Full-project revalidation (no-op while the master toggle is off). */
  revalidateAll: () => Promise<void>;
  /** Drop cached findings + snapshots (master toggle off). */
  clearValidationState: () => void;
}

export const useConfigStore = create<ConfigState>((set, get) => ({
  configFiles: {},
  activeFile: 'printer.cfg',
  validation: {},
  validationText: {},
  schemas: {},
  startupPhase: 'loading',
  selectedSection: null,
  selectedSectionFile: null,
  selectedSectionLine: null,
  originalTexts: {},
  liveTexts: {},
  pendingTextOps: {},
  isDirty: false,
  textParseErrors: {},
  pendingLineJump: null,

  setConfigFile: (filename, config) => {
    set((s) => ({
      configFiles: { ...s.configFiles, [filename]: config },
    }));
    get().flushPendingTextOps(filename);
  },

  updateConfigFile: (filename, config) => {
    set((s) => ({
      isDirty: true,
      configFiles: { ...s.configFiles, [filename]: config },
    }));
    get().flushPendingTextOps(filename);
    scheduleRevalidation(get, set);
  },

  removeConfigFile: (filename) => {
    set((s) => {
      if (!s.configFiles[filename]) return s;
      const nextConfigFiles = { ...s.configFiles };
      delete nextConfigFiles[filename];

      // Mirror edge-delete: removing a file comments out the
      // '[include <file>]' lines that pointed at it, in every remaining
      // file. Without this, node/file-tree deletes left an active
      // include pointing at a deleted file — a Klipper startup
      // hard-fail the user only learned about from a red
      // missing_include error after the fact. Commenting (not deleting)
      // matches removeInclude's idiom: the line survives disabled and
      // undo/re-add re-activates it in place. Match on basename:
      // includes are relative paths ('./sub/x.cfg'), the store keys by
      // name. Globs ('[include dir/*.cfg]') are left alone — deleting
      // one file they match is legal in Klipper.
      const baseOf = (p: string) => p.replace(/\\/g, '/').split('/').pop() || p;
      for (const [fn, cf] of Object.entries(nextConfigFiles)) {
        let touched = false;
        const sections = cf.sections.map((sec) => {
          if (
            sec.section_type === 'include' &&
            !sec.is_commented_out &&
            !baseOf(sec.section_name).includes('*') &&
            baseOf(sec.section_name) === filename
          ) {
            touched = true;
            return { ...sec, is_commented_out: true };
          }
          return sec;
        });
        if (!touched) continue;
        nextConfigFiles[fn] = {
          ...cf,
          sections,
          includes: cf.includes.filter((i) => baseOf(i) !== filename),
        };
      }

      const nextValidation = { ...s.validation };
      delete nextValidation[filename];

      const nextValidationText = { ...s.validationText };
      delete nextValidationText[filename];

      const nextTextParseErrors = { ...s.textParseErrors };
      delete nextTextParseErrors[filename];

      // The ledger's live text dies with the file: a removed file must not
      // keep feeding `liveTexts` a buffer the editor no longer holds.
      const nextLiveTexts = { ...s.liveTexts };
      delete nextLiveTexts[filename];

      // Neither may its queued text ops: they describe a file that is gone,
      // and a later file under the same name must not inherit them (#74).
      const nextPendingTextOps = { ...s.pendingTextOps };
      delete nextPendingTextOps[filename];

      const remainingFiles = Object.keys(nextConfigFiles);

      return {
        isDirty: true,
        configFiles: nextConfigFiles,
        validation: nextValidation,
        validationText: nextValidationText,
        textParseErrors: nextTextParseErrors,
        liveTexts: nextLiveTexts,
        pendingTextOps: nextPendingTextOps,
        activeFile: s.activeFile === filename ? remainingFiles[0] || 'printer.cfg' : s.activeFile,
        selectedSection: s.activeFile === filename || s.selectedSectionFile === filename ? null : s.selectedSection,
        selectedSectionFile: s.selectedSectionFile === filename ? null : s.selectedSectionFile,
        selectedSectionLine: s.selectedSectionFile === filename ? null : s.selectedSectionLine,
      };
    });
    // A review frame keyed by a deleted file is orphaned evidence: it would
    // render a phantom review whose Keep/Undo targets a file that is gone
    // (PR #36 review, B-3).
    useChangeSetStore.getState().removeReviewFrame(filename);
    // The include-comment pass above mutated OTHER files' section
    // models — their findings (and the include dots in the UI) must
    // re-derive, same debounced pass every other mutation schedules.
    scheduleRevalidation(get, set);
  },

  setActiveFile: (filename) => set({ activeFile: filename }),

  requestLineJump: (file, line) => set({ pendingLineJump: { file, line } }),

  consumeLineJump: () => set({ pendingLineJump: null }),

  setValidation: (filename, result) =>
    set((s) => {
      // Master validation switch off: the UI shows no findings, so don't
      // let load paths (import / revert / open-from-Host parse results)
      // reseed the map behind the toggle.
      if (!isValidationEnabled()) {
        if (Object.keys(s.validation).length === 0) return s;
        return { validation: {}, validationText: {} };
      }
      return {
        validation: { ...s.validation, [filename]: result },
        validationText: { ...s.validationText, [filename]: s.configFiles[filename]?.raw_text ?? '' },
      };
    }),

  setSchemas: (schemas) => set({ schemas }),

  setStartupPhase: (phase) => set({ startupPhase: phase }),

  setSelectedSection: (header, configFile, lineNumber) =>
    set({
      selectedSection: header,
      selectedSectionFile: configFile ?? null,
      selectedSectionLine: lineNumber ?? null,
    }),

  addSection: (filename, section) => {
    set((s) => {
      const cf = s.configFiles[filename];
      if (!cf) return s;
      return {
        isDirty: true,
        // #74: the section lands in the file's TEXT at click, or queues.
        ...withSectionTextOp(s, filename, { ...cf, sections: [...cf.sections, section] }, { kind: 'add', section }),
      };
    });
    scheduleRevalidation(get, set);
  },

  upsertSection: (filename, section, previousFullHeader, previousLineNumber) => {
    set((s) => {
      const cf = s.configFiles[filename];
      if (!cf) return s;
      const sections = [...cf.sections];
      const previousIndex = previousFullHeader
        ? sections.findIndex((candidate) => matchesSectionIdentity(candidate, previousFullHeader, previousLineNumber))
        : -1;
      const existingIndex = sections.findIndex((candidate) => matchesSectionIdentity(candidate, section.full_header, section.line_number));

      if (previousIndex !== -1) {
        sections[previousIndex] = section;
        if (existingIndex !== -1 && existingIndex !== previousIndex) {
          sections.splice(existingIndex, 1);
        }
      } else if (existingIndex !== -1) {
        sections[existingIndex] = section;
      } else {
        sections.push(section);
      }

      return {
        isDirty: true,
        // #74 text half: the section's own text replaces what the text holds
        // for that header (or materializes if the text never carried it).
        ...withSectionTextOp(s, filename, { ...cf, sections }, {
          kind: 'updateText',
          header: section.full_header,
          text: sectionTextBlock(section),
        }),
      };
    });
    scheduleRevalidation(get, set);
  },

  removeSection: (filename, fullHeader, lineNumber) => {
    set((s) => {
      const cf = s.configFiles[filename];
      if (!cf) return s;
      // Prefer exact (header, line) identity; fall back to header-only when
      // the line number is stale (node data captured before later edits) so a
      // delete never silently no-ops and vanishes from the diff.
      let removeIndex = cf.sections.findIndex((sec) => matchesSectionIdentity(sec, fullHeader, lineNumber));
      if (removeIndex === -1 && lineNumber != null && lineNumber !== 0) {
        removeIndex = cf.sections.findIndex((sec) => sec.full_header === fullHeader);
      }
      if (removeIndex === -1) return s;
      const sections = [...cf.sections];
      sections.splice(removeIndex, 1);
      // One-way door: pending adds/updates for this header die with the
      // section — a deleted section must never resurrect from the queue.
      const purged = purgeOpsForHeader(s.pendingTextOps[filename], fullHeader);
      const nextOps = { ...s.pendingTextOps };
      if (purged.length > 0) nextOps[filename] = purged;
      else delete nextOps[filename];
      return {
        isDirty: true,
        pendingTextOps: nextOps,
        ...withSectionTextOp(
          { configFiles: s.configFiles, pendingTextOps: nextOps, liveTexts: s.liveTexts, textParseErrors: s.textParseErrors },
          filename, { ...cf, sections }, { kind: 'delete', header: fullHeader },
        ),
      };
    });
    scheduleRevalidation(get, set);
  },

  updateSectionParam: (filename, fullHeader, key, value, lineNumber) => {
    set((s) => mutateSectionParams(s, filename, fullHeader, lineNumber, (params) =>
      params.map((p) => (p.key === key && !p.is_commented_out ? { ...p, value } : p)),
    ));
    scheduleRevalidation(get, set);
  },

  addParam: (filename, fullHeader, param, lineNumber) => {
    set((s) => mutateSectionParams(s, filename, fullHeader, lineNumber, (params) => [...params, param]));
    scheduleRevalidation(get, set);
  },

  removeParam: (filename, fullHeader, key, lineNumber) => {
    set((s) => mutateSectionParams(s, filename, fullHeader, lineNumber, (params) =>
      params.filter((p) => p.key !== key),
    ));
    scheduleRevalidation(get, set);
  },

  toggleParamCommented: (filename, fullHeader, key, lineNumber) => {
    set((s) => mutateSectionParams(s, filename, fullHeader, lineNumber, (params) =>
      params.map((p) => (p.key === key ? { ...p, is_commented_out: !p.is_commented_out } : p)),
    ));
    scheduleRevalidation(get, set);
  },

  clearAll: () =>
    set({
      configFiles: {},
      activeFile: 'printer.cfg',
      validation: {},
      validationText: {},
      selectedSection: null,
      selectedSectionFile: null,
      selectedSectionLine: null,
      originalTexts: {},
      liveTexts: {},
      pendingTextOps: {},
      isDirty: false,
      textParseErrors: {},
      pendingLineJump: null,
    }),

  loadConfigs: (configs) =>
    set({
      configFiles: configs,
      activeFile: Object.keys(configs)[0] || 'printer.cfg',
      isDirty: false,
      selectedSection: null,
      selectedSectionFile: null,
      selectedSectionLine: null,
      textParseErrors: {},
      pendingLineJump: null,
      liveTexts: {},
      pendingTextOps: {},
      // The whole-project maps must not survive a project switch: a file
      // present in the previous project but absent in this one would leave
      // stale findings that drive getSaveButtonClass (which iterates the
      // entire validation map) until revalidation lands.
      validation: {},
      validationText: {},
    }),

  setOriginalText: (filename, text) =>
    set((s) => ({
      originalTexts: { ...s.originalTexts, [filename]: text },
    })),

  setLiveText: (filename, text) =>
    set((s) => (s.liveTexts[filename] === text
      ? s
      : { liveTexts: { ...s.liveTexts, [filename]: text } })),

  removeOriginalTexts: (filenames) =>
    set((s) => {
      if (filenames.length === 0) return s;
      const next = { ...s.originalTexts };
      for (const fn of filenames) delete next[fn];
      return { originalTexts: next };
    }),

  renameConfigFile: (oldName, newName) => {
    set((s) => {
      if (!s.configFiles[oldName] || oldName === newName) return s;
      if (s.configFiles[newName]) return s; // target already exists
      const isDirty = true;
      const next = { ...s.configFiles };
      next[newName] = { ...next[oldName], filename: newName };
      delete next[oldName];
      const nextValidation = { ...s.validation };
      if (nextValidation[oldName]) {
        nextValidation[newName] = nextValidation[oldName];
        delete nextValidation[oldName];
      }
      const nextOriginals = { ...s.originalTexts };
      if (nextOriginals[oldName]) {
        nextOriginals[newName] = nextOriginals[oldName];
        delete nextOriginals[oldName];
      }
      const nextTextParseErrors = { ...s.textParseErrors };
      if (nextTextParseErrors[oldName]) {
        nextTextParseErrors[newName] = nextTextParseErrors[oldName];
        delete nextTextParseErrors[oldName];
      }
      const nextValidationText = { ...s.validationText };
      if (nextValidationText[oldName] != null) {
        nextValidationText[newName] = nextValidationText[oldName];
        delete nextValidationText[oldName];
      }
      const nextLiveTexts = { ...s.liveTexts };
      if (nextLiveTexts[oldName] != null) {
        nextLiveTexts[newName] = nextLiveTexts[oldName];
        delete nextLiveTexts[oldName];
      }
      // Queued text ops describe the file's CONTENT, so they travel with it.
      const nextPendingTextOps = { ...s.pendingTextOps };
      if (nextPendingTextOps[oldName]?.length) {
        nextPendingTextOps[newName] = nextPendingTextOps[oldName];
      }
      delete nextPendingTextOps[oldName];
      // Update include directives in other files that reference the old name
      for (const [fn, cf] of Object.entries(next)) {
        if (cf.includes.includes(oldName)) {
          next[fn] = { ...cf, includes: cf.includes.map((i) => i === oldName ? newName : i) };
        }
      }
      return {
        isDirty,
        configFiles: next,
        activeFile: s.activeFile === oldName ? newName : s.activeFile,
        validation: nextValidation,
        validationText: nextValidationText,
        originalTexts: nextOriginals,
        textParseErrors: nextTextParseErrors,
        liveTexts: nextLiveTexts,
        pendingTextOps: nextPendingTextOps,
        selectedSection: s.selectedSection,
        selectedSectionFile: s.selectedSectionFile === oldName ? newName : s.selectedSectionFile,
        selectedSectionLine: s.selectedSectionLine,
      };
    });
    // The review ledger keys its FRAMES by filename: a rename that leaves
    // the frame behind renders a phantom whole-file-deletion review under
    // the dead name, and Keep/Undo then writes into a file that no longer
    // exists (PR #36 review, B-3). The frame travels with the file — OUTSIDE
    // the reducer above, so no other store's subscribers fire mid-update
    // (round-2 N4), and only when the rename actually happened (a refused
    // overwrite rename leaves both maps untouched).
    const after = get();
    if (!after.configFiles[oldName] && after.configFiles[newName]) {
      useChangeSetStore.getState().migrateReviewFrameKey(oldName, newName);
    }
  },

  copyConfigFile: (sourceName, newName) =>
    set((s) => {
      const source = s.configFiles[sourceName];
      if (!source || s.configFiles[newName]) return s;
      const next: Partial<ConfigState> = {
        isDirty: true,
        configFiles: {
          ...s.configFiles,
          [newName]: {
            ...source,
            filename: newName,
            sections: source.sections.map((sec) => ({
              ...sec,
              params: sec.params.map((p) => ({ ...p })),
              header_comments: [...(sec.header_comments ?? [])],
              trailing_comments: sec.trailing_comments
                ? [...sec.trailing_comments]
                : undefined,
            })),
            includes: [...source.includes],
            header_comments: [...source.header_comments],
          },
        },
      };
      // #74: the clone carries the source's MODEL — including sections whose
      // TEXT half is still queued — and a clone of the source's raw_text, so
      // the copy's text lacks exactly what its model carries. The copy must
      // inherit its OWN copies of the source's queued adds or its text would
      // ship a lie; the source keeps its own ops for its own buffer.
      const sourceOps = s.pendingTextOps[sourceName];
      if (sourceOps?.length) {
        // EVERY op kind travels (#R2B1): the clone's text lacks exactly what
        // its model carries, and a dropped updateText/delete would make the
        // copy's text lie forever (the source self-heals at its own buffer).
        const carried = sourceOps.map((op) =>
          op.kind === 'add'
            ? { ...op, section: { ...op.section, params: op.section.params.map((p) => ({ ...p })) } }
            : { ...op },
        );
        next.pendingTextOps = { ...s.pendingTextOps, [newName]: carried };
      }
      return next;
    }),

  addInclude: (filename, includePath) =>
    set((s) => {
      const cf = s.configFiles[filename];
      if (!cf) return s;
      if (cf.includes.includes(includePath)) return s;
      const includeHeader = `include ${includePath}`;
      // Check if a commented-out include section already exists for this path
      const existingIdx = cf.sections.findIndex(
        (sec) => sec.section_type === 'include' && sec.section_name === includePath,
      );

      let updatedSections: ConfigSection[];
      if (existingIdx !== -1) {
        // Re-activate the commented-out include in-place — don't move it
        updatedSections = cf.sections.map((sec, i) =>
          i === existingIdx ? { ...sec, is_commented_out: false } : sec,
        );
      } else {
        // New include: insert at the very top so it appears before all other sections
        const newIncludeSection: ConfigSection = {
          section_type: 'include',
          section_name: includePath,
          full_header: includeHeader,
          line_number: 0,
          params: [],
          header_comments: [],
          trailing_comments: [],
          is_commented_out: false,
        };
        updatedSections = [newIncludeSection, ...cf.sections];
      }

      return {
        isDirty: true,
        configFiles: {
          ...s.configFiles,
          [filename]: {
            ...cf,
            includes: [...cf.includes, includePath],
            sections: updatedSections,
          },
        },
      };
    }),

  removeInclude: (filename, includePath) =>
    set((s) => {
      const cf = s.configFiles[filename];
      if (!cf) return s;
      // Comment out the include section instead of removing it
      const updatedSections = cf.sections.map((sec) => {
        if (sec.section_type === 'include' && sec.section_name === includePath) {
          return { ...sec, is_commented_out: true };
        }
        return sec;
      });
      return {
        isDirty: true,
        configFiles: {
          ...s.configFiles,
          [filename]: {
            ...cf,
            includes: cf.includes.filter((i) => i !== includePath),
            sections: updatedSections,
          },
        },
      };
    }),

  getSection: (filename, fullHeader, lineNumber) => {
    const cf = get().configFiles[filename];
    return cf?.sections.find((s) => matchesSectionIdentity(s, fullHeader, lineNumber));
  },

  /**
   * Apply a file's queued section-text ops (#74) to its raw_text, in order.
   *
   * Deliberately a no-op — the queue SURVIVES — while the text is still not
   * writable (`raw_text` absent, or an editor buffer ahead of the model),
   * because writing now would either truncate a file we never read or land
   * under a buffer that is about to overwrite it. No re-parse: every op is
   * applied to text whose MODEL half already happened, so the two halves agree
   * by construction; and no markClean — flushing is not a save, and claiming
   * one would tell the user their work is on disk when it is not.
   */
  flushPendingTextOps: (filename) =>
    set((s) => {
      const ops = s.pendingTextOps[filename];
      if (!ops || ops.length === 0) return s;
      const cf = s.configFiles[filename];
      if (!cf || cf.raw_text == null) return s;
      if (textBufferIsAhead(s, filename)) return s;

      const nextOps = { ...s.pendingTextOps };
      delete nextOps[filename];

      let text = cf.raw_text;
      // The model half, repaired if the text that landed was parsed from a
      // buffer that never carried a queued section (B1): the law is BOTH
      // halves or neither, so a parse-replace must not eat a queued add.
      let sections = cf.sections;
      let modelChanged = false;
      let changed = false;
      for (const op of ops) {
        const applied = applyTextOpToText(text, op, sections);
        if (applied === null) {
          if (op.kind === 'updateText') {
            // Defensive: nothing in the app should be able to queue an update
            // for a section neither side holds. Dropping it (loudly) keeps a
            // stale op from poisoning the file forever.
            console.warn(
              `configStore: dropped a pending text update for [${op.header}] in ${filename} — the section is in neither the text nor the model.`,
            );
          }
          continue;
        }
        text = applied;
        changed = true;
        if (op.kind === 'add' && headerCount(sections, op.section.full_header) === 0) {
          console.warn(
            `configStore: the text that landed for ${filename} was parsed without [${op.section.full_header}] — re-adding the queued section to the model so #74's both-halves law holds.`,
          );
          sections = [...sections, op.section];
          modelChanged = true;
        }
      }
      if (!changed) return { pendingTextOps: nextOps };
      // Mirror law (R2-F1, same as withSectionTextOp): the drain advanced
      // raw_text past the buffer the drain precondition saw (which equaled
      // it) — a mirror left on the pre-drain text now READS as a pending
      // draft, and the next save's flushDraftsBeforeSave would parse that
      // lagging buffer over the ops just drained. Co-write it. The editor
      // subscribes liveTexts, so the textarea follows.
      return {
        configFiles: {
          ...s.configFiles,
          [filename]: { ...cf, raw_text: text, ...(modelChanged ? { sections } : {}) },
        },
        pendingTextOps: nextOps,
        ...(filename in s.liveTexts ? { liveTexts: { ...s.liveTexts, [filename]: text } } : {}),
      };
    }),

  clearPendingTextOps: (filename) =>
    set((s) => {
      if (filename === undefined) {
        return Object.keys(s.pendingTextOps).length === 0 ? s : { pendingTextOps: {} };
      }
      if (!(filename in s.pendingTextOps)) return s;
      const nextOps = { ...s.pendingTextOps };
      delete nextOps[filename];
      return { pendingTextOps: nextOps };
    }),

  markDirty: () =>
    set((s) => (s.isDirty ? s : { isDirty: true })),

  markClean: () => set({ isDirty: false }),

  /**
   * Clear the dirty flag only when nothing actually differs from disk.
   *
   * The undo path (post-hoc edit review) needs this: rejecting every change
   * puts the text back exactly as it was on disk, and leaving the project
   * flagged "Unsaved changes" would be a lie the Save button then acts on.
   * Any file still differing — including one the user edited by hand — keeps
   * the flag, so this can never hide real work.
   */
  markCleanIfMatchesDisk: () => set((s) => {
    const names = new Set([
      ...Object.keys(s.configFiles),
      ...Object.keys(s.originalTexts),
    ]);
    for (const name of names) {
      const current = s.configFiles[name]?.raw_text ?? null;
      const original = s.originalTexts[name] ?? null;
      if (current !== original) return s;
    }
    return s.isDirty ? { isDirty: false } : s;
  }),

  setTextParseError: (filename, message) =>
    set((s) => {
      const next = { ...s.textParseErrors };
      if (message == null) {
        if (!(filename in next)) return s;
        delete next[filename];
      } else {
        if (next[filename] === message) return s;
        next[filename] = message;
      }
      return { textParseErrors: next };
    }),

  getSectionErrors: (fullHeader) => {
    const state = get();
    const errors: string[] = [];
    for (const v of Object.values(state.validation)) {
      for (const e of v.errors) {
        if (e.section === fullHeader && e.severity === 'error') {
          errors.push(e.message);
        }
      }
    }
    return errors;
  },

  revalidateFile: async (filename) => {
    if (!isValidationEnabled()) return;
    if (Object.keys(get().configFiles).length > 1) {
      await _revalidateAll(get, set);
      return;
    }
    await _revalidateFile(filename, get, set);
  },

  /** Revalidate every open file (used when the master toggle flips on). */
  revalidateAll: async () => {
    if (!isValidationEnabled()) return;
    await _revalidateAll(get, set);
  },

  /** Drop all cached validation findings + text snapshots (used when the
   *  master toggle flips off). Parse-failure state is NOT touched — it's a
   *  data-loss guard, not a validation finding. */
  clearValidationState: () => {
    if (_revalidateTimer) {
      clearTimeout(_revalidateTimer);
      _revalidateTimer = null;
    }
    set({ validation: {}, validationText: {} });
  },
}));
