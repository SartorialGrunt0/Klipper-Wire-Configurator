import { serializeSectionLines } from './sectionToText';

/**
 * Offline re-serialization of a parsed config back to Klipper text — the
 * fallback used by `exportConfigTextWithFallback` when the backend exporter
 * is unreachable (the backend export is the source of truth; this path may
 * normalize comments and whitespace).
 *
 * Since #94 the per-section bytes come from the ONE serializer
 * (`serializeSectionLines`); this owns only the file-level shape (header
 * comments, include lines, blank-line separation).
 */
export function configToText(config: { header_comments: string[]; includes: string[]; sections: Array<{ section_type: string; full_header: string; is_commented_out?: boolean; params: Array<{ key: string; value: string; comment: string; is_commented_out: boolean; separator?: string }> }> }): string {
  let lines: string[] = [];

  for (const c of config.header_comments) {
    lines.push(c);
  }
  if (config.header_comments.length) lines.push('');

  for (const inc of config.includes) {
    lines.push(`[include ${inc}]`);
  }
  if (config.includes.length) lines.push('');

  for (const sec of config.sections) {
    if (sec.section_type === 'include') continue;
    lines.push(...serializeSectionLines(sec));
    lines.push('');
  }

  return lines.join('\n');
}
