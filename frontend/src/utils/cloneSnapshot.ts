/**
 * Snapshot-safe deep clone (LF-F4 split out of stores/graphStore.ts).
 *
 * Undo history entries and section copies must never share mutable objects
 * with the live stores, so every deep copy goes through here: structuredClone
 * when the runtime offers it, JSON round-trip as the portable fallback.
 */

export function cloneSnapshot<T>(value: T): T {
  if (typeof structuredClone === 'function') {
    return structuredClone(value);
  }
  return JSON.parse(JSON.stringify(value)) as T;
}
