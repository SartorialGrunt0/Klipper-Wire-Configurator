/**
 * FlashDeviceField — lifted from FirmwareDialog (guided wizard
 * extraction): free-text device input with a detected-candidate
 * dropdown (mode chips included). `formatValue` lets callers display a
 * friendlier label (the wizard shows `alias — device`) while the FIELD
 * value stays the raw device string.
 *
 * The candidate list is PORTALED to document.body with measured fixed
 * coordinates: inside the wizard the field lives in a short
 * `overflow-y-auto` step region, and an absolutely positioned dropdown
 * there is clipped by that ancestor (probe-proven: 155px of options,
 * 8px visible). A fixed popup contributes no page scroll, so the
 * position clamp — HelpPopover's idiom, margin 8 — is load-bearing.
 */
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import type { NativeFlashDeviceCandidate } from '../../services/api';
import { flashModeChip } from '../../utils/flashPanel';

const DROPDOWN_GAP = 8;
const VIEWPORT_MARGIN = 8;
const DROPDOWN_MAX_HEIGHT = 256;
const MIN_VISIBLE_HEIGHT = 96;

export default function FlashDeviceField({
  value,
  onChange,
  placeholder,
  candidates,
  formatValue,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
  candidates: NativeFlashDeviceCandidate[];
  formatValue?: (value: string) => string;
}) {
  const [open, setOpen] = useState(false);
  const [placement, setPlacement] = useState<{ left: number; top: number; width: number; maxHeight: number } | null>(null);
  const fieldRef = useRef<HTMLDivElement | null>(null);
  const dropdownRef = useRef<HTMLDivElement | null>(null);

  // No dep array (clamp law): every commit re-measures, because the
  // list content — and with it the dropdown height — settles after the
  // first paint, and offsetHeight is transform-independent.
  useLayoutEffect(() => {
    if (!open) {
      return;
    }
    const field = fieldRef.current;
    if (!field) {
      return;
    }
    const rect = field.getBoundingClientRect();
    const spaceBelow = window.innerHeight - rect.bottom - DROPDOWN_GAP - VIEWPORT_MARGIN;
    const spaceAbove = rect.top - DROPDOWN_GAP - VIEWPORT_MARGIN;
    const below = spaceBelow >= MIN_VISIBLE_HEIGHT || spaceBelow >= spaceAbove;
    const maxHeight = Math.max(40, Math.min(DROPDOWN_MAX_HEIGHT, below ? spaceBelow : spaceAbove));
    const width = Math.min(rect.width, window.innerWidth - 2 * VIEWPORT_MARGIN);
    const left = Math.min(Math.max(rect.left, VIEWPORT_MARGIN), window.innerWidth - width - VIEWPORT_MARGIN);
    const top = below ? rect.bottom + DROPDOWN_GAP : rect.top - DROPDOWN_GAP - maxHeight;
    setPlacement((current) =>
      current && current.left === left && current.top === top && current.width === width && current.maxHeight === maxHeight
        ? current
        : { left, top, width, maxHeight },
    );
  });

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && (fieldRef.current?.contains(target) || dropdownRef.current?.contains(target))) {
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
    return () => {
      document.removeEventListener('pointerdown', handlePointerDown);
      document.removeEventListener('keydown', handleKeyDown);
    };
  }, [open]);

  return (
    <div ref={fieldRef} className="relative">
      <input
        type="text"
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        className="w-full rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-2 pr-12 text-xs font-mono text-[var(--color-text-primary)]"
      />
      <button
        type="button"
        onClick={() => {
          if (candidates.length > 0) {
            setOpen((current) => !current);
          }
        }}
        disabled={candidates.length === 0}
        title={candidates.length > 0 ? 'Select a detected flash device' : 'No detected flash devices are available yet'}
        className="absolute inset-y-[1px] right-[1px] flex w-10 items-center justify-center rounded-r-md border-l border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)] disabled:cursor-not-allowed disabled:opacity-45 disabled:hover:text-[var(--color-text-secondary)]"
        aria-label="Select detected flash device"
        aria-expanded={open}
      >
        <svg
          width="14"
          height="14"
          viewBox="0 0 16 16"
          fill="none"
          className={`transition-transform ${open ? 'rotate-180' : ''}`}
        >
          <path d="M4 6l4 4 4-4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
        </svg>
      </button>
      {open && candidates.length > 0 && placement && createPortal(
        <div
          ref={dropdownRef}
          style={{ left: placement.left, top: placement.top, width: placement.width, maxHeight: placement.maxHeight }}
          className="fixed z-[70] overflow-auto rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] shadow-xl"
        >
          {candidates.map((candidate) => (
            <button
              key={`${candidate.value}:${candidate.label}`}
              type="button"
              onClick={() => {
                onChange(candidate.value);
                setOpen(false);
              }}
              className={`block w-full px-3 py-2 text-left transition-colors hover:bg-[var(--color-bg-primary)] ${value === candidate.value ? 'bg-[var(--color-bg-primary)]/70' : ''}`}
            >
              <div className="flex items-start justify-between gap-2">
                <div className="min-w-0">
                  <p className="truncate text-xs font-mono text-[var(--color-text-primary)]">
                    {formatValue ? formatValue(candidate.value) : candidate.value}
                  </p>
                  {candidate.label !== candidate.value && (
                    <p className="mt-1 text-[10px] text-[var(--color-text-secondary)]">{candidate.label}</p>
                  )}
                </div>
                {(() => {
                  const chip = flashModeChip(candidate);
                  return chip ? (
                    <span
                      className={`shrink-0 rounded-full border border-[var(--color-bg-tertiary)] px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.12em] ${chip.tone}`}
                    >
                      {chip.label}
                    </span>
                  ) : null;
                })()}
              </div>
            </button>
          ))}
        </div>,
        document.body,
      )}
    </div>
  );
}
