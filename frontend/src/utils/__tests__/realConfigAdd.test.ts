import { describe, expect, it, vi } from 'vitest';
import { readFileSync } from 'fs';
import path from 'path';
import { fileURLToPath } from 'node:url';
import { useConfigStore } from '../../stores/configStore';
import type { ConfigFile, ConfigSection } from '../../types/config';

// The add revalidation timer fires ~500ms in and reaches for the API; keep
// it mocked so this store-touching test stays hermetic (repo convention).
const validateConfigMock = vi.fn(async () => ({ has_errors: false, has_warnings: false, errors: [] }));
const validateProjectMock = vi.fn(async () => ({}));
vi.mock('@/services/api', () => ({
  get validateConfig() { return validateConfigMock; },
  get validateProject() { return validateProjectMock; },
}));

/**
 * Dogfood law on REAL bytes: adding a section to a real saved config splices
 * the block above the `#*# <--- SAVE_CONFIG --->` banner and leaves exactly
 * ONE tail block in the file text. The export half of this law lives in
 * backend `tests/test_save_config_tail.py` — the parser parks the tail on
 * whichever section sat last, and the add moves that ownership between the
 * text and the model halves; BOTH halves must ship the tail once.
 */
const REAL = readFileSync(
  path.join(
    path.dirname(fileURLToPath(import.meta.url)),
    '../../../../reference/Trident_backup/printer_data/config/printer.cfg',
  ),
  'utf8',
);

const countBanners = (t: string) => (t.match(/SAVE_CONFIG/g) || []).length;

function seedRealFile() {
  const lines = REAL.split('\n');
  // The parser shape: the column-0 `#*#` run at EOF rides on the LAST
  // section's trailing_comments — the exact state a loaded Trident config
  // carries when an add arrives.
  let tailStart = -1;
  for (let i = lines.length - 1; i >= 0; i -= 1) {
    const line = lines[i];
    if (line.trim() === '') continue;
    if (/^#\*#/.test(line)) { tailStart = i; continue; }
    break;
  }
  expect(tailStart).toBeGreaterThan(-1);
  const sections: ConfigSection[] = lines
    .map((line, i) => ({ line, i }))
    .filter(({ line }) => /^\[[-\w .]+\]/.test(line))
    .map(({ line, i }) => {
      const full = /^\[([^\]]+)\]/.exec(line)![1].trim();
      const sp = full.indexOf(' ');
      return {
        section_type: sp === -1 ? full : full.slice(0, sp),
        section_name: sp === -1 ? '' : full.slice(sp + 1),
        full_header: full,
        line_number: i + 1, // parse_config's line_number is 1-based
        is_commented_out: false,
        header_comments: [],
        trailing_comments: [] as string[],
        params: [],
      };
    });
  sections[sections.length - 1].trailing_comments = lines
    .slice(tailStart)
    .filter((l) => l.trim() !== '');

  const file: ConfigFile = {
    filename: 'printer.cfg',
    raw_text: REAL,
    sections,
    includes: [],
    header_comments: [],
  };
  useConfigStore.setState({
    configFiles: { 'printer.cfg': file },
    activeFile: 'printer.cfg',
    pendingTextOps: {},
    liveTexts: {},
    textParseErrors: {},
  });
}

describe('add to a real saved config (Trident printer.cfg bytes)', () => {
  it('lands the block above the SAVE_CONFIG banner with the tail shipped once', () => {
    seedRealFile();
    expect(countBanners(REAL)).toBe(1);
    const added: ConfigSection = {
      section_type: 'output_pin',
      section_name: 'dogfood_tail_check',
      full_header: 'output_pin dogfood_tail_check',
      line_number: 0,
      is_commented_out: false,
      header_comments: [],
      trailing_comments: [],
      params: [{ key: 'pin', value: 'PA0', is_commented_out: false, comment: '' }],
    };
    useConfigStore.getState().addSection('printer.cfg', added);
    const out = useConfigStore.getState().configFiles['printer.cfg'].raw_text!;
    expect(countBanners(out)).toBe(1);
    // Presence first: an indexOf(-1) position assert alone is satisfied by
    // the block never landing at all.
    expect(out).toContain('[output_pin dogfood_tail_check]');
    expect(out.indexOf('[output_pin dogfood_tail_check]')).toBeLessThan(out.indexOf('#*# <'));
    // The untouched body keeps every one of the file's `#*#` lines exactly once.
    expect((out.match(/^#\*#/gm) || []).length).toBe((REAL.match(/^#\*#/gm) || []).length);
  });
});
