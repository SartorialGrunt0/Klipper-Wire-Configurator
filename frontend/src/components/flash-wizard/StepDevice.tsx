/**
 * StepDevice — detected hardware as click-to-select cards + an
 * always-visible manual entry box (D1). Labels render as
 * `profile name — device` (the alias-sunset law, Cliff 2026-12-17:
 * the saved profile IS the board identity — profileLabelForDevice reads
 * the live profile list, so a deleted profile's name is gone with it).
 * NAMING A BOARD HAPPENS ON THE PARAMS STEP, not here: the alias prompt
 * (D1b) was removed, and the old per-device alias map was sunset with it
 * — the profile name the user sets on Params is the only name. The step
 * carries no naming input of its own. Back from here closes the dialog.
 *
 * The candidate list is INLINE (2026-12-14, Cliff): a dropdown buried
 * the options behind a click, so every candidate renders as a card
 * instead — StepTarget's selected/hover idiom, the same
 * `flashModeChip`, and the same 256px budget the old portal dropdown
 * had (max-h-64 + internal scroll, so a port farm doesn't stretch the
 * step). Clicking a card feeds onDeviceChange exactly like picking
 * from the dropdown did; selection highlights via normalizeDeviceKey
 * so a bare CAN UUID ≡ can0:<uuid> still matches the typed value.
 *
 * Below the hardware, two SAVED-PROFILE lists (Cliff, trident dogfood):
 * "Saved Profiles — Device Not Detected" (profiles keyed to a board the
 * scan doesn't list — selectable cards, so a re-keyed profile never
 * vanishes with its board) and "Saved Profiles — No Device Assigned"
 * (the name-keyed device-less class). Every card that owns a profile —
 * detected or not — carries the shared TrashIcon delete.
 *
 * Profiles WAIT for detection to SETTLE (Cliff): the saved-profile
 * sections hold back until every target's device scan has settled
 * (success OR error) this session — until then the candidate set may be
 * empty for reasons other than "nothing attached", and profiles would
 * mis-classify and then MOVE. The previous scan never unsets the flag
 * and useFlashJob keeps its candidate list until the new one arrives,
 * so a refresh reflows nothing.
 * The candidate list ALSO waits on the firmware-version check (Cliff,
 * PR #59 dogfood): cards that paint before verdicts land just REPAINT
 * a beat later with the yellow update rec, so while the check is
 * outstanding (payload AND error both null) the step keeps its
 * placeholder instead. First paint only — the fetch retains the payload
 * while refetching, so a refresh still never re-holds: known cards stay
 * fully lit.
 */
import { useMemo, useState } from 'react';
import type { FlashTargetKey, NativeFlashDeviceCandidate, NativeFlashProfileSummary } from '../../services/api';
import { flashModeChip, mergeDeviceCandidates } from '../../utils/flashPanel';
import { boardStatusChip, deviceNeedsAttention, deviceVersionLabel, findBoardRow, firmwareVerdictsPending, syncAffordanceLabel } from '../../utils/flashFirmware';
import { devicelessProfileLabel, devicelessProfiles, findProfileForDevice, formatDeviceLabel, normalizeDeviceKey, profileLabelForDevice, undetectedSavedProfiles } from '../../utils/flashWizard';
import { TrashIcon } from '../icons';
import type { WizardEngine } from './wizardEngine';
import type { FirmwareSliceState, WizardPanelState } from '../../stores/wizardStore';

/** The per-card delete affordance (Cliff: EVERY saved profile must be
 *  reachable AND deletable from the Device step, however its device
 *  resolves — detected, undetected, or device-less). Shared glyph law:
 *  the TrashIcon from icons.tsx, grey at rest / danger on hover, with
 *  the inline Delete/Cancel confirm the device-less rows introduced. */
function DeleteControls({
  profileName,
  confirming,
  onAsk,
  onCancel,
  onConfirm,
}: {
  profileName: string;
  confirming: boolean;
  /** Trash clicked — enter the confirm state. */
  onAsk: () => void;
  /** Cancel clicked — leave the confirm state. */
  onCancel: () => void;
  /** Delete clicked — leave the confirm state AND delete. */
  onConfirm: () => void;
}) {
  if (confirming) {
    return (
      <span className="flex shrink-0 items-center gap-1">
        <button
          type="button"
          onClick={onConfirm}
          className="rounded-md bg-[var(--color-danger)] px-2 py-1 text-[10px] font-semibold text-white"
        >
          Delete
        </button>
        <button
          type="button"
          onClick={onCancel}
          className="rounded-md bg-[var(--color-bg-tertiary)] px-2 py-1 text-[10px] text-[var(--color-text-primary)]"
        >
          Cancel
        </button>
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={onAsk}
      title={`Delete the "${profileName}" profile`}
      aria-label={`Delete the ${profileName} profile`}
      className="shrink-0 self-center rounded-md p-1.5 text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-danger)]/10 hover:text-[var(--color-danger-text)]"
    >
      <TrashIcon size={14} />
    </button>
  );
}

export default function StepDevice({
  device,
  panels,
  activeTarget,
  profiles,
  selectedDevicelessName,
  hasProfileForDevice,
  devicesScanning,
  devicesScanSettled,
  devicesScanError,
  firmwareStatus,
  onDeviceChange,
  onSelectDeviceless,
  onDeleteProfile,
  onScan,
  onFirmwareUpdate,
  error,
}: {
  device: string;
  panels: Record<FlashTargetKey, WizardPanelState>;
  profiles: NativeFlashProfileSummary[];
  selectedDevicelessName: string | null;
  hasProfileForDevice: boolean;
  devicesScanning: boolean;
  /** True once EVERY target's device scan has settled (success OR
   *  error) against this dialog session's post-reset state. The
   *  saved-profile sections wait on THIS, not on devicesScanning:
   *  scanning has a blind window BEFORE it starts (profiles load while
   *  the scan is still chained behind loadState), which rendered the
   *  show → hide → show flash Cliff caught on the trident. */
  devicesScanSettled: boolean;
  /** First settled device-scan failure across the targets (F7) — a
   *  hung/failed scan surfaces HERE instead of silently holding the
   *  saved sections or claiming "No devices detected yet." */
  devicesScanError: string | null;
  onDeviceChange: (device: string, fromCard?: boolean) => void;
  onSelectDeviceless: (name: string) => void;
  /** Deletes a saved profile BY NAME — the device-less, detected-with-
   *  profile, and not-detected card lists all route here. */
  onDeleteProfile: (name: string) => void;
  onScan: () => void;
  /** Firmware-version verdicts for the detected boards (plan Task 3.1):
   *  a resolved row shows the board's version + a differs chip/sync
   *  affordance; unknown rows and profile-only cards show NOTHING. */
  firmwareStatus: FirmwareSliceState;
  /** One-click Update (Task 4): selecting the board + riding the
   *  handleTargetNext branch is the dialog's job — this step only
   *  surfaces the affordance and never hides it on a surfaced row. */
  onFirmwareUpdate: (device: string) => void;
  /** Device-step action error (select/delete) — renders HERE because
   *  paramsError is invisible on this step (B-2, round-2 review). */
  error?: string | null;
  /** The wizard's active target (klipper | katapult) — static config
   *  candidates are read from THAT target's state only, matching the
   *  Review step's merge (round-2 B-5). */
  activeTarget: FlashTargetKey;
  engine: WizardEngine;
}) {
  // Candidates follow the WIZARD's candidate law (F4, unified round-2
  // with the Review step): STATIC candidates of the ACTIVE target first,
  // then dynamically scanned ones from BOTH targets (a scan result is
  // real hardware regardless of which panel ran it). Statics are the
  // wizard's config-driven keywords (uf2's 'first') — a profile keyed
  // to one names DETECTED hardware, so cards-only-scan must never file
  // it under "Device Not Detected", and dropping it from the DETECTED
  // set would make the profile invisible. Dedup on the normalized key
  // folds CAN spellings.
  const candidates = useMemo(() => {
    const statics = panels[activeTarget].flashState?.flash_device_candidates || [];
    const scanned = mergeDeviceCandidates(
      panels.klipper.scannedDeviceCandidates,
      panels.katapult.scannedDeviceCandidates,
    );
    const withStatics = mergeDeviceCandidates(statics, scanned);
    const seen = new Set<string>();
    const unique: NativeFlashDeviceCandidate[] = [];
    for (const candidate of withStatics) {
      const key = normalizeDeviceKey(candidate.value);
      if (!seen.has(key)) {
        seen.add(key);
        unique.push(candidate);
      }
    }
    return unique;
  }, [panels, activeTarget]);

  const trimmedDevice = device.trim();
  // The SAVED-BUT-UNDETECTED class: profiles keyed to a device this scan
  // doesn't list — between the candidate list and the device-less cards,
  // so a re-keyed profile never vanishes with the board (Cliff).
  const detectedKeys = useMemo(
    () => new Set(candidates.map((candidate) => normalizeDeviceKey(candidate.value))),
    [candidates],
  );
  const savedUndetected = useMemo(() => undetectedSavedProfiles(profiles, detectedKeys), [profiles, detectedKeys]);
  // Profiles WAIT for first detection to SETTLE (Cliff, trident dogfood
  // round 2): while any target's scan has not settled this session, both
  // saved sections hold back — with no candidates yet every device-keyed
  // profile would classify "not detected" and then MOVE when the scan
  // lands, and keying on devicesScanning alone still flashes (profiles
  // arrive during loadState, BEFORE the chained scan starts — the
  // appear/disappear/reappear Cliff caught). Success AND error settle
  // (useFlashJob sets the flag in both paths), so profiles never hide
  // behind a failed scan; a refresh never unsettles it, and it keeps the
  // previous candidates until the new list arrives, so nothing reflows.
  const profilesAwaitScan = !devicesScanSettled;
  // Device-less profiles (Cliff): saved configs whose flash_device is
  // empty — keyed by NAME. They render under "Saved Profiles — No Device
  // Assigned" as their own card list below the detected hardware, each
  // with the shared TrashIcon delete.
  const deviceless = useMemo(() => devicelessProfiles(profiles), [profiles]);
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);
  const selectedKey = trimmedDevice ? normalizeDeviceKey(trimmedDevice) : '';
  // Version-check WAIT law (header): while the check is outstanding the
  // candidate area keeps its placeholder instead of cards that would
  // repaint with verdicts a beat later.
  const verdictsPending = firmwareVerdictsPending(firmwareStatus);

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">Select a device to flash</h3>
        <button
          type="button"
          onClick={onScan}
          disabled={devicesScanning}
          title="Refresh detected flash devices (USB DFU, serial, CAN UUIDs)"
          className="shrink-0 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] p-2 text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] disabled:cursor-not-allowed disabled:opacity-50"
          aria-label="Refresh detected flash devices"
        >
          <svg width="16" height="16" viewBox="0 0 16 16" fill="none" className={devicesScanning ? 'animate-spin' : ''}>
            <path d="M13.5 8A5.5 5.5 0 1 1 8 2.5a5.48 5.48 0 0 1 3.889 1.611" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            <path d="M12 1v3h-3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
      </div>

      <div className="max-h-64 space-y-2 overflow-y-auto">
        {candidates.length > 0 && verdictsPending ? (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {devicesScanning || !devicesScanSettled
              ? 'Scanning for devices…'
              : 'Checking firmware versions…'}
          </p>
        ) : (
        candidates.map((candidate) => {
          const selected = selectedKey !== '' && normalizeDeviceKey(candidate.value) === selectedKey;
          const chip = flashModeChip(candidate);
          // The card's profile (if any) owns the trash — detected boards
          // are as deletable as the sections below (Cliff, trident
          // dogfood: every saved profile must be reachable AND deletable
          // from this step). div+inner button, never button-in-button.
          const matched = findProfileForDevice(profiles, candidate.value);
          // Firmware-version facts (Task 3.1): only DETECTED cards with a
          // RESOLVED row show anything version-wise (D7) — unknown rows
          // and profile-only lists stay silent. The attention tint reuses
          // the kwc-error/kwc-warning container idiom (HardwareNode).
          const boardRow = findBoardRow(firmwareStatus.payload, candidate.value);
          const versionChip = boardRow && boardRow.verdict !== 'unknown' ? boardStatusChip(boardRow) : null;
          const attentionClass = boardRow && deviceNeedsAttention(boardRow)
            ? boardRow.severity === 'red' ? 'kwc-error' : 'kwc-warning'
            : '';
          return (
            <div
              key={`${candidate.value}:${candidate.label}`}
              className={`rounded-xl border transition-colors ${
                selected
                  ? 'border-[var(--color-accent)] bg-[var(--color-accent)]/5'
                  : 'border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)]/50'
              } ${attentionClass}`}
            >
              <div className="flex items-start gap-2 p-3">
                <button
                  type="button"
                  onClick={() => onDeviceChange(candidate.value, true)}
                  className="min-w-0 flex-1 text-left"
                >
                  <div className="flex items-start justify-between gap-2">
                    <p className="min-w-0 truncate text-xs font-mono text-[var(--color-text-primary)]">
                      {formatDeviceLabel(candidate.value, profileLabelForDevice(profiles, candidate.value))}
                    </p>
                    {chip && (
                      <span
                        className={`shrink-0 rounded-full border border-[var(--color-bg-tertiary)] px-2.5 py-1 text-[10px] font-semibold uppercase tracking-[0.12em] ${chip.tone}`}
                      >
                        {chip.label}
                      </span>
                    )}
                  </div>
                  {candidate.label !== candidate.value && (
                    <p className="mt-1 text-[10px] text-[var(--color-text-secondary)]">{candidate.label}</p>
                  )}
                </button>
                {matched && (
                  <DeleteControls
                    profileName={matched.name}
                    confirming={confirmingDelete === matched.name}
                    onAsk={() => setConfirmingDelete(matched.name)}
                    onCancel={() => setConfirmingDelete(null)}
                    onConfirm={() => {
                      setConfirmingDelete(null);
                      onDeleteProfile(matched.name);
                    }}
                  />
                )}
              </div>
              {/* Version footer — OUTSIDE the select button (never
                  button-in-button). Resolved rows only (D7); the sync
                  affordance rides the handleTargetNext branch (Task 4)
                  and is NEVER hidden on a surfaced differs row. */}
              {boardRow && boardRow.verdict !== 'unknown' && (
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 border-t border-[var(--color-bg-tertiary)] px-3 py-1.5">
                  <span className="font-mono text-[10px] text-[var(--color-text-secondary)]">
                    board {deviceVersionLabel(boardRow)}
                  </span>
                  {versionChip && (
                    <span className={`text-[10px] font-semibold ${versionChip.tone}`}>{versionChip.label}</span>
                  )}
                  {boardRow.verdict === 'differs' && (
                    <button
                      type="button"
                      onClick={() => onFirmwareUpdate(candidate.value)}
                      className="rounded-md bg-[var(--color-bg-tertiary)] px-3 py-1.5 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)]"
                      title={syncAffordanceLabel(boardRow, firmwareStatus.payload?.host_version || '') || 'sync board to host'}
                    >
                      Update
                    </button>
                  )}
                </div>
              )}
            </div>
          );
        })
        )}
        {candidates.length === 0 && (
          <p className={`text-xs ${devicesScanError ? 'text-[var(--color-danger-text-faint)]' : 'text-[var(--color-text-secondary)]'}`}>
            {devicesScanning || !devicesScanSettled
              ? 'Scanning for devices…'
              : devicesScanError || 'No devices detected yet.'}
          </p>
        )}
        {candidates.length > 0 && !devicesScanning && devicesScanSettled && devicesScanError && (
          <p className="text-xs text-[var(--color-danger-text-faint)]">
            {devicesScanError} (the list above may be incomplete)
          </p>
        )}
      </div>

      {error && (
        <div className="rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 p-3 text-xs text-[var(--color-danger-text-faint)]">
          {error}
        </div>
      )}

      {!profilesAwaitScan && savedUndetected.length > 0 && (
        <div className="space-y-2">
          <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
            Saved Profiles — Device Not Detected
          </p>
          {savedUndetected.map((profile) => {
            // The profile's own device string is the identity — clicking
            // selects it exactly like a detected card (fromCard law), so
            // the Params skip, Review, and the run all read the saved
            // board. The backend accepts a device string as given; the
            // run will honestly fail if the board never comes back.
            const deviceValue = profile.flash_device.trim();
            const selected = selectedKey !== '' && normalizeDeviceKey(deviceValue) === selectedKey;
            return (
              <div
                key={profile.name}
                className={`rounded-xl border transition-colors ${
                  selected
                    ? 'border-[var(--color-accent)] bg-[var(--color-accent)]/5'
                    : 'border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)]/50'
                }`}
              >
                <div className="flex items-center gap-2 p-3">
                  <button
                    type="button"
                    onClick={() => onDeviceChange(deviceValue, true)}
                    className="min-w-0 flex-1 text-left"
                  >
                    <p className="truncate text-xs font-mono text-[var(--color-text-primary)]">
                      {formatDeviceLabel(deviceValue, profileLabelForDevice(profiles, deviceValue))}
                    </p>
                  </button>
                  <DeleteControls
                    profileName={profile.name}
                    confirming={confirmingDelete === profile.name}
                    onAsk={() => setConfirmingDelete(profile.name)}
                    onCancel={() => setConfirmingDelete(null)}
                    onConfirm={() => {
                      setConfirmingDelete(null);
                      onDeleteProfile(profile.name);
                    }}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}

      {!profilesAwaitScan && deviceless.length > 0 && (
        <div className="space-y-2">
          <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
            Saved Profiles — No Device Assigned
          </p>
          {deviceless.map((profile) => {
            const selected = selectedDevicelessName === profile.name;
            return (
              <div
                key={profile.name}
                className={`flex items-center gap-2 rounded-xl border p-2 pl-3 transition-colors ${
                  selected
                    ? 'border-[var(--color-accent)] bg-[var(--color-accent)]/5'
                    : 'border-[var(--color-bg-tertiary)]'
                }`}
              >
                <button
                  type="button"
                  onClick={() => onSelectDeviceless(profile.name)}
                  className="min-w-0 flex-1 text-left"
                >
                  <p className="truncate text-xs font-mono text-[var(--color-text-primary)]">
                    {devicelessProfileLabel(profile.name)}
                  </p>
                </button>
                <DeleteControls
                  profileName={profile.name}
                  confirming={confirmingDelete === profile.name}
                  onAsk={() => setConfirmingDelete(profile.name)}
                  onCancel={() => setConfirmingDelete(null)}
                  onConfirm={() => {
                    setConfirmingDelete(null);
                    onDeleteProfile(profile.name);
                  }}
                />
              </div>
            );
          })}
        </div>
      )}

      <input
        type="text"
        value={device}
        onChange={(event) => onDeviceChange(event.target.value)}
        placeholder="/dev/ttyUSB0, can0:&lt;uuid&gt;, or a USB serial"
        className="w-full rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-2 text-xs font-mono text-[var(--color-text-primary)]"
      />

      {trimmedDevice && hasProfileForDevice && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          A saved config exists for this device — the wizard will load it and skip the Params step.
        </p>
      )}
    </div>
  );
}
