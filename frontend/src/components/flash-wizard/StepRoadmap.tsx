/**
 * StepRoadmap — 5 bubbles (Device · Target · Params · Summary ·
 * Progress), ALWAYS all five (D5: auto-skipped steps render as dim
 * checks, never hidden). Tokens only (theme law). Backward clicks jump
 * to visited steps; forward movement is the Next button's job.
 * The Progress bubble mirrors the job outcome while CURRENT: a failed
 * job turns it red, a succeeded one flips the number to a green check
 * (symmetric "only when current" law — a past job never lights it from
 * a later step).
 */
import type { WizardStep } from '../../utils/flashWizard';

export type RoadmapState = 'todo' | 'current' | 'done' | 'skipped' | 'failed';

export function roadmapStates(
  steps: WizardStep[],
  current: number,
  failed: boolean,
  succeeded = false,
): RoadmapState[] {
  return steps.map((step, index) => {
    if (step.skipped) {
      // A skipped step the user is somehow ON stays 'current' (the
      // auto-advance renders before any interaction, but a re-entry
      // must not look like a hole).
      return index === current ? 'current' : 'skipped';
    }
    if (index === current) {
      if (step.id === 'progress' && failed) {
        return 'failed';
      }
      if (step.id === 'progress' && succeeded) {
        return 'done';
      }
      return 'current';
    }
    if (index < current) {
      // A failed job leaves the Progress bubble red only when current;
      // earlier steps stay done.
      return 'done';
    }
    return 'todo';
  });
}

export default function StepRoadmap({
  steps,
  current,
  failed,
  succeeded = false,
  maxVisited,
  onJump,
}: {
  steps: WizardStep[];
  current: number;
  failed: boolean;
  succeeded?: boolean;
  maxVisited: number;
  onJump: (index: number) => void;
}) {
  const states = roadmapStates(steps, current, failed, succeeded);
  return (
    <ol className="flex items-center gap-1" aria-label="Flash wizard progress">
      {steps.map((step, index) => {
        const state = states[index];
        const reachable = index <= maxVisited && index <= current && index !== current;
        return (
          <li key={step.id} className="flex items-center gap-1">
            {index > 0 && (
              <span
                aria-hidden
                className={`h-px w-6 ${state === 'todo' ? 'bg-[var(--color-bg-tertiary)]' : 'bg-[var(--color-accent)]/50'}`}
              />
            )}
            <button
              type="button"
              onClick={() => reachable && onJump(index)}
              disabled={!reachable}
              aria-current={state === 'current' ? 'step' : undefined}
              title={step.skipped && step.auto === 'klipper' ? `${step.label} — skipped (Katapult not installed)` : step.label}
              className={`group flex items-center gap-2 rounded-full px-2 py-1 transition-colors ${reachable ? 'cursor-pointer hover:bg-[var(--color-bg-tertiary)]' : 'cursor-default'}`}
            >
              <span
                className={`flex h-6 w-6 items-center justify-center rounded-full border text-[11px] font-semibold transition-colors ${
                  state === 'current'
                    ? 'border-[var(--color-accent)] text-[var(--color-accent)] ring-2 ring-[var(--color-accent)]/30'
                    : state === 'done'
                      ? 'border-[var(--color-success-strong)] bg-[var(--color-success-strong)]/10 text-[var(--color-success-text)]'
                      : state === 'skipped'
                        ? 'border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]/60'
                        : state === 'failed'
                          ? 'border-[var(--color-danger)] bg-[var(--color-danger)]/10 text-[var(--color-danger-text)]'
                          : 'border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]'
                }`}
              >
                {state === 'done' || state === 'skipped' ? (
                  <svg width="12" height="12" viewBox="0 0 16 16" fill="none" className={state === 'skipped' ? 'opacity-50' : ''}>
                    <path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                ) : state === 'failed' ? (
                  // SVG ×, not a text glyph: same 12px box and stroke
                  // weight as the check; 9-unit span so it reads at the
                  // check's size without out-shouting it.
                  <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
                    <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                ) : (
                  index + 1
                )}
              </span>
              <span
                className={`text-xs font-medium ${
                  state === 'current'
                    ? 'text-[var(--color-text-primary)]'
                    : state === 'failed'
                      ? 'text-[var(--color-danger-text)]'
                      : state === 'skipped'
                        ? 'text-[var(--color-text-secondary)]/60'
                        : state === 'done'
                          ? 'text-[var(--color-text-secondary)]'
                          : 'text-[var(--color-text-secondary)]/70'
                }`}
              >
                {step.label}
              </span>
            </button>
          </li>
        );
      })}
    </ol>
  );
}
