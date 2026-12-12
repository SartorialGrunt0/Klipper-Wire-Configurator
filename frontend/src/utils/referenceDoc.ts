export interface ReferenceHeading {
  level: number;
  text: string;
  id: string;
}

const HEADING_RE = /^( {0,3})(#{1,4})\s+(.*?)\s*#*\s*$/;

/**
 * Convert a heading's visible text into a stable, URL-safe anchor id.
 * Strips common markdown punctuation (backticks, emphasis, section brackets)
 * so ids like `[mcu]` become `mcu`.
 */
export function slugifyHeading(text: string): string {
  const slug = text
    .replace(/[*`[\]<>]/g, '')
    .trim()
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '-')
    .replace(/^-+|-+$/g, '');
  return slug || 'section';
}

/**
 * Extract the document's headings (h1-h4) in order, skipping anything inside
 * fenced code blocks, with duplicate-safe ids (`mcu`, `mcu-2`, ...).
 * The id sequence is deterministic and ordered; the markdown renderer assigns
 * ids with the exact same algorithm so TOC anchors always match.
 */
export function extractHeadings(markdown: string): ReferenceHeading[] {
  const headings: ReferenceHeading[] = [];
  const used = new Map<string, number>();
  let inFence = false;

  for (const rawLine of markdown.replace(/\r\n?/g, '\n').split('\n')) {
    const line = rawLine.trimEnd();
    if (line.trimStart().startsWith('```')) {
      inFence = !inFence;
      continue;
    }
    if (inFence) continue;

    const match = HEADING_RE.exec(line);
    if (!match) continue;
    const text = match[3].trim();
    if (!text) continue;

    const base = slugifyHeading(text);
    const count = (used.get(base) || 0) + 1;
    used.set(base, count);
    headings.push({ level: match[2].length, text, id: count === 1 ? base : `${base}-${count}` });
  }

  return headings;
}

/**
 * Candidate slugs for a config section name, most specific first: the full
 * name; its first word (template-object form — 'tmc2209 stepper_x' →
 * 'tmc2209'); then trailing `_segments` stripped one at a time — but ONLY
 * instance-shape tails: a strip removes one trailing segment of <=2 chars
 * or digits ('stepper_x' → 'stepper', 'extruder2' → 'extruder'). Klipper's
 * Config_Reference documents types and only some instances (`### [stepper]`
 * covers the axes; `### [tmc2209]` every driver block), so an exact heading
 * miss must try its type's heading before giving up — but a long WORD tail
 * marks a different module, and an honest null beats a wrong landing.
 */
function candidateSlugs(sectionName: string): string[] {
  const out: string[] = [];
  const add = (raw: string) => {
    const slug = slugifyHeading(raw);
    // slugifyHeading's 'section' fallback marks a slugless name; matching it
    // would land on whatever garbage heading produced one — never a candidate.
    if (slug && slug !== 'section' && !out.includes(slug)) out.push(slug);
  };
  const name = sectionName.trim();
  add(name);
  const token = name.split(/\s+/)[0] ?? '';
  add(token);
  const variants = [token];
  // trailing-digit variants ('extruder2' → 'extruder'): documented families
  // come first (extruder1 has its own heading via exact), unknown numbered
  // types fall to the family docs.
  const digitless = token.replace(/\d+$/, '');
  if (digitless && digitless !== token) {
    add(digitless);
    variants.push(digitless);
  }
  for (const v of variants) {
    const parts = v.split('_');
    for (let i = parts.length - 1; i > 0; i -= 1) {
      // Instance-shape guard: the stripped tail must itself be one short
      // segment (<=2 chars, e.g. '_x'/'_z1') or purely numeric — an
      // instance suffix. A longer WORD tail crosses into a different
      // module: 'display_status' → [display] and 'led_effect' → [led]
      // were wrong landings, not fallbacks (review round 3, 2026-12-11).
      const tail = parts.slice(i).join('_');
      if (tail.length > 2 && !/^\d+$/.test(tail)) continue;
      add(parts.slice(0, i).join('_'));
    }
  }
  return out;
}

/**
 * Find the Config_Reference heading documenting `sectionName` ('stepper_x'
 * → the '### [stepper]' heading its axes are documented under; 'stepper_z1'
 * → its own '### [stepper_z1]' heading). Exact matches always win over the
 * candidate chain (candidateSlugs); a hit is the slug itself or a purely
 * NUMERIC dedupe suffix ('bed' must never match 'bed-mesh'). Null when no
 * candidate is documented; the dialog then opens normally and its search
 * remains the fallback.
 */
export function findSectionHeading(
  sectionName: string,
  headings: readonly ReferenceHeading[],
): ReferenceHeading | null {
  for (const slug of candidateSlugs(sectionName)) {
    const hit = headings.find(
      (h) => h.id === slug || (h.id.startsWith(`${slug}-`) && /^-\d+$/.test(h.id.slice(slug.length))),
    );
    if (hit) return hit;
  }
  return null;
}
