import type { ConfigParam } from '../types/config';

/** A section as the serializer needs it (both ConfigSection and the parsed
 *  export-model shapes satisfy this). */
export interface SectionTextLike {
  full_header: string;
  params: ConfigParam[];
  is_commented_out?: boolean;
}

export interface SectionTextOptions {
  /** Write an empty value BARE (`key:`) instead of `key: ` — the #74
   *  materialize shape, which must parse back as present-with-empty-value. */
  emptyValueBare?: boolean;
  /** Drop the `line_number` bookkeeping param (not Klipper content). */
  skipLineNumber?: boolean;
}

const INDENT = '    ';

/**
 * THE section→text serializer (#94). `sectionToText`, `configToText`'s
 * section loop and `addMaterialize.sectionTextBlock` all delegate here —
 * before that they were three writers of the same shape that had already
 * drifted apart (multi-line head style, comment retention, suppression
 * detection, separator style). Line shapes mirror the backend writer
 * (`config_writer._format_param`), which the parser round-trips:
 *   - header `#`-commented when suppressed (section flag OR every real
 *     param commented);
 *   - multi-line values keep their first line on the key line, continuations
 *     are 4-space indented, and every line of a commented param carries the
 *     `#` prefix;
 *   - a param's inline comment rides the head line, also for multi-line
 *     values;
 *   - a param keeps its original `:`/`=` separator style.
 */
export function serializeSectionLines(section: SectionTextLike, opts: SectionTextOptions = {}): string[] {
  const realParams = section.params.filter((p) => p.key !== '_comment_');
  const isSuppressed = !!section.is_commented_out
    || (realParams.length > 0 && realParams.every((p) => p.is_commented_out));
  const lines: string[] = [`${isSuppressed ? '#' : ''}[${section.full_header}]`];
  for (const param of section.params) {
    // _comment_ pseudo-params are standalone comment lines — emit as-is
    if (param.key === '_comment_') {
      lines.push(param.value);
      continue;
    }
    // `line_number` is parse bookkeeping some loaders carry as a param.
    if (opts.skipLineNumber && param.key === 'line_number') continue;
    const prefix = param.is_commented_out ? '#' : '';
    const sep = (param.separator ?? ':') === '=' ? ' =' : ':';
    const comment = param.comment ? `   # ${param.comment}` : '';
    const head = `${prefix}${param.key}${sep}`;
    const valueLines = param.value.split('\n');
    if (valueLines.length === 1 && param.value === '') {
      // Empty value: bare (materialize) or with the separator's space (export).
      lines.push(`${head}${opts.emptyValueBare ? '' : ' '}${comment}`);
    } else {
      const first = valueLines[0].trim() === '' ? '' : ` ${valueLines[0]}`;
      lines.push(head + first + comment);
      for (const cont of valueLines.slice(1)) {
        // A blank continuation stays blank (under a commented param just the
        // bare '#') — never whitespace-only bytes.
        lines.push(cont.trim() === '' ? prefix : `${prefix}${INDENT}${cont}`);
      }
    }
  }
  return lines;
}

/** Serialize a parsed config section back to Klipper config text (newline
 *  terminated). Thin wrapper over the ONE serializer, default shapes. */
export function sectionToText(section: SectionTextLike): string {
  return serializeSectionLines(section).join('\n') + '\n';
}
