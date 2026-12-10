import { create } from 'zustand';
import {
  saveAiHistory,
  loadAiHistoryMeta,
  getAiHistoryConversation,
  appendAiHistoryConversation,
  deleteAiHistoryConversationFile,
  clearAiHistoryFile,
} from '../services/api';
import type { AiConversationMeta } from '../services/api';
import type { ChatMessage, AiSettings } from './aiStore';
import { isWorkLedgerDecision } from './workLedgerStore';
import type { WorkLedgerDecision } from '../utils/chatWorkLedger';

const STORAGE_KEY = 'klipper-wire-chat-history';
const MAX_SAVED_CONVERSATIONS = 50;

export interface SavedConversation {
  id: string;
  title: string;
  timestamp: number;
  messages: ChatMessage[];
  settings: AiSettings;
  /** W6 work-ledger kept/undone events (the only unreplayable record).
   *  Absent on legacy saves — a conversation without it degrades to
   *  trace-derived rows only, never to false rows. */
  workLedger?: WorkLedgerDecision[];
}

/** What the History list needs per row. Message bodies stay in the
 *  backend file until a conversation is actually opened — the full
 *  archive is multi-MB (tool traces + edit-diff text) and a page load
 *  used to download all of it to render titles and counts. */
export type ConversationMeta = AiConversationMeta;

interface ChatHistoryState {
  conversations: ConversationMeta[];
  _loaded: boolean;
  saveConversation: (
    messages: ChatMessage[],
    settings: AiSettings,
    workLedger?: readonly WorkLedgerDecision[],
  ) => string;
  deleteConversation: (id: string) => void;
  loadConversations: () => Promise<void>;
  /** Full body for one id (lazy fetch, cached after the first hit).
   *  Null when the conversation vanished from the file. */
  ensureConversation: (id: string) => Promise<SavedConversation | null>;
  clearHistory: () => void;
}

function generateTitle(messages: ChatMessage[]): string {
  for (const msg of messages) {
    if (msg.role === 'user' && !msg.hiddenFromUser) {
      const text = msg.content.trim();
      // Take first ~60 chars of the first user message
      const truncated = text.length > 60 ? text.slice(0, 57) + '...' : text;
      return truncated;
    }
  }
  return 'Empty conversation';
}

function isSavedConversation(value: unknown): value is SavedConversation {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as SavedConversation).id === 'string' &&
    typeof (value as SavedConversation).title === 'string' &&
    typeof (value as SavedConversation).timestamp === 'number' &&
    Array.isArray((value as SavedConversation).messages)
  );
}

function isConversationMeta(value: unknown): value is ConversationMeta {
  const v = value as ConversationMeta;
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof v.id === 'string' &&
    typeof v.title === 'string' &&
    typeof v.timestamp === 'number' &&
    typeof v.messageCount === 'number'
  );
}

function metaOf(entry: SavedConversation): ConversationMeta {
  // Mirrors the server's slim counts (ChatHistoryDialog renders these
  // verbatim): visible-user excludes hiddenFromUser splices.
  return {
    id: entry.id,
    title: entry.title,
    timestamp: entry.timestamp,
    messageCount: entry.messages.length,
    userCount: entry.messages.filter((m) => m.role === 'user' && !m.hiddenFromUser).length,
    assistantCount: entry.messages.filter((m) => m.role === 'assistant').length,
  };
}

function loadFromStorage(): SavedConversation[] {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (!raw) return [];
    const parsed = JSON.parse(raw);
    if (!Array.isArray(parsed)) return [];
    return parsed.filter(isSavedConversation);
  } catch {
    return [];
  }
}

// Bodies live here, not in the store: the list state stays slim, and an
// opened conversation is fetched at most once per session. Module-level
// (not state) so it never triggers rerenders or gets serialized.
const bodyCache = new Map<string, SavedConversation>();

// One-time localStorage -> file migration still writes the whole archive
// in a single POST; the day-to-day mutations are per-conversation and
// need no coalescing (each is one small entry).
let migrationTimer: ReturnType<typeof setTimeout> | null = null;

export const useChatHistoryStore = create<ChatHistoryState>()((set, get) => ({
  conversations: [],
  _loaded: false,

  loadConversations: async () => {
    if (get()._loaded) return;
    // Prefer the backend file (slim); fall back to localStorage migration.
    const file = await loadAiHistoryMeta();
    const entries = Array.isArray(file?.conversations) ? file.conversations : null;
    if (entries !== null && entries.length > 0) {
      if (file.slim === true) {
        set({ conversations: entries.filter(isConversationMeta), _loaded: true });
        return;
      }
      // Body-carrying response (older backend): keep the bodies cached.
      const bodies = entries.filter(isSavedConversation);
      for (const body of bodies) bodyCache.set(body.id, body);
      set({ conversations: bodies.map(metaOf), _loaded: true });
      return;
    }
    const local = loadFromStorage();
    for (const body of local) bodyCache.set(body.id, body);
    set({ conversations: local.map(metaOf), _loaded: true });
    if (local.length > 0) {
      if (migrationTimer !== null) clearTimeout(migrationTimer);
      migrationTimer = setTimeout(() => {
        migrationTimer = null;
        void saveAiHistory({ conversations: local });
      }, 400);
    }
  },

  ensureConversation: async (id: string) => {
    const cached = bodyCache.get(id);
    if (cached) return cached;
    const body = await getAiHistoryConversation(id);
    if (!isSavedConversation(body)) return null;
    bodyCache.set(id, body);
    return body;
  },

  saveConversation: (messages, settings, workLedger): string => {
    const nonEmptyMessages = messages.filter(
      (m) => m.content.trim().length > 0 && (m.role === 'user' || m.role === 'assistant'),
    );
    if (nonEmptyMessages.length === 0) return '';

    const id = `chat_${Date.now()}_${Math.random().toString(36).slice(2, 9)}`;
    const title = generateTitle(nonEmptyMessages);
    // Malformed entries dropped at the door (the events array may have
    // been round-tripped through storage). Field omitted entirely when
    // empty so legacy consumers see the legacy shape.
    const decisions = (workLedger ?? []).filter(isWorkLedgerDecision);
    const entry: SavedConversation = {
      id,
      title,
      timestamp: Date.now(),
      messages: nonEmptyMessages,
      settings,
      ...(decisions.length > 0 ? { workLedger: decisions } : {}),
    };

    bodyCache.set(id, entry);
    // Meta list is display state only — the server trims the file itself
    // (the client no longer holds every body to rewrite it).
    const updated = [metaOf(entry), ...get().conversations].slice(0, MAX_SAVED_CONVERSATIONS);
    void appendAiHistoryConversation(entry);
    set({ conversations: updated });
    return id;
  },

  deleteConversation: (id: string) => {
    const conversations = get().conversations.filter((c) => c.id !== id);
    bodyCache.delete(id);
    void deleteAiHistoryConversationFile(id);
    set({ conversations });
  },

  clearHistory: () => {
    bodyCache.clear();
    void clearAiHistoryFile();
    set({ conversations: [] });
  },
}));
