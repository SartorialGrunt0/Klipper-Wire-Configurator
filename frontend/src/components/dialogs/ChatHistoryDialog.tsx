import React, { useEffect, useState, useCallback } from 'react';
import { useChatHistoryStore, type SavedConversation, type ConversationMeta } from '../../stores/chatHistoryStore';
import Modal from '../Modal';
import type { DialogMotion } from '../../hooks/useDialogMotion';

interface ChatHistoryDialogProps {
  /** Parent's useDialogMotion result; omitted = today's snap (unwired). */
  motion?: DialogMotion;
  onClose: () => void;
  onLoadConversation: (conversation: SavedConversation) => void;
  currentMessageCount: number;
}

function formatTimestamp(ts: number): string {
  const date = new Date(ts);
  const now = new Date();
  const diffMs = now.getTime() - date.getTime();
  const diffDays = Math.floor(diffMs / (1000 * 60 * 60 * 24));

  if (diffDays === 0) {
    return `Today at ${date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  }
  if (diffDays === 1) {
    return `Yesterday at ${date.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  }
  if (diffDays < 7) {
    return `${diffDays} days ago`;
  }
  return date.toLocaleDateString([], { month: 'short', day: 'numeric', year: 'numeric' });
}

// Counts arrive with the slim list entry — the row never needs the body.
function getMessageSummary(conversation: ConversationMeta): string {
  const msgCount = conversation.messageCount;
  return `${msgCount} message${msgCount !== 1 ? 's' : ''} (${conversation.userCount} user, ${conversation.assistantCount} assistant)`;
}

const ChatHistoryDialog: React.FC<ChatHistoryDialogProps> = ({
  onClose,
  motion,
  onLoadConversation,
  currentMessageCount,
}) => {
  const { conversations, loadConversations, deleteConversation, clearHistory, ensureConversation } = useChatHistoryStore();
  const [confirmDeleteId, setConfirmDeleteId] = useState<string | null>(null);
  // Opening a conversation lazily fetches its body — the list never holds
  // them. pendingId shows 'Loading…' on the clicked row; failedId is the
  // honest end-state when the body is gone from the file (404).
  const [pendingId, setPendingId] = useState<string | null>(null);
  const [failedId, setFailedId] = useState<string | null>(null);

  useEffect(() => {
    loadConversations();
  }, [loadConversations]);

  const handleLoad = useCallback(
    async (conversation: ConversationMeta) => {
      if (pendingId) return;
      setPendingId(conversation.id);
      setFailedId(null);
      const body = await ensureConversation(conversation.id);
      setPendingId(null);
      if (body === null) {
        setFailedId(conversation.id);
        return;
      }
      onLoadConversation(body);
      onClose();
    },
    [pendingId, ensureConversation, onLoadConversation, onClose],
  );

  const handleDelete = useCallback(
    (e: React.MouseEvent, id: string) => {
      e.stopPropagation();
      if (confirmDeleteId === id) {
        deleteConversation(id);
        setConfirmDeleteId(null);
      } else {
        setConfirmDeleteId(id);
      }
    },
    [confirmDeleteId, deleteConversation],
  );

  const handleClearAll = useCallback(() => {
    clearHistory();
  }, [clearHistory]);

  const handleClickOutside = useCallback(
    (e: React.MouseEvent) => {
      if (e.target === e.currentTarget) onClose();
    },
    [onClose],
  );

  return (
    <Modal
      motion={motion}
      onClose={handleClickOutside}
      label="Chat History"
      backdropClassName="fixed inset-0 z-[60] flex items-center justify-center bg-black/50"
      panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl w-[480px] max-h-[70vh] flex flex-col overflow-hidden"
    >
        {/* Header */}
        <div className="flex items-center justify-between p-4 border-b border-[var(--color-bg-tertiary)]">
          <h2 className="text-sm font-semibold text-[var(--color-text-primary)]">Chat History</h2>
          <div className="flex items-center gap-2">
            {conversations.length > 0 && (
              <button
                onClick={handleClearAll}
                className="rounded-md bg-[var(--color-danger-strong)] px-2.5 py-1 text-[11px] font-medium text-white hover:bg-[var(--color-danger-hover)] transition-colors"
                title="Delete all saved conversations"
              >
                Delete All
              </button>
            )}
            <button aria-label="Close" onClick={onClose} className="p-1 rounded hover:bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]">
              <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
                <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
              </svg>
            </button>
          </div>
        </div>

        {/* List */}
        <div className="flex-1 overflow-y-auto p-2">
          {conversations.length === 0 ? (
            <div className="flex flex-col items-center justify-center py-12 text-center">
              <svg width="32" height="32" viewBox="0 0 24 24" fill="none" className="text-[var(--color-text-secondary)] mb-3 opacity-40">
                <path d="M21 15a2 2 0 01-2 2H7l-4 4V5a2 2 0 012-2h14a2 2 0 012 2v10z" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round"/>
              </svg>
              <p className="text-xs text-[var(--color-text-secondary)]">No saved conversations yet.</p>
              <p className="text-[10px] text-[var(--color-text-secondary)] mt-1 opacity-60">
                Conversations are saved automatically when you start a new chat.
              </p>
            </div>
          ) : (
            conversations.map((conversation) => (
              <button
                key={conversation.id}
                onClick={() => handleLoad(conversation)}
                className="w-full text-left p-3 rounded-lg hover:bg-[var(--color-bg-tertiary)] transition-colors group mb-1"
              >
                <div className="flex items-start justify-between gap-2">
                  <div className="min-w-0 flex-1">
                    <p className="text-xs font-medium text-[var(--color-text-primary)] truncate">
                      {conversation.title}
                    </p>
                    <p className="text-[10px] text-[var(--color-text-secondary)] mt-0.5">
                      {formatTimestamp(conversation.timestamp)}
                    </p>
                    <p className="text-[10px] text-[var(--color-text-secondary)] opacity-60">
                      {failedId === conversation.id ? (
                        <span className="text-[var(--color-danger-text)] opacity-100">Could not load this conversation.</span>
                      ) : pendingId === conversation.id ? (
                        <span>Loading…</span>
                      ) : (
                        getMessageSummary(conversation)
                      )}
                    </p>
                  </div>
                  <button
                    onClick={(e) => handleDelete(e, conversation.id)}
                    className={`shrink-0 px-1.5 py-0.5 rounded text-[10px] font-medium transition-colors ${
                      confirmDeleteId === conversation.id
                        ? 'bg-[var(--color-error)] text-[var(--color-on-danger)]'
                        : 'text-[var(--color-text-secondary)] opacity-0 group-hover:opacity-100 hover:text-[var(--color-danger-text)]'
                    }`}
                    title="Delete conversation"
                  >
                    {confirmDeleteId === conversation.id ? 'Confirm?' : 'Delete'}
                  </button>
                </div>
              </button>
            ))
          )}
        </div>
      
    </Modal>
  );
};

export default ChatHistoryDialog;
