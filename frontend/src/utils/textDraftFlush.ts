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

export interface DraftFlushDeps {
  /** api.parseConfigText — injectable for tests, mirroring graphConfigSync's deps idiom. */
  parseConfigText: (text: string, filename: string) => Promise<{ config: ConfigFile }>;
  getConfig: () => {
    configFiles: Record<string, ConfigFile>;
    liveTexts: Record<string, string>;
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
  // already applied everything (the echo case).
  if (draft === (model.raw_text ?? '')) return 'clean';

  let parsed: { config: ConfigFile };
  try {
    parsed = await deps.parseConfigText(draft, filename);
  } catch (err) {
    // Hold the last-good model (the debounce's law) — but never silently:
    // the banner + save gate read textParseErrors.
    deps.setTextParseError(
      filename,
      err instanceof Error && err.message ? err.message : 'Unsaved editor text could not be parsed.',
    );
    return 'parse-failed';
  }

  // The buffer may have moved during the round-trip (user returned and
  // typed); that draft owns the model now — do not clobber it.
  if ((deps.getConfig().liveTexts[filename] ?? null) !== draft) return 'superseded';

  deps.pushHistory();
  deps.setTextParseError(filename, null);
  deps.updateConfigFile(filename, { ...parsed.config, raw_text: draft });
  deps.syncGraph(filename);
  return 'flushed';
}
