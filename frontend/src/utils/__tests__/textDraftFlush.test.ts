import { describe, expect, it, vi } from 'vitest';
import { flushPendingTextDraft, type DraftFlushDeps } from '@/utils/textDraftFlush';
import type { ConfigFile } from '@/types/config';

function cfg(rawText: string, overrides: Partial<ConfigFile> = {}): ConfigFile {
  return {
    filename: 'printer.cfg',
    sections: [],
    includes: [],
    header_comments: [],
    raw_text: rawText,
    ...overrides,
  };
}

interface Harness {
  deps: DraftFlushDeps;
  state: { configFiles: Record<string, ConfigFile>; liveTexts: Record<string, string> };
  pushHistory: ReturnType<typeof vi.fn>;
  updateConfigFile: ReturnType<typeof vi.fn>;
  syncGraph: ReturnType<typeof vi.fn>;
  setTextParseError: ReturnType<typeof vi.fn>;
}

function harness(
  state: { configFiles: Record<string, ConfigFile>; liveTexts: Record<string, string> },
  parse: NonNullable<DraftFlushDeps['parseConfigText']> = async (text, filename) => ({
    config: cfg(text, { filename }),
  }),
): Harness {
  const deps: DraftFlushDeps = {
    parseConfigText: parse,
    getConfig: () => state,
    pushHistory: vi.fn(),
    updateConfigFile: vi.fn(),
    syncGraph: vi.fn(),
    setTextParseError: vi.fn(),
  };
  return {
    deps,
    state,
    pushHistory: deps.pushHistory as ReturnType<typeof vi.fn>,
    updateConfigFile: deps.updateConfigFile as ReturnType<typeof vi.fn>,
    syncGraph: deps.syncGraph as ReturnType<typeof vi.fn>,
    setTextParseError: deps.setTextParseError as ReturnType<typeof vi.fn>,
  };
}

describe('flushPendingTextDraft', () => {
  it('is clean (no parse, no write) when the buffer mirror already equals raw_text', async () => {
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\n') },
      liveTexts: { 'printer.cfg': 'A\n' },
    });
    const result = await flushPendingTextDraft('printer.cfg', h.deps);
    expect(result).toBe('clean');
    expect(h.pushHistory).not.toHaveBeenCalled();
    expect(h.updateConfigFile).not.toHaveBeenCalled();
  });

  it('writes a diverged draft through history + model + graph sync, with raw_text = the draft', async () => {
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\n[exclude_object]\nB\n') },
      liveTexts: { 'printer.cfg': 'A\nB\n' },
    });
    const result = await flushPendingTextDraft('printer.cfg', h.deps);
    expect(result).toBe('flushed');
    expect(h.pushHistory).toHaveBeenCalledTimes(1);
    expect(h.updateConfigFile).toHaveBeenCalledTimes(1);
    const [file, written] = h.updateConfigFile.mock.calls[0] as [string, ConfigFile];
    expect(file).toBe('printer.cfg');
    expect(written.raw_text).toBe('A\nB\n');
    expect(h.syncGraph).toHaveBeenCalledWith('printer.cfg');
  });

  it('holds the last-good model on a parse failure and surfaces the error instead of discarding silently', async () => {
    const h = harness(
      {
        configFiles: { 'printer.cfg': cfg('GOOD\n') },
        liveTexts: { 'printer.cfg': 'BROKEN {{{' },
      },
      async () => {
        throw new Error('parse blew up');
      },
    );
    const result = await flushPendingTextDraft('printer.cfg', h.deps);
    expect(result).toBe('parse-failed');
    expect(h.pushHistory).not.toHaveBeenCalled();
    expect(h.updateConfigFile).not.toHaveBeenCalled();
    expect(h.setTextParseError).toHaveBeenCalledWith('printer.cfg', expect.stringContaining('parse blew up'));
  });

  it('skips the write when the buffer moved on during the parse round-trip (newer draft owns the model)', async () => {
    const state = {
      configFiles: { 'printer.cfg': cfg('A\n') },
      liveTexts: { 'printer.cfg': 'A1\n' },
    };
    const h = harness(state, async () => {
      // user switched back and typed while the flush parse was in flight
      state.liveTexts['printer.cfg'] = 'A2\n';
      return { config: cfg('A1\n') };
    });
    const result = await flushPendingTextDraft('printer.cfg', h.deps);
    expect(result).toBe('superseded');
    expect(h.updateConfigFile).not.toHaveBeenCalled();
  });

  it('does nothing for a file with no buffer mirror or no model', async () => {
    const noBuffer = harness({
      configFiles: { 'printer.cfg': cfg('A\n') },
      liveTexts: {},
    });
    expect(await flushPendingTextDraft('printer.cfg', noBuffer.deps)).toBe('no-file');
    expect(noBuffer.updateConfigFile).not.toHaveBeenCalled();

    const noModel = harness({
      configFiles: {},
      liveTexts: { 'gone.cfg': 'A\n' },
    });
    expect(await flushPendingTextDraft('gone.cfg', noModel.deps)).toBe('no-file');
    expect(noModel.updateConfigFile).not.toHaveBeenCalled();
  });

it('writes history BEFORE the model write (undo must capture the pre-change configFiles)', async () => {
    const order: string[] = [];
    const state = {
      configFiles: { 'printer.cfg': cfg('OLD\n') },
      liveTexts: { 'printer.cfg': 'NEW\n' },
    };
    const deps: DraftFlushDeps = {
      parseConfigText: async (text, filename) => ({ config: cfg(text, { filename }) }),
      getConfig: () => { order.push('getConfig'); return state; },
      pushHistory: () => { order.push('pushHistory'); },
      updateConfigFile: () => { order.push('updateConfigFile'); },
      syncGraph: () => { order.push('syncGraph'); },
      setTextParseError: () => { order.push('setError'); },
    };
    expect(await flushPendingTextDraft('printer.cfg', deps)).toBe('flushed');
    expect(order.indexOf('pushHistory')).toBeLessThan(order.indexOf('updateConfigFile'));
    expect(order.indexOf('updateConfigFile')).toBeLessThan(order.indexOf('syncGraph'));
  });

  it('treats a missing raw_text as empty and flushes a non-empty draft', async () => {
    const model = cfg('', { raw_text: undefined as unknown as string });
    const h = harness({
      configFiles: { 'printer.cfg': model },
      liveTexts: { 'printer.cfg': 'X\n' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('flushed');
    expect(h.updateConfigFile).toHaveBeenCalledTimes(1);
  });
});
