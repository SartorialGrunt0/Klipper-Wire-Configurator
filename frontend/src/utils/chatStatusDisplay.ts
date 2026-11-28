/**
 * Shared display mapping for the background chat-status signal (aiStore
 * `chatStatus`). Two surfaces render it: the toolbar AI Chat button and the
 * text view's chat-dock fold button. The status is raised only while the
 * chat is NOT in front of the user (reply landed / edit awaiting a decision
 * / request failed while the modal is closed or the dock is folded), and
 * drops back to 'idle' the moment the chat becomes visible again.
 */

export type ChatStatus = 'idle' | 'success' | 'error' | 'awaiting';

/** True when the status carries an attention signal (anything but idle). */
export function chatStatusActive(status: ChatStatus): boolean {
  return status !== 'idle';
}

/** Filled-button classes for the toolbar AI Chat button and the text view's
 *  chat fold button, so both surfaces state the signal identically. */
export function chatStatusButtonClass(status: ChatStatus): string {
  return status === 'success' || status === 'awaiting'
    ? 'bg-[var(--color-success-strong)] text-white hover:bg-[var(--color-success-hover)]'
    : status === 'error'
      ? 'bg-[var(--color-danger-strong)] text-white hover:bg-[var(--color-danger-hover)]'
      : '';
}

/**
 * Tooltip for a status-bearing control. `closedLabel` is the surface's own
 * base title shown while idle ("AI Chat", "Hide the AI chat", ...).
 */
export function chatStatusTitle(status: ChatStatus, closedLabel: string): string {
  return status === 'success' ? 'AI Chat — response ready'
    : status === 'awaiting' ? 'AI Chat — an edit needs your decision'
      : status === 'error' ? 'AI Chat — last request failed'
        : closedLabel;
}
