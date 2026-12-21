import { describe, expect, it } from 'vitest';
import type { ConfigFile, ConfigParam, ConfigSection } from '@/types/config';
import type { MacroSourceItem } from '@/types/macroDesigner';
import {
  areEquivalentMacroItems,
  buildConfigMacroItemKey,
  createGcodeMacroSection,
  deriveAvailableBuiltInMacros,
  deriveCurrentMacroItems,
  findMatchingTargetMacroSection,
  formatMacroGcodeForEditorView,
  fuzzyFilterItems,
  isMacroItemUnchangedInSection,
  normalizeMacroGcodeForConfig,
  normalizeMacroGcodeForEditor,
  normalizePlainText,
  parseMacroGcodeFromEditorView,
  parseMacroVariables,
  sanitizeMacroName,
  serializeMacroVariables,
} from '@/utils/macroDesigner';

function makeSection(overrides: Partial<ConfigSection> = {}): ConfigSection {
  return {
    section_type: 'gcode_macro',
    section_name: 'TEST',
    full_header: 'gcode_macro TEST',
    line_number: 10,
    params: [],
    header_comments: [],
    trailing_comments: [],
    is_commented_out: false,
    ...overrides,
  };
}

function makeParam(key: string, value: string, overrides: Partial<ConfigParam> = {}): ConfigParam {
  return {
    key,
    value,
    is_commented_out: false,
    comment: '',
    separator: ':',
    ...overrides,
  };
}

function makeMacro(overrides: Partial<MacroSourceItem> = {}): MacroSourceItem {
  return {
    key: 'config:printer.cfg:gcode_macro TEST:10',
    source: 'config',
    title: 'TEST',
    renameExisting: '',
    description: '',
    variables: '',
    gcode: 'G28\n',
    ...overrides,
  };
}

describe('createGcodeMacroSection', () => {
  it('builds a gcode_macro section with description, rename, variables, gcode', () => {
    const section = createGcodeMacroSection(makeMacro({
      description: 'A test macro',
      renameExisting: '_TEST',
      variables: 'variable_heat: 60\nvariable_fan: 255',
      gcode: 'M104 S{params.TEMP}\n',
    }));

    expect(section.section_type).toBe('gcode_macro');
    expect(section.full_header).toBe('gcode_macro TEST');
    expect(section.params.map((p) => p.key)).toEqual(['description', 'rename_existing', 'variable_heat', 'variable_fan', 'gcode']);
    expect(section.params[0].value).toBe('A test macro');
    expect(section.params[1].value).toBe('_TEST');
    expect(section.params[2].value).toBe('60');
    expect(section.params[4].value).toBe('\nM104 S{params.TEMP}');
  });

  it('normalizes the gcode body for config storage', () => {
    const section = createGcodeMacroSection(makeMacro({ gcode: 'gcode:\n  G28\n' }));
    expect(section.params.find((p) => p.key === 'gcode')?.value).toBe('\n  G28');
  });

  it('preserves header and trailing comments from the existing section', () => {
    const existing = makeSection({
      line_number: 42,
      header_comments: ['# My print start macro', '# Used by START_PRINT'],
      trailing_comments: ['# end of macro'],
    });
    const section = createGcodeMacroSection(makeMacro({ gcode: 'G28\n' }), existing);

    expect(section.header_comments).toEqual(['# My print start macro', '# Used by START_PRINT']);
    expect(section.trailing_comments).toEqual(['# end of macro']);
    expect(section.line_number).toBe(42);
  });

  it('defaults comments to empty when no existing section', () => {
    const section = createGcodeMacroSection(makeMacro());
    expect(section.header_comments).toEqual([]);
    expect(section.trailing_comments).toEqual([]);
  });

  it('sanitizes the section name from the title', () => {
    const section = createGcodeMacroSection(makeMacro({ title: 'My Cool Macro!' }));
    expect(section.section_name).toBe('My_Cool_Macro_');
    expect(section.full_header).toBe('gcode_macro My_Cool_Macro_');
  });
});

describe('findMatchingTargetMacroSection', () => {
  function makeConfigFile(sections: ConfigSection[]): ConfigFile {
    return { filename: 'printer.cfg', sections, includes: [], header_comments: [], raw_text: '' };
  }

  it('matches a config item by header and line number', () => {
    const target = makeSection({ full_header: 'gcode_macro TEST', line_number: 10 });
    const configFiles = { 'printer.cfg': makeConfigFile([
      makeSection({ full_header: 'gcode_macro OTHER', line_number: 5 }),
      target,
    ]) };

    const found = findMatchingTargetMacroSection(configFiles, makeMacro(), 'printer.cfg');
    expect(found).toBe(target);
  });

  it('matches a draft item by header only (first match)', () => {
    const first = makeSection({ full_header: 'gcode_macro TEST', line_number: 10 });
    const second = makeSection({ full_header: 'gcode_macro TEST', line_number: 20 });
    const configFiles = { 'printer.cfg': makeConfigFile([first, second]) };

    const found = findMatchingTargetMacroSection(
      configFiles,
      makeMacro({ source: 'draft', key: 'draft:1', sourceFile: undefined, sourceLine: undefined }),
      'printer.cfg',
    );
    expect(found).toBe(first);
  });

  it('returns null when no section matches', () => {
    const configFiles = { 'printer.cfg': makeConfigFile([makeSection({ full_header: 'gcode_macro OTHER' })]) };
    expect(findMatchingTargetMacroSection(configFiles, makeMacro(), 'printer.cfg')).toBeNull();
  });
});

describe('isMacroItemUnchangedInSection', () => {
  it('returns true when item matches the section content', () => {
    const section = makeSection({
      params: [
        makeParam('gcode', '\nG28'),
        makeParam('description', 'A test macro'),
      ],
    });
    expect(isMacroItemUnchangedInSection(makeMacro({ description: 'A test macro', gcode: 'G28\n' }), section)).toBe(true);
  });

  it('returns false when gcode differs', () => {
    const section = makeSection({ params: [makeParam('gcode', '\nG28')] });
    expect(isMacroItemUnchangedInSection(makeMacro({ gcode: 'G28 X0\n' }), section)).toBe(false);
  });

  it('returns false for a null section', () => {
    expect(isMacroItemUnchangedInSection(makeMacro(), null)).toBe(false);
  });
});

describe('areEquivalentMacroItems', () => {
  it('ignores formatting differences in gcode', () => {
    const base = makeMacro({ gcode: 'G28\nG1 X10 Y10\n' });
    const formatted = makeMacro({ gcode: 'gcode:\nG28\nG1 X10 Y10\n' });
    expect(areEquivalentMacroItems(base, formatted)).toBe(true);
  });

  it('detects real differences', () => {
    const base = makeMacro({ description: 'one' });
    const other = makeMacro({ description: 'two' });
    expect(areEquivalentMacroItems(base, other)).toBe(false);
  });
});

describe('gcode normalization round-trip', () => {
  it('parseMacroGcodeFromEditorView strips a leading gcode: directive', () => {
    expect(parseMacroGcodeFromEditorView('gcode:\n  G28\n  M117 hi')).toBe('  G28\n  M117 hi');
  });

  it('normalizeMacroGcodeForConfig strips leading/trailing blank lines', () => {
    expect(normalizeMacroGcodeForConfig('\n\nG28\n\n')).toBe('\nG28');
  });

  it('normalizeMacroGcodeForConfig returns empty string for blank body', () => {
    expect(normalizeMacroGcodeForConfig('')).toBe('');
    expect(normalizeMacroGcodeForConfig('\n')).toBe('');
  });

  it('preserves comment lines inside the gcode body', () => {
    expect(normalizeMacroGcodeForConfig('# comment\nG28\n')).toBe('\n# comment\nG28');
  });

  it('preserves indentation through the editor round-trip', () => {
    const indented = '    G28\n    {% if printer.extruder.temperature > 170 %}\n        M117 hot\n    {% else %}\n        M117 cold\n    {% endif %}';
    // Editor display value → what gets written to config
    expect(normalizeMacroGcodeForConfig(indented)).toBe(`\n${indented}`);
    // What the user types (with gcode: directive) → stored editor value
    expect(parseMacroGcodeFromEditorView(`gcode:\n${indented}`)).toBe(indented);
  });
});

describe('variables round-trip', () => {
  it('serializes and parses variables with comments and blank lines', () => {
    const params: ConfigParam[] = [
      makeParam('variable_heat', '60'),
      { key: '_comment_', value: '', comment: '', is_commented_out: false },
      makeParam('variable_fan', '255', { is_commented_out: true }),
      { key: '_comment_', value: '# a full-line comment', comment: '', is_commented_out: false },
    ];
    const text = serializeMacroVariables({ ...makeSection(), params });
    expect(text).toBe('variable_heat: 60\n\n#variable_fan: 255\n# a full-line comment');

    const reparsed = parseMacroVariables(text);
    expect(reparsed.find((p) => p.key === 'variable_heat')?.value).toBe('60');
    expect(reparsed.find((p) => p.key === 'variable_fan')?.is_commented_out).toBe(true);
  });

  it('parses = separator variables', () => {
    const reparsed = parseMacroVariables('variable_x=1\nvariable_y: 2');
    expect(reparsed[0].key).toBe('variable_x');
    expect(reparsed[0].value).toBe('1');
    expect(reparsed[0].separator).toBe('=');
    expect(reparsed[1].key).toBe('variable_y');
    expect(reparsed[1].separator).toBe(':');
  });
});

describe('normalizePlainText', () => {
  it('normalizes line endings and trims', () => {
    expect(normalizePlainText('  hello\r\nworld\r')).toBe('hello\nworld');
  });
});

describe('buildConfigMacroItemKey', () => {
  it('encodes filename, header and line number (0 when omitted)', () => {
    expect(buildConfigMacroItemKey('printer.cfg', 'gcode_macro TEST', 12))
      .toBe('config:printer.cfg:gcode_macro TEST:12');
    expect(buildConfigMacroItemKey('macros.cfg', 'gcode_macro X'))
      .toBe('config:macros.cfg:gcode_macro X:0');
  });
});

describe('sanitizeMacroName', () => {
  it('trims, collapses whitespace, replaces illegal chars, and defaults when empty', () => {
    expect(sanitizeMacroName('  My Cool Macro! ')).toBe('My_Cool_Macro_');
    expect(sanitizeMacroName('A-B_1')).toBe('A-B_1');
    expect(sanitizeMacroName('   ')).toBe('NEW_MACRO');
    expect(sanitizeMacroName('!!!')).toBe('___');
  });
});

describe('editor-view formatting helpers', () => {
  it('normalizeMacroGcodeForEditor normalizes CRLF and strips one leading newline', () => {
    expect(normalizeMacroGcodeForEditor('\r\nG28\r\n')).toBe('G28\n');
    expect(normalizeMacroGcodeForEditor('G28')).toBe('G28');
  });

  it('formatMacroGcodeForEditorView prefixes gcode: and trims trailing newlines', () => {
    expect(formatMacroGcodeForEditorView('\nG28\n\n')).toBe('gcode:\nG28');
    expect(formatMacroGcodeForEditorView('gcode:\n  G28\n')).toBe('gcode:\n  G28');
    expect(formatMacroGcodeForEditorView('')).toBe('gcode:\n');
    expect(formatMacroGcodeForEditorView('\n\n')).toBe('gcode:\n');
  });
});

describe('deriveCurrentMacroItems', () => {
  it('maps gcode_macro sections from every file and skips non-macro/commented sections', () => {
    const items = deriveCurrentMacroItems({
      'printer.cfg': {
        filename: 'printer.cfg',
        includes: [],
        header_comments: [],
        sections: [
          makeSection({
            section_name: 'START_PRINT',
            full_header: 'gcode_macro START_PRINT',
            line_number: 4,
            params: [
              makeParam('description', 'Start'),
              makeParam('description', 'commented duplicate', { is_commented_out: true }),
              makeParam('rename_existing', '_START'),
              makeParam('variable_x', '1'),
              makeParam('gcode', '\nG28'),
            ],
          }),
          makeSection({ section_name: 'HIDDEN', is_commented_out: true }),
          makeSection({ section_type: 'printer', section_name: 'printer', full_header: 'printer' }),
        ],
      },
      'macros.cfg': {
        filename: 'macros.cfg',
        includes: [],
        header_comments: [],
        sections: [
          makeSection({
            section_name: '',
            full_header: 'gcode_macro FALLBACK_NAME',
            line_number: 9,
            params: [makeParam('gcode', '\r\nG1 X1\r\n')],
          }),
        ],
      },
    });

    expect(items).toEqual([
      {
        key: 'config:printer.cfg:gcode_macro START_PRINT:4',
        source: 'config',
        title: 'START_PRINT',
        renameExisting: '_START',
        description: 'Start',
        variables: 'variable_x: 1',
        gcode: 'G28',
        sourceFile: 'printer.cfg',
        sourceHeader: 'gcode_macro START_PRINT',
        sourceLine: 4,
      },
      {
        key: 'config:macros.cfg:gcode_macro FALLBACK_NAME:9',
        source: 'config',
        title: 'FALLBACK_NAME',
        renameExisting: '',
        description: '',
        variables: '',
        gcode: 'G1 X1\n',
        sourceFile: 'macros.cfg',
        sourceHeader: 'gcode_macro FALLBACK_NAME',
        sourceLine: 9,
      },
    ]);
  });
});

describe('deriveAvailableBuiltInMacros', () => {
  function fileWith(...sectionTypes: string[]): Record<string, ConfigFile> {
    return {
      'printer.cfg': {
        filename: 'printer.cfg',
        includes: [],
        header_comments: [],
        sections: sectionTypes.map((type) => makeSection({ section_type: type, section_name: type, full_header: type })),
      },
    };
  }

  it('includes built-ins whose required sections exist (probe family matches any probe type)', () => {
    const items = deriveAvailableBuiltInMacros(fileWith('quad_gantry_level', 'bed_mesh', 'z_tilt', 'bltouch'));
    expect(items.map((item) => item.key)).toEqual([
      'builtin:quad_gantry_level',
      'builtin:bed_mesh',
      'builtin:z_tilt',
      'builtin:probe',
      'builtin:probe_accuracy',
      'builtin:probe_calibrate',
    ]);
    expect(items[1]).toEqual({
      key: 'builtin:bed_mesh',
      source: 'builtin',
      title: 'Bed Mesh',
      renameExisting: '',
      description: 'Probe the bed mesh using the saved bed_mesh section.',
      variables: '',
      gcode: 'BED_MESH_CALIBRATE',
      readOnly: true,
    });
  });

  it('returns nothing when required sections are absent', () => {
    expect(deriveAvailableBuiltInMacros(fileWith('printer', 'stepper_x'))).toEqual([]);
    expect(deriveAvailableBuiltInMacros({})).toEqual([]);
  });
});

describe('fuzzyFilterItems', () => {
  const items = [
    { title: 'PAID' },
    { title: 'PAID_OFF' },
    { title: 'OTHER', description: 'calls paid' },
    { title: 'UNRELATED' },
  ];

  it('returns the original array for empty or whitespace queries', () => {
    expect(fuzzyFilterItems(items, '')).toBe(items);
    expect(fuzzyFilterItems(items, '   ')).toBe(items);
  });

  it('ranks exact title > title substring > description match', () => {
    expect(fuzzyFilterItems(items, 'paid').map((item) => item.title))
      .toEqual(['PAID', 'PAID_OFF', 'OTHER']);
  });

  it('drops non-matching items', () => {
    expect(fuzzyFilterItems(items, 'zzz')).toEqual([]);
  });

  it('matches multi-word queries on all parts', () => {
    const list = [{ title: 'Bed Mesh', gcode: 'BED_MESH_CALIBRATE', description: '' }];
    expect(fuzzyFilterItems(list, 'bed mesh')).toEqual(list);
    // Scoring is additive: a query with any matching part still surfaces the item.
    expect(fuzzyFilterItems(list, 'bed missing')).toEqual(list);
    expect(fuzzyFilterItems(list, 'zzz missing')).toEqual([]);
  });
});
