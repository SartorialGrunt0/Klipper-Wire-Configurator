/**
 * Approval-card + mid-loop progress polling extracted verbatim from
 * ChatDialog (LF-F7, move-only): the 1s approval poll (with the stale-run
 * epoch guard and the text-view pending-diff mirror), the 1.5s progress poll
 * (live staging + change-set seeding, same epoch guard) and the countdown
 * tick. Effect order and dependency arrays are unchanged; state and refs
 * stay in the dialog and are passed in.
 */
import { useEffect } from 'react';
import type { Dispatch, RefObject, SetStateAction } from 'react';
import * as api from '../services/api';
import type { ApprovalCard } from '../services/api';
import { useAiStore } from '../stores/aiStore';
import { useChangeSetStore } from '../stores/changeSetStore';
import { usePendingEditStore } from '../stores/pendingEditStore';
import { applyStagedEdits } from '../services/changeSetReview';
import { framesFromChangeSet } from '../services/reviewEngine';
import { foldApprovalCountdown, type ApprovalCountdownAnchor } from '../utils/approvalDiff';
import { EMPTY_PROGRESS, applyProgressSnapshot, type ProgressDisplay } from '../utils/chatProgress';

interface UseChatPollingParams {
  approvalBusy: boolean;
  approvalCard: ApprovalCard | null;
  approvalCardRef: RefObject<ApprovalCard | null>;
  appliedStagedRef: RefObject<string>;
  loading: boolean;
  openRef: RefObject<boolean>;
  runEpochRef: RefObject<number>;
  setApprovalAnchor: Dispatch<SetStateAction<ApprovalCountdownAnchor | null>>;
  setApprovalBusy: Dispatch<SetStateAction<boolean>>;
  setApprovalCard: Dispatch<SetStateAction<ApprovalCard | null>>;
  setApprovalInvalidation: Dispatch<SetStateAction<string | null>>;
  setApprovalNow: Dispatch<SetStateAction<number>>;
  setProgress: Dispatch<SetStateAction<ProgressDisplay>>;
  stopRequestId: string | null;
}

export function useChatPolling({
  approvalBusy,
  approvalCard,
  approvalCardRef,
  appliedStagedRef,
  loading,
  openRef,
  runEpochRef,
  setApprovalAnchor,
  setApprovalBusy,
  setApprovalCard,
  setApprovalInvalidation,
  setApprovalNow,
  setProgress,
  stopRequestId,
}: UseChatPollingParams) {
  // ── Approval card polling (Phase 2) ────────────────────────────
  // While a chat request is loading AND no decision is in flight, poll
  // for a suspended approval. Appears when the backend loop suspends on
  // a validated write; disappears once resolved (approved/declined/
  // timeout/stop — the next poll returns pending:false).
  useEffect(() => {
    if (!loading || !stopRequestId) return undefined;
    let cancelled = false;
    const tick = async () => {
      const poll = await api.pollChatApproval(stopRequestId);
      if (cancelled) return;
      if (poll.pending) {
        const existing = approvalCardRef.current;
        if (!existing || existing.approvalId !== poll.approvalId) {
          approvalCardRef.current = poll;
          setApprovalCard(poll);
          setApprovalNow(Date.now());
          setApprovalInvalidation(null);
          // Mirror the card into the text view's pending-diff pane. Keyed on
          // this same "new approvalId" moment so the pane and the card can
          // never disagree about which change is waiting. Stale-run guard
          // (round-2 N5): a discarded run cannot re-install its card.
          if (useChangeSetStore.getState().epoch === runEpochRef.current) {
            usePendingEditStore.getState().setPending(poll);
          }
          // A NEW card is a fresh decision: busy is per-card, never
          // inherited. Without this, approving op 1 strands approvalBusy
          // (the ok path clears the card, not the flag) and op 2's card
          // renders with disabled buttons until timeout.
          setApprovalBusy(false);
          // Background signal: an edit decision is waiting. Same green
          // as a finished reply — the point is pulling the user back to
          // the dialog. 'awaiting' (not 'success') keeps the distinct
          // tooltip; the request's own completion/error later overwrites
          // it through the normal submitMessage path.
          if (!openRef.current) {
            useAiStore.getState().setChatStatus('awaiting');
          }
        } else {
          // Same card: refresh remaining-time + advisories only when
          // unchanged fields don't matter; keep decision-in-flight view.
          setApprovalCard((prev) => (prev && prev.approvalId === poll.approvalId && !approvalBusy
            ? { ...poll }
            : prev));
        }
        // Every accepted payload carries the backend's CURRENT remainder, so
        // it re-anchors the countdown at its own arrival time (a stale anchor
        // ticks the window down twice as fast — foldApprovalCountdown).
        setApprovalAnchor((prev) => foldApprovalCountdown(
          prev,
          { approvalId: poll.approvalId, timeoutSeconds: poll.timeoutSeconds },
          Date.now(),
          approvalBusy,
        ));
      } else if (approvalCardRef.current && !approvalBusy) {
        // Card resolved/closed server-side (e.g. timeout auto-decline):
        // drop it. A decision POST in flight keeps it visible until the
        // main request completes and loading clears.
        const resolvedId = approvalCardRef.current.approvalId;
        approvalCardRef.current = null;
        setApprovalCard(null);
        setApprovalAnchor(null);
        // The pane mirrors the card slot, so it drops with it — keyed on the
        // card we are dropping so a late poll cannot clear a NEWER one.
        usePendingEditStore.getState().clearPending(resolvedId);
        // The decision is no longer actionable — a lingering green
        // 'awaiting' would keep hailing the user for nothing. Return to
        // grey (only if WE raised the flag; never clobber an 'error').
        // If the resumed request later completes with a final reply, the
        // normal success path re-flags green.
        if (!openRef.current && useAiStore.getState().chatStatus === 'awaiting') {
          useAiStore.getState().setChatStatus('idle');
        }
      }
    };
    void tick();
    const interval = window.setInterval(() => { void tick(); }, 1000);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [loading, stopRequestId, approvalBusy]);
  
  // ── Mid-loop progress polling (Phase 6.5.4) ──────────────────────
  // Same rail pattern as the approval poll, ~1.5s cadence (progress is
  // less time-critical than a decision countdown). Accumulates deduped
  // across polls; cleared when no request is in flight so a new send
  // never inherits the previous run's steps.
  useEffect(() => {
    if (!loading || !stopRequestId) {
      setProgress(EMPTY_PROGRESS);
      return undefined;
    }
    let cancelled = false;
    const tick = async () => {
      const poll = await api.pollChatProgress(stopRequestId);
      if (cancelled || !poll.pending) return;
      setProgress((prev) => applyProgressSnapshot(prev, {
        turn: poll.turn ?? 0,
        narration: poll.narration ?? '',
        toolNames: poll.toolNames ?? [],
        elapsedMs: poll.elapsedMs ?? 0,
      }));
      // ── Live staging (post-hoc review) ──
      // The edit lands in the editor as the model makes it, and the rows in
      // the transcript are the live view of the same accumulating set. The
      // payload is per-file NET text, so applying it repeatedly is a no-op;
      // the signature check keeps the ~1.5s poll from re-parsing every tick.
      if (poll.stagedEdits && poll.stagedEdits.length > 0) {
        const signature = JSON.stringify(poll.stagedEdits);
        // Same stale-run guard as the change-set writes below (B-4): after
        // an explicit discard the buffer was reset — do not restage into it.
        if (signature !== appliedStagedRef.current
            && useChangeSetStore.getState().epoch === runEpochRef.current) {
          appliedStagedRef.current = signature;
          void applyStagedEdits(poll.stagedEdits);
        }
      }
      if (poll.changeSet) {
        // Stale-run guard (B-4): an explicit discardReview() bumped the
        // epoch after this run started — the review was thrown away on
        // purpose, so this tick's write must not resurrect it.
        if (useChangeSetStore.getState().epoch !== runEpochRef.current) return;
        useChangeSetStore.getState().setFromStream(stopRequestId, poll.changeSet);
        useChangeSetStore.getState().seedFrames(framesFromChangeSet(poll.changeSet));
      }
    };
    void tick();
    const interval = window.setInterval(() => { void tick(); }, 1500);
    return () => {
      cancelled = true;
      window.clearInterval(interval);
    };
  }, [loading, stopRequestId]);
  
  // Countdown tick while a card is visible (display only; the backend
  // timer auto-declines authoritatively).
  useEffect(() => {
    if (!approvalCard) return undefined;
    const interval = window.setInterval(() => setApprovalNow(Date.now()), 1000);
    return () => window.clearInterval(interval);
  }, [approvalCard]);
}
