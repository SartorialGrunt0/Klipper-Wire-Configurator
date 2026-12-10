/**
 * MacroDesigner simulation-column theme pins (PR #50 review, item 1).
 *
 * The sim column used to be hardcoded dark in BOTH themes (the token sweep
 * flipped its text but not its surfaces). These pins lock the fix:
 *  - every --color-sim-* token exists in the dark AND light theme blocks;
 *  - the DARK bytes are numerically identical to the pre-theme literals
 *    (the dark theme must not shift by even one RGB point);
 *  - in LIGHT, marks/strokes clear 3:1 on the viewport, ink/text clear 4.5:1,
 *    the grid stays visible (>1.2:1) — computed, not asserted;
 *  - static lock: MacroDesignerDialog.tsx carries no color literals outside
 *    the documented allowlist (ledColor default + marker rings/whites).
 */
import { readFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const here = dirname(fileURLToPath(import.meta.url));
const css = readFileSync(resolve(here, '../../index.css'), 'utf8');
const dialog = readFileSync(resolve(here, '../../components/dialogs/MacroDesignerDialog.tsx'), 'utf8');

function braceBlock(source: string, anchor: string): string {
  const start = source.indexOf(anchor);
  expect(start, `css anchor ${anchor} not found`).toBeGreaterThanOrEqual(0);
  const open = source.indexOf('{', start);
  let depth = 0;
  for (let i = open; i < source.length; i += 1) {
    if (source[i] === '{') depth += 1;
    else if (source[i] === '}') {
      depth -= 1;
      if (depth === 0) return source.slice(open, i);
    }
  }
  throw new Error(`unbalanced braces after ${anchor}`);
}

function varsOf(block: string): Map<string, string> {
  const out = new Map<string, string>();
  for (const m of block.matchAll(/(--[a-z0-9-]+)\s*:\s*([^;]+);/g)) {
    out.set(m[1], m[2].trim());
  }
  return out;
}

type RGBA = { r: number; g: number; b: number; a: number };
function parseColor(raw: string, ctx: string): RGBA {
  const v = raw.trim();
  const rgba = v.match(/^rgba?\(([^)]+)\)$/i);
  if (rgba) {
    const p = rgba[1].split(/[,/\s]+/).filter(Boolean).map(Number);
    expect(p.length >= 3, `bad rgba "${v}" in ${ctx}`).toBe(true);
    return { r: p[0], g: p[1], b: p[2], a: p.length > 3 ? p[3] : 1 };
  }
  const hex = v.match(/^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/i);
  if (hex) {
    const h = hex[1].length === 3 ? hex[1].split('').map((c) => c + c).join('') : hex[1];
    return {
      r: parseInt(h.slice(0, 2), 16),
      g: parseInt(h.slice(2, 4), 16),
      b: parseInt(h.slice(4, 6), 16),
      a: 1,
    };
  }
  throw new Error(`unparseable color "${v}" in ${ctx}`);
}

function over(fg: RGBA, bg: RGBA): RGBA {
  const a = fg.a;
  return {
    r: fg.r * a + bg.r * (1 - a),
    g: fg.g * a + bg.g * (1 - a),
    b: fg.b * a + bg.b * (1 - a),
    a: 1,
  };
}

function lum(c: RGBA): number {
  const lin = [c.r, c.g, c.b].map((x) => {
    const s = x / 255;
    return s <= 0.03928 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * lin[0] + 0.7152 * lin[1] + 0.0722 * lin[2];
}

function contrast(a: RGBA, b: RGBA): number {
  const l1 = Math.max(lum(a), lum(b));
  const l2 = Math.min(lum(a), lum(b));
  return (l1 + 0.05) / (l2 + 0.05);
}

const SIM_TOKENS = [
  '--color-sim-col-top',
  '--color-sim-col-bottom',
  '--color-sim-view-top',
  '--color-sim-view-bottom',
  '--color-sim-panel',
  '--color-sim-grid-fine',
  '--color-sim-grid-major',
  '--color-sim-ink',
  '--color-sim-machine',
  '--color-sim-machine-fill',
  '--color-sim-plate',
  '--color-sim-plate-wash',
  '--color-sim-path',
  '--color-sim-nogo',
  '--color-sim-nogo-selected',
  '--color-sim-nogo-fill',
  '--color-sim-nogo-dot',
  '--color-sim-dock',
  '--color-sim-selection',
  '--color-sim-probe',
  '--color-sim-toolhead',
  '--color-sim-heat',
] as const;

// Exact pre-theme literals from main (whitespace-insensitive numeric compare).
const DARK_BYTES: Record<string, string> = {
  '--color-sim-col-top': 'rgba(15,23,42,0.96)',
  '--color-sim-col-bottom': 'rgba(15,23,42,0.82)',
  '--color-sim-view-top': 'rgba(15,23,42,0.9)',
  '--color-sim-view-bottom': 'rgba(30,41,59,0.95)',
  '--color-sim-panel': 'rgba(15,23,42,0.72)',
  '--color-sim-grid-fine': 'rgba(148,163,184,0.07)',
  '--color-sim-grid-major': 'rgba(148,163,184,0.2)',
  '--color-sim-ink': 'rgba(241,245,249,0.7)',
  '--color-sim-machine': 'rgba(100,160,200,0.4)',
  '--color-sim-machine-fill': 'rgba(100,160,200,0.04)',
  '--color-sim-plate': 'rgba(56,189,248,0.75)',
  '--color-sim-plate-wash': 'rgba(56,189,248,0.06)',
  '--color-sim-path': 'rgba(34,197,94,0.95)',
  '--color-sim-nogo': 'rgba(248,113,113,0.9)',
  '--color-sim-nogo-selected': 'rgba(248,113,113,1)',
  '--color-sim-nogo-fill': 'rgba(248,113,113,0.18)',
  '--color-sim-nogo-dot': 'rgba(248,113,113,0.95)',
  '--color-sim-dock': 'rgba(52,211,153,0.95)',
  '--color-sim-selection': 'rgba(250,204,21,0.95)',
  '--color-sim-probe': 'rgba(251,191,36,0.95)',
  '--color-sim-toolhead': 'rgba(56,189,248,0.92)',
  '--color-sim-heat': 'rgba(251,146,60,0.98)',
};

function sameColor(a: RGBA, b: RGBA): boolean {
  return Math.abs(a.r - b.r) < 0.51 && Math.abs(a.g - b.g) < 0.51
    && Math.abs(a.b - b.b) < 0.51 && Math.abs(a.a - b.a) < 0.005;
}

describe('macro sim column theme tokens', () => {
  const dark = varsOf(braceBlock(css, ':root'));
  const light = varsOf(braceBlock(css, "[data-theme='light']"));

  it('defines every sim token in both theme blocks', () => {
    for (const t of SIM_TOKENS) {
      expect(dark.get(t), `dark ${t}`).toBeTruthy();
      expect(light.get(t), `light ${t}`).toBeTruthy();
    }
  });

  it('keeps every dark token byte-identical to the pre-theme literal', () => {
    for (const [t, orig] of Object.entries(DARK_BYTES)) {
      expect(sameColor(parseColor(dark.get(t)!, t), parseColor(orig, t)),
        `dark ${t} shifted from ${orig}`).toBe(true);
    }
  });

  it('light theme: marks and strokes clear 3:1 on the viewport', () => {
    const white = parseColor('#ffffff', 'white');
    const viewport = over(parseColor(light.get('--color-sim-view-bottom')!, 'view'), white);
    for (const t of ['--color-sim-plate', '--color-sim-path', '--color-sim-nogo',
      '--color-sim-nogo-dot', '--color-sim-dock', '--color-sim-probe',
      '--color-sim-toolhead', '--color-sim-heat', '--color-sim-selection']) {
      const c = contrast(over(parseColor(light.get(t)!, t), viewport), viewport);
      expect(c, `${t} on light viewport (${c.toFixed(2)}:1)`).toBeGreaterThanOrEqual(3);
    }
  });

  it('light theme: axis ink and panel text clear 4.5:1', () => {
    const white = parseColor('#ffffff', 'white');
    const viewport = over(parseColor(light.get('--color-sim-view-bottom')!, 'view'), white);
    const ink = contrast(over(parseColor(light.get('--color-sim-ink')!, 'ink'), viewport), viewport);
    expect(ink, `axis ink (${ink.toFixed(2)}:1)`).toBeGreaterThanOrEqual(4.5);

    const column = over(parseColor(light.get('--color-sim-col-bottom')!, 'col'), white);
    const panel = over(parseColor(light.get('--color-sim-panel')!, 'panel'), column);
    for (const t of ['--color-text-primary', '--color-text-secondary']) {
      const c = contrast(over(parseColor(light.get(t)!, t), panel), panel);
      expect(c, `light ${t} on sim panel (${c.toFixed(2)}:1)`).toBeGreaterThanOrEqual(4.5);
    }
  });

  it('light theme: the grid stays visible on the viewport', () => {
    const white = parseColor('#ffffff', 'white');
    const viewport = over(parseColor(light.get('--color-sim-view-bottom')!, 'view'), white);
    const c = contrast(over(parseColor(light.get('--color-sim-grid-major')!, 'grid'), viewport), viewport);
    expect(c, `grid major (${c.toFixed(2)}:1)`).toBeGreaterThanOrEqual(1.2);
  });

  it('static lock: the dialog carries no color literals outside the allowlist', () => {
    const allowed = new Set(['#00ffaa']); // ledColor default — user-picked state, not a theme color
    for (const m of dialog.matchAll(/['"]((?:rgba?\(|hsla?\(|#[0-9a-fA-F]{3,8})[^'"]*)['"]/g)) {
      expect(allowed.has(m[1].replace(/\s+/g, '')), `raw color literal ${m[1]}`).toBe(true);
    }
    // theme-flipped classes must not sneak a palette utility back in
    expect(dialog).not.toMatch(/(bg|text|border)-(slate|gray|zinc|neutral|stone|red|orange|amber|yellow|lime|green|emerald|teal|cyan|sky|blue|indigo|violet|purple|fuchsia|pink|rose)-\d/);
    // fill/stroke attributes only accept literals the lock whitelists
    for (const m of dialog.matchAll(/(?:fill|stroke)="([^"]*)"/g)) {
      const v = m[1];
      const ok = v === 'none' || v === 'white' || v === 'currentColor' || v.startsWith('url(');
      expect(ok, `fill/stroke attribute ${v}`).toBe(true);
    }
    // var() in a presentation ATTRIBUTE is inert (PR #50 B9) — it must go in style
    expect(dialog).not.toMatch(/(?:fill|stroke)=\{[^}]*var\(/);
  });
});
