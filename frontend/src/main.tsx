import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import 'katex/dist/katex.min.css';
import './index.css';
import App from './App';
import { useAiStore } from './stores/aiStore';
import { useChatHistoryStore } from './stores/chatHistoryStore';
import { installChunkReloadGuard } from './utils/chunkReload';
import { applyTheme } from './utils/theme';

// Resolve the stored color theme onto <html data-theme> before the first
// paint (see utils/theme.ts; :root is the default palette so the default
// theme needs no attribute match).
applyTheme();

// A bundle rebuild (installer or update-triggered restart) re-hashes the
// lazily-imported chunks; reload once instead of leaving the shell without
// its graph/text-view modules. See utils/chunkReload.ts.
installChunkReloadGuard();

// Load AI settings + saved chat history from the backend's local files
// (migrating any legacy localStorage data on first run).
void useAiStore.getState().loadState();
void useChatHistoryStore.getState().loadConversations();

createRoot(document.getElementById('root')!).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
