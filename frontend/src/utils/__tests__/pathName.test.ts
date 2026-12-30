import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { basenameOf } from '@/utils/pathName';

// Samples covering every spelling the sweep replaced (issue #92):
// the greedy replace, the both-separator split/pop, and the POSIX-only
// split/pop used by the zip/native-listing dialogs.
const SAMPLES: Array<[string, string]> = [
  ['printer.cfg', 'printer.cfg'],
  ['boards/toolhead.cfg', 'toolhead.cfg'],
  ['sub\\boards\\tool.cfg', 'tool.cfg'],
  ['mixed/sub\\win/last.cfg', 'last.cfg'],
  ['trailing/', ''],
  ['trailing\\', ''],
  ['a//b.cfg', 'b.cfg'],
  ['', ''],
  ['/printer.cfg', 'printer.cfg'],
  ['C:\\Users\\k\\printer.cfg', 'printer.cfg'],
  ['./KAMP/old.cfg', 'old.cfg'],
];

describe('basenameOf (single basename rule, #92)', () => {
  for (const [input, expected] of SAMPLES) {
    it(`strips to '${expected}' for '${input}'`, () => {
      expect(basenameOf(input)).toBe(expected);
    });
  }

  it('is identical to the greedy replace spelling it replaces', () => {
    for (const [input] of SAMPLES) {
      expect(basenameOf(input)).toBe(input.replace(/^.*[\\/]/, ''));
    }
  });

  it('is identical to the split(/[\\\\/]/).pop() ?? fallback spelling (pop is never undefined on split)', () => {
    for (const [input] of SAMPLES) {
      // The old `|| ''`/`?? p` fallbacks could never fire: String.split
      // always returns a non-empty array, so .pop() is always a string.
      expect(basenameOf(input)).toBe(input.split(/[\\/]/).pop() ?? input);
    }
  });

  it('agrees with the POSIX-only split spellings on separator-free-tail paths', () => {
    // OpenFromPiDialog/ImportDialog fed it backend/zip paths, which only ever
    // carry '/'; on that domain the util is exact-equal to the old code.
    for (const [input] of SAMPLES.filter((s) => !s[0].includes('\\'))) {
      expect(basenameOf(input)).toBe(input.split('/').pop() ?? input);
    }
  });
});

// Source lock (#92): the repo must keep ONE basename rule. An inline
// regex/split spelling of basename extraction in production source means a
// new private copy has crept in — main-file law (#R2A) then drifts by file.
describe('basename rule is spelled in exactly one place (#92 source lock)', () => {
  const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
  const INLINE = [
    /replace\(\s*\/\^\.\*\[\\{2}\/\]/, // p.replace(/^.*[\\/]/
    /replace\(\s*\/\^\.\*\[\\\\\/\]/,
    /split\(\s*\/\[\\{2}\/\]/, // p.split(/[\\/]/
    /split\(\s*\/\[\\\\\/\]/,
  ];

  function collect(abs: string): string[] {
    if (statSync(abs).isFile()) return [abs];
    return readdirSync(abs).flatMap((e) => collect(path.join(abs, e)));
  }

  const files = collect(srcDir).filter(
    (f) =>
      /\.(ts|tsx)$/.test(f) &&
      !f.includes('__tests__') &&
      !f.endsWith('pathName.ts'),
  );

  it('production source contains no inline basename-extraction spelling', () => {
    const offenders = files.filter((f) => {
      const src = readFileSync(f, 'utf8');
      return INLINE.some((re) => re.test(src));
    });
    expect(offenders.map((f) => path.relative(srcDir, f))).toEqual([]);
  });

  it('detector self-test: catches the banned spellings', () => {
    expect(INLINE.some((re) => re.test("const b = p.replace(/^.*[\\\\/]/, '');"))).toBe(true);
    expect(INLINE.some((re) => re.test("const b = s.split(/[\\\\/]/).pop() ?? '';"))).toBe(true);
    expect(INLINE.some((re) => re.test("basenameOf(x) === 'printer.cfg'"))).toBe(false);
  });
});
