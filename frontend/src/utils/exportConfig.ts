/**
 * Config text export helpers — one implementation shared by every dialog
 * and the text editor that needs a file's serialized text.
 *
 * The backend exporter is the single source of truth (comments, whitespace
 * and `#*#` markers survive). The fallback variant exists only for the text
 * editor, whose offline re-serialization warns that applying may normalize
 * formatting.
 *
 * #90: THE SEAM OWNS THE #74 FLUSH. A section can sit in a file's MODEL
 * before its TEXT (the op queues while an editor buffer or the file's text
 * is ahead of it). Anything that serializes file text must serialize the
 * TEXT half, so draining that queue lives here, ahead of every export — a
 * call site cannot forget the flush because there is no flush left to
 * remember. On a clean file both helpers are a pass-through by reference.
 */
import * as api from '../services/api';
import { useConfigStore } from '../stores/configStore';
import type { ConfigFile } from '../types/config';

/** Drain `cf`'s queued text ops (#74), then return the file to serialize.
 *
 * When the store knows the file, the STORE's current entry is what ships:
 * callers hand around hook snapshots, and a snapshot must not export a
 * text the store has already moved past. A file the store has never seen
 * (a ghost, a freshly-parsed import) passes through untouched — its queue
 * is empty by construction. While an editor buffer is ahead, the flush is
 * a deliberate no-op (#74's law): the queue survives and the settled text
 * ships, so exporting can neither ship a text that lies nor eat the queue.
 */
function configForExport(cf: ConfigFile): ConfigFile {
  if ((useConfigStore.getState().pendingTextOps[cf.filename]?.length ?? 0) > 0) {
    useConfigStore.getState().flushPendingTextOps(cf.filename);
  }
  return useConfigStore.getState().configFiles[cf.filename] ?? cf;
}

/** Export one config via the backend; errors propagate to the caller. */
export async function exportConfigText(cf: ConfigFile): Promise<string> {
  return api.exportConfig(configForExport(cf));
}

/**
 * Export one config, falling back to offline re-serialization when the
 * backend is unreachable. `usedFallback` tells the caller that applying may
 * normalize formatting. The fallback path serializes the same flushed file
 * as the backend path — offline must not be allowed to ship a text that
 * disagrees with its model either.
 */
export async function exportConfigTextWithFallback(
  cf: ConfigFile | undefined,
  fallback: (cf: ConfigFile) => string,
): Promise<{ text: string; usedFallback: boolean }> {
  if (!cf) return { text: '', usedFallback: false };
  const ready = configForExport(cf);
  try {
    return { text: await api.exportConfig(ready), usedFallback: false };
  } catch {
    return { text: fallback(ready), usedFallback: true };
  }
}
