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

  // Defect fix (Cliff 2026-12-11): real configs name sections by TYPE +
  // INSTANCE (`[tmc2209 stepper_x]`, `[neopixel led]`) or by a variant the
  // doc folds into a generic section (`[stepper_x]` under `### [stepper]`).
  // Resolution walks a candidate chain: exact name → first word → stripped
  // trailing `_segments` — exact matches always win, no-candidate = null.
  describe('candidate chain (template objects & variants)', () => {
    const doc = extractHeadings(
      [
        '### [mcu]',
        '### [mcu my_extra_mcu]',
        '### [stepper]',
        '### [stepper_z1]',
        '### [gcode_macro]',
        '### [neopixel]',
        '### [fan_generic]',
        '### [tmc2209]',
        '### [extruder]',
        '### [extruder1]',
        '### [temperature_sensor]',
        '### [bed_mesh]',
        '### [probe]',
      ].join('\n'),
    );

    it('template objects land on their type heading', () => {
      expect(findSectionHeading('tmc2209 stepper_x', doc)?.id).toBe('tmc2209');
      expect(findSectionHeading('neopixel led_strip', doc)?.id).toBe('neopixel');
      expect(findSectionHeading('fan_generic housekeeping', doc)?.id).toBe('fan-generic');
      expect(findSectionHeading('temperature_sensor mcu_temp', doc)?.id).toBe('temperature-sensor');
      expect(findSectionHeading('gcode_macro PARK', doc)?.id).toBe('gcode-macro');
      expect(findSectionHeading('mcu rpi', doc)?.id).toBe('mcu');
    });

    it('underscore variants strip to the generic section', () => {
      expect(findSectionHeading('stepper_x', doc)?.id).toBe('stepper');
      expect(findSectionHeading('stepper_y', doc)?.id).toBe('stepper');
    });

    it('exact matches win over candidates', () => {
      // stepper_z1 has its own heading — must not degrade to [stepper]
      expect(findSectionHeading('stepper_z1', doc)?.id).toBe('stepper-z1');
      expect(findSectionHeading('mcu my_extra_mcu', doc)?.id).toBe('mcu-my-extra-mcu');
      // bed_mesh must stay on itself, never drift via a 'bed' candidate
      expect(findSectionHeading('bed_mesh', doc)?.id).toBe('bed-mesh');
    });

    it('stripping never creates a prefix false-positive', () => {
      // 'bed_screws' strips to 'bed' → no heading 'bed' exists, and the
      // no-prefix rule must keep it from landing on bed_mesh/bed_screws kin
      expect(findSectionHeading('bed_oxygen', doc)).toBeNull();
    });

    it('trailing-digit variants fall back to the family docs', () => {
      // extruder1 has its own heading (exact wins); 2+ are documented under [extruder]
      expect(findSectionHeading('extruder2', doc)?.id).toBe('extruder');
      expect(findSectionHeading('extruder12', doc)?.id).toBe('extruder');
      // a numbered type whose STEM is undocumented stays null — digit
      // stripping must never invent a match
      expect(findSectionHeading('bme280', doc)).toBeNull();
    });

    it('null when no candidate is documented', () => {
      expect(findSectionHeading('totally_bogus thing', doc)).toBeNull();
      expect(findSectionHeading('totally_bogus_thing', doc)).toBeNull();
    });
  });

  // Review round 3 (2026-12-11): stripping is for INSTANCE shapes. A long
  // trailing WORD strip crosses into another module — 'display_status' →
  // [display] and 'led_effect' → [led] were wrong landings, not fallbacks.
  // A stripped tail must look like an instance suffix (≤2 chars like '_x'/
  // '_z1', or purely numeric); measured against both shipped docsets this
  // costs nothing: the only corpus flips are those two wrong landings.
  describe('strip-tail shape law', () => {
    const doc = extractHeadings(
      ['### [display]', '### [led]', '### [stepper]', '### [foo_bar]', '### [foo]', '### [lis2dw]'].join('\n'),
    );

    it('never lands an undocumented compound on a longer-word stem', () => {
      expect(findSectionHeading('display_status', doc)).toBeNull();
      expect(findSectionHeading('led_effect', doc)).toBeNull();
    });

    it('still strips instance-style tails, and never a long-tail root', () => {
      expect(findSectionHeading('stepper_x', doc)?.id).toBe('stepper');
      // The '_x' tail strips one segment: foo_bar (slug foo-bar) before any
      // thought of the root.
      expect(findSectionHeading('foo_bar_x', doc)?.id).toBe('foo-bar');
      // [foo] IS documented, but the long 'longtail' tail marks a different
      // module — the display_status -> [display] shape: honest null.
      expect(findSectionHeading('foo_longtail', doc)).toBeNull();
    });

    it('digit-stem: a documented family resolves, an undocumented stem stays null', () => {
      // Positive mirrors the extruder2 case inside this fixture so the
      // digit-stem link is file-level load-bearing here, not just in the
      // candidate-chain block.
      expect(findSectionHeading('lis2dw9', doc)?.id).toBe('lis2dw');
      expect(findSectionHeading('zzzq9', doc)).toBeNull();
    });

    it('slugless names never match a heading whose slug is the fallback', () => {
      expect(findSectionHeading('__', extractHeadings('# section'))).toBeNull();
    });
  });
});
