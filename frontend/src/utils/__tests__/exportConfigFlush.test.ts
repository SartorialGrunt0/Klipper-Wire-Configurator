import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ConfigFile, ConfigSection } from '@/types/config';

/**
 * #90 — the pending-text-op flush lives IN THE EXPORT SEAM.
 *
 * #74 made "a section in the model ⇒ in the text" law hold at the STORE;
 * #90 makes it hold at every READER: whatever `exportConfigText` /
 * `exportConfigTextWithFallback` is about to serialize, the file's queued
 * text-ops have already been flushed into it. A call site cannot forget the
 * flush because there is no flush left to remember — the seam owns it.
 *
 * Law pins here, in order:
 *  1. a queued op lands into the text the backend exporter receives;
 *  2. the fallback branch receives the flushed model too;
 *  3. a clean file is passed through BY REFERENCE (the seam must not clone
 *     or re-read when there is nothing to flush);
 *  4. a file the store never saw is untouched (and queues nothing);
 *  5. a stale caller snapshot exports the STORE's current text, not the
 *     snapshot's — the store is the source of truth;
 *  6. the buffer-ahead no-op law survives: exporting cannot eat the queue.
 * Plus the source locks: nobody calls `api.exportConfig` outside the seam,
 * the seam itself is where the flush lives, and ApplyDialog keeps only its
 * clear-on-write-success duty (#74 B7).
 */

vi.mock('@/services/api', () => ({
  exportConfig: vi.fn(async () => '# exported'),
  validateConfig: vi.fn(async () => ({ has_errors: false, has_warnings: false, errors: [] })),
  validateProject: vi.fn(async () => ({})),
}));

import * as api from '@/services/api';
import { exportConfigText, exportConfigTextWithFallback } from '../exportConfig';
import { useConfigStore } from '@/stores/configStore';

function cfg(filename: string, rawText: string | null | undefined, sections: ConfigSection[] = []): ConfigFile {
  return {
    filename,
    sections,
    includes: [],
    header_comments: [],
    ...(rawText == null ? {} : { raw_text: rawText }),
  };
}

function sec(fullHeader: string, params: Array<[string, string]> = []): ConfigSection {
  return {
    section_type: fullHeader.split(' ')[0],
    section_name: fullHeader.split(' ').slice(1).join(' '),
    full_header: fullHeader,
    line_number: 0,
    params: params.map(([key, value]) => ({ key, value, comment: '', is_commented_out: false })),
    header_comments: [],
  };
}

const PRINTER_TEXT = '[mcu]\nserial: /dev/ttyUSB0\n';

function seed(filename = 'printer.cfg', rawText: string | null = PRINTER_TEXT) {
  const text: string | undefined = rawText === null ? undefined : rawText;
  useConfigStore.setState({
    configFiles: { [filename]: cfg(filename, text) },
    activeFile: filename,
    validation: {},
    validationText: {},
    schemas: {},
    selectedSection: null,
    selectedSectionFile: null,
    selectedSectionLine: null,
    originalTexts: text === undefined ? {} : { [filename]: text },
    liveTexts: {},
    pendingTextOps: {},
    isDirty: false,
    textParseErrors: {},
    pendingLineJump: null,
  });
}

const exportPayload = (index = 0): ConfigFile =>
  (api.exportConfig as ReturnType<typeof vi.fn>).mock.calls[index][0] as ConfigFile;

beforeEach(() => {
  seed();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe('the seam drains the queue before anything reads the text (#90)', () => {
  it('exportConfigText serializes the FLUSHED text, not the model-without-the-queued-add', async () => {
    // The #74 shape: buffer ahead at click time → the add queues. By export
    // time the buffer has drained (file switch / parse settled) — every old
    // call site had to REMEMBER to flush first; now the seam does it.
    useConfigStore.setState({ liveTexts: { 'printer.cfg': `${PRINTER_TEXT}\n# typed ahead\n` } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    expect(useConfigStore.getState().pendingTextOps['printer.cfg'] ?? []).toHaveLength(1);
    useConfigStore.setState({ liveTexts: {} }); // the buffer leaves the stage

    await exportConfigText(useConfigStore.getState().configFiles['printer.cfg']);

    expect(exportPayload().raw_text).toContain('[fan]');
    expect(exportPayload().raw_text).toContain('[mcu]');
    expect(useConfigStore.getState().pendingTextOps['printer.cfg'] ?? []).toEqual([]);
  });

  it('the fallback variant flushes too — offline re-serialization sees the queued section', async () => {
    (api.exportConfig as ReturnType<typeof vi.fn>).mockRejectedValueOnce(new Error('offline'));
    useConfigStore.setState({ liveTexts: { 'printer.cfg': `${PRINTER_TEXT}\n# typed ahead\n` } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    useConfigStore.setState({ liveTexts: {} });

    const fallback = vi.fn((_cf: ConfigFile) => 'fallback-text');
    const result = await exportConfigTextWithFallback(
      useConfigStore.getState().configFiles['printer.cfg'], fallback,
    );
    expect(result.usedFallback).toBe(true);
    expect(fallback.mock.calls[0][0].raw_text).toContain('[fan]');
    expect(useConfigStore.getState().pendingTextOps['printer.cfg'] ?? []).toEqual([]);
  });

  it('a clean file passes through BY REFERENCE — no flush, no re-read, no clone', async () => {
    const cf = useConfigStore.getState().configFiles['printer.cfg'];
    await expect(exportConfigText(cf)).resolves.toBe('# exported');
    expect(exportPayload()).toBe(cf);
  });

  it('a file the store has never seen is exported untouched and queues nothing', async () => {
    const ghost = cfg('ghost.cfg', PRINTER_TEXT);
    await expect(exportConfigText(ghost)).resolves.toBe('# exported');
    expect(exportPayload()).toBe(ghost);
    expect(useConfigStore.getState().pendingTextOps['ghost.cfg']).toBeUndefined();
  });

  it('a stale caller snapshot exports the STORE text, not the snapshot', async () => {
    // Diff-style call sites hand the hook-snapshot around; the store may have
    // moved since (a directly-flushed add). The backend must receive CURRENT.
    const stale = useConfigStore.getState().configFiles['printer.cfg'];
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']])); // lands on writable text

    await exportConfigText(stale);

    expect(exportPayload().raw_text).toContain('[fan]');
    expect(stale.raw_text).not.toContain('[fan]'); // the snapshot itself stays stale — the seam doesn't time-travel
  });

  it('exporting while a buffer is ahead neither lands nor loses the queue', async () => {
    // The no-op law from #74 survives the seam: flush cannot write under an
    // ahead buffer, so export ships the settled text and the op still lands
    // when the buffer settles. Losing the op would break both-halves later.
    const buffer = `${PRINTER_TEXT}\n# typed ahead\n`;
    useConfigStore.setState({ liveTexts: { 'printer.cfg': buffer } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));

    await exportConfigText(useConfigStore.getState().configFiles['printer.cfg']);

    expect(exportPayload().raw_text).toBe(PRINTER_TEXT);
    expect(useConfigStore.getState().pendingTextOps['printer.cfg'] ?? []).toHaveLength(1);
  });
});

describe('export seam source locks (#90)', () => {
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

  it('the bypass detector actually detects', () => {
    expect(/api\.exportConfig\(/.test('const t = await api.exportConfig(cf);')).toBe(true);
    expect(/api\.exportConfig\(/.test('const t = await exportConfigText(cf);')).toBe(false);
  });

  it('no module outside utils/exportConfig.ts calls api.exportConfig directly', () => {
    // THE #90 lock: the seam is the only door to the backend exporter, so a
    // new export path CANNOT ship text that disagrees with its model.
    const offenders: string[] = [];
    for (const file of listSources(srcDir)) {
      const rel = path.relative(srcDir, file).split(path.sep).join('/');
      if (rel === 'utils/exportConfig.ts') continue;
      if (/api\.exportConfig\(/.test(readFileSync(file, 'utf8'))) offenders.push(rel);
    }
    expect(offenders, `bypass the export seam: ${offenders.join(', ')}`).toEqual([]);
  });

  it('the flush lives inside the seam itself', () => {
    const seam = readFileSync(path.join(srcDir, 'utils', 'exportConfig.ts'), 'utf8');
    expect(/flushPendingTextOps/.test(seam)).toBe(true);
  });

  it('ApplyDialog keeps only its clear-on-write duty — the hand-rolled flush loop is gone', () => {
    const src = readFileSync(path.join(srcDir, 'components', 'dialogs', 'ApplyDialog.tsx'), 'utf8');
    expect(/flushPendingTextOps/.test(src)).toBe(false);
    // B7 (existing law, restated so this file owns both halves of #90):
    expect(/api\.applyNativeConfig\([\s\S]*?clearPendingTextOps/.test(src)).toBe(true);
  });

  it('ApplyDialog AI-analyze text reads through the seam too (#90 parity, RW-2)', () => {
    const src = readFileSync(path.join(srcDir, 'components', 'dialogs', 'ApplyDialog.tsx'), 'utf8');
    // No payload-side currentTexts[filename] preference survives anywhere in
    // the file (diff previews index with other variables; this is precise).
    expect(src).not.toMatch(/currentTexts\[filename\]/);
  });

  it('ExportDialog payload reads through the seam, not its mount-time cache (#90 parity)', () => {
    // Fresh-context review FC-2/F1: the diff PREVIEW may read the cache, but a
    // text op queued while the modal sits open must not ship stale text.
    const src = readFileSync(path.join(srcDir, 'components', 'dialogs', 'ExportDialog.tsx'), 'utf8');
    expect(src).not.toMatch(/currentTexts\[filename\]\s*\?\?/);
    expect(src).toContain('exportConfigText(cf)'); // positive control: seam call present
  });
});
