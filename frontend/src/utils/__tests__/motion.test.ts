import { describe, expect, it } from 'vitest';
import { EASE_FOLD, EASE_IN, EASE_OUT, MOTION, motionVars } from '../motion';

describe('MOTION', () => {
  it('pins the values the index.css --kl-* variables are written against', () => {
    expect(MOTION).toEqual({
      enterMs: 160,
      exitMs: 110,
      menuMs: 130,
      panelMs: 220,
      panelExitMs: 170,
      overlayFadeMs: 300,
      exitBufferMs: 20,
    });
  });

  it('keeps exits faster than enters (house law)', () => {
    expect(MOTION.exitMs).toBeLessThan(MOTION.enterMs);
    expect(MOTION.panelExitMs).toBeLessThan(MOTION.panelMs);
  });
});

describe('motionVars', () => {
  it('returns exactly the five --kl-* custom properties', () => {
    expect(motionVars(160, 110)).toEqual({
      '--kl-enter-ms': '160ms',
      '--kl-exit-ms': '110ms',
      '--kl-enter-ease': EASE_OUT,
      '--kl-exit-ease': EASE_IN,
      '--kl-fold-ease': EASE_FOLD,
    });
    expect(Object.keys(motionVars(160, 110))).toEqual([
      '--kl-enter-ms',
      '--kl-exit-ms',
      '--kl-enter-ease',
      '--kl-exit-ease',
      '--kl-fold-ease',
    ]);
  });

  it('pins the three ease curves', () => {
    expect(EASE_OUT).toBe('cubic-bezier(0.22, 1, 0.36, 1)');
    expect(EASE_IN).toBe('cubic-bezier(0.4, 0, 1, 1)');
    expect(EASE_FOLD).toBe('cubic-bezier(0.4, 0, 0.2, 1)');
  });
});
