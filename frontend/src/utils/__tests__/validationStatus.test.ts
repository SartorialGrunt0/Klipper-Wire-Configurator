import { describe, expect, it } from 'vitest';
import {
  combineValidationStatuses,
  getValidationStatusColor,
  hasValidationDot,
  getValidationStatusLabel,
} from '@/utils/validationStatus';
import type { ValidationError } from '@/types/config';
import type { ValidationStatus } from '@/types/graph';

function issue(overrides: Partial<ValidationError> = {}): ValidationError {
  return {
    severity: 'error',
    section: 'mcu',
    param: '',
    message: 'problem',
    line_number: 1,
    ...overrides,
  };
}

describe('combineValidationStatuses', () => {
  it('error wins over everything', () => {
    expect(combineValidationStatuses(['valid', 'warning', 'error'])).toBe('error');
    expect(combineValidationStatuses(['error'])).toBe('error');
  });

  it('warning beats valid', () => {
    expect(combineValidationStatuses(['valid', 'warning'])).toBe('warning');
    expect(combineValidationStatuses(['valid', null, undefined])).toBe('valid');
  });

  it('returns valid for empty or all-null inputs', () => {
    expect(combineValidationStatuses([])).toBe('valid');
    expect(combineValidationStatuses([null, undefined])).toBe('valid');
  });

  it('excludes null/undefined from the result', () => {
    const status: ValidationStatus = combineValidationStatuses(['warning', null]);
    expect(status).toBe('warning');
  });
});

describe('getValidationStatusColor', () => {
  it('maps statuses to CSS variables', () => {
    expect(getValidationStatusColor('error')).toBe('var(--color-danger-text)');
    expect(getValidationStatusColor('warning')).toBe('var(--color-warning-mark)');
    expect(getValidationStatusColor('valid')).toBe('var(--color-success)');
  });
});

describe('getValidationStatusLabel', () => {
  it('maps statuses to labels', () => {
    expect(getValidationStatusLabel('error')).toBe('Validation errors');
    expect(getValidationStatusLabel('warning')).toBe('Validation warnings');
    expect(getValidationStatusLabel('valid')).toBe('No validation issues');
  });
});

describe('hasValidationDot', () => {
  it('shows a dot only when there is something to see', () => {
    expect(hasValidationDot('error')).toBe(true);
    expect(hasValidationDot('warning')).toBe(true);
    expect(hasValidationDot('valid')).toBe(false);
  });
});
