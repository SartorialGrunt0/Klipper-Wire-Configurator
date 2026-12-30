import type { ConfigFile, ConfigSection } from '@/types/config';
import { sectionMatchesAnyLine } from './graphSectionIdentity';

export interface ResolvedSection {
  section: ConfigSection;
  filename: string;
}

/**
 * Resolve a section by (header, file?, line?).
 *
 * Matching is the shared any-line rule (sectionMatchesAnyLine): header
 * verbatim, and the reference line binds only when it carries a real line
 * number — null/undefined/0 mean ANY line. One pass, no "exact line first,
 * header alone second" fallback: a known-but-wrong line is a miss, not a
 * retry (the old comment here described a law the code never had).
 *
 * When a config file is carried, that file is authoritative: if it has no
 * match, return null — never fall through to a duplicate header in another
 * file (that is the bug this util fixes). Cross-file search happens only
 * when NO file is carried (legacy behavior).
 *
 * Returns null when nothing matches.
 */
export function resolveSection(
  configFiles: Record<string, ConfigFile>,
  header: string | null,
  configFile?: string | null,
  lineNumber?: number | null,
): ResolvedSection | null {
  if (!header) return null;

  if (configFile) {
    const cf = configFiles[configFile];
    if (!cf) return null;
    const found = cf.sections.find((s) => sectionMatchesAnyLine(s, header, lineNumber));
    if (found) return { section: found, filename: configFile };
    return null;
  }

  // Fallback: search across all config files (legacy behavior)
  for (const [filename, cf] of Object.entries(configFiles)) {
    const found = cf.sections.find((s) => sectionMatchesAnyLine(s, header, lineNumber));
    if (found) return { section: found, filename };
  }
  return null;
}
