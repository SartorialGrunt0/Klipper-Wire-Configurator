/**
 * D-18 pairing law: the solid severity-fill classes are stated once, by
 * getSaveButtonClass — components that inline the same fill for badges /
 * action buttons must stay in lockstep with its OUTPUTS. This test derives
 * the expected tokens by calling getSaveButtonClass (never copying the
 * class strings) and fails when a component embeds a fill the Save button
 * no longer produces (e.g. after a palette repaint).
 */
import { describe, expect, it } from 'vitest';
import { readdirSync, readFileSync, statSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { getSaveButtonClass } from '../saveButtonClass';
import type { ValidationResult } from '../../types/config';

function val(severity: 'error' | 'warning'): ValidationResult {
  return {
    has_errors: severity === 'error',
    has_warnings: severity === 'warning',
    errors: [{ severity, section: '', param: '', message: '', line_number: 0 }],
  };
}

function walk(dir: string): string[] {
  const out: string[] = [];
  for (const entry of readdirSync(dir)) {
    const full = path.join(dir, entry);
    if (statSync(full).isDirectory()) out.push(...walk(full));
    else out.push(full);
  }
  return out;
}

const srcDir = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..');
const componentsDir = path.join(srcDir, 'components');

const SAVE_BUTTON_OUTPUTS = [
  getSaveButtonClass(false, {}),
  getSaveButtonClass(true, {}),
  getSaveButtonClass(true, { 'a.cfg': val('warning') }),
  getSaveButtonClass(true, { 'a.cfg': val('error') }),
];

const SOLID_FILL =
  /bg-\[var\(--color-(?:danger-strong|success-strong|warning)\)\] text-(?:white|\[var\(--color-on-warning\)\])/g;

describe('saveButtonClass severity pairing', () => {
  it('every inlined solid severity fill in components is a Save button output fragment', () => {
    const files = walk(componentsDir).filter(
      (f) => /\.tsx?$/.test(f) && !/\.test\.tsx?$/.test(f),
    );
    expect(files.length).toBeGreaterThan(20);

    const stale: string[] = [];
    for (const file of files) {
      const src = readFileSync(file, 'utf8');
      for (const match of src.matchAll(SOLID_FILL)) {
        const token = match[0];
        if (!SAVE_BUTTON_OUTPUTS.some((cls) => cls.includes(token))) {
          stale.push(`${path.relative(srcDir, file)}: ${token}`);
        }
      }
    }
    expect(stale).toEqual([]);
  });
});
