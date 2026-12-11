import { describe, expect, it } from 'vitest';
import { extractHeadings, findSectionHeading, slugifyHeading } from '../referenceDoc';

describe('slugifyHeading', () => {
  it('slugifies plain text', () => {
    expect(slugifyHeading('Format of micro-controller pin names')).toBe('format-of-micro-controller-pin-names');
  });

  it('strips section brackets', () => {
    expect(slugifyHeading('[mcu]')).toBe('mcu');
    expect(slugifyHeading('[gcode_macro <name>]')).toBe('gcode-macro-name');
  });

  it('strips emphasis and backticks', () => {
    expect(slugifyHeading('`safe_z_home` **config**')).toBe('safe-z-home-config');
  });

  it('falls back when nothing remains', () => {
    expect(slugifyHeading('###')).toBe('section');
  });
});

describe('extractHeadings', () => {
  it('extracts levels, text, and deduped ids in order', () => {
    const md = [
      '# Configuration reference',
      'intro paragraph',
      '## Micro-controller configuration',
      '### [mcu]',
      '### [mcu]',
      '#### deep heading',
    ].join('\n');
    const headings = extractHeadings(md);
    expect(headings.map((h) => [h.level, h.text, h.id])).toEqual([
      [1, 'Configuration reference', 'configuration-reference'],
      [2, 'Micro-controller configuration', 'micro-controller-configuration'],
      [3, '[mcu]', 'mcu'],
      [3, '[mcu]', 'mcu-2'],
      [4, 'deep heading', 'deep-heading'],
    ]);
  });

  it('ignores headings inside fenced code blocks', () => {
    const md = ['```', '### [virtual]', 'still inside', '```', '### [real]'].join('\n');
    const headings = extractHeadings(md);
    expect(headings.map((h) => h.text)).toEqual(['[real]']);
  });

  it('handles trailing hash marks', () => {
    const headings = extractHeadings('## [probe] ##');
    expect(headings[0].text).toBe('[probe]');
  });

  it('skips blank heading text', () => {
    const headings = extractHeadings('##\n##   \n### [ok]');
    expect(headings.map((h) => h.text)).toEqual(['[ok]']);
  });
});

describe('findSectionHeading', () => {
  it('finds the exact heading for a section name', () => {
    const headings = extractHeadings(['# Ref', '### [stepper_x]', '### [printer]'].join('\n'));
    const found = findSectionHeading('stepper_x', headings);
    expect(found?.id).toBe('stepper-x');
    expect(found?.text).toBe('[stepper_x]');
  });

  it('accepts a dedupe-suffixed id (hand-built fixture)', () => {
    // Round-2 m3: extractHeadings numbers the FIRST occurrence bare, so a
    // markdown fixture always yields `mcu` + `mcu-2` and find returns the
    // bare hit — the -2 branch needs a hand-built fixture to be meaningful.
    const fixture = [{ level: 3, text: '[mcu]', id: 'mcu-2' }];
    expect(findSectionHeading('mcu', fixture)?.id).toBe('mcu-2');
  });

  it('never matches a prefix false-positive (bed must not find bed-mesh)', () => {
    const headings = extractHeadings('### [bed_mesh]');
    expect(findSectionHeading('bed', headings)).toBeNull();
  });

  it('returns null for undocumented sections and finds spaced names', () => {
    const headings = extractHeadings('### [stepper_x]\n### [printer]');
    expect(findSectionHeading('gcode_macro FOO', headings)).toBeNull();
    const spaced = extractHeadings('### [mcu my_extra_mcu]');
    expect(findSectionHeading('mcu my_extra_mcu', spaced)?.id).toBe('mcu-my-extra-mcu');
  });
});
