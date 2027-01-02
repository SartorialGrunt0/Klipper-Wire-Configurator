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

    it('renders NodeActions INSIDE the absolutely-positioned overlay (structural)', () => {
      // Nesting is the law, not string order: a round-1 mutation witness got
      // the ordering-only check to pass with NodeActions back in-flow and the
      // overlay class named only in a comment. This regex walks gate -> <div
      // overlay> -> <NodeActions with no intervening close tag.
      expect(src).toMatch(
        /\{(reveal\.shown|showActions) && \(\s*<div className="kwc-node-actions-overlay nodrag nopan">\s*<NodeActions/,
      );
      // Negative lock: no in-flow wrapper (ml-auto/shrink-0 flex children)
      // may ever own the NodeActions mount again.
      expect(src).not.toMatch(/<(div|span)[^>]*class[Nn]ame="[^"]*(ml-auto|shrink-0)[^"]*"[^>]*>\s*<NodeActions/);
    });

    it('the action row mount is gated on the debounced reveal, not raw isHovered', () => {
      // The old in-flow shape was `{isHovered && (<div …><NodeActions/></div>)}`.
      // This is a source-text lock; its behavioral witnesses are the hook
      // timer tests (hooks/__tests__/useHoverReveal.test.ts) plus the
      // out-of-repo Playwright DOM probes (session artifacts: overlay-inside-
      // card + zero-geometry-delta assertions run against the built SPA).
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
    // Vertical alignment with the header text (Cliff 2027-01-02): 4px centers
    // the 26px button row on the header text line in both header modes.
    expect(block![0]).toMatch(/top:\s*4px/);
  });

  it('neither actions overlay carries box chrome; the card carries the hover outline', () => {
    // Cliff 2027-01-02: no background/border/shadow/padding boxes around the
    // buttons — on nodes (.kwc-node-actions-overlay) or file cards
    // (.kwc-actions-overlay). The hover affordance lives on the card itself.
    for (const cls of ['kwc-node-actions-overlay', 'kwc-actions-overlay']) {
      const block = css.match(new RegExp(`\\.${cls}\\s*\\{[^}]*\\}`));
      expect(block, `.${cls} rule missing`).not.toBeNull();
      expect(block![0], `.${cls} must not paint its own box`).not.toMatch(
        /background:|border(-\w+)?:|box-shadow:|padding:/
      );
    }
    // outline (not border-color): both node containers set border-color
    // inline (node color), which a stylesheet could never override.
    expect(css).toMatch(
      /\.kwc-hardware-container:hover[^,{]*,[\s\S]{0,80}\.kwc-group-node-card:hover[^{]*\{[^}]*outline:/
    );
  });

  it('tile actions sit ON the tile on the label line, with a constant gutter (#102 round 3)', () => {
    // The old design floated them ABOVE the tile (top:-28px). Positive small
    // top inside the 36px header row is now the contract; a negative top
    // re-introduces the off-card float.
    const overlay = css.match(/\.kwc-actions-overlay\s*\{[^}]*\}/)?.[0];
    expect(overlay).toBeDefined();
    expect(overlay).toMatch(/top:\s*4px/);
    expect(overlay).not.toMatch(/top:\s*-/);
    // constant right gutter on the tile header: never toggled, never collapses
    const header = css.match(/\.kwc-tile-header\s*\{[^}]*\}/)?.[0];
    expect(header).toBeDefined();
    expect(header).toMatch(/padding:\s*6px\s*50px\s*6px\s*10px/);
  });
});

describe('CompactTile.tsx — tile actions follow the node pattern (#102 round 3)', () => {
  const src = readFileSync(join(__dirname, '..', 'CompactTile.tsx'), 'utf8');

  it('NodeActions renders structurally inside the overlay, never in-flow', () => {
    expect(src).toMatch(
      /\(reveal\.shown \|\| selected\) && \(\s*<div className="kwc-actions-overlay nodrag nopan">\s*<NodeActions/s
    );
    expect(src).not.toMatch(/<div className="[^"]*shrink-0">\s*<NodeActions/);
  });

  it('hover is wired to the debounced reveal on both mouse edges', () => {
    expect(src).toMatch(/onMouseEnter=\{\(\) => reveal\.enter\(\)\}/);
    expect(src).toMatch(/onMouseLeave=\{\(\) => reveal\.leave\(\)\}/);
    expect(src).toMatch(/useHoverReveal\(\)/);
  });

  it('slideBadges wrapper is transform-only, gated on buttons-visible', () => {
    // The badge slides when the buttons are VISIBLE — hover-revealed or
    // selected — so it can never sit under a painted button.
    expect(src).toMatch(/const badgesVisible = reveal\.shown \|\| selected;/);
    expect(src).toMatch(/transform: badgesVisible \? 'translateX\(0\)' : 'translateX\(44px\)'/);
    expect(src).toMatch(/transition: 'transform 0\.15s ease'/);
    // transform only — layout-property animation is the #102 bounce law
    const wrapper = src.match(/slideBadges \? \([\s\S]{0,600}?badges\s*\n/)?.[0] ?? '';
    expect(wrapper).not.toMatch(/marginLeft:|marginRight:|display:|position:|left:/);
  });
});

describe('GroupNode.tsx — builder group tiles slide their count (#102 round 4)', () => {
  const src = readFileSync(join(__dirname, '..', 'GroupNode.tsx'), 'utf8');

  it('passes slideBadges so the number yields to the hover actions', () => {
    expect(src).toMatch(/\n\s*slideBadges\n\s*badges=\{\(/);
    // count badge rides in the slide wrapper: no own margin toggling
    expect(src).toMatch(/rounded-full font-bold ml-auto shrink-0/);
  });
});

describe('CustomGroupNode.tsx — count badge yields to the actions (#102 round 4)', () => {
  const src = readFileSync(join(__dirname, '..', 'CustomGroupNode.tsx'), 'utf8');

  it('the slide is transform-only, gated on the same reveal state', () => {
    // ml-auto parks it flush with the content edge; the resting +54px
    // translate slides it out of the button zone as actions reveal.
    expect(src).toMatch(/kwc-group-count ml-auto/);
    expect(src).toMatch(/transform: reveal\.shown \? 'translateX\(0\)' : 'translateX\(54px\)'/);
    expect(src).toMatch(/transition: 'transform 0\.15s ease'/);
    // no layout-property toggling on the badge (the #102 bounce law)
    const badge = src.match(/kwc-group-count[\s\S]{0,400}?childCount/)?.[0] ?? '';
    expect(badge).not.toMatch(/marginLeft:|marginRight:|display:|position:/);
  });
});
