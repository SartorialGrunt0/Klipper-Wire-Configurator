/**
 * AI Chat Dialog
 *
 * Orchestrates the full AI chat experience:
 * - Unconfigured state shows ChatSettingsPanel (standalone mode)
 * - Configured state shows title bar, optional inline settings,
 *   message list, and input bar
 * - Message submission runs validation retry loop via useAssistantDraft
 *
 * Single source of truth for settings editing state lives here,
 * passed down to ChatSettingsPanel as props.
 */
import React, { useState, useRef, useEffect, useLayoutEffect, useCallback, useMemo } from 'react';
import { useAiStore, AiProvider, providerRequiresApiKey, type ChatMessage } from '../../stores/aiStore';
import Modal, { DialogCloseButton, DialogHeader } from '../Modal';
import { useConfigStore } from '../../stores/configStore';
import { usePendingEditStore } from '../../stores/pendingEditStore';
import { usePrinterMemoryStore, DEFAULT_PRINTER_MEMORY, type PrinterMemory } from '../../stores/printerMemoryStore';
import * as api from '../../services/api';
import { exportConfigText } from '../../utils/exportConfig';
import { extractPrinterMemoryBlock } from '../../utils/printerMemory';
import type { ApprovalCountdownAnchor } from '../../utils/approvalDiff';
import { formApiKey, isServerStoredKey, saveApiKey } from '../../utils/apiKeyMask';
import { isNearBottom, nextStickToBottom } from '../../utils/chatScroll';
import { EMPTY_PROGRESS, type ProgressDisplay } from '../../utils/chatProgress';
import {
  PROVIDER_OPTIONS,
  PROVIDER_DEFAULTS,
  isLocalProvider,
  resolveProviderApiUrl,
  getProviderModel,
} from '../../utils/chatProviders';
import { useAssistantDraft } from '../../hooks/useAssistantDraft';
import { createPortal } from 'react-dom';
import { useUiStore } from '../../stores/uiStore';
import { useChatReferenceStore } from '../../stores/chatReferenceStore';
import { useVisibility } from '../../stores/validationSettingsStore';
import ChatSettingsPanel from './ChatSettingsPanel';
import ChatHistoryDialog from './ChatHistoryDialog';
import PrinterMemoryDialog from './PrinterMemoryDialog';
import { ChatBubbleIcon, BookIcon } from '../icons';
import ChatMessageList from './ChatMessageList';
import ChatApprovalCard from './ChatApprovalCard';
import ApprovalDiffPreview from './ApprovalDiffPreview';
import type { ApprovalCard } from '../../services/api';
import ChatInputBar from './ChatInputBar';
import ChatEditRows from './ChatEditRows';
import ChangeSetBar from './ChangeSetBar';
import ContextPressureBar from './ContextPressureBar';
import ContextOverflowBar from './ContextOverflowBar';
import { useWorkLedgerStore } from '../../stores/workLedgerStore';
import { useChangeSetStore } from '../../stores/changeSetStore';
import { buildDecisionContext } from '../../services/changeSetReview';
import {
  groupLedgerSections,
  keepAll,
  keepAllIn,
  keepRun,
  ledgerFrom,
  undoAll,
  undoAllIn,
  undoRun,
} from '../../services/reviewEngine';
import { buildChangeSetView, rowsForRequest, type ChangeSetRow } from '../../utils/changeSet';
import type { PendingAiChatRequest } from '../../types/ai';
import { useDialogMotion } from '../../hooks/useDialogMotion';
import { errorMessage } from '../../utils/errorMessage';
import { useChatSend } from '../../hooks/useChatSend';
import { useChatPolling } from '../../hooks/useChatPolling';
import { useChatConversations } from '../../hooks/useChatConversations';
import { useChatMentions } from '../../hooks/useChatMentions';


// ── Props ───────────────────────────────────────────────────────────

interface ChatDialogProps {
  open: boolean;
  onClose: () => void;
  /** Reveal the text view before a jump-line navigation (Cliff, 2026-10-12). */
  onShowTextView?: () => void;
  pendingRequest?: PendingAiChatRequest | null;
  onPendingRequestHandled?: () => void;
  /**
   * `'modal'` (default) is the overlay the toolbar opens. `'dock'` renders
   * the SAME content tree as a narrow column, portalled into the host
   * element `TextEditor` publishes in the text view's flex row.
   *
   * This is a shell-level switch ONLY. The dialog is deliberately a single
   * mounted instance (`Toolbar` never unmounts it) so that one conversation,
   * one draft and one in-flight request survive folding and view switches;
   * giving the dock its own component would mean two drafts, two approval
   * cards, and an "which instance owns the request?" bug on the first switch.
   */
  variant?: 'modal' | 'dock';
}

// ── Constants ───────────────────────────────────────────────────────

// Parse the temperature edit field into a clamped sampling value.
// Invalid input falls back to the 0.7 default; range is 0-2.
function parseTemperature(value: string): number {
  const parsed = parseFloat(value);
  if (Number.isNaN(parsed)) return 0.7;
  return Math.min(2, Math.max(0, parsed));
}

// ── Component ───────────────────────────────────────────────────────

const ChatDialog: React.FC<ChatDialogProps> = ({
  open,
  onClose,
  onShowTextView,
  pendingRequest = null,
  onPendingRequestHandled,
  variant = 'modal',
}) => {
  // ── Stores ──────────────────────────────────────────────────────
  const { settings, setSettings, isConfigured, messages, setMessages, clearMessages } = useAiStore();
  const {
    configFiles,
    activeFile,
    validation,
    schemas,
    originalTexts,
    isDirty,
    updateConfigFile,
    removeConfigFile,
    markDirty,
  } = useConfigStore();

  // ── Docked panel (text view) ────────────────────────────────────
  // The dock is this same instance rendered into a host element that the
  // editor's flex row publishes, instead of into a full-screen overlay.
  // `docked` is false when the rail is collapsed or the text view is
  // unmounted — the component stays MOUNTED either way, so an in-flight
  // request keeps running and the reply is there when the panel reopens.
  const dockHost = useUiStore((s) => s.dockHost);
  const showChatDock = useUiStore((s) => s.showChatDock);
  const composerFocusNonce = useUiStore((s) => s.composerFocusNonce);
  const docked = variant === 'dock' && dockHost !== null && showChatDock && isConfigured();

  // ── Attached context references ─────────────────────────────────
  const visibility = useVisibility();
  const pinnedReferences = useChatReferenceStore((s) => s.pinned);
  const selectionReference = useChatReferenceStore((s) => s.selection);
  const previewReference = useChatReferenceStore((s) => s.preview);

  // ── Draft Hook (request helper) ─────────────────────────────────
  const {
    requestAssistantMessage: draftRequestMessage,
  } = useAssistantDraft();

  // ── Component State ─────────────────────────────────────────────
  const [input, setInput] = useState('');
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  // Set when a transient failure (network drop / timeout mid-flight) leaves
  // an unanswered user message; offers a one-click resend and auto-resends
  // when the browser reports the connection is back.
  const [connectionLost, setConnectionLost] = useState(false);
  const connectionLostRef = useRef(false);
  // ── Approval gate (Phase 2) ──
  // While a chat request is loading, poll for a pending approval card
  // (validated tool-mediated writes suspend the backend loop). The
  // backend timer auto-declines; this UI just displays and decides.
  const [approvalCard, setApprovalCard] = useState<ApprovalCard | null>(null);
  // Countdown anchor paired with the payload currently on screen (see
  // foldApprovalCountdown): the poll replaces the payload every second and
  // its timeoutSeconds is already the backend's seconds-remaining, so the
  // anchor must move with the payload — a stale anchor ticks the countdown
  // down twice as fast as the backend's real deadline.
  const [approvalAnchor, setApprovalAnchor] = useState<ApprovalCountdownAnchor | null>(null);
  const [approvalNow, setApprovalNow] = useState(0);
  const [approvalBusy, setApprovalBusy] = useState(false);
  const [approvalInvalidation, setApprovalInvalidation] = useState<string | null>(null);
  // Full-file diff preview opened from the approval card ("show full
  // file"). Snapshot on open: the live card clears the moment the
  // decision lands, the preview stays readable while it's open.
  const [approvalDiffPreview, setApprovalDiffPreview] = useState<ApprovalCard | null>(null);
  const approvalCardRef = useRef<ApprovalCard | null>(null);
  // In-flight chat request id as STATE so the approval poll effect can
  // key on it (stopRequestIdRef alone never re-renders).
  const [stopRequestId, setStopRequestId] = useState<string | null>(null);
  // ── Mid-loop progress (Phase 6.5.4) ──
  // Poll alongside the approval rail while a send is in flight. Display
  // only: narration is the model's own tool-turn text, visually
  // subordinate; it never substitutes for the answer (never-final law).
  const [progress, setProgress] = useState<ProgressDisplay>(EMPTY_PROGRESS);
  // ── Post-hoc edit review (2026-10-02) ──
  // The change set is applied to the editor as it accumulates and reviewed
  // here after the reply. Decisions are the mechanical ledger's (Sir,
  // 2026-10-07): the footer bar renders `diff(FRAME, LIVE)` per file, straight
  // from the store's frames + the editor's live text. `appliedStagedRef`
  // dedupes the poll's per-file snapshots so the same text is not re-parsed
  // every 1.5s.
  const changeSetSegments = useChangeSetStore((state) => state.segments);
  const changeSetExpanded = useChangeSetStore((state) => state.expanded);
  const changeSetReviewFrames = useChangeSetStore((state) => state.reviewFrames);
  const liveTexts = useConfigStore((state) => state.liveTexts);
  // The bar's rows: the ledger's runs, labelled and previewed. Re-derived
  // whenever the frames, the live text or the files change.
  const ledgerSections = useMemo(
    () => groupLedgerSections(ledgerFrom({ reviewFrames: changeSetReviewFrames, liveTexts, configFiles })),
    [changeSetReviewFrames, liveTexts, configFiles],
  );
  const appliedStagedRef = useRef<string>('');
  const [showSettings, setShowSettings] = useState(false);
  const [showChatHistory, setShowChatHistory] = useState(false);
  const [showCarryOverPrompt, setShowCarryOverPrompt] = useState(false);
  const [showPrinterMemory, setShowPrinterMemory] = useState(false);
  // Enter/exit motion for the overlays this component mounts internally.
  const overlayMotion = useDialogMotion(open);
  const chatHistoryMotion = useDialogMotion(showChatHistory);
  const printerMemoryMotion = useDialogMotion(showPrinterMemory);
  const approvalDiffMotion = useDialogMotion(Boolean(approvalDiffPreview));
  // PR #50 A3: close handlers null these payloads while the exit animation still
  // needs them — render reads a retained copy, so a dying panel keeps its content.
  const retainedApprovalDiffPreview = useRef(approvalDiffPreview);
  if (approvalDiffPreview) retainedApprovalDiffPreview.current = approvalDiffPreview;
  const approvalDiffPreviewView = approvalDiffPreview ?? retainedApprovalDiffPreview.current;
  const carryOverMotion = useDialogMotion(Boolean(showCarryOverPrompt));
  const [proposedMemory, setProposedMemory] = useState<PrinterMemory | null>(null);

  // ── Settings Editing State (single source of truth) ─────────────
  const [editApiKey, setEditApiKey] = useState(formApiKey(settings.apiKey));
  const [editProviderModels, setEditProviderModels] = useState(settings.providerModels);
  const [editModel, setEditModel] = useState(() =>
    getProviderModel(settings.apiProvider, settings.providerModels, settings.model, settings.apiProvider),
  );
  const [editApiUrl, setEditApiUrl] = useState(settings.apiUrl);
  const [editApiProvider, setEditApiProvider] = useState<AiProvider>(settings.apiProvider);
  const [editHost, setEditHost] = useState(settings.host);
  const [editPort, setEditPort] = useState(settings.port);
  const [editMaxTokens, setEditMaxTokens] = useState(String(settings.maxTokens ?? 4096));
  const [editTemperature, setEditTemperature] = useState(String(settings.temperature ?? 0.7));
  const [editToolProtocol, setEditToolProtocol] = useState<'auto' | 'native' | 'text'>(settings.toolProtocol ?? 'auto');
  const [editReasoningEffort, setEditReasoningEffort] = useState(settings.reasoningEffort ?? 'default');

  const resolvedEditApiUrl = resolveProviderApiUrl(
    editApiProvider,
    editApiUrl,
    editHost,
    editPort,
  );

  // ── Refs ────────────────────────────────────────────────────────
  const messagesEndRef = useRef<HTMLDivElement>(null);
  const messagesScrollRef = useRef<HTMLDivElement>(null);
  // Auto-scroll stick state (see utils/chatScroll): follow new content
  // while at the bottom, stop the moment the user scrolls up to read
  // history. Ref (not state): scroll events must not re-render the dialog.
  const stickToBottomRef = useRef(true);
  const lastScrollTopRef = useRef(0);
  const inputRef = useRef<HTMLDivElement>(null);
  const handledPendingRequestIdRef = useRef<string | null>(null);
  // Live open state for async completions: the toolbar button only flashes
  // green/red when the dialog is closed at the moment the request finishes.
  const openRef = useRef(open);
  // "The user is looking at the chat right now" — true for the modal and for
  // a folded-out dock. Used only to decide whether a background event needs
  // to hail the toolbar status dot; when the panel is on screen it doesn't.
  openRef.current = open || docked;
  // Stop button: AbortController cancels the client fetch immediately;
  // the backend /ai/chat/stop endpoint (via requestId) cancels the work.
  const stopControllerRef = useRef<AbortController | null>(null);
  const stopRequestIdRef = useRef<string | null>(null);
  // The change-set generation this submit run was born in (B-4 guard).
  const runEpochRef = useRef(0);

  const loadedConfigFilenames = Object.keys(configFiles);

  // ── Sync settings to edit state when the panel is VISIBLE ───────
  // `open` is the modal flag; the docked panel renders while it is false
  // (`docked`, line ~148). Gating this on `open` alone left the mirror
  // unhydrated the first time Settings was opened from the dock — a fresh
  // page → text view → Settings showed values that had never been copied in.
  useEffect(() => {
    if (open || docked) {
      setEditApiKey(formApiKey(settings.apiKey));
      setEditProviderModels(settings.providerModels);
      setEditModel(getProviderModel(settings.apiProvider, settings.providerModels, settings.model, settings.apiProvider));
      setEditApiUrl(settings.apiUrl);
      setEditApiProvider(settings.apiProvider);
      setEditHost(settings.host);
      setEditPort(settings.port);
      setEditMaxTokens(String(settings.maxTokens ?? 4096));
      setEditTemperature(String(settings.temperature ?? 0.7));
      setEditToolProtocol(settings.toolProtocol ?? 'auto');
      setEditReasoningEffort(settings.reasoningEffort ?? 'default');
      setError(null);
      // Opening the dialog consumes any background completion signal — the
      // toolbar button returns to its default color (the user is looking at
      // the conversation now).
      useAiStore.getState().setChatStatus('idle');
    } else if (
      !docked &&
      approvalCardRef.current &&
      !approvalBusy &&
      useAiStore.getState().chatStatus === 'idle'
    ) {
      // Re-raising: an unresolved approval card is still waiting on a
      // decision — closing the dialog (e.g. after peeking at it) should
      // turn the button green again. NOT in the dock: the panel is on
      // screen, so the user is already looking at the card.
      useAiStore.getState().setChatStatus('awaiting');
    }
  }, [open, docked, settings]);

  // PR #43 review F6 + third pass (L-1/L-2): the message trail persists
  // across page reloads but kept/undone events are memory-only, so a
  // reloaded thread that was never explicitly saved would claim
  // 'awaiting review' for staging decided in the lost session.
  // Everything restored is inside the no-decision-record zone: those
  // rows render 'unknown' (absence never claims). A decision made NOW
  // on a still-open review row beats the boundary — a matching decision
  // always outranks it (the overlay branch runs before the boundary) —
  // and loading an explicit save clears it, because that record arrives
  // with the conversation whole.
  // L-1: the boundary must be armed when the trail ARRIVES. The trail
  // lands asynchronously (main.tsx fires loadState() in the same tick
  // it renders, and the backend file is the source of truth), so a
  // mount-only effect read an empty store, never armed anything, and
  // every restored staging reported 'awaiting review'. Watch for the
  // first non-empty trail that did NOT come from a send in this
  // session. (A send racing the restore loses its message to the
  // restore wholesale — pre-existing behavior — and this boot-only
  // window cannot re-open after that.)
  // L-2: the newest restored turn carries turnOrdinal == the user
  // count and the boundary test is strict (`<`), so the boundary is
  // ONE PAST the count — otherwise the last restored staging keeps
  // claiming 'awaiting review' for its lost decision.
  const decisionBoundaryArmedRef = useRef(false);
  const sentThisSessionRef = useRef(false);
  useEffect(() => {
    if (decisionBoundaryArmedRef.current || sentThisSessionRef.current) return;
    const users = messages.filter((m) => m.role === 'user').length;
    if (users === 0) return;
    useWorkLedgerStore.getState().setDecisionTrustFrom(users + 1);
    decisionBoundaryArmedRef.current = true;
  }, [messages]);

  // ── Auto-scroll to bottom (sticky) ──────────────────────────────
  // Follows new messages AND content growth (approval cards, progress
  // strip, long markdown reflows) while the user is at the bottom.
  // Scrolling up releases the stick; returning to the bottom re-arms it.
  const handleMessagesScroll = useCallback(() => {
    const el = messagesScrollRef.current;
    if (!el) return;
    const scrolledUp = el.scrollTop < lastScrollTopRef.current;
    lastScrollTopRef.current = el.scrollTop;
    stickToBottomRef.current = nextStickToBottom(
      stickToBottomRef.current,
      isNearBottom(el.scrollTop, el.scrollHeight, el.clientHeight),
      scrolledUp,
    );
  }, []);

  const scrollToBottom = useCallback((behavior: ScrollBehavior) => {
    messagesEndRef.current?.scrollIntoView({ behavior });
  }, []);

  // Mount/layout pass: jump to the newest message with no animation —
  // smooth-scrolling the entire history on every dialog open is what
  // this replace (the old effect animated on every messages change,
  // including dialog open and history load).
  useLayoutEffect(() => {
    if (stickToBottomRef.current) {
      lastScrollTopRef.current = messagesScrollRef.current?.scrollTop ?? 0;
      scrollToBottom('auto');
    }
  }, [messages, progress, approvalCard, scrollToBottom]);

  // When a send starts, always snap to the fresh user message: the user
  // acting is intent to be at the bottom, even while reading history.
  useEffect(() => {
    if (loading) {
      stickToBottomRef.current = true;
      scrollToBottom('auto');
    }
  }, [loading, scrollToBottom]);

  // Re-arm on dialog open: the component stays mounted while closed, so
  // the scroll container remounts fresh at the top of the history.
  useEffect(() => {
    if (open) {
      stickToBottomRef.current = true;
      scrollToBottom('auto');
    }
  }, [open, scrollToBottom]);

  // ── Detect applicable assistant messages ────────────────────────
  // (Removed with the Phase-4 ratchet: the "Apply and Review Changes"
  // affordance is gone — writes arrive as approval cards and land in the
  // dirty store on approve; there is no prose draft to mark applicable.)

  // ── Settings Save ───────────────────────────────────────────────
  const handleSaveSettings = useCallback(() => {
    const nextModel = editModel.trim();
    const nextProviderModels = { ...editProviderModels, [editApiProvider]: nextModel };
    // Blank field over a server-stored key round-trips the sentinel so the
    // save never clobbers the stored key (utils/apiKeyMask).
    const nextKey = saveApiKey(editApiKey, isServerStoredKey(settings.apiKey));
    setSettings({
      apiKey: nextKey,
      model: nextModel,
      providerModels: nextProviderModels,
      apiUrl: resolvedEditApiUrl,
      apiProvider: editApiProvider,
      host: editHost,
      port: editPort,
      maxTokens: Math.max(256, parseInt(editMaxTokens, 10) || 4096),
      temperature: parseTemperature(editTemperature),
      toolProtocol: editToolProtocol,
      reasoningEffort: editReasoningEffort.trim() || 'default',
    });
    setShowSettings(false);
  }, [
    editApiKey,
    editApiProvider,
    editHost,
    editMaxTokens,
    editPort,
    editModel,
    editProviderModels,
    editTemperature,
    editToolProtocol,
    editReasoningEffort,
    resolvedEditApiUrl,
    settings.apiKey,
    setSettings,
  ]);

  // ── Helper: get config text (draft or saved) ────────────────────
  const getConfigText = useCallback(
    async (filename: string): Promise<string | null> => {
      if (!filename) return null;
      const config = configFiles[filename];
      if (!config) return null;
      return exportConfigText(config);
    },
    [configFiles],
  );

  const getConfigContextLabel = useCallback(
    (filename: string): string =>
      filename === activeFile
        ? 'Active Klipper config draft'
        : 'Loaded Klipper config file',
    [activeFile],
  );

  // ── Backend edits → editor draft ────────────────────────────────
  // Staged edits and the resolve replay share ONE apply path
  // (`services/changeSetReview.applyStagedEdits`), so stage / keep / undo
  // cannot drift: approved ≠ saved, the Save flow stays the only path to
  // disk.

  // ── Submit Message ──────────────────────────────────────────────
  // Moved to hooks/useChatSend (LF-F7, move-only): the callback body and its
  // dep array live there verbatim; all state/refs above stay here.
  const submitMessage = useChatSend({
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
  });

  // ── Handle Send ─────────────────────────────────────────────────
  const handleSend = useCallback(() => {
    void submitMessage(input);
  }, [input, submitMessage]);

  // ── Handle Stop ────────────────────────────────────────────────
  // Abort the client fetch immediately (stops the UI wait) and tell the
  // backend to cancel the in-flight provider calls / tool work.
  const handleStop = useCallback(() => {
    stopControllerRef.current?.abort();
    const requestId = stopRequestIdRef.current;
    if (requestId) {
      void api.stopChat(requestId);
    }
  }, []);

  // ── Approval + progress polling (Phase 2 / 6.5.4) ───────────────
  // Moved to hooks/useChatPolling (LF-F7, move-only): the three poll/tick
  // effects run in their original order with their original dep arrays.
  useChatPolling({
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
  });

  // ── Keep/undo a change set (post-hoc review) ────────────────────
  // The engine is `services/changeSetReview`: the text view's pane makes the
  // same decisions, and there must be exactly one implementation of a replay
  // (never a text revert) for both surfaces to call.

  // ── Transcript rows ─────────────────────────────────────────────
  // One row per edit, read-only, hung on the reply that made them: the model
  // edits before it answers, so the rows sit immediately before its bubble.
  // They are looked up per request, so earlier replies keep their own rows
  // while a later message joins the running total.
  const renderEditRows = useCallback(
    (rows: ChangeSetRow[]) => {
      if (rows.length === 0) return null;
      return (
        <ChatEditRows
          rows={rows}
          expanded={changeSetExpanded}
          onToggle={(id) => useChangeSetStore.getState().toggleExpanded(id)}
        />
      );
    },
    [changeSetExpanded],
  );

  const editRowsFor = useCallback(
    (message: ChatMessage) => {
      if (message.requestId) {
        const rows = rowsForRequest(changeSetSegments, message.requestId);
        if (rows.length > 0) return renderEditRows(rows);
      }
      // A conversation restored from the backend carries its own change set
      // and no live segment; show it so the reply still explains itself.
      const restored = buildChangeSetView(message.changeSet ?? null);
      return renderEditRows(restored?.rows ?? []);
    },
    [changeSetSegments, renderEditRows],
  );

  // While the reply is still streaming there is no message to hang the rows
  // on, so show the rows of the request actually in flight. Looking up "the
  // newest segment" instead showed the PREVIOUS reply's rows again under the
  // new message, until the in-flight request staged its first edit.
  const streamingEditRows = renderEditRows(
    stopRequestId ? rowsForRequest(changeSetSegments, stopRequestId) : [],
  );

  const handleKeepAll = useCallback(() => keepAll(), []);
  const handleUndoAll = useCallback(() => { void undoAll(); }, []);
  const handleKeepFile = useCallback((file: string) => keepAllIn(file), []);
  const handleUndoFile = useCallback((file: string) => { void undoAllIn(file); }, []);
  const handleKeepRun = useCallback((file: string, key: string) => keepRun(file, key), []);
  const handleUndoRun = useCallback((file: string, key: string) => { void undoRun(file, key); }, []);

  // ── Mid-loop steering ───────────────────────────────────────────
  // While a request is in flight the composer steers it: the message is
  // queued and injected as a real user turn at the next tool-turn boundary,
  // and it is shown in the transcript at the point it landed (the user's own
  // words — never a tool result, never a system nudge).
  const handleSteer = useCallback(async () => {
    const text = input.trim();
    if (!text || !loading) return;
    const requestId = stopRequestIdRef.current;
    if (!requestId) return;
    setInput('');
    if (inputRef.current) inputRef.current.textContent = '';
    const result = await api.steerChat(requestId, text);
    if (!result.accepted) {
      // The reply landed first: the words are still the user's, so do not
      // swallow them — put them back in the composer as a new message.
      setInput(text);
      if (inputRef.current) inputRef.current.textContent = text;
      setError('The reply had already finished — send that as a new message.');
      return;
    }
    setMessages([...messages, { role: 'user', content: text, steer: true }]);
  }, [input, loading, messages, setMessages]);

  const handleApprovalDecision = useCallback(async (decision: 'approve' | 'decline') => {
    const card = approvalCardRef.current;
    if (!card || approvalBusy) return;
    setApprovalBusy(true);
    setApprovalInvalidation(null);
    try {
      const contextFiles = await buildDecisionContext();
      const result = await api.decideChatApproval(card.approvalId, decision, contextFiles);
      // Stale-decision guard (final-pass review 2026-09-29): the two
      // awaits above give a stop/new request room to reset the card slot
      // (or the poll to install a NEW card). If OUR card is gone, this
      // response must touch nothing but the busy flag — clearing or
      // annotating a card the user hasn't decided yet is a phantom.
      // Round-2 review 2026-09-29: busy is GLOBAL, not per-card — if the
      // slot holds a NEWER card whose own decision is in flight
      // (busy=true), dropping our stale response must not unlock it.
      // Only clear busy when nothing owns it anymore (slot empty).
      if (approvalCardRef.current?.approvalId !== card.approvalId) {
        if (approvalCardRef.current === null) setApprovalBusy(false);
        return;
      }
      if (result.status === 'invalidated') {
        setApprovalInvalidation(
          `Config changed since this proposal — ${result.reason || 'the change no longer applies'}. `
          + 'Decline this card or approve again after resolving the conflict.',
        );
        setApprovalBusy(false);
        return;
      }
      if (result.status === 'ok') {
        // Decision recorded; the suspended backend loop resumes and the
        // main /ai/chat fetch completes through the normal pipeline.
        // busy only guards the POST in flight — clear it or the NEXT
        // card of a multi-op request inherits it (greyed buttons,
        // chat stuck until timeout).
        approvalCardRef.current = null;
        setApprovalCard(null);
        setApprovalAnchor(null);
        setApprovalBusy(false);
        usePendingEditStore.getState().clearPending(card.approvalId);
      } else {
        setApprovalInvalidation(
          result.status === 'already_decided'
            ? 'Already decided (timeout or another tab).'
            : 'Could not record the decision.',
        );
        approvalCardRef.current = null;
        setApprovalCard(null);
        setApprovalAnchor(null);
        usePendingEditStore.getState().clearPending(card.approvalId);
      }
    } catch {
      if (approvalCardRef.current?.approvalId === card.approvalId) {
        setApprovalInvalidation('Approval request failed — check the backend connection.');
        setApprovalBusy(false);
      } else if (approvalCardRef.current === null) {
        setApprovalBusy(false);
      }
    }
  }, [approvalBusy, buildDecisionContext]);

  // ── Handle Retry ────────────────────────────────────────────────
  // Re-submit the last user message after a failure (timeout, unloaded
  // model, API error). The stored conversation already ends with the
  // failed message, so the retry request carries the full history — plus
  // rebuilt config/doc context — back to the model.
  const handleRetry = useCallback(() => {
    const { messages: currentMessages } = useAiStore.getState();
    const last = currentMessages[currentMessages.length - 1];
    if (last?.role === 'user' && !loading) {
      void submitMessage(last.content, { retry: true });
    }
  }, [loading, submitMessage]);

  // ── Handle Edit & Regenerate ──────────────────────────────────────
  // Replace the user message at `index` with the new text and regenerate.
  const handleEditMessage = useCallback(
    (index: number, newText: string) => {
      const { messages: currentMessages } = useAiStore.getState();
      const target = currentMessages[index];
      if (target?.role !== 'user' || loading) return;
      void submitMessage(newText, { editIndex: index });
    },
    [loading, submitMessage],
  );

  // ── Connection-loss recovery ────────────────────────────────────
  // If a transient failure left an unanswered question, auto-resend it
  // once the browser reports the network is back (LAN drops on a Pi are
  // usually brief). Manual Retry remains available via the error banner.
  useEffect(() => {
    const handleOnline = () => {
      if (!connectionLostRef.current || loading) return;
      const { messages: currentMessages } = useAiStore.getState();
      const last = currentMessages[currentMessages.length - 1];
      if (last?.role === 'user') {
        connectionLostRef.current = false;
        setConnectionLost(false);
        void submitMessage(last.content, { retry: true });
      }
    };
    window.addEventListener('online', handleOnline);
    return () => window.removeEventListener('online', handleOnline);
  }, [loading, submitMessage]);

  // ── Chat History ────────────────────────────────────────────────
  // Moved to hooks/useChatConversations (LF-F7, move-only).
  const {
    handleCarryOverContext,
    handleLoadConversation,
    handleNewChatWithSave,
    handleStartFreshChat,
  } = useChatConversations({
    clearMessages,
    decisionBoundaryArmedRef,
    setError,
    setMessages,
    setSettings,
    setShowCarryOverPrompt,
  });

  // ── Printer Memory ──────────────────────────────────────────────

  const handleReviewPrinterMemory = useCallback(
    (content: string) => {
      const memory = extractPrinterMemoryBlock(content);
      if (memory) {
        setProposedMemory(memory as unknown as PrinterMemory);
        setShowPrinterMemory(true);
      }
    },
    [],
  );

  const handleAcceptPrinterMemoryProposal = useCallback(
    async (memory: PrinterMemory) => {
      try {
        const { save } = usePrinterMemoryStore.getState();
        await save(memory);
        setProposedMemory(null);
        setShowPrinterMemory(false);
      } catch (err: unknown) {
        setError(errorMessage(err, 'Failed to save printer memory'));
      }
    },
    [],
  );

  // ── Handle Key Down ─────────────────────────────────────────────
  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      if (e.key === 'Enter' && !e.shiftKey) {
        e.preventDefault();
        handleSend();
      }
    },
    [handleSend],
  );

  // ── Pending Request Handling ────────────────────────────────────
  // A queued request (Save → "Analyze with AI") runs whether the surface
  // showing it is the modal or the docked panel.
  useEffect(() => {
    if ((!open && !docked) || !pendingRequest || loading || !isConfigured()) return;
    if (handledPendingRequestIdRef.current === pendingRequest.id) return;
    handledPendingRequestIdRef.current = pendingRequest.id;
    onPendingRequestHandled?.();
    void submitMessage(pendingRequest.prompt, { hiddenFromUser: pendingRequest.hiddenFromUser });
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isConfigured, loading, onPendingRequestHandled, open, docked, pendingRequest]);

  // ── Composer focus requests ─────────────────────────────────────
  // The toolbar's Chat button means "take me to the input" when the panel is
  // already showing; a counter state flag is how that reaches across.
  useEffect(() => {
    if (composerFocusNonce === 0 || !docked) return;
    inputRef.current?.focus();
  }, [composerFocusNonce, docked]);

  // ── Shared settings panel props ─────────────────────────────────
  const settingsPanelProps = {
    editApiKey,
    setEditApiKey,
    editModel,
    setEditModel,
    editApiUrl,
    setEditApiUrl,
    editApiProvider,
    setEditApiProvider,
    editMaxTokens,
    setEditMaxTokens,
    editTemperature,
    setEditTemperature,
    editToolProtocol,
    setEditToolProtocol,
    editReasoningEffort,
    setEditReasoningEffort,
    resolvedEditApiUrl,
    onSaveSettings: handleSaveSettings,
  };

  // ── Composer reference chips + @-mention sources ─────────────────
  // Moved to hooks/useChatMentions (LF-F7, move-only).
  const { acceptMention, attachedReferenceChips, mentionSourceMatches } = useChatMentions({
    activeFile,
    configFiles,
    loadedConfigFilenames,
    pinnedReferences,
    previewReference,
    selectionReference,
  });
  // ═════════════════════════════════════════════════════════════════
  // RENDER
  // ═════════════════════════════════════════════════════════════════

  // The dialog stays MOUNTED when closed so an in-flight request keeps
  // running (validation retries, connection-recovery listener, WIP state).
  // Closing only hides the overlay; reopening shows the finished reply.
  // Folding the dock behaves the same way: `docked` going false renders
  // nothing, but the instance — and therefore the streaming request, the
  // draft and any pending approval card — survives untouched.
  if (!overlayMotion.mounted && !docked) {
    return null;
  }

  // ── Unconfigured State ──────────────────────────────────────────
  // Modal only. With no provider there is no panel to dock: `ChatDock`
  // renders its disabled rail and never publishes a host element, so
  // `docked` is false and this stays the one configuration entry point.
  if (!isConfigured()) {
    return (
      <Modal
      motion={overlayMotion}
        onClose={onClose}
        label="AI Chat"
        panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl w-[600px] overflow-hidden flex flex-col max-h-[85vh]"
      >
          <DialogHeader
            title="AI Chat"
            onClose={onClose}
            className="shrink-0 flex items-center justify-between p-4 border-b border-[var(--color-bg-tertiary)]"
          />
          <div className="p-6 min-h-0 overflow-y-auto">
            <ChatSettingsPanel
              standalone
              {...settingsPanelProps}
              onClose={onClose}
            />
          </div>
      </Modal>
    );
  }

  // ── Configured State ────────────────────────────────────────────
  // One content tree, two shells. `docked` swaps the wrapper (overlay vs.
  // column) and the header's density; nothing below this line knows or
  // cares which shell it is in.

  const iconButtonClass =
    'rounded p-1 text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)] disabled:opacity-40 disabled:cursor-not-allowed';

  // Mirrors the Flash dialog's checkout-settings gear: same chrome and hover
  // treatment, plus the accent highlight while its inline settings panel is
  // open, so the gear reads as a toggle rather than a one-shot action.
  const settingsGearClass = (active: boolean) =>
    `rounded p-1 transition-colors ${
      active
        ? 'bg-[var(--color-accent)] text-[var(--color-on-accent)]'
        : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--color-text-primary)]'
    }`;

  const header = docked ? (
    // Mirrors ConfigTree's header so the two side panels read as a pair:
    // label + status on the left, controls on the right, `>` to fold.
    <div className="shrink-0 border-b border-[var(--color-bg-tertiary)]">
      <div className="flex h-9 items-center justify-between gap-2 px-3">
        <div className="flex min-w-0 items-center gap-2">
          <h2 className="truncate text-[10px] font-semibold uppercase tracking-wider text-[var(--color-text-secondary)]">
            AI Chat
          </h2>
        </div>
        <div className="flex shrink-0 items-center gap-1">
          <button
            onClick={handleNewChatWithSave}
            disabled={loading || messages.length === 0}
            className={iconButtonClass}
            title="Start a new chat"
          >
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
              <path d="M8 3v10M3 8h10" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
          </button>
          <button
            onClick={() => setShowChatHistory(true)}
            className={iconButtonClass}
            title="View and load past conversations"
          >
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
              <circle cx="8" cy="8" r="5.5" stroke="currentColor" strokeWidth="1.5" />
              <path d="M8 5v3.2l2 1.3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
          <button
            onClick={() => {
              setShowPrinterMemory(true);
              // Clear any stale proposal when opening manually
              setProposedMemory(null);
            }}
            className={iconButtonClass}
            title="View and edit printer memory"
          >
            <BookIcon />
          </button>
          <button
            onClick={() => setShowSettings(!showSettings)}
            className={settingsGearClass(showSettings)}
            title="AI Settings"
            aria-expanded={showSettings}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
              <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.5" />
              <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          </button>
        </div>
      </div>
    </div>
  ) : (
    <div className="shrink-0 flex items-center justify-between p-4 border-b border-[var(--color-bg-tertiary)]">
      <div className="flex items-center gap-2">
        <span className="text-[var(--color-text-secondary)]"><ChatBubbleIcon size={16} /></span>
        <h2 className="text-sm font-semibold">AI Chat</h2>
      </div>
      <div className="flex items-center gap-2">
        <button
          onClick={() => {
            setShowPrinterMemory(true);
            // Clear any stale proposal when opening manually
            setProposedMemory(null);
          }}
          className="px-2 py-1 rounded text-[10px] font-medium bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] transition-colors"
          title="View and edit printer memory"
        >
          Printer Memory
        </button>
        <button
          onClick={() => setShowChatHistory(true)}
          className="px-2 py-1 rounded text-[10px] font-medium bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] transition-colors"
          title="View and load past conversations"
        >
          Chat History
        </button>
        <button
          onClick={handleNewChatWithSave}
          disabled={loading || messages.length === 0}
          className="px-2 py-1 rounded text-[10px] font-medium bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] disabled:opacity-40 disabled:cursor-not-allowed"
          title="Start a new chat"
        >
          New Chat
        </button>
        <button
          onClick={() => setShowSettings(!showSettings)}
          className={settingsGearClass(showSettings)}
          title="AI Settings"
          aria-expanded={showSettings}
        >
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none">
            <circle cx="12" cy="12" r="3" stroke="currentColor" strokeWidth="1.5"/>
            <path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 0 1 0 2.83 2 2 0 0 1-2.83 0l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-2 2 2 2 0 0 1-2-2v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 0 1-2.83 0 2 2 0 0 1 0-2.83l.06-.06A1.65 1.65 0 0 0 4.68 15a1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1-2-2 2 2 0 0 1 2-2h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 0 1 0-2.83 2 2 0 0 1 2.83 0l.06.06A1.65 1.65 0 0 0 9 4.68a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 2-2 2 2 0 0 1 2 2v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 0 1 2.83 0 2 2 0 0 1 0 2.83l-.06.06A1.65 1.65 0 0 0 19.4 9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 2 2 2 2 0 0 1-2 2h-.09a1.65 1.65 0 0 0-1.51 1z" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"/>
          </svg>
        </button>
        <DialogCloseButton onClick={onClose} />
      </div>
    </div>
  );

  const body = (
    <>
      {header}

      {/* Inline Settings Panel — the shrinkable scroll region: a tall form
          must never push the header/composer out of a short viewport. */}
      {showSettings && (
        <div className="kl-bar min-h-0 overflow-y-auto">
          <ChatSettingsPanel standalone={false} {...settingsPanelProps} />
        </div>
      )}

      {/* Messages area */}
      <div
        ref={messagesScrollRef}
        onScroll={handleMessagesScroll}
        className={docked ? 'flex-1 overflow-y-auto p-3' : 'flex-1 overflow-y-auto p-4'}
        // The dock is a full-height column, so the modal's fixed height band
        // is dropped rather than translated into a shorter window. With the
        // settings form open, the band's floor shrinks so the form (the thing
        // just clicked open) keeps the space and the composer stays on screen.
        // Closed, the floor yields to 45vh below ~778px viewport: an explicit
        // 350px min defeats flex shrink, so against the 85vh panel cap it
        // clipped the composer under ~554px (round-3 finding 3). 45vh keeps
        // header + band + composer inside the cap; 350px holds on every
        // normal window. Residual (round-3 re-review B-1): the conditional
        // ContextPressure/ContextOverflow/ChangeSet bars (~33px each) sit
        // outside that sum, so with all three showing the clip returns
        // below ~555px — still strictly better than the old fixed 350 floor
        // (which clipped below ~673px there); a shrink-0 footer wrapper
        // around bars+composer is the structural fix if it ever recurs.
        style={docked ? undefined : { minHeight: showSettings ? 120 : 'min(350px, 45vh)', maxHeight: 450 }}
      >
        <ChatMessageList
          messages={messages}
          loading={loading}
          progress={progress}
          error={connectionLost ? 'Connection lost — the last question will resend automatically when the network returns.' : error}
          onRetry={handleRetry}
          activeFile={activeFile}
          onReviewPrinterMemory={handleReviewPrinterMemory}
          onEditMessage={handleEditMessage}
          messagesEndRef={messagesEndRef}
          editRowsFor={editRowsFor}
          streamingEditRows={streamingEditRows}
        />
        {approvalCard && (
          <ChatApprovalCard
            card={approvalCard}
            receivedAtMs={approvalAnchor?.receivedAtMs ?? approvalNow}
            nowMs={approvalNow}
            busy={approvalBusy}
            invalidation={approvalInvalidation}
            onApprove={() => { void handleApprovalDecision('approve'); }}
            onDecline={() => { void handleApprovalDecision('decline'); }}
            onShowFullDiff={() => { if (approvalCard) setApprovalDiffPreview(approvalCard); }}
          />
        )}
      </div>

      {/* Input bar */}
      {/* Post-hoc review summary: the LEDGER — one row per run of
          diff(FRAME, LIVE). Keep or undo a run and it leaves the diff; when
          nothing is left the whole bar goes away (Sir, 2026-10-07). */}
      {/* W7: context-pressure advisory — one label above the review bar,
          shown only while the latest request sits at ≥70% of the model's
          real window (both modal and docked variants). */}
      <ContextPressureBar />
      <ContextOverflowBar />
      <ChangeSetBar
        files={ledgerSections}
        onKeepAll={handleKeepAll}
        onUndoAll={handleUndoAll}
        onKeepFile={handleKeepFile}
        onUndoFile={handleUndoFile}
        onKeepRun={handleKeepRun}
        onUndoRun={handleUndoRun}
        onOpenFile={(file) => {
          const config = configFiles[file];
          if (config) useConfigStore.getState().setActiveFile(file);
        }}
        onJumpToRun={(file, line) => {
          // Same routing as the Save-gate findings rows: reveal the text
          // view, then queue a (file, line) jump — the editor switches
          // files and waits for the async export before jumping. Only
          // close the chat when it is a MODAL overlay covering the
          // editor; docked, the jump is visible beside the panel and
          // closing would drop the pending request (Cliff, 2026-10-12).
          if (!configFiles[file]) return;
          onShowTextView?.();
          useConfigStore.getState().requestLineJump(file, line);
          if (!docked) onClose();
        }}
      />
      <ChatInputBar
        input={input}
        loading={loading}
        onSteer={() => { void handleSteer(); }}
        onInputChange={setInput}
        onSend={handleSend}
        onStop={handleStop}
        onKeyDown={handleKeyDown}
        inputRef={inputRef}
        compact={docked}
        references={docked ? attachedReferenceChips : undefined}
        onRemoveReference={(id) => {
          const store = useChatReferenceStore.getState();
          if (store.preview?.id === id) store.setPreview(null);
          else if (store.selection?.id === id) store.dismissSelection();
          // Detaching a pinned reference hands it back as the suggestion it
          // came from, so the pill survives the click as a dashed grey `+`.
          else store.unpinToPreview(id);
        }}
        onPromoteReference={() => useChatReferenceStore.getState().promotePreview()}
        onMentionQuery={mentionSourceMatches}
        onMentionAccept={acceptMention}
      />
    </>
  );

  const overlays = (
    <>
      {/* Chat History Dialog */}
      {chatHistoryMotion.mounted && (
        <ChatHistoryDialog
          motion={chatHistoryMotion}
          onClose={() => setShowChatHistory(false)}
          onLoadConversation={handleLoadConversation}
          currentMessageCount={messages.length}
        />
      )}

      {/* Printer Memory Dialog */}
      {printerMemoryMotion.mounted && (
        <PrinterMemoryDialog
          motion={printerMemoryMotion}
          open={showPrinterMemory}
          onClose={() => { setShowPrinterMemory(false); setProposedMemory(null); }}
          proposedMemory={proposedMemory}
          onAcceptProposal={handleAcceptPrinterMemoryProposal}
        />
      )}

      {/* Full-file diff preview for a pending approval card */}
      {approvalDiffPreviewView && approvalDiffMotion.mounted && (
        <ApprovalDiffPreview
          motion={approvalDiffMotion}
          card={approvalDiffPreviewView}
          onClose={() => setApprovalDiffPreview(null)}
        />
      )}

      {/* Interrupted-conversation carry-over prompt */}
      {carryOverMotion.mounted && (
        <Modal
      motion={carryOverMotion}
          onClose={() => setShowCarryOverPrompt(false)}
          label="Unanswered message"
          backdropClassName="fixed inset-0 z-[70] flex items-center justify-center bg-black/50"
          panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl w-[420px] p-5"
        >
            <h2 className="text-sm font-semibold mb-1">Your last message didn't get a response</h2>
            <p className="text-[11px] text-[var(--color-text-secondary)] leading-relaxed mb-4">
              The conversation was interrupted — the model may have timed out or been unloaded.
              Keep the previous conversation so your next message still has full context, or
              start completely fresh.
            </p>
            <div className="flex justify-end gap-2">
              <button
                onClick={handleStartFreshChat}
                className="px-3 py-1.5 rounded text-xs font-medium border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] transition-colors"
              >
                Start Fresh
              </button>
              <button
                onClick={handleCarryOverContext}
                className="px-3 py-1.5 rounded text-xs font-medium bg-[var(--color-accent)] text-[var(--color-on-accent)] hover:bg-[var(--color-accent-hover)] transition-colors"
              >
                Keep Context &amp; Continue
              </button>
            </div>
        </Modal>
      )}
    </>
  );

  // ── Docked shell ────────────────────────────────────────────────
  // The panel is a real panel: it occupies its own flex column in the text
  // view and pushes the editor's width. Dialogs it opens (history, printer
  // memory, the diff preview, the carry-over prompt) stay full-screen
  // overlays — they are modal decisions, not part of the column.
  if (docked && dockHost) {
    return (
      <>
        {createPortal(
          <div className="flex h-full w-full flex-col overflow-hidden bg-[var(--color-bg-secondary)]">
            {body}
          </div>,
          dockHost,
        )}
        {overlays}
      </>
    );
  }

  // ── Modal shell (unchanged) ─────────────────────────────────────
  return (
    <Modal
      motion={overlayMotion}
      onClose={onClose}
      label="AI Chat"
      panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl w-[620px] overflow-hidden flex flex-col max-h-[85vh]"
    >
      {body}
      {overlays}
    </Modal>
  );
};

export default ChatDialog;
