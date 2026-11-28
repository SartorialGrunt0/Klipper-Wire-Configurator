import type { ValidationResult } from '../types/config';

/**
 * Tailwind class string for the Save button's state color. Shared between the
 * toolbar Save button and the Save (Apply) dialog so both always agree:
 * grey = no unsaved changes, green = valid, yellow = warnings, red = errors.
 *
 * `textParseError` mirrors the Apply dialog's block: when the active text can't
 * be parsed, the latest text would be dropped on save, so the button goes red
 * even if the last full validation (of the last-good model) was clean.
 */
export function getSaveButtonClass(
  isDirty: boolean,
  validation: Record<string, ValidationResult>,
  textParseError: boolean = false,
): string {
  if (!isDirty) {
    // No changes — normal grey
    return 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-bg-primary)]';
  }
  const hasErrors = Object.values(validation).some((v) =>
    v.errors.some((e) => e.severity === 'error'),
  );
  const hasWarnings = Object.values(validation).some((v) =>
    v.errors.some((e) => e.severity === 'warning'),
  );
  if (textParseError || hasErrors) {
    return 'bg-[var(--color-danger-strong)] text-white hover:bg-[var(--color-danger-hover)]';
  }
  if (hasWarnings) {
    return 'bg-[var(--color-warning)] text-[var(--color-bg-primary)] hover:opacity-90';
  }
  // Valid changes
  return 'bg-[var(--color-success-strong)] text-white hover:bg-[var(--color-success-hover)]';
}
