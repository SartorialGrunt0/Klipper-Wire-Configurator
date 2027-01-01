import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import {
  appendSectionBlock,
  materializeFileText,
  removeSectionFromText,
  replaceSectionInText,
  requiredEmptyParams,
  sectionTextBlock,
  sectionHeaderOccurrences,
} from '@/utils/addMaterialize';
import type { ConfigSection, ParamSchema } from '@/types/config';

/**
 * #74 part 1: adding a section from the add-menu must put the schema's
 * REQUIRED params into the model as present-but-empty fields, so the
 * validator reports "Empty value for 'x'" anchored to a real line instead of
 * a location-less "missing" finding. Values stay '' — default-filling would
 * hide the very finding materialization exists to surface.
 */

function param(name: string, overrides: Partial<ParamSchema> = {}): ParamSchema {
  return {
    name,
    type: 'string',
    required: false,
    default: null,
    description: '',
    enum_values: [],
    unit: '',
    ...overrides,
  };
}

/** The exact schemas the frontend sees at runtime: reference/schema.json is
 *  generated from the backend SECTION_DEFS and tests/test_schema_json_sync.py
 *  fails if the two ever drift. Read (not imported) so the 600K fixture never
 *  enters the app transform graph. */
function shippedSchemas(): Record<string, { params?: ParamSchema[] }> {
  const file = fileURLToPath(new URL('../../../../reference/schema.json', import.meta.url));
  return JSON.parse(readFileSync(file, 'utf-8')).schemas as Record<string, { params?: ParamSchema[] }>;
}

describe('requiredEmptyParams', () => {
  it('materializes required params as present-but-empty, in schema order', () => {
    const schema = {
      params: [
        param('pin', { required: true, type: 'pin' }),
        param('max_power', { default: '1.0' }),
        param('pin_mode', { required: true, type: 'enum' }),
      ],
    };
    expect(requiredEmptyParams(schema)).toEqual([
      { key: 'pin', value: '', is_commented_out: false, comment: '' },
      { key: 'pin_mode', value: '', is_commented_out: false, comment: '' },
    ]);
  });

  it('never default-fills, even when the schema carries a default', () => {
    const schema = { params: [param('filament_diameter', { required: true, default: '1.750' })] };
    const [only] = requiredEmptyParams(schema);
    expect(only.value).toBe('');
  });

  it('yields nothing when no param is required', () => {
    expect(requiredEmptyParams({ params: [param('baud'), param('canbus_uuid')] })).toEqual([]);
  });

  it('tolerates a missing schema / missing params (schema not yet loaded)', () => {
    expect(requiredEmptyParams(undefined)).toEqual([]);
    expect(requiredEmptyParams({})).toEqual([]);
    expect(requiredEmptyParams({ params: [] })).toEqual([]);
  });

  it('marks materialized params uncommented and comment-free', () => {
    const [only] = requiredEmptyParams({ params: [param('sensor_type', { required: true })] });
    expect(only.is_commented_out).toBe(false);
    expect(only.comment).toBe('');
    expect(only.key).toBe('sensor_type');
  });
});

describe('[mcu] posture (#74): the shipped mcu schema marks nothing required', () => {
  it('ships mcu with params, none of them required', () => {
    const mcu = shippedSchemas().mcu;
    const names = (mcu.params ?? []).map((p) => p.name);
    // serial/canbus_uuid are conditionally required in Klipper ("serial only
    // when not using canbus"), so the schema models them as optional.
    expect(names).toContain('serial');
    expect(names).toContain('canbus_uuid');
    expect((mcu.params ?? []).filter((p) => p.required).map((p) => p.name)).toEqual([]);
  });

  it('green-at-birth pin: the [mcu] add payload materializes to NO params', () => {
    // Documents the shipped posture: behavior for [mcu] is unchanged by #74
    // part 1, and its red finding stays the SECTION-level "requires either
    // serial or canbus_uuid" error. If a schema edit ever marks an mcu param
    // required, this pin goes red ON PURPOSE — flipping the posture must be a
    // conscious change, not schema drift.
    expect(requiredEmptyParams(shippedSchemas().mcu)).toEqual([]);
  });

  it('flip path: if the schema DID mark an mcu param required it would materialize', () => {
    const flipped = { params: [param('serial', { required: true })] };
    expect(requiredEmptyParams(flipped)).toEqual([
      { key: 'serial', value: '', is_commented_out: false, comment: '' },
    ]);
  });

  it('non-empty posture holds for real shipped sections (fan / heater_bed / extruder)', () => {
    const schemas = shippedSchemas();
    expect(requiredEmptyParams(schemas.fan).map((p) => p.key)).toEqual(['pin']);
    expect(requiredEmptyParams(schemas.heater_bed).map((p) => p.key)).toEqual([
      'heater_pin',
      'sensor_type',
      'max_temp',
    ]);
    expect(requiredEmptyParams(schemas.extruder).every((p) => p.value === '')).toBe(true);
    expect(requiredEmptyParams(schemas.extruder).length).toBeGreaterThan(0);
  });
});

/* ── #74 part 2: the FILE TEXT half — text materializes at click ─────────
 *
 * The law: a section is never in the model without also being in the file's
 * text. `materializeFileText` is the pure text half of the add; the store
 * (configStore pending-text-ops queue) decides WHEN to apply it. There is no
 * frontend parser, so round-tripping through the backend is pytest's job
 * (tests/test_section_lines_backfill.py); these pins assert the emitted
 * header/param line SHAPE the backend parser is expected to read back.
 */

function section(overrides: Partial<ConfigSection> = {}): ConfigSection {
  return {
    section_type: 'fan',
    section_name: '',
    full_header: 'fan',
    line_number: 0,
    params: [],
    header_comments: [],
    ...overrides,
  };
}

describe('sectionTextBlock', () => {
  it('emits the header line then one line per param', () => {
    const block = sectionTextBlock(section({
      params: [
        { key: 'pin', value: 'PB0', comment: '', is_commented_out: false },
        { key: 'kick_start_time', value: '0.5', comment: '', is_commented_out: false },
      ],
    }));
    expect(block.split('\n')).toEqual(['[fan]', 'pin: PB0', 'kick_start_time: 0.5']);
  });

  it('writes an empty value as a BARE "key:" so the parse reads it back as value ""', () => {
    // This is the whole point of requiredEmptyParams reaching the text: a
    // present-but-empty param must round-trip as PRESENT (the validator then
    // says "Empty value for 'pin'" at a line, not "missing" nowhere).
    const block = sectionTextBlock(section({ params: [{ key: 'pin', value: '', comment: '', is_commented_out: false }] }));
    expect(block.split('\n')).toEqual(['[fan]', 'pin:']);
    expect(block).not.toMatch(/pin:\s/);
  });

  it('keeps an empty value bare even when the param carries a comment', () => {
    const block = sectionTextBlock(section({
      params: [{ key: 'pin', value: '', comment: 'set me', is_commented_out: false }],
    }));
    expect(block.split('\n')).toEqual(['[fan]', 'pin:   # set me']);
  });

  it('skips the bookkeeping line_number param — it is not config content', () => {
    const block = sectionTextBlock(section({
      params: [
        { key: 'line_number', value: '12', comment: '', is_commented_out: false },
        { key: 'pin', value: 'PB0', comment: '', is_commented_out: false },
      ],
    }));
    expect(block.split('\n')).toEqual(['[fan]', 'pin: PB0']);
  });

  it('emits a suppressed section and suppressed params with their # prefixes', () => {
    const block = sectionTextBlock(section({
      is_commented_out: true,
      params: [
        { key: 'pin', value: 'PB0', comment: '', is_commented_out: true },
        { key: 'kick_start_time', value: '0.1', comment: '', is_commented_out: false },
      ],
    }));
    expect(block.split('\n')).toEqual(['#[fan]', '#pin: PB0', 'kick_start_time: 0.1']);
  });

  it('carries a param comment and a multi-line value continuation', () => {
    const block = sectionTextBlock(section({
      section_type: 'gcode_macro',
      section_name: 'PARK',
      full_header: 'gcode_macro PARK',
      params: [{ key: 'gcode', value: 'G1 Z5\nG1 X0', comment: 'safe', is_commented_out: false }],
    }));
    expect(block.split('\n')).toEqual(['[gcode_macro PARK]', 'gcode: G1 Z5   # safe', '    G1 X0']);
  });

  it('#94 canonical shape: continuation lines of a COMMENTED multi-line param carry the # prefix', () => {
    // The old sectionTextBlock left continuations unprefixed while
    // sectionToText prefixed them — one serializer, one answer (and the
    // backend writer's): every line of a commented param is a comment line.
    const block = sectionTextBlock(section({
      section_type: 'gcode_macro',
      section_name: 'PARK',
      full_header: 'gcode_macro PARK',
      params: [{ key: 'gcode', value: 'G1 Z5\nG1 X0', comment: '', is_commented_out: true }],
    }));
    expect(block.split('\n')).toEqual(['#[gcode_macro PARK]', '#gcode: G1 Z5', '#    G1 X0']);
  });

  it('#94 canonical shape: all-real-params commented suppresses the header too', () => {
    // The shared suppression rule: flag OR all real params commented. An
    // active header over fully-commented params would materialize an
    // empty-section finding the model does not have.
    const block = sectionTextBlock(section({
      params: [
        { key: 'pin', value: 'PB0', comment: '', is_commented_out: true },
        { key: 'kick_start_time', value: '0.5', comment: '', is_commented_out: true },
      ],
    }));
    expect(block.split('\n')).toEqual(['#[fan]', '#pin: PB0', '#kick_start_time: 0.5']);
  });

  it('#94 canonical shape: a param "=" separator keeps its style', () => {
    const block = sectionTextBlock(section({
      section_type: 'printer',
      full_header: 'printer',
      params: [{ key: 'kinematics', value: 'cartesian', comment: '', is_commented_out: false, separator: '=' }],
    }));
    expect(block.split('\n')).toEqual(['[printer]', 'kinematics = cartesian']);
  });

  it('re-emits _comment_ pseudo-params as plain comment lines', () => {
    const block = sectionTextBlock(section({
      params: [{ key: '_comment_', value: '# a note', comment: '', is_commented_out: false }],
    }));
    expect(block.split('\n')).toEqual(['[fan]', '# a note']);
  });
});

describe('materializeFileText', () => {
  it('appends header + params below the existing text, one blank line apart', () => {
    const out = materializeFileText('[printer]\nkinematics: corexy\n', section({
      params: [{ key: 'pin', value: '', comment: '', is_commented_out: false }],
    }));
    expect(out).toBe('[printer]\nkinematics: corexy\n\n[fan]\npin:\n');
    expect(out).toContain('[printer]\nkinematics: corexy');
  });

  it('never swallows existing content (trailing blanks collapse to one separator)', () => {
    const out = materializeFileText('[mcu]\n\n\n\n', section());
    expect(out).toBe('[mcu]\n\n[fan]\n');
  });

  it('empty existing text yields JUST the section', () => {
    expect(materializeFileText('', section())).toBe('[fan]\n');
    expect(materializeFileText('   \n', section())).toBe('[fan]\n');
  });

  it('is pure: the input string and section are untouched', () => {
    const text = '[printer]\n';
    const sec = section({ params: [{ key: 'pin', value: 'PB0', comment: '', is_commented_out: false }] });
    const before = JSON.stringify(sec);
    const out = materializeFileText(text, sec);
    expect(text).toBe('[printer]\n');
    expect(JSON.stringify(sec)).toBe(before);
    expect(out).toContain('pin: PB0');
  });

  it('leaves existing bytes alone except trailing whitespace (CRLF files included)', () => {
    const out = materializeFileText('[mcu]\r\nserial: /dev/ttyUSB0\r\n', section());
    expect(out.startsWith('[mcu]\r\nserial: /dev/ttyUSB0')).toBe(true);
    expect(out).toContain('[fan]');
  });

  it('shape pins: header line and param lines match the parser\'s own patterns', () => {
    // backend SECTION_RE = ^\[([^\]]+)\]\s*(?:#.*)?$ / PARAM_RE = ^(\w+)\s*([:=])\s*...
    const out = materializeFileText('', section({
      params: [{ key: 'pin', value: '', comment: '', is_commented_out: false }],
    }));
    const lines = out.split('\n');
    expect(lines[0]).toMatch(/^\[([^\]]+)\]\s*(?:#.*)?$/);
    expect(lines[1]).toMatch(/^(\w+)\s*([:=])\s*(.*?)(?:\s*#(.*))?$/);
    // PARAM_RE tolerates trailing whitespace, so the shape regex alone never
    // sees the 'pin: ' regression the sibling bare-key tests pin — byte-pin
    // the empty-value line too, or this guard stays unfalsifiable.
    expect(lines[1]).toBe('pin:');
  });
});

describe('sectionHeaderOccurrences / removeSectionFromText / replaceSectionInText', () => {
  const text = '[printer]\nkinematics: corexy\n\n[fan]\npin: PB0\n\n[heater_bed]\nheater_pin: PA0\n';

  it('counts header occurrences (the count law: text never lies about a section)', () => {
    expect(sectionHeaderOccurrences(text, 'fan')).toBe(1);
    expect(sectionHeaderOccurrences(text, 'extruder')).toBe(0);
    expect(sectionHeaderOccurrences('[mcu]\n#[mcu toolhead]\n', 'mcu toolhead')).toBe(1);
  });

  it('removes the header AND its params, stopping at the next header', () => {
    const out = removeSectionFromText(text, 'fan');
    expect(out).not.toContain('[fan]');
    expect(out).not.toContain('pin: PB0');
    expect(out).toContain('kinematics: corexy');
    expect(out).toContain('[heater_bed]\nheater_pin: PA0');
    expect(out).not.toMatch(/\n\n\n/);
  });

  it('removes a section that ends the file, and a suppressed one', () => {
    expect(removeSectionFromText('[fan]\npin: PB0\n', 'fan')).toBe('');
    expect(removeSectionFromText('#[fan]\npin: PB0\n\n[printer]\n', 'fan')).toBe('[printer]\n');
  });

  it('is a no-op for a header the text never carried', () => {
    expect(removeSectionFromText(text, 'extruder')).toBe(text);
  });

  it('replaces a section block in place; refuses a header that is absent', () => {
    const block = '[fan]\npin: PC1\n';
    const out = replaceSectionInText(text, 'fan', block);
    expect(out).toContain('pin: PC1');
    expect(out).not.toContain('pin: PB0');
    expect(sectionHeaderOccurrences(out, 'fan')).toBe(1);
    expect(out).toContain('[heater_bed]');
    expect(replaceSectionInText(text, 'extruder', '[extruder]\n')).toBe(text);
  });
});

describe('add entry points carry required params regardless of component (#74 law; #94 single payload)', () => {
  /** Every `addSection(` payload in a component source, as raw text.
   *  Component-source assertion (the brief's "store-level or component-source"
   *  choice): these are live add paths no store test can reach, so the pin
   *  reads the payload they actually construct. */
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

  for (const component of ['AddMenu.tsx', 'SettingsPanel.tsx']) {
    it(`${component}: every addSection payload materializes required params`, () => {
      // #94: the requiredEmptyParams call moved into the shared
      // sectionDraftPayload — the law now reads "go through the helper",
      // whose params behavior is pinned in sectionDraftPayload.test.ts.
      const payloads = addPayloads(component);
      expect(payloads.length).toBeGreaterThan(0);
      for (const payload of payloads) {
        expect(payload).toMatch(/sectionDraftPayload\(/);
        expect(payload).not.toMatch(/params:\s*\[\s*\]/);
      }
    });
  }
});

describe('save_config tail law (dogfood 2027-01, review-hardened)', () => {
  // The shape Klipper actually writes: column-0 #*# run at EOF.
  const tail = [
    '#*# This file was automatically created and should not be modified.',
    '#*# <---------------------- SAVE_CONFIG ---------------------->',
    '#*# DO NOT EDIT THIS BLOCK OR BELOW. The contents are auto-generated.',
    '#*#',
    '#*# [extruder]',
    '#*# control = pid',
  ].join('\n');
  const head = '[printer]\nkinematics: corexy\n\n[gcode_macro DONE]\ngcode: M84\n';
  const block = '[output_pin fan]\npin: PA0';

  it('byte-exact: the block lands above the tail, head and tail keep their bytes', () => {
    const out = appendSectionBlock(`${head}\n${tail}\n`, block);
    expect(out).toBe(`${head.trimEnd()}\n\n${block}\n\n${tail}\n`);
  });
  it('head survives and the tail is neither truncated nor duplicated', () => {
    const text = `${head}\n${tail}\n`;
    const out = appendSectionBlock(text, block);
    expect(out).toContain(head.trimEnd());
    expect(out.split('#*#').length).toBe(text.split('#*#').length);
  });
  it('an indented #*# marker inside a macro body is NOT a tail — append stays at EOF', () => {
    const text = '[gcode_macro FOO]\ngcode:\n  M84\n  #*# weird indented marker\n\n[printer]\nx: 1\n';
    const out = appendSectionBlock(text, '[a]\nb: 1');
    expect(out).toBe(`${text.trimEnd()}\n\n[a]\nb: 1\n`);
  });
  it('a column-0 #*# run followed by real sections is not the tail either', () => {
    const text = `#*# stale banner from a moved file\n\n[printer]\nx: 1\n`;
    const out = appendSectionBlock(text, '[a]\nb: 1');
    expect(out).toBe(`${text.trimEnd()}\n\n[a]\nb: 1\n`);
  });
  it('CRLF files keep their endings across the insertion', () => {
    const crlfHead = head.replace(/\n/g, '\r\n');
    const crlfTail = tail.replace(/\n/g, '\r\n');
    const out = appendSectionBlock(`${crlfHead}\r\n${crlfTail}\r\n`, '[output_pin fan]\r\npin: PA0');
    expect(out).toBe(`${crlfHead.trimEnd()}\r\n\r\n[output_pin fan]\r\npin: PA0\r\n\r\n${crlfTail}\r\n`);
  });
  it('a trailing-newline block never leaves double blank lines above the tail', () => {
    const out = appendSectionBlock(`${head}\n${tail}\n`, `${block}\n\n`);
    expect(out).toBe(`${head.trimEnd()}\n\n${block}\n\n${tail}\n`);
  });
  it('the store-facing writer materializeFileText honors the tail law too (funnel coverage)', () => {
    const section = {
      section_type: 'output_pin', section_name: 'test', full_header: 'output_pin test',
      line_number: 0, is_commented_out: false, header_comments: [], trailing_comments: [],
      params: [{ key: 'pin', value: 'PA0', is_commented_out: false, comment: '', separator: ':' }],
    } as any;
    const out = materializeFileText(`${head}\n${tail}\n`, section);
    expect(out.indexOf('[output_pin test]')).toBeLessThan(out.indexOf('#*# <'));
    expect(out.trimEnd().endsWith('#*# control = pid')).toBe(true);
  });
  it('no-tail files are byte-identical to the pre-fix writer', () => {
    expect(appendSectionBlock('[printer]\nx: 1\n', '[a]\nb: 1')).toBe('[printer]\nx: 1\n\n[a]\nb: 1\n');
  });
});
