/**
 * StepTarget — Klipper / Katapult as two cards with the existing mode
 * chips. Katapult absent on the host → the whole step is auto-skipped
 * (roadmap dim check, "skipped: Klipper only"); this view only renders
 * when it IS reachable.
 */
import type { FlashTargetKey } from '../../services/api';
import { flashModeChip } from '../../utils/flashPanel';
import type { WizardPanelState } from '../../stores/wizardStore';

const CARDS: Array<{ target: FlashTargetKey; label: string; blurb: string }> = [
  { target: 'klipper', label: 'Klipper', blurb: 'The motion firmware itself.' },
  { target: 'katapult', label: 'Katapult', blurb: 'The CAN/serial bootloader on the board.' },
];

export default function StepTarget({
  target,
  panels,
  onSelect,
}: {
  target: FlashTargetKey;
  panels: Record<FlashTargetKey, WizardPanelState>;
  onSelect: (target: FlashTargetKey) => void;
}) {
  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">What are we flashing?</h3>
        <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
          Firmware for the board&apos;s application (Klipper) or its bootloader (Katapult).
        </p>
      </div>
      <div className="grid gap-3 md:grid-cols-2">
        {CARDS.map((card) => {
          const panel = panels[card.target];
          const state = panel.flashState;
          const available = Boolean(state?.available);
          const selected = target === card.target;
          const chip = flashModeChip({ mode: card.target === 'katapult' ? 'bootloader' : 'app' });
          return (
            <button
              key={card.target}
              type="button"
              onClick={() => available && onSelect(card.target)}
              disabled={!available}
              className={`rounded-xl border p-4 text-left transition-colors ${
                selected
                  ? 'border-[var(--color-accent)] bg-[var(--color-accent)]/5'
                  : 'border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)]/50'
              } ${!available ? 'cursor-not-allowed opacity-60' : ''}`}
            >
              <div className="flex items-center justify-between gap-2">
                <p className="text-sm font-semibold text-[var(--color-text-primary)]">{card.label}</p>
                <span className="flex items-center gap-2">
                  {chip && (
                    <span className={`rounded-full border border-[var(--color-bg-tertiary)] px-2 py-0.5 text-[10px] font-semibold uppercase tracking-[0.12em] ${chip.tone}`}>
                      {chip.label}
                    </span>
                  )}
                  {available ? null : (
                    <span className="rounded-full border border-[var(--color-bg-tertiary)] px-2 py-0.5 text-[10px] text-[var(--color-text-secondary)]">
                      not installed
                    </span>
                  )}
                </span>
              </div>
              <p className="mt-1 text-xs text-[var(--color-text-secondary)]">{card.blurb}</p>
              {available && state && (
                <p className="mt-2 text-[11px] font-mono text-[var(--color-text-secondary)]">{state.checkout_path || 'checkout auto-detected'}</p>
              )}
              {!available && state && (
                <p className="mt-2 text-[11px] text-[var(--color-text-secondary)]">{state.error || 'Not detected on this SBC.'}</p>
              )}
            </button>
          );
        })}
      </div>
    </div>
  );
}
