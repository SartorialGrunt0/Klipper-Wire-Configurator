import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { COMM_COLORS, COMM_DESCRIPTIONS, COMM_LABELS } from '@/constants/graphColors';

const settingsPanel = () =>
  readFileSync(fileURLToPath(new URL('../../components/SettingsPanel.tsx', import.meta.url)), 'utf-8');

describe('comm labels single source (D-05)', () => {
  it('exposes a label, description and colour for every comm type', () => {
    for (const type of ['usb', 'canbus', 'uart']) {
      expect(COMM_LABELS[type], type).toBeTruthy();
      expect(COMM_DESCRIPTIONS[type], type).toBeTruthy();
      expect(COMM_COLORS[type], type).toBeTruthy();
    }
  });

  it('SettingsPanel renders comm copy from graphColors, not local restatements', () => {
    const text = settingsPanel();
    expect(text).toMatch(/COMM_LABELS[\s\S]*from '\.\.\/constants\/graphColors'|from '\.\.\/constants\/graphColors'[\s\S]*COMM_LABELS/);
    expect(text).not.toContain("canbus: 'CAN Bus'");
    expect(text).not.toContain('Receiver-Transmitter');
    expect(text).not.toMatch(/const\s+(LABELS|DESCS|COLORS)\s*=\s*\{\s*usb:/);
  });
});
