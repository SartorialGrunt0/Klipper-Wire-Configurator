import { describe, expect, it } from 'vitest';
import { errorMessage } from '../errorMessage';

describe('errorMessage', () => {
  it('returns the Error message', () => {
    expect(errorMessage(new Error('boom'), 'fallback')).toBe('boom');
  });

  it('returns the fallback for non-Error values', () => {
    expect(errorMessage('nope', 'fallback')).toBe('fallback');
    expect(errorMessage(null, 'fallback')).toBe('fallback');
    expect(errorMessage({ message: 'not an Error' }, 'fallback')).toBe('fallback');
  });

  it('keeps an empty Error message rather than substituting the fallback', () => {
    expect(errorMessage(new Error(''), 'fallback')).toBe('');
  });

  it('preserves subclass messages', () => {
    class ApiError extends Error {}
    expect(errorMessage(new ApiError('denied'), 'fallback')).toBe('denied');
  });
});
