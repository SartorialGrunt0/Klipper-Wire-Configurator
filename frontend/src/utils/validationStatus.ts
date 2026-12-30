import type { ValidationStatus } from '../types/graph';

export function combineValidationStatuses(
  statuses: Array<ValidationStatus | null | undefined>,
): ValidationStatus {
  if (statuses.some((status) => status === 'error')) return 'error';
  if (statuses.some((status) => status === 'warning')) return 'warning';
  return 'valid';
}


/**
 * Dot model for graph nodes and list rows: a dot means "there is something
 * to see". A clean (or not-yet-validated) node renders NO dot at all —
 * green used to conflate "valid" with "never checked", and the visibility
 * filter already hides dots rather than turning them green.
 */
export function hasValidationDot(status: ValidationStatus): boolean {
  return status !== 'valid';
}

export function getValidationStatusColor(status: ValidationStatus): string {
  if (status === 'error') return 'var(--color-danger-text)';
  if (status === 'warning') return 'var(--color-warning-mark)';
  return 'var(--color-success)';
}

export function getValidationStatusLabel(status: ValidationStatus): string {
  if (status === 'error') return 'Validation errors';
  if (status === 'warning') return 'Validation warnings';
  return 'No validation issues';
}
