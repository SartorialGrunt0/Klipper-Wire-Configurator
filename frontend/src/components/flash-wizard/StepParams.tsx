/**
 * StepParams — the full field editor (this is where "all the power"
 * lives): the same debounced preview, lazy help, and device/method
 * controls as the old dialog. Device and method are PREFILLED from the
 * earlier steps; manual overrides still allowed (auto-match law
 * unchanged). Next silently upserts the device-keyed profile (D3).
 * The header row names that profile — editable BEFORE the first save
 * (the shown value mirrors the auto-save's derivation), with the typed
 * name riding into autoSaveProfile as the store's profileNameDraft.
 */
import { useMemo } from 'react';
import type { FlashTargetKey } from '../../services/api';
import {
  flashMethodRecord,
  mergeDeviceCandidates,
} from '../../utils/flashPanel';
import { aliasForDevice, formatDeviceLabel } from '../../utils/flashWizard';
import FlashDeviceField from '../firmware/FlashDeviceField';
import FlashFieldEditor from '../firmware/FlashFieldEditor';
import HelpPopover from '../firmware/HelpPopover';
import type { WizardEngine } from './wizardEngine';
import type { WizardPanelState } from '../../stores/wizardStore';

export default function StepParams({
  target,
  panel,
  aliasStore,
  profileName,
  previewPending,
  onProfileNameChange,
  onFieldChange,
  onFieldBlur,
  onDeviceChange,
  onMethodChange,
  error,
  engine,
}: {
  target: FlashTargetKey;
  panel: WizardPanelState;
  aliasStore: Record<string, string>;
  /** Name the auto-save will use (draft > matched > derived). */
  profileName: string;
  previewPending: boolean;
  onProfileNameChange: (name: string) => void;
  onFieldChange: (fieldId: string, value: string, previewImmediately: boolean) => void;
  onFieldBlur: () => void;
  onDeviceChange: (value: string) => void;
  onMethodChange: (method: string) => void;
  error: string | null;
  engine: WizardEngine;
}) {
  const candidates = useMemo(
    () => mergeDeviceCandidates(
      panel.flashState?.flash_device_candidates || [],
      panel.scannedDeviceCandidates,
    ),
    [panel],
  );
  const selectedMethod = panel.flashMethod || panel.flashState?.default_flash_method || '';
  const methodState = flashMethodRecord(panel.flashState, selectedMethod);
  const methodCandidates = panel.flashState?.flash_method_candidates || [];
  const showDeviceField = Boolean(
    methodState
      && (methodState.device_required || methodState.device_placeholder || methodState.default_device || candidates.length > 0),
  );

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/60 p-3">
        {/* Profile name heads the card, ABOVE device/method: Next
            upserts THIS profile (device-keyed, D3) — the name is the
            first-class identity of what this step configures.
            maxLength mirrors the backend's 120-char cap. */}
        <div className="mb-3 flex items-center gap-2">
          <span className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
            Profile
          </span>
          <input
            type="text"
            value={profileName}
            onChange={(event) => onProfileNameChange(event.target.value)}
            placeholder="Auto-named from the device"
            aria-label="Flash profile name"
            maxLength={120}
            className="min-w-0 flex-1 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-2 text-xs text-[var(--color-text-primary)]"
          />
        </div>
        <div className="grid gap-3 md:grid-cols-2">
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
              Device{methodState?.device_required ? ' *' : ''}
            </span>
            <div className="min-w-0 flex-1">
              <FlashDeviceField
                value={panel.flashDevice}
                onChange={onDeviceChange}
                placeholder={methodState?.device_placeholder || 'Optional flash device override'}
                candidates={candidates}
                formatValue={(value) => formatDeviceLabel(value, aliasForDevice(aliasStore, value))}
              />
            </div>
            <button
              type="button"
              onClick={() => void engine.scanDevices(target, true)}
              disabled={panel.devicesScanning}
              title="Refresh detected flash devices (USB DFU, serial, CAN UUIDs)"
              className="shrink-0 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] p-2 text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-accent)] hover:text-[var(--color-accent)] disabled:cursor-not-allowed disabled:opacity-50"
              aria-label="Refresh detected flash devices"
            >
              <svg width="16" height="16" viewBox="0 0 16 16" fill="none" className={panel.devicesScanning ? 'animate-spin' : ''}>
                <path d="M13.5 8A5.5 5.5 0 1 1 8 2.5a5.48 5.48 0 0 1 3.889 1.611" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
                <path d="M12 1v3h-3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          </div>
          <div className="flex items-center gap-2">
            <span className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">Method</span>
            <div className="min-w-0 flex-1">
              <select
                value={selectedMethod}
                onChange={(event) => onMethodChange(event.target.value)}
                disabled={methodCandidates.length === 0}
                className="w-full rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] px-3 py-2 text-xs text-[var(--color-text-primary)] disabled:opacity-50"
              >
                {methodCandidates.length === 0 ? (
                  <option value="">No supported flash method</option>
                ) : (
                  methodCandidates.map((candidate) => (
                    <option key={candidate.value} value={candidate.value}>
                      {candidate.label}
                    </option>
                  ))
                )}
              </select>
            </div>
            {methodState && <HelpPopover text={methodState.description} />}
          </div>
        </div>
        {!showDeviceField && (
          <p className="mt-2 text-[11px] text-[var(--color-text-secondary)]">
            This method needs no device selection — the checkout config decides.
          </p>
        )}
      </div>

      {previewPending && (
        <p className="flex items-center gap-1.5 text-[11px] text-[var(--color-text-secondary)]">
          <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--color-accent)]" />
          Updating preview…
        </p>
      )}

      {panel.flashState && !panel.flashState.available && (
        <div className="rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 p-3">
          <p className="text-xs text-[var(--color-danger-text-soft)]">
            {panel.flashState.error || `${panel.flashState.display_name} was not detected on this SBC.`}
          </p>
        </div>
      )}

      {panel.flashState?.available && !panel.flashState.config_exists && (
        <div className="rounded-xl border border-[var(--color-warning)]/30 bg-[var(--color-warning)]/10 p-3">
          <p className="text-xs text-[var(--color-warning-text-faint)]">
            No existing .config file was found. Saving or building will generate one from the selected options.
          </p>
        </div>
      )}

      {error && (
        <div className="rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 p-3 text-xs text-[var(--color-danger-text-faint)]">
          {error}
        </div>
      )}

      <FlashFieldEditor
        fields={panel.fields}
        onFieldChange={onFieldChange}
        onFieldBlur={onFieldBlur}
        fetchFieldHelp={(fieldId) => engine.loadFieldHelp(target, fieldId)}
      />
    </div>
  );
}
