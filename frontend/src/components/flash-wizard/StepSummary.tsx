/**
 * StepSummary — the review-before-run screen (D4: the old mid-flow
 * confirm popup's content lives HERE, not in a second modal):
 * device (profile-name — device label), target, method, profile, artifact state, and the
 * checkout-path row — re-homed from the retired settings gear, which
 * was the ONLY writer of PUT /flash/{target}/checkout-path (rev-2; the
 * server-side identity check is kept by calling the sanctioned client).
 *
 * PERSIST-BEFORE-RUN LAW (rev-2 blocker): both footer actions PUT the
 * wizard's assignments to /config FIRST (profile-loaded fields are
 * dirty by definition) — the job endpoints read the on-disk .config,
 * never the profile JSON. A failed PUT aborts with the error inline.
 */
import { useEffect, useState, type ReactNode } from 'react';
import type { FlashTargetKey } from '../../services/api';
import {
  flashMethodRecord,
  flashNeedsKatapultNotice,
  flashPrintGuardNotice,
  formatBytes,
  mergeDeviceCandidates,
} from '../../utils/flashPanel';
import { downloadableArtifacts, formatDeviceLabel } from '../../utils/flashWizard';
import { culpritDisplayNames, findBoardRow, firmwareButtonSeverity, getFlashButtonClass } from '../../utils/flashFirmware';
import HelpPopover from '../firmware/HelpPopover';
import type { WizardEngine } from './wizardEngine';
import type { FirmwareSliceState, WizardPanelState } from '../../stores/wizardStore';

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-3 px-4 py-3">
      <p className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">{label}</p>
      <div className="min-w-0 text-right text-xs text-[var(--color-text-primary)]">{children}</div>
    </div>
  );
}

export default function StepSummary({
  target,
  device,
  deviceProfileName,
  panel,
  profileName,
  selectedDevicelessName,
  onEditParams,
  onStart,
  busy,
  startError,
  firmwareStatus,
  onRefreshFirmware,
  engine,
}: {
  target: FlashTargetKey;
  device: string;
  /** The device's SAVED-profile name (board label — the alias sunset:
   *  labels read the profile list, there is no alias map any more). */
  deviceProfileName: string;
  panel: WizardPanelState;
  profileName: string | null;
  /** A saved device-less profile's identity is its NAME (it never
   *  device-matches into profileName) — the row reads both slots. */
  selectedDevicelessName: string | null;
  onEditParams: () => void;
  onStart: (kind: 'build' | 'flash') => void;
  busy: boolean;
  startError: string | null;
  /** Firmware verdicts (Task 3.2): the Flash button's COLOUR follows the
   *  severity law; the error/stale facts render as callouts HERE (D4 —
   *  all callouts live on Review, once). */
  firmwareStatus: FirmwareSliceState;
  /** Re-run the version check (stale tag / manual retry). */
  onRefreshFirmware: () => void;
  engine: WizardEngine;
}) {
  const [editingCheckout, setEditingCheckout] = useState(false);
  const [checkoutDraft, setCheckoutDraft] = useState(panel.checkoutPath);
  const [checkoutError, setCheckoutError] = useState<string | null>(null);
  useEffect(() => setCheckoutDraft(panel.checkoutPath), [panel.checkoutPath]);

  const method = panel.flashMethod || panel.flashState?.default_flash_method || '';
  const methodState = flashMethodRecord(panel.flashState, method);
  const candidates = mergeDeviceCandidates(
    panel.flashState?.flash_device_candidates || [],
    panel.scannedDeviceCandidates,
  );
  const candidate = candidates.find((c) => c.value === device.trim());
  const printGuardNotice = flashPrintGuardNotice(panel.flashState?.print_guard);
  const katapultNotice = flashNeedsKatapultNotice(candidate, device.trim());
  const artifacts = panel.commandResult?.artifacts || panel.flashState?.artifacts || [];
  const downloads = downloadableArtifacts(artifacts);
  // The leading file is the NEWEST flashable image, not the backend's
  // name-ranked primary (which on a non-RP checkout can be a stale
  // cross-family .uf2) — same law StepProgress lists by.
  const primary = downloads[0] || null;
  const displayName = target === 'klipper' ? 'Klipper' : 'Katapult';
  const flashDisabled = busy
    || !panel.flashState?.available
    || !panel.flashState?.flash_supported
    || !methodState
    // Methods that REQUIRE a device cannot flash without one — a
    // device-less profile can't flash until re-keyed onto a device
    // (Cliff). Methods that need no device (Katapult RP2040
    // `make flash`) flash device-less by design: the backend's own
    // gate (`device_required and not resolved_device`) is the same
    // law. The blanket no-device gate (round-2 finding C-2) over-
    // blocked those methods against StepParams' own contract.
    || (methodState.device_required && !device.trim());

  // Severity law (services/firmware_status.py) via the pure helper: the
  // print guard keeps B-L1 (Proceed stays GREEN — the guard callout above
  // is what tells the story); a printer-global red outranks the selected
  // board's row (Klipper won't start even when another board is the
  // culprit); otherwise the board row rides, then the payload, then
  // today's green when no data exists.
  const firmwareBoard = findBoardRow(firmwareStatus.payload, device.trim());
  const firmwareSeverity = firmwareButtonSeverity(
    firmwareBoard,
    firmwareStatus.payload,
    Boolean(printGuardNotice),
  );
  const firmwarePayload = firmwareStatus.payload;
  // Culprits arrive as klipper SHORT names — mapped to the detected
  // device strings the user actually sees (unmatched names stay raw).
  const culpritNames = culpritDisplayNames(firmwarePayload);
  const culpritText = culpritNames.length ? culpritNames.join(', ') : 'a board';

  async function saveCheckout() {
    const error = await engine.applyCheckoutPath(target, checkoutDraft.trim());
    setCheckoutError(error);
    if (!error) {
      setEditingCheckout(false);
    }
  }

  return (
    <div className="space-y-4">
      <section className="overflow-hidden rounded-xl border border-[var(--color-bg-tertiary)]">
        <div className="divide-y divide-[var(--color-bg-tertiary)]">
          <Row label="Device">
            <span className="font-mono">{formatDeviceLabel(device.trim(), deviceProfileName) || 'method default'}</span>
          </Row>
          <Row label="Target">{displayName}</Row>
          <Row label="Method">
            <span className="inline-flex items-center justify-end gap-2">
              {methodState?.label || 'No supported method'}
              {methodState && <HelpPopover text={methodState.description} />}
            </span>
          </Row>
          <Row label="Profile">
            <span className="inline-flex items-center justify-end gap-2">
              {profileName || selectedDevicelessName || 'Not saved yet'}
              {/* Same law as the checkout row's `change`: the button is
                  the row's EDIT affordance — here it jumps back to the
                  params step (the profile's fields live THERE). */}
              <button
                type="button"
                onClick={onEditParams}
                className="text-[var(--color-accent)] hover:underline"
              >
                change
              </button>
            </span>
          </Row>
          <Row label="Config">
            <span className="break-all font-mono text-[11px]">{panel.flashState?.config_path || 'will be generated'}</span>
          </Row>
          <div className="px-4 py-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <p className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">Checkout</p>
              {editingCheckout ? (
                <div className="flex min-w-0 flex-1 items-center gap-2">
                  <input
                    type="text"
                    value={checkoutDraft}
                    onChange={(event) => setCheckoutDraft(event.target.value)}
                    onKeyDown={(event) => {
                      if (event.key === 'Enter') {
                        void saveCheckout();
                      }
                    }}
                    placeholder="Leave blank to auto-detect"
                    className="min-w-0 flex-1 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-1.5 text-xs font-mono text-[var(--color-text-primary)]"
                  />
                  <button
                    type="button"
                    onClick={() => void saveCheckout()}
                    className="rounded-md bg-[var(--color-accent)] px-3 py-1.5 text-xs font-semibold text-[var(--color-on-accent)] hover:opacity-90"
                  >
                    Set
                  </button>
                  <button
                    type="button"
                    onClick={() => {
                      setEditingCheckout(false);
                      setCheckoutError(null);
                    }}
                    className="rounded-md bg-[var(--color-bg-tertiary)] px-3 py-1.5 text-xs text-[var(--color-text-primary)]"
                  >
                    Cancel
                  </button>
                </div>
              ) : (
                <p className="min-w-0 text-right text-xs text-[var(--color-text-primary)]">
                  <span className="break-all font-mono">{panel.checkoutPath || panel.flashState?.checkout_path || 'auto-detect'}</span>{' '}
                  <button
                    type="button"
                    onClick={() => setEditingCheckout(true)}
                    className="text-[var(--color-accent)] hover:underline"
                  >
                    change
                  </button>
                </p>
              )}
            </div>
            {checkoutError && <p className="mt-2 text-[11px] text-[var(--color-danger-text)]">{checkoutError}</p>}
          </div>
          <Row label="Artifact">
            {primary ? (
              <span className="font-mono text-[11px]">
                {primary.name} ({formatBytes(primary.size)})
                {downloads.length > 1 ? ` +${downloads.length - 1} more` : ''}
              </span>
            ) : artifacts.length > 0 ? (
              <span className="font-mono text-[11px]">{artifacts.length} file(s) in out/</span>
            ) : (
              <span className="text-[var(--color-text-secondary)]">not built yet</span>
            )}
          </Row>
        </div>
      </section>

      {/* Callouts retired from the confirm popup (D4) — all here, once. */}
      {printGuardNotice && (
        <div className="rounded-xl border border-[var(--color-warning)]/40 bg-[var(--color-warning)]/10 p-3">
          <p className="text-xs font-medium text-[var(--color-warning-text)]">
            The printer&apos;s active state could not be read. Ensure the printer is not actively printing — then use Proceed.
          </p>
        </div>
      )}
      {katapultNotice && (
        <div className="rounded-xl border border-[var(--color-warning)]/30 bg-[var(--color-warning)]/10 p-3">
          <p className="text-xs text-[var(--color-warning-text)]">
            Flashing over CAN requires the Katapult bootloader on the board. If it isn&apos;t installed, install Katapult first — the job will otherwise fail.
          </p>
        </div>
      )}
      {/* Firmware-version callouts (Task 3.2) — named by the payload's
          error kind, so the copy matches the actual failure. Never says
          newer/older: the single-enum law ends at the payload. */}
      {firmwarePayload?.error === 'protocol' && (
        <div className="rounded-xl border border-[var(--color-danger)]/40 bg-[var(--color-danger)]/10 p-3">
          <p className="text-xs text-[var(--color-danger-text)]">
            Klipper is in an error state: {culpritText} {firmwarePayload.culprit.length > 1 ? 'are' : 'is'} not on the
            host&apos;s Klipper version{firmwarePayload.host_version ? ` (${firmwarePayload.host_version})` : ''}.
            Flash {firmwarePayload.culprit.length > 1 ? 'those boards' : 'that board'} to sync its firmware — the printer
            stays in error until then.
          </p>
        </div>
      )}
      {firmwarePayload?.error === 'connect' && (
        <div className="rounded-xl border border-[var(--color-danger)]/40 bg-[var(--color-danger)]/10 p-3">
          <p className="text-xs text-[var(--color-danger-text)]">
            Klipper cannot reach {culpritText} — its version is unreadable while it&apos;s unresponsive.
            Reset or re-plug the board, then refresh the version check.
          </p>
        </div>
      )}
      {firmwareStatus.error && !firmwareStatus.payload && (
        <div className="rounded-xl border border-[var(--color-bg-tertiary)] p-3">
          <p className="text-xs text-[var(--color-text-secondary)]">
            The version check could not complete: {firmwareStatus.error}
            {' '}
            <button
              type="button"
              onClick={onRefreshFirmware}
              className="font-semibold text-[var(--color-accent)] hover:underline"
            >
              Try again
            </button>
          </p>
        </div>
      )}
      {firmwareStatus.stale && (
        <div className="rounded-xl border border-[var(--color-warning)]/40 bg-[var(--color-warning)]/10 p-3">
          <p className="text-xs text-[var(--color-warning-text)]">
            The version check went stale — Klipper did not report back within 20 s of the last flash.
            {' '}
            <button
              type="button"
              onClick={onRefreshFirmware}
              className="font-semibold text-[var(--color-accent)] hover:underline"
            >
              Refresh
            </button>
          </p>
        </div>
      )}
      {firmwarePayload?.config_error && (
        <div className="rounded-xl border border-[var(--color-bg-tertiary)] p-3">
          <p className="text-xs text-[var(--color-text-secondary)]">
            The printer config could not be read, so version verdicts may be incomplete
            (<span className="font-mono text-[11px]">{firmwarePayload.config_error}</span>).
          </p>
        </div>
      )}
      <div className="rounded-xl border border-[var(--color-warning)]/30 bg-[var(--color-warning)]/10 p-3">
        <p className="text-xs text-[var(--color-warning-text)]">
          Klipper will be stopped during the flash and restarted afterward.
        </p>
      </div>

      {startError && (
        <div className="rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 p-3 text-xs text-[var(--color-danger-text-faint)]">
          {startError}
        </div>
      )}

      <div className="flex items-center justify-end gap-2">
        <button
          type="button"
          onClick={() => onStart('build')}
          disabled={busy || !panel.flashState?.available}
          className="rounded-md bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-on-accent)] transition-colors hover:bg-[var(--color-accent-hover)] disabled:opacity-50"
        >
          Build
        </button>
        <button
          type="button"
          onClick={() => onStart('flash')}
          disabled={flashDisabled}
          className={`rounded-md px-4 py-2 text-xs font-semibold transition-colors ${getFlashButtonClass(firmwareBoard?.verdict ?? null, firmwareSeverity)} disabled:bg-[var(--color-bg-tertiary)] disabled:text-[var(--color-text-secondary)] disabled:hover:bg-[var(--color-bg-tertiary)]`}
        >
          {/* B-L1 law: while the print guard is unreadable the button is
              an explicit Proceed, never a quiet Flash. */}
          {printGuardNotice ? 'Proceed' : 'Flash'}
        </button>
      </div>
    </div>
  );
}
