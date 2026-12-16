/**
 * StepDevice — detected hardware as click-to-select cards + an
 * always-visible manual entry box (D1) + the alias prompt (D1b):
 * selecting a detected board with no stored alias opens a name input,
 * persisted via PUT /flash/device-aliases on Next. Labels render as
 * `alias — device`. Back from here closes the dialog.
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
 * The prompt's typed value is the STORE's aliasDraft — never the
 * committed aliasStore (visibility keys on the committed alias; a
 * keystroke that committed would unmount the prompt mid-typing) and
 * never component state (a step remount would eat it).
 */
import { useMemo, useState } from 'react';
import type { FlashTargetKey, NativeFlashDeviceCandidate, NativeFlashProfileSummary } from '../../services/api';
import { flashModeChip, mergeDeviceCandidates } from '../../utils/flashPanel';
import { aliasForDevice, devicelessProfileLabel, devicelessProfiles, displayAliasForDevice, formatDeviceLabel, normalizeDeviceKey } from '../../utils/flashWizard';
import { TrashIcon } from '../icons';
import type { WizardEngine } from './wizardEngine';
import type { WizardPanelState } from '../../stores/wizardStore';

export default function StepDevice({
  device,
  aliasStore,
  aliasDraft,
  panels,
  profiles,
  selectedDevicelessName,
  hasProfileForDevice,
  devicesScanning,
  onDeviceChange,
  onAliasChange,
  onSelectDeviceless,
  onDeleteDeviceless,
  onScan,
  error,
}: {
  device: string;
  aliasStore: Record<string, string>;
  aliasDraft: string;
  panels: Record<FlashTargetKey, WizardPanelState>;
  profiles: NativeFlashProfileSummary[];
  selectedDevicelessName: string | null;
  hasProfileForDevice: boolean;
  devicesScanning: boolean;
  onDeviceChange: (device: string, fromCard?: boolean) => void;
  onAliasChange: (alias: string) => void;
  onSelectDeviceless: (name: string) => void;
  onDeleteDeviceless: (name: string) => void;
  onScan: () => void;
  /** Device-step action error (select/delete) — renders HERE because
   *  paramsError is invisible on this step (B-2, round-2 review). */
  error?: string | null;
  engine: WizardEngine;
}) {
  // Candidates are hardware facts, not per-target fiction — merge both
  // panels' lists (dedup happens on the normalized value below).
  const candidates = useMemo(() => {
    const merged = mergeDeviceCandidates(
      panels.klipper.scannedDeviceCandidates,
      panels.katapult.scannedDeviceCandidates,
    );
    const seen = new Set<string>();
    const unique: NativeFlashDeviceCandidate[] = [];
    for (const candidate of merged) {
      const key = normalizeDeviceKey(candidate.value);
      if (!seen.has(key)) {
        seen.add(key);
        unique.push(candidate);
      }
    }
    return unique;
  }, [panels]);

  const trimmedDevice = device.trim();
  // Device-less profiles (Cliff): saved configs whose flash_device is
  // empty — keyed by NAME. They render as their own card list below the
  // detected hardware, each with the shared TrashIcon delete.
  const deviceless = useMemo(() => devicelessProfiles(profiles), [profiles]);
  const [confirmingDelete, setConfirmingDelete] = useState<string | null>(null);
  const selectedKey = trimmedDevice ? normalizeDeviceKey(trimmedDevice) : '';
  const storedAlias = trimmedDevice ? aliasForDevice(aliasStore, device) : undefined;
  const aliasAsked = trimmedDevice !== '' && !storedAlias;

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

      <div className={`max-h-64 space-y-2 overflow-y-auto transition-opacity ${devicesScanning ? 'opacity-60' : ''}`}>
        {candidates.map((candidate) => {
          const selected = selectedKey !== '' && normalizeDeviceKey(candidate.value) === selectedKey;
          const chip = flashModeChip(candidate);
          return (
            <button
              key={`${candidate.value}:${candidate.label}`}
              type="button"
              onClick={() => onDeviceChange(candidate.value, true)}
              className={`block w-full rounded-xl border p-3 text-left transition-colors ${
                selected
                  ? 'border-[var(--color-accent)] bg-[var(--color-accent)]/5'
                  : 'border-[var(--color-bg-tertiary)] hover:border-[var(--color-accent)]/50'
              }`}
            >
              <div className="flex items-start justify-between gap-2">
                <p className="min-w-0 truncate text-xs font-mono text-[var(--color-text-primary)]">
                  {formatDeviceLabel(candidate.value, displayAliasForDevice(aliasStore, profiles, candidate.value))}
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
          );
        })}
        {candidates.length === 0 && (
          <p className="text-xs text-[var(--color-text-secondary)]">
            {devicesScanning ? 'Scanning for devices…' : 'No devices detected yet.'}
          </p>
        )}
      </div>

      {error && (
        <div className="rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 p-3 text-xs text-[var(--color-danger-text-faint)]">
          {error}
        </div>
      )}

      {deviceless.length > 0 && (
        <div className="space-y-2">
          <p className="text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
            Saved configs — no device yet
          </p>
          {deviceless.map((profile) => {
            const selected = selectedDevicelessName === profile.name;
            const confirming = confirmingDelete === profile.name;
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
                {confirming ? (
                  <span className="flex shrink-0 items-center gap-1">
                    <button
                      type="button"
                      onClick={() => {
                        setConfirmingDelete(null);
                        onDeleteDeviceless(profile.name);
                      }}
                      className="rounded-md bg-[var(--color-danger)] px-2 py-1 text-[10px] font-semibold text-white"
                    >
                      Delete
                    </button>
                    <button
                      type="button"
                      onClick={() => setConfirmingDelete(null)}
                      className="rounded-md bg-[var(--color-bg-tertiary)] px-2 py-1 text-[10px] text-[var(--color-text-primary)]"
                    >
                      Cancel
                    </button>
                  </span>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmingDelete(profile.name)}
                    title={`Delete the "${profile.name}" config`}
                    aria-label={`Delete the ${profile.name} config`}
                    className="shrink-0 rounded-md p-1.5 text-[var(--color-text-secondary)] transition-colors hover:bg-[var(--color-danger)]/10 hover:text-[var(--color-danger-text)]"
                  >
                    <TrashIcon size={14} />
                  </button>
                )}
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

      {aliasAsked && (
        <div className="rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/60 p-3">
          <label className="mb-1 block text-xs font-medium text-[var(--color-text-secondary)]">
            Name this board <span className="font-mono text-[10px]">({trimmedDevice})</span> so you recognise it next time
          </label>
          <input
            type="text"
            value={aliasDraft}
            onChange={(event) => onAliasChange(event.target.value)}
            placeholder="e.g. toolhead MCU"
            maxLength={80}
            className="w-full rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-2 text-xs text-[var(--color-text-primary)]"
          />
          <p className="mt-1 text-[11px] text-[var(--color-text-secondary)]">Optional — saved with the device, used in every label.</p>
        </div>
      )}

      {trimmedDevice && hasProfileForDevice && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          A saved config exists for this device — the wizard will load it and skip the Params step.
        </p>
      )}
    </div>
  );
}
