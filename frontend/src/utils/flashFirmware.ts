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
 * - the button helpers return COLOUR TOKENS ONLY (mirrors
 *   saveButtonClass.ts): each caller keeps its structural classes and its
 *   disabled arm — appending here must never drop them.
 */
import type { FirmwareBoardRow, FirmwareStatusPayload, FlashTargetKey, NativeFlashDeviceCandidate } from '../services/api';
import { normalizeDeviceKey } from './flashWizard';

type FirmwareSeverity = FirmwareBoardRow['severity'];

// The same palette saveButtonClass.ts established for the Save button —
// colour tokens only, no structural or disabled: classes.
const BUTTON_COLORS: Record<FirmwareSeverity, string> = {
  // green is deliberately unreachable from getFirmwareStatusButtonClass
  // (up-to-date paints neutral); the entry is a frozen palette reference
  // keeping Record exhaustiveness — do not re-wire a caller to it.
  green: 'bg-[var(--color-success-strong)] text-white hover:bg-[var(--color-success-hover)]',
  yellow: 'bg-[var(--color-warning)] text-[var(--color-on-warning)] hover:opacity-90',
  red: 'bg-[var(--color-danger-strong)] text-white hover:bg-[var(--color-danger-hover)]',
  neutral: 'bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]',
};

/**
 * The toolbar Flash button's status colour — the SAVE button's vocabulary
 * (grey = nothing to report, yellow = warning, red = error), shared through
 * the same BUTTON_COLORS map so the two buttons can never drift on the
 * states they share. One deliberate asymmetry: 'green' (everything up to
 * date) paints NEUTRAL, not the Save button's dirty-green — the Save green
 * means "there is something to save", while "all boards current" means
 * exactly the opposite, and an actionable green on a no-op invites a click
 * that has nothing to do. Colour tokens only; the toolbar owns
 * structure/disabled.
 */
export function getFirmwareStatusButtonClass(severity: FirmwareSeverity | null): string {
  if (!severity || severity === 'green') return BUTTON_COLORS.neutral;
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
 * The toolbar button's severity: worst of the two panels' payload
 * severities (red > yellow > green > neutral). Severity is the ONLY
 * input — a degraded probe reads neutral backend-side and ranks lowest,
 * so a panel with no facts never drowns one with facts, and `stale` (a
 * slice tag that never edits the payload — wizardStore law) can never
 * repaint the button: freshness belongs to the wizard's callouts.
 */
export function firmwareToolbarSeverity(
  klipper: FirmwareStatusPayload | null,
  katapult: FirmwareStatusPayload | null,
): FirmwareSeverity | null {
  const rank: Record<FirmwareSeverity, number> = { neutral: 0, green: 1, yellow: 2, red: 3 };
  let worst: FirmwareSeverity | null = null;
  for (const payload of [klipper, katapult]) {
    if (!payload) {
      continue;
    }
    if (worst === null || rank[payload.severity] > rank[worst]) {
      worst = payload.severity;
    }
  }
  return worst;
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

/** Device-step WAIT law: candidate cards hold back until the version
 *  verdicts SETTLE — a resolved payload or an honest error (an error
 *  settles: the check ran and failed, so cards show with silent
 *  verdicts rather than hide behind it, per the profiles-await idiom).
 *  First-paint only — the fetch RETAINS the payload while refetching
 *  and the stale mark keeps it too, so refreshes never re-hold. */
export function firmwareVerdictsPending(
  slice: { payload: FirmwareStatusPayload | null; error: string | null; loading?: boolean; stale?: boolean },
): boolean {
  return slice.payload === null && slice.error === null;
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
 * Same candidate law for the toolbar's BOOT probe, which holds raw scan
 * responses instead of panel state: dedupe device strings across the two
 * targets on the normalized key, drop blanks, and let a failed scan
 * contribute nothing. Static candidates stay excluded for the firmware-
 * candidateValues law's reason (keywords are not detected hardware).
 */
export function firmwareCandidateValuesFromScans(
  responses: Array<{ candidates: NativeFlashDeviceCandidate[] } | null | undefined>,
): string[] {
  const seen = new Set<string>();
  const values: string[] = [];
  for (const response of responses) {
    for (const candidate of response?.candidates ?? []) {
      const key = normalizeDeviceKey(candidate.value);
      if (key && !seen.has(key)) {
        seen.add(key);
        values.push(candidate.value);
      }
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
