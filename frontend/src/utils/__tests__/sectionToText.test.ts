import { describe, expect, it } from 'vitest';
import { sectionToText, serializeSectionLines } from '@/utils/sectionToText';
import { configToText } from '@/utils/configToText';
import { sectionTextBlock } from '@/utils/addMaterialize';
import type { ConfigParam } from '@/types/config';

function param(key: string, value: string, extra: Partial<ConfigParam> = {}): ConfigParam {
  return { key, value, comment: '', is_commented_out: false, ...extra };
}

describe('sectionToText', () => {
  it('renders the header and plain params with trailing comments', () => {
    const text = sectionToText({
      full_header: 'extruder',
      params: [
        param('nozzle_diameter', '0.4', { comment: 'mm' }),
        param('max_extrude_only_distance', '100'),
      ],
    });
    expect(text).toBe('[extruder]\nnozzle_diameter: 0.4   # mm\nmax_extrude_only_distance: 100\n');
  });

  it('keeps the first value line on the key line and indents the rest (#94 canonical shape)', () => {
    // The one serializer's multi-line shape: `key: first` + 4-space
    // continuations — the shape configToText, sectionTextBlock and the
    // backend writer already agreed on; sectionToText was the outlier.
    const text = sectionToText({
      full_header: 'gcode_macro START_PRINT',
      params: [param('gcode', 'G28\nG1 Z5')],
    });
    expect(text).toBe('[gcode_macro START_PRINT]\ngcode: G28\n    G1 Z5\n');
  });

  it("carries the param comment on a multi-line value's head line", () => {
    // #94: every frontend writer follows the backend `_format_param` rule —
    // the comment rides the head line of a multi-line value.
    const text = sectionToText({
      full_header: 'gcode_macro X',
      params: [param('gcode', 'G28\nG1 Z5', { comment: 'home then lift' })],
    });
    expect(text).toContain('gcode: G28   # home then lift\n    G1 Z5');
  });

  it('prefixes multi-line values when the param is commented out', () => {
    // A section whose ONLY real param is commented out counts as suppressed,
    // so its header is commented too.
    const text = sectionToText({
      full_header: 'gcode_macro M',
      params: [param('gcode', 'G28\nG1 Z5', { is_commented_out: true })],
    });
    expect(text).toBe('#[gcode_macro M]\n#gcode: G28\n#    G1 Z5\n');
  });

  it('emits _comment_ pseudo-params verbatim', () => {
    const text = sectionToText({
      full_header: 'stepper_x',
      params: [param('_comment_', '# a free comment'), param('microsteps', '16')],
    });
    expect(text).toBe('[stepper_x]\n# a free comment\nmicrosteps: 16\n');
  });

  it('comments the header when every real param is commented out (suppressed)', () => {
    const text = sectionToText({
      full_header: 'fan',
      params: [
        param('pin', 'PA1', { is_commented_out: true }),
        param('cycle_time', '0.01', { is_commented_out: true }),
      ],
    });
    expect(text).toBe('#[fan]\n#pin: PA1\n#cycle_time: 0.01\n');
  });

  it('comments the header from the section flag alone (#94 shared suppression)', () => {
    // configToText already honored the flag; sectionToText ignored it. One
    // serializer, one suppression rule: flag OR all-real-params commented.
    const text = sectionToText({
      full_header: 'fan',
      params: [param('pin', 'PA1')],
      is_commented_out: true,
    });
    expect(text).toBe('#[fan]\npin: PA1\n');
  });

  it('does not treat a section of only comment lines as suppressed', () => {
    const text = sectionToText({
      full_header: 'fan',
      params: [param('_comment_', '# disabled')],
    });
    expect(text).toBe('[fan]\n# disabled\n');
  });

  it("preserves a param's original separator instead of forcing ':'", () => {
    // #94 fix: the old frontend writers rewrote `foo = bar` to `foo: bar`;
    // the backend writer preserves the separator style.
    const text = sectionToText({
      full_header: 'printer',
      params: [param('kinematics', 'cartesian', { separator: '=' }), param('max_velocity', '300')],
    });
    expect(text).toBe('[printer]\nkinematics = cartesian\nmax_velocity: 300\n');
  });

  it('writes an empty value as "key: " by default', () => {
    const text = sectionToText({ full_header: 'fan', params: [param('pin', '')] });
    expect(text).toBe('[fan]\npin: \n');
  });
});

describe('serializeSectionLines — the options behind the ONE serializer (#94)', () => {
  it('emptyValueBare writes "key:" with no trailing space (the #74 materialize shape)', () => {
    const lines = serializeSectionLines(
      { full_header: 'fan', params: [param('pin', ''), param('pin', '', { separator: '=' })] },
      { emptyValueBare: true },
    );
    expect(lines).toEqual(['[fan]', 'pin:', 'pin =']);
    expect(lines[1]).not.toMatch(/\s$/);
  });

  it('skipLineNumber drops the parse-bookkeeping param', () => {
    const lines = serializeSectionLines(
      { full_header: 'fan', params: [param('line_number', '12'), param('pin', 'PB0')] },
      { skipLineNumber: true },
    );
    expect(lines).toEqual(['[fan]', 'pin: PB0']);
    // default keeps it (byte-compat with the old export fallback)
    expect(serializeSectionLines({ full_header: 'fan', params: [param('line_number', '12')] }))
      .toEqual(['[fan]', 'line_number: 12']);
  });

  it('a blank continuation line emits bare (or just the # prefix), never trailing spaces', () => {
    const lines = serializeSectionLines({
      full_header: 'gcode_macro J',
      params: [param('gcode', 'G28\n\nG1 Z5')],
    });
    expect(lines).toEqual(['[gcode_macro J]', 'gcode: G28', '', '    G1 Z5']);
  });

  it('a blank continuation line under a commented param keeps the # prefix', () => {
    const lines = serializeSectionLines({
      full_header: 'gcode_macro J',
      params: [param('gcode', 'G28\n\nG1 Z5', { is_commented_out: true })],
    });
    expect(lines).toEqual(['#[gcode_macro J]', '#gcode: G28', '#', '#    G1 Z5']);
  });
});

describe('one serializer law (#94): the three writers are byte-identical', () => {
  const shared = {
    section_type: 'gcode_macro',
    section_name: 'PARK',
    full_header: 'gcode_macro PARK',
    line_number: 0,
    header_comments: [],
    params: [
      param('gcode', 'G1 Z5\nG1 X0', { comment: 'safe' }),
      param('_comment_', '# a note'),
      param('speed', '50'),
    ],
  };

  it("configToText's section bytes ARE sectionToText's for a single-section file", () => {
    expect(configToText({ header_comments: [], includes: [], sections: [shared] }))
      .toBe(sectionToText(shared));
  });

  it('sectionTextBlock differs from sectionToText only by the trailing newline', () => {
    expect(sectionTextBlock(shared) + '\n').toBe(sectionToText(shared));
  });
});
