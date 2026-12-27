/**
 * Message-submit pipeline extracted verbatim from ChatDialog (LF-F7,
 * move-only): the full submitMessage flow — stop handle + run-epoch capture,
 * trail branching (retry / edit / hidden sends), attached-reference pickup,
 * unsaved-draft contextFiles, the printer-memory validation-retry pipeline,
 * the staged-edit + change-set epoch guards and the stop/overflow/transient
 * arms. All state and refs stay in the dialog and are passed in; the callback
 * body and its dependency array are unchanged.
 */
import { useCallback } from 'react';
import type { Dispatch, RefObject, SetStateAction } from 'react';
import * as api from '../services/api';
import type { AiChatRole, ApprovalCard } from '../services/api';
import { useAiStore, type ChatMessage } from '../stores/aiStore';
import { useChangeSetStore } from '../stores/changeSetStore';
import { useChatReferenceStore } from '../stores/chatReferenceStore';
import { useConfigStore } from '../stores/configStore';
import { useContextPressureStore } from '../stores/contextPressureStore';
import { usePendingEditStore } from '../stores/pendingEditStore';
import { useWorkLedgerStore } from '../stores/workLedgerStore';
import { applyStagedEdits } from '../services/changeSetReview';
import { framesFromChangeSet } from '../services/reviewEngine';
import { selectUnsavedDrafts } from '../utils/chatContext';
import { buildReferenceContext } from '../utils/chatReferences';
import { buildChatRequestCredentials } from '../utils/chatRequestBase';
import { loadedSkillNames } from '../utils/chatSkillTrace';
import { buildWorkLedger, countUserTurns } from '../utils/chatWorkLedger';
import { createPrinterMemoryReplyValidator, runReplyValidationPipeline } from '../utils/replyValidation';
import { errorMessage } from '../utils/errorMessage';
import type { SeverityVisibility } from '../utils/validationVisibility';
import type { ConfigFile, ValidationResult } from '../types/config';
import type { useAssistantDraft } from './useAssistantDraft';

/**
 * Heuristic for failures worth auto-recovering from: network drops and
 * timeouts mid-flight. Deterministic API errors (validation failures,
 * bad keys) should surface as normal error banners, not auto-resends.
 */
function looksLikeTransientFailure(err: unknown): boolean {
  if (err instanceof api.ChatStoppedError) return false;
  const message = errorMessage(err, String(err));
  return /failed to fetch|networkerror|network error|timed out|timeout|econnreset|aborted/i.test(message);
}

interface UseChatSendParams {
  activeFile: string;
  approvalCardRef: RefObject<ApprovalCard | null>;
  appliedStagedRef: RefObject<string>;
  configFiles: Record<string, ConfigFile>;
  connectionLostRef: RefObject<boolean>;
  draftRequestMessage: ReturnType<typeof useAssistantDraft>['requestAssistantMessage'];
  getConfigContextLabel: (filename: string) => string;
  getConfigText: (filename: string) => Promise<string | null>;
  inputRef: RefObject<HTMLDivElement | null>;
  isDirty: boolean;
  loadedConfigFilenames: string[];
  loading: boolean;
  messages: ChatMessage[];
  openRef: RefObject<boolean>;
  originalTexts: Record<string, string>;
  runEpochRef: RefObject<number>;
  sentThisSessionRef: RefObject<boolean>;
  setApprovalBusy: Dispatch<SetStateAction<boolean>>;
  setApprovalCard: Dispatch<SetStateAction<ApprovalCard | null>>;
  setApprovalInvalidation: Dispatch<SetStateAction<string | null>>;
  setConnectionLost: Dispatch<SetStateAction<boolean>>;
  setError: Dispatch<SetStateAction<string | null>>;
  setInput: Dispatch<SetStateAction<string>>;
  setLoading: Dispatch<SetStateAction<boolean>>;
  setMessages: (messages: ChatMessage[]) => void;
  setStopRequestId: Dispatch<SetStateAction<string | null>>;
  stopControllerRef: RefObject<AbortController | null>;
  stopRequestIdRef: RefObject<string | null>;
  validation: Record<string, ValidationResult>;
  visibility: SeverityVisibility;
}

export function useChatSend({
  activeFile,
  approvalCardRef,
  appliedStagedRef,
  configFiles,
  connectionLostRef,
  draftRequestMessage,
  getConfigContextLabel,
  getConfigText,
  inputRef,
  isDirty,
  loadedConfigFilenames,
  loading,
  messages,
  openRef,
  originalTexts,
  runEpochRef,
  sentThisSessionRef,
  setApprovalBusy,
  setApprovalCard,
  setApprovalInvalidation,
  setConnectionLost,
  setError,
  setInput,
  setLoading,
  setMessages,
  setStopRequestId,
  stopControllerRef,
  stopRequestIdRef,
  validation,
  visibility,
}: UseChatSendParams) {
  const submitMessage = useCallback(
    async (messageText: string, options?: { hiddenFromUser?: boolean; retry?: boolean; editIndex?: number }) => {
      const trimmedMessage = messageText.trim();
      if (!trimmedMessage || loading) return;
  
      // Fresh stop handle for this request (covers the whole pipeline,
      // including validation retries and auto-doc re-queries).
      const stopController = new AbortController();
      const stopRequestId = (typeof crypto !== 'undefined' && 'randomUUID' in crypto)
        ? crypto.randomUUID()
        : `chat-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      stopControllerRef.current = stopController;
      stopRequestIdRef.current = stopRequestId;
      setStopRequestId(stopRequestId);
      // Generation guard (PR #36 review, B-4): if the user discards the
      // review (Revert / New Chat / Generate / Open-from-Host) while this
      // request is in flight, every later write of THIS run is stale.
      runEpochRef.current = useChangeSetStore.getState().epoch;
      // Reset the approval card state for the new request; the poll
      // effect below picks up any card this request suspends on.
      setApprovalCard(null);
      approvalCardRef.current = null;
      setApprovalInvalidation(null);
      setApprovalBusy(false);
      // The text view's pending-diff pane follows the same slot: a new
      // request starts with nothing pending. The takeover too — clearPending
      // early-returns when no CARD was pending (the live path never has one),
      // so a folded mirror ('hidden') from the last review would otherwise
      // suppress this review's auto-open (Sir, 2026-10-08: removals review in
      // the mirror by default; the fold is per-review, not permanent).
      usePendingEditStore.getState().clearPending();
      usePendingEditStore.getState().resetTakeover();
      // Post-hoc review: the change set is a RUNNING TOTAL — a new message
      // does NOT clear the edits an earlier one staged. Those stay in the
      // review summary until they are kept or undone.
      appliedStagedRef.current = '';
  
      // L-1 (third pass): a send means any trail in the store is now
      // session-authored — its decisions are live, so the no-decision
      // boundary must never be armed from it.
      sentThisSessionRef.current = true;
  
      const userMsg = { role: 'user' as const, content: trimmedMessage, hiddenFromUser: options?.hiddenFromUser === true };
      const previousMessages = options?.hiddenFromUser ? [] : messages;
      // On retry the conversation already ends with the failed user message —
      // reuse it as-is so the request includes the failed question in context
      // without duplicating it.
      // On edit the message at editIndex is replaced with the new text and the
      // conversation is truncated there, so the model regenerates from the
      // edited question with full prior context.
      let newMessages: ChatMessage[];
      if (options?.editIndex !== undefined) {
        newMessages = [...messages.slice(0, options.editIndex), userMsg];
      } else {
        newMessages = options?.retry ? messages : [...previousMessages, userMsg];
      }
      // PR #43 review F5: edit-resend TRUNCATES the trail and a hidden
      // analyze send REPLACES it — both branch the conversation lineage.
      // Kept/undone events recorded against the old lineage must stop
      // overlaying rows in the new one (a stale verdict otherwise stamps
      // a fresh re-staging of the same file+section). One epoch bump per
      // branch is the whole mechanism; the builder does the matching.
      if (options?.editIndex !== undefined || options?.hiddenFromUser === true) {
        useWorkLedgerStore.getState().bumpEpoch();
      }
      // Take the attached context for this message and empty the slots in ONE
      // step. Reading the store and clearing it separately is how the first
      // live build sent an empty list — see takeAttachedReferences. Findings
      // are resolved here because severity visibility is frontend state: a
      // tier the user has hidden must never be sent silently.
      const contextReferences = buildReferenceContext(
        useChatReferenceStore.getState().takeAttachedReferences(),
        validation,
        visibility,
        // The live buffer, not what the reference looked like when it was
        // attached: a file/section/param reference carries the text it points
        // at, and the user may have edited since.
        (file) => useConfigStore.getState().configFiles[file]?.raw_text,
      );
  
      setMessages(newMessages);
      setInput('');
      if (inputRef.current) inputRef.current.textContent = '';
      setLoading(true);
      setError(null);
      connectionLostRef.current = false;
      setConnectionLost(false);
  
      try {
        // Credentials come from the COMMITTED store, read fresh at submit
        // time — never the settings-panel mirror. The mirror only syncs in
        // the open-effect, and the AI-Analyze flow submits in the same
        // render pass that opens the dialog, where the sync's state updates
        // aren't visible yet: the request went out with mount-time defaults
        // ("AI settings not configured" on a configured provider, live
        // report 2026-09-27). Typed-but-unsaved panel edits were never
        // meant to drive a send anyway.
        const chatRequestBase = {
          ...buildChatRequestCredentials(
            useAiStore.getState().settings,
            stopRequestId,
          ),
          // Sticky skill armament (W0): once load_skill(config-editing) ran
          // anywhere in this conversation's stored tool trace, every further
          // request re-arms the gate — the backend starts with the skill
          // active and re-supplies body + write tools together (atomic
          // armament). Derived at send time, conversation-scoped, never a
          // global setting. Both this call and the retry-pipeline calls
          // spread this object, so one derivation covers all.
          loadedSkills: loadedSkillNames(newMessages),
          // Conversation work-ledger (W6): what the model staged and how
          // each section ended (kept/undone/failed) — derived fresh from
          // the stored tool trace + the decision store at send time,
          // conversation-scoped. Omitted when empty; the backend renders
          // it verbatim as the trailing ledger message and never decides
          // anything from it (review law).
          workLedger: (() => {
            const ledger = useWorkLedgerStore.getState();
            const rows = buildWorkLedger(newMessages, ledger.events, {
              epoch: ledger.epoch,
              trustFrom: ledger.decisionTrustFrom ?? undefined,
            });
            return rows.length > 0 ? rows : undefined;
          })(),
          // C1: absolute turn anchor for the ledger block (same count law
          // as turnOrdinal — see buildWorkLedger). The renderer's group
          // headers then never rewrite: byte-stable merged prefix.
          workLedgerCurrentTurn: countUserTurns(newMessages),
        };
  
        // No context-file picker (2026-10-03): a request carries the editor's
        // UNSAVED DRAFTS and nothing else. Files the user has not touched are
        // not shipped — the backend arms the edit session from its own
        // user-config mirror (`_mirror_user_config_files`), and the model
        // finds what it needs with list_user_configs / read_user_config,
        // directed by the user's message or a reference chip.
        const contextFilesPayload: Record<string, { content: string; label: string }> = {};
  
        // Unsaved-delta carry-over (live report 2026-09-25): files edited in
        // the editor but not yet saved — INCLUDING files the AI created and
        // the user approved in an EARLIER turn (approved ≠ saved) — were
        // invisible to this request's edit session. The session then kicked
        // back 'Include file not found' for a draft sitting right there in
        // the editor, while the identical manual include validated clean
        // (editor validation runs against the full store). Append every
        // store file whose current export differs from the saved baseline
        // (originalTexts), or that has no baseline at all (never saved).
        // Checked files above win; validation strictness is untouched — a
        // dangling include on a truly nonexistent file still errors.
        // isDirty gates the export sweep: a clean project has no delta.
        if (isDirty) {
          const storeTexts: Record<string, string> = {};
          for (const filename of Object.keys(configFiles)) {
            const text = await getConfigText(filename);
            if (text != null) storeTexts[filename] = text;
          }
          for (const filename of selectUnsavedDrafts(
            configFiles, originalTexts, storeTexts, new Set(Object.keys(contextFilesPayload)),
          )) {
            contextFilesPayload[filename] = {
              content: storeTexts[filename],
              label: getConfigContextLabel(filename),
            };
          }
        }
  
        // Phase-5 gate sweep (2026-09): no frontend-injected system messages
        // remain — the handholding injections (regex-targeted sections +
        // file-targeting reinforcement, VITE_KWC_HANDHOLDING) were deleted;
        // the model discovers config content and its edit target through its
        // MCP tools plus the backend SYSTEM_PROMPT edit law.
        const requestConversation: Array<{ role: AiChatRole; content: string }> = [
          ...newMessages.map((m) => ({ role: m.role, content: m.content })),
        ];
        const validationConversation = [...newMessages];
  
        // First request
        const assistantAttempt = await draftRequestMessage(
          { ...chatRequestBase, contextFiles: contextFilesPayload, context_references: contextReferences },
          requestConversation,
          undefined,
          { signal: stopController.signal },
        );
  
        // ── Unified validation retry pipeline ───────────────────
        // Runs the printer-memory validator over the reply. The config-draft
        // validator retired with the Phase-4 ratchet (2026-09-22): config
        // edits go through the write tools + approval card, so there is no
        // prose draft to validate or retry.
        const pipelineResult = await runReplyValidationPipeline({
          requestFn: (conversation) => draftRequestMessage(
            { ...chatRequestBase, contextFiles: contextFilesPayload, context_references: contextReferences },
            conversation,
            undefined,
            { signal: stopController.signal },
          ),
          requestConversation,
          validationConversation,
          initialAttempt: assistantAttempt,
          validators: [
            createPrinterMemoryReplyValidator(),
          ],
        });
  
        if (pipelineResult.warnings) setError(pipelineResult.warnings);
        // Stamp the request id on the reply: the review rows are looked up by
        // it, so this reply's edits stay with this reply.
        const finalMessage: ChatMessage = {
          ...pipelineResult.finalMessage,
          requestId: stopRequestId,
        };
        // Steer bubbles appended AFTER this submit (handleSteer writes the
        // store directly) are not in the closure's `newMessages`; merge them
        // back in so a message the user actually sent cannot vanish from
        // the transcript when the reply lands (PR #36 review, L1).
        const latest = useAiStore.getState().messages;
        const steersAfterSubmit = latest.slice(newMessages.length).filter((m) => m.steer);
        setMessages([...newMessages, ...steersAfterSubmit, finalMessage]);
        // Approved tool edits (Phase 2 gate): the resuming loop's final
        // reply carries the staged writes — put them into the editor draft
        // (dirty, save-gated). Declines/timeouts arrive with no staged
        // edits, so plain Q&A and declined flows are untouched.
        const stagedEdits = finalMessage.pendingEdits;
        // Stale-run guard on the FINAL apply too (round-2 N5): a review the
        // user discarded mid-flight must not have the reply's edits land in
        // the reset buffer when the reply completes.
        const runStale = useChangeSetStore.getState().epoch !== runEpochRef.current;
        if (!runStale && stagedEdits && stagedEdits.length > 0) {
          const failed = await applyStagedEdits(stagedEdits);
          if (failed.length > 0) {
            setError(`The AI's change to ${failed.join(', ')} could not be applied to the editor — check the file before saving.`);
          }
        }
        // The reply's change set is authoritative — it is what the ledger's
        // frames seed from — so it replaces whatever the poll last showed (a
        // final edit may have landed after the last poll tick). It joins the
        // running total rather than replacing it, and its FRAMES seed the
        // review (a review already in progress keeps its frames).
        if (useChangeSetStore.getState().epoch === runEpochRef.current) {
          useChangeSetStore.getState().setFromStream(
            stopRequestId,
            finalMessage.changeSet ?? null,
          );
          useChangeSetStore.getState().seedFrames(
            framesFromChangeSet(finalMessage.changeSet ?? null),
          );
        }
        // Background completion signal: if the dialog is closed when the reply
        // lands, flag the toolbar button so the user knows it's ready.
        if (!openRef.current) {
          useAiStore.getState().setChatStatus('success');
        }
      } catch (err: unknown) {
        const stopped = stopController.signal.aborted || err instanceof api.ChatStoppedError;
        if (stopped) {
          // User pressed Stop — keep the user message in history, no error banner.
        } else if (err instanceof api.AiContextOverflowError) {
          // W8: the conversation is over the model's window (pre-flight
          // refusal or mapped provider error). The overflow bar carries the
          // actionable label — the generic red error would restate it less
          // usefully — and the bar persists until a new/loaded chat resets
          // the store. Unrecoverable for the toolbar dot; the user message
          // stays in history so trimming references and resending works.
          useContextPressureStore.getState().recordOverflow(err.message);
          if (!openRef.current) {
            useAiStore.getState().setChatStatus('error');
          }
        } else {
          const message = errorMessage(err, 'Failed to get response.');
          setError(message);
          // Keep the user message in history (no rollback) so a follow-up or
          // retry sends the full conversation — including the failed question —
          // back to the model. Previously the message was rolled back, so the
          // model never saw what the user had asked.
          if (looksLikeTransientFailure(err)) {
            connectionLostRef.current = true;
            setConnectionLost(true);
          } else {
            // Unrecoverable failure (validation retry limit, API error): signal
            // the toolbar button red if the dialog is closed.
            if (!openRef.current) {
              useAiStore.getState().setChatStatus('error');
            }
          }
        }
      } finally {
        stopControllerRef.current = null;
        stopRequestIdRef.current = null;
        setLoading(false);
        // The request is over: nothing left to decide. If the flow ended
        // without overwriting the signal (Stop, transient connection loss),
        // a lingering green 'awaiting' would be a lie — drop it to grey.
        // 'success'/'error' set above are untouched.
        if (useAiStore.getState().chatStatus === 'awaiting') {
          useAiStore.getState().setChatStatus('idle');
        }
      }
    },
    [
      activeFile,
      configFiles,
      draftRequestMessage,
      getConfigContextLabel,
      getConfigText,
      isDirty,
      loadedConfigFilenames,
      loading,
      messages,
      originalTexts,
      setMessages,
    ],
  );

  return submitMessage;
}
