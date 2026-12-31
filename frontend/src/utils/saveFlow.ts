/**
 * Save-flow draft flush (Ledger L2, #100): text typed inside the editor's
 * ~800ms parse debounce lives only in the store's per-keystroke mirror
 * (`liveTexts`) — the MODEL it serializes into waits for the debounce timer.
 * Save composes its payload from the model, so a Save that beats the timer
 * shipped a file without the keystrokes the user just typed (and a tab close
 * lost them outright). The graph-view twin of this bug was fixed in PR #83 by
 * `flushPendingTextDraft` on view-leave; this module applies the same flush
 * to the save path so nothing typed is ever missing from what gets written.
 *
 * No editor registry is needed: the flush reads the store's buffer mirror,
 * which the editor updates on every keystroke (including the active
 * editor's buffer), and `flushPendingTextDraft` short-circuits clean or
 * unknown files at zero cost (norm-equal buffers take the churnless sync,
 * never a parse) — so iterating `liveTexts` keys covers every editor with a
 * pending draft, mounted or not.
 *
 * Sequential on purpose: each flush pushes a history entry before writing,
 * and parallel flushes would interleave (undo would capture half the
 * project). Parse failures are NOT thrown here — the flush routes them to
 * `textParseErrors`, and the save gate consumes that map to hard-block the
 * save (ApplyDialog's existing last-good block), matching the debounce's law.
 */
import * as api from '../services/api';
import { useConfigStore } from '../stores/configStore';
import { useGraphStore } from '../stores/graphStore';
import { flushPendingTextDraft } from './textDraftFlush';

/** Await the draft flush for every file whose editor buffer is mirrored in
 *  the store. Call it BEFORE composing any save payload. */
export async function flushDraftsBeforeSave(): Promise<void> {
  for (const filename of Object.keys(useConfigStore.getState().liveTexts)) {
    await flushPendingTextDraft(filename, {
      parseConfigText: (text, file) => api.parseConfigText(text, file),
      getConfig: () => {
        const s = useConfigStore.getState();
        return { configFiles: s.configFiles, liveTexts: s.liveTexts, textParseErrors: s.textParseErrors };
      },
      pushHistory: () => useGraphStore.getState().pushHistory(),
      updateConfigFile: (file, cf) => useConfigStore.getState().updateConfigFile(file, cf),
      syncGraph: (file) => useGraphStore.getState().syncGraphWithConfig(file),
      setTextParseError: (file, error) => useConfigStore.getState().setTextParseError(file, error),
    });
  }
}
