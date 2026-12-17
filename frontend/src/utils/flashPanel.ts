/**
 * Pure flash-panel logic extracted from FirmwareDialog.tsx.
 *
 * All functions here are side-effect free and unit-testable without React.
 * Keep this module free of component/UI dependencies — it only reads the
 * NativeFlash* API types and returns plain data.
 */
import type {
  NativeFlashDeviceCandidate,
  NativeFlashField,
  NativeFlashMethodCandidate,
  NativeFlashProfileAssignment,
  NativeFlashState,
} from '../services/api';

export const USB_ID_PATTERN = /^[0-9a-fA-F]{4}:[0-9a-fA-F]{4}$/;
export const CAN_UUID_PATTERN = /^(?:[A-Za-z0-9_-]+:)?[0-9a-fA-F]{12}$/;

/** The subset of FlashPanelState these resolution helpers depend on. */
export interface FlashPanelStateLike {
  flashMethod: string;
  flashDevice: string;
  flashState: NativeFlashState | null;
}

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function isFlashTargetKey(value: unknown): value is 'klipper' | 'katapult' {
  return value === 'klipper' || value === 'katapult';
}

export function normalizeProfileAssignments(assignments: NativeFlashProfileAssignment[]): NativeFlashProfileAssignment[] {
  const normalized: NativeFlashProfileAssignment[] = [];
  for (const assignment of assignments) {
    const symbol = assignment.symbol.trim();
    if (!symbol) {
      continue;
    }
    normalized.push({
      symbol,
      value: assignment.value,
    });
  }
  return normalized;
}

export function buildPanelAssignments(
  assignmentValues: Record<string, string>,
  knownFields: Record<string, NativeFlashField>,
  stickyAssignments: NativeFlashProfileAssignment[],
): Array<{ symbol: string; value: string }> {
  const merged = new Map<string, string>();
  for (const assignment of normalizeProfileAssignments(stickyAssignments)) {
    merged.set(assignment.symbol, assignment.value);
  }
  // CHOICE-EXCLUSIVITY law: a saved profile stores the =y of whichever
  // option of a choice was selected at save time. If that stale sibling
  // rides along in every payload, the server re-applies the profile's old
  // option each round and the panel snaps back to the profile's state the
  // moment the user changes a selection. So every option symbol of every
  // VISIBLE choice is stripped from the merged payload; the field pass
  // below re-adds exactly the current selection (and only after the sticky
  // bools, so dependents land on the newly selected subtree).
  for (const field of Object.values(knownFields)) {
    if (field.kind === 'choice') {
      for (const option of field.options || []) {
        merged.delete(option.symbol);
      }
    }
  }
  for (const assignment of buildAssignments(assignmentValues, knownFields)) {
    merged.set(assignment.symbol, assignment.value);
  }
  return Array.from(merged.entries()).map(([symbol, value]) => ({ symbol, value }));
}

export function flashMethodRecord(
  state: NativeFlashState | null,
  methodValue: string,
): NativeFlashMethodCandidate | null {
  if (!state || !methodValue) {
    return null;
  }
  return state.flash_method_candidates.find((candidate) => candidate.value === methodValue) || null;
}

export function resolveMethodDefaultDevice(state: NativeFlashState | null, methodValue: string): string {
  return flashMethodRecord(state, methodValue)?.default_device || state?.default_flash_device || '';
}

export function inferFlashMethodForDevice(value: string, state: NativeFlashState | null): string {
  const trimmedValue = value.trim();
  if (!state || !trimmedValue) {
    return '';
  }

  const exactCandidate = state.flash_device_candidates.find((candidate) => candidate.value === trimmedValue);
  if (exactCandidate?.preferred_flash_method && flashMethodRecord(state, exactCandidate.preferred_flash_method)) {
    return exactCandidate.preferred_flash_method;
  }

  const supportedMethods = new Set(state.flash_method_candidates.map((candidate) => candidate.value));
  if (CAN_UUID_PATTERN.test(trimmedValue) && supportedMethods.has('flashtool')) {
    return 'flashtool';
  }
  if (trimmedValue.startsWith('/dev/')) {
    if (supportedMethods.has('flashtool')) {
      return 'flashtool';
    }
    if (supportedMethods.has('make_flash')) {
      return 'make_flash';
    }
  }
  if (trimmedValue === 'first' && supportedMethods.has('make_flash')) {
    return 'make_flash';
  }
  if (USB_ID_PATTERN.test(trimmedValue)) {
    if (supportedMethods.has('dfu_util')) {
      return 'dfu_util';
    }
    if (supportedMethods.has('make_flash')) {
      return 'make_flash';
    }
  }
  return '';
}

export function resolveFlashMethod(previous: FlashPanelStateLike, nextState: NativeFlashState, resetToDefault: boolean): string {
  const currentDefault = previous.flashState?.default_flash_method || '';
  const nextDefault = nextState.default_flash_method || '';
  if (resetToDefault) {
    if (previous.flashMethod && previous.flashMethod !== currentDefault) {
      return previous.flashMethod;
    }
    return nextDefault;
  }
  if (!previous.flashMethod || previous.flashMethod === currentDefault) {
    return nextDefault;
  }
  return previous.flashMethod;
}

export function cloneField(field: NativeFlashField): NativeFlashField {
  return {
    ...field,
    menu_path: [...field.menu_path],
    assignable: [...field.assignable],
    options: field.options?.map((option) => ({ ...option })),
  };
}

export function cloneFields(fields: NativeFlashField[]): NativeFlashField[] {
  return fields.map(cloneField);
}

export function fieldRecord(fields: NativeFlashField[]): Record<string, NativeFlashField> {
  const result: Record<string, NativeFlashField> = {};
  for (const field of fields) {
    result[field.id] = cloneField(field);
  }
  return result;
}

export function fieldAssignments(fields: NativeFlashField[]): Record<string, string> {
  const result: Record<string, string> = {};
  for (const field of fields) {
    result[field.id] = field.value;
  }
  return result;
}

export function buildAssignments(
  assignmentValues: Record<string, string>,
  knownFields: Record<string, NativeFlashField>,
): Array<{ symbol: string; value: string }> {
  const assignments: Array<{ symbol: string; value: string }> = [];
  for (const [fieldId, value] of Object.entries(assignmentValues)) {
    const field = knownFields[fieldId];
    if (!field) {
      continue;
    }
    if (field.kind === 'choice') {
      if (value) {
        assignments.push({ symbol: value, value: 'y' });
      }
      continue;
    }
    if (field.symbol) {
      assignments.push({ symbol: field.symbol, value });
    }
  }
  return assignments;
}

export function applyFieldValue(fields: NativeFlashField[], fieldId: string, value: string): NativeFlashField[] {
  return fields.map((field) => {
    if (field.id !== fieldId) {
      return field;
    }
    if (field.kind === 'choice') {
      return {
        ...field,
        value,
        options: field.options?.map((option) => ({
          ...option,
          selected: option.symbol === value,
        })),
      };
    }
    return {
      ...field,
      value,
    };
  });
}

export function formatBytes(size: number): string {
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / (1024 * 1024)).toFixed(2)} MB`;
}

export function formatModified(timestamp: number): string {
  return new Date(timestamp * 1000).toLocaleString();
}

/** Merge static (config-driven) candidates with dynamically scanned ones, deduplicating by value. */
export function mergeDeviceCandidates(
  staticCandidates: NativeFlashDeviceCandidate[],
  scannedCandidates: NativeFlashDeviceCandidate[],
): NativeFlashDeviceCandidate[] {
  const seen = new Set(staticCandidates.map((c) => c.value));
  const extras = scannedCandidates.filter((c) => !seen.has(c.value));
  return [...staticCandidates, ...extras];
}

export function resolveFlashDevice(
  previous: FlashPanelStateLike,
  nextState: NativeFlashState,
  nextMethod: string,
  resetToDefault: boolean,
): string {
  const currentMethod = previous.flashMethod || previous.flashState?.default_flash_method || '';
  const currentDefault = resolveMethodDefaultDevice(previous.flashState, currentMethod);
  const nextDefault = resolveMethodDefaultDevice(nextState, nextMethod);
  if (resetToDefault) {
    if (previous.flashDevice && previous.flashDevice !== currentDefault) {
      return previous.flashDevice;
    }
    return nextDefault;
  }
  if (!previous.flashDevice || previous.flashDevice === currentDefault) {
    return nextDefault;
  }
  return previous.flashDevice;
}

export function groupedFields(fields: NativeFlashField[]): Map<string, NativeFlashField[]> {
  const groups = new Map<string, NativeFlashField[]>();
  for (const field of fields) {
    const name = field.menu_path.length > 0 ? field.menu_path.join(' / ') : 'General';
    const existing = groups.get(name);
    if (existing) {
      existing.push(field);
    } else {
      groups.set(name, [field]);
    }
  }
  return groups;
}

/**
 * True only for statuses that mutate real state or run long commands. Preview
 * (a read-only refresh) is deliberately NOT busy, so Save/Load/Method/Device
 * stay live while a preview is in flight.
 */
export function isBusyStatus(status: string): boolean {
  return status === 'saving' || status === 'building' || status === 'flashing';
}

/** Terminal flash/build outcome label derived from the last command result. */
export function flashOutcomeLabel(
  status: string,
  commandResult: { success: boolean } | null,
): 'idle' | 'building' | 'flashing' | 'failed' | 'succeeded' {
  if (status === 'building') {
    return 'building';
  }
  if (status === 'flashing') {
    return 'flashing';
  }
  if (commandResult !== null) {
    return commandResult.success ? 'succeeded' : 'failed';
  }
  return 'idle';
}

/**
 * Small display chip describing which application a detected device is
 * running right now. Display-only (plan decision D6): the scan cache is
 * 30 s stale by build time, so this must never drive command selection —
 * unknown mode returns null and the row renders without a chip.
 */
export function flashModeChip(
  candidate: { mode?: 'app' | 'bootloader' } | null | undefined,
): { label: string; tone: string } | null {
  const mode = candidate?.mode;
  if (mode === 'app') {
    return { label: 'running klipper', tone: 'text-[var(--color-text-secondary)]' };
  }
  if (mode === 'bootloader') {
    return { label: 'in bootloader', tone: 'text-[var(--color-warning-text-soft)]' };
  }
  return null;
}

/**
 * True when a CAN flash is about to be attempted on a node that is not
 * already in its bootloader — flashing over CAN requires Katapult on the
 * board. Serial candidates deliberately get NO notice: mode=app only says
 * what is RUNNING (a board with Katapult still enumerates as usb-Klipper_*
 * while Klipper runs), so "app ⇒ no Katapult" would be false advice.
 */
export function flashNeedsKatapultNotice(
  candidate: { transport?: string; mode?: 'app' | 'bootloader' } | null | undefined,
  deviceValue = '',
): boolean {
  if (candidate) {
    return candidate.transport === 'can_uuid' && candidate.mode !== 'bootloader';
  }
  // A typed/pasted device never equals a scanned candidate value, so match
  // on the device STRING instead: CAN candidates are bare 12-hex UUIDs, and
  // an interface-qualified 'can<i>:<uuid>' spelling also counts. Mode is
  // unknowable here, and showing the notice when unsure is the honest
  // direction. Serial strings stay silent for the false-advice reason above.
  return CAN_UUID_PATTERN.test(deviceValue.trim());
}

/**
 * True when the printer's active state could NOT be read and the flash must
 * stop for an explicit Proceed/Cancel confirmation. 'printing' needs no
 * notice (the backend hard-blocks it); 'ok'/absent (older backend) passes.
 */
export function flashPrintGuardNotice(
  printGuard: string | null | undefined,
): boolean {
  return printGuard === 'unreadable';
}

/**
 * B-L1 (PR #55 round 2): the flash-state GET is the only payload that
 * carries print_guard (opt-in — preview/save never pay a Moonraker round
 * trip). A later preview/save payload must not silently DROP the guard and
 * turn the dialog's Proceed/Cancel confirmation back into a plain Flash
 * button: carry the last observed value forward when the new payload lacks
 * the key. A payload that DOES carry the key always wins (fresh truth).
 */
export function carryForwardPrintGuard(
  previous: NativeFlashState | null | undefined,
  result: NativeFlashState,
): NativeFlashState {
  if (result.print_guard !== undefined || previous?.print_guard === undefined) {
    return result;
  }
  return { ...result, print_guard: previous.print_guard };
}

/**
 * Orders preview responses against mutations (save/build/flash/checkout
 * changes). A preview captures the current epoch when it starts; if any
 * mutation lands before the response arrives, the epoch is bumped and the
 * preview result must be dropped — otherwise a slow preview could land after
 * Save/Build and re-mark the panel dirty with pre-mutation fields.
 */
export class PreviewEpoch {
  private epoch = 0;

  /** Call at the start of any mutation. Returns the new epoch. */
  beginMutation(): number {
    this.epoch += 1;
    return this.epoch;
  }

  /** Capture the current epoch when starting a read-only preview. */
  get current(): number {
    return this.epoch;
  }

  /** True when a capture predates the latest mutation (result is stale). */
  isStale(captured: number): boolean {
    return captured < this.epoch;
  }
}
