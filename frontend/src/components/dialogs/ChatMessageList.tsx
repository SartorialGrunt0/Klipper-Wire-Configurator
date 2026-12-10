/**
 * Chat Message List
 *
 * Renders the conversation history with markdown support, LM Studio
 * status badges, auto-loaded docs indicators, and tool usage badges.
 */
import React, { useState, useRef, useEffect, type ComponentPropsWithoutRef } from 'react';
import { copyText } from '../../utils/clipboard';
import ContextChip from './ContextChip';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';
import rehypeKatex from 'rehype-katex';
import type { ChatMessage } from '../../stores/aiStore';
import type { AiToolCallDetail } from '../../services/api';
import { hasPrinterMemoryBlock } from '../../utils/printerMemory';
import { classifyMiniDiffLine, fenceUnfencedMiniDiffs, isMiniDiffBlock } from '../../utils/miniDiff';
import type { ProgressDisplay } from '../../utils/chatProgress';
import { progressCollapseLabel } from '../../utils/chatProgress';

// ── Markdown Code Block Component ───────────────────────────────────

type CodeProps = ComponentPropsWithoutRef<'code'> & {
  children?: React.ReactNode;
  className?: string;
  inline?: boolean;
  node?: unknown;
};

function MarkdownCode({ children, className, inline }: CodeProps) {
  const content = String(children ?? '').replace(/\n$/, '');
  const language = className?.match(/language-([^\s]+)/)?.[1] ?? '';
  const isBlock = inline === false || Boolean(className) || content.includes('\n');
  const isMiniDiff = isBlock && isMiniDiffBlock(content);
  const [copyState, setCopyState] = useState<'idle' | 'copied' | 'error'>('idle');
  const resetTimerRef = useRef<number | null>(null);

  useEffect(() => () => {
    if (resetTimerRef.current !== null) window.clearTimeout(resetTimerRef.current);
  }, []);

  if (!isBlock) {
    return (
      <code className="rounded bg-[var(--color-bg-secondary)] px-1 py-0.5 font-mono text-[11px]">
        {content}
      </code>
    );
  }

  const handleCopy = async () => {
    const ok = await copyText(content);
    setCopyState(ok ? 'copied' : 'error');
    if (resetTimerRef.current !== null) window.clearTimeout(resetTimerRef.current);
    resetTimerRef.current = window.setTimeout(() => setCopyState('idle'), 2000);
  };

  const buttonLabel = copyState === 'copied' ? 'Copied' : copyState === 'error' ? 'Copy failed' : 'Copy code';

  return (
    <div className="my-2 overflow-hidden rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)]">
      <div className="flex items-center justify-between gap-2 border-b border-[var(--color-bg-tertiary)] px-3 py-1.5">
        <span className="text-[10px] font-medium uppercase tracking-[0.16em] text-[var(--color-text-secondary)]">
          {language || 'code'}
        </span>
        <button
          type="button"
          onClick={() => { void handleCopy(); }}
          className="rounded p-1 text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-bg-primary)] hover:text-[var(--color-text-primary)]"
          aria-label={buttonLabel}
          title={buttonLabel}
        >
          {copyState === 'copied' ? (
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
          ) : (
            <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
              <rect x="5" y="3" width="8" height="10" rx="1.5" stroke="currentColor" strokeWidth="1.2" />
              <path d="M3.5 10.5H3A1.5 1.5 0 011.5 9V3A1.5 1.5 0 013 1.5h6A1.5 1.5 0 0110.5 3v0.5" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
            </svg>
          )}
        </button>
      </div>
      <pre className={`overflow-x-auto ${isMiniDiff ? 'font-mono text-[11px] leading-5' : 'p-3'}`}>
        {isMiniDiff ? (
          content.split('\n').map((line, index) => {
            const kind = classifyMiniDiffLine(line);
            return (
              <div
                key={index}
                className={
                  kind === 'removal'
                    ? 'w-max min-w-full bg-[var(--color-danger)]/15 px-3 text-[var(--color-danger-text)]'
                    : kind === 'addition'
                      ? 'w-max min-w-full bg-[var(--color-success)]/15 px-3 text-[var(--color-success-text)]'
                      : 'w-max min-w-full px-3 text-[var(--color-text-primary)]'
                }
              >
                <span className="mr-2 select-none opacity-40">
                  {kind === 'removal' ? '-' : kind === 'addition' ? '+' : ' '}
                </span>
                {line || '\u00A0'}
              </div>
            );
          })
        ) : (
          <code className="font-mono text-[11px]">{content}</code>
        )}
      </pre>
    </div>
  );
}

// ── Props ───────────────────────────────────────────────────────────

export interface ChatMessageListProps {
  messages: ChatMessage[];
  loading: boolean;
  /** Mid-loop tool progress (Phase 6.5.4): subordinate strip on the
   *  pending bubble while a send is in flight. Display-only. */
  progress?: ProgressDisplay;
  error: string | null;
  /** Re-submits the last failed user message with full context. */
  onRetry?: () => void;
  activeFile: string | null;
  onReviewPrinterMemory: (content: string) => void;
  /** Replace the user message at `index` with `newText` and regenerate. */
  onEditMessage?: (index: number, newText: string) => void;
  /**
   * Post-hoc edit review rows for ONE assistant message (the edits its own
   * request staged), rendered immediately BEFORE the reply.
   *
   * The model makes its edits before it writes the reply, so the rows belong
   * there in the transcript — below the reply they would read as an
   * afterthought to an answer that has already accounted for them.
   */
  editRowsFor?: (message: ChatMessage) => React.ReactNode;
  /** The same, for the reply that is still streaming. */
  streamingEditRows?: React.ReactNode;
  messagesEndRef: React.RefObject<HTMLDivElement | null>;
}

// ── Types for markdown component props ──────────────────────────────

type ParagraphProps = ComponentPropsWithoutRef<'p'>;
type ListProps = ComponentPropsWithoutRef<'ul'>;
type OrderedListProps = ComponentPropsWithoutRef<'ol'>;
type ListItemProps = ComponentPropsWithoutRef<'li'>;
type AnchorProps = ComponentPropsWithoutRef<'a'>;
type BlockquoteProps = ComponentPropsWithoutRef<'blockquote'>;
type TableProps = ComponentPropsWithoutRef<'table'>;
type TableCellProps = ComponentPropsWithoutRef<'th'>;
type TableDataCellProps = ComponentPropsWithoutRef<'td'>;

// ── Tool Call Details Popup ─────────────────────────────────────────

const ToolCallDetailsPopup: React.FC<{ calls: AiToolCallDetail[]; onClose: () => void }> = ({ calls, onClose }) => {
  const [copyState, setCopyState] = useState<'idle' | 'copied'>('idle');

  const handleCopyAll = async () => {
    const text = calls
      .map((call) => `## ${call.name}\n\nArguments:\n${call.arguments}\n\nOutput:\n${call.output}`)
      .join('\n\n---\n\n');
    const ok = await copyText(text);
    if (ok) {
      setCopyState('copied');
      setTimeout(() => setCopyState('idle'), 2000);
    }
  };

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/50 p-4"
      onClick={onClose}
      role="dialog"
      aria-modal="true"
      aria-label="Tool call details"
    >
      <div
        className="max-h-[80vh] w-full max-w-2xl overflow-hidden rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] shadow-2xl"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between border-b border-[var(--color-bg-tertiary)] px-4 py-3">
          <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">
            Tool Calls ({calls.length})
          </h3>
          <div className="flex items-center gap-2">
            <button
              type="button"
              onClick={() => { void handleCopyAll(); }}
              className="rounded-md border border-[var(--color-bg-tertiary)] px-2 py-1 text-[10px] font-medium text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)]"
              title="Copy all tool call details"
            >
              {copyState === 'copied' ? 'Copied' : 'Copy all'}
            </button>
            <button
              type="button"
              onClick={onClose}
              className="rounded-md px-2 py-1 text-[10px] font-medium text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)]"
            >
              Close
            </button>
          </div>
        </div>
        <div className="max-h-[calc(80vh-60px)] overflow-y-auto p-4">
          {calls.map((call, index) => (
            <div
              key={`${call.name}-${index}`}
              className="mb-3 overflow-hidden rounded-lg border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-secondary)]"
            >
              <div className="flex items-center justify-between border-b border-[var(--color-bg-tertiary)] px-3 py-1.5">
                <span className="text-[11px] font-semibold text-[var(--color-chat-tool-text)]">{call.name}</span>
                {call.outputTruncated && (
                  <span className="text-[9px] uppercase tracking-wide text-[var(--color-text-secondary)]">output truncated</span>
                )}
              </div>
              <div className="px-3 py-2">
                <p className="mb-1 text-[9px] font-medium uppercase tracking-[0.14em] text-[var(--color-text-secondary)]">Arguments</p>
                <pre className="mb-2 overflow-x-auto rounded bg-[var(--color-bg-primary)] p-2 font-mono text-[10px] leading-5 text-[var(--color-text-primary)]">
                  {call.arguments}
                </pre>
                <p className="mb-1 text-[9px] font-medium uppercase tracking-[0.14em] text-[var(--color-text-secondary)]">Output</p>
                <pre className="max-h-48 overflow-y-auto whitespace-pre-wrap rounded bg-[var(--color-bg-primary)] p-2 font-mono text-[10px] leading-5 text-[var(--color-text-primary)]">
                  {call.output || '(no output)'}
                </pre>
              </div>
            </div>
          ))}
        </div>
      </div>
    </div>
  );
};

// ── Component ───────────────────────────────────────────────────────

const ChatMessageList: React.FC<ChatMessageListProps> = ({
  messages,
  loading,
  progress,
  error,
  onRetry,
  activeFile,
  onReviewPrinterMemory,
  onEditMessage,
  editRowsFor,
  streamingEditRows,
  messagesEndRef,
}) => {
  const [toolDetailsMessageIndex, setToolDetailsMessageIndex] = useState<number | null>(null);
  // Progress strip fold state (Phase 6.5.4). Open while running — the
  // whole point is not being silent during long tool chains — with a
  // collapse affordance for users who don't want it. Never persists:
  // the strip unmounts when the answer lands (never-final law).
  const [progressCollapsed, setProgressCollapsed] = useState(false);
  const [editMessageIndex, setEditMessageIndex] = useState<number | null>(null);
  const [editDraft, setEditDraft] = useState('');
  const [copyState, setCopyState] = useState<Record<number, 'idle' | 'copied' | 'error'>>({});
  const activeToolDetails = toolDetailsMessageIndex !== null
    ? (messages[toolDetailsMessageIndex]?.toolCalls ?? null)
    : null;
  if (messages.length === 0 && !loading && !error) {
    return (
      <div className="flex items-center justify-center h-full text-[var(--color-text-secondary)]">
        <div className="text-center">
          <p className="text-xs">Ask a question about your Klipper configuration!</p>
        </div>
      </div>
    );
  }

  return (
    <>
      {messages.map((msg, i) => {
        if (msg.role === 'user' && msg.hiddenFromUser) return null;

        const hasPrinterMemBlock = msg.role === 'assistant' && hasPrinterMemoryBlock(msg.content);

        return (
          <React.Fragment key={i}>
          {/* This reply's edits, before the reply itself. */}
          {msg.role === 'assistant' && editRowsFor ? editRowsFor(msg) : null}
          <div className={`mb-2 ${msg.role === 'user' ? 'text-right' : 'text-left'}`}>
            <div
              className={`inline-block max-w-[80%] px-3 py-2 rounded-lg text-xs leading-6 ${
                msg.role === 'user'
                  ? 'bg-[var(--color-accent)] text-white'
                  : 'bg-[var(--color-bg-primary)] text-[var(--color-text-primary)] border border-[var(--color-bg-tertiary)]'
              }`}
              style={{ wordBreak: 'break-word' }}
            >
              {msg.steer && (
                <div className="mb-1 text-[9px] uppercase tracking-[0.14em] text-white/70">
                  steered the running reply
                </div>
              )}
              {editMessageIndex === i ? (
                <div>
                  <textarea
                    value={editDraft}
                    onChange={(e) => setEditDraft(e.target.value)}
                    rows={4}
                    className="w-full rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-2 py-1.5 text-xs text-[var(--color-text-primary)] focus:border-[var(--color-accent)] focus:outline-none"
                    autoFocus
                    aria-label="Edit message"
                  />
                  <div className="mt-2 flex flex-wrap justify-end gap-2">
                    <button
                      type="button"
                      onClick={() => { setEditMessageIndex(null); setEditDraft(''); }}
                      className="rounded-md px-2 py-1 text-[10px] font-medium text-[var(--color-text-secondary)] transition-colors hover:text-[var(--color-text-primary)]"
                    >
                      Cancel
                    </button>
                    <button
                      type="button"
                      onClick={() => {
                        const nextText = editDraft.trim();
                        if (nextText && onEditMessage) {
                          onEditMessage(i, nextText);
                        }
                        setEditMessageIndex(null);
                        setEditDraft('');
                      }}
                      className="rounded-md bg-[var(--color-accent)] px-2.5 py-1 text-[10px] font-medium text-white transition-opacity hover:opacity-90"
                    >
                      Save and Regenerate
                    </button>
                  </div>
                </div>
              ) : msg.role === 'assistant' ? (
                <ReactMarkdown
                  remarkPlugins={[remarkMath, remarkGfm]}
                  rehypePlugins={[rehypeKatex]}
                  components={{
                    p: ({ children }: ParagraphProps) => <p className="mb-2 last:mb-0">{children}</p>,
                    ul: ({ children }: ListProps) => <ul className="mb-2 list-disc pl-5 last:mb-0">{children}</ul>,
                    ol: ({ children }: OrderedListProps) => <ol className="mb-2 list-decimal pl-5 last:mb-0">{children}</ol>,
                    li: ({ children }: ListItemProps) => <li className="mb-1 last:mb-0">{children}</li>,
                    a: ({ children, href }: AnchorProps) => (
                      <a className="text-[var(--color-accent)] underline" href={href} target="_blank" rel="noreferrer">
                        {children}
                      </a>
                    ),
                    blockquote: ({ children }: BlockquoteProps) => (
                      <blockquote className="my-2 border-l-2 border-[var(--color-bg-tertiary)] pl-3 text-[var(--color-text-secondary)]">
                        {children}
                      </blockquote>
                    ),
                    table: ({ children }: TableProps) => (
                      <div className="my-2 overflow-x-auto">
                        <table className="min-w-full border-collapse text-left text-[11px]">{children}</table>
                      </div>
                    ),
                    th: ({ children }: TableCellProps) => (
                      <th className="border border-[var(--color-bg-tertiary)] px-2 py-1 font-semibold">{children}</th>
                    ),
                    td: ({ children }: TableDataCellProps) => (
                      <td className="border border-[var(--color-bg-tertiary)] px-2 py-1 align-top">{children}</td>
                    ),
                    // MarkdownCode renders its own <pre> inside a styled wrapper
                    // div. Drop react-markdown's default <pre> wrapper so the
                    // code block is not nested inside invalid HTML
                    // (<pre><div>…<pre>), which lets long lines push outside
                    // the bubble instead of scrolling.
                    pre: ({ children }: ComponentPropsWithoutRef<'pre'>) => <>{children}</>,
                    code: MarkdownCode,
                  }}
                >
                  {fenceUnfencedMiniDiffs(msg.content)}
                </ReactMarkdown>
              ) : (
                <div style={{ whiteSpace: 'pre-wrap' }}>{msg.content}</div>
              )}



              {/* MCP tool names badge */}
              {editMessageIndex !== i && msg.role === 'assistant' && Array.isArray(msg.mcpToolNames) && msg.mcpToolNames.length > 0 && (
                <div className="mt-3 flex flex-wrap gap-2">
                  <button
                    type="button"
                    onClick={() => {
                      if (Array.isArray(msg.toolCalls) && msg.toolCalls.length > 0) {
                        setToolDetailsMessageIndex(i);
                      }
                    }}
                    disabled={!Array.isArray(msg.toolCalls) || msg.toolCalls.length === 0}
                    className={`inline-flex items-center gap-1 rounded-full border border-[var(--color-chat-tool-surface)]/30 bg-[var(--color-chat-tool-surface)]/10 px-2 py-1 text-[10px] font-medium text-[var(--color-chat-tool-text)] ${
                      Array.isArray(msg.toolCalls) && msg.toolCalls.length > 0
                        ? 'cursor-pointer transition-colors hover:bg-[var(--color-chat-tool-surface)]/20'
                        : 'cursor-default'
                    }`}
                    title={
                      Array.isArray(msg.toolCalls) && msg.toolCalls.length > 0
                        ? `Show details for ${msg.toolCalls.length} tool call(s)`
                        : `The assistant used MCP tools from the application to answer this: ${msg.mcpToolNames.join(', ')}`
                    }
                  >
                    Tools: {msg.mcpToolNames.join(', ')}
                    {Array.isArray(msg.toolCalls) && msg.toolCalls.length > 0 && (
                      <span className="opacity-70" aria-hidden="true">›</span>
                    )}
                  </button>
                </div>
              )}

              {/* Auto-repair / retry / re-prompt footer */}
              {editMessageIndex !== i && (() => {
                const retryCount = msg.retryCount ?? 0;
                const repromptCount = msg.repromptCount ?? 0;
                if (msg.role !== 'assistant' || retryCount + repromptCount === 0) return null;
                const parts: string[] = [];
                if (retryCount > 0) parts.push(`Retried ${retryCount}×`);
                if (repromptCount > 0) parts.push(`Re-prompted ${repromptCount}×`);
                return (
                  <div className="mt-2 flex flex-wrap gap-2">
                    <span
                      className="inline-flex items-center rounded-full border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 px-2 py-1 text-[10px] font-medium text-[var(--color-danger-text-soft)]"
                      title="The app auto-repaired the draft and/or the model needed retries before this reply was accepted"
                    >
                      {parts.join(' · ')}
                    </span>
                  </div>
                );
              })()}

              {/* Action buttons row */}
              {editMessageIndex !== i && (
                <div className="mt-3 flex flex-wrap items-center justify-end gap-1">
                  {/* Edit message (user messages only) */}
                  {msg.role === 'user' && !loading && onEditMessage && (
                    <button
                      type="button"
                      onClick={() => {
                        setEditMessageIndex(i);
                        setEditDraft(msg.content);
                      }}
                      className="rounded p-1 text-white/70 transition-colors hover:bg-white/15 hover:text-white"
                      aria-label="Edit message and regenerate reply"
                      title="Edit the message and regenerate the reply"
                    >
                      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                        <path d="M11.3 2.7l2 2L6 12l-3 1 1-3 7.3-7.3z" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" strokeLinejoin="round" />
                        <path d="M9.5 4.5l2 2" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
                      </svg>
                    </button>
                  )}

                  {/* Context chip: this reply's context use, left of Copy so
                      the reading order stays "what did it cost" → "take it". */}
                  {msg.role === 'assistant' && msg.contextUsage && (
                    <ContextChip
                      usage={msg.contextUsage}
                      toolCalls={Array.isArray(msg.toolCalls) ? msg.toolCalls.length : 0}
                    />
                  )}

                  {/* Copy raw markdown */}
                  <button
                    type="button"
                    onClick={() => {
                      void (async () => {
                        const ok = await copyText(msg.content);
                        setCopyState((prev) => ({
                          ...prev,
                          [i]: ok ? 'copied' : 'error',
                        }));
                        if (ok) {
                          setTimeout(() => {
                            setCopyState((prev) => ({ ...prev, [i]: 'idle' }));
                          }, 2000);
                        }
                      })();
                    }}
                    className={`rounded p-1 transition-colors ${
                      msg.role === 'user'
                        ? 'text-white/70 hover:bg-white/15 hover:text-white'
                        : 'text-[var(--color-text-secondary)] hover:bg-[var(--color-bg-tertiary)] hover:text-[var(--color-text-primary)]'
                    }`}
                    aria-label={copyState[i] === 'copied' ? 'Copied' : copyState[i] === 'error' ? 'Copy failed' : 'Copy raw markdown'}
                    title={copyState[i] === 'copied' ? 'Copied' : copyState[i] === 'error' ? 'Copy failed' : 'Copy the raw markdown content'}
                  >
                    {copyState[i] === 'copied' ? (
                      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                        <path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                      </svg>
                    ) : (
                      <svg width="14" height="14" viewBox="0 0 16 16" fill="none" aria-hidden="true">
                        <rect x="5" y="3" width="8" height="10" rx="1.5" stroke="currentColor" strokeWidth="1.2" />
                        <path d="M3.5 10.5H3A1.5 1.5 0 011.5 9V3A1.5 1.5 0 013 1.5h6A1.5 1.5 0 0110.5 3v0.5" stroke="currentColor" strokeWidth="1.2" strokeLinecap="round" />
                      </svg>
                    )}
                  </button>

                  {/* Review Printer Memory button */}
                  {msg.role === 'assistant' && hasPrinterMemBlock && (
                    <button
                      onClick={() => onReviewPrinterMemory(msg.content)}
                      className="rounded-md border border-[var(--color-bg-tertiary)] px-2 py-1 text-[10px] font-medium text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-info)] hover:text-[var(--color-info-text)]"
                      title="Review proposed printer memory changes"
                    >
                      Review Printer Memory
                    </button>
                  )}
                </div>
              )}
            </div>
          </div>
          </React.Fragment>
        );
      })}

      {/* The reply still in flight: its edits, before the pending bubble. */}
      {loading ? streamingEditRows : null}

      {/* Loading indicator + mid-loop progress strip (Phase 6.5.4).
          The strip is visually subordinate (smaller, secondary text):
          local-model narration is low-certainty, and progress never
          implies more confidence than the loop actually has. Tool names
          accumulate across turns (deduped) with checkmarks for steps
          already past; the strip collapses to "▸ N steps". */}
      {loading && (
        <div className="text-left mb-2">
          <div className="inline-block px-3 py-2 rounded-lg text-xs bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]">
            <span className="inline-flex gap-0.5">
              <span className="animate-bounce">●</span>
              <span className="animate-bounce" style={{ animationDelay: '0.15s' }}>●</span>
              <span className="animate-bounce" style={{ animationDelay: '0.3s' }}>●</span>
            </span>
            {progress && progress.tools.length > 0 && (
              <div className="mt-1.5 border-t border-[var(--color-bg-tertiary)] pt-1.5">
                <button
                  type="button"
                  onClick={() => setProgressCollapsed((v) => !v)}
                  className="text-[10px] text-[var(--color-text-secondary)] hover:text-[var(--color-text-primary)] transition-colors"
                  title={progressCollapsed ? 'Show progress' : 'Hide progress'}
                >
                  {progressCollapsed ? progressCollapseLabel(progress) : '▾ working'}
                </button>
                {!progressCollapsed && (
                  <div className="mt-1 space-y-0.5">
                    {progress.narration && (
                      <p className="text-[10px] italic text-[var(--color-text-secondary)] leading-snug max-w-[420px]">
                        {progress.narration}
                      </p>
                    )}
                    <ul className="text-[10px] text-[var(--color-text-secondary)]">
                      {progress.tools.map((name) => (
                        <li key={name} className="flex items-center gap-1">
                          <span className="text-[var(--color-success)]/80">✓</span>
                          <code className="font-mono">{name}</code>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Error banner */}
      {error && (
        <div className="flex items-start gap-2 rounded-lg border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 px-3 py-2.5 mb-2">
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" className="mt-0.5 shrink-0 text-[var(--color-danger-text)]" aria-hidden="true">
            <circle cx="8" cy="8" r="6.5" stroke="currentColor" strokeWidth="1.3"/>
            <path d="M8 4.5v4M8 11v.5" stroke="currentColor" strokeWidth="1.3" strokeLinecap="round"/>
          </svg>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-medium text-[var(--color-danger-text)]">Request failed</p>
            <p className="mt-0.5 text-[10px] text-[var(--color-text-secondary)] leading-relaxed">{error}</p>
          </div>
          {onRetry && (
            <button
              type="button"
              onClick={onRetry}
              className="shrink-0 px-2.5 py-1 rounded text-[10px] font-medium bg-[var(--color-danger)]/20 text-[var(--color-danger-text)] hover:bg-[var(--color-danger)]/30 transition-colors"
              title="Resend the last question with the full conversation and config context"
            >
              Retry
            </button>
          )}
        </div>
      )}

      <div ref={messagesEndRef} />

      {activeToolDetails && (
        <ToolCallDetailsPopup
          calls={activeToolDetails}
          onClose={() => setToolDetailsMessageIndex(null)}
        />
      )}
    </>
  );
};

export default ChatMessageList;
