import { readFileSync } from 'fs';
import { join } from 'path';
import { describe, it, expect } from 'vitest';

// Source-lock tests — the house pin for component-local geometry laws.
// Issue #102: the hover-gated action row in graph node cards must NEVER be
// an in-flow layout child. Mounting/unmounting in-flow buttons changes the
// header row's content height, and the header text + React Flow handle dots
// bounce vertically with every hover transition. The law, per node:
//   1. NodeActions renders inside .kwc-node-actions-overlay (position:
//      absolute — zero layout participation), gated on the DEBOUNCED reveal
//      state from useHoverReveal — never on raw `isHovered`.
//   2. Raw isHovered may remain only for opacity-only affordances (handle
//      dots, the collapsed-PRIMARY label) — it must not drive mount/unmount.

const nodeDir = join(__dirname, '..');
const cssPath = join(__dirname, '..', '..', '..', 'index.css');

const read = (f: string) => readFileSync(join(nodeDir, f), 'utf8');

for (const file of ['HardwareNode.tsx', 'CustomGroupNode.tsx']) {
  describe(`${file} — hover action row is out of layout (#102)`, () => {
    const src = read(file);

    it('renders NodeActions inside the absolutely-positioned overlay', () => {
      expect(src).toContain('kwc-node-actions-overlay');
      const overlayAt = src.indexOf('kwc-node-actions-overlay');
      const actionsAt = src.indexOf('<NodeActions');
      expect(overlayAt).toBeGreaterThan(-1);
      expect(actionsAt).toBeGreaterThan(overlayAt);
    });

    it('the action row mount is gated on the debounced reveal, not raw isHovered', () => {
      // The old in-flow shape was `{isHovered && (<div …><NodeActions/></div>)}`.
      // BLIND SPOT (round-1 review): this is a regex lock on the source text;
      // a rewrite that mounts NodeActions in-flow by some NEW syntax would
      // slip past it. The behavioral witness is the overlay-inside-card DOM
      // assertion in the Playwright probe, not this file.
      expect(src).not.toMatch(/\{isHovered && \(/);
      expect(src).toContain('useHoverReveal');
      const revealGate = src.match(/\{(showActions|reveal\.shown) && \(/);
      expect(revealGate).not.toBeNull();
    });

    it('the card still wires hover transitions through the reveal hook on BOTH edges', () => {
      expect(src).toMatch(/onMouseEnter=\{\(\) =>[\s\S]{0,160}reveal\.enter\(\)/);
      expect(src).toMatch(/onMouseLeave=\{\(\) =>[\s\S]{0,160}reveal\.leave\(\)/);
    });
  });
}

describe('HardwareNode — PRIMARY label rides the reveal, not raw hover', () => {
  const src = read('HardwareNode.tsx');
  it('hidePrimaryLabel keys on the debounced reveal so it swaps in step with the buttons', () => {
    const line = src.split('\n').find((l) => l.includes('hidePrimaryLabel ='));
    expect(line).toBeDefined();
    expect(line).toMatch(/showActions|reveal\.shown/);
    expect(line).not.toMatch(/isPrimary && isHovered/);
  });
});

describe('index.css — the overlay is position:absolute', () => {
  const css = readFileSync(cssPath, 'utf8');
  it('.kwc-node-actions-overlay exists and takes no layout space', () => {
    const block = css.match(/\.kwc-node-actions-overlay\s*\{[^}]*\}/);
    expect(block).not.toBeNull();
    expect(block![0]).toMatch(/position:\s*absolute/);
  });
});
