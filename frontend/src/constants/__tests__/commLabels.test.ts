import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { COMM_COLORS, COMM_DESCRIPTIONS, COMM_LABELS } from '@/constants/graphColors';

const settingsPanel = () =>
  readFileSync(fileURLToPath(new URL('../../components/SettingsPanel.tsx', import.meta.url)), 'utf-8');

describe('comm labels single source (D-05)', () => {
  it('pins the exact comm copy values (graphColors is the truth)', () => {
    expect(COMM_LABELS).toEqual({ usb: 'USB', canbus: 'CAN', uart: 'UART' });
    expect(COMM_DESCRIPTIONS).toEqual({
      usb: 'Universal Serial Bus',
      canbus: 'Controller Area Network',
      uart: 'Universal Async Receiver/Transmitter',
    });
    expect(COMM_COLORS).toEqual({
      usb: 'var(--color-usb)',
      canbus: 'var(--color-canbus)',
      uart: 'var(--color-uart)',
    });
  });

  it('SettingsPanel imports the comm maps from graphColors, not local restatements', () => {
    const text = settingsPanel();
    expect(text).toMatch(
      /import\s*\{[\s\S]*?\bCOMM_LABELS\b[\s\S]*?\}\s*from\s*'\.\.\/constants\/graphColors'/,
    );
    expect(text).toMatch(
      /import\s*\{[\s\S]*?\bCOMM_DESCRIPTIONS\b[\s\S]*?\}\s*from\s*'\.\.\/constants\/graphColors'/,
    );
    expect(text).toMatch(
      /import\s*\{[\s\S]*?\bCOMM_COLORS\b[\s\S]*?\}\s*from\s*'\.\.\/constants\/graphColors'/,
    );
    expect(text).not.toContain("canbus: 'CAN Bus'");
    expect(text).not.toContain('Receiver-Transmitter');
    expect(text).not.toMatch(/const\s+(LABELS|DESCS|COLORS)\s*=\s*\{\s*usb:/);
    expect(text).not.toMatch(/const\s+COMM_(LABELS|DESCRIPTIONS|COLORS)\b/);
  });
});
