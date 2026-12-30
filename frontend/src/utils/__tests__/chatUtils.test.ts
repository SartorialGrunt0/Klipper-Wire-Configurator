import { describe, expect, it } from 'vitest';
import type { ConfigFile, ConfigSection } from '@/types/config';
import {
  rewriteConfigEqualsSeparators,
} from '../chatUtils';

function section(sectionType: string, sectionName = sectionType): ConfigSection {
  return {
    section_type: sectionType,
    section_name: sectionName,
    full_header: `[${sectionType}${sectionName === sectionType ? '' : ` ${sectionName}`}]`,
    line_number: 1,
    params: [],
    header_comments: [],
  };
}

function configFile(filename: string, sections: ConfigSection[] = []): ConfigFile {
  return { filename, sections, includes: [], header_comments: [] };
}

function assistantWith(sections: ConfigSection[]): ConfigFile {
  return configFile('assistant', sections);
}

describe('rewriteConfigEqualsSeparators', () => {
  it('rewrites name = value lines inside cfg fences, preserving indent and comments', () => {
    const content = [
      '```cfg',
      '[stepper_x]',
      'position_max = 200',
      '  microsteps = 16',
      '# position_min = -5',
      'rotation_distance: 40',
      '```',
    ].join('\n');

    expect(rewriteConfigEqualsSeparators(content)).toBe([
      '```cfg',
      '[stepper_x]',
      'position_max: 200',
      '  microsteps: 16',
      '# position_min: -5',
      'rotation_distance: 40',
      '```',
    ].join('\n'));
  });

  it('leaves non-config fences and prose untouched', () => {
    const content = [
      'prose = untouched',
      '```gcode',
      'G1 X=10',
      '```',
      '```python',
      'x = 1',
      '```',
      '```cfg',
      'a = 1',
      '```',
    ].join('\n');

    expect(rewriteConfigEqualsSeparators(content)).toBe([
      'prose = untouched',
      '```gcode',
      'G1 X=10',
      '```',
      '```python',
      'x = 1',
      '```',
      '```cfg',
      'a: 1',
      '```',
    ].join('\n'));
  });

  it('leaves Jinja and bracket lines alone and keeps the language tag', () => {
    const content = [
      '```printercfg',
      '{% if nozzle != 0 %}',
      '{% endif %}',
      '[printer]',
      'kinematics = corexy',
      '```',
    ].join('\n');

    expect(rewriteConfigEqualsSeparators(content)).toBe([
      '```printercfg',
      '{% if nozzle != 0 %}',
      '{% endif %}',
      '[printer]',
      'kinematics: corexy',
      '```',
    ].join('\n'));
  });
});
