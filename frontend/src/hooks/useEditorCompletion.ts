/**
 * useEditorCompletion — the text editor's inline-completion cluster, moved
 * verbatim from TextEditor.tsx (LF-F5 move-only split).
 *
 * Move-only contract: every effect, callback, memo, ref and dep array below
 * is byte-identical to the originals (modulo import/return plumbing). The
 * editor state (`completion`, `completionListOpen`, `completionDismissed`)
 * stays in TextEditor so the `useDialogMotion` call keyed on the popup's
 * open flag keeps its hook-order position; it is passed in as arguments.
 * The hook's four effects occupy the same slot in the component's overall
 * effect order (right after the live-applier registration) as they did
 * inline, so mount/update/cleanup sequencing — including StrictMode double
 * invocation — is unchanged.
 */
import { useCallback, useEffect, useMemo, useRef } from 'react';
import { useConfigStore } from '../stores/configStore';
import { caretLineColumn, measureCaretRect } from '../utils/caretGeometry';
import { sectionAtLine } from '../utils/configOutline';
import {
  completionsAt,
  applyCandidate,
  sameCompletionTarget,
  type CompletionResult,
  type CompletionSources,
} from '../utils/configCompletion';
import {
  displayToLiveOffsetAfterStrip,
  stripGhostsFromDisplay,
  editTouchesGhost,
} from '../utils/reviewDisplay';
import type { ConfigFile, SectionSchema } from '../types/config';

/** A pasted line is not something to complete. */
const MAX_COMPLETION_LINE = 200;

export interface EditorCompletionParams {
  isActive: boolean;
  activeFile: string;
  editText: string;
  caret: number;
  textareaRef: React.RefObject<HTMLTextAreaElement | null>;
  caretBridgeRef: React.RefObject<[number, number] | null>;
  exportingRef: React.RefObject<boolean>;
  ghostsShowing: boolean;
  reviewDisplay: { display: string; ghostDisplayLines: number[] };
  reviewGhosts: Map<number, string[]>;
  foldHandEdit: (newLive: string) => void;
  syncLineNumbersScroll: () => void;
  schemas: Record<string, SectionSchema>;
  gcodeCommands: string[];
  loadGcodeCommands: () => Promise<void>;
  configFiles: Record<string, ConfigFile>;
  setEditText: (text: string) => void;
  setCaret: (caret: number) => void;
  completion: CompletionResult | null;
  setCompletion: (value: CompletionResult | null | ((prev: CompletionResult | null) => CompletionResult | null)) => void;
  completionListOpen: boolean;
  setCompletionListOpen: (value: boolean | ((prev: boolean) => boolean)) => void;
  completionDismissed: { line: number; column: number } | null;
  setCompletionDismissed: (value: { line: number; column: number } | null) => void;
}

export function useEditorCompletion(params: EditorCompletionParams) {
  const {
    isActive,
    activeFile,
    editText,
    caret,
    textareaRef,
    caretBridgeRef,
    exportingRef,
    ghostsShowing,
    reviewDisplay,
    reviewGhosts,
    foldHandEdit,
    syncLineNumbersScroll,
    schemas,
    gcodeCommands,
    loadGcodeCommands,
    configFiles,
    setEditText,
    setCaret,
    completion,
    setCompletion,
    completionListOpen,
    setCompletionListOpen,
    completionDismissed,
    setCompletionDismissed,
  } = params;

  /** True while an IME candidate window owns the keyboard. */
  const composingRef = useRef(false);

  useEffect(() => {
    void loadGcodeCommands();
  }, [loadGcodeCommands]);

  // Everything completion can offer, from the project as it is right now.
  const completionSources = useMemo((): CompletionSources => {
    const includePaths = new Set<string>();
    const macroNames = new Set<string>();
    const usedSectionTypes = new Set<string>();
    for (const [filename, file] of Object.entries(configFiles)) {
      includePaths.add(filename);
      for (const include of file.includes ?? []) includePaths.add(include);
      for (const section of file.sections ?? []) {
        if (section.section_type) usedSectionTypes.add(section.section_type);
        if (section.section_type === 'gcode_macro' && section.section_name) {
          macroNames.add(section.section_name);
        }
      }
    }
    return {
      schemas,
      includePaths: Array.from(includePaths).sort(),
      macroNames: Array.from(macroNames).sort(),
      gcodeCommands,
      usedSectionTypes: Array.from(usedSectionTypes),
    };
  }, [configFiles, schemas, gcodeCommands]);

  // Params the enclosing section already defines — listed, ranked last, never
  // ghosted. Resolved from the text at the caret each time rather than memoized:
  // completion now runs on the keystroke, so it must see the text as it is at
  // that instant (0.7ms on a 723-line file).
  const usedParamKeysAt = useCallback((text: string, at: number): string[] => {
    const { lineIndex } = caretLineColumn(text, at);
    const section = sectionAtLine(text, lineIndex);
    return section ? section.params.map((param) => param.key) : [];
  }, []);

  /**
   * Compute the suggestion for the caret as the DOM has it right now.
   *
   * There is deliberately no idle delay. The whole lookup costs ~0.5µs on a
   * 723-line file, and debouncing it made the ghost lag the typing: measured at
   * a 150ms cadence the ghost trailed ~2 keystrokes behind, and at a 60ms
   * cadence it never appeared at all until the typing stopped.
   */
  const updateCompletion = useCallback((el: HTMLTextAreaElement | null) => {
    if (!isActive || !el || composingRef.current || el.selectionStart !== el.selectionEnd) {
      setCompletion(null);
      return;
    }
    const at = el.selectionStart;
    const lineStart = el.value.lastIndexOf('\n', at - 1) + 1;
    const newline = el.value.indexOf('\n', at);
    const lineEnd = newline === -1 ? el.value.length : newline;
    if (lineEnd - lineStart > MAX_COMPLETION_LINE) {
      setCompletion(null);
      return;
    }
    const result = completionsAt(el.value, at, {
      ...completionSources,
      usedParamKeys: usedParamKeysAt(el.value, at),
    });
    if (!result) {
      setCompletion(null);
      return;
    }
    const dismissed = caretLineColumn(el.value, result.context.replaceStart);
    if (completionDismissed?.line === dismissed.lineIndex && completionDismissed?.column === dismissed.column) {
      setCompletion(null);
      return;
    }
    // Keep the current result when the recompute describes the same token:
    // the arrow keys move `index` on keydown, and the very same key's keyup
    // lands here via syncCaret. Stomping a fresh result reset the highlight
    // to the ghost default, so every ArrowDown snapped back to row 0
    // (Cliff, 2026-10-15). Functional form: no `completion` dep, and the
    // update races nothing.
    setCompletion((current) => (sameCompletionTarget(current, result) ? current : result));
  }, [isActive, completionSources, usedParamKeysAt, completionDismissed]);

  // Any change to the text — typing, an accepted suggestion, undo/redo, or the
  // model's own export landing after the debounced parse — invalidates what was
  // computed for the previous text. A programmatic replacement moves the caret
  // without firing a key or select event, so without this the ghost could stay
  // on screen for a line that no longer exists.
  useEffect(() => {
    updateCompletion(textareaRef.current);
  }, [editText, updateCompletion]);

  // Caret/selection to restore after a programmatic text rewrite (indent,
  // completion). React state is applied on the next render, so the selection
  // has to be re-applied in an effect — setting it inline would be undone by
  // the re-render overwriting `value`.
  const pendingSelectionRef = useRef<[number, number] | null>(null);

  const applyTextEdit = useCallback((edit: { text: string; start: number; end: number }) => {
    exportingRef.current = false; // a real user edit, not a model export echo
    if (ghostsShowing) {
      // `edit` was computed against the textarea's DISPLAY value (indent,
      // completion). Convert the whole thing to LIVE: the ghosts that survive
      // the edit are stripped, the caret offsets map through them. If an
      // edit swallowed a ghost's text the ghost is retired and its text is
      // live now — the strip answers both, exactly like the typing path.
      // The caret re-places through the BRIDGE, not pendingSelectionRef:
      // that ref feeds a bare setSelectionRange on the DOM, whose space is
      // DISPLAY — the bridge converts live→display on the rebuilt value.
      const strip = stripGhostsFromDisplay(edit.text, reviewGhosts, editText);
      caretBridgeRef.current = [
        displayToLiveOffsetAfterStrip(edit.text, strip.strippedDisplayLines, edit.start),
        displayToLiveOffsetAfterStrip(edit.text, strip.strippedDisplayLines, edit.end),
      ];
      setCaret(caretBridgeRef.current[0]);
      setEditText(strip.live);
      foldHandEdit(strip.live);
      useConfigStore.getState().setLiveText(activeFile, strip.live);
      return;
    }
    pendingSelectionRef.current = [edit.start, edit.end];
    // Keep the completion's caret in step with the programmatic edit: a
    // setSelectionRange fires no `select` event, so without this the next
    // suggestion is computed for the old caret position (which is why nothing
    // followed an accepted name until you typed or clicked again).
    setCaret(edit.start);
    setEditText(edit.text);
    // A Tab indent / completion accept is a HAND edit: it folds (Sir 2026-10-10).
    foldHandEdit(edit.text);
    // The typing path publishes liveText immediately (PR #36 review, L5):
    // a Tab indent or a completion accept must keep the ledger's LIVE side
    // in step too, or the chat bar and the strip count a stale buffer until
    // the debounced parse lands.
    useConfigStore.getState().setLiveText(activeFile, edit.text);
  }, [ghostsShowing, reviewGhosts, activeFile, foldHandEdit]);

  useEffect(() => {
    const pending = pendingSelectionRef.current;
    const el = textareaRef.current;
    if (!pending || !el) return;
    pendingSelectionRef.current = null;
    el.setSelectionRange(pending[0], pending[1]);
    syncLineNumbersScroll();
    // The caret moved by the accepted suggestion: show what is next (accepting a
    // param leaves the caret after `key: `, where the value default belongs).
    updateCompletion(el);
  }, [editText, syncLineNumbersScroll, updateCompletion]);

  // Clear suggestions when the file changes under us.
  useEffect(() => {
    setCompletion(null);
    setCompletionListOpen(false);
    setCompletionDismissed(null);
  }, [activeFile]);

  const acceptCompletion = useCallback((index?: number) => {
    if (!completion) return;
    const candidate = completion.candidates[index ?? completion.index];
    if (!candidate) return;
    // Ghost rows are read-only fiction (Sir 2026-10-13, Zed/VS Code law):
    // an accept anchored on a red row would edit it. The candidate list
    // computing a token on a ghost line is already the frame's fiction —
    // refuse the accept, keep the popup for the next real caret.
    const el = textareaRef.current;
    if (el && ghostsShowing && editTouchesGhost(el.value, reviewDisplay.ghostDisplayLines, el.selectionStart, el.selectionEnd)) {
      return;
    }
    // Apply against the textarea's CURRENT value, not `editText`: while
    // ghosts show the completion's context offsets were computed on the
    // DISPLAY text (updateCompletion reads el.value), so applying them to
    // the live text would splice at the wrong offset. applyTextEdit strips
    // the ghosts back out on the way to the store.
    const base = textareaRef.current?.value ?? editText;
    const applied = applyCandidate(base, completion.context, candidate);
    applyTextEdit({ text: applied.text, start: applied.caret, end: applied.caret });
    setCompletion(null);
    setCompletionListOpen(false);
    setCompletionDismissed(null);
  }, [completion, editText, applyTextEdit, ghostsShowing, reviewDisplay]);

  const dismissCompletion = useCallback(() => {
    if (completion) {
      // Same space as updateCompletion's dismissal check (the textarea's
      // DISPLAY value) — a mismatch would dismiss the wrong token's ghost.
      const el = textareaRef.current;
      const { lineIndex, column } = caretLineColumn(
        el?.value ?? editText,
        completion.context.replaceStart,
      );
      setCompletionDismissed({ line: lineIndex, column });
    }
    setCompletion(null);
    setCompletionListOpen(false);
  }, [completion, editText]);

  // Popup anchor, measured only while the list is open.
  const completionAnchor = useMemo(() => {
    if (!completionListOpen || !completion) return null;
    const el = textareaRef.current;
    // The DOM caret, not the `caret` state: that lags a render behind while typing.
    return el ? measureCaretRect(el, el.selectionStart) : null;
  }, [completionListOpen, completion, caret, editText]);

  // PR #50 A3: close handlers null these payloads while the exit animation still
  // needs them — render reads a retained copy, so a dying panel keeps its content.
  const retainedCompletion = useRef(completion);
  if (completion) retainedCompletion.current = completion;
  const completionView = completion ?? retainedCompletion.current;
  const retainedCompletionAnchor = useRef(completionAnchor);
  if (completionAnchor) retainedCompletionAnchor.current = completionAnchor;
  const completionAnchorView = completionAnchor ?? retainedCompletionAnchor.current;

  return {
    completionSources,
    usedParamKeysAt,
    updateCompletion,
    applyTextEdit,
    acceptCompletion,
    dismissCompletion,
    completionView,
    completionAnchorView,
    composingRef,
  };
}
