/**
 * Section identity + matching primitives (LF-F4 split out of
 * stores/graphStore.ts; sectionIdentity was previously exported FROM the store
 * and imported by utils/layoutPersistence.ts, which now imports it here).
 *
 * A section is identified by its full header plus the line it was parsed from;
 * line 0 (or absent) means "any instance of this header".
 */

export type SectionRef = {
  sectionHeader: string;
  sectionLineNumber?: number;
};

export function matchesSectionRef(section: { full_header: string; line_number: number }, ref: SectionRef): boolean {
  if (section.full_header !== ref.sectionHeader) return false;
  if (ref.sectionLineNumber == null || ref.sectionLineNumber === 0) return true;
  return section.line_number === ref.sectionLineNumber;
}

export function sectionIdentity(sectionHeader: string, sectionLineNumber?: number): string {
  return `${sectionHeader}#${sectionLineNumber ?? 0}`;
}

export function sectionIdentityForSection(section: { full_header: string; line_number: number }): string {
  return sectionIdentity(section.full_header, section.line_number);
}
