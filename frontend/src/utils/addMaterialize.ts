import type { ConfigParam, ConfigSection, ParamSchema, SectionSchema } from '../types/config';
import { serializeSectionLines } from './sectionToText';

/**
 * THE addSection payload (#94). Five add paths (AddMenu x3, SettingsPanel x2)
 * used to hand-build near-identical literals; one of them (AddMenu's
 * hardware/mcu path) had silently diverged — it keyed the required-params
 * schema lookup on the section's FINAL type with no requested-type fallback,
 * so a lookup miss added a section with no required params while every other
 * path fell back to the requested type's schema. This helper is the payload:
 * the section's OWN schema (it may have renumbered to a variant) falling back
 * to the REQUESTED type's schema, materialized present-but-empty per #74.
 */
export function sectionDraftPayload(
  schemas: Record<string, SectionSchema | undefined>,
  draft: { sectionType: string; sectionName: string; fullHeader: string },
  requestedSchema?: SectionSchema | undefined,
  headerComments: string[] = [],
): ConfigSection {
  return {
    section_type: draft.sectionType,
    section_name: draft.sectionName,
    full_header: draft.fullHeader,
    line_number: 0,
    params: requiredEmptyParams(schemas[draft.sectionType] ?? requestedSchema),
    header_comments: headerComments,
  };
}


/**
 * Required params of a fresh section as PRESENT-BUT-EMPTY params (#74).
 *
 * The add-menu hands the new section real fields at click time so the
 * validator reports "Empty value for 'sensor_pin'" ANCHORED TO A LINE instead
 * of a location-less "missing" finding: a param that exists in the model
 * reaches a line, a param that is merely absent cannot.
 *
 * Values are deliberately `''` — do NOT default-fill. A schema default that
 * is silently written into the config is a value the user never chose, and it
 * hides the very finding materialization exists to surface.
 *
 * Intentionally pure: schema in, params out. Callers (the add entry points)
 * own the section payload; the file-text half of #74 is the rest of this file.
 */
export function requiredEmptyParams(
  schema: { params?: ParamSchema[] } | undefined,
): ConfigParam[] {
  return (schema?.params ?? [])
    .filter((p) => p.required)
    .map((p) => ({
      key: p.name,
      value: '',
      is_commented_out: false,
      comment: '',
    }));
}

/* ── #74 part 2: the TEXT half — "text materializes at click" ───────────
 *
 * The law (Sir's call, #74): a section is never in a file's MODEL without
 * also being in that file's TEXT. The add entry points put required params in
 * the model; these helpers put the same section into the file's raw text, so
 * the next validation reconstructs real line numbers instead of a line-0
 * finding the editor cannot anchor.
 *
 * All of it is pure (text in, text out). WHO applies it when is configStore's
 * pending-text-ops queue — the store owns ordering, these own the bytes.
 *
 * The line shapes are the parser's own: SECTION_RE `^\[([^\]]+)\]` and
 * PARAM_RE `^(\w+)\s*([:=])\s*...` (backend/parser/config_parser.py). An empty
 * value is written BARE (`key:`) — never `key: ` with a trailing space — so
 * `parse_config` reads it back as present with value `''`, which is exactly
 * what turns a location-less "missing" finding into an anchored
 * "Empty value for 'key'". No schema defaults are ever written here: a value
 * the user never chose would hide the very finding materialization surfaces.
 */

/** A line is a section boundary iff, ignoring a trailing CR, it is a
 *  column-0 `[header]` or `#[header]` (optionally with a trailing comment).
 *  `#*#` SAVE_CONFIG lines are NOT headers — they start with `#*`, not `#[`. */
const HEADER_LINE_RE = /^#?\[([^\]]+)\]\s*(?:[;#].*)?$/;

function headerOfLine(line: string): string | null {
  const m = HEADER_LINE_RE.exec(line.replace(/\r$/, ''));
  return m ? m[1].trim() : null;
}

function isSaveConfigLine(line: string): boolean {
  return /^#\*#/.test(line.replace(/\r$/, '').trimStart());
}

/** How many times the text carries `full_header` (active or suppressed). */
export function sectionHeaderOccurrences(text: string, fullHeader: string): number {
  let n = 0;
  for (const line of text.split('\n')) {
    if (headerOfLine(line) === fullHeader) n += 1;
  }
  return n;
}

/** The section's own text block: header line, then one line per param.
 *  No trailing newline — callers own separation.
 *  #94: the bytes come from the ONE serializer, in the #74 materialize
 *  shape (bare empty values, no `line_number` bookkeeping). */
export function sectionTextBlock(section: ConfigSection): string {
  return serializeSectionLines(section, { emptyValueBare: true, skipLineNumber: true }).join('\n');
}

/** Append `block` below `existingText`, exactly one blank line apart.
 *  Existing bytes are preserved verbatim apart from trailing whitespace
 *  (CRLF files keep their endings); an empty input yields just the section. */
export function appendSectionBlock(existingText: string, block: string): string {
  if (existingText.trim() === '') return `${block}\n`;
  // The save_config tail must STAY LAST — Klipper regenerates it and does
  // not read sections below it. The tail is the TRAILING RUN of column-0
  // `#*#` lines (the shape Klipper writes and the backend's
  // _preserved_tail_start honors); a `#*#` marker indented or mid-file is
  // an inert comment and must NOT be treated as a tail — splitting there
  // would splice config into the middle of the file.
  const cleanBlock = block.replace(/\s+$/, '');
  const lines = existingText.split('\n');
  let tailStart = -1;
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i].replace(/\r$/, '');
    if (line.trim() === '') continue;
    if (/^#\*#/.test(line)) { tailStart = i; continue; }
    break;
  }
  if (tailStart === -1) return `${existingText.replace(/\s+$/, '')}\n\n${cleanBlock}\n`;
  // Match the file's own EOL for the inserted separators (the doc-law:
  // appended text never rewrites the bytes it did not have to touch).
  const eol = /\r\n/.test(existingText) ? '\r\n' : '\n';
  const head = lines.slice(0, tailStart).join('\n').replace(/\s+$/, '');
  const tail = lines.slice(tailStart).join('\n').replace(/\s+$/, '');
  return `${head === '' ? '' : `${head}${eol}${eol}`}${cleanBlock}${eol}${eol}${tail}${eol}`;
}

/** The file text for `existingText` plus `section` appended. Pure. */
export function materializeFileText(existingText: string, section: ConfigSection): string {
  return appendSectionBlock(existingText, sectionTextBlock(section));
}

/** [startIndex, endIndex) of the first block carrying `fullHeader`: from the
 *  header line through its last non-blank line, stopping at the next header
 *  (or the SAVE_CONFIG tail). -1 when the text never carried it. */
function sectionBlockRange(lines: string[], fullHeader: string): [number, number] {
  let start = -1;
  for (let i = 0; i < lines.length; i += 1) {
    if (headerOfLine(lines[i]) === fullHeader) {
      start = i;
      break;
    }
  }
  if (start === -1) return [-1, -1];
  let end = start + 1;
  while (end < lines.length && headerOfLine(lines[end]) === null && !isSaveConfigLine(lines[end])) {
    end += 1;
  }
  while (end - 1 > start && lines[end - 1].trim() === '') end -= 1;
  return [start, end];
}

function joinLines(lines: string[]): string {
  const body = lines.join('\n');
  if (body.trim() === '') return '';
  return `${body.replace(/\s+$/, '')}\n`;
}

/** Remove the first block carrying `fullHeader` (header + its params). The
 *  blank-line separator it took with it is not doubled up. A header the text
 *  never carried returns the input untouched. */
export function removeSectionFromText(text: string, fullHeader: string): string {
  return spliceSection(text, fullHeader, null);
}

/** Replace the first block carrying `fullHeader` with `block`, in place.
 *  A header the text never carried returns the input untouched (callers who
 *  mean "create it" go through `materializeFileText`). */
export function replaceSectionInText(text: string, fullHeader: string, block: string): string {
  return spliceSection(text, fullHeader, block.replace(/\s+$/, '').split('\n'));
}

/** Cut the block for `fullHeader` out of `text` and (when `blockLines` is
 *  non-null) put a replacement block in its place, preserving the single
 *  blank-line separation between sections. */
function spliceSection(text: string, fullHeader: string, blockLines: string[] | null): string {
  const lines = text.split('\n');
  const [start, end] = sectionBlockRange(lines, fullHeader);
  if (start === -1) return text;
  // The blank lines that trailed the block are ITS separator, not the next
  // section's — consume them, then re-establish exactly one blank line.
  let after = end;
  while (after < lines.length && lines[after].trim() === '') after += 1;
  const hasAfter = after < lines.length;
  const needsSeparator = blockLines !== null && hasAfter
    && (start === 0 || lines[start - 1].trim() !== '');
  const head = blockLines === null ? lines.slice(0, start) : [...lines.slice(0, start), ...blockLines];
  return joinLines([...head, ...(needsSeparator ? [''] : []), ...lines.slice(after)]);
}

