import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { requiredEmptyParams } from '@/utils/addMaterialize';
import type { ParamSchema } from '@/types/config';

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
