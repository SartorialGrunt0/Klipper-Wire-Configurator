/**
 * Extract the human-readable message from a caught value, or the caller's
 * fallback when the thrown value is not an Error instance. One home for the
 * `err instanceof Error ? err.message : …` pattern across the frontend.
 */
export function errorMessage(error: unknown, fallback: string): string {
  return error instanceof Error ? error.message : fallback;
}
