import { describe, it, expect } from 'vitest';
import { configToText } from '../configToText';

const param = (
  key: string,
  value: string,
  comment = '',
  is_commented_out = false,
) => ({ key, value, comment, is_commented_out });

describe('configToText', () => {
  it('emits header comments and includes, each followed by a blank line', () => {
    const text = configToText({
      header_comments: ['# top', '# file'],
      includes: ['macros.cfg'],
      sections: [{ section_type: 'stepper_x', full_header: 'stepper_x', params: [] }],
    });
    expect(text).toBe('# top\n# file\n\n[include macros.cfg]\n\n[stepper_x]\n');
  });

  it('omits the blank separator when a block is empty', () => {
    const text = configToText({
      header_comments: [],
      includes: [],
      sections: [{ section_type: 'probe', full_header: 'probe', params: [param('z_offset', '2.0')] }],
    });
    expect(text).toBe('[probe]\nz_offset: 2.0\n');
  });

  it('skips include-typed sections (they ride the includes list)', () => {
    const text = configToText({
      header_comments: [],
      includes: [],
      sections: [{ section_type: 'include', full_header: 'include macros.cfg', params: [] }],
    });
    expect(text).toBe('');
  });

  it('marks a section suppressed from the section flag or all-real-params commented', () => {
    const byFlag = configToText({
      header_comments: [],
      includes: [],
      sections: [{ section_type: 'probe', full_header: 'probe', is_commented_out: true, params: [param('z_offset', '2.0')] }],
    });
    expect(byFlag).toContain('#[probe]');
    const byParams = configToText({
      header_comments: [],
      includes: [],
      sections: [{
        section_type: 'probe',
        full_header: 'probe',
        params: [param('_comment_', '# gone'), param('z_offset', '2.0', '', true)],
      }],
    });
    expect(byParams).toContain('#[probe]');
  });

  it('passes _comment_ pseudo-params through as-is', () => {
    const text = configToText({
      header_comments: [],
      includes: [],
      sections: [{ section_type: 'gcode_macro', full_header: 'gcode_macro X', params: [param('_comment_', '#  a note')] }],
    });
    expect(text).toContain('#  a note');
  });

  it('renders param comments, commented-out params, and multiline values', () => {
    const text = configToText({
      header_comments: [],
      includes: [],
      sections: [{
        section_type: 'gcode_macro',
        full_header: 'gcode_macro X',
        params: [
          param('gcode', 'G28\nG1 Z5', 'home then lift'),
          param('disabled', 'true', '', true),
          param('plain', '1'),
        ],
      }],
    });
    // #94: the comment now rides the multi-line head line (see the dedicated
    // carry-the-comment test below) instead of being silently dropped.
    expect(text).toContain('gcode: G28   # home then lift\n    G1 Z5');
    expect(text).toContain('#disabled: true');
    expect(text).toContain('plain: 1');
  });

  it('carries the inline comment on a multiline value head line (#94)', () => {
    const text = configToText({
      header_comments: [],
      includes: [],
      sections: [{ section_type: 'gcode_macro', full_header: 'gcode_macro X', params: [param('gcode', 'G28\nG1 Z5', 'home')] }],
    });
    // #94: the fallback serializer shared the canonical writer's shape, so it
    // now keeps the comment on the head line — byte-identical to the backend
    // `_format_param` rule it used to silently drop.
    expect(text).toContain('gcode: G28   # home\n    G1 Z5\n');
  });
});
