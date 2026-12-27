/**
 * Offline re-serialization of a parsed config back to Klipper text — the
 * fallback used by `exportConfigTextWithFallback` when the backend exporter
 * is unreachable (the backend export is the source of truth; this path may
 * normalize comments and whitespace).
 */
export function configToText(config: { header_comments: string[]; includes: string[]; sections: Array<{ section_type: string; full_header: string; is_commented_out?: boolean; params: Array<{ key: string; value: string; comment: string; is_commented_out: boolean }> }> }): string {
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
    // Detect suppressed sections: section-level flag or all non-comment params commented out
    const realParams = sec.params.filter((p: { key: string }) => p.key !== '_comment_');
    const isSuppressed = sec.is_commented_out || (realParams.length > 0 && realParams.every((p: { is_commented_out: boolean }) => p.is_commented_out));
    lines.push(isSuppressed ? `#[${sec.full_header}]` : `[${sec.full_header}]`);
    for (const p of sec.params) {
      // _comment_ pseudo-params are standalone comment lines — emit as-is
      if (p.key === '_comment_') {
        lines.push(p.value);
        continue;
      }
      const prefix = p.is_commented_out ? '#' : '';
      const comment = p.comment ? `   # ${p.comment}` : '';
      if (p.value.includes('\n')) {
        const parts = p.value.split('\n');
        lines.push(`${prefix}${p.key}: ${parts[0]}`);
        for (const part of parts.slice(1)) {
          lines.push(`${prefix}    ${part}`);
        }
      } else {
        lines.push(`${prefix}${p.key}: ${p.value}${comment}`);
      }
    }
    lines.push('');
  }

  return lines.join('\n');
}
