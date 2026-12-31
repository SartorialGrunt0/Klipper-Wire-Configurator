import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it, vi } from 'vitest';
import { activationExportIsRedundant, flushPendingTextDraft, type DraftFlushDeps } from '@/utils/textDraftFlush';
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
  state: { configFiles: Record<string, ConfigFile>; liveTexts: Record<string, string>; textParseErrors?: Record<string, string> };
  pushHistory: ReturnType<typeof vi.fn>;
  updateConfigFile: ReturnType<typeof vi.fn>;
  syncGraph: ReturnType<typeof vi.fn>;
  setTextParseError: ReturnType<typeof vi.fn>;
}

function harness(
  state: { configFiles: Record<string, ConfigFile>; liveTexts: Record<string, string>; textParseErrors?: Record<string, string> },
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

describe('flush guards (review round 1: L3/L5/S4)', () => {
  // REWRITTEN ON PURPOSE (Ledger L3). This test used to pin the OLD law — "norm-equal
  // ⇒ clean, write nothing" — which is what made a whitespace-only edit invisible to the
  // model: the file on disk and raw_text kept the stale text until some later keystroke
  // forced a real flush (the whitespace lottery). The norm-test conflated two laws, so it
  // is split here: norm-equal AND strictly equal stays clean; norm-equal but strictly
  // different now syncs the buffer's exact bytes into the model WITHOUT touching history,
  // which is what preserved the no-churn intent of this test in the first place (a view
  // switch must never push an undo step for text the model already semantically holds).
  // Undo count unchanged is still asserted; the "no model write" half is what changed.
  it('norm-equal but strictly different: syncs the buffer verbatim, no history, no canvas sync (L3/R1-F7)', async () => {
    const crlf = 'A\r\nB\r\n';
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': crlf },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    expect(h.pushHistory).not.toHaveBeenCalled();
    const [, written] = h.updateConfigFile.mock.calls[0] as [string, ConfigFile];
    expect(written.raw_text).toBe(crlf);
    expect(h.syncGraph).not.toHaveBeenCalled(); // R1-F7: no canvas sync on the sync leg

    const trailing = 'A\n  \n';
    const h2 = harness({
      configFiles: { 'printer.cfg': cfg('A\n') },
      liveTexts: { 'printer.cfg': trailing },
    });
    expect(await flushPendingTextDraft('printer.cfg', h2.deps)).toBe('whitespace-synced');
    expect(h2.pushHistory).not.toHaveBeenCalled();
    const [, written2] = h2.updateConfigFile.mock.calls[0] as [string, ConfigFile];
    expect(written2.raw_text).toBe(trailing);
    expect(h2.syncGraph).not.toHaveBeenCalled(); // R1-F7 (no canvas sync on this leg)
  });

  it('is superseded when the model object is replaced during the parse round-trip', async () => {
    const state = {
      configFiles: { 'printer.cfg': cfg('OLD MODEL\n') },
      liveTexts: { 'printer.cfg': 'A1\n' },
    };
    const h = harness(state, async () => {
      // a project load / host-open replaces the model while the flush parses
      state.configFiles['printer.cfg'] = cfg('REPLACED MODEL\n');
      return { config: cfg('A1\n') };
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('superseded');
    expect(h.pushHistory).not.toHaveBeenCalled();
    expect(h.updateConfigFile).not.toHaveBeenCalled();
  });

  it('surfaces the shared fallback string for a non-Error rejection (debounce parity)', async () => {
    const h = harness(
      {
        configFiles: { 'printer.cfg': cfg('GOOD\n') },
        liveTexts: { 'printer.cfg': 'BROKEN {' },
      },
      async () => {
        throw 'Failed to fetch';
      },
    );
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('parse-failed');
    expect(h.setTextParseError).toHaveBeenCalledWith('printer.cfg', 'Unable to parse configuration text.');
  });

  it('clears a stale parse error when the buffer is norm-equal, whitespace-sync leg included', async () => {
    // 'clean' means "nothing to apply" — and a buffer semantically equal to
    // the model HAS no outstanding parse error, because the model's own text
    // parsed successfully. Without the clear, a broken draft that dwelled
    // >=800ms (error set by the debounce) and was fixed to a norm-equal
    // variant before leaving <800ms left the error set: saveGate blocks the
    // save and the Toolbar banner reports the file unparseable indefinitely
    // in graph view, where nothing else clears it (grep: only the active-view
    // debounce, this flush's write path, and find/replace write the map).
    // L3 note: the norm-equal case now splits in two, and BOTH legs clear —
    // the strict leg because nothing changed, the sync leg because the model
    // now literally holds the buffer's text (which parses).
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': 'A\r\nB \n' },
      textParseErrors: { 'printer.cfg': 'Unable to parse configuration text.' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    expect(h.updateConfigFile).toHaveBeenCalledTimes(1);
    expect(h.pushHistory).not.toHaveBeenCalled();
    expect(h.setTextParseError).toHaveBeenCalledWith('printer.cfg', null);

    const h2 = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': 'A\nB\n' },
      textParseErrors: { 'printer.cfg': 'Unable to parse configuration text.' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h2.deps)).toBe('clean');
    expect(h2.updateConfigFile).not.toHaveBeenCalled();
    expect(h2.setTextParseError).toHaveBeenCalledWith('printer.cfg', null);
  });

  it('clears a stale parse error when the buffer is VERBATIM equal (Ctrl+Z-back leg of the same law)', async () => {
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': 'A\nB\n' },
      textParseErrors: { 'printer.cfg': 'Unable to parse configuration text.' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('clean');
    expect(h.updateConfigFile).not.toHaveBeenCalled();
    expect(h.setTextParseError).toHaveBeenCalledWith('printer.cfg', null);
  });

  it('does not touch the error map on an ordinary leave, strict-clean or whitespace-synced', async () => {
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': 'A\r\nB\r\n' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    expect(h.setTextParseError).not.toHaveBeenCalled();

    const h2 = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': 'A\nB\n' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h2.deps)).toBe('clean');
    expect(h2.setTextParseError).not.toHaveBeenCalled();
  });
});

describe('whitespace-only drafts reach the model (Ledger L3: the whitespace lottery)', () => {
  it('a trailing-whitespace-only draft syncs: raw_text = the draft, no history, no canvas sync, no parse', async () => {
    // The bug this fixes: a whitespace-only edit was declared "clean" by the
    // norm-test, so neither raw_text nor the file on disk ever saw the buffer
    // — until an unrelated later keystroke happened to make the buffers differ
    // for real and dragged the whitespace along with it.
    const parse = vi.fn(async (text: string, filename: string) => ({
      config: cfg(text, { filename }),
    }));
    const draft = 'A\nB\n   ';
    const h = harness(
      {
        configFiles: { 'printer.cfg': cfg('A\nB\n') },
        liveTexts: { 'printer.cfg': draft },
      },
      parse,
    );
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    expect(parse).not.toHaveBeenCalled();
    expect(h.pushHistory).not.toHaveBeenCalled();
    expect(h.updateConfigFile).toHaveBeenCalledTimes(1);
    const [file, written] = h.updateConfigFile.mock.calls[0] as [string, ConfigFile];
    expect(file).toBe('printer.cfg');
    expect(written.raw_text).toBe(draft);
    expect(h.syncGraph).not.toHaveBeenCalled(); // R1-F7
  });

  it('a CRLF-only difference lands through the same sync path (norm-equal, strictly different)', async () => {
    const crlf = '[mcu]\r\nserial: /dev/ttyUSB0\r\n';
    const h = harness({
      configFiles: { 'printer.cfg': cfg('[mcu]\nserial: /dev/ttyUSB0\n') },
      liveTexts: { 'printer.cfg': crlf },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    const [, written] = h.updateConfigFile.mock.calls[0] as [string, ConfigFile];
    expect(written.raw_text).toBe(crlf);
    expect(h.pushHistory).not.toHaveBeenCalled();
    expect(h.syncGraph).not.toHaveBeenCalled(); // R1-F7
  });

  it('the sync converges: a second flush of the same buffer is strict-clean, and re-adding the whitespace stays churn-free', async () => {
    // Convergence law: the sync writes the buffer VERBATIM, so the very next
    // flush of an untouched buffer is strict-equal and writes nothing — the
    // sync can never loop or re-arm. Deleting and re-adding the whitespace is
    // two more syncs, still zero history entries.
    const state: {
      configFiles: Record<string, ConfigFile>;
      liveTexts: Record<string, string>;
    } = {
      configFiles: { 'printer.cfg': cfg('A\nB\n  ') },
      liveTexts: { 'printer.cfg': 'A\nB\n  ' },
    };
    const h = harness(state);
    // This test walks a sequence, so the write must actually land: make the
    // seam behave like the store instead of only recording calls.
    h.updateConfigFile.mockImplementation((file, cf) => {
      state.configFiles[file] = cf;
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('clean');
    expect(h.updateConfigFile).not.toHaveBeenCalled();

    state.liveTexts['printer.cfg'] = 'A\nB\n';
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    expect(h.updateConfigFile).toHaveBeenCalledTimes(1);
    expect((h.updateConfigFile.mock.calls[0] as [string, ConfigFile])[1].raw_text).toBe('A\nB\n');

    state.liveTexts['printer.cfg'] = 'A\nB\n  ';
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('whitespace-synced');
    expect(h.updateConfigFile).toHaveBeenCalledTimes(2);
    expect((h.updateConfigFile.mock.calls[1] as [string, ConfigFile])[1].raw_text).toBe('A\nB\n  ');

    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('clean');
    expect(h.updateConfigFile).toHaveBeenCalledTimes(2);
    expect(h.pushHistory).not.toHaveBeenCalled();
  });

  it('keeps a real (not norm-equal) edit on the flushing path: history + parse + write', async () => {
    // The other law, untouched by L3: a semantic change is undo-worthy.
    const h = harness({
      configFiles: { 'printer.cfg': cfg('A\nB\n') },
      liveTexts: { 'printer.cfg': 'A\nB\n   C\n' },
    });
    expect(await flushPendingTextDraft('printer.cfg', h.deps)).toBe('flushed');
    expect(h.pushHistory).toHaveBeenCalledTimes(1);
  });
});

describe('activationExportIsRedundant (state-checked echo law, replaces the leaked flag)', () => {
  function model(rawText: string): ConfigFile {
    return cfg(rawText);
  }

  it('true on return when the textarea already holds this file\'s persisted text (the flush case)', () => {
    expect(activationExportIsRedundant(model('DRAFT\n'), 'DRAFT\n', 'printer.cfg', 'printer.cfg')).toBe(true);
  });

  it('false when the model moved while the view was away (undo/panel/AI change must re-export)', () => {
    expect(activationExportIsRedundant(model('CHANGED WHILE AWAY\n'), 'DRAFT\n', 'printer.cfg', 'printer.cfg')).toBe(false);
  });

  it('false when the buffer belongs to another file (file switch / cross-file activation)', () => {
    expect(activationExportIsRedundant(model('DRAFT\n'), 'OTHER FILE TEXT\n', 'other.cfg', 'printer.cfg')).toBe(false);
  });

  it('false when the buffer text EQUALS the active file but is owned by another file (ownership term locked)', () => {
    // B's buffer verbatim equals B's text while C is active — the export run
    // belongs to C and must not skip on B's cleanliness.
    expect(activationExportIsRedundant(model('DRAFT\n'), 'DRAFT\n', 'other.cfg', 'printer.cfg')).toBe(false);
  });

  it('false without a model or without raw_text (never skip toward a blank textarea)', () => {
    expect(activationExportIsRedundant(undefined, '', 'printer.cfg', 'printer.cfg')).toBe(false);
    const noRaw = cfg('A\n', { raw_text: undefined as unknown as string });
    expect(activationExportIsRedundant(noRaw, '', 'printer.cfg', 'printer.cfg')).toBe(false);
  });
});

describe('TextEditor leave-flush wiring (source lock)', () => {
  const src = readFileSync(
    fileURLToPath(new URL('../../components/TextEditor.tsx', import.meta.url)),
    'utf8',
  );

  it('the flush call site never writes applyingRef (the leaked-flag class stays dead)', () => {
    const call = src.indexOf('void flushPendingTextDraft(');
    const effectEnd = src.indexOf('}, [isActive, activeFile]);', call);
    // Positive control: the lock's window must be real before it can be empty.
    expect(call).toBeGreaterThan(-1);
    expect(effectEnd).toBeGreaterThan(call);
    expect(src.slice(call, effectEnd)).not.toContain('applyingRef');
  });

  it('the activation export consults the state-checked predicate before starting a run', () => {
    const predicate = src.indexOf('if (activationExportIsRedundant(');
    const requestId = src.indexOf('const requestId = ++exportTextRef.current;', predicate);
    expect(predicate).toBeGreaterThan(-1);
    expect(requestId).toBeGreaterThan(predicate);
  });
});
