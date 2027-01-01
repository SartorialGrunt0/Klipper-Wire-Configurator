/**
 * useEditorFindReplace — the text editor's search/replace cluster, moved
 * verbatim from TextEditor.tsx (LF-F5 move-only split).
 *
 * Move-only contract: every memo, callback and dep array below is
 * byte-identical to the originals (modulo import/return plumbing). The
 * panel state (showSearch, showReplace, searchQuery, replaceQuery, matchCase,
 * wholeWord, replaceScope, selectedResult, confirmReplace, replaceNotice) and
 * the two effects that consume it (focus-on-open, the window Ctrl+F/H
 * shortcut) stay in TextEditor at their original declaration positions: the
 * focus effect sits mid-stream between the caret effects and the Ctrl+F
 * effect sits between the G5-restore and context-menu effects, and moving
 * either would change the component's global effect order. They take the
 * state the hook does not own and keep firing in exactly the old sequence.
 */
import { useMemo } from 'react';
import * as api from '../services/api';
import { useGraphStore } from '../stores/graphStore';
import { useConfigStore } from '../stores/configStore';
import { foldExternalEdit } from '../services/reviewEngine';
import { findHits, replaceAll, replaceOne, countHits } from '../utils/findReplace';

export interface SearchResult {
  file: string;
  line: number;
  lineText: string;
  matchStart: number;
  matchEnd: number;
}

export interface ReplacePlan {
  perFile: Array<{ file: string; count: number }>;
  hitCount: number;
}

export interface EditorFindReplaceParams {
  activeFile: string;
  configFiles: Record<string, { raw_text?: string }>;
  textForFile: (fn: string) => string;
  searchQuery: string;
  setShowSearch: (value: boolean | ((prev: boolean) => boolean)) => void;
  setSearchQuery: (value: string) => void;
  replaceQuery: string;
  matchCase: boolean;
  wholeWord: boolean;
  replaceScope: 'file' | 'all';
  selectedResult: number | null;
  setSelectedResult: (value: number | null | ((prev: number | null) => number | null)) => void;
  confirmReplace: ReplacePlan | null;
  setConfirmReplace: (value: ReplacePlan | null) => void;
  setReplaceNotice: (value: string | null) => void;
  requestLineJump: (file: string, line: number) => void;
  revalidateAll: () => Promise<unknown> | void;
  updateConfigFile: (file: string, config: import('../types/config').ConfigFile) => void;
  setTextParseError: (file: string, error: string | null) => void;
  handleTextChange: (newText: string) => void;
  setEditText: (text: string) => void;
  ghostsShowing: boolean;
  textareaRef: React.RefObject<HTMLTextAreaElement | null>;
  exportingRef: React.RefObject<boolean>;
  bridgeCaretFromDom: (el: HTMLTextAreaElement) => void;
  foldHandEdit: (newLive: string) => void;
}

export function useEditorFindReplace(params: EditorFindReplaceParams) {
  const {
    activeFile,
    configFiles,
    textForFile,
    searchQuery,
    setShowSearch,
    setSearchQuery,
    replaceQuery,
    matchCase,
    wholeWord,
    replaceScope,
    selectedResult,
    setSelectedResult,
    confirmReplace,
    setConfirmReplace,
    setReplaceNotice,
    requestLineJump,
    revalidateAll,
    updateConfigFile,
    setTextParseError,
    handleTextChange,
    setEditText,
    ghostsShowing,
    textareaRef,
    exportingRef,
    bridgeCaretFromDom,
    foldHandEdit,
  } = params;

  // Text the search/replace acts on (the active file's live textarea text once
  // it belongs to that file, otherwise the stored text).
  const scopedTexts = useMemo((): Record<string, string> => {
    const files = replaceScope === 'all' ? Object.keys(configFiles) : [activeFile];
    const out: Record<string, string> = {};
    for (const fn of files) {
      if (!fn) continue;
      out[fn] = textForFile(fn);
    }
    return out;
  }, [replaceScope, configFiles, activeFile, textForFile]);

  const findOptions = useMemo(
    () => ({ caseSensitive: matchCase, wholeWord }),
    [matchCase, wholeWord],
  );

  // Search results across the scope. Every occurrence on a line is its own row
  // (the previous implementation reported the first match per line only).
  const searchResults = useMemo((): SearchResult[] => {
    if (!searchQuery.trim()) return [];
    const results: SearchResult[] = [];
    for (const [fn, fileText] of Object.entries(scopedTexts)) {
      const lines = fileText.split('\n');
      for (const hit of findHits(fileText, searchQuery, findOptions)) {
        results.push({
          file: fn,
          line: hit.line,
          lineText: lines[hit.line - 1] ?? '',
          matchStart: hit.start,
          matchEnd: hit.end,
        });
        if (results.length >= 200) return results;
      }
    }
    return results;
  }, [searchQuery, scopedTexts, findOptions]);

  const handleSearchResultClick = (file: string, line: number) => {
    // Same routing as the tree: a cross-file hit must switch files and wait
    // for the export before jumping. The old setActiveFile + setTimeout(0)
    // could land the jump on the previous file's text while the new file's
    // export was still in flight (same class as the tree-row bug,
    // Cliff, 2026-10-10).
    requestLineJump(file, line);
  };

  // Write replaced text back through the same paths a normal edit takes: the
  // active file rides the debounced parse → store → graph pipeline, other files
  // are parsed up front and applied directly (never written blind).
  const applyReplacedText = async (file: string, nextText: string): Promise<boolean> => {
    if (file === activeFile) {
      if (ghostsShowing) {
        // `nextText` is LIVE (search ran on the live text), but the
        // ghost-mode handleTextChange expects the textarea's DISPLAY value
        // and strips ghosts out of it — feeding live through the strip would
        // retire every ghost only because its text coincidentally vanished,
        // and would map the caret in the wrong space. Write the live text
        // directly; the display rebuilds from the new ghosts (the replaced
        // run may itself dissolve — a replacement back to frame text nets
        // to zero). Keep the caret where the reader has it.
        const el = textareaRef.current;
        if (el) bridgeCaretFromDom(el);
        exportingRef.current = false;
        setEditText(nextText);
        foldHandEdit(nextText); // a search/replace is a HAND edit (Sir 2026-10-10)
        useConfigStore.getState().setLiveText(activeFile, nextText);
        return true;
      }
      handleTextChange(nextText);
      return true;
    }
    try {
      const result = await api.parseConfigText(nextText, file);
      // Fold BEFORE the store update: foldExternalEdit baselines on the
      // ledger's CURRENT live for this file, and updateConfigFile would
      // overwrite raw_text with nextText first, making the fold a no-op.
      foldExternalEdit(file, nextText);
      updateConfigFile(file, { ...result.config, raw_text: nextText });
      // Mirror law (R3-F2): a cross-file Replace All is the live side of this
      // file's text whether or not it has a review frame — foldExternalEdit
      // early-returns without one, so without this publish a previously-
      // viewed file's mirror would lag the replacement and the save-path
      // flush would revert it (silent loss of a multi-file replace).
      {
        const st = useConfigStore.getState();
        if (file in st.liveTexts) st.setLiveText(file, nextText);
      }
      setTextParseError(file, null);
      return true;
    } catch {
      return false;
    }
  };

  const handleReplaceCurrent = () => {
    if (!searchQuery) return;
    const target = searchResults[selectedResult ?? 0];
    if (!target) return;
    const source = scopedTexts[target.file] ?? '';
    const result = replaceOne(source, searchQuery, replaceQuery, findOptions, {
      line: target.line,
      start: target.matchStart,
      end: target.matchEnd,
    });
    if (result.count === 0) {
      setReplaceNotice('That match moved — search again.');
      return;
    }
    // Replace-Current can target ANY scoped file (target.file), exactly
    // like Replace All's batch — which arms once. One action, one undo
    // point (#103 law symmetry; the R3 mirror co-write in
    // applyReplacedText covers the non-active branch).
    useGraphStore.getState().pushHistory();
    void applyReplacedText(target.file, result.text).then((ok) => {
      setReplaceNotice(
        ok
          ? `Replaced 1 match in ${target.file}.`
          : `Could not parse ${target.file} — nothing was changed.`,
      );
    });
  };

  const handleReplaceAllRequest = () => {
    if (!searchQuery) return;
    const perFile = Object.entries(scopedTexts)
      .map(([file, text]) => ({ file, count: countHits(text, searchQuery, findOptions) }))
      .filter((entry) => entry.count > 0);
    const hitCount = perFile.reduce((sum, entry) => sum + entry.count, 0);
    if (hitCount === 0) {
      setReplaceNotice('No matches to replace.');
      return;
    }
    setConfirmReplace({ perFile, hitCount });
  };

  const applyReplaceAll = async () => {
    const plan = confirmReplace;
    setConfirmReplace(null);
    if (!plan || !searchQuery) return;

    // One undo entry for the batch: Replace All is a single user action.
    useGraphStore.getState().pushHistory();
    let replaced = 0;
    const failed: string[] = [];
    for (const entry of plan.perFile) {
      const source = scopedTexts[entry.file] ?? '';
      const result = replaceAll(source, searchQuery, replaceQuery, findOptions);
      replaced += result.count;
      const ok = await applyReplacedText(entry.file, result.text);
      if (!ok) failed.push(entry.file);
    }
    // Project-level revalidation so cross-file findings survive the rewrite.
    void revalidateAll();
    setSelectedResult(null);
    setReplaceNotice(
      `Replaced ${replaced} match${replaced === 1 ? '' : 'es'} in ${plan.perFile.length} file${
        plan.perFile.length === 1 ? '' : 's'
      }.${failed.length ? ` Could not parse: ${failed.join(', ')}.` : ''}`,
    );
  };

  const toggleSearch = () => {
    setShowSearch((prev) => {
      if (prev) setSearchQuery('');
      return !prev;
    });
  };

  return {
    scopedTexts,
    findOptions,
    searchResults,
    toggleSearch,
    handleSearchResultClick,
    handleReplaceCurrent,
    handleReplaceAllRequest,
    applyReplaceAll,
  };
}
