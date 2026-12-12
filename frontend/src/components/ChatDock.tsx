/**
 * The text view's right-hand chat column.
 *
 * This component owns the *shell* only — the column geometry and the host
 * element. The panel's content is the app's single `ChatDialog` instance,
 * portalled in from `Toolbar` (see the `variant` prop there): mounting a second
 * dialog here would mean two drafts, two approval cards and an "which instance
 * owns the in-flight request?" bug on the first fold.
 *
 * Folded away it renders NOTHING — a rail would still be 40px of horizontal
 * space doing nothing. The toggle is the editor toolbar's chat bubble, which
 * sits where this panel's own header control does when the panel is open
 * (Cliff, 2026-10-04). The same icon states the panel's visibility: accent blue
 * when the dock is out, grey when it is folded.
 */
import { useEffect, useRef } from 'react';
import { useDialogMotion } from '../hooks/useDialogMotion';
import { shouldPublishDockHost } from '../utils/dialogMotion';
import { MOTION } from '../utils/motion';

export interface ChatDockProps {
  /** Rail (true) or expanded column (false). */
  collapsed: boolean;
  /** Whether an AI provider is configured. Unconfigured → no column at all. */
  configured: boolean;
  /** Publishes the host element the chat shell portals into. */
  onRegisterHost: (host: HTMLElement | null) => void;
}

function ChatDock({ collapsed, configured, onRegisterHost }: ChatDockProps) {
  const hostRef = useRef<HTMLDivElement | null>(null);
  const showPanel = !collapsed && configured;
  // Fold animation: the column node survives the closing window so the
  // width visibly collapses, but host registration stays keyed on
  // showPanel — the portal detaches at the START of the fold, exactly
  // like today's snap (a stale-host law, not motion's to bend).
  const motion = useDialogMotion(showPanel, { enterMs: MOTION.panelMs, exitMs: MOTION.panelExitMs });

  // Publish the host element the chat shell portals into, and un-publish it
  // the moment the column goes away (folding, view switch, unmount). A stale
  // host would render the panel into a detached node — an invisible chat that
  // still owns the in-flight request.
  //
  // Two laws, one effect. Fold START stays keyed on `showPanel`: folding
  // nulls the host immediately, even though the shell node survives the
  // closing window (stale-host law — the portal detaches at fold start).
  // And registration must follow the NODE: `useDialogMotion` reacts to the
  // open flag inside an effect, so on re-open after the closing window
  // fully elapsed, `showPanel` flips true one COMMIT before this node is
  // mounted. An effect keyed only on `showPanel` would then read a null
  // ref, never re-run, and leave `dockHost` null forever — the dock renders
  // as a blank empty column until something remounts it (2026-12-11).
  // Including `motion.mounted` makes the effect re-run on the very commit
  // that attaches the real node. The law itself is the pure predicate
  // shouldPublishDockHost (utils/dialogMotion.ts), pinned by its test table.
  useEffect(() => {
    onRegisterHost(shouldPublishDockHost(showPanel, motion.mounted) ? hostRef.current : null);
    return () => onRegisterHost(null);
  }, [onRegisterHost, showPanel, motion.mounted]);

  if (!motion.mounted) return null;
  const shrinking = motion.phase === 'entering' || motion.phase === 'closing';

  return (
    <div
      ref={hostRef}
      className="kl-dock flex w-[360px] shrink-0 flex-col border-l border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)] xl:w-[420px]"
      data-phase={motion.phase}
      inert={motion.phase === 'closing'}
      style={{ ...motion.vars, width: shrinking ? 0 : undefined }}
    />
  );
}

export default ChatDock;
