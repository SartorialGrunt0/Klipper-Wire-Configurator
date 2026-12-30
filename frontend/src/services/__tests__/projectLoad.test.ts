import { beforeEach, describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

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

  it('clears stale queued text ops for the files it merges (loaded content is ground truth)', () => {
    // B4: queued ops describe the PRE-load project. An updateText op for a
    // section the loaded text carries rewrites that text the instant
    // setConfigFile lands it (its flush reads only the text); an add op
    // appends a section the loaded project never had. Either way the merge
    // must clear the ops first — loaded content is ground truth.
    useConfigStore.setState({
      configFiles: {
        // No raw_text: the shape that queues ops in the first place.
        'printer.cfg': { filename: 'printer.cfg', sections: [], includes: [], header_comments: [] },
      },
      pendingTextOps: {
        'printer.cfg': [
          { kind: 'updateText', header: 'printer', text: '[printer]\nkinematics: STALE\n' },
          {
            kind: 'add',
            section: { section_type: 'fan', section_name: '', full_header: 'fan', line_number: 0, params: [], header_comments: [] },
          },
        ],
      },
    });
    loadProjectIntoStores({
      files: {
        'printer.cfg': { config: cfg('printer.cfg', '[printer]\nkinematics: corexy\n'), validation: val, raw_text: '[printer]\nkinematics: corexy\n' },
      },
    });
    const state = useConfigStore.getState();
    expect(state.configFiles['printer.cfg'].raw_text).toBe('[printer]\nkinematics: corexy\n');
    expect(state.pendingTextOps['printer.cfg'] ?? []).toEqual([]);
  });
});

describe('loadProjectIntoStores call sites (D-13 staging lock)', () => {
  const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
  const read = (rel: string) => readFileSync(path.join(srcDir, rel), 'utf8');

  it('ImportDialog stages with setBaseline: false (imported files stay unsaved)', () => {
    const src = read('components/dialogs/ImportDialog.tsx');
    expect(src).toMatch(/loadProjectIntoStores\([^;]*?\{\s*setBaseline:\s*false\s*\}\s*\)/);
  });

  it('boot/revert/open-from-host callers keep the default baseline seeding', () => {
    // The App startup effect moved to hooks/useProjectBoot (LF-F8a); the
    // lock follows the call site, not the file it used to live in.
    for (const rel of ['hooks/useProjectBoot.ts', 'components/dialogs/RevertDialog.tsx', 'components/dialogs/OpenFromPiDialog.tsx']) {
      const src = read(rel);
      const calls = [...src.matchAll(/loadProjectIntoStores\(([\s\S]*?)\);/g)];
      expect(calls.length, `${rel} must call loadProjectIntoStores`).toBeGreaterThan(0);
      for (const call of calls) {
        expect(call[1], `${rel} must not pass options (including nested-paren args)`).not.toMatch(/setBaseline/);
      }
    }
  });
});
