import { readFileSync } from 'node:fs';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ConfigFile, ConfigSection } from '@/types/config';
import { useConfigStore } from '@/stores/configStore';

/**
 * #74 part 2 — the pending-TEXT-ops queue.
 *
 * The law: a section is never in a file's MODEL without also being in that
 * file's TEXT (and purge-after-delete is the one-way door). At click time the
 * store can write the text half directly — UNLESS the file's text is not in a
 * state to be written: either it has never been fetched (`raw_text` absent) or
 * the text editor holds a buffer ahead of the model (inside the parse
 * debounce, or an unparsable buffer). In those cases the op is QUEUED and
 * applied, in order, the moment the text lands.
 *
 * Ordering law pinned here: a queued update whose section is not in the text
 * yet (a pending add ahead of it) applies AFTER that add lands.
 */

vi.mock('@/services/api', () => ({
  validateConfig: vi.fn(async () => ({ has_errors: false, has_warnings: false, errors: [] })),
  validateProject: vi.fn(async () => ({})),
}));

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
  // `null` (not `undefined`) means "the store has never seen this file's
  // text" — an omitted argument would hit the default and fake a loaded file.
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

/** Deliver a file's TEXT the way the text view does: the model already in the
 *  store travels with it (a parse never drops sections). */
function landText(text: string, filename = 'printer.cfg') {
  const cf = useConfigStore.getState().configFiles[filename];
  useConfigStore.getState().updateConfigFile(filename, { ...cf, raw_text: text });
}

const textOf = (filename = 'printer.cfg') => useConfigStore.getState().configFiles[filename]?.raw_text;
const opsOf = (filename = 'printer.cfg') => useConfigStore.getState().pendingTextOps[filename] ?? [];
const occurrences = (text: string | undefined, header: string) =>
  (text ?? '').split('\n').filter((l) => l.trim() === `[${header}]` || l.trim() === `#[${header}]`).length;

beforeEach(() => {
  vi.useFakeTimers();
  seed();
});

afterEach(() => {
  vi.useRealTimers();
  vi.clearAllMocks();
});

describe('addSection writes the file text at click time when the text is writable', () => {
  it('appends the section to raw_text in the same action, queue stays empty', () => {
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', '']]));
    const text = textOf();
    expect(text).toContain('[fan]');
    expect(text).toContain('pin:');
    expect(text).toContain('[mcu]\nserial: /dev/ttyUSB0');
    expect(opsOf()).toEqual([]);
  });

  it('an empty brand-new file gets just the section (no phantom separator)', () => {
    seed('new.cfg', '');
    useConfigStore.getState().addSection('new.cfg', sec('fan'));
    expect(textOf('new.cfg')).toBe('[fan]\n');
  });

  it('never writes a text the store has never seen: no raw_text means queue it', () => {
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    // Writing "just the section" here would truncate the file on save — the
    // text half waits for the real text to arrive.
    expect(textOf()).toBeUndefined();
    expect(opsOf().map((o) => o.kind)).toEqual(['add']);
  });

  it('the queued add lands the moment the text arrives (setConfigFile)', () => {
    // This pin drives the SECOND landing seam — `setConfigFile`, the load
    // path. Every other land here flows through `landText` (updateConfigFile),
    // so without this one the setConfigFile flush call is neuter-proof.
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', '']]));
    const loaded = useConfigStore.getState().configFiles['printer.cfg'];
    useConfigStore.getState().setConfigFile('printer.cfg', { ...loaded, raw_text: PRINTER_TEXT });
    expect(textOf()).toContain('[fan]');
    expect(textOf()).toContain('[mcu]\nserial: /dev/ttyUSB0');
    expect(opsOf()).toEqual([]);
  });

  it('add-when-the-buffer-is-ahead enqueues instead of writing into a stale base', () => {
    // The editor holds typed text the model has not parsed yet. Writing the
    // section into raw_text now would be CLOBBERED by the buffer's next parse.
    useConfigStore.setState({ liveTexts: { 'printer.cfg': `${PRINTER_TEXT}\n[gcode_macro PARK]\n` } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    expect(textOf()).toBe(PRINTER_TEXT);
    expect(opsOf().map((o) => o.kind)).toEqual(['add']);
  });

  it('the queued add lands when the buffer settles into raw_text', () => {
    useConfigStore.setState({ liveTexts: { 'printer.cfg': `${PRINTER_TEXT}\n[gcode_macro PARK]\n` } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    const buffered = `${PRINTER_TEXT}\n[gcode_macro PARK]\n`;
    landText(buffered);
    const text = textOf();
    expect(text).toContain('[gcode_macro PARK]');
    expect(text).toContain('[fan]');
    expect(opsOf()).toEqual([]);
  });

  it('does not double-write when the text already carries the section the model has', () => {
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    const first = textOf();
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    // Both adds are in the MODEL, so the text may carry the header twice — the
    // law is a COUNT, not mere presence: never MORE than the model has.
    expect(occurrences(textOf(), 'fan')).toBe(2);
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    expect(occurrences(textOf(), 'fan')).toBe(1);
    expect(first).toContain('[fan]');
  });

  it('a file the store does not know is untouched, and nothing queues', () => {
    useConfigStore.getState().addSection('ghost.cfg', sec('fan'));
    expect(useConfigStore.getState().configFiles['ghost.cfg']).toBeUndefined();
    expect(useConfigStore.getState().pendingTextOps['ghost.cfg']).toBeUndefined();
  });
});

describe('upsertSection carries the section text (updateText semantics)', () => {
  it('rewrites the block in place on a writable file', () => {
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    useConfigStore.getState().upsertSection('printer.cfg', sec('fan', [['pin', 'PC1']]));
    const text = textOf();
    expect(text).toContain('pin: PC1');
    expect(text).not.toContain('pin: PB0');
    expect(occurrences(text, 'fan')).toBe(1);
  });

  it('a queued update lands AFTER the pending add (ordering law)', () => {
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    useConfigStore.getState().upsertSection('printer.cfg', sec('fan', [['pin', 'PC1']]));
    expect(opsOf().map((o) => o.kind)).toEqual(['add', 'updateText']);
    landText(PRINTER_TEXT);
    const text = textOf();
    expect(text).toContain('pin: PC1');
    expect(text).not.toContain('pin: PB0');
    expect(occurrences(text, 'fan')).toBe(1);
    expect(opsOf()).toEqual([]);
  });

  it('a queued update whose add never landed still materializes', () => {
    // The MODEL holds the section (upsert put it there), so the text must
    // carry it once the file's text exists — an update that cannot replace
    // anything still creates the section rather than dropping it.
    seed('printer.cfg', null);
    useConfigStore.getState().upsertSection('printer.cfg', sec('fan', [['pin', 'PC1']]));
    landText(PRINTER_TEXT);
    expect(textOf()).toContain('[fan]');
    expect(textOf()).toContain('pin: PC1');
    expect(opsOf()).toEqual([]);
  });

  it('an update for a section NEITHER side holds is dropped, loudly', () => {
    // Defensive branch: a queued op whose section vanished from both halves
    // must not fabricate content — it is skipped with a warning so the queue
    // drains instead of poisoning the file forever.
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    seed('printer.cfg', null);
    useConfigStore.setState({ pendingTextOps: { 'printer.cfg': [{ kind: 'updateText', header: 'ghost', text: '[ghost]\n' }] } });
    landText(PRINTER_TEXT);
    expect(textOf()).toBe(PRINTER_TEXT);
    expect(warn).toHaveBeenCalled();
    expect(opsOf()).toEqual([]);
    warn.mockRestore();
  });
});

describe('deleteSection is the one-way door', () => {
  it('purges a pending add for its header: a deleted section cannot resurrect', () => {
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    // The add is gone from the queue; only the (still unlandable) removal is
    // left, so nothing can write [fan] into the text later.
    expect(opsOf().map((o) => o.kind)).toEqual(['delete']);
    landText(PRINTER_TEXT);
    expect(textOf()).not.toContain('[fan]');
    expect(opsOf()).toEqual([]);
  });

  it('delete-then-flush leaves no text behind', () => {
    const withFan = `${PRINTER_TEXT}\n[fan]\npin: PB0\n`;
    seed('printer.cfg', withFan);
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    // A hand edit sits in the editor: the delete cannot touch raw_text yet.
    const buffer = `${withFan}\n[gcode_macro LATER]\ngcode:\n`;
    useConfigStore.setState({ liveTexts: { 'printer.cfg': buffer } });
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    expect(opsOf().map((o) => o.kind)).toEqual(['delete']);
    landText(buffer);
    // The buffer that lands still carries the section; the queued delete strips it.
    expect(textOf()).not.toContain('[fan]');
    expect(textOf()).toContain('[mcu]');
    expect(textOf()).toContain('[gcode_macro LATER]');
  });

  it('removes the block immediately when the text is settled', () => {
    seed('printer.cfg', `${PRINTER_TEXT}\n[fan]\npin: PB0\n\n[heater_bed]\nheater_pin: PA0\n`);
    // The section is in the model AND the text already (the loaded state a
    // real delete starts from).
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    const text = textOf();
    expect(text).not.toContain('[fan]');
    expect(text).not.toContain('pin: PB0');
    expect(text).toContain('[heater_bed]');
    expect(opsOf()).toEqual([]);
  });

  it('a delete on a file with no text queues its removal for when the text lands', () => {
    // The text we have never read may well still carry the section; dropping
    // the delete on the floor would let it come back on save.
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    landText(`${PRINTER_TEXT}\n[fan]\n`);
    expect(textOf()).not.toContain('[fan]');
    expect(useConfigStore.getState().configFiles['printer.cfg'].sections).toEqual([]);
  });

  it('delete then re-add while the buffer is ahead keeps ONE queued add, in order', () => {
    const buffer = `${PRINTER_TEXT}\n# typed ahead\n`;
    useConfigStore.setState({ liveTexts: { 'printer.cfg': buffer } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    const kinds = opsOf().map((o) => o.kind);
    expect(kinds.filter((k) => k === 'add')).toHaveLength(1);
    useConfigStore.getState().flushPendingTextOps('printer.cfg');
    expect(occurrences(textOf(), 'fan')).toBe(0);
    landText(buffer);
    expect(occurrences(textOf(), 'fan')).toBe(1);
  });
});

describe('flush + save-path queue hygiene', () => {
  it('flush is a no-op while the file has no text: the queue survives', () => {
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    useConfigStore.getState().flushPendingTextOps('printer.cfg');
    expect(opsOf()).toHaveLength(1);
  });

  it('flush is a no-op while the buffer is still ahead of the model', () => {
    useConfigStore.setState({ liveTexts: { 'printer.cfg': '# typed ahead\n' } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    useConfigStore.getState().flushPendingTextOps('printer.cfg');
    expect(opsOf()).toHaveLength(1);
    expect(textOf()).toBe(PRINTER_TEXT);
  });

  it('flush applies ops in order: add, then delete, then add again', () => {
    // The buffer must be GENUINELY ahead (norm-different): a mirror that is
    // merely strictly-different is "not ahead" under the store's norm law,
    // and since the R1-F1 refresh a direct write KEEPS it in step — no op
    // would queue at all in that state (all four ops land directly, which is
    // the CORRECT behavior, just not the ordering path this test pins).
    const AHEAD = `${PRINTER_TEXT}# typed\n`;
    useConfigStore.setState({ liveTexts: { 'printer.cfg': AHEAD } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    useConfigStore.getState().upsertSection('printer.cfg', sec('fan', [['pin', 'PC1']]));
    useConfigStore.getState().removeSection('printer.cfg', 'fan');
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PD2']]));
    landText(AHEAD);
    const text = textOf();
    expect(occurrences(text, 'fan')).toBe(1);
    expect(text).toContain('pin: PD2');
    expect(text).not.toContain('pin: PB0');
    expect(text).not.toContain('pin: PC1');
  });

  it('clearPendingTextOps drops one file (per-file save) or everything (wholesale save)', () => {
    seed('a.cfg', null);
    useConfigStore.getState().addSection('a.cfg', sec('fan'));
    useConfigStore.getState().setConfigFile('b.cfg', cfg('b.cfg', null));
    useConfigStore.getState().addSection('b.cfg', sec('heater_bed'));
    expect(opsOf('a.cfg')).toHaveLength(1);
    expect(opsOf('b.cfg')).toHaveLength(1);

    useConfigStore.getState().clearPendingTextOps('a.cfg');
    expect(opsOf('a.cfg')).toEqual([]);
    expect(opsOf('b.cfg')).toHaveLength(1);

    useConfigStore.getState().clearPendingTextOps();
    expect(opsOf('b.cfg')).toEqual([]);
  });

  it('the queue dies with the file and with the project', () => {
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    useConfigStore.getState().removeConfigFile('printer.cfg');
    expect(useConfigStore.getState().pendingTextOps['printer.cfg']).toBeUndefined();

    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', null));
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    expect(opsOf()).toHaveLength(1);
    useConfigStore.getState().loadConfigs({ other: cfg('other', '') });
    expect(useConfigStore.getState().pendingTextOps).toEqual({});
    // Queue a FRESH op after loadConfigs — asserting clearAll's wipe on an
    // already-empty ledger is decided by the fixture, not the code (FM5).
    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', null));
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    expect(opsOf()).toHaveLength(1);
    useConfigStore.getState().clearAll();
    expect(useConfigStore.getState().pendingTextOps).toEqual({});
  });

  it('duplicate headers materialize by COUNT, not by mere presence', () => {
    // Duplicate headers are legal in Klipper, so the law is a COUNT: the text
    // carries exactly as many occurrences as the model has sections — never
    // fewer (the section would vanish) and never more (a phantom section).
    seed('printer.cfg', `${PRINTER_TEXT}\n[fan]\npin:\n`);
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', '']]));
    expect(occurrences(textOf(), 'fan')).toBe(1);
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', '']]));
    expect(occurrences(textOf(), 'fan')).toBe(2);
    expect(opsOf()).toEqual([]);
  });
});

describe('a buffer parse that replaces the model must not kill the queued add (B1)', () => {
  it('after the parse-replace settles, BOTH model and text carry the queued section', () => {
    // The B1 shape: buffer ahead → the add queues → the debounced parse of
    // the buffer lands via updateConfigFile as a model parsed FROM the
    // buffer — which never carried [fan], so the model half LOST the section
    // the queue was about to write. The old landing check (`occurrences >=
    // headerCount`) read model-0/text-0 as "landed" and silently killed the
    // op. The law (#74): a section is never in the model without being in the
    // text and VICE VERSA — so the flush must write the text half and, when
    // the parse dropped it from the model, re-add it there too, loudly.
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    const buffer = `${PRINTER_TEXT}\n[gcode_macro PARK]\n`;
    useConfigStore.setState({ liveTexts: { 'printer.cfg': buffer } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    expect(opsOf().map((o) => o.kind)).toEqual(['add']);
    // The parse replace: model rebuilt from the buffer, [fan] in neither half.
    useConfigStore.getState().updateConfigFile(
      'printer.cfg',
      cfg('printer.cfg', buffer, [sec('mcu', [['serial', '/dev/ttyUSB0']]), sec('gcode_macro PARK')]),
    );
    const state = useConfigStore.getState();
    expect(
      state.configFiles['printer.cfg'].sections.some((s) => s.full_header === 'fan'),
      'the parse must not silently drop the queued section from the model',
    ).toBe(true);
    expect(state.configFiles['printer.cfg'].raw_text).toContain('[fan]');
    expect(state.configFiles['printer.cfg'].raw_text).toContain('[gcode_macro PARK]');
    expect(state.pendingTextOps['printer.cfg'] ?? []).toEqual([]);
    expect(warn).toHaveBeenCalled();
    warn.mockRestore();
  });
});

describe('copy/save/import queue hygiene (B3/B4/B7)', () => {
  it('copyConfigFile hands the COPY its own queued adds; the source keeps its own', () => {
    // The clone carries the source's MODEL (incl. queued-add sections) and a
    // clone of raw_text — so the copy's text lacks exactly what its model
    // carries. Without its own ops the copy would ship a text that lies.
    const buffer = `${PRINTER_TEXT}\n[gcode_macro PARK]\n`;
    useConfigStore.setState({ liveTexts: { 'printer.cfg': buffer } });
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', 'PB0']]));
    expect(opsOf().map((o) => o.kind)).toEqual(['add']);

    useConfigStore.getState().copyConfigFile('printer.cfg', 'copy.cfg');
    expect(opsOf('copy.cfg').map((o) => o.kind)).toEqual(['add']);
    expect(opsOf('copy.cfg')[0]).not.toBe(opsOf()[0]); // OWN copies, never aliases
    expect(opsOf().map((o) => o.kind)).toEqual(['add']); // source keeps its own

    // The copy is landable (no buffer of its own): its op flushes onto ITS text
    // while the source keeps its text and its still-pending op.
    useConfigStore.getState().flushPendingTextOps('copy.cfg');
    expect(textOf('copy.cfg')).toContain('[fan]');
    expect(textOf()).toBe(PRINTER_TEXT);
    expect(opsOf()).toHaveLength(1);
    expect(opsOf('copy.cfg')).toEqual([]);
  });

  // R2-B1: the copy clones the source's TEXT and MODEL, so it must inherit
  // EVERY kind of queued op — an updateText left behind would make the copy's
  // text lie about its model permanently (the source self-heals at its own
  // buffer drain; the copy has no drain coming).
  it('copyConfigFile carries queued updateText ops too, not just adds (#R2B1)', () => {
    seed('a.cfg', '[fan]\npin: PA0\n');
    useConfigStore.setState({ liveTexts: { 'a.cfg': '[fan]\npin: PA0\n[gcode_macro PARK]\n' } });
    useConfigStore.getState().upsertSection('a.cfg', sec('fan', [['pin', 'PB0']]));
    expect(opsOf('a.cfg').map((o) => o.kind)).toEqual(['updateText']);

    useConfigStore.getState().copyConfigFile('a.cfg', 'copy2.cfg');
    expect(opsOf('copy2.cfg').map((o) => o.kind)).toEqual(['updateText']);
    expect(opsOf('copy2.cfg')[0]).not.toBe(opsOf('a.cfg')[0]); // OWN copies
    expect(opsOf('a.cfg')).toHaveLength(1); // source keeps its own

    useConfigStore.getState().flushPendingTextOps('copy2.cfg');
    expect(textOf('copy2.cfg')).toContain('pin: PB0');
    expect(textOf('a.cfg')).toBe('[fan]\npin: PA0\n'); // source untouched
  });

  it('a cleared queue cannot rewrite a later setConfigFile (import-merge law, B4)', () => {
    // The store-level mechanism the import merge relies on: once the ops are
    // cleared, the arriving text is ground truth and nothing rewrites it.
    seed('printer.cfg', null);
    useConfigStore.getState().addSection('printer.cfg', sec('fan'));
    expect(opsOf()).toHaveLength(1);
    useConfigStore.getState().clearPendingTextOps('printer.cfg');
    useConfigStore.getState().setConfigFile('printer.cfg', cfg('printer.cfg', PRINTER_TEXT));
    expect(textOf()).toBe(PRINTER_TEXT);
    expect(opsOf()).toEqual([]);
  });

  it('the ApplyDialog save path clears the queue of every file it saved (B7 source lock)', () => {
    // Ops that could not flush (buffer still ahead at export time) describe
    // the PRE-save project; surviving a successful save they would resurrect
    // stale text on the next flush. Lock the clear call into the save path's
    // source, after the disk write succeeds.
    const src = readFileSync(
      new URL('../../components/dialogs/ApplyDialog.tsx', import.meta.url), 'utf8',
    );
    expect(/api\.applyNativeConfig\([\s\S]*?clearPendingTextOps/.test(src)).toBe(true);
    // Self-test the detector: a save path without the clear never passes.
    expect(/api\.applyNativeConfig\([\s\S]*?clearPendingTextOps/.test(
      'const r = await api.applyNativeConfig(f, p, d); markClean();',
    )).toBe(false);
  });
});

describe('the direct-write path keeps the liveTexts mirror in step (save-flush regression law, R1-F1)', () => {
  // flushDraftsBeforeSave (#100) treats ANY mirror entry that differs from
  // raw_text as a pending draft. textBufferIsAhead cannot tell "buffer ahead"
  // from "buffer behind", so a graph-side direct raw_text write that leaves a
  // synced mirror behind silently turns that mirror into a lagging draft —
  // and the next save would parse the OLD buffer over this very edit.
  it('addSection with a synced mirror refreshes the mirror to the applied text', () => {
    seed();
    useConfigStore.setState((s) => ({ liveTexts: { 'printer.cfg': s.configFiles['printer.cfg'].raw_text! } }));
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', '']]));
    const st = useConfigStore.getState();
    const raw = st.configFiles['printer.cfg'].raw_text!;
    expect(raw).toContain('[fan]');
    expect(st.liveTexts['printer.cfg']).toBe(raw); // mirror equals the NEW text: flush sees 'clean'
  });

  it('a file the editor never opened stays mirrorless (absence is unambiguous; a stale value is not)', () => {
    seed();
    useConfigStore.setState({ liveTexts: {} });
    useConfigStore.getState().addSection('printer.cfg', sec('fan', [['pin', '']]));
    expect('printer.cfg' in useConfigStore.getState().liveTexts).toBe(false);
  });
});
