import { useEffect, useState } from 'react';
import { MOTION } from '../utils/motion';

/**
 * Full-bleed overlay over the graph canvas while the page-load startup
 * (config read → graph build → layout restore) is in flight. Without it,
 * a refresh reads as a healthy app showing a BLANK canvas for 1–3 s — there
 * is no other signal that anything is happening.
 *
 * Sits in the same absolute-anchor container as the AddMenu overlay. On
 * settle it fades for 300 ms, then unmounts entirely: no transparent layer
 * ever sits over the live canvas.
 */
export function GraphLoadingOverlay({ active }: { active: boolean }) {
  const [mounted, setMounted] = useState(active);
  const [fading, setFading] = useState(!active);

  useEffect(() => {
    if (active) {
      setMounted(true);
      setFading(false);
      return;
    }
    if (!mounted) return;
    setFading(true);
    const t = setTimeout(() => {
      setMounted(false);
      setFading(false);
    }, MOTION.overlayFadeMs);
    return () => clearTimeout(t);
  }, [active, mounted]);

  if (!mounted) return null;

  return (
    <div
      aria-busy="true"
      aria-label="Loading configuration graph"
      className={`absolute inset-0 z-10 flex flex-col items-center justify-center gap-3 bg-[var(--color-bg-primary)] transition-opacity pointer-events-none ${fading ? 'opacity-0' : 'opacity-100'}`}
      style={{ transitionDuration: `${MOTION.overlayFadeMs}ms` }}
    >
      <svg
        className="animate-spin text-[var(--color-text-secondary)]"
        width="28"
        height="28"
        viewBox="0 0 16 16"
        fill="none"
      >
        <path
          d="M13.5 8A5.5 5.5 0 1 1 8 2.5a5.48 5.48 0 0 1 3.889 1.611"
          stroke="currentColor"
          strokeWidth="1.5"
          strokeLinecap="round"
        />
      </svg>
      <span className="text-xs font-medium text-[var(--color-text-secondary)]">
        Reading configuration…
      </span>
    </div>
  );
}
