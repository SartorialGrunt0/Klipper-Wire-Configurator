/**
 * Chat history + conversation lifecycle extracted verbatim from ChatDialog
 * (LF-F7, move-only): save-current, start-new, carry-over prompt handlers and
 * conversation loading (work-ledger epoch/decision-trust plumbing included).
 * State stays in the dialog and is passed in; callback bodies and dependency
 * arrays are unchanged.
 */
import { useCallback } from 'react';
import type { Dispatch, RefObject, SetStateAction } from 'react';
import { useAiStore, type AiSettings, type ChatMessage } from '../stores/aiStore';
import { useChatHistoryStore, type SavedConversation } from '../stores/chatHistoryStore';
import { useChangeSetStore } from '../stores/changeSetStore';
import { useChatReferenceStore } from '../stores/chatReferenceStore';
import { useContextPressureStore } from '../stores/contextPressureStore';
import { useWorkLedgerStore } from '../stores/workLedgerStore';

interface UseChatConversationsParams {
  clearMessages: () => void;
  decisionBoundaryArmedRef: RefObject<boolean>;
  setError: Dispatch<SetStateAction<string | null>>;
  setMessages: (messages: ChatMessage[]) => void;
  setSettings: (settings: Partial<AiSettings>) => void;
  setShowCarryOverPrompt: Dispatch<SetStateAction<boolean>>;
}

export function useChatConversations({
  clearMessages,
  decisionBoundaryArmedRef,
  setError,
  setMessages,
  setSettings,
  setShowCarryOverPrompt,
}: UseChatConversationsParams) {
  // ── Chat History ────────────────────────────────────────────────
  const saveCurrentConversation = useCallback(() => {
    const { settings, messages } = useAiStore.getState();
    if (messages.length > 0) {
      // W6: the kept/undone events are the only record that cannot be
      // re-derived from the message trail — they travel with the save.
      useChatHistoryStore.getState().saveConversation(
        messages,
        settings,
        useWorkLedgerStore.getState().events,
      );
    }
  }, []);
  
  // Start a fresh conversation. (The old draft-preview reset retired with
  // the Phase-4 ratchet — there is no prose draft to drop.)
  const handleStartNewChat = useCallback(() => {
    clearMessages();
    useChatReferenceStore.getState().clear();
    // W7: a new conversation starts a fresh pressure measurement — a label
    // from the old thread must not follow the user into an empty chat.
    useContextPressureStore.getState().reset();
    // A new conversation inherits no running change set — the store's own
    // contract (PR #36 review, claim 3). This also bumps the epoch, so an
    // in-flight reply cannot re-seed the previous conversation's review.
    useChangeSetStore.getState().clear();
    // W6: verdicts are conversation-scoped — a new chat starts with no
    // action record (no trace, no decisions).
    useWorkLedgerStore.getState().clear();
  }, [clearMessages]);
  
  const handleNewChatWithSave = useCallback(() => {
    const { messages: currentMessages } = useAiStore.getState();
    const last = currentMessages[currentMessages.length - 1];
    // If the conversation ends with an unanswered user message (timeout,
    // unloaded model, stop, or validation failure), offer to carry the
    // context into the new chat instead of silently dropping it.
    if (currentMessages.length > 0 && last?.role === 'user') {
      setShowCarryOverPrompt(true);
      return;
    }
    saveCurrentConversation();
    handleStartNewChat();
  }, [saveCurrentConversation, handleStartNewChat]);
  
  // Carry the existing conversation into the "new" chat so the next prompt
  // appends to it — the model keeps all prior context.
  const handleCarryOverContext = useCallback(() => {
    saveCurrentConversation();
    setError(null);
    setShowCarryOverPrompt(false);
  }, [saveCurrentConversation]);
  
  const handleStartFreshChat = useCallback(() => {
    saveCurrentConversation();
    handleStartNewChat();
    setError(null);
    setShowCarryOverPrompt(false);
  }, [saveCurrentConversation, handleStartNewChat]);
  
  const handleLoadConversation = useCallback(
    (conversation: SavedConversation) => {
      // Save current conversation before loading a different one
      saveCurrentConversation();
      setMessages(conversation.messages);
      setSettings(conversation.settings);
      // W7: the loaded thread has not been sent, so any pressure telemetry
      // from the replaced conversation is stale — silent until the next reply.
      useContextPressureStore.getState().reset();
      // W6: restore the thread's kept/undone record alongside its
      // messages (legacy saves hydrate to empty — trace rows still work).
      // F5: bump BEFORE hydrate — the replaced thread's events must not
      // overlay the loaded one, and the restored events are stamped with
      // the fresh epoch (they arrive with their conversation, trustworthy
      // as a set). F6: the save carries its decision record whole, so
      // nothing in the loaded thread is untrusted.
      // L-1 (third pass): mark the boundary armed too — an explicit
      // load must not be re-armed by the trail watcher later (the trail
      // it brings is trustworthy, decisions included).
      useWorkLedgerStore.getState().bumpEpoch();
      useWorkLedgerStore.getState().setDecisionTrustFrom(null);
      decisionBoundaryArmedRef.current = true;
      useWorkLedgerStore.getState().hydrate(conversation.workLedger ?? []);
    },
    [saveCurrentConversation, setMessages, setSettings],
  );

  return {
    saveCurrentConversation,
    handleStartNewChat,
    handleNewChatWithSave,
    handleCarryOverContext,
    handleStartFreshChat,
    handleLoadConversation,
  };
}
