import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { requiredEmptyParams, sectionDraftPayload } from '../addMaterialize';
import type { ParamSchema, SectionSchema } from '@/types/config';

/**
 * #94: five add paths hand configStore.addSection a near-identical payload
 * literal; four of them resolved the required-params schema as
 * `schemas[actualType] ?? requestedSchema` and one (AddMenu's hardware/mcu
 * path) keyed the lookup on the final type ONLY, with no requested-type
 * fallback — when that lookup missed, the section landed with NO required
 * params while every other path fell back. One helper now owns the payload.
 */

function p(name: string, required = false): ParamSchema {
  return { name, type: 'string', required, default: null, description: '', enum_values: [], unit: '' };
}
function s(section_type: string, params: ParamSchema[]): SectionSchema {
  return {
    section_type,
    display_name: section_type,
    category: 'sub_component',
    component_group: '',
    is_named: false,
    description: '',
    max_instances: 0,
    requires: [],
    params,
  };
}

describe('sectionDraftPayload — the single addSection payload (#94)', () => {
  it('builds the exact payload shape the five add paths used', () => {
    const schemas = { fan: s('fan', [p('pin', true), p('kick_start_time')]) };
    const payload = sectionDraftPayload(
      schemas,
      { sectionType: 'fan', sectionName: '', fullHeader: 'fan' },
      schemas.fan,
    );
    expect(payload).toEqual({
      section_type: 'fan',
      section_name: '',
      full_header: 'fan',
      line_number: 0,
      params: [{ key: 'pin', value: '', is_commented_out: false, comment: '' }],
      header_comments: [],
    });
  });

  it('schema-fallback law: a variant the shipped schemas lack falls back to the REQUESTED type', () => {
    // A stacked stepper renumbers to stepper_x1; when the schemas lack that
    // variant entirely, the REQUESTED schema's required params still land.
    const schemas = { stepper: s('stepper', [p('step_pin', true), p('rotation_distance', true)]) };
    const payload = sectionDraftPayload(
      schemas,
      { sectionType: 'stepper_x1', sectionName: 'x1', fullHeader: 'stepper_x1' },
      schemas.stepper,
    );
    expect(payload.params.map((pp) => pp.key)).toEqual(['step_pin', 'rotation_distance']);
    // The OLD AddMenu hardware-path shape keyed the lookup on the FINAL type
    // only — this is the proof it was wrong: the same situation silently
    // materialized NOTHING.
    expect(requiredEmptyParams(schemas['stepper_x1' as keyof typeof schemas])).toEqual([]);
  });

  it('the section\'s OWN schema wins when both exist (variant schema drops inherited params)', () => {
    const schemas = {
      stepper: s('stepper', [p('step_pin', true), p('rotation_distance', true)]),
      stepper_x1: s('stepper_x1', [p('step_pin', true)]),
    };
    const payload = sectionDraftPayload(
      schemas,
      { sectionType: 'stepper_x1', sectionName: 'x1', fullHeader: 'stepper_x1' },
      schemas.stepper,
    );
    expect(payload.params.map((pp) => pp.key)).toEqual(['step_pin']);
  });

  it('no schema at all degrades to an empty-but-present params array, identically on every path', () => {
    const payload = sectionDraftPayload({}, { sectionType: 'fan', sectionName: '', fullHeader: 'fan' }, undefined);
    expect(payload.params).toEqual([]);
  });

  it('header_comments flow through (the [mcu] board-type marker ride)', () => {
    const schemas = { mcu: s('mcu', []) };
    const payload = sectionDraftPayload(
      schemas,
      { sectionType: 'mcu', sectionName: 'toolhead', fullHeader: 'mcu toolhead' },
      schemas.mcu,
      ['# board-type: mainboard'],
    );
    expect(payload.header_comments).toEqual(['# board-type: mainboard']);
    expect(payload.full_header).toBe('mcu toolhead');
    expect(payload.section_name).toBe('toolhead');
  });
});

describe('add entry points serialize their payload through the ONE helper (#94 source locks)', () => {
  /** Every `addSection(` payload in a component source, as raw text
   *  (same balanced-paren extractor as addMaterialize.test.ts). */
  function addPayloads(component: string): string[] {
    const src = readFileSync(
      fileURLToPath(new URL(`../../components/${component}`, import.meta.url)),
      'utf-8',
    );
    const payloads: string[] = [];
    const re = /(?:^|\W)(?:cs\.)?addSection\(/g;
    let m: RegExpExecArray | null;
    while ((m = re.exec(src))) {
      let depth = 1;
      let i = m.index + m[0].length;
      for (; i < src.length && depth > 0; i += 1) {
        const ch = src[i];
        if (ch === '(') depth += 1;
        else if (ch === ')') depth -= 1;
      }
      payloads.push(src.slice(m.index + m[0].length, i - 1));
    }
    return payloads;
  }

  const EXPECTED_CALLS: Record<string, number> = {
    'AddMenu.tsx': 3,
    'SettingsPanel.tsx': 2,
  };

  for (const [component, count] of Object.entries(EXPECTED_CALLS)) {
    it(`${component}: all ${count} addSection payloads are built by sectionDraftPayload`, () => {
      const payloads = addPayloads(component);
      expect(payloads.length).toBe(count);
      for (const payload of payloads) {
        expect(payload).toMatch(/sectionDraftPayload\(/);
        // no inline params literal: the helper owns requiredEmptyParams
        expect(payload).not.toMatch(/params:/);
      }
    });

    it(`${component}: no add path computes requiredEmptyParams by hand (#94 one-writer law)`, () => {
      const src = readFileSync(
        fileURLToPath(new URL(`../../components/${component}`, import.meta.url)),
        'utf-8',
      );
      expect(src).not.toMatch(/requiredEmptyParams\(/);
    });
  }

  it('self-test: the payload detector actually sees a hand-built payload', () => {
    // Falsifiability pin — the lock must FAIL on the pre-#94 shape.
    const oldStyle = `addSection(file, {
      section_type: 'mcu',
      line_number: 0,
      params: requiredEmptyParams(cs.schemas.mcu),
      header_comments: [],
    });`;
    let depth = 1;
    let i = 0;
    for (; i < oldStyle.length && depth > 0; i += 1) {
      if (oldStyle[i] === '(') depth += 1;
      else if (oldStyle[i] === ')') depth -= 1;
    }
    const payload = oldStyle.slice(oldStyle.indexOf('(') + 1, i - 1);
    expect(/sectionDraftPayload\(/.test(payload)).toBe(false);
    expect(/params:/.test(payload)).toBe(true);
  });
});
