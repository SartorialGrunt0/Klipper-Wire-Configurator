import type { ConfigParam } from '../types/config';

/** Serialize a parsed config section back to Klipper config text. */
export function sectionToText(section: { full_header: string; params: ConfigParam[] }): string {
  // Detect suppressed sections: all non-comment params are commented out
  const realParams = section.params.filter((p) => p.key !== '_comment_');
  const isSuppressed = realParams.length > 0 && realParams.every((p) => p.is_commented_out);
  let text = isSuppressed ? `#[${section.full_header}]\n` : `[${section.full_header}]\n`;
  for (const param of section.params) {
    // _comment_ pseudo-params are standalone comment lines — emit as-is
    if (param.key === '_comment_') {
      text += param.value + '\n';
      continue;
    }
    const prefix = param.is_commented_out ? '#' : '';
    if (param.value.includes('\n')) {
      text += `${prefix}${param.key}:\n`;
      for (const line of param.value.split('\n')) {
        text += `${prefix}    ${line}\n`;
      }
    } else {
      text += `${prefix}${param.key}: ${param.value}`;
      if (param.comment) text += `   # ${param.comment}`;
      text += '\n';
    }
  }
  return text;
}
