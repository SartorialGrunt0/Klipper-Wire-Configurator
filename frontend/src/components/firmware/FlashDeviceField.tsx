/**
 * FlashDeviceField — lifted from FirmwareDialog (guided wizard
 * extraction): free-text device input with a detected-candidate
 * dropdown (mode chips included). `formatValue` lets callers display a
 * friendlier label (the wizard shows `alias — device`) while the FIELD
 * value stays the raw device string.
 */
import { useEffect, useRef, useState } from 'react';
import type { NativeFlashDeviceCandidate } from '../../services/api';
import { flashModeChip } from '../../utils/flashPanel';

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
  const fieldRef = useRef<HTMLDivElement | null>(null);

  useEffect(() => {
    if (!open) {
      return undefined;
    }

    const handlePointerDown = (event: PointerEvent) => {
      const target = event.target;
      if (target instanceof Node && fieldRef.current?.contains(target)) {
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
      {open && candidates.length > 0 && (
        <div className="absolute right-0 top-[calc(100%+0.5rem)] z-30 max-h-64 w-full overflow-auto rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] shadow-xl">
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
        </div>
      )}
    </div>
  );
}
