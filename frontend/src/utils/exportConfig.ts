/**
 * Config text export helpers — one implementation shared by every dialog
 * and the text editor that needs a file's serialized text.
 *
 * The backend exporter is the single source of truth (comments, whitespace
 * and `#*#` markers survive). The fallback variant exists only for the text
 * editor, whose offline re-serialization warns that applying may normalize
 * formatting.
 */
import * as api from '../services/api';
import type { ConfigFile } from '../types/config';

/** Export one config via the backend; errors propagate to the caller. */
export async function exportConfigText(cf: ConfigFile): Promise<string> {
  return api.exportConfig(cf);
}

/**
 * Export one config, falling back to offline re-serialization when the
 * backend is unreachable. `usedFallback` tells the caller that applying may
 * normalize formatting.
 */
export async function exportConfigTextWithFallback(
  cf: ConfigFile | undefined,
  fallback: (cf: ConfigFile) => string,
): Promise<{ text: string; usedFallback: boolean }> {
  if (!cf) return { text: '', usedFallback: false };
  try {
    return { text: await api.exportConfig(cf), usedFallback: false };
  } catch {
    return { text: fallback(cf), usedFallback: true };
  }
}
