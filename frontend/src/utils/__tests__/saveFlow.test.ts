import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ConfigFile } from '@/types/config';

/**
 * Ledger L2 (#100) — the save path flushes pending TEXT DRAFTS before it
 * composes any payload.
 *
 * The editor mirrors typed text into `liveTexts` on every keystroke, but the
 * parse that folds a draft into the MODEL (raw_text + sections) waits on the
 * ~800ms debounce. Save composes its payload from the model — so anything
 * typed inside that window was missing from the file on disk (and a tab close
 * lost it outright). The fix reuses PR #83's flushPendingTextDraft and routes
 * every manual save through it BEFORE payload composition, at the single
 * chokepoint all save paths share (ApplyDialog.handleApply — Toolbar's Save
 * button and Ctrl/Cmd+S both just open that dialog; the source locks below
 * pin that no other module reaches applyNativeConfig).
 *
 * Law pins here:
 *  1. draft text with a pending debounce lands in the saved payload verbatim;
 *  2. clean drafts cause no extra work (no parse, no history, no write), and a
 *     whitespace-only draft is synced into the model with no parse and no
 *     history entry (L3 — it must still reach the payload);
 *  3. a parse-failing draft surfaces via textParseErrors and the EXISTING
 *     save gate blocks the save (selectSaveGateIssues `blocked`);
 *  4. source locks: the flush sits before the payload composition in
 *     handleApply, the pagehide handler starts the flush chain, and the
 *     ApplyDialog remains the single applyNativeConfig call site.
 */

vi.mock('@/services/api', () => ({
  parseConfigText: vi.fn(async (text: string, filename: string) => ({
    config: {
      filename,
      sections: [],
      includes: [],
      header_comments: [],
      raw_text: text,
    },
  })),
  exportConfig: vi.fn(async (cf: ConfigFile) => cf.raw_text ?? '# exported'),
  validateConfig: vi.fn(async () => ({ has_errors: false, has_warnings: false, errors: [] })),
  validateProject: vi.fn(async () => ({})),
}));

import * as api from '@/services/api';
import { useConfigStore } from '@/stores/configStore';
import { useGraphStore } from '@/stores/graphStore';
import { flushDraftsBeforeSave } from '../saveFlow';
import { exportConfigText } from '../exportConfig';
import { selectSaveGateIssues } from '../saveGate';

function cfg(filename: string, rawText: string): ConfigFile {
  return { filename, sections: [], includes: [], header_comments: [], raw_text: rawText };
}

const PRINTER_TEXT = '[mcu]\nserial: /dev/ttyUSB0\n';

function seed(liveTexts: Record<string, string> = {}) {
  useGraphStore.setState({ undoStack: [], redoStack: [] });
  useConfigStore.setState({
    configFiles: { 'printer.cfg': cfg('printer.cfg', PRINTER_TEXT) },
    activeFile: 'printer.cfg',
    validation: {},
    validationText: {},
    schemas: {},
    selectedSection: null,
    selectedSectionFile: null,
    selectedSectionLine: null,
    originalTexts: { 'printer.cfg': PRINTER_TEXT },
    liveTexts,
    pendingTextOps: {},
    isDirty: true,
    textParseErrors: {},
    pendingLineJump: null,
  });
}

const exportPayload = (): ConfigFile => {
  const calls = (api.exportConfig as ReturnType<typeof vi.fn>).mock.calls;
  return calls[calls.length - 1][0] as ConfigFile;
};

beforeEach(() => {
  vi.clearAllMocks();
});

describe('flushDraftsBeforeSave (#100: the debounce window must not eat saves)', () => {
  it('lands draft text typed inside the debounce window in the saved payload', async () => {
    const draft = `${PRINTER_TEXT}\n[fan]\npin: PB0\n`;
    seed({ 'printer.cfg': draft });

    await flushDraftsBeforeSave();
    // This mirrors handleApply's composition: read the model, export through
    // the seam. Before the fix the model still held PRINTER_TEXT and the
    // payload shipped without the fan the user had typed.
    await exportConfigText(useConfigStore.getState().configFiles['printer.cfg']);

    expect(exportPayload().raw_text).toBe(draft);
    expect(useConfigStore.getState().configFiles['printer.cfg'].raw_text).toBe(draft);
    // The flush owns the same write law as the debounce: one undo step.
    expect(useGraphStore.getState().undoStack).toHaveLength(1);
  });

  it('a verbatim-equal draft causes no extra work — no parse, no history push, no model write', async () => {
    seed({ 'printer.cfg': PRINTER_TEXT }); // strict-equal: nothing outstanding
    const modelBefore = useConfigStore.getState().configFiles['printer.cfg'];

    await flushDraftsBeforeSave();

    expect(api.parseConfigText).not.toHaveBeenCalled();
    expect(useConfigStore.getState().configFiles['printer.cfg']).toBe(modelBefore);
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
  });

  it('a whitespace-only draft is synced into the model without churn (L3)', async () => {
    // Ledger L3 changed the norm-equal half of this suite's "clean" law: a
    // buffer that differs from raw_text only by newlines/trailing space used
    // to be skipped entirely, so the whitespace never reached the model (and
    // never reached the file this payload is exported from). It now lands —
    // but still with no parse round-trip and no undo step.
    const draft = `${PRINTER_TEXT}\n`;
    seed({ 'printer.cfg': draft });

    await flushDraftsBeforeSave();

    expect(api.parseConfigText).not.toHaveBeenCalled();
    expect(useConfigStore.getState().configFiles['printer.cfg'].raw_text).toBe(draft);
    expect(useGraphStore.getState().undoStack).toHaveLength(0);
  });

  it('a parse-failing draft blocks the save through the existing textParseErrors gate', async () => {
    (api.parseConfigText as ReturnType<typeof vi.fn>).mockRejectedValueOnce(
      new Error('bad indent'),
    );
    seed({ 'printer.cfg': 'BROKEN {{{' });
    const modelBefore = useConfigStore.getState().configFiles['printer.cfg'];

    await flushDraftsBeforeSave();

    // Last-good model held, error surfaced (debounce parity)…
    expect(useConfigStore.getState().configFiles['printer.cfg']).toBe(modelBefore);
    expect(useConfigStore.getState().textParseErrors['printer.cfg']).toContain('bad indent');
    // …and the gate ApplyDialog consults hard-blocks the file.
    const gate = selectSaveGateIssues({}, ['printer.cfg'], useConfigStore.getState().textParseErrors);
    expect(gate.blocked).toContain('printer.cfg');
  });

  it('flushes every file with a mirrored buffer, not just the active one', async () => {
    seed({ 'printer.cfg': `${PRINTER_TEXT}# touched\n`, 'moonraker.conf': 'moonraker draft\n' });
    useConfigStore.getState().setConfigFile('moonraker.conf', cfg('moonraker.conf', 'old\n'));

    await flushDraftsBeforeSave();

    expect(useConfigStore.getState().configFiles['printer.cfg'].raw_text).toContain('# touched');
    expect(useConfigStore.getState().configFiles['moonraker.conf'].raw_text).toBe('moonraker draft\n');
  });
});

describe('save/pagehide wiring source locks (#100)', () => {
  const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');

  const listSources = (dir: string): string[] => {
    const out: string[] = [];
    for (const entry of readdirSync(dir, { withFileTypes: true })) {
      const full = path.join(dir, entry.name);
      if (entry.isDirectory()) {
        if (entry.name === '__tests__' || entry.name === 'node_modules') continue;
        out.push(...listSources(full));
      } else if (/\.tsx?$/.test(entry.name)) {
        out.push(full);
      }
    }
    return out;
  };

  it('ApplyDialog flushes before it composes the save payload', () => {
    const src = readFileSync(path.join(srcDir, 'components', 'dialogs', 'ApplyDialog.tsx'), 'utf8');
    const flush = src.indexOf('await flushDraftsBeforeSave({ files })');
    const gateCheck = src.indexOf('.textParseErrors;\n    const blockedFile');
    const payload = src.indexOf('const exportedFiles: Record<string, string> = {};');
    const apply = src.indexOf('api.applyNativeConfig(');
    // Positive controls: every landmark must exist before ordering can mean anything.
    expect(flush).toBeGreaterThan(-1);
    expect(gateCheck).toBeGreaterThan(flush); // flush lands errors BEFORE the block check reads them
    expect(payload).toBeGreaterThan(gateCheck);
    expect(apply).toBeGreaterThan(payload);
  });

  it('the pagehide handler starts the flush chain (best-effort, documented)', () => {
    const src = readFileSync(path.join(srcDir, 'App.tsx'), 'utf8');
    const handler = src.indexOf("window.addEventListener('pagehide'");
    expect(handler).toBeGreaterThan(-1);
    const flush = src.indexOf('flushDraftsBeforeSave', handler - 2000);
    expect(flush).toBeGreaterThan(-1);
    expect(src.slice(handler - 2000, handler + 200)).toContain('flushDraftsBeforeSave');
  });

  it('ApplyDialog stays the single applyNativeConfig call site — the flush cannot be bypassed', () => {
    const offenders = listSources(srcDir).filter(
      (file) =>
        /api\.applyNativeConfig\(/.test(readFileSync(file, 'utf8')) &&
        !file.endsWith(path.join('components', 'dialogs', 'ApplyDialog.tsx')),
    );
    expect(offenders.map((f) => path.relative(srcDir, f))).toEqual([]);
  });
});

describe('round-1 review law fixes (R1)', () => {
  it('R1-F2 SCOPE: files outside the payload list are not flushed', async () => {
    seed({ 'printer.cfg': '[mcu]\nserial: /dev/ttyUSB0\n# typed\n', 'shelf.cfg': '# shelf model\n# typed too\n' });
    useConfigStore.setState((s) => ({
      configFiles: { ...s.configFiles, 'shelf.cfg': cfg('shelf.cfg', '# shelf model\n') },
    }));
    const before = vi.mocked(api.parseConfigText).mock.calls.length;
    await flushDraftsBeforeSave({ files: ['printer.cfg'] });
    expect(vi.mocked(api.parseConfigText).mock.calls.length).toBe(before + 1); // only the payload file
    expect(useConfigStore.getState().configFiles['shelf.cfg'].raw_text).toBe('# shelf model\n'); // shelf untouched
  });

  it('R1-F3 SILENCE: a failing parse on the unload path never writes textParseErrors', async () => {
    seed({ 'printer.cfg': PRINTER_TEXT + '# typed\n' });
    const spy = vi.mocked(api.parseConfigText).mockRejectedValueOnce(new TypeError('fetch aborted'));
    await flushDraftsBeforeSave({ files: ['printer.cfg'], silent: true });
    expect(useConfigStore.getState().textParseErrors['printer.cfg']).toBeUndefined();
    spy.mockImplementation((text: string, filename?: string) => Promise.resolve({
      config: { filename: filename ?? 'printer.cfg', sections: [], includes: [], header_comments: [], raw_text: text },
      validation: { has_errors: false, has_warnings: false, errors: [] },
    }));
  });

  it('R1-F3/F4 source locks: bfcache-gated silent pagehide; latched, feedback-first, payload-scoped save flush', () => {
    const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
    const src = readFileSync(path.join(srcDir, 'App.tsx'), 'utf8');
    expect(src).toMatch(/event\.persisted[\s\S]{0,120}flushDraftsBeforeSave\(\{ silent: true \}\)\.catch\(\(\) => \{\}\)/);
    const dlg = readFileSync(path.join(srcDir, 'components', 'dialogs', 'ApplyDialog.tsx'), 'utf8');
    const apply = dlg.slice(dlg.indexOf('const handleApply = useCallback'));
    expect(apply).toContain('if (applyingRef.current) return;');
    expect(apply.indexOf("setStatus('exporting')")).toBeLessThan(apply.indexOf('flushDraftsBeforeSave({ files })'));
    expect(apply.indexOf('flushDraftsBeforeSave({ files })')).toBeLessThan(apply.indexOf('const parseErrors = useConfigStore.getState().textParseErrors'));
    expect(apply).toContain('} finally {');
  });
});

  it('R2-F1 regression: buffer-ahead -> queued section op -> text lands (drain) -> flush keeps the op in the payload', async () => {
    // The drain path of the queue advances raw_text past the landed text. If
    // it left the mirror on the landed text, the mirror would read as a
    // pending draft and this very flush would parse it back OVER the drained
    // op (silent loss of a graph-side section at Save).
    const AHEAD = PRINTER_TEXT + '# typed\n';
    seed({ 'printer.cfg': AHEAD });
    useConfigStore.getState().addSection('printer.cfg', {
      section_type: 'fan', section_name: '', full_header: 'fan', line_number: 0,
      params: [{ key: 'pin', value: 'PD2', comment: '', is_commented_out: false }],
      header_comments: [],
    });
    expect(useConfigStore.getState().pendingTextOps['printer.cfg']).toHaveLength(1);
    // The text lands: updateConfigFile(parsed draft) drains the queue.
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    useConfigStore.getState().updateConfigFile('printer.cfg', { ...cf, raw_text: AHEAD });
    const st = useConfigStore.getState();
    expect(st.pendingTextOps['printer.cfg'] ?? []).toHaveLength(0);
    expect(st.configFiles['printer.cfg'].raw_text).toContain('[fan]');
    expect(st.liveTexts['printer.cfg']).toBe(st.configFiles['printer.cfg'].raw_text); // R2 mirror law
    const calls = vi.mocked(api.parseConfigText).mock.calls.length;
    await flushDraftsBeforeSave({ files: ['printer.cfg'] });
    expect(vi.mocked(api.parseConfigText).mock.calls.length).toBe(calls); // nothing pending: clean, no parse
    const saved = await exportConfigText(useConfigStore.getState().configFiles['printer.cfg']);
    expect(saved).toContain('[fan]');
    expect(saved).toContain('PD2');
  });

describe('round-3 review law fixes (R3)', () => {
  it('R3-F1 undo: an undone graph-side edit stays undone across a save flush', async () => {
    seed({ 'printer.cfg': PRINTER_TEXT });
    const g = useGraphStore.getState();
    g.pushHistory();
    useConfigStore.getState().addSection('printer.cfg', {
      section_type: 'fan', section_name: '', full_header: 'fan', line_number: 0,
      params: [{ key: 'pin', value: 'PD2', comment: '', is_commented_out: false }],
      header_comments: [],
    });
    expect(useConfigStore.getState().configFiles['printer.cfg'].raw_text).toContain('[fan]');
    useGraphStore.getState().undo();
    const st = useConfigStore.getState();
    expect(st.configFiles['printer.cfg'].raw_text).toBe(PRINTER_TEXT);
    expect(st.liveTexts['printer.cfg']).toBe(PRINTER_TEXT); // mirror co-written with the restore
    const calls = vi.mocked(api.parseConfigText).mock.calls.length;
    await flushDraftsBeforeSave({ files: ['printer.cfg'] });
    expect(vi.mocked(api.parseConfigText).mock.calls.length).toBe(calls); // nothing outstanding
    expect(useConfigStore.getState().configFiles['printer.cfg'].raw_text).toBe(PRINTER_TEXT); // undo survived
  });

  it('R3-F3 import merge: loadProjectIntoStores drops mirrors/parse-errors per imported file, keeps untouched drafts', async () => {
    seed({ 'printer.cfg': PRINTER_TEXT + '# stale session buffer\n', 'other.cfg': 'other.cfg = kept draft\n' });
    useConfigStore.setState((st) => ({ textParseErrors: { ...st.textParseErrors, 'printer.cfg': 'stale parse failure' } }));
    const { loadProjectIntoStores } = await import('@/services/graphSync');
    loadProjectIntoStores({
      files: { 'printer.cfg': { config: cfg('printer.cfg', '# imported\n'), validation: { has_errors: false, has_warnings: false, errors: [] }, raw_text: '# imported\n' } },
    });
    const st = useConfigStore.getState();
    expect('printer.cfg' in st.liveTexts).toBe(false); // replaced world's mirror gone
    expect(st.liveTexts['other.cfg']).toBe('other.cfg = kept draft\n'); // untouched file keeps its draft
    expect('printer.cfg' in st.textParseErrors).toBe(false); // old-world parse failure cleared; import carries its own
  });

  it('R3-F1b undo: ops queued behind an ahead buffer die with the undone world (no drain resurrection)', async () => {
    seed({ 'printer.cfg': PRINTER_TEXT + '# typed\n' });
    useGraphStore.getState().pushHistory();
    useConfigStore.getState().addSection('printer.cfg', {
      section_type: 'fan', section_name: '', full_header: 'fan', line_number: 0,
      params: [{ key: 'pin', value: 'PD2', comment: '', is_commented_out: false }],
      header_comments: [],
    });
    expect(useConfigStore.getState().pendingTextOps['printer.cfg']).toHaveLength(1); // queued behind the ahead buffer
    useGraphStore.getState().undo();
    expect(useConfigStore.getState().pendingTextOps['printer.cfg'] ?? []).toHaveLength(0);
    const calls = vi.mocked(api.parseConfigText).mock.calls.length;
    await flushDraftsBeforeSave({ files: ['printer.cfg'] });
    expect(vi.mocked(api.parseConfigText).mock.calls.length).toBe(calls);
    expect(useConfigStore.getState().configFiles['printer.cfg'].raw_text).toBe(PRINTER_TEXT); // undone add NOT resurrected
  });

  it('R3 source locks: undo/redo co-write the mirrors + clear the queue; cross-file replace publishes its mirror', () => {
    const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
    const gs = readFileSync(path.join(srcDir, 'stores', 'graphStore.ts'), 'utf8');
    expect(gs.match(/liveTexts: coWriteMirrors\(state\.liveTexts, (prev|next)\.configFiles\),/g)).toHaveLength(2);
    const fr = readFileSync(path.join(srcDir, 'hooks', 'useEditorFindReplace.ts'), 'utf8');
    const cross = fr.slice(fr.indexOf('foldExternalEdit(file, nextText);'));
    expect(cross).toContain('st.setLiveText(file, nextText)');
  });
});

// ---- dogfood review-round pins (2027-01, #103/#104 era) ----
const stripComments = (t: string) =>
  t.replace(/\/\*[\s\S]*?\*\//g, '').replace(/^\s*\/\/.*$/gm, '');
const ARM_RE = /(^|\n)\s*useGraphStore\.getState\(\)\.pushHistory\(\);/;
const ADD_MUTATIONS = [
  'addHardwareNode(', 'addSubComponentNode(', 'addFeatureNode(',
  'addSection(', 'updateConfigFile(', 'upsertSection(',
];
/** True iff the snippet arms undo strictly BEFORE its first graph/config
 *  mutation. Comments are stripped first — prose never counts as an arm. */
function armsBeforeMutation(src: string): boolean {
  const t = stripComments(src);
  const push = t.search(ARM_RE);
  if (push === -1) return false;
  const muts = ADD_MUTATIONS.map((m) => t.indexOf(m)).filter((i) => i >= 0);
  return muts.length === 0 ? true : push < Math.min(...muts);
}
/** Handler region from its `const NAME = ` line to the next top-level
 *  `const`; a missing end boundary FAILS — never silently means "EOF". */
function handlerBody(src: string, name: string, file: string): string {
  const start = src.indexOf(`const ${name} =`);
  expect(start, `${file} ${name} anchor`).toBeGreaterThan(-1);
  const end = src.indexOf('\n  const ', start + name.length);
  expect(end, `${file} ${name} end boundary`).toBeGreaterThan(start);
  return src.slice(start, end);
}

describe('undo arming law for every graph/config add entry point (#103)', () => {
  const srcDir2 = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
  it('detector self-tests: comment arms, late arms, and hoisted arms all fail', () => {
    expect(armsBeforeMutation('useGraphStore.getState().pushHistory();\naddSection(f, p);')).toBe(true);
    expect(armsBeforeMutation('addSection(f, p);\nuseGraphStore.getState().pushHistory();')).toBe(false);
    expect(armsBeforeMutation("// the store's pushHistory() arms this\naddSection(f, p);")).toBe(false);
    expect(armsBeforeMutation('const arm = () => useGraphStore.getState().pushHistory();\naddSection(f, p); arm();')).toBe(false);
  });

  it('EVERY component file with an add*Node/upsertSection call site arms undo (enumeration, no hardcoded list)', () => {
    const dir = path.join(srcDir2, 'components');
    const walk = (d: string): string[] => readdirSync(d, { withFileTypes: true }).flatMap(
      (e) => e.isDirectory() ? (e.name === '__tests__' ? [] : walk(path.join(d, e.name)))
        : e.name.endsWith('.tsx') ? [path.join(d, e.name)] : []);
    const callSite = /(?:^|[^.\w])(?:addHardwareNode|addSubComponentNode|addFeatureNode|upsertSection)\(/m;
    const offenders = walk(dir).filter((f) => {
      const src = stripComments(readFileSync(f, 'utf8'));
      const uses = new RegExp(callSite.source).test(src.replace(
        /import[^;]+;/g, ''));
      return uses && !ARM_RE.test(src);
    });
    expect(offenders.map((f) => path.basename(f))).toEqual([]);
  });

  it('each named add handler arms before its FIRST mutation (min-of-anchors)', () => {
    const addMenu = readFileSync(path.join(srcDir2, 'components', 'AddMenu.tsx'), 'utf8');
    for (const name of ['finishAddHardware', 'handleAddSubComponent', 'handleAddFeature']) {
      expect(armsBeforeMutation(handlerBody(addMenu, name, 'AddMenu')), name).toBe(true);
    }
    const panel = readFileSync(path.join(srcDir2, 'components', 'SettingsPanel.tsx'), 'utf8');
    for (const name of ['handleAddSubComponent', 'handleAddFeature']) {
      expect(armsBeforeMutation(handlerBody(panel, name, 'SettingsPanel')), name).toBe(true);
    }
    const md = readFileSync(path.join(srcDir2, 'components', 'dialogs', 'MacroDesignerDialog.tsx'), 'utf8');
    expect(armsBeforeMutation(handlerBody(md, 'applyMacroItemToConfiguration', 'MacroDesigner')), 'applyMacroItemToConfiguration').toBe(true);
  });

  it('guards sit BEFORE the arm — a no-op click never arms (commToggleParams law, panel handlers)', () => {
    const panel = stripComments(readFileSync(path.join(srcDir2, 'components', 'SettingsPanel.tsx'), 'utf8'));
    for (const name of ['handleAddSubComponent', 'handleAddFeature']) {
      const body = handlerBody(panel, name, 'SettingsPanel');
      const guard = body.search(/if \(!selectedNodeId\) return;/);
      expect(guard, `${name}: guard present`).toBeGreaterThan(-1);
      // the FIRST arm must sit after the guard — a later legit arm must not
      // rescue an earlier arm that fires on the no-op path.
      expect(body.search(ARM_RE), `${name}: first arm after guard`).toBeGreaterThan(guard);
      const dup = body.indexOf('hasFeatureSectionType(sectionType)');
      if (dup >= 0) expect(body.search(ARM_RE), `${name}: arm after uniqueness guard`).toBeGreaterThan(dup);
    }
  });

  it('Replace-Current arms once per action, symmetric with Replace All (#103 law)', () => {
    const fr = readFileSync(path.join(srcDir2, 'hooks', 'useEditorFindReplace.ts'), 'utf8');
    const cur = fr.slice(fr.indexOf('const handleReplaceCurrent'), fr.indexOf('const handleReplaceAllRequest'));
    expect(armsBeforeMutation(cur), 'handleReplaceCurrent').toBe(true);
    const all = fr.slice(fr.indexOf('const applyReplaceAll'), fr.indexOf('}, [' , fr.indexOf('const applyReplaceAll')));
    expect(all).toContain('useGraphStore.getState().pushHistory()');
  });

  it('template rollback is history-free: removeNode snapshots are rolled up (#103 follow-up)', () => {
    const addMenu = stripComments(readFileSync(path.join(srcDir2, 'components', 'AddMenu.tsx'), 'utf8'));
    const sites = addMenu.match(/const stackLen = useGraphStore\.getState\(\)\.undoStack\.length;/g) ?? [];
    expect(sites).toHaveLength(2);
    for (const m of addMenu.matchAll(/const stackLen = useGraphStore\.getState\(\)\.undoStack\.length;([\s\S]{0,400}?)useConfigStore\.getState\(\)\.removeConfigFile/g)) {
      expect(m[1]).toContain('undoStack.slice(0, stackLen)');
    }
  });
});

describe('ApplyDialog dep law (dfde2c9 regression)', () => {
  const srcDir3 = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
  it('hook reads must match hook deps: fileStatus reads AND depends on currentTexts; handleAiAnalyze does neither', () => {
    const src = readFileSync(path.join(srcDir3, 'components', 'dialogs', 'ApplyDialog.tsx'), 'utf8');
    const fsTail = /return map;(?:\s*\/\/[^\n]*\n)*\s*\}, \[([^\]]*)\]\);/.exec(
      src.slice(src.indexOf('const fileStatus = useMemo'), src.indexOf('const isNoteworthy')));
    expect(fsTail, 'fileStatus closing deps').not.toBeNull();
    expect(fsTail![1]).toContain('currentTexts');
    const start = src.indexOf('const handleAiAnalyze');
    expect(start).toBeGreaterThan(-1);
    // A useCallback ends at its own `  }, [deps]);` — anchor there, never a
    // fixed window (a window swallows the component's JSX, whose reads are
    // NOT this callback's reads).
    const term = /\n  \}, \[([^\]]*)\]\);/.exec(src.slice(start));
    expect(term, 'handleAiAnalyze deps terminator').not.toBeNull();
    const reads = stripComments(src.slice(start, start + term!.index));
    expect(reads.includes('currentTexts')).toBe(term![1].includes('currentTexts'));
  });
});
