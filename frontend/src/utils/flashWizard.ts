/**
 * Guided flash wizard — pure logic (no React, no I/O).
 *
 * Command→step CLASSIFICATION deliberately lives backend-side
 * (services/flash_targets.py derive_flash_steps) so the legacy log-tail
 * view and the wizard can never disagree — this module only MAPS the
 * rows the runner already tracks and derives the display-only mirror
 * rows. Each function names the backend law it mirrors; change the
 * backend first, then this mirror.
 */
import { buildPanelAssignments } from './flashPanel';
import type {
  FlashTargetKey,
  NativeFlashArtifact,
  NativeFlashField,
  NativeFlashJobStatus,
  NativeFlashJobStep,
  NativeFlashProfileAssignment,
  NativeFlashProfileSummary,
} from '../services/api';

/**
 * Mirror of the backend `_CAN_UUID_RE` (services/flash_targets.py): an
 * optional word-char interface prefix, then a bare 12-hex UUID. The
 * capture groups are the whole point — the backend normalizer splits
 * them; a fold must not treat `/dev:something` as CAN.
 */
const CAN_KEY_MIRROR = /^(?:([A-Za-z0-9_-]+):)?([0-9a-fA-F]{12})$/;

/** One canonical spelling per device — mirrors backend
 *  normalize_flash_device_key (a bare CAN UUID ≡ can0:<uuid>, UUID half
 *  lowercased; everything else passes through trimmed). Profiles, alias
 *  lookups and profile matching ALL key through this or one board forks
 *  into two entries. */
export function normalizeDeviceKey(device: string): string {
  const value = String(device ?? '').trim();
  const match = CAN_KEY_MIRROR.exec(value);
  if (match) {
    return `${match[1] || 'can0'}:${match[2].toLowerCase()}`;
  }
  return value;
}

export type WizardStepId = 'device' | 'target' | 'params' | 'summary' | 'progress';

export interface WizardStep {
  id: WizardStepId;
  label: string;
  skipped: boolean;
  /** Why an auto-skip happened (roadmap renders the dim check). */
  auto?: 'klipper';
}

/** D5: the roadmap ALWAYS renders all five bubbles — skipped steps are
 * auto-completed checks, never hidden. */
export function planWizardSteps(facts: {
  katapultAvailable: boolean;
  hasProfileForDevice: boolean;
}): WizardStep[] {
  const target: WizardStep = { id: 'target', label: 'Target', skipped: !facts.katapultAvailable };
  if (!facts.katapultAvailable) {
    target.auto = 'klipper';
  }
  return [
    { id: 'device', label: 'Device', skipped: false },
    target,
    { id: 'params', label: 'Params', skipped: facts.hasProfileForDevice },
    { id: 'summary', label: 'Review', skipped: false },
    { id: 'progress', label: 'Build / Flash', skipped: false },
  ];
}

/** Profile match by device, key-normalized. A profile with an EMPTY
 * flash_device never matches a real device (and vice versa) — an
 * unconfigured profile must not adopt a random board. */
export function findProfileForDevice(
  profiles: NativeFlashProfileSummary[],
  device: string,
): NativeFlashProfileSummary | null {
  const key = normalizeDeviceKey(device);
  if (!key) {
    return null;
  }
  // The empty-device half of the law rides on normalization: key is
  // non-empty here, and normalizeDeviceKey('') is '' — a device-less
  // profile can never equal it (and an empty device early-returns above).
  return profiles.find((profile) => normalizeDeviceKey(profile.flash_device) === key) || null;
}

/** The DEVICE-LESS class (Cliff's device-less design): profiles whose
 *  flash_device is empty. Keyed by NAME, never auto-loaded by a device
 *  (findProfileForDevice excludes them by law), and surfaced in StepDevice
 *  as `<name> — Unknown` cards carrying the shared TrashIcon delete. */
export function devicelessProfiles(
  profiles: NativeFlashProfileSummary[],
): NativeFlashProfileSummary[] {
  return profiles.filter((profile) => profile.flash_device.trim() === '');
}

/** StepDevice card label for a device-less profile: `<name> — Unknown`.
 *  The device half reads Unknown because there IS no device — the
 *  profile's identity is its name alone. The em-dash matches
 *  formatDeviceLabel's `alias — device`. A blank name degrades to a bare
 *  Unknown; the Params name gate is what guarantees a real one. */
export function devicelessProfileLabel(name: string): string {
  const trimmed = name.trim();
  return trimmed ? `${trimmed} — Unknown` : 'Unknown';
}

/** The SAVED-BUT-UNDETECTED class (Cliff, trident dogfood): profiles
 *  keyed to a real device that the current scan does not list — an
 *  unplugged or powered-off board. Without this the profile is invisible
 *  AND undeletable on the Device step (detected cards come from the scan,
 *  the device-less list excludes a non-empty flash_device), which read to
 *  the user as "the profile disappeared" after a re-key. One entry per
 *  device key (the same first-match law findProfileForDevice applies —
 *  the server list is modified-desc, so the first is the newest), keys
 *  compared through normalizeDeviceKey so a bare CAN UUID ≡ can0:<uuid>.
 *  Device-less profiles are excluded — they are the NAME-keyed class. */
export function undetectedSavedProfiles(
  profiles: NativeFlashProfileSummary[],
  detectedKeys: Iterable<string>,
): NativeFlashProfileSummary[] {
  // Normalize the DETECTED side too: callers pass candidate values
  // whatever spelling the scan produced (a bare CAN UUID ≡ can0:<uuid>);
  // requiring them to pre-normalize is exactly how one board gets
  // double-listed as detected AND not-detected.
  const detected = new Set<string>();
  for (const value of detectedKeys) {
    detected.add(normalizeDeviceKey(value));
  }
  const seen = new Set<string>();
  const unique: NativeFlashProfileSummary[] = [];
  for (const profile of profiles) {
    const device = profile.flash_device.trim();
    if (!device) {
      continue;
    }
    const key = normalizeDeviceKey(device);
    if (detected.has(key) || seen.has(key)) {
      continue;
    }
    seen.add(key);
    unique.push(profile);
  }
  return unique;
}

/** What typing a device onto a device-less profile means:
 *    • nothing typed → 'no-device' (stay device-less; the Params name
 *      gate owns the save)
 *    • an existing profile already claims it → 'conflict' (two profiles
 *      would key ONE device — the popup lets Cliff pick the keeper and
 *      deletes the unpicked from disk)
 *    • otherwise → 'rekey' (write the device into the profile's
 *      flash_device; it auto-loads on the next detection)
 *  The profile being edited is device-less, so findProfileForDevice can
 *  never return it — any match is a genuine clash with ANOTHER profile. */
export function planDeviceAssignment(
  profiles: NativeFlashProfileSummary[],
  typedDevice: string,
): { kind: 'no-device' } | { kind: 'rekey' } | { kind: 'conflict'; conflict: NativeFlashProfileSummary } {
  if (!normalizeDeviceKey(typedDevice)) {
    return { kind: 'no-device' };
  }
  const conflict = findProfileForDevice(profiles, typedDevice);
  return conflict ? { kind: 'conflict', conflict } : { kind: 'rekey' };
}

export function formatDeviceLabel(device: string, alias?: string): string {
  const trimmedAlias = alias?.trim();
  return trimmedAlias ? `${trimmedAlias} — ${device}` : device;
}

/** Alias maps are keyed by normalizeDeviceKey(device) — store and read
 * sides both, so the PUT/GET spellings can never fork an entry. */
export function rememberAlias(
  store: Record<string, string>,
  device: string,
  alias: string,
): Record<string, string> {
  const trimmedAlias = alias.trim();
  const key = normalizeDeviceKey(device);
  if (!key || !trimmedAlias) {
    return store;
  }
  return { ...store, [key]: trimmedAlias };
}

export function aliasForDevice(store: Record<string, string>, device: string): string | undefined {
  return store[normalizeDeviceKey(device)];
}

/** BOARD-NAME UNIFICATION (Cliff, 2026-12-14): the device's alias and
 *  its flash-profile name are ONE concept — the params step's name
 *  field is the editor. When a profile matches the device and NO alias
 *  exists yet, the profile's name adopts into the alias map for
 *  DISPLAY (store-side only — persistence rides the explicit saves).
 *  An existing alias is never clobbered here; the on-save sync
 *  (planAliasSync) is what reconciles a renamed profile. A name that
 *  IS the raw device string is skipped — the `alias — device` label
 *  would read "X — X" and add nothing. */
export function adoptProfileAlias(
  store: Record<string, string>,
  device: string,
  matchedName: string | null,
): Record<string, string> {
  const key = normalizeDeviceKey(device);
  const name = matchedName?.trim();
  if (!key || !name || store[key] || name === device.trim()) {
    return store;
  }
  return { ...store, [key]: name };
}

/** Card-list half of the unification law: the Device step renders every
 *  DETECTED candidate, including boards the user never selects — so the
 *  setter-side adoptProfileAlias (which only ever sees the current
 *  selection) can never name them. Label a candidate directly from the
 *  live lists: the stored alias first (a typed name is never clobbered),
 *  then a matched profile's name, then nothing. Display-only — it writes
 *  no alias and touches no store. Same two guards as adoptProfileAlias:
 *  an empty device resolves to nothing (a device-less profile can never
 *  lend its name — the findProfileForDevice law), and a profile named
 *  with the raw device string is skipped so the label can't read "X — X". */
export function displayAliasForDevice(
  store: Record<string, string>,
  profiles: NativeFlashProfileSummary[],
  device: string,
): string | undefined {
  const key = normalizeDeviceKey(device);
  if (!key) {
    return undefined;
  }
  const alias = aliasForDevice(store, device)?.trim();
  if (alias) {
    return alias;
  }
  const name = findProfileForDevice(profiles, device)?.name?.trim();
  if (!name || name === device.trim()) {
    return undefined;
  }
  return name;
}

/** On-save half of the unification law: after the auto-save resolves
 *  the profile name, the alias follows it (so the device dropdown, the
 *  summary row, and the params header all show ONE name) unless the
 *  name is just the raw device string or already matches the stored
 *  alias. Returns the commit pair or null. */
export function planAliasSync(params: {
  currentAlias: string | undefined;
  name: string;
  device: string;
}): { device: string; alias: string } | null {
  const name = params.name.trim();
  const device = params.device.trim();
  if (!name || !device || name === device) {
    return null;
  }
  if (params.currentAlias?.trim() === name) {
    return null;
  }
  return { device, alias: name };
}

/** Auto-saved profile names dedupe `name`, `name (2)`, `name (3)`… —
 * profiles stay 1:1 with devices; a same-name DIFFERENT device never
 * gets silently overwritten. */
export function profileNameForDevice(existingNames: string[], baseName: string): string {
  const base = baseName.trim();
  const taken = new Set(existingNames);
  if (!taken.has(base)) {
    return base;
  }
  let suffix = 2;
  while (taken.has(`${base} (${suffix})`)) {
    suffix += 1;
  }
  return `${base} (${suffix})`;
}

/** Profile name for the wizard's silent auto-save when the params step
 *  exposes an EDITABLE name: a typed draft beats the matched profile's
 *  existing name, which beats the device/alias-derived base. The matched
 *  profile's own name is excluded from the dedupe set (editing without
 *  renaming must not bump a " (2)" suffix), while a draft colliding with
 *  ANY other profile dedupes instead of silently overwriting it — the
 *  same 1:1 law as profileNameForDevice, so the save never rides on a
 *  409-forced overwrite. Trim mirrors the backend's _normalize name
 *  (strip + reject blank); a blank base still yields "flash". */
export function resolveProfileSaveName(params: {
  existingNames: string[];
  matchedName: string | null;
  baseName: string;
  draftName?: string | null;
}): string {
  const taken = params.existingNames.filter((name) => name !== params.matchedName);
  const draft = params.draftName?.trim();
  const base = (draft || params.matchedName || params.baseName).trim() || 'flash';
  return profileNameForDevice(taken, base);
}

/** The flash wizard's save-path decision (W2 — two save laws, one fork).
 *
 *  DEVICE save: the profile is keyed by its DEVICE. Re-dedupe against the
 *  existing device profiles (resolveProfileSaveName), and when the name
 *  moves, the old-named file is deleted (D3 rename law).
 *
 *  DEVICE-LESS save (no device typed, or the user is editing a selected
 *  device-less profile — Cliff's device-less design): the profile is keyed
 *  by NAME. There is NO dedupe — saving onto the same name OVERWRITES it,
 *  it never grows a " (2)". A rename deletes the old-named file.
 *
 *  Re-key law: a typed device does NOT flip the branch while a device-less
 *  profile is selected — the device-less branch wins, so the save writes
 *  flash_device ONTO that profile (typing a device is the re-key intent).
 *
 *  Two round-2-review laws guard the device-less branch:
 *    • A-1: a name OWNED by a device-keyed profile is not this branch to
 *      overwrite — saving would blank that board's flash_device (D3).
 *      The plan is REFUSED (blockedByDevice) and nothing is written or
 *      deleted; the caller surfaces a rename prompt.
 *    • A-2: a re-key save (device typed) makes the profile device-KEYED —
 *      clearsSelection tells the caller to drop the device-less selection,
 *      or the next Device-Next would treat the edited profile as its OWN
 *      conflict and [Keep] would delete the config in hand.
 */
export function planProfileSave(params: {
  /** Existing profiles for the current target. */
  existing: NativeFlashProfileSummary[];
  /** The device string, typed or detected (empty = no device). */
  device: string;
  /** The device-less profile being edited, keyed by name (null = none). */
  selectedDevicelessName: string | null;
  /** The Params-step name draft, if the user edited it (null = untouched). */
  draftName: string | null;
  /** Fallback base name for the device branch (typically the device). */
  baseName: string;
}): {
  mode: 'device' | 'deviceless';
  name: string;
  overwrite: boolean;
  deleteName: string | null;
  /** The device-keyed profile owning this name when the save is REFUSED
   *  (device-less branch only — A-1); null when the save proceeds. */
  blockedByDevice: NativeFlashProfileSummary | null;
  /** True when the save RE-KEYS a device-less profile onto a device: the
   *  selection is stale afterwards and the caller must drop it (A-2). */
  clearsSelection: boolean;
} {
  const { existing, device, selectedDevicelessName, draftName, baseName } = params;
  const deviceless = !device.trim() || selectedDevicelessName !== null;

  if (deviceless) {
    // Keyed by name: overwrite-on-same-name, never the device dedupe.
    const name = (draftName?.trim() || selectedDevicelessName || baseName).trim() || 'flash';
    // A-1 (round-2 review): the name may be OWNED by a device-keyed
    // profile — that is not this branch to overwrite. Refuse rather than
    // blank the board's flash_device (D3); a refused save deletes nothing.
    const blockedByDevice =
      existing.find((profile) => profile.name === name && profile.flash_device.trim() !== '') || null;
    if (blockedByDevice) {
      return { mode: 'deviceless', name, overwrite: false, deleteName: null, blockedByDevice, clearsSelection: false };
    }
    const overwrite = existing.some((profile) => profile.name === name);
    const deleteName =
      selectedDevicelessName && name !== selectedDevicelessName ? selectedDevicelessName : null;
    // A-2: a typed device means this save RE-KEYS — the profile stops
    // being device-less, so the selection must be dropped afterwards.
    return { mode: 'deviceless', name, overwrite, deleteName, blockedByDevice: null, clearsSelection: Boolean(device.trim()) };
  }

  // Device branch: the existing law, verbatim.
  const matched = findProfileForDevice(existing, device);
  const name = resolveProfileSaveName({
    existingNames: existing.map((profile) => profile.name),
    matchedName: matched?.name ?? null,
    baseName,
    draftName,
  });
  const overwrite = Boolean(matched);
  const deleteName = matched && matched.name !== name ? matched.name : null;
  return { mode: 'device', name, overwrite, deleteName, blockedByDevice: null, clearsSelection: false };
}

export type StepRowState = 'pending' | 'running' | 'done' | 'failed' | 'cancelled' | 'skipped' | 'attention';

export interface WizardStepRow {
  id: string;
  label: string;
  state: StepRowState;
}

/** Rows the mirror row precedes: the Klipper-start phase (cleanup /
 * probe rows) — the mirror sits after the upload work, right before it. */
const START_PHASE_IDS = new Set(['starting_klipper', 'klipper_running']);

/**
 * Map the job-status `steps` rows (backend-owned classification) into
 * checklist rows, plus the ONE frontend-derived mirror row:
 * `flash_successful` = finalized result.success (display-only — it
 * mirrors the verdict, never computes it), inserted after the command
 * rows and before the Klipper-start rows.
 *
 * Monotonic cursor (the T6 fix): once a row at position N has advanced
 * (running/done/failed/cancelled), every EARLIER pending row renders as
 * skipped — a zero-contribution row must never sit stuck `pending`
 * behind work that already ran.
 */
export function stepRowsFromStatus(status: NativeFlashJobStatus | null): WizardStepRow[] {
  const backendRows: NativeFlashJobStep[] = status?.steps || [];
  if (backendRows.length === 0) {
    return [];
  }
  const rows: WizardStepRow[] = backendRows.map((row) => ({
    id: row.id,
    label: row.label,
    state: row.state,
  }));

  let lastAdvanced = -1;
  rows.forEach((row, position) => {
    if (row.state === 'running' || row.state === 'done' || row.state === 'failed' || row.state === 'cancelled') {
      lastAdvanced = position;
    }
  });
  rows.forEach((row, position) => {
    if (position < lastAdvanced && row.state === 'pending') {
      row.state = 'skipped';
    }
  });

  const finalized = !status?.running && status?.result ? status.result : null;
  const mirror: WizardStepRow = {
    id: 'flash_successful',
    label: status?.kind === 'build' ? 'Build successful' : 'Flash successful',
    // While running the mirror stays pending — it must never run ahead
    // of the finalized result (dfu exit-251 and marker rules were
    // already applied backend-side).
    state: finalized ? (finalized.success ? 'done' : 'failed') : 'pending',
  };
  const insertAt = rows.findIndex((row) => START_PHASE_IDS.has(row.id));
  if (insertAt === -1) {
    rows.push(mirror);
  } else {
    rows.splice(insertAt, 0, mirror);
  }

  // Downstream cascade (Cliff 2026-12-16): once a row STOPS the plan
  // (failed/cancelled), the rows that never got to run must not render as
  // empty circles "next in line" — they get the grey – (cancelled) icon.
  // The red × stays on the row that actually stopped the plan. Runs after
  // the mirror insert so the start-phase rows are covered too; a running
  // job never cascades its mirror (the finalized result isn't in yet).
  const stopped = rows.findIndex((row) => row.state === 'failed' || row.state === 'cancelled');
  if (stopped !== -1) {
    rows.forEach((row, position) => {
      if (
        position > stopped &&
        row.state === 'pending' &&
        !(status?.running && row.id === 'flash_successful')
      ) {
        row.state = 'cancelled';
      }
    });
  }
  return rows;
}

/**
 * D6 log-source precedence, pure — pins the inline expression the dialog
 * uses today (`liveLog ?? commandResult?.log`, FirmwareDialog.tsx:1984):
 * running → the live tail; finished → the FINALIZED FULL log (the runner
 * reads the whole per-job file at finish, flash_jobs.py); a finished job
 * whose result has not landed yet (one-poll race) keeps the tail; a
 * running job with no output yet is null (the fold renders the existing
 * empty-state text).
 */
export function commandLogView(sources: {
  running: boolean;
  liveTail: string[] | null | undefined;
  result: { log?: string } | null | undefined;
}): string | null {
  const tail = sources.liveTail && sources.liveTail.length > 0 ? sources.liveTail.join('\n') : null;
  if (sources.running) {
    return tail;
  }
  return sources.result?.log || tail;
}

/**
 * Downloadable firmware for the post-build space (Cliff 2026-12-15: "show
 * both the .uf2 and the .bin file to download"). ONE law, two consumers
 * (StepProgress list + the build toast), so the message and the list can
 * never disagree about which file leads.
 *
 * WHY the list replaces the old single `primary_artifact` button: the
 * backend's primary is picked by a NAME-PRIORITY table
 * (`_TARGET_ARTIFACT_PRIORITY` — `klipper.uf2` outranks `klipper.bin`) and
 * `out/` is never cleaned, so a stale cross-family leftover — a `.uf2` from
 * an RP2040 build months ago sitting in an STM32 checkout — wins the slot and
 * the UI names/offers a file this build never produced (only
 * `src/rp2040/Makefile` emits a `.uf2` in either tree). Instead of guessing
 * one file, offer every flashable image and let the mtimes decide the order:
 *
 *   • keep `.bin` / `.uf2` / `.hex` (suffix check, case-insensitive —
 *     `klipper.elf.hex` is flashable, `klipper.elf` is not);
 *   • drop `.elf` — debug binaries, never flashed, ~1 MB of noise;
 *   • NEWEST `modified` first, so the firmware THIS build wrote leads and an
 *     older cross-family leftover follows it (still downloadable);
 *   • equal mtimes break by name ascending — a build emits its formats within
 *     the same second, and the order must not depend on `iterdir`.
 */
export function downloadableArtifacts(artifacts: NativeFlashArtifact[] | null | undefined): NativeFlashArtifact[] {
  return (artifacts || [])
    .filter((artifact) => {
      const suffix = String(artifact.name).toLowerCase().split('.').pop() || '';
      return suffix === 'bin' || suffix === 'uf2' || suffix === 'hex';
    })
    .sort((left, right) => (right.modified - left.modified) || (left.name < right.name ? -1 : left.name > right.name ? 1 : 0));
}

/** The ONE file the build-complete message names — the leading
 * downloadable (newest flashable image), never the name-ranked primary: a
 * stale cross-family `.uf2` must not headline a build that wrote a `.bin`.
 * Falls back to the primary when nothing carries a flashable suffix. */
export function builtArtifactName(result: {
  artifacts?: NativeFlashArtifact[] | null;
  primary_artifact?: NativeFlashArtifact | null;
} | null | undefined): string | null {
  return downloadableArtifacts(result?.artifacts)[0]?.name ?? result?.primary_artifact?.name ?? null;
}

/** Profile payload for the wizard's silent auto-save (D3) — the SAME
 * shape the profile store already accepts (native_services
 * _flash_profile_payload). Assignment precedence (fields over sticky)
 * is owned by buildPanelAssignments, NOT re-derived here. */
export function buildWizardProfilePayload(params: {
  name: string;
  target: FlashTargetKey;
  checkoutPath: string;
  flashDevice: string;
  flashMethod: string;
  assignmentValues: Record<string, string>;
  knownFields: Record<string, NativeFlashField>;
  stickyAssignments: NativeFlashProfileAssignment[];
}): {
  version: 1;
  name: string;
  target: FlashTargetKey;
  checkout_path: string;
  flash_device: string;
  flash_method: string;
  assignments: Array<{ symbol: string; value: string }>;
} {
  return {
    version: 1,
    name: params.name,
    target: params.target,
    checkout_path: params.checkoutPath,
    flash_device: params.flashDevice,
    flash_method: params.flashMethod,
    assignments: buildPanelAssignments(params.assignmentValues, params.knownFields, params.stickyAssignments),
  };
}
