import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/services/api', () => ({
  validateConfig: vi.fn(async () => ({ has_errors: false, has_warnings: false, errors: [] })),
  validateProject: vi.fn(async () => ({})),
}));

import { loadProjectIntoStores } from '@/services/graphSync';
import { useConfigStore } from '@/stores/configStore';
import type { ConfigFile, ValidationResult } from '@/types/config';

const cfg = (filename: string, raw_text = ''): ConfigFile => ({
  filename,
  sections: [],
  includes: [],
  header_comments: [],
  raw_text,
});

const val: ValidationResult = { has_errors: false, has_warnings: false, errors: [] };

beforeEach(() => {
  useConfigStore.setState({
    configFiles: {},
    validation: {},
    originalTexts: {},
    isDirty: false,
    activeFile: undefined,
  });
});

describe('loadProjectIntoStores (D-13)', () => {
  it('loads models + validations and seeds originalTexts from raw_text', () => {
    const result = loadProjectIntoStores({
      files: {
        'printer.cfg': { config: cfg('printer.cfg', '[printer]\n'), validation: val, raw_text: '[printer]\n' },
        'macros.cfg': { config: cfg('macros.cfg', ''), validation: val, raw_text: '' },
      },
    });

    const state = useConfigStore.getState();
    expect(Object.keys(state.configFiles).sort()).toEqual(['macros.cfg', 'printer.cfg']);
    expect(Object.keys(state.validation).sort()).toEqual(['macros.cfg', 'printer.cfg']);
    expect(state.originalTexts).toEqual({ 'printer.cfg': '[printer]\n' });
    expect(result.allConfigs['printer.cfg']).toBe(state.configFiles['printer.cfg']);
    expect(result.allValidations['macros.cfg']).toBe(state.validation['macros.cfg']);
  });

  it('does not touch the baseline when setBaseline is false (Import staging)', () => {
    useConfigStore.setState({ originalTexts: { 'printer.cfg': 'HOST COPY\n' } });
    loadProjectIntoStores(
      {
        files: {
          'printer.cfg': { config: cfg('printer.cfg', 'STAGED\n'), validation: val, raw_text: 'STAGED\n' },
          'new.cfg': { config: cfg('new.cfg', 'NEW\n'), validation: val, raw_text: 'NEW\n' },
        },
      },
      { setBaseline: false },
    );

    const state = useConfigStore.getState();
    expect(state.configFiles['printer.cfg'].raw_text).toBe('STAGED\n');
    expect(state.configFiles['new.cfg']).toBeDefined();
    expect(state.originalTexts).toEqual({ 'printer.cfg': 'HOST COPY\n' });
  });

  it('keeps an existing baseline when a file carries no raw_text', () => {
    useConfigStore.setState({ originalTexts: { 'printer.cfg': 'OLD\n' } });
    loadProjectIntoStores({
      files: {
        'printer.cfg': { config: cfg('printer.cfg', ''), validation: val, raw_text: '' },
      },
    });
    expect(useConfigStore.getState().originalTexts).toEqual({ 'printer.cfg': 'OLD\n' });
  });
});
