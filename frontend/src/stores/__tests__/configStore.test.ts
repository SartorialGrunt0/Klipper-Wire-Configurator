import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ConfigFile, ConfigParam, ConfigSection, ValidationResult } from '@/types/config';
import { useConfigStore } from '@/stores/configStore';
import { planApprovedEditApply } from '@/utils/approvalApply';
import { selectSaveGateIssues } from '@/utils/saveGate';
import { configFile as makeConfigFile, configParam as makeParam, configSection as makeSection } from '@/test-utils/factories';

vi.mock('@/services/api', () => ({
  validateConfig: vi.fn(async (cf: ConfigFile) => ({
    has_errors: false,
    has_warnings: false,
    errors: [],
  })),
  validateProject: vi.fn(async () => ({})),
}));

const validResult: ValidationResult = {
  has_errors: false,
  has_warnings: false,
  errors: [],
};

beforeEach(() => {
  vi.useFakeTimers();
  useConfigStore.setState({
    configFiles: {},
    activeFile: 'printer.cfg',
    validation: {},
    schemas: {},
    selectedSection: null,
    selectedSectionFile: null,
    selectedSectionLine: null,
    originalTexts: {},
    isDirty: false,
    textParseErrors: {},
    pendingLineJump: null,
  });
});

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe('configStore file operations', () => {
  it('setConfigFile adds a file and preserves others', () => {
    useConfigStore.getState().setConfigFile('a.cfg', makeConfigFile());
    useConfigStore.getState().setConfigFile('b.cfg', makeConfigFile());
    expect(Object.keys(useConfigStore.getState().configFiles)).toEqual(['a.cfg', 'b.cfg']);
  });

  it('removeConfigFile deletes file, validation, and resets active file', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    store.setConfigFile('b.cfg', makeConfigFile());
    store.setActiveFile('a.cfg');
    store.setValidation('a.cfg', validResult);
    store.setTextParseError('a.cfg', 'boom');

    useConfigStore.getState().removeConfigFile('a.cfg');

    const state = useConfigStore.getState();
    expect(state.configFiles['a.cfg']).toBeUndefined();
    expect(state.validation['a.cfg']).toBeUndefined();
    expect(state.textParseErrors['a.cfg']).toBeUndefined();
    expect(state.activeFile).toBe('b.cfg');
    expect(state.isDirty).toBe(true);
  });

  it('removeConfigFile falls back to printer.cfg when no files remain', () => {
    useConfigStore.getState().setConfigFile('a.cfg', makeConfigFile());
    useConfigStore.getState().setActiveFile('a.cfg');
    useConfigStore.getState().removeConfigFile('a.cfg');
    expect(useConfigStore.getState().activeFile).toBe('printer.cfg');
  });

  it('removeConfigFile comments out include lines pointing at the deleted file', () => {
    const store = useConfigStore.getState();
    const printer = makeConfigFile([
      makeSection({ section_type: 'include', section_name: './KAMP/old.cfg', full_header: 'include ./KAMP/old.cfg' }),
      makeSection({ section_type: 'include', section_name: 'macros.cfg', full_header: 'include macros.cfg' }),
    ]);
    printer.includes = ['./KAMP/old.cfg', 'macros.cfg'];
    store.setConfigFile('printer.cfg', printer);
    store.setConfigFile('old.cfg', makeConfigFile());
    store.setConfigFile('macros.cfg', makeConfigFile());

    useConfigStore.getState().removeConfigFile('old.cfg');

    const state = useConfigStore.getState();
    expect(state.configFiles['old.cfg']).toBeUndefined();
    const includes = state.configFiles['printer.cfg'].sections.filter(
      (sec) => sec.section_type === 'include',
    );
    const deleted = includes.find((sec) => sec.section_name === './KAMP/old.cfg')!;
    const survivor = includes.find((sec) => sec.section_name === 'macros.cfg')!;
    expect(deleted.is_commented_out).toBe(true); // basename match on './KAMP/old.cfg'
    expect(survivor.is_commented_out).toBe(false);
    expect(state.configFiles['printer.cfg'].includes).toEqual(['macros.cfg']);
  });

  it('removeConfigFile leaves glob includes untouched', () => {
    const store = useConfigStore.getState();
    const printer = makeConfigFile([
      makeSection({ section_type: 'include', section_name: 'KAMP/*.cfg', full_header: 'include KAMP/*.cfg' }),
    ]);
    printer.includes = ['KAMP/*.cfg'];
    store.setConfigFile('printer.cfg', printer);
    store.setConfigFile('macros.cfg', makeConfigFile());

    useConfigStore.getState().removeConfigFile('macros.cfg');

    const inc = useConfigStore.getState().configFiles['printer.cfg'].sections[0];
    expect(inc.is_commented_out).toBe(false);
  });

  it('renameConfigFile moves the file and rewrites includes in other files', () => {
    const store = useConfigStore.getState();
    const a = makeConfigFile();
    const b = makeConfigFile();
    b.includes = ['a.cfg'];
    store.setConfigFile('a.cfg', a);
    store.setConfigFile('b.cfg', b);
    store.setTextParseError('a.cfg', 'boom');

    useConfigStore.getState().renameConfigFile('a.cfg', 'renamed.cfg');

    const state = useConfigStore.getState();
    expect(state.configFiles['a.cfg']).toBeUndefined();
    expect(state.configFiles['renamed.cfg'].filename).toBe('renamed.cfg');
    expect(state.configFiles['b.cfg'].includes).toEqual(['renamed.cfg']);
    expect(state.textParseErrors['a.cfg']).toBeUndefined();
    expect(state.textParseErrors['renamed.cfg']).toBe('boom');
  });

  it('renameConfigFile migrates the review frame; a rename never orphans a review (PR #36 B-3)', async () => {
    const { useChangeSetStore } = await import('@/stores/changeSetStore');
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    useChangeSetStore.getState().seedFrames({ 'printer.cfg': 'OLD FRAME\n' });

    useConfigStore.getState().renameConfigFile('printer.cfg', 'main.cfg');

    const frames = useChangeSetStore.getState().reviewFrames;
    expect(frames['printer.cfg']).toBeUndefined();
    expect(frames['main.cfg']).toBe('OLD FRAME\n');
    useChangeSetStore.getState().clear();
  });

  it('removeConfigFile drops the removed file\'s review frame', async () => {
    const { useChangeSetStore } = await import('@/stores/changeSetStore');
    const store = useConfigStore.getState();
    store.setConfigFile('extra.cfg', makeConfigFile());
    store.setConfigFile('printer.cfg', makeConfigFile());
    useChangeSetStore.getState().seedFrames({ 'extra.cfg': 'FRAME\n', 'printer.cfg': 'P\n' });

    useConfigStore.getState().removeConfigFile('extra.cfg');

    const frames = useChangeSetStore.getState().reviewFrames;
    expect(frames['extra.cfg']).toBeUndefined();
    expect(frames['printer.cfg']).toBe('P\n');
    useChangeSetStore.getState().clear();
  });

  it('renameConfigFile refuses to overwrite an existing target', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    store.setConfigFile('b.cfg', makeConfigFile());
    useConfigStore.getState().renameConfigFile('a.cfg', 'b.cfg');
    expect(useConfigStore.getState().configFiles['b.cfg']).toBeDefined();
    expect(useConfigStore.getState().configFiles['a.cfg']).toBeDefined();
  });

  it('renameConfigFile remaps the selected section file so the sidebar keeps working', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    store.setSelectedSection('mcu', 'printer.cfg', 3);

    useConfigStore.getState().renameConfigFile('printer.cfg', 'mainboard.cfg');

    const state = useConfigStore.getState();
    // The section header + line survive; the file pointer follows the rename.
    expect(state.selectedSection).toBe('mcu');
    expect(state.selectedSectionFile).toBe('mainboard.cfg');
    expect(state.selectedSectionLine).toBe(3);
  });

  it('renameConfigFile clears the selection when a DIFFERENT file is renamed', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    store.setConfigFile('toolhead.cfg', makeConfigFile());
    store.setSelectedSection('mcu toolhead', 'toolhead.cfg', 5);

    useConfigStore.getState().renameConfigFile('printer.cfg', 'mainboard.cfg');

    const state = useConfigStore.getState();
    expect(state.selectedSection).toBe('mcu toolhead');
    expect(state.selectedSectionFile).toBe('toolhead.cfg');
  });

  it('copyConfigFile deep-copies sections and params', () => {
    const store = useConfigStore.getState();
    const section = makeSection({
      params: [makeParam('serial'), makeParam('baud')],
    });
    store.setConfigFile('a.cfg', makeConfigFile([section]));

    useConfigStore.getState().copyConfigFile('a.cfg', 'copy.cfg');

    const copy = useConfigStore.getState().configFiles['copy.cfg'];
    expect(copy.filename).toBe('copy.cfg');
    expect(copy.sections[0].params[0].key).toBe('serial');
    // Section container is a new object...
    expect(copy.sections[0]).not.toBe(section);
    // ...and so is every param object and the params array itself
    expect(copy.sections[0].params).not.toBe(section.params);
    expect(copy.sections[0].params[0]).not.toBe(section.params[0]);
    expect(copy.sections[0].params[1]).not.toBe(section.params[1]);
    // Editing the copy must not leak into the original
    copy.sections[0].params[0].value = '/dev/ttyACM9';
    expect(section.params[0].value).toBe('x');
  });

  it('loadConfigs sets files and clears dirty state', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    store.markDirty();
    store.setTextParseError('a.cfg', 'stale boom');
    store.setSelectedSection('extruder', 'a.cfg', 12);
    store.setValidation('a.cfg', {
      has_errors: true,
      has_warnings: false,
      errors: [
        { section: 'mcu', severity: 'error', message: 'stale finding', param: 'serial', line_number: 1 },
      ],
    });
    useConfigStore.getState().loadConfigs({ 'new.cfg': makeConfigFile() });
    const state = useConfigStore.getState();
    expect(Object.keys(state.configFiles)).toEqual(['new.cfg']);
    expect(state.activeFile).toBe('new.cfg');
    expect(state.isDirty).toBe(false);
    expect(state.textParseErrors).toEqual({});
    // Stale whole-project findings must not survive the project switch:
    // getSaveButtonClass iterates the entire validation map, so a leftover
    // 'a.cfg' error would paint the NEW project's save button red.
    expect(state.validation).toEqual({});
    expect(state.validationText).toEqual({});
    // The stale section selection must not survive into the new project,
    // or it resolves against the wrong file and the sidebar shows it.
    expect(state.selectedSection).toBeNull();
    expect(state.selectedSectionFile).toBeNull();
    expect(state.selectedSectionLine).toBeNull();
  });

  it('clearAll resets everything', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    store.markDirty();
    store.setTextParseError('a.cfg', 'stale boom');
    store.setSelectedSection('extruder', 'a.cfg', 12);
    useConfigStore.getState().clearAll();
    const state = useConfigStore.getState();
    expect(state.configFiles).toEqual({});
    expect(state.activeFile).toBe('printer.cfg');
    expect(state.isDirty).toBe(false);
    expect(state.textParseErrors).toEqual({});
    expect(state.selectedSection).toBeNull();
    expect(state.selectedSectionFile).toBeNull();
    expect(state.selectedSectionLine).toBeNull();
  });
});

describe('configStore section operations', () => {
  it('addSection appends and marks dirty', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([]));
    useConfigStore.getState().addSection('printer.cfg', makeSection({ section_type: 'extruder', full_header: 'extruder' }));
    const state = useConfigStore.getState();
    expect(state.configFiles['printer.cfg'].sections).toHaveLength(1);
    expect(state.configFiles['printer.cfg'].sections[0].section_type).toBe('extruder');
    expect(state.isDirty).toBe(true);
  });

  it('updateSectionParam updates only the matching param', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([
      makeSection({ params: [makeParam('serial', 'old'), makeParam('baud', '250000')] }),
    ]));

    useConfigStore.setState({ isDirty: false });
    useConfigStore.getState().updateSectionParam('printer.cfg', 'mcu', 'serial', 'new');

    const params = useConfigStore.getState().configFiles['printer.cfg'].sections[0].params;
    expect(params.find((p) => p.key === 'serial')?.value).toBe('new');
    expect(params.find((p) => p.key === 'baud')?.value).toBe('250000');
    expect(useConfigStore.getState().isDirty).toBe(true);
  });

  it('updateSectionParam targets only the section matching full_header + line_number', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([
      makeSection({ full_header: 'mcu', line_number: 10, params: [makeParam('serial', 'first')] }),
      makeSection({ full_header: 'mcu', line_number: 20, params: [makeParam('serial', 'second')] }),
    ]));
    useConfigStore.setState({ isDirty: false });

    useConfigStore.getState().updateSectionParam('printer.cfg', 'mcu', 'serial', 'new', 20);

    const sections = useConfigStore.getState().configFiles['printer.cfg'].sections;
    expect(sections[0].params[0].value).toBe('first');
    expect(sections[1].params[0].value).toBe('new');
    expect(useConfigStore.getState().isDirty).toBe(true);
  });

  it('updateSectionParam with line_number 0 matches by header only (all duplicates)', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([
      makeSection({ full_header: 'mcu', line_number: 10, params: [makeParam('serial', 'first')] }),
      makeSection({ full_header: 'mcu', line_number: 20, params: [makeParam('serial', 'second')] }),
    ]));

    useConfigStore.getState().updateSectionParam('printer.cfg', 'mcu', 'serial', 'new', 0);

    const sections = useConfigStore.getState().configFiles['printer.cfg'].sections;
    expect(sections.map((sec) => sec.params[0].value)).toEqual(['new', 'new']);
  });

  it('addParam appends a parameter', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    useConfigStore.setState({ isDirty: false });
    useConfigStore.getState().addParam('printer.cfg', 'mcu', makeParam('new_key'));
    const params = useConfigStore.getState().configFiles['printer.cfg'].sections[0].params;
    expect(params.some((p) => p.key === 'new_key')).toBe(true);
    expect(useConfigStore.getState().isDirty).toBe(true);
  });

  it('removeParam removes the parameter', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([makeSection({ params: [makeParam('serial')] })]));
    useConfigStore.setState({ isDirty: false });
    useConfigStore.getState().removeParam('printer.cfg', 'mcu', 'serial');
    expect(useConfigStore.getState().configFiles['printer.cfg'].sections[0].params).toHaveLength(0);
    expect(useConfigStore.getState().isDirty).toBe(true);
  });

  it('toggleParamCommented flips is_commented_out', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([makeSection({ params: [makeParam('serial')] })]));
    useConfigStore.setState({ isDirty: false });
    useConfigStore.getState().toggleParamCommented('printer.cfg', 'mcu', 'serial');
    let params = useConfigStore.getState().configFiles['printer.cfg'].sections[0].params;
    expect(params[0].is_commented_out).toBe(true);
    expect(useConfigStore.getState().isDirty).toBe(true);
    useConfigStore.getState().toggleParamCommented('printer.cfg', 'mcu', 'serial');
    params = useConfigStore.getState().configFiles['printer.cfg'].sections[0].params;
    expect(params[0].is_commented_out).toBe(false);
  });

  it('upsertSection replaces an existing section by header', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([makeSection({ full_header: 'mcu' })]));
    useConfigStore.getState().upsertSection(
      'printer.cfg',
      makeSection({ full_header: 'mcu', params: [makeParam('serial', 'zzz')] }),
    );
    const sections = useConfigStore.getState().configFiles['printer.cfg'].sections;
    expect(sections).toHaveLength(1);
    expect(sections[0].params[0].value).toBe('zzz');
  });

  it('upsertSection appends when header does not exist', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([makeSection()]));
    useConfigStore.getState().upsertSection('printer.cfg', makeSection({ full_header: 'heater_bed', section_type: 'heater_bed' }));
    const sections = useConfigStore.getState().configFiles['printer.cfg'].sections;
    expect(sections.map((s) => s.full_header)).toEqual(['mcu', 'heater_bed']);
  });

  it('removeSection removes the matching section', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([
      makeSection({ full_header: 'mcu' }),
      makeSection({ full_header: 'extruder', section_type: 'extruder' }),
    ]));
    useConfigStore.getState().removeSection('printer.cfg', 'mcu');
    const sections = useConfigStore.getState().configFiles['printer.cfg'].sections;
    expect(sections.map((s) => s.full_header)).toEqual(['extruder']);
  });
});

describe('configStore includes', () => {
  it('addInclude inserts a section at the top and records the include', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([makeSection()]));
    useConfigStore.getState().addInclude('printer.cfg', 'macros.cfg');
    const state = useConfigStore.getState();
    const cf = state.configFiles['printer.cfg'];
    expect(cf.includes).toEqual(['macros.cfg']);
    expect(cf.sections[0].section_type).toBe('include');
    expect(cf.sections[0].section_name).toBe('macros.cfg');
    expect(state.isDirty).toBe(true);
  });

  it('addInclude reactivates an existing commented include instead of duplicating', () => {
    const commented = makeSection({
      section_type: 'include',
      section_name: 'macros.cfg',
      full_header: 'include macros.cfg',
      is_commented_out: true,
    });
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([commented]));
    useConfigStore.getState().addInclude('printer.cfg', 'macros.cfg');
    const sections = useConfigStore.getState().configFiles['printer.cfg'].sections;
    expect(sections).toHaveLength(1);
    expect(sections[0].is_commented_out).toBe(false);
  });

  it('removeInclude comments out the section and drops the include path', () => {
    const inc = makeSection({
      section_type: 'include',
      section_name: 'macros.cfg',
      full_header: 'include macros.cfg',
    });
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile([inc]));
    useConfigStore.getState().removeInclude('printer.cfg', 'macros.cfg');
    const state = useConfigStore.getState();
    const cf = state.configFiles['printer.cfg'];
    expect(cf.includes).toEqual([]);
    expect(cf.sections[0].is_commented_out).toBe(true);
  });
});

describe('configStore dirty / text parse error tracking', () => {
  it('setTextParseError records per-file errors; null clears them', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    useConfigStore.getState().setTextParseError('printer.cfg', 'boom');
    expect(useConfigStore.getState().textParseErrors['printer.cfg']).toBe('boom');

    useConfigStore.getState().setTextParseError('printer.cfg', null);
    expect(useConfigStore.getState().textParseErrors['printer.cfg']).toBeUndefined();
  });

  it('updateConfigFile sets the file, marks dirty, and preserves others', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    store.setConfigFile('b.cfg', makeConfigFile());

    const updated = makeConfigFile();
    updated.sections = [];
    useConfigStore.getState().updateConfigFile('a.cfg', updated);

    const state = useConfigStore.getState();
    expect(state.configFiles['a.cfg'].sections).toEqual([]);
    expect(state.configFiles['b.cfg']).toBeDefined();
    expect(state.isDirty).toBe(true);
  });

  it('raw setConfigFile does NOT mark dirty (load path semantics)', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    expect(useConfigStore.getState().isDirty).toBe(false);
  });

  it('updateConfigFile schedules revalidation', async () => {
    vi.useRealTimers();
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    useConfigStore.getState().updateConfigFile('printer.cfg', makeConfigFile());
    // Let the 500ms revalidation timer fire; the mocked validateConfig returns
    // a clean result, so validation must be present after it runs.
    await new Promise((resolve) => setTimeout(resolve, 700));
    expect(useConfigStore.getState().validation['printer.cfg']).toBeDefined();
  });

  it('multi-file updateConfigFile revalidates as a PROJECT, not per file', async () => {
    // Regression (2026-09-20): approving an AI edit wrote the edited file
    // with setConfigFile + a SINGLE-file validateConfig, so include-graph-
    // aware findings vanished and every macro defined in an included file
    // (CLEAN_NOZZLE from clean.cfg, AUX_FAN_* from aux_fan.cfg) reappeared
    // as unknown_gcode_command. Mutations must route through the project
    // validation pass whenever more than one file is loaded.
    vi.useRealTimers();
    const api = await import('@/services/api');
    vi.mocked(api.validateProject).mockClear();
    vi.mocked(api.validateConfig).mockClear();

    const store = useConfigStore.getState();
    const printer = makeConfigFile();
    printer.filename = 'printer.cfg';
    const clean = makeConfigFile();
    clean.filename = 'clean.cfg';
    store.setConfigFile('printer.cfg', printer);
    store.setConfigFile('clean.cfg', clean);

    const edited = makeConfigFile();
    edited.filename = 'printer.cfg';
    useConfigStore.getState().updateConfigFile('printer.cfg', edited);
    await new Promise((resolve) => setTimeout(resolve, 700));

    expect(api.validateProject).toHaveBeenCalledTimes(1);
    expect(api.validateConfig).not.toHaveBeenCalled();
  });

  it('markClean clears the dirty flag', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    store.markDirty();
    useConfigStore.getState().markClean();
    const state = useConfigStore.getState();
    expect(state.isDirty).toBe(false);
  });
});

describe('configStore line-jump requests (save gate findings → editor)', () => {
  it('requestLineJump stores the target; consumeLineJump clears it', () => {
    useConfigStore.getState().requestLineJump('macros.cfg', 42);
    expect(useConfigStore.getState().pendingLineJump).toEqual({ file: 'macros.cfg', line: 42 });
    useConfigStore.getState().consumeLineJump();
    expect(useConfigStore.getState().pendingLineJump).toBeNull();
  });

  it('clearAll resets a pending line jump', () => {
    useConfigStore.getState().requestLineJump('a.cfg', 5);
    useConfigStore.getState().clearAll();
    expect(useConfigStore.getState().pendingLineJump).toBeNull();
  });

  it('loadConfigs resets a pending line jump', () => {
    useConfigStore.getState().requestLineJump('a.cfg', 5);
    useConfigStore.getState().loadConfigs({ 'new.cfg': makeConfigFile() });
    expect(useConfigStore.getState().pendingLineJump).toBeNull();
  });
});

describe('configStore validation helpers', () => {
  it('getSection finds a section by header', () => {
    const store = useConfigStore.getState();
    const section = makeSection({ full_header: 'mcu' });
    store.setConfigFile('printer.cfg', makeConfigFile([section]));
    const found = useConfigStore.getState().getSection('printer.cfg', 'mcu');
    expect(found).toBe(section);
  });

  it('getSection returns undefined for a missing section', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    expect(useConfigStore.getState().getSection('printer.cfg', 'nope')).toBeUndefined();
  });

  it('getSectionErrors collects error messages for a header', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    store.setValidation('printer.cfg', {
      has_errors: true,
      has_warnings: false,
      errors: [
        { section: 'mcu', severity: 'error', message: 'missing serial', param: 'serial', line_number: 1 },
        { section: 'mcu', severity: 'warning', message: 'ignored warning', param: 'x', line_number: 1 },
        { section: 'other', severity: 'error', message: 'other section', param: '', line_number: 2 },
      ],
    });
    const errors = useConfigStore.getState().getSectionErrors('mcu');
    expect(errors).toEqual(['missing serial']);
  });

  it('setSelectedSection carries file + line for duplicate-header safety', () => {
    const store = useConfigStore.getState();
    store.setSelectedSection('gcode_macro LEVEL_BED', 'macros.cfg', 12);
    expect(useConfigStore.getState().selectedSection).toBe('gcode_macro LEVEL_BED');
    expect(useConfigStore.getState().selectedSectionFile).toBe('macros.cfg');
    expect(useConfigStore.getState().selectedSectionLine).toBe(12);
  });

  it('setSelectedSection with null header clears carried context', () => {
    const store = useConfigStore.getState();
    store.setSelectedSection('gcode_macro LEVEL_BED', 'macros.cfg', 12);
    store.setSelectedSection(null);
    expect(useConfigStore.getState().selectedSection).toBeNull();
    expect(useConfigStore.getState().selectedSectionFile).toBeNull();
    expect(useConfigStore.getState().selectedSectionLine).toBeNull();
  });
});

describe('approved tool edits land dirty and clear on save', () => {
  it('an approved upsert marks the project dirty but never saved', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    store.markClean();
    expect(useConfigStore.getState().isDirty).toBe(false);

    // Mirrors ChatDialog.applyApprovedToolEdits: the backend's staged,
    // validated post-op text goes into the store as an unsaved change.
    const plan = planApprovedEditApply([
      { file: 'printer.cfg', op: 'set_param', summary: 'set max_accel = 12000', newText: '[printer]\nmax_accel: 12000\n' },
    ]);
    expect(plan.upserts.map((u) => u.file)).toEqual(['printer.cfg']);
    for (const { file } of plan.upserts) {
      useConfigStore.getState().updateConfigFile(file, makeConfigFile());
    }

    // Approve ≠ save: the change is dirty and present in the editor.
    expect(useConfigStore.getState().isDirty).toBe(true);
    expect(useConfigStore.getState().configFiles['printer.cfg']).toBeDefined();

    // The save menu's job: writing to disk clears the dirty flag.
    useConfigStore.getState().markClean();
    expect(useConfigStore.getState().isDirty).toBe(false);
  });

  it('a delete-only approval dirties the project and drops the file', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', makeConfigFile());
    store.setConfigFile('macros.cfg', makeConfigFile());
    store.markClean();

    const plan = planApprovedEditApply([
      { file: 'macros.cfg', op: 'delete_file', summary: 'delete macros.cfg', newText: '' },
    ]);
    expect(plan.upserts).toEqual([]);
    expect(plan.deletes).toEqual(['macros.cfg']);

    plan.deletes.forEach((file) => useConfigStore.getState().removeConfigFile(file));
    useConfigStore.getState().markDirty();

    expect(useConfigStore.getState().configFiles['macros.cfg']).toBeUndefined();
    expect(useConfigStore.getState().isDirty).toBe(true);
  });
});

describe('configStore.markCleanIfMatchesDisk (post-hoc undo)', () => {
  it('clears the flag when every file matches the text on disk', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', { ...makeConfigFile(), raw_text: 'a: 1\n' });
    useConfigStore.setState({ originalTexts: { 'printer.cfg': 'a: 1\n' }, isDirty: true });

    useConfigStore.getState().markCleanIfMatchesDisk();
    expect(useConfigStore.getState().isDirty).toBe(false);
  });

  it('keeps the flag while any file still differs from disk', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', { ...makeConfigFile(), raw_text: 'a: 2\n' });
    useConfigStore.setState({ originalTexts: { 'printer.cfg': 'a: 1\n' }, isDirty: true });

    useConfigStore.getState().markCleanIfMatchesDisk();
    expect(useConfigStore.getState().isDirty).toBe(true);
  });

  it('keeps the flag when a file was deleted from the project', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('printer.cfg', { ...makeConfigFile(), raw_text: 'a: 1\n' });
    useConfigStore.setState({
      originalTexts: { 'printer.cfg': 'a: 1\n', 'macros.cfg': 'b: 1\n' },
      isDirty: true,
    });

    useConfigStore.getState().markCleanIfMatchesDisk();
    expect(useConfigStore.getState().isDirty).toBe(true);
  });
});

describe('startupPhase (graph loading indicator)', () => {
  it('is "loading" on a fresh store — a page load shows the indicator, never a blank canvas', async () => {
    vi.resetModules();
    const { useConfigStore: freshStore } = await import('@/stores/configStore');
    expect(freshStore.getState().startupPhase).toBe('loading');
  });

  it('setStartupPhase transitions the phase', () => {
    useConfigStore.getState().setStartupPhase('ready');
    expect(useConfigStore.getState().startupPhase).toBe('ready');
    useConfigStore.getState().setStartupPhase('empty');
    expect(useConfigStore.getState().startupPhase).toBe('empty');
  });

  it('clearAll does NOT reset startupPhase — the startup failure path calls clearAll THEN decides the phase itself', () => {
    useConfigStore.getState().setStartupPhase('ready');
    useConfigStore.getState().clearAll();
    expect(useConfigStore.getState().startupPhase).toBe('ready');
  });
});

describe('textParseErrors end-to-end law (the leave-flush clean path depends on it)', () => {
  // Round-3 ledger item L5: util tests only spy that setTextParseError was
  // CALLED on a clean leave; what actually unblocks the app is the store's
  // DELETE semantics — a future refactor that stores an empty string
  // instead of deleting would pass every spy and silently re-block saves.
  it('setTextParseError(file, null) DELETES the key: the save gate unblocks and the banner map reads empty for the file', () => {
    const store = useConfigStore.getState();
    store.setConfigFile('a.cfg', makeConfigFile());
    store.setTextParseError('a.cfg', 'boom');

    // Set state: the hard block is visible to BOTH consumers —
    expect(selectSaveGateIssues({}, ['a.cfg'], useConfigStore.getState().textParseErrors).blocked).toEqual(['a.cfg']);
    expect('a.cfg' in useConfigStore.getState().textParseErrors).toBe(true); // Toolbar banner predicate

    store.setTextParseError('a.cfg', null);

    const after = useConfigStore.getState().textParseErrors;
    expect('a.cfg' in after).toBe(false); // key DELETED, not emptied
    expect(after['a.cfg']).toBeUndefined();
    expect(selectSaveGateIssues({}, ['a.cfg'], after).blocked).toEqual([]);
  });

  it('re-clearing an unset file is a no-op (the flush may call null unconditionally)', () => {
    const before = useConfigStore.getState().textParseErrors;
    useConfigStore.getState().setTextParseError('never-set.cfg', null);
    expect(useConfigStore.getState().textParseErrors).toBe(before); // identity-stable set-state
  });
});
