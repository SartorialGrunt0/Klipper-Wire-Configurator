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

export type DraftFlushOutcome = 'clean' | 'flushed' | 'parse-failed' | 'superseded' | 'no-file';

export async function flushPendingTextDraft(
  filename: string,
  deps: DraftFlushDeps,
): Promise<DraftFlushOutcome> {
  const { configFiles, liveTexts } = deps.getConfig();
  const model = configFiles[filename];
  const draft = liveTexts[filename];
  // No mirror = the editor never held this file; no model = nothing to write into.
  if (!model || draft == null) return 'no-file';
  // raw_text is what the last apply wrote; equal buffers mean the debounce
  // already applied everything (the echo case). Equality uses the store's
  // OWN buffer-ahead law (configStore textBufferIsAhead's norm: newlines +
  // trailing whitespace) — a stricter === here would flush a buffer that
  // differs from raw_text only by CRLF and push a bogus undo step for text
  // the model already holds.
  const norm = (t: string) => t.replace(/\r\n?/g, '\n').replace(/\s+$/, '');
  if (norm(draft) === norm(model.raw_text ?? '')) {
    // 'clean' also means "no outstanding text-parse error": the buffer is
    // semantically the model's own text, which parsed successfully. A stale
    // error from an earlier broken draft would otherwise block the save gate
    // and pin the banner in graph view, where nothing else clears the map.
    if ((deps.getConfig().textParseErrors ?? {})[filename] !== undefined) {
      deps.setTextParseError(filename, null);
    }
    return 'clean';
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
  // host-open while the parse was in flight — loadConfigs clears the mirror,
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