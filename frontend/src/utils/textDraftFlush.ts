/**
 * Flush a pending editor draft into the config model (Sir 2026-12, the
 * "switch to graph view quickly and the edit is silently discarded" bug).
 *
 * The text view applies typed edits through a debounced parse (~800ms).
 * Leaving the text view — or switching files inside it — tears down that
 * effect before it fires, so anything typed in the window never reaches the
 * model: the graph view, validation, and save all read the stale config and
 * the edit looks silently discarded. The editor's buffer is mirrored into
 * the store on every keystroke (`liveTexts`), so the flush needs no
 * component bookkeeping: mirror vs raw_text tells us whether an apply is
 * outstanding, and the write mirrors the debounced path exactly
 * (history, then model with raw_text = the draft, then graph sync).
 *
 * Three outcomes for a mirrored buffer, by how far the buffers differ (L3):
 * strictly equal → 'clean' (nothing outstanding); norm-equal but different →
 * 'whitespace-synced' (the buffer's exact bytes land in the model, NO history
 * entry, since whitespace is not undo-worthy); otherwise → 'flushed' (parse,
 * history, write, graph sync). Skipping the middle case used to be 'clean',
 * which left whitespace-only edits invisible to the model until some later
 * keystroke forced a real flush.
 */
import type { ConfigFile } from '../types/config';
import { errorMessage } from './errorMessage';

export interface DraftFlushDeps {
  /** api.parseConfigText — injectable for tests, mirroring graphConfigSync's deps idiom. */
  parseConfigText: (text: string, filename: string) => Promise<{ config: ConfigFile }>;
  getConfig: () => {
    configFiles: Record<string, ConfigFile>;
    liveTexts: Record<string, string>;
    textParseErrors?: Record<string, string>;
  };
  pushHistory: () => void;
  updateConfigFile: (filename: string, cf: ConfigFile) => void;
  syncGraph: (filename: string) => void;
  setTextParseError: (filename: string, error: string | null) => void;
}

export type DraftFlushOutcome =
  | 'clean'
  | 'whitespace-synced'
  | 'flushed'
  | 'parse-failed'
  | 'superseded'
  | 'no-file';

export async function flushPendingTextDraft(
  filename: string,
  deps: DraftFlushDeps,
): Promise<DraftFlushOutcome> {
  const state = deps.getConfig();
  const model = state.configFiles[filename];
  const draft = state.liveTexts[filename];
  // No mirror = the editor never held this file; no model = nothing to write into.
  if (!model || draft == null) return 'no-file';
  // raw_text is what the last apply wrote; equal buffers mean the debounce
  // already applied everything (the echo case). The norm (the store's OWN
  // buffer-ahead law, configStore textBufferIsAhead: newlines + trailing
  // whitespace) still decides whether anything is OUTSTANDING, but it no longer
  // decides what gets written: inside the norm-equal branch, a strict === picks
  // between the true no-op and a churnless verbatim sync (L3). Norm-equal-but-
  // different text must never be pushed through the flushing path either — that
  // would hand the user a bogus undo step for text the model already holds.
  const norm = (t: string) => t.replace(/\r\n?/g, '\n').replace(/\s+$/, '');
  const rawText = model.raw_text ?? '';
  if (norm(draft) === norm(rawText)) {
    // 'clean' also means "no outstanding text-parse error": the buffer is
    // semantically the model's own text, which parsed successfully. A stale
    // error from an earlier broken draft would otherwise block the save gate
    // and pin the banner in graph view, where nothing else clears the map.
    const clearStaleParseError = () => {
      if ((state.textParseErrors ?? {})[filename] != null) {
        deps.setTextParseError(filename, null);
      }
    };
    if (draft === rawText) {
      clearStaleParseError();
      return 'clean';
    }
    // Ledger L3: norm-equal but STRICTLY different used to be returned as
    // 'clean', so a whitespace-only edit never reached the model — the file on
    // disk and raw_text kept the old text until some unrelated later keystroke
    // made the buffers differ for real and dragged the whitespace along (the
    // whitespace lottery). The two laws the norm-test conflated are now split:
    // strict equality is the real no-op above; here the buffer's EXACT bytes
    // are synced into the model. Still no parse round-trip (a norm-equal buffer
    // cannot describe anything the model's sections do not already agree with,
    // and a parse could only add a failure mode to text we know is good), and
    // deliberately NO pushHistory: whitespace-only sync is not an undo-worthy
    // edit, so the no-churn law that motivated the norm-test survives intact —
    // a view switch never grows the undo stack for text the model already
    // semantically holds. The write is VERBATIM, which makes the next flush of an untouched buffer strict-
    // equal: the path converges and can never re-arm.
    clearStaleParseError();
    deps.updateConfigFile(filename, { ...model, raw_text: draft });
    // NO graph sync here (review R1-F7): the sections are UNCHANGED by
    // construction (norm-equal means only EOL style / buffer-end whitespace
    // moved, so no line_number shifts), yet a sync over a drifted canvas
    // would mutate cards with no history entry — un-undoable churn under a
    // no-churn label. The next real sync converges.
    return 'whitespace-synced';
  }

  let parsed: { config: ConfigFile };
  try {
    parsed = await deps.parseConfigText(draft, filename);
  } catch (err) {
    // Hold the last-good model (the debounce's law) — but never silently:
    // the banner + save gate read textParseErrors. Same surface as the
    // debounce's catch (errorMessage) so fetch-shaped rejections reach the
    // banner with the shared fallback, not a raw rejection string.
    deps.setTextParseError(filename, errorMessage(err, 'Unable to parse configuration text.'));
    return 'parse-failed';
  }

  // The buffer may have moved during the round-trip (user returned and
  // typed), or the MODEL may have been replaced outright (project load /
  // host-open while the parse was in flight — loadProjectIntoStores clears the mirror,
  // but a slower path can land the parse before anything notices). Either
  // way the newer owner wins; do not clobber it with parse(draft).
  const after = deps.getConfig();
  if (after.configFiles[filename] !== model) return 'superseded';
  if ((after.liveTexts[filename] ?? null) !== draft) return 'superseded';

  deps.pushHistory();
  deps.setTextParseError(filename, null);
  deps.updateConfigFile(filename, { ...parsed.config, raw_text: draft });
  deps.syncGraph(filename);
  return 'flushed';
}

/**
 * Activation echo law (PR #82 review, L1/L2): the model may have been
 * written — by the debounced apply OR by flushPendingTextDraft while the
 * view was inactive — and the next activation's export effect must not
 * re-export over the textarea (exportConfigText normalizes; overwriting the
 * verbatim raw_text loses formatting the user typed).
 *
 * Deliberately STATE-based, not a ref flag: a flag set from the flush's
 * async `.then` lands after the leave commit, where the export effect can
 * never consume it while inactive — it is then spent by an unrelated LATER
 * export run, silently reverting whatever changed while away (view switch)
 * or writing the previous file's text into the next one (file switch). This
 * predicate reads current state instead: redundant exactly when the
 * textarea already holds this file's persisted text verbatim, so it can
 * never be consumed by the wrong run.
 */
export function activationExportIsRedundant(
  model: ConfigFile | undefined,
  editText: string,
  editTextFile: string,
  activeFile: string,
): boolean {
  if (model === undefined) return false;
  const raw = model.raw_text;
  // raw_text must be a NON-EMPTY verbatim string: a model carrying sections
  // with an empty raw_text (graph-side adds before text materialization)
  // still needs its export to reach the textarea.
  return typeof raw === 'string' && raw !== '' && editTextFile === activeFile && editText === raw;
}
