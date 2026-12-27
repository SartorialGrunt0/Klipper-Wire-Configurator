import { describe, expect, it } from 'vitest';
import { sectionToText } from '@/utils/sectionToText';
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

  it('indents multi-line values under key:', () => {
    const text = sectionToText({
      full_header: 'gcode_macro START_PRINT',
      params: [param('gcode', 'G28\nG1 Z5')],
    });
    expect(text).toBe('[gcode_macro START_PRINT]\ngcode:\n    G28\n    G1 Z5\n');
  });

  it('prefixes multi-line values when the param is commented out', () => {
    // A section whose ONLY real param is commented out counts as suppressed,
    // so its header is commented too.
    const text = sectionToText({
      full_header: 'gcode_macro M',
      params: [param('gcode', 'G28\nG1 Z5', { is_commented_out: true })],
    });
    expect(text).toBe('#[gcode_macro M]\n#gcode:\n#    G28\n#    G1 Z5\n');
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

  it('does not treat a section of only comment lines as suppressed', () => {
    const text = sectionToText({
      full_header: 'fan',
      params: [param('_comment_', '# disabled')],
    });
    expect(text).toBe('[fan]\n# disabled\n');
  });
});
