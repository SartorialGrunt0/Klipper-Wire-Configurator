import { describe, expect, it } from 'vitest';
import {
  buildRestartAnalysisPrompt,
  extractSectionNameFromRestartFailure,
  extractSectionSnippet,
  findPrinterConfigFilename,
  findSectionLocation,
  normalizeSectionHeader,
  truncateAiContext,
} from '@/utils/restartAnalysis';
import { configFile, configSection } from '@/test-utils/factories';

// LF-F8b: focused units for the pure restart-analysis helpers moved out of
// ApplyDialog (bodies byte-identical; the dialog's restart poll is NOT here).

describe('truncateAiContext', () => {
  it('passes content through at or under the limit', () => {
    expect(truncateAiContext('abc')).toBe('abc');
    expect(truncateAiContext('abcd', 4)).toBe('abcd');
  });

  it('cuts at the limit and appends the truncation notice', () => {
    expect(truncateAiContext('abcdef', 3)).toBe('abc\n\n# Context truncated after 3 characters.');
  });
});

describe('normalizeSectionHeader', () => {
  it('strips brackets, trims, collapses whitespace, and lowercases', () => {
    expect(normalizeSectionHeader('  [Gcode_macro   DO_it]  ')).toBe('gcode_macro do_it');
    expect(normalizeSectionHeader('MCU')).toBe('mcu');
  });
});

describe('findPrinterConfigFilename', () => {
  it('prefers an exact basename match, case-insensitively', () => {
    expect(findPrinterConfigFilename(['x/printer.cfg', 'Printer.CFG'])).toBe('Printer.CFG');
  });

  it('falls back to a nested printer.cfg path', () => {
    expect(findPrinterConfigFilename(['config/printer.cfg', 'other.cfg'])).toBe('config/printer.cfg');
  });

  it('returns null when no printer.cfg exists', () => {
    expect(findPrinterConfigFilename(['mcu.cfg'])).toBeNull();
  });
});

describe('extractSectionNameFromRestartFailure', () => {
  it('reads the quoted section from the restart message', () => {
    expect(extractSectionNameFromRestartFailure("Config error in section 'extruder': bad pin", [])).toBe('extruder');
  });

  it('falls through to the error lines when the message has no section', () => {
    expect(extractSectionNameFromRestartFailure('Restart failed', ['Invalid section "heater_bed"'])).toBe('heater_bed');
  });

  it('trims whitespace inside the quotes', () => {
    expect(extractSectionNameFromRestartFailure("section '  output_pin  '", [])).toBe('output_pin');
  });

  it('returns null when nothing names a section', () => {
    expect(extractSectionNameFromRestartFailure('Shutdown', ['no clues here'])).toBeNull();
  });
});

describe('findSectionLocation', () => {
  const files = {
    'printer.cfg': configFile([
      configSection({ section_type: 'mcu', section_name: '', full_header: 'mcu', line_number: 3 }),
      configSection({ section_type: 'gcode_macro', section_name: 'PARK', full_header: 'gcode_macro PARK', line_number: 20 }),
    ]),
  };

  it('matches a plain header case-insensitively', () => {
    expect(findSectionLocation(files, 'MCU')).toEqual({ filename: 'printer.cfg', sectionIndex: 0 });
  });

  it('matches bracketed and spaced header spellings', () => {
    expect(findSectionLocation(files, '[gcode_macro park]')).toEqual({ filename: 'printer.cfg', sectionIndex: 1 });
    expect(findSectionLocation(files, 'gcode_macro   PARK')).toEqual({ filename: 'printer.cfg', sectionIndex: 1 });
  });

  it('returns null for an unknown section', () => {
    expect(findSectionLocation(files, 'heater_generic')).toBeNull();
  });
});

describe('extractSectionSnippet', () => {
  const text = ['[mcu]', 'a: 1', '', '[pause]', 'b: 2'].join('\n');
  const parsed = configFile([
    configSection({ line_number: 1 }),
    configSection({ line_number: 4 }),
  ]);

  it('slices from the section header to the next section', () => {
    // The slice is TRIMMED (moved law): trailing blank lines before the next
    // header never reach the AI prompt.
    expect(extractSectionSnippet(text, parsed, 0)).toBe('[mcu]\na: 1');
  });

  it('slices to EOF for the last section', () => {
    expect(extractSectionSnippet(text, parsed, 1)).toBe('[pause]\nb: 2');
  });

  it('returns null for an out-of-range index', () => {
    expect(extractSectionSnippet(text, parsed, 9)).toBeNull();
  });

  it('returns null for a whitespace-only slice', () => {
    const blank = configFile([configSection({ line_number: 1 }), configSection({ line_number: 2 })]);
    expect(extractSectionSnippet('\nbody', blank, 0)).toBeNull();
  });
});

describe('buildRestartAnalysisPrompt', () => {
  const minimal = {
    restartMessage: 'Restart failed: shutdown',
    restartErrors: [],
    logPath: null,
    logExcerpt: '',
    printerConfigFilename: null,
    printerConfigText: null,
    sectionName: null,
    sectionFilename: null,
    sectionText: null,
  };

  it('always carries the directive and the restart result', () => {
    const prompt = buildRestartAnalysisPrompt(minimal);
    expect(prompt).toContain('A Klipper FIRMWARE_RESTART failed');
    expect(prompt).toContain('Restart result:\nRestart failed: shutdown');
    expect(prompt).not.toContain('Recent Klipper error lines');
    expect(prompt).not.toContain('klippy.log excerpt');
    expect(prompt).not.toContain('Config section mentioned by the error');
  });

  it('assembles every optional block', () => {
    const prompt = buildRestartAnalysisPrompt({
      ...minimal,
      restartErrors: ['error one', 'error two'],
      logPath: '/tmp/klippy.log',
      logExcerpt: 'log tail',
      printerConfigFilename: 'printer.cfg',
      printerConfigText: '[mcu]',
      sectionName: 'extruder',
      sectionFilename: 'extruder.cfg',
      sectionText: '[extruder]',
    });
    expect(prompt).toContain('Recent Klipper error lines:\n```text\nerror one\nerror two\n```');
    expect(prompt).toContain('Relevant klippy.log excerpt from /tmp/klippy.log:\n```text\nlog tail\n```');
    expect(prompt).toContain('Current printer.cfg:\n```cfg\n[mcu]\n```');
    expect(prompt).toContain('Config section mentioned by the error in extruder.cfg:\n```cfg\n[extruder]\n```');
  });

  it('skips the log block for a whitespace-only excerpt and the log path suffix without a path', () => {
    const prompt = buildRestartAnalysisPrompt({ ...minimal, logExcerpt: '   ' });
    expect(prompt).not.toContain('klippy.log excerpt');
    const withPath = buildRestartAnalysisPrompt({ ...minimal, logExcerpt: 'tail' });
    expect(withPath).toContain('Relevant klippy.log excerpt:\n```text\ntail\n```');
  });

  it('truncates an oversized printer config', () => {
    const prompt = buildRestartAnalysisPrompt({
      ...minimal,
      printerConfigFilename: 'printer.cfg',
      printerConfigText: 'x'.repeat(40_001),
    });
    expect(prompt).toContain('Context truncated after 40000 characters.');
  });
});
