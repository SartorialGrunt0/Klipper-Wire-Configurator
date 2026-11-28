import type { ValidationError } from '../types/config';

export type IssueSeverity = ValidationError['severity'];

/**
 * Severity → visual marker for issue rows and gutter indicators (3.5).
 *
 * Info uses the UI's existing grey — the same family as the default save
 * button (`--color-bg-tertiary` background, `--color-text-secondary` text).
 * Info is deliberately lower-emphasis than error/warning: it is legal,
 * order-dependent context (e.g. "this section is also defined in B.cfg —
 * the later include wins"), not an alarm.
 *
 * Info never degrades node/file STATUS (save button, validation status stay
 * clean — backend `has_warnings` is false for info-only files), but it still
 * gets a muted grey dot on graph nodes so findings stay visible when a card
 * is selected (Q1). The per-line gutter gets the same small muted dot.
 */
export interface IssueMarkerSpec {
  marker: string;
  color: string;
  dotClass: string | null;
  gutterDotClass: string | null;
  title: string;
}

export const ISSUE_MARKER: Record<IssueSeverity, IssueMarkerSpec> = {
  error: {
    marker: '●',
    color: 'var(--color-danger-text)',
    dotClass: 'w-2 h-2 rounded-full bg-[var(--color-danger-text)]',
    gutterDotClass: 'w-2 h-2 rounded-full bg-[var(--color-danger-text)]',
    title: 'Validation error',
  },
  warning: {
    // ⚠ — the triangle-with-exclamation warning sign every other KWC surface
    // already uses (Settings panel, chat edit rows, approval cards, changeset
    // badges). The bare ▲ read as a generic arrow in the text-view gutter
    // (Cliff, 2026-10-14).
    marker: '⚠',
    color: 'var(--color-warning-mark)',
    dotClass: 'w-2 h-2 rounded-full bg-[var(--color-warning-mark)]',
    gutterDotClass: 'w-2 h-2 rounded-full bg-[var(--color-warning-mark)]',
    title: 'Validation warning',
  },
  info: {
    // ⓘ — the same "circle with an i" glyph the flash-menu info tooltip uses
    // (FirmwareDialog HelpPopover), not a plain dot. Rendered in the UI grey;
    // a muted small dot is still used in the line-number gutter where a full
    // glyph would be too wide.
    marker: 'ⓘ',
    color: 'var(--color-text-secondary)',
    dotClass: 'w-1.5 h-1.5 rounded-full bg-[var(--color-text-secondary)] opacity-70',
    gutterDotClass: 'w-1.5 h-1.5 rounded-full bg-[var(--color-text-secondary)] opacity-70',
    title: 'Info — legal, order-dependent; no action required',
  },
};

export function issueSeverityOf(severity: string): IssueSeverity {
  return severity === 'error' || severity === 'warning' ? severity : 'info';
}
