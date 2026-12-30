import { describe, expect, it } from 'vitest';
import { matchesSectionRef, sectionIdentity, sectionMatchesAnyLine } from '../graphSectionIdentity';

const sec = (full_header: string, line_number: number) => ({ full_header, line_number });

describe('sectionMatchesAnyLine — the single-source any-line law (L7 dedupe)', () => {
  it('header must match verbatim', () => {
    expect(sectionMatchesAnyLine(sec('[a]', 5), '[b]', 5)).toBe(false);
  });

  it('a real reference line binds: same line matches, shifted line does not', () => {
    expect(sectionMatchesAnyLine(sec('[a]', 5), '[a]', 5)).toBe(true);
    expect(sectionMatchesAnyLine(sec('[a]', 6), '[a]', 5)).toBe(false);
  });

  it('null / undefined / 0 all mean ANY line (0 is the no-line sentinel sectionIdentity writes)', () => {
    expect(sectionMatchesAnyLine(sec('[a]', 999), '[a]', null)).toBe(true);
    expect(sectionMatchesAnyLine(sec('[a]', 999), '[a]', undefined)).toBe(true);
    expect(sectionMatchesAnyLine(sec('[a]', 999), '[a]', 0)).toBe(true);
    expect(sectionIdentity('[a]')).toBe('[a]#0'); // the sentinel it must agree with
  });

  it('matchesSectionRef delegates to the same rule (the SectionRef form stays law-identical)', () => {
    expect(matchesSectionRef(sec('[a]', 7), { sectionHeader: '[a]', sectionLineNumber: 0 })).toBe(true);
    expect(matchesSectionRef(sec('[a]', 7), { sectionHeader: '[a]', sectionLineNumber: 7 })).toBe(true);
    expect(matchesSectionRef(sec('[a]', 7), { sectionHeader: '[a]', sectionLineNumber: 8 })).toBe(false);
    expect(matchesSectionRef(sec('[a]', 7), { sectionHeader: '[a]' })).toBe(true);
  });
});
