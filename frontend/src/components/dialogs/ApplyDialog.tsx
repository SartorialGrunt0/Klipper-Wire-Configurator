import { useState, useEffect, useRef, useCallback, useMemo } from 'react';
import { createTwoFilesPatch } from 'diff';
import { useConfigStore } from '../../stores/configStore';
import { useChangeSetStore } from '../../stores/changeSetStore';
import { ledgerFrom } from '../../services/reviewEngine';
import { useNativeStore } from '../../stores/nativeStore';
import { useVisibility } from '../../stores/validationSettingsStore';
import { getSaveButtonClass } from '../../utils/saveButtonClass';
import { selectSaveGateIssues, warningToBulkAck, type SaveGateFinding } from '../../utils/saveGate';
import { filterValidationMap } from '../../utils/validationVisibility';
import * as api from '../../services/api';
import type { ConfigFile } from '../../types/config';
import Modal from '../Modal';
import { StatusPill, FindingsPill } from '../FileStatusPill';
import type { DialogMotion } from '../../hooks/useDialogMotion';

interface ApplyDialogProps {
  /** Parent's useDialogMotion result; omitted = today's snap (unwired). */
  motion?: DialogMotion;
  onClose: () => void;
  canAnalyzeWithAi?: boolean;
  onAnalyzeWithAi?: (prompt: string) => void;
  /** Switch the main view to the text editor so a findings click can land on
   *  the file/line (the text editor consumes the store's pending line jump
   *  once its text is loaded). */
  onShowTextView?: () => void;
}

interface DiffLine {
  type: 'added' | 'removed' | 'context' | 'header';
  content: string;
}

function parsePatch(patch: string): DiffLine[] {
  const lines: DiffLine[] = [];
  for (const line of patch.split('\n')) {
    if (line.startsWith('@@')) {
      lines.push({ type: 'header', content: line });
    } else if (line.startsWith('+') && !line.startsWith('+++')) {
      lines.push({ type: 'added', content: line.slice(1) });
    } else if (line.startsWith('-') && !line.startsWith('---')) {
      lines.push({ type: 'removed', content: line.slice(1) });
    } else if (line.startsWith(' ')) {
      lines.push({ type: 'context', content: line.slice(1) });
    }
  }
  return lines;
}

async function exportConfigText(cf: ConfigFile): Promise<string> {
  return api.exportConfig(cf);
}

const ERROR_SECTION_RE = /section ['"]([^'"]+)['"]/i;
const AI_CONTEXT_CHAR_LIMIT = 40_000;

function truncateAiContext(content: string, limit = AI_CONTEXT_CHAR_LIMIT): string {
  if (content.length <= limit) {
    return content;
  }

  return `${content.slice(0, limit)}\n\n# Context truncated after ${limit} characters.`;
}

function normalizeSectionHeader(value: string): string {
  return value
    .trim()
    .replace(/^\[/, '')
    .replace(/\]$/, '')
    .replace(/\s+/g, ' ')
    .toLowerCase();
}

function findPrinterConfigFilename(filenames: string[]): string | null {
  return filenames.find((filename) => filename.toLowerCase() === 'printer.cfg')
    ?? filenames.find((filename) => filename.toLowerCase().endsWith('/printer.cfg'))
    ?? null;
}

function extractSectionNameFromRestartFailure(restartMessage: string, restartErrors: string[]): string | null {
  for (const candidate of [restartMessage, ...restartErrors]) {
    const match = ERROR_SECTION_RE.exec(candidate);
    if (match?.[1]) {
      return match[1].trim();
    }
  }

  return null;
}

function findSectionLocation(
  configFiles: Record<string, ConfigFile>,
  sectionName: string,
): { filename: string; sectionIndex: number } | null {
  const normalizedTarget = normalizeSectionHeader(sectionName);

  for (const [filename, configFile] of Object.entries(configFiles)) {
    for (let sectionIndex = 0; sectionIndex < configFile.sections.length; sectionIndex += 1) {
      const section = configFile.sections[sectionIndex];
      const normalizedCandidates = [
        section.full_header,
        `[${section.full_header}]`,
        section.section_name ? `${section.section_type} ${section.section_name}` : section.section_type,
      ].map(normalizeSectionHeader);

      if (normalizedCandidates.includes(normalizedTarget)) {
        return { filename, sectionIndex };
      }
    }
  }

  return null;
}

function extractSectionSnippet(fileText: string, configFile: ConfigFile, sectionIndex: number): string | null {
  const section = configFile.sections[sectionIndex];
  if (!section) {
    return null;
  }

  const lines = fileText.split(/\r?\n/);
  const startLine = Math.max(section.line_number - 1, 0);
  const nextSection = configFile.sections[sectionIndex + 1];
  const endLine = nextSection
    ? Math.max(nextSection.line_number - 1, startLine + 1)
    : lines.length;
  const snippet = lines.slice(startLine, endLine).join('\n').trim();

  return snippet || null;
}

function buildRestartAnalysisPrompt(args: {
  restartMessage: string;
  restartErrors: string[];
  logPath: string | null;
  logExcerpt: string;
  printerConfigFilename: string | null;
  printerConfigText: string | null;
  sectionName: string | null;
  sectionFilename: string | null;
  sectionText: string | null;
}): string {
  const sections: string[] = [
    'A Klipper FIRMWARE_RESTART failed immediately after saving the current config. Diagnose the root cause and provide the minimal config fix.',
    'Return only the changed Klipper sections inside fenced cfg code blocks. If the fix belongs in a file other than printer.cfg, start that cfg block with a first comment line exactly like "# file: <filename>". After the cfg block, briefly explain the fix.',
    `Restart result:\n${args.restartMessage}`,
  ];

  if (args.restartErrors.length > 0) {
    sections.push([
      'Recent Klipper error lines:',
      '```text',
      args.restartErrors.join('\n'),
      '```',
    ].join('\n'));
  }

  if (args.logExcerpt.trim()) {
    sections.push([
      `Relevant klippy.log excerpt${args.logPath ? ` from ${args.logPath}` : ''}:`,
      '```text',
      args.logExcerpt,
      '```',
    ].join('\n'));
  }

  if (args.printerConfigFilename && args.printerConfigText) {
    sections.push([
      `Current ${args.printerConfigFilename}:`,
      '```cfg',
      truncateAiContext(args.printerConfigText),
      '```',
    ].join('\n'));
  }

  if (args.sectionName && args.sectionText) {
    sections.push([
      `Config section mentioned by the error${args.sectionFilename ? ` in ${args.sectionFilename}` : ''}:`,
      '```cfg',
      args.sectionText,
      '```',
    ].join('\n'));
  }

  return sections.join('\n\n');
}

export default function ApplyDialog({ onClose, motion, canAnalyzeWithAi = false, onAnalyzeWithAi, onShowTextView }: ApplyDialogProps) {
  const storeSnapshot = useRef(useConfigStore.getState());
  const { configFiles, originalTexts } = storeSnapshot.current;
  const { configPath } = useNativeStore();
  const isDirty = useConfigStore((s) => s.isDirty);
  const validation = useConfigStore((s) => s.validation);
  // Post-hoc review: how many AI-chat runs nobody has kept or undone yet. The
  // ledger is the count now (Sir, 2026-10-07) — a run leaves the diff the
  // moment it is decided, so the number is just the runs on screen.
  const reviewFrames = useChangeSetStore((s) => s.reviewFrames);
  const liveTexts = useConfigStore((s) => s.liveTexts);
  const allConfigFiles = useConfigStore((s) => s.configFiles);
  const unreviewedChanges = useMemo(
    () => ledgerFrom({ reviewFrames, liveTexts, configFiles: allConfigFiles })
      .reduce((sum, file) => sum + file.runs.length, 0),
    [reviewFrames, liveTexts, allConfigFiles],
  );
  // saveButtonClass is computed AFTER gateIssues below — the dialog's Save
  // button turns red only when a SELECTED file is blocked (the toolbar keeps
  // the project-wide red; a deselected broken file doesn't block this save).
  // A file deleted since import is gone from configFiles but its original text
  // survives in originalTexts — union both so deletions show up in the diff
  // and are actually removed from disk on save.
  const filenames = useMemo(
    () => Array.from(new Set([...Object.keys(configFiles), ...Object.keys(originalTexts)])),
    [configFiles, originalTexts],
  );
  const deletedFilenames = filenames.filter((fn) => !(fn in configFiles) && fn in originalTexts);

  const [selectedFiles, setSelectedFiles] = useState<Set<string>>(new Set(filenames));
  const [status, setStatus] = useState<'idle' | 'exporting' | 'applying' | 'success' | 'error'>('idle');
  const [message, setMessage] = useState('');
  const [appliedFiles, setAppliedFiles] = useState<string[]>([]);
  const [restartStatus, setRestartStatus] = useState<'idle' | 'restarting' | 'success' | 'error'>('idle');
  const [restartMessage, setRestartMessage] = useState('');
  const [restartErrors, setRestartErrors] = useState<string[]>([]);
  const [restartLogPath, setRestartLogPath] = useState<string | null>(null);
  const [aiAnalyzeLoading, setAiAnalyzeLoading] = useState(false);
  const [printerStatusLoading, setPrinterStatusLoading] = useState(false);
  const [printerIsPrinting, setPrinterIsPrinting] = useState(false);
  const [printerPrintState, setPrinterPrintState] = useState<string | null>(null);
  const [printerPrintFilename, setPrinterPrintFilename] = useState<string | null>(null);

  /* ── Phase 4 save gate: findings for the selected files ─────────────
     Errors + warnings, never info (info is order-dependent context and
     can't be fixed by acknowledging). Computed from the LIVE store state —
     not the mount snapshot — so the gate reflects current validation. */
  const textParseErrors = useConfigStore((s) => s.textParseErrors);
  const visibility = useVisibility();
  // Findings map narrowed to the severities the user enabled (Settings >
  // Validation). The gate, badges, and Save color all derive from this so
  // they can never disagree with what's rendered.
  const visibleValidation = useMemo(
    () => filterValidationMap(validation, visibility),
    [validation, visibility],
  );
  const gateIssues = useMemo(() => {
    const selected = Array.from(selectedFiles);
    return selectSaveGateIssues(visibleValidation, selected, textParseErrors);
  }, [visibleValidation, selectedFiles, textParseErrors]);
  const hasGateErrors = gateIssues.hasErrors;
  const hasGateWarnings = gateIssues.hasWarnings;
  // The dialog's Save button is red only when a SELECTED file's text can't
  // parse (mirrors handleApply's hard block, which scans selectedFiles). The
  // toolbar button stays project-wide red so a deselected broken file's issue
  // remains visible there; the dialog must not claim a save is blocked that
  // would actually proceed.
  const saveButtonClass = getSaveButtonClass(isDirty, visibleValidation, gateIssues.blocked.length > 0);

  // Confirmation flow: clicking Save with gate findings opens a single
  // overlay (errors OR warnings, never both stacked — errors dominate).
  // The checkbox acknowledges every listed warning in one bulk call.
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [ackAllChecked, setAckAllChecked] = useState(false);
  const [ackBusy, setAckBusy] = useState(false);
  const [ackError, setAckError] = useState('');

  useEffect(() => {
    // Reset the checkbox + errors every time the overlay reopens.
    if (!confirmOpen) {
      setAckAllChecked(false);
      setAckError('');
      setAckBusy(false);
    }
  }, [confirmOpen]);

  const openConfirm = () => {
    setConfirmOpen(true);
  };

  const handleFindingClick = (finding: SaveGateFinding) => {
    if (finding.line_number < 1) return; // nothing to jump to
    onShowTextView?.();
    useConfigStore.getState().requestLineJump(finding.file, finding.line_number);
    onClose(); // reveal the editor; the dialog's findings can be re-opened
  };

  const ackAllWarnings = async (): Promise<boolean> => {
    setAckError('');
    try {
      await api.acknowledgeWarningsBulk(gateIssues.warnings.map(warningToBulkAck));
      // Re-run PROJECT validation so the acknowledged warnings clear from
      // the gutter, the save button, and this gate (one call revalidates
      // the whole project for multi-file projects).
      const firstFile = Array.from(selectedFiles)[0];
      if (firstFile) void useConfigStore.getState().revalidateFile(firstFile);
      return true;
    } catch (err) {
      setAckError(err instanceof Error ? err.message : 'Could not acknowledge warnings');
      return false;
    }
  };

  const handleAckAndSave = async () => {
    if (!ackAllChecked || gateIssues.warnings.length === 0) return;
    setAckBusy(true);
    const ok = await ackAllWarnings();
    setAckBusy(false);
    if (!ok) return;
    setConfirmOpen(false);
    void handleApply();
  };

  const handleSaveWithoutAck = () => {
    setConfirmOpen(false);
    void handleApply();
  };

  // Errors-present path: "Continue saving anyway" — errors are never
  // acknowledged; the user fixes them first (warnings can be bulk-acked
  // on the next save, once the errors are gone).
  const handleContinueAnyway = () => {
    setConfirmOpen(false);
    void handleApply();
  };

  const handleSaveClick = () => {
    // Hard block first (spec): unparseable text in a selected file shows the
    // existing inline error, no overlay.
    if (gateIssues.blocked.length > 0) {
      void handleApply();
      return;
    }
    if (hasGateErrors || hasGateWarnings) {
      openConfirm();
      return;
    }
    void handleApply();
  };

  // One findings row (shared by the dialog list and the confirm overlay).
  const renderFindingRow = (f: SaveGateFinding, kind: 'error' | 'warning', key: string) => (
    <button
      key={key}
      type="button"
      onClick={() => {
        setConfirmOpen(false);
        handleFindingClick(f);
      }}
      disabled={f.line_number < 1}
      className="w-full flex items-start gap-2 px-2 py-1.5 text-left rounded-md hover:bg-[var(--color-bg-primary)] disabled:cursor-default disabled:opacity-60"
    >
      <span
        className={`mt-1 w-2 h-2 rounded-full shrink-0 ${kind === 'error' ? 'bg-[var(--color-error)]' : 'bg-[var(--color-warning)]'}`}
      />
      <span className="flex-1 min-w-0">
        <span className="block text-xs text-[var(--color-text-primary)] truncate">{f.message}</span>
        <span className="block text-[10px] font-mono text-[var(--color-text-secondary)] truncate">
          {f.file}{f.line_number > 0 ? `:${f.line_number}` : ''}{f.section ? ` · [${f.section}]` : ''}
        </span>
      </span>
    </button>
  );

  // Diff state
  const [currentTexts, setCurrentTexts] = useState<Record<string, string>>({});
  const [diffLoading, setDiffLoading] = useState(true);

  /* ── Phase 4 revision: per-file review in the center area ────────────
     Findings no longer sit in a banner above the file list — they render
     under each file in the center review area (where the diff lives).
     A file is "noteworthy" (shown in the left list, selectable) when it is
     new, deleted, has changes, or carries gate findings. Unchanged files
     with no findings are hidden to keep the review surface small. */
  const gateFindingFiles = useMemo(() => {
    const set = new Set<string>();
    for (const f of [...gateIssues.errors, ...gateIssues.warnings]) set.add(f.file);
    return set;
  }, [gateIssues]);

  const fileFindings = useMemo(() => {
    const map: Record<string, (SaveGateFinding & { kind: 'error' | 'warning' })[]> = {};
    for (const f of gateIssues.errors) {
      (map[f.file] ??= []).push({ ...f, kind: 'error' });
    }
    for (const f of gateIssues.warnings) {
      (map[f.file] ??= []).push({ ...f, kind: 'warning' });
    }
    for (const list of Object.values(map)) {
      list.sort((a, b) => a.kind === b.kind
        ? a.line_number - b.line_number
        : a.kind === 'error' ? -1 : 1);
    }
    return map;
  }, [gateIssues]);

  const fileStatus = useMemo(() => {
    const map: Record<string, { isDeleted: boolean; hasOriginal: boolean; hasChanges: boolean; unknownText: boolean }> = {};
    for (const fn of filenames) {
      const hasOriginal = fn in originalTexts;
      const isDeleted = hasOriginal && !(fn in configFiles);
      const current = currentTexts[fn];
      let hasChanges = false;
      if (current !== undefined || isDeleted) {
        // Deleted files diff against empty (every line removed); new files
        // have no original (every line added).
        const patch = createTwoFilesPatch(fn, fn, originalTexts[fn] ?? '', current ?? '', 'saved', isDeleted ? 'deleted' : 'current', { context: 3 });
        hasChanges = parsePatch(patch).some((l) => l.type === 'added' || l.type === 'removed');
      }
      // An existing file whose exported text never arrived (diff still
      // loading, or the export call failed — the fetch effect swallows)
      // is UNKNOWN, never "unchanged": it must stay noteworthy so the
      // save payload can never silently skip a possibly-changed file.
      // handleApply re-exports these at save time and fails loudly if
      // the export fails for real.
      const unknownText = current === undefined && !isDeleted && fn in configFiles;
      map[fn] = { isDeleted, hasOriginal, hasChanges, unknownText };
    }
    return map;
  }, [filenames, originalTexts, configFiles, currentTexts]);

  const isNoteworthy = useCallback((fn: string) => {
    const s = fileStatus[fn];
    if (!s) return false;
    return s.isDeleted || !s.hasOriginal || s.hasChanges || s.unknownText
      || gateFindingFiles.has(fn);
  }, [fileStatus, gateFindingFiles]);

  const noteworthyFiles = useMemo(() => filenames.filter(isNoteworthy), [filenames, isNoteworthy]);
  // Center review only shows files SELECTED for save — a deselected file's
  // diff/findings gate nothing. The left list keeps every noteworthy file
  // with its checkbox, so a deselected file can be re-selected (filtering
  // the left list by selection would hide the checkbox that re-selects it).
  const reviewFiles = useMemo(
    () => noteworthyFiles.filter((fn) => selectedFiles.has(fn)),
    [noteworthyFiles, selectedFiles],
  );
  const hiddenFileCount = filenames.length - noteworthyFiles.length;
  // The center review area is shown whenever there is anything notable to
  // review (while diff export is in flight it shows the loading note). Width
  // stays stable while checkboxes toggle — a deselected-all state still gets
  // the panel with a hint, not a layout jump.
  const showReviewPanel = diffLoading || noteworthyFiles.length > 0;

  // Export all configs once on mount to get current text for diff.
  useEffect(() => {
    let cancelled = false;
    async function fetchTexts() {
      const texts: Record<string, string> = {};
      try {
        for (const fn of filenames) {
          const cf = configFiles[fn];
          if (!cf) continue;
          texts[fn] = await exportConfigText(cf);
          if (cancelled) return;
        }
        setCurrentTexts(texts);
      } catch { /* diff just won't show */ } finally {
        if (!cancelled) setDiffLoading(false);
      }
    }
    fetchTexts();
    return () => { cancelled = true; };
  // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []); // intentionally empty — snapshot via ref

  useEffect(() => {
    if (status !== 'success') {
      setPrinterStatusLoading(false);
      setPrinterIsPrinting(false);
      setPrinterPrintState(null);
      setPrinterPrintFilename(null);
      return;
    }

    let cancelled = false;

    async function fetchPrinterActivity() {
      setPrinterStatusLoading(true);
      try {
        const printerStatus = await api.getKlipperStatus();
        if (cancelled) {
          return;
        }
        setPrinterIsPrinting(printerStatus.is_printing);
        setPrinterPrintState(printerStatus.print_state);
        setPrinterPrintFilename(printerStatus.print_filename);
      } catch {
        if (cancelled) {
          return;
        }
        setPrinterIsPrinting(false);
        setPrinterPrintState(null);
        setPrinterPrintFilename(null);
      } finally {
        if (!cancelled) {
          setPrinterStatusLoading(false);
        }
      }
    }

    void fetchPrinterActivity();

    return () => {
      cancelled = true;
    };
  }, [status]);

  const toggleFile = (fn: string) => {
    setSelectedFiles((prev) => {
      const next = new Set(prev);
      if (next.has(fn)) next.delete(fn);
      else next.add(fn);
      return next;
    });
  };

  const handleApply = useCallback(async () => {
    // Save payload = what the menu SHOWS as selected: noteworthy files
    // (new, deleted, changed, or findings-carrying). Hidden files are
    // unchanged-and-clean by definition — re-writing them was pure
    // no-op churn (mtime bumps, re-serialization of bytes the user
    // never touched, silent clobber of external edits, and the
    // installer-symlink files that whole-project saves should not
    // touch at all).
    const files = Array.from(selectedFiles).filter(isNoteworthy);
    if (files.length === 0) {
      setStatus('error');
      setMessage('No files selected.');
      return;
    }

    // Text view holds the last-good model while a file fails to parse — block
    // saving so the user's latest (unparseable) text can't be silently dropped.
    // Scan EVERY selected name, not just the noteworthy payload: a file whose
    // MODEL is unchanged but whose editor text fails to parse is hidden by the
    // diff predicate yet must still hard-block the save (pre-filter semantics).
    const parseErrors = useConfigStore.getState().textParseErrors;
    const blockedFile = Array.from(selectedFiles).find((fn) => parseErrors[fn]);
    if (blockedFile) {
      setStatus('error');
      setMessage(`Cannot save "${blockedFile}": the text in the editor can't be parsed. Fix it in the text view first.`);
      return;
    }

    setStatus('exporting');
    setRestartStatus('idle');
    setRestartMessage('');
    setRestartErrors([]);
    setRestartLogPath(null);
    setMessage('Exporting config files...');

    try {
      // Export each config file to text
      const exportedFiles: Record<string, string> = {};
      for (const fn of files) {
        const cf = configFiles[fn];
        if (!cf) continue;
        const text = currentTexts[fn] ?? await api.exportConfig(cf);
        exportedFiles[fn] = text;
      }

      // Files selected that exist in the model are written; files selected
      // that were deleted from the model are removed from storage.
      const deleted = files.filter((fn) => !(fn in configFiles));

      setStatus('applying');
      setMessage(`Writing ${Object.keys(exportedFiles).length} files to ${configPath}...`);
      const result = await api.applyNativeConfig(exportedFiles, configPath, deleted);
      setAppliedFiles(result.files);
      setStatus('success');
      setMessage(`Successfully saved ${result.files.length} file${result.files.length !== 1 ? 's' : ''} to ${result.config_path}${result.removed.length ? `, removed ${result.removed.length} file${result.removed.length !== 1 ? 's' : ''}` : ''}${result.skipped?.length ? `, skipped ${result.skipped.length} symlinked file${result.skipped.length !== 1 ? 's' : ''}` : ''}`);

      // Update originalTexts to match what was saved, so diff resets
      const configStore = useConfigStore.getState();
      for (const [fn, text] of Object.entries(exportedFiles)) {
        configStore.setOriginalText(fn, text);
      }
      // Deleted files no longer have an original — drop them so the diff
      // doesn't keep showing them as deleted forever.
      configStore.removeOriginalTexts(deleted);
      configStore.markClean();
      // A save settles the review of the files it WROTE: their frames
      // describe edits that are now the file's own content (PR #36 review,
      // claim 3). A subset save must not discard the reviews of files that
      // stayed on the shelf (round-2 N2) — those files keep their frames.
      // Only when everything under review went to disk does the whole
      // change set end (which also bumps the epoch, retiring an in-flight
      // reply's late writes, B-4).
      const changeSet = useChangeSetStore.getState();
      const written = new Set([...Object.keys(exportedFiles), ...deleted]);
      const underReview = Object.keys(changeSet.reviewFrames);
      if (underReview.length > 0 && underReview.every((f) => written.has(f))) {
        changeSet.clear();
      } else {
        for (const f of written) changeSet.removeReviewFrame(f);
      }
    } catch (err) {
      setStatus('error');
      setMessage(err instanceof Error ? err.message : 'Save failed');
    }
  }, [selectedFiles, configFiles, configPath, currentTexts, isNoteworthy]);

  const pollKlipperStatusAfterRestart = useCallback(async () => {
    const maxAttempts = 24;
    const delayMs = 1500;
    let lastErrorMessage = '';

    for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
      try {
        const statusResult = await api.getKlipperStatus();
        const state = statusResult.state.toLowerCase();

        if (state === 'ready') {
          setRestartErrors([]);
          setRestartLogPath(statusResult.log_path);
          return {
            ok: true,
            statusResult,
          };
        }

        if (state === 'shutdown' || state === 'error') {
          setRestartErrors(statusResult.recent_errors ?? []);
          setRestartLogPath(statusResult.log_path);
          return {
            ok: false,
            statusResult,
          };
        }
      } catch (err) {
        lastErrorMessage = err instanceof Error ? err.message : 'Unable to query Klipper status';
      }

      await new Promise((resolve) => setTimeout(resolve, delayMs));
    }

    throw new Error(lastErrorMessage || 'Timed out waiting for Klipper to report status after restart');
  }, []);

  const handleFirmwareRestart = useCallback(async () => {
    setRestartErrors([]);
    setRestartLogPath(null);
    setAiAnalyzeLoading(false);
    setRestartStatus('restarting');
    setRestartMessage('Sending FIRMWARE_RESTART to Klipper...');
    try {
      const result = await api.firmwareRestartKlipper();
      setRestartMessage(`Klipper restart requested via ${result.socket_path}. Waiting for status...`);

      const polled = await pollKlipperStatusAfterRestart();
      if (polled.ok) {
        setRestartStatus('success');
        const readyMessage = polled.statusResult.state_message || 'Printer is ready';
        setRestartMessage(`Klipper restarted successfully: ${readyMessage}`);
        return;
      }

      setRestartStatus('error');
      const errorMessage = polled.statusResult.state_message || 'Klipper reported an error state after restart';
      setRestartMessage(`Restart failed: ${errorMessage}`);
    } catch (err) {
      setRestartStatus('error');
      setRestartMessage(err instanceof Error ? err.message : 'Firmware restart failed');
    }
  }, [pollKlipperStatusAfterRestart]);

  const handleAiAnalyze = useCallback(async () => {
    if (!canAnalyzeWithAi || !onAnalyzeWithAi) {
      return;
    }

    setAiAnalyzeLoading(true);
    try {
      const readConfigText = async (filename: string | null): Promise<string | null> => {
        if (!filename) {
          return null;
        }

        const existingText = currentTexts[filename];
        if (typeof existingText === 'string') {
          return existingText;
        }

        const configFile = configFiles[filename];
        if (!configFile) {
          return null;
        }

        return exportConfigText(configFile);
      };

      const sectionName = extractSectionNameFromRestartFailure(restartMessage, restartErrors);
      const printerConfigFilename = findPrinterConfigFilename(filenames);
      const printerConfigText = await readConfigText(printerConfigFilename);
      const sectionLocation = sectionName ? findSectionLocation(configFiles, sectionName) : null;
      const sectionFile = sectionLocation ? configFiles[sectionLocation.filename] : null;
      const sectionFileText = sectionLocation ? await readConfigText(sectionLocation.filename) : null;
      const sectionText = sectionLocation && sectionFile && sectionFileText
        ? extractSectionSnippet(sectionFileText, sectionFile, sectionLocation.sectionIndex)
        : null;

      let logExcerpt = restartErrors.join('\n');
      let logPath = restartLogPath;
      try {
        const excerptResult = await api.getKlippyLogExcerpt(
          sectionName ?? undefined,
          [restartMessage, ...restartErrors].filter(Boolean).join('\n'),
          20,
        );
        if (excerptResult.excerpt.trim()) {
          logExcerpt = excerptResult.excerpt;
          logPath = excerptResult.log_path;
        }
      } catch {
        // Fall back to the already-fetched recent error lines.
      }

      onAnalyzeWithAi(buildRestartAnalysisPrompt({
        restartMessage,
        restartErrors,
        logPath,
        logExcerpt,
        printerConfigFilename,
        printerConfigText,
        sectionName,
        sectionFilename: sectionLocation?.filename ?? null,
        sectionText,
      }));
    } finally {
      setAiAnalyzeLoading(false);
    }
  }, [canAnalyzeWithAi, configFiles, currentTexts, filenames, onAnalyzeWithAi, restartErrors, restartLogPath, restartMessage]);

  return (
    <Modal
      motion={motion}
      onClose={onClose}
      label="Save to Host"
      backdropClassName="fixed inset-0 bg-black/50 flex items-center justify-center z-50"
      panelClassName="bg-[var(--color-bg-secondary)] rounded-xl shadow-2xl flex flex-col border border-[var(--color-bg-tertiary)] overflow-hidden"
      panelStyle={{ width: showReviewPanel ? 900 : 480, maxHeight: '85vh' }}
    >
        {/* Header */}
        <div className="flex items-center justify-between p-4 border-b border-[var(--color-bg-tertiary)]">
          <div>
            <h2 className="text-base font-semibold text-[var(--color-text-primary)]">
              Save to Host
            </h2>
            <p className="text-xs text-[var(--color-text-secondary)] mt-0.5">
              Write config files to <span className="font-mono">{configPath}</span>
            </p>
          </div>
          <button aria-label="Close" onClick={onClose} className="p-1 rounded hover:bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]">
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
              <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
          </button>
        </div>

        {/* Warning */}
        <div className="mx-4 mt-3 px-3 py-2 rounded-lg bg-[var(--color-warning)]/10 border border-[var(--color-warning)]/30">
          <p className="text-xs text-[var(--color-warning-text)]">
            This will overwrite existing config files on the host. Make sure you have a backup.
          </p>
        </div>

        {/* Unreviewed AI changes (post-hoc review, 2026-10-02): the chat's
            change set is reviewed there, not here, but a save that silently
            carried edits nobody looked at is the one thing this architecture
            can get wrong — so say it, right where the saving happens. */}
        {unreviewedChanges > 0 && (
          <div className="mx-4 mt-2 px-3 py-2 rounded-lg bg-[var(--color-warning)]/10 border border-[var(--color-warning)]/30">
            <p className="text-xs text-[var(--color-warning-text)]">
              {unreviewedChanges} change{unreviewedChanges === 1 ? '' : 's'} from the AI chat
              {unreviewedChanges === 1 ? ' has' : ' have'} not been reviewed yet.
              Keep or undo them in the chat before saving.
            </p>
          </div>
        )}

        {/* Body */}
        <div className="flex flex-1 overflow-hidden">
          {/* Left: file list — only files with something notable (new,
              removed, changed, or validation findings) are shown; unchanged
              files are hidden to keep the review surface small. Checkboxes
              select/deselect what gets written on save.
              DISPLAY GATE: while the export/diff is still in flight every
              file is UNKNOWN (fail-open noteworthy law preserved — the
              save payload still includes them), so the list would first
              render ALL files checked and then collapse. Nothing is shown
              until the first computation lands. */}
          <div className={`flex flex-col ${showReviewPanel ? 'w-52 shrink-0 border-r border-[var(--color-bg-tertiary)]' : 'flex-1'}`}>
            <div className="flex-1 overflow-y-auto p-4">
              {diffLoading ? (
                <p className="text-xs text-[var(--color-text-secondary)] text-center py-8">Generating diff...</p>
              ) : (
              <>
              <div className="flex items-center justify-between mb-2">
                <span className="text-xs text-[var(--color-text-secondary)]">
                  {reviewFiles.length} of {filenames.length} files to save
                </span>
              </div>
              <div className="space-y-1">
                {noteworthyFiles.map((fn) => {
                  const s = fileStatus[fn];
                  const isDeleted = s.isDeleted;
                  const findingCount = fileFindings[fn]?.length ?? 0;
                  return (
                    <label
                      key={fn}
                      className={`group flex items-center gap-2 px-2 py-1.5 rounded-md cursor-pointer ${
                        appliedFiles.includes(fn) ? 'bg-[var(--color-success)]/10' : 'hover:bg-[var(--color-bg-primary)]'
                      }`}
                    >
                      <input
                        type="checkbox"
                        checked={selectedFiles.has(fn)}
                        onChange={() => toggleFile(fn)}
                        disabled={status === 'applying' || status === 'success'}
                        className="rounded"
                      />
                      <div className="kwc-marquee-shell flex-1 min-w-0">
                        <div className="kwc-marquee-track">
                          <span className="kwc-marquee-text text-xs font-mono text-[var(--color-text-primary)]">{fn}</span>
                          <span aria-hidden="true" className="kwc-marquee-text text-xs font-mono text-[var(--color-text-primary)]">{fn}</span>
                        </div>
                      </div>
                      {isDeleted && (
                        <span className="shrink-0 text-[10px] font-semibold text-[var(--color-danger-text)]">deleted</span>
                      )}
                      {!s.hasOriginal && (
                        <span className="shrink-0 text-[10px] font-semibold text-[var(--color-warning-text)]">new</span>
                      )}
                      {findingCount > 0 && (
                        <span className="shrink-0 text-[10px] font-semibold text-[var(--color-text-secondary)]" title={`${findingCount} validation finding${findingCount !== 1 ? 's' : ''}`}>
                          {findingCount}
                        </span>
                      )}
                      {appliedFiles.includes(fn) && (
                        <span className="w-11 shrink-0 text-right text-xs text-[var(--color-success-text)]">Saved</span>
                      )}
                    </label>
                  );
                })}
              </div>
              {hiddenFileCount > 0 && (
                <p className="mt-2 text-[10px] text-[var(--color-text-secondary)]">
                  {hiddenFileCount} unchanged file{hiddenFileCount !== 1 ? 's' : ''} hidden — not saved
                </p>
              )}
              </>
              )}
            </div>
          </div>

          {/* Right: review area — per-file diff + validation findings.
              Findings render under their file (click a row to jump to it in
              the text view); unchanged files without findings are hidden. */}
          {showReviewPanel && (
            <div className="flex-1 overflow-auto p-4 space-y-4">
              {diffLoading ? (
                <p className="text-xs text-[var(--color-text-secondary)] text-center py-8">Generating diff...</p>
              ) : reviewFiles.length === 0 ? (
                noteworthyFiles.length > 0 ? (
                  <p className="text-xs text-[var(--color-text-secondary)] text-center py-8">
                    Changed or flagged files are deselected — tick them in the file list to review.
                  </p>
                ) : (
                  <p className="text-xs text-[var(--color-text-secondary)] text-center py-8">
                    No files to review — nothing changed, added, or flagged.
                  </p>
                )
              ) : (
                reviewFiles.map((fn) => {
                  const s = fileStatus[fn];
                  const current = currentTexts[fn];
                  let diffLines: DiffLine[] = [];
                  if (current !== undefined || s.isDeleted) {
                    // Deleted files have no current text — diff against empty
                    // so every original line shows as removed. New files have
                    // no original — diff against empty so every line shows as
                    // added (moved sub-components/features stay visible).
                    const patch = createTwoFilesPatch(fn, fn, originalTexts[fn] ?? '', current ?? '', 'saved', s.isDeleted ? 'deleted' : 'current', { context: 3 });
                    diffLines = parsePatch(patch);
                  }
                  const findings = fileFindings[fn] ?? [];
                  const errorCount = findings.filter((f) => f.kind === 'error').length;
                  const changedCount = diffLines.filter((l) => l.type === 'added' || l.type === 'removed').length;

                  return (
                    <div key={fn}>
                      <div className="flex items-center gap-2 mb-1">
                        <span className="text-xs font-semibold text-[var(--color-text-primary)]">{fn}</span>
                        {s.isDeleted && (
                          <>
                            <StatusPill tone="error">deleted</StatusPill>
                            <StatusPill tone="error">
                              {diffLines.filter((l) => l.type === 'removed').length} lines removed
                            </StatusPill>
                          </>
                        )}
                        {!s.hasOriginal && <StatusPill tone="warning">new file</StatusPill>}
                        {s.hasOriginal && !s.isDeleted && !s.hasChanges && (
                          <StatusPill tone="neutral">unchanged</StatusPill>
                        )}
                        {s.hasOriginal && !s.isDeleted && s.hasChanges && (
                          <StatusPill tone="accent">{changedCount} lines changed</StatusPill>
                        )}
                        <FindingsPill count={findings.length} errorCount={errorCount} />
                      </div>

                      {s.hasChanges && (
                        <div className="rounded-lg border border-[var(--color-bg-tertiary)] overflow-hidden">
                          <pre className="text-xs leading-5 font-mono overflow-x-auto">
                            {diffLines.map((line, i) => (
                              <div
                                key={i}
                                className={
                                  line.type === 'added'
                                    ? 'w-max min-w-full bg-[var(--color-success)]/15 text-[var(--color-success-text)] px-3'
                                    : line.type === 'removed'
                                      ? 'w-max min-w-full bg-[var(--color-danger)]/15 text-[var(--color-danger-text)] px-3'
                                      : line.type === 'header'
                                        ? 'w-max min-w-full bg-[var(--color-info)]/10 text-[var(--color-info-text)] px-3 py-0.5'
                                        : 'w-max min-w-full text-[var(--color-text-secondary)] px-3'
                                }
                              >
                                <span className="select-none opacity-40 mr-2">
                                  {line.type === 'added' ? '+' : line.type === 'removed' ? '-' : ' '}
                                </span>
                                {line.content || '\u00A0'}
                              </div>
                            ))}
                          </pre>
                        </div>
                      )}

                      {/* Findings for this file — click a row to jump to it
                          in the text view (same behavior as before, just
                          relocated under the file). */}
                      {findings.length > 0 && (
                        <div className="mt-1.5 rounded-lg border border-[var(--color-bg-tertiary)] overflow-hidden">
                          <div className="flex items-center justify-between px-2 py-1 bg-[var(--color-bg-primary)]">
                            <span className="text-[10px] font-semibold text-[var(--color-text-secondary)]">
                              Validation findings
                            </span>
                            <span className="text-[10px] text-[var(--color-text-secondary)]">
                              click a finding to jump to it
                            </span>
                          </div>
                          <div className="p-1">
                            {findings.map((f, i) => renderFindingRow(f, f.kind, `f-${fn}-${i}`))}
                          </div>
                        </div>
                      )}
                    </div>
                  );
                })
              )}
            </div>
          )}
        </div>

        {/* Status */}
        {message && (
          <div className={`px-4 py-2 text-xs ${
            status === 'error' ? 'text-[var(--color-danger-text)]' :
            status === 'success' ? 'text-[var(--color-success-text)]' :
            'text-[var(--color-text-secondary)]'
          }`}>
            {message}
          </div>
        )}

        {restartMessage && (
          <div className={`px-4 pb-2 text-xs ${
            restartStatus === 'error' ? 'text-[var(--color-danger-text)]' :
            restartStatus === 'success' ? 'text-[var(--color-success-text)]' :
            'text-[var(--color-text-secondary)]'
          }`}>
            {restartMessage}
          </div>
        )}

        {status === 'success' && printerIsPrinting && (
          <div className="px-4 pb-2 text-xs text-[var(--color-warning-text-soft)]">
            Moonraker reports an active print job{printerPrintState ? ` (${printerPrintState})` : ''}
            {printerPrintFilename ? ` for ${printerPrintFilename}` : ''}. Firmware restart is disabled until it finishes.
          </div>
        )}

        {restartErrors.length > 0 && (
          <div className="mx-4 mb-3 p-3 rounded-lg border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10">
            <p className="text-xs text-[var(--color-danger-text-soft)] mb-2">
              Recent Klipper errors{restartLogPath ? ` from ${restartLogPath}` : ''}:
            </p>
            <div className="max-h-40 overflow-y-auto rounded bg-black/30 p-2">
              <pre className="text-[11px] leading-5 text-[var(--color-danger-text-faint)] whitespace-pre-wrap break-words font-mono">
                {restartErrors.join('\n')}
              </pre>
            </div>
          </div>
        )}

        {/* Footer */}
        <div className="p-4 border-t border-[var(--color-bg-tertiary)] flex justify-end gap-2">
          <button
            onClick={onClose}
            className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-primary)] transition-colors"
          >
            {status === 'success' ? 'Done' : 'Cancel'}
          </button>
          {status !== 'success' && (
            <button
              onClick={handleSaveClick}
              disabled={status === 'exporting' || status === 'applying' || selectedFiles.size === 0}
              className={`px-4 py-1.5 rounded-md text-xs font-medium transition-colors disabled:opacity-50 ${saveButtonClass}`}
            >
              {status === 'exporting' ? 'Exporting...' : status === 'applying' ? 'Writing...' : 'Save Changes'}
            </button>
          )}
          {status === 'success' && (
            canAnalyzeWithAi && restartStatus === 'error' && (
              <button
                onClick={() => {
                  void handleAiAnalyze();
                }}
                disabled={aiAnalyzeLoading}
                className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-accent)] text-white hover:opacity-90 transition-opacity disabled:opacity-50"
              >
                {aiAnalyzeLoading ? 'Analyzing...' : 'AI Analyze'}
              </button>
            )
          )}
          {status === 'success' && (
            <button
              onClick={handleFirmwareRestart}
              disabled={restartStatus === 'restarting' || restartStatus === 'success' || printerStatusLoading || printerIsPrinting}
              className={`px-4 py-1.5 rounded-md text-xs font-medium transition-colors disabled:opacity-50 ${saveButtonClass}`}
            >
              {printerStatusLoading
                ? 'Checking printer...'
                : printerIsPrinting
                  ? 'Firmware Restart Disabled'
                  : restartStatus === 'restarting'
                ? 'Restarting...'
                : restartStatus === 'success'
                  ? 'Restart Sent'
                  : 'Firmware Restart'}
            </button>
          )}
        </div>
      

      {/* Save-gate confirmation — a single overlay above the dialog (z-[60],
          the app's nested-dialog pattern). Warnings-only → "Save with
          warnings?" + optional bulk-ack checkbox; errors present →
          "Active errors" + startup-failure line, never acked. */}
      {confirmOpen && (
        <Modal
          onClose={() => setConfirmOpen(false)}
          label={hasGateErrors ? 'Active errors' : 'Save with warnings?'}
          backdropClassName="fixed inset-0 z-[60] flex items-center justify-center bg-black/60"
          panelClassName="bg-[var(--color-bg-secondary)] rounded-xl shadow-2xl flex flex-col border border-[var(--color-bg-tertiary)] overflow-hidden"
          panelStyle={{ width: 520, maxHeight: '85vh' }}
        >
            <div className="p-4 border-b border-[var(--color-bg-tertiary)]">
              <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">
                {hasGateErrors
                  ? 'Active errors'
                  : `Save with ${gateIssues.warnings.length} warning${gateIssues.warnings.length !== 1 ? 's' : ''}?`}
              </h3>
              {hasGateErrors ? (
                <p className="text-xs text-[var(--color-danger-text-soft)] mt-1">
                  These errors will likely prevent Klipper from starting after a restart.
                  {gateIssues.warnings.length > 0 && ` The ${gateIssues.warnings.length} listed warning${gateIssues.warnings.length !== 1 ? 's are' : ' is'} not acknowledged — fix the errors first.`}
                </p>
              ) : (
                <p className="text-xs text-[var(--color-text-secondary)] mt-1">
                  The warnings don't block the save. Check the box to acknowledge all of
                  them at once so they stop flagging the save button.
                </p>
              )}
            </div>

            <div className="flex-1 overflow-y-auto p-2">
              {gateIssues.errors.map((f, i) => renderFindingRow(f, 'error', `ce-${i}`))}
              {gateIssues.warnings.map((f, i) => renderFindingRow(f, 'warning', `cw-${i}`))}
            </div>

            {ackError && (
              <p className="px-4 pb-1 text-xs text-[var(--color-danger-text)]">{ackError}</p>
            )}

            <div className="p-4 border-t border-[var(--color-bg-tertiary)] flex items-center justify-between gap-2">
              {!hasGateErrors && gateIssues.warnings.length > 0 ? (
                <label className="flex items-center gap-2 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={ackAllChecked}
                    onChange={(e) => setAckAllChecked(e.target.checked)}
                    disabled={ackBusy}
                    className="rounded"
                  />
                  <span className="text-xs text-[var(--color-text-primary)]">Acknowledge all</span>
                </label>
              ) : (
                <span />
              )}
              <div className="flex gap-2">
                <button
                  onClick={() => setConfirmOpen(false)}
                  className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-primary)] transition-colors"
                >
                  Cancel
                </button>
                {hasGateErrors ? (
                  <button
                    onClick={handleContinueAnyway}
                    className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-danger-strong)] text-white hover:bg-[var(--color-danger-hover)] transition-colors"
                  >
                    Continue saving anyway
                  </button>
                ) : (
                  <>
                    <button
                      onClick={handleSaveWithoutAck}
                      className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-primary)] transition-colors"
                    >
                      Save without acknowledging
                    </button>
                    <button
                      onClick={() => void handleAckAndSave()}
                      disabled={!ackAllChecked || ackBusy}
                      className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-success-strong)] text-white hover:bg-[var(--color-success-hover)] transition-colors disabled:opacity-50"
                    >
                      {ackBusy ? 'Acknowledging...' : 'Acknowledge & Save'}
                    </button>
                  </>
                )}
              </div>
            </div>
          
        </Modal>
      )}
    </Modal>
  );
}
