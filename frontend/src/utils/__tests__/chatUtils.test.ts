import { describe, expect, it } from 'vitest';
import type { ConfigFile, ConfigSection } from '@/types/config';
import {
  appendWarningMessage,
  escapeRegExp,
  extractAssistantFileHint,
  extractConfigCodeBlock,
  extractConfigCodeBlocks,
  extractMentionedConfigFilenames,
  resolveAssistantTargetFile,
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

describe('extractConfigCodeBlocks', () => {
  it('returns cfg-language fences in order and skips empty blocks', () => {
    const content = [
      'Here you go:',
      '```cfg',
      '[stepper_x]',
      'position_max: 200',
      '```',
      '```',
      '   ',
      '```',
      '```ini',
      '[printer]',
      'kinematics: corexy',
      '```',
      '```gcode',
      'G28',
      '```',
    ].join('\n');

    expect(extractConfigCodeBlocks(content)).toEqual([
      '[stepper_x]\nposition_max: 200',
      '[printer]\nkinematics: corexy',
    ]);
  });

  it('treats the config aliases (conf/klipper/printercfg/bare fence) as config blocks', () => {
    const content = [
      '```conf',
      'a: 1',
      '```',
      '```klipper',
      'b: 2',
      '```',
      '```printercfg',
      'c: 3',
      '```',
      '```',
      'd: 4',
      '```',
    ].join('\n');

    expect(extractConfigCodeBlocks(content)).toEqual(['a: 1', 'b: 2', 'c: 3', 'd: 4']);
  });

  it('falls back to the first non-config fence when no config-language block exists', () => {
    const content = [
      '```python',
      'print("first")',
      '```',
      '```gcode',
      'G28',
      '```',
    ].join('\n');

    expect(extractConfigCodeBlocks(content)).toEqual(['print("first")']);
  });

  it('uses the raw text when there are no fences but a *[section] delete marker exists', () => {
    const content = 'Delete this:\n*[stepper_x]\nThen restart.';
    expect(extractConfigCodeBlocks(content)).toEqual([content]);
  });

  it('uses the raw text when there are no fences but a file hint exists', () => {
    const content = '# file: printer.cfg\n[printer]\nkinematics: corexy';
    expect(extractConfigCodeBlocks(content)).toEqual([content]);
  });

  it('returns [] for plain prose', () => {
    expect(extractConfigCodeBlocks('Just some prose with no config content.')).toEqual([]);
  });
});

describe('extractConfigCodeBlock', () => {
  it('returns the first config block', () => {
    const content = '```cfg\na: 1\n```\n```cfg\nb: 2\n```';
    expect(extractConfigCodeBlock(content)).toBe('a: 1');
  });

  it('returns null when no block is found', () => {
    expect(extractConfigCodeBlock('no code here')).toBeNull();
  });
});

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

describe('appendWarningMessage', () => {
  it('returns the next message when there is none yet', () => {
    expect(appendWarningMessage(null, 'first')).toBe('first');
  });

  it('appends on a new line to an existing message', () => {
    expect(appendWarningMessage('first', 'second')).toBe('first\nsecond');
  });
});

describe('escapeRegExp', () => {
  it('escapes every regex metacharacter', () => {
    expect(escapeRegExp('a.b*c+d?e(f)[g]{h}^i$j|k\\l'))
      .toBe('a\\.b\\*c\\+d\\?e\\(f\\)\\[g\\]\\{h\\}\\^i\\$j\\|k\\\\l');
  });
});

describe('extractMentionedConfigFilenames', () => {
  it('matches available filenames on non-identifier boundaries, case-insensitively', () => {
    expect(extractMentionedConfigFilenames(
      ['Check PRINTER.CFG and extras/macros.cfg now'],
      ['printer.cfg', 'macros.cfg', 'other.cfg'],
    )).toEqual(['printer.cfg', 'macros.cfg']);
  });

  it('treats / as a boundary, so a path-prefixed mention matches the bare filename', () => {
    expect(extractMentionedConfigFilenames(
      ['look at trident_backup/printer.cfg'],
      ['printer.cfg'],
    )).toEqual(['printer.cfg']);
  });

  it('rejects longer alphanumeric runs and substring matches', () => {
    expect(extractMentionedConfigFilenames(
      ['myprinter.cfg and printer.cfg2'],
      ['printer.cfg'],
    )).toEqual([]);
  });

  it('emits matches in availableFilenames order across all texts', () => {
    expect(extractMentionedConfigFilenames(
      ['first text has b.cfg', 'second has a.cfg'],
      ['a.cfg', 'b.cfg'],
    )).toEqual(['a.cfg', 'b.cfg']);
  });
});

describe('extractAssistantFileHint', () => {
  it('strips a # file: hint line and returns the matched filename', () => {
    const block = '# file: printer.cfg\n[stepper_x]\nposition_max: 200';
    expect(extractAssistantFileHint(block, ['printer.cfg'])).toEqual({
      configText: '[stepper_x]\nposition_max: 200',
      fileHint: 'printer.cfg',
    });
  });

  it('accepts ; file: hints case-insensitively and returns the available casing', () => {
    const block = '; FILE: PRINTER.CFG\n[stepper_x]\nposition_max: 200';
    expect(extractAssistantFileHint(block, ['printer.cfg'])).toEqual({
      configText: '[stepper_x]\nposition_max: 200',
      fileHint: 'printer.cfg',
    });
  });

  it('resolves a bare basename hint to a path-prefixed available filename', () => {
    const block = ['[stepper_x]', '# file: printer.cfg', 'position_max: 200'].join('\n');
    expect(extractAssistantFileHint(block, ['trident_backup/printer.cfg'])).toEqual({
      configText: '[stepper_x]\nposition_max: 200',
      fileHint: 'trident_backup/printer.cfg',
    });
  });

  it('returns the raw hint when it is not among the available files', () => {
    const block = '# file: other.cfg\n[stepper_x]';
    expect(extractAssistantFileHint(block, ['printer.cfg'])).toEqual({
      configText: '[stepper_x]',
      fileHint: 'other.cfg',
    });
  });

  it('prefers an exact-name mapping over a basename fallback', () => {
    const block = '# file: printer.cfg\n[stepper_x]';
    expect(extractAssistantFileHint(block, ['printer.cfg', 'backup/printer.cfg'])).toEqual({
      configText: '[stepper_x]',
      fileHint: 'printer.cfg',
    });
  });

  it('passes the block through when there is no hint', () => {
    const block = '[stepper_x]\nposition_max: 200';
    expect(extractAssistantFileHint(block, ['printer.cfg'])).toEqual({
      configText: block,
      fileHint: null,
    });
  });
});

describe('resolveAssistantTargetFile', () => {
  it('returns a single hint even when no config files are loaded', () => {
    expect(resolveAssistantTargetFile(assistantWith([]), {}, 'printer.cfg', ['printer.cfg']))
      .toBe('printer.cfg');
  });

  it('resolves a single hint against path-prefixed keys by basename', () => {
    const files = { 'trident_backup/printer.cfg': configFile('trident_backup/printer.cfg') };
    expect(resolveAssistantTargetFile(assistantWith([]), files, 'x.cfg', ['printer.cfg']))
      .toBe('trident_backup/printer.cfg');
  });

  it('dedupes repeated hints before the single-hint shortcut', () => {
    expect(resolveAssistantTargetFile(assistantWith([]), {}, 'x.cfg', ['printer.cfg', 'printer.cfg']))
      .toBe('printer.cfg');
  });

  it('returns null only when files are empty and there is no single hint', () => {
    expect(resolveAssistantTargetFile(assistantWith([]), {}, 'printer.cfg', [])).toBeNull();
    expect(resolveAssistantTargetFile(
      assistantWith([section('stepper_x')]),
      {},
      'printer.cfg',
      ['a.cfg', 'b.cfg'],
    )).toBeNull();
  });

  it('narrows multiple hints to the existing file', () => {
    const files = {
      'printer.cfg': configFile('printer.cfg', [section('stepper_x')]),
      'macros.cfg': configFile('macros.cfg'),
    };
    expect(resolveAssistantTargetFile(
      assistantWith([section('stepper_x')]),
      files,
      'macros.cfg',
      ['missing.cfg', 'printer.cfg'],
    )).toBe('printer.cfg');
  });

  it('scores multiple existing hints by exact section header, then section type', () => {
    const files = {
      'a.cfg': configFile('a.cfg', [section('extruder')]),
      'b.cfg': configFile('b.cfg', [section('stepper_x')]),
    };
    expect(resolveAssistantTargetFile(
      assistantWith([section('stepper_x')]),
      files,
      'a.cfg',
      ['a.cfg', 'b.cfg'],
    )).toBe('b.cfg');

    // Header differs → falls back to section_type match.
    const typeOnly = {
      'a.cfg': configFile('a.cfg', [section('extruder')]),
      'b.cfg': configFile('b.cfg', [section('stepper_x', '2')]),
    };
    const assistant = assistantWith([{
      ...section('stepper_x', '1'),
      full_header: '[stepper_x 1]',
    }]);
    expect(resolveAssistantTargetFile(assistant, typeOnly, 'a.cfg', ['a.cfg', 'b.cfg']))
      .toBe('b.cfg');
  });

  it('falls back to the first hint when no hinted file matches any section', () => {
    const files = {
      'a.cfg': configFile('a.cfg', [section('extruder')]),
      'b.cfg': configFile('b.cfg', [section('extruder')]),
    };
    expect(resolveAssistantTargetFile(
      assistantWith([section('stepper_x')]),
      files,
      'b.cfg',
      ['a.cfg', 'b.cfg'],
    )).toBe('a.cfg');
  });

  it('falls back to the first available key when nothing matches and active is absent', () => {
    const files = {
      'b.cfg': configFile('b.cfg', [section('extruder')]),
      'a.cfg': configFile('a.cfg', [section('extruder')]),
    };
    expect(resolveAssistantTargetFile(
      assistantWith([section('stepper_x')]),
      files,
      'missing.cfg',
      [],
    )).toBe('b.cfg');
  });

  it('scores all files when there are no hints: exact header, section type, active, filename', () => {
    const assistant = assistantWith([section('stepper_x')]);

    // Exact header wins even when the other file is active.
    expect(resolveAssistantTargetFile(
      assistant,
      {
        'a.cfg': configFile('a.cfg', [section('extruder')]),
        'b.cfg': configFile('b.cfg', [section('stepper_x')]),
      },
      'a.cfg',
      [],
    )).toBe('b.cfg');

    // Section-type match wins over a non-matching file.
    const assistantType = assistantWith([{
      ...section('stepper_x', '1'),
      full_header: '[stepper_x 1]',
    }]);
    expect(resolveAssistantTargetFile(
      assistantType,
      {
        'a.cfg': configFile('a.cfg', [section('stepper_x', '2')]),
        'b.cfg': configFile('b.cfg', [section('extruder')]),
      },
      'b.cfg',
      [],
    )).toBe('a.cfg');

    // No matches → active file.
    expect(resolveAssistantTargetFile(
      assistantWith([section('misc')]),
      {
        'a.cfg': configFile('a.cfg'),
        'b.cfg': configFile('b.cfg'),
      },
      'b.cfg',
      [],
    )).toBe('b.cfg');

    // Equal scores, no active file → filename sort decides.
    const tiedAssistant = assistantWith([section('stepper_x')]);
    expect(resolveAssistantTargetFile(
      tiedAssistant,
      {
        'b.cfg': configFile('b.cfg', [section('stepper_x')]),
        'a.cfg': configFile('a.cfg', [section('stepper_x')]),
      },
      'missing.cfg',
      [],
    )).toBe('a.cfg');
  });
});
