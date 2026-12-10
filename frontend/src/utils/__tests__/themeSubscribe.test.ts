import { describe, expect, it } from 'vitest';
import { applyTheme, subscribeTheme } from '../theme';

describe('subscribeTheme', () => {
  it('notifies on every applyTheme and stops after unsubscribe', () => {
    const seen: string[] = [];
    const off = subscribeTheme(() => seen.push('tick'));
    applyTheme('light', null);
    applyTheme('current', null);
    off();
    applyTheme('light', null);
    expect(seen).toEqual(['tick', 'tick']);
  });
});
