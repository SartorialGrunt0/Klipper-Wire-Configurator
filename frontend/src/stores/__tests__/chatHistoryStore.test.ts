import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useChatHistoryStore } from '@/stores/chatHistoryStore';

vi.mock('@/services/api', () => ({
  saveAiHistory: vi.fn(),
  loadAiState: vi.fn(),
  saveAiState: vi.fn(),
  loadAiHistoryMeta: vi.fn(),
  getAiHistoryConversation: vi.fn(),
  appendAiHistoryConversation: vi.fn(),
  deleteAiHistoryConversationFile: vi.fn(),
  clearAiHistoryFile: vi.fn(),
}));

import {
  saveAiHistory,
  loadAiHistoryMeta,
  getAiHistoryConversation,
  appendAiHistoryConversation,
  deleteAiHistoryConversationFile,
  clearAiHistoryFile,
} from '@/services/api';

const mockedSaveAiHistory = vi.mocked(saveAiHistory);
const mockedLoadMeta = vi.mocked(loadAiHistoryMeta);
const mockedGetOne = vi.mocked(getAiHistoryConversation);
const mockedAppend = vi.mocked(appendAiHistoryConversation);
const mockedDeleteFile = vi.mocked(deleteAiHistoryConversationFile);
const mockedClearFile = vi.mocked(clearAiHistoryFile);

function installLocalStorage(): void {
  const store = new Map<string, string>();
  const localStorageMock = {
    getItem: (key: string) => store.get(key) ?? null,
    setItem: (key: string, value: string) => { store.set(key, value); },
    removeItem: (key: string) => { store.delete(key); },
    clear: () => { store.clear(); },
    key: (index: number) => Array.from(store.keys())[index] ?? null,
    get length() { return store.size; },
  };
  vi.stubGlobal('localStorage', localStorageMock);
  vi.stubGlobal('window', { localStorage: localStorageMock });
}

function meta(id: string, title = id, timestamp = 1) {
  return { id, title, timestamp, messageCount: 2, userCount: 1, assistantCount: 1 };
}

beforeEach(() => {
  vi.useFakeTimers();
  installLocalStorage();
  mockedSaveAiHistory.mockReset();
  mockedLoadMeta.mockReset();
  mockedGetOne.mockReset();
  mockedAppend.mockReset();
  mockedDeleteFile.mockReset();
  mockedClearFile.mockReset();
  // The module-level body cache outlives setState — clear it the way a
  // fresh page load would, or a cached body leaks into the next test.
  // (Before seeding resolved values so this housekeeping call is not
  // counted by the tests' own call-count assertions.)
  useChatHistoryStore.getState().clearHistory();
  mockedClearFile.mockClear();
  mockedLoadMeta.mockResolvedValue({});
  mockedAppend.mockResolvedValue(undefined);
  mockedDeleteFile.mockResolvedValue(undefined);
  mockedClearFile.mockResolvedValue(undefined);
  useChatHistoryStore.setState({ conversations: [], _loaded: false });
});

afterEach(() => {
  // Flush any pending async work so module-level promises don't leak
  // into the next test.
  vi.runAllTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

describe('chatHistoryStore file persistence', () => {
  it('loadConversations keeps only metadata from the slim list', async () => {
    mockedLoadMeta.mockResolvedValue({ slim: true, conversations: [meta('chat_a', 'From file', 100)] });

    await useChatHistoryStore.getState().loadConversations();

    const conversations = useChatHistoryStore.getState().conversations;
    expect(conversations.map((c) => c.id)).toEqual(['chat_a']);
    // The list row renders counts without ever touching message bodies.
    expect(conversations[0].messageCount).toBe(2);
    // Page load must NOT pull the full archive. The old whole-file loader
    // (loadAiHistory) is deleted (PR #50 C5) — the positive form of the
    // same guard: the meta endpoint was the route actually taken.
    expect(mockedLoadMeta).toHaveBeenCalled();
  });

  it('a body-carrying response still works and caches its bodies', async () => {
    // Older backend without slim support: full conversations arrive.
    mockedLoadMeta.mockResolvedValue({
      conversations: [{
        id: 'chat_a',
        title: 'Legacy',
        timestamp: 100,
        messages: [
          { role: 'user', content: 'hi' },
          { role: 'user', content: 'trace', hiddenFromUser: true },
          { role: 'assistant', content: 'yo' },
        ],
        settings: {} as never,
      }],
    } as never);

    await useChatHistoryStore.getState().loadConversations();

    const conversations = useChatHistoryStore.getState().conversations;
    expect(conversations.map((c) => c.id)).toEqual(['chat_a']);
    expect(conversations[0]).toMatchObject({ messageCount: 3, userCount: 1, assistantCount: 1 });
    // The body is cached so opening it needs no second fetch.
    mockedGetOne.mockReset();
    const body = await useChatHistoryStore.getState().ensureConversation('chat_a');
    expect(body?.messages.length).toBe(3);
    expect(mockedGetOne).not.toHaveBeenCalled();
  });

  it('ensureConversation lazily fetches a body once, then serves cache', async () => {
    mockedLoadMeta.mockResolvedValue({ slim: true, conversations: [meta('chat_a')] });
    await useChatHistoryStore.getState().loadConversations();

    mockedGetOne.mockResolvedValue({
      id: 'chat_a',
      title: 'From file',
      timestamp: 1,
      messages: [{ role: 'user', content: 'hi' }],
      settings: {} as never,
    });

    const first = await useChatHistoryStore.getState().ensureConversation('chat_a');
    const second = await useChatHistoryStore.getState().ensureConversation('chat_a');

    expect(first?.messages.length).toBe(1);
    expect(second).toBe(first);
    expect(mockedGetOne).toHaveBeenCalledTimes(1);
  });

  it('ensureConversation surfaces a vanished conversation as null', async () => {
    mockedLoadMeta.mockResolvedValue({ slim: true, conversations: [meta('chat_a')] });
    await useChatHistoryStore.getState().loadConversations();
    mockedGetOne.mockResolvedValue(null);

    expect(await useChatHistoryStore.getState().ensureConversation('chat_a')).toBeNull();
  });

  it('loadConversations migrates localStorage when the file is empty', async () => {
    mockedLoadMeta.mockResolvedValue({});
    window.localStorage.setItem(
      'klipper-wire-chat-history',
      JSON.stringify([{
        id: 'chat_old',
        title: 'Legacy',
        timestamp: 200,
        messages: [{ role: 'user', content: 'old' }],
        settings: {} as never,
      }]),
    );

    await useChatHistoryStore.getState().loadConversations();

    expect(useChatHistoryStore.getState().conversations.map((c) => c.id)).toEqual(['chat_old']);
    // Migration writes the WHOLE file through the backend once, after debounce.
    await vi.advanceTimersByTimeAsync(500);
    expect(mockedSaveAiHistory).toHaveBeenCalledTimes(1);
    expect(mockedSaveAiHistory.mock.calls[0][0]).toMatchObject({
      conversations: [{ id: 'chat_old' }],
    });
  });

  it('saveConversation appends the single body server-side', () => {
    useChatHistoryStore.setState({ conversations: [], _loaded: true });

    const id = useChatHistoryStore.getState().saveConversation(
      [{ role: 'user', content: 'question' }],
      {} as never,
    );

    expect(id).not.toBe('');
    expect(mockedAppend).toHaveBeenCalledTimes(1);
    const arg = mockedAppend.mock.calls[0][0] as { id: string; title: string; messages: unknown[] };
    expect(arg.title).toBe('question');
    expect(arg.id).toBe(id);
    // The list shows the new row immediately (optimistic meta).
    expect(useChatHistoryStore.getState().conversations[0].id).toBe(id);
    expect(useChatHistoryStore.getState().conversations[0].messageCount).toBe(1);
  });

  it('saveConversation stores the work ledger with the body', () => {
    useChatHistoryStore.setState({ conversations: [], _loaded: true });
    useChatHistoryStore.getState().saveConversation(
      [{ role: 'user', content: 'q' }],
      {} as never,
      [{ file: 'printer.cfg', section: 'led', verdict: 'kept', turnIndex: 1 }],
    );
    const arg = mockedAppend.mock.calls[0][0] as { workLedger?: unknown[] };
    expect(arg.workLedger?.length).toBe(1);
  });

  it('deleteConversation removes it from the file server-side', async () => {
    useChatHistoryStore.setState({
      conversations: [meta('a'), meta('b')],
      _loaded: true,
    });

    useChatHistoryStore.getState().deleteConversation('a');

    expect(useChatHistoryStore.getState().conversations.map((c) => c.id)).toEqual(['b']);
    expect(mockedDeleteFile).toHaveBeenCalledTimes(1);
    expect(mockedDeleteFile).toHaveBeenCalledWith('a');
  });

  it('clearHistory empties the file server-side', async () => {
    useChatHistoryStore.setState({ conversations: [meta('a')], _loaded: true });

    useChatHistoryStore.getState().clearHistory();

    expect(useChatHistoryStore.getState().conversations).toEqual([]);
    expect(mockedClearFile).toHaveBeenCalledTimes(1);
  });

  it('the 50-cap is display-side; the server enforces the file cap', () => {
    const many = Array.from({ length: 60 }, (_, i) => meta(`c${i}`, `c${i}`, i));
    useChatHistoryStore.setState({ conversations: many, _loaded: true });

    useChatHistoryStore.getState().saveConversation([{ role: 'user', content: 'new' }], {} as never);

    const conversations = useChatHistoryStore.getState().conversations;
    expect(conversations.length).toBe(50);
    expect(conversations[0].title).toBe('new');
    // append carries the single entry; the server trims the file itself.
    expect(mockedAppend).toHaveBeenCalledTimes(1);
  });
});
