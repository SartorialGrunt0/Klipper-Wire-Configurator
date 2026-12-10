import { useEffect, useRef, type CSSProperties, type KeyboardEvent, type MouseEvent, type ReactNode } from 'react';
import { isTabbable, nextTrapIndex, probeElement } from '../utils/focusTrap';
import type { DialogMotion } from '../hooks/useDialogMotion';

/**
 * Shared modal wrapper: backdrop + panel with role="dialog", aria-modal,
 * initial focus into the dialog, Tab focus trap, and focus restore on close.
 *
 * Behaviour-preserving by construction: the backdrop's layout/opacity/z-classes
 * and click-to-close are per-instance props, so migrating an overlay does not
 * change how it looks or when it closes. Escape-to-close stays exactly where
 * it was (per-dialog); this component deliberately does NOT add it.
 *
 * The trap listens on the overlay (events bubble from anything focused inside
 * the panel). Focus that was never inside (e.g. user clicked the page behind
 * a stale overlay) is pulled to the first control on the next Tab.
 */

/** Elements the trap walks; tabbability is then filtered via isTabbable.
 *  [contenteditable="true"] covers rich inputs (the chat composer) that lack
 *  an interactive tag or tabindex but still receive sequential focus. */
export const FOCUSABLE_SELECTOR =
  'a[href],button,input,select,textarea,audio[controls],video[controls],[tabindex],[contenteditable="true"]';

export interface ModalProps {
  children: ReactNode;
  /** Backdrop click handler; omit to disable click-outside dismissal.
   *  Receives the backdrop mouse event so handlers can do target checks. */
  onClose?: (e: MouseEvent<HTMLDivElement>) => void;
  /** id of the dialog's title element (preferred) ... */
  labelledBy?: string;
  /** ... or a direct accessible name when there is no visible title element. */
  label?: string;
  backdropClassName?: string;
  panelClassName?: string;
  /** Inline styles for the panel (dynamic widths/height caps that cannot be
   *  class strings, e.g. width switching on a side-panel toggle). */
  panelStyle?: CSSProperties;
  /** Set false when the dialog manages its own initial focus entirely. */
  claimFocus?: boolean;
  /** Enter/exit motion from the parent's useDialogMotion. Absent = today's
   *  snap-in/snap-out (every unwired call site keeps working unchanged). */
  motion?: DialogMotion;
}

const DEFAULT_BACKDROP = 'fixed inset-0 z-50 flex items-center justify-center bg-black/50';

export default function Modal({
  children,
  onClose,
  labelledBy,
  label,
  backdropClassName = DEFAULT_BACKDROP,
  panelClassName = '',
  panelStyle,
  claimFocus = true,
  motion,
}: ModalProps) {
  const panelRef = useRef<HTMLDivElement>(null);
  const restoreRef = useRef<HTMLElement | null>(null);
  const phase = motion?.phase ?? 'open';

  useEffect(() => {
    restoreRef.current =
      document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const panel = panelRef.current;
    if (panel && claimFocus && !panel.contains(document.activeElement)) {
      // Claim focus unless the dialog already took it (an autoFocus input is
      // focused at commit time, before this passive effect). Otherwise pull
      // focus in from the trigger so screen readers announce the dialog and
      // the Tab trap is actually engaged on the click-open path. Pick the
      // first truly tabbable control (skips display:none file inputs etc.).
      let target: HTMLElement | null = null;
      for (const el of panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR)) {
        if (isTabbable(probeElement(el))) {
          target = el;
          break;
        }
      }
      (target ?? panel).focus({ preventScroll: true });
    }
    // Registered regardless of claimFocus so restore still works when the
    // dialog manages its own initial focus.
    return () => {
      const prev = restoreRef.current;
      if (prev && document.contains(prev)) prev.focus({ preventScroll: true });
    };
  }, [claimFocus]);

  // Focus returns to the trigger at the START of the exit, not at unmount:
  // the dying panel is inert for its ~110ms window, so a Tab or an
  // AT pass during the fade must already be talking to the real page,
  // not a corpse. The unmount cleanup below stays for the non-animated
  // paths (restoreRef cleared here, so no double-restore).
  useEffect(() => {
    if (phase !== 'closing') return;
    const prev = restoreRef.current;
    if (prev && document.contains(prev)) prev.focus({ preventScroll: true });
    restoreRef.current = null;
  }, [phase]);

  const handleKeyDown = (e: KeyboardEvent<HTMLDivElement>) => {
    if (e.key !== 'Tab') return;
    // A control inside the dialog already handled this Tab (e.g. the chat
    // composer's accept-mention). Respect it; don't also move focus.
    if (e.defaultPrevented) return;
    const panel = panelRef.current;
    if (!panel) return;
    // Nested dialog on top of this one? Its own trap owns the Tab event.
    if ((e.target as HTMLElement).closest('[aria-modal="true"]') !== panel) return;
    const els = Array.from(panel.querySelectorAll<HTMLElement>(FOCUSABLE_SELECTOR));
    const flags = els.map((el) => isTabbable(probeElement(el)));
    const active = els.indexOf(document.activeElement as HTMLElement);
    const next = nextTrapIndex(flags, active, e.shiftKey);
    e.preventDefault();
    if (next !== null) els[next].focus();
  };

  return (
    <div
      className={`kl-overlay ${backdropClassName}`}
      style={motion?.vars}
      data-phase={phase}
      inert={phase === 'closing'}
      onClick={onClose}
      onKeyDown={handleKeyDown}
    >
      <div
        ref={panelRef}
        role="dialog"
        aria-modal="true"
        aria-labelledby={labelledBy}
        aria-label={label}
        tabIndex={-1}
        className={`kl-dialog ${panelClassName}`}
        data-phase={phase}
        style={panelStyle}
        onClick={(e) => e.stopPropagation()}
      >
        {children}
      </div>
    </div>
  );
}
