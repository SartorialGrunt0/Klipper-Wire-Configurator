/**
 * PR #50 round-1 findings B2 + B9 (MEDIUM): after the theme sweep the graph
 * tiles' node colors became `var(--…)` references, so every `${color}22`-style
 * hex-alpha concatenation produced `var(--x)22` — an invalid color browsers
 * drop silently (the tinted card washes disappeared in BOTH themes) — and
 * `fill/stroke="var(…)"` presentation attributes are inert for the same
 * reason. Both failure shapes are invisible at runtime; this lock makes them
 * visible in CI.
 */
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import { withAlpha } from '../../constants/graphColors';

const src = (rel: string) =>
  readFileSync(fileURLToPath(new URL(`../../${rel}`, import.meta.url)), 'utf8');

describe('withAlpha', () => {
  it('reproduces the old hex-alpha strengths as color-mix percentages', () => {
    expect(withAlpha('var(--color-x)', '22')).toBe(
      'color-mix(in srgb, var(--color-x) 13.3%, transparent)',
    );
    expect(withAlpha('var(--color-x)', '33')).toContain('20.0%');
    expect(withAlpha('var(--color-x)', 'ff')).toContain('100.0%');
  });
});

describe('static lock: no invalid color composition in graph components', () => {
  const files = [
    'components/nodes/GroupNode.tsx',
    'components/nodes/FeatureNode.tsx',
    'components/nodes/HardwareNode.tsx',
    'components/nodes/SubComponentNode.tsx',
    'components/nodes/CustomGroupNode.tsx',
    'components/edges/EdgeBendHandles.tsx',
    'components/SettingsPanel.tsx',
    'components/dialogs/ContextChip.tsx',
  ];
  for (const f of files) {
    it(`${f}: no hex-alpha concatenation, no var() in fill/stroke attributes`, () => {
      const s = src(f);
      // `${...}22`-style suffix onto an interpolated color — invalid once the
      // interpolated value is a var() reference.
      expect(s).not.toMatch(/\$\{[^}]+\}[0-9A-Fa-f]{2}(?![0-9A-Za-z_])/);
      // var() in a presentation attribute never resolves — must be a style
      // prop. Literal form AND the brace form round 2 caught — name-based
      // (color/stroke/BAND_STROKE identifiers), so a var-carrying attribute
      // under some other identifier (`fill={tint}`) slips through; every
      // known color prop/const is named, new ones must be added here.
      expect(s).not.toMatch(/(?:fill|stroke)="var\(/);
      expect(s).not.toMatch(/(?:fill|stroke)=\{[^}]*\b(?:color|stroke|BAND_STROKE\[)/);
    });
  }
});
