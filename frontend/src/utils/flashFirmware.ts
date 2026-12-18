/**
 * Firmware-version helpers for the flash wizard — PURE half (plan Task 2.1).
 *
 * Mirrors the backend law in services/firmware_status.py:
 * - verdict is the SINGLE enum up_to_date|differs|unknown — the payload
 *   carries no ordering, so no label here may ever say newer/older/
 *   behind/ahead: a differing board is only ever asked to "sync board to
 *   host version <X>" (directionally true — the flash makes
 *   mcu_version == host software_version either way);
 * - D7: an unresolvable version shows NOTHING version-wise;
 * - getFlashButtonClass returns COLOUR TOKENS ONLY (mirrors
 *   saveButtonClass.ts): the caller keeps its structural classes and its
 *   disabled arm — appending here must never drop them.
 */
import type { FirmwareBoardRow, FirmwareStatusPayload, FlashTargetKey, NativeFlashDeviceCandidate } from '../services/api';
import { normalizeDeviceKey } from './flashWizard';

type FirmwareVerdict = FirmwareBoardRow['verdict'];
type FirmwareSeverity = FirmwareBoardRow['severity'];

// The same palette saveButtonClass.ts established for the Save button —
// colour tokens only, no structural or disabled: classes.
const BUTTON_COLORS: Record<FirmwareSeverity, string> = {
  green: 'bg-[var(--color-success-strong)] text-white hover:bg-[var(--color-success-hover)]',
  yellow: 'bg-[var(--color-warning)] text-[var(--color-on-warning)] hover:opacity-90',
  red: 'bg-[var(--color-danger-strong)] text-white hover:bg-[var(--color-danger-hover)]',
  neutral: 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]',
};

/**
 * Flash-button colour from the board row's severity. `verdict` is part of
 * the plan's call signature but colours nothing: the severity law already
 * encodes it (a `differs` row can never carry `green`, and while klippy
 * is down nothing greens at all). Kept in the signature so call sites read
 * as the law they implement.
 */
export function getFlashButtonClass(
  _verdict: FirmwareVerdict | null,
  severity: FirmwareSeverity,
): string {
  return BUTTON_COLORS[severity] || BUTTON_COLORS.neutral;
}

/** The board's flashed version when it RESOLVED; '' for unknown (D7 —
 *  showing nothing is honest, a defaulted claim is not). */
export function deviceVersionLabel(board: FirmwareBoardRow): string {
  return board.verdict === 'unknown' ? '' : board.mcu_version;
}

/** The one affordance a `differs` row earns — labelled sync-to-HOST,
 *  never behind/ahead (the payload carries no ordering). */
export function syncAffordanceLabel(board: FirmwareBoardRow, hostVersion: string): string {
  if (board.verdict !== 'differs') {
    return '';
  }
  return hostVersion ? `sync board to host version ${hostVersion}` : 'sync board to host';
}

/** Card chip in the flashModeChip idiom: null = render nothing (unknown /
 *  neutral-and-versionless), otherwise a label + a soft tone class. */
export function boardStatusChip(
  board: FirmwareBoardRow,
): { label: string; tone: string } | null {
  if (board.severity === 'red') {
    return board.note === 'unresponsive'
      ? { label: 'not responding', tone: 'text-[var(--color-danger-strong)]' }
      : { label: 'version mismatch', tone: 'text-[var(--color-danger-strong)]' };
  }
  if (board.severity === 'yellow') {
    return { label: 'reflash recommended', tone: 'text-[var(--color-warning-text-soft)]' };
  }
  if (board.severity === 'green') {
    return { label: 'up to date', tone: 'text-[var(--color-text-secondary)]' };
  }
  // neutral: version facts may still show, but they tint nothing.
  if (board.verdict === 'unknown') {
    return null;
  }
  return {
    label: board.verdict === 'up_to_date' ? 'up to date' : 'version mismatch',
    tone: 'text-[var(--color-text-secondary)]',
  };
}

/** True exactly when the row is flagged (red/yellow) — the card's warning/
 *  error label gate. Unknown/neutral rows never claim attention. */
export function deviceNeedsAttention(board: FirmwareBoardRow): boolean {
  return board.severity === 'red' || board.severity === 'yellow';
}

/**
 * The Flash button's severity — the severity law's CALL-SITE ordering:
 * 1. B-L1 first: an unreadable printer state labels the button Proceed
 *    and stays GREEN (the guard callout tells the story);
 * 2. a printer-global red outranks the selected board's row — klippy
 *    won't start is a printer fact even when the culprit is another
 *    board and THIS row reads neutral/up_to_date;
 * 3. otherwise the selected board's own severity rides, then the
 *    payload's; 4. no data at all keeps today's green (a check that
 *    never ran must not repaint the button).
 */
export function firmwareButtonSeverity(
  board: FirmwareBoardRow | null,
  payload: FirmwareStatusPayload | null,
  printGuardActive: boolean,
): FirmwareSeverity {
  if (printGuardActive) {
    return 'green';
  }
  if (payload?.severity === 'red') {
    return 'red';
  }
  return board?.severity ?? payload?.severity ?? 'green';
}

/**
 * The backend's culprit list uses klipper's SHORT MCU names
 * (mcu_name.split()[-1] — error_mcu.py). Users know boards by their
 * detected device string, so map each culprit to the row whose object
 * name's last token matches; an unmatched name stays the raw name
 * (never silently dropped).
 */
export function culpritDisplayNames(payload: FirmwareStatusPayload | null): string[] {
  if (!payload) {
    return [];
  }
  return payload.culprit.map((name) => {
    const row = payload.boards.find(
      (board) => board.mcu_name.split(/\s+/).filter(Boolean).pop() === name || board.mcu_name === name,
    );
    return row ? row.device : name;
  });
}

/** The board row for a card/device string — the join keys EXCLUSIVELY
 *  through normalizeDeviceKey (the CAN key mirror: a bare UUID ≡
 *  can0:<uuid>; a can1: spelling is a DIFFERENT device, per the
 *  multi-interface law). */
export function findBoardRow(
  payload: FirmwareStatusPayload | null,
  device: string,
): FirmwareBoardRow | null {
  if (!payload) {
    return null;
  }
  const key = normalizeDeviceKey(device);
  if (!key) {
    return null;
  }
  return payload.boards.find((board) => normalizeDeviceKey(board.device) === key) || null;
}

/** The device= payload for the firmware-status fetch: SCANNED candidate
 *  values from BOTH target panels, deduped on the normalized key (the
 *  backend folds spellings too, but never send the same board twice).
 *  Static flash_device_candidates are deliberately EXCLUDED — config
 *  keywords like uf2's 'first' are not detected hardware, and the route
 *  rows every candidate it receives, so a keyword would forge an
 *  unknown row. */
export function firmwareCandidateValues(
  panels: Record<FlashTargetKey, { scannedDeviceCandidates: NativeFlashDeviceCandidate[] }>,
): string[] {
  const seen = new Set<string>();
  const values: string[] = [];
  for (const candidate of [
    ...panels.klipper.scannedDeviceCandidates,
    ...panels.katapult.scannedDeviceCandidates,
  ]) {
    const key = normalizeDeviceKey(candidate.value);
    if (key && !seen.has(key)) {
      seen.add(key);
      values.push(candidate.value);
    }
  }
  return values;
}

/**
 * Post-flash klippy wait (plan refresh law): poll every 1 s, max 20 tries,
 * EARLY-EXIT on state==='error' (the version-driven severity + culprit can
 * render immediately — don't make the user wait out the budget), 'ready'
 * once klippy is back. `'exhausted'` tells the caller to keep the PREVIOUS
 * verdicts tagged stale with a manual Refresh — never flip to unknown.
 * A fetch that throws mid-restart counts as another not-ready try.
 */
export async function pollKlipperAfterFlash(
  fetchState: () => Promise<{ state: string }>,
  { intervalMs = 1000, maxTries = 20 }: { intervalMs?: number; maxTries?: number } = {},
): Promise<'ready' | 'error' | 'exhausted'> {
  for (let attempt = 0; attempt < maxTries; attempt += 1) {
    try {
      const status = await fetchState();
      if (status.state === 'ready') {
        return 'ready';
      }
      if (status.state === 'error') {
        return 'error';
      }
    } catch {
      // backend briefly unreachable while klippy restarts — keep polling
    }
    await new Promise((resolve) => setTimeout(resolve, intervalMs));
  }
  return 'exhausted';
}
