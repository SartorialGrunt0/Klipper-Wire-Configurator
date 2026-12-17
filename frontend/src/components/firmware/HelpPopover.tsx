/**
 * HelpPopover — lifted verbatim from FirmwareDialog (guided wizard
 * extraction). Circular "i" trigger, portal-rendered popover with
 * viewport-aware flip, lazy full-text fetch for truncated help, and a
 * one-shot fetch guard (the fetch must never cancel itself — see the
 * original comment preserved below).
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

const HELP_POPOVER_WIDTH = 288;
const HELP_POPOVER_MARGIN = 12;
const HELP_POPOVER_OFFSET = 8;

interface HelpPopoverPosition {
  top: number;
  left: number;
}

export default function HelpPopover({
  text,
  lazyFetch,
}: {
  text: string;
  lazyFetch?: () => Promise<string>;
}) {
  const [open, setOpen] = useState(false);
  const [position, setPosition] = useState<HelpPopoverPosition | null>(null);
  const [fullText, setFullText] = useState<string | null>(null);
  const [loadingHelp, setLoadingHelp] = useState(false);
  const triggerRef = useRef<HTMLButtonElement | null>(null);
  const popoverRef = useRef<HTMLDivElement | null>(null);

  // When the payload help was truncated ("…"), fetch the full text lazily the
  // first time the popover opens. Falls back to the truncated text on error.
  // One-shot via startedRef: setLoadingHelp(true) below changes a value that
  // used to be in this effect's deps, which re-ran the effect and fired the
  // previous cleanup (cancelled=true) mid-flight — every handler of the
  // in-flight fetch then no-op'd and loadingHelp never flipped back: an
  // indefinitely spinning (i). The fetch must never cancel itself.
  const startedRef = useRef(false);
  useEffect(() => {
    if (!open || !lazyFetch || !text.endsWith('…') || startedRef.current) {
      return;
    }
    startedRef.current = true;
    setLoadingHelp(true);
    lazyFetch()
      .then((fetched) => {
        setFullText(fetched || text);
      })
      .catch(() => { /* keep the truncated text */ })
      .finally(() => {
        setLoadingHelp(false);
      });
  }, [open, lazyFetch, text]);

  function updatePosition() {
    const trigger = triggerRef.current;
    if (!open || !trigger) {
      return;
    }

    const rect = trigger.getBoundingClientRect();
    const viewportWidth = window.innerWidth;
    const viewportHeight = window.innerHeight;
    const popoverWidth = Math.min(
      popoverRef.current?.offsetWidth || HELP_POPOVER_WIDTH,
      viewportWidth - (HELP_POPOVER_MARGIN * 2),
    );
    const popoverHeight = popoverRef.current?.offsetHeight || 120;
    const left = Math.max(
      HELP_POPOVER_MARGIN,
      Math.min(rect.right - popoverWidth, viewportWidth - popoverWidth - HELP_POPOVER_MARGIN),
    );
    const fitsBelow = rect.bottom + HELP_POPOVER_OFFSET + popoverHeight <= viewportHeight - HELP_POPOVER_MARGIN;
    const top = fitsBelow
      ? rect.bottom + HELP_POPOVER_OFFSET
      : Math.max(HELP_POPOVER_MARGIN, rect.top - popoverHeight - HELP_POPOVER_OFFSET);

    setPosition({ top, left });
  }

  useLayoutEffect(() => {
    if (!open) {
      setPosition(null);
      return;
    }
    updatePosition();
  }, [open, fullText, loadingHelp]);

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (!(target instanceof Node)) {
        setOpen(false);
        return;
      }
      if (triggerRef.current?.contains(target) || popoverRef.current?.contains(target)) {
        return;
      }
      setOpen(false);
    };

    const handleKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        setOpen(false);
      }
    };

    document.addEventListener('pointerdown', handlePointerDown);
    document.addEventListener('keydown', handleKeyDown);
    document.addEventListener('scroll', updatePosition, true);
    window.addEventListener('resize', updatePosition);

    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
      document.removeEventListener('scroll', updatePosition, true);
      window.removeEventListener('resize', updatePosition);
    };
  }, [open]);

  if (!text) {
    return null;
  }

  return (
    <div className="shrink-0">
      <button
        ref={triggerRef}
        type="button"
        onClick={() => setOpen((value) => !value)}
        className="flex h-5 w-5 items-center justify-center rounded-full border border-[var(--color-bg-tertiary)] text-[10px] font-semibold text-[var(--color-text-secondary)] hover:border-[var(--color-accent)] hover:text-[var(--color-text-primary)] transition-colors"
        aria-label="Show option help"
        aria-expanded={open}
      >
        i
      </button>
      {open && createPortal(
        // kl-menu carries the global viewport floor (index.css): ceiling +
        // internal scroll. updatePosition reads the RENDERED offsetHeight, so
        // the ceiling also makes the above/below flip decision correct.
        <div
          ref={popoverRef}
          className="kl-menu fixed rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] p-3 shadow-2xl"
          style={{
            top: position?.top ?? 0,
            left: position?.left ?? HELP_POPOVER_MARGIN,
            width: `min(18rem, calc(100vw - ${HELP_POPOVER_MARGIN * 2}px))`,
            visibility: position ? 'visible' : 'hidden',
            zIndex: 80,
          }}
        >
          <p className="text-xs leading-5 whitespace-pre-wrap text-[var(--color-text-secondary)]">
            {loadingHelp && fullText === null ? 'Loading help…' : (fullText ?? text)}
          </p>
        </div>,
        document.body,
      )}
    </div>
  );
}
