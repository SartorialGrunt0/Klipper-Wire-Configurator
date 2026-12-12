import { describe, expect, it } from 'vitest';
import { anchorJumpBehavior } from '../referenceJump';

describe('anchorJumpBehavior', () => {
  it('animates jumps within two viewports', () => {
    expect(anchorJumpBehavior({ distancePx: 400, viewportPx: 800 })).toBe('smooth');
    expect(anchorJumpBehavior({ distancePx: -1200, viewportPx: 800 })).toBe('smooth');
    expect(anchorJumpBehavior({ distancePx: 1600, viewportPx: 800 })).toBe('smooth');
  });

  it('lands instantly for jumps beyond two viewports', () => {
    expect(anchorJumpBehavior({ distancePx: 1601, viewportPx: 800 })).toBe('auto');
    expect(anchorJumpBehavior({ distancePx: -40000, viewportPx: 800 })).toBe('auto');
  });
});
