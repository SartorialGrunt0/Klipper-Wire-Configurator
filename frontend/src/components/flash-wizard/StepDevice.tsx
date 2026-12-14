/**
 * StepDevice — detected hardware + manual entry (D1) + the alias prompt
 * (D1b): selecting a detected board with no stored alias opens a name
 * input, persisted via PUT /flash/device-aliases on Next. Labels render
 * as `alias — device`. Back from here closes the dialog.
 */
import { useEffect, useMemo, useState } from 'react';
import type { FlashTargetKey, NativeFlashDeviceCandidate } from '../../services/api';
import { mergeDeviceCandidates } from '../../utils/flashPanel';
import { aliasForDevice, formatDeviceLabel, normalizeDeviceKey } from '../../utils/flashWizard';
import FlashDeviceField from '../firmware/FlashDeviceField';
import type { WizardEngine } from './wizardEngine';
import type { WizardPanelState } from '../../stores/wizardStore';

export default function StepDevice({
  device,
  aliasStore,
  panels,
  hasProfileForDevice,
  devicesScanning,
  onDeviceChange,
  onAliasChange,
  onScan,
}: {
  device: string;
  aliasStore: Record<string, string>;
  panels: Record<FlashTargetKey, WizardPanelState>;
  hasProfileForDevice: boolean;
  devicesScanning: boolean;
  onDeviceChange: (device: string) => void;
  onAliasChange: (alias: string) => void;
  onScan: () => void;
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

  const storedAlias = device.trim() ? aliasForDevice(aliasStore, device) : undefined;
  const [aliasDraft, setAliasDraft] = useState('');
  const aliasAsked = device.trim() !== '' && !storedAlias;
  useEffect(() => {
    // Reset the draft whenever the device changes — the prompt belongs
    // to THIS device (key law: normalizeDeviceKey).
    setAliasDraft('');
  }, [device]);

  return (
    <div className="space-y-4">
      <div>
        <h3 className="text-sm font-semibold text-[var(--color-text-primary)]">Which board are we flashing?</h3>
        <p className="mt-1 text-xs text-[var(--color-text-secondary)]">
          Pick a detected device or enter one manually (serial path, /dev/…, CAN UUID).
        </p>
      </div>

      <div className="flex items-center gap-2">
        <div className="min-w-0 flex-1">
          <FlashDeviceField
            value={device}
            onChange={onDeviceChange}
            placeholder="/dev/ttyUSB0, can0:&lt;uuid&gt;, or a USB serial"
            candidates={candidates}
            formatValue={(value) => formatDeviceLabel(value, aliasForDevice(aliasStore, value))}
          />
        </div>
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

      {aliasAsked && (
        <div className="rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/60 p-3">
          <label className="mb-1 block text-xs font-medium text-[var(--color-text-secondary)]">
            Name this board <span className="font-mono text-[10px]">({device.trim()})</span> so you recognise it next time
          </label>
          <input
            type="text"
            value={aliasDraft}
            onChange={(event) => {
              setAliasDraft(event.target.value);
              onAliasChange(event.target.value);
            }}
            placeholder="e.g. toolhead MCU"
            maxLength={80}
            className="w-full rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-2 text-xs text-[var(--color-text-primary)]"
          />
          <p className="mt-1 text-[11px] text-[var(--color-text-secondary)]">Optional — saved with the device, used in every label.</p>
        </div>
      )}

      {device.trim() && hasProfileForDevice && (
        <p className="text-xs text-[var(--color-text-secondary)]">
          A saved config exists for this device — the wizard will load it and skip the Params step.
        </p>
      )}
    </div>
  );
}
