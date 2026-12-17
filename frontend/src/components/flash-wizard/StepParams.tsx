/**
 * StepParams — the full field editor (this is where "all the power"
 * lives): the same debounced preview, lazy help, and method control
 * as the old dialog. The DEVICE lives in step 1 — this card shows it
 * as a read-only LABEL at the top (the change link jumps back there);
 * a second copy of the device dropdown was redundant. Method remains
 * editable (auto-match law unchanged). Next silently upserts the
 * device-keyed profile (D3). The header row names that profile —
 * editable BEFORE the first save (blank-until-named: the field shows
 * a REAL name only — matched profile, device-less selection, committed
 * alias — and Params Next blocks otherwise, the alert living IN this
 * field per the nameAlert law), with the typed name riding into
 * autoSaveProfile as the store's profileNameDraft.
 */
import type { FlashTargetKey } from '../../services/api';
import { flashMethodRecord } from '../../utils/flashPanel';
import { formatDeviceLabel } from '../../utils/flashWizard';
import FlashFieldEditor from '../firmware/FlashFieldEditor';
import HelpPopover from '../firmware/HelpPopover';
import { TrashIcon } from '../icons';
import type { WizardEngine } from './wizardEngine';
import type { WizardPanelState } from '../../stores/wizardStore';

export default function StepParams({
  target,
  panel,
  device,
  deviceProfileName,
  profileName,
  nameAlert,
  previewPending,
  onProfileNameChange,
  onFieldChange,
  onFieldBlur,
  onEditDevice,
  onClearProfile,
  clearingProfile,
  onMethodChange,
  error,
  engine,
}: {
  target: FlashTargetKey;
  panel: WizardPanelState;
  /** The step-1 device (the wizard's device identity) — read-only here. */
  device: string;
  /** The device's SAVED-profile name (board label — the alias sunset:
   *  labels read the profile list, there is no alias map any more). */
  deviceProfileName: string;
  /** Name the auto-save will use (draft > matched > derived). */
  profileName: string;
  /** True after a Next was pressed against a blank name (Cliff): the
   *  field carries the alert INSTEAD of a popup — red border while
   *  armed-and-blank, and the guidance sentence as the grey
   *  placeholder (it vanishes under the first keystroke, which also
   *  disarms the border). */
  nameAlert: boolean;
  previewPending: boolean;
  onProfileNameChange: (name: string) => void;
  onFieldChange: (fieldId: string, value: string, previewImmediately: boolean) => void;
  onFieldBlur: () => void;
  /** Jumps to step 1 — the step that OWNS the device value. */
  onEditDevice: () => void;
  /** Deletes the device's saved profile and resets the fields to the
   *  checkout's own state (the clear-profile button beside the name). */
  onClearProfile: () => void;
  clearingProfile: boolean;
  onMethodChange: (method: string) => void;
  error: string | null;
  engine: WizardEngine;
}) {
  const selectedMethod = panel.flashMethod || panel.flashState?.default_flash_method || '';
  const methodState = flashMethodRecord(panel.flashState, selectedMethod);
  const methodCandidates = panel.flashState?.flash_method_candidates || [];
  // Same unified string as the device dropdown item and the summary
  // Device row (the profile-name IS the label law) — `profile — device`.
  const deviceLabel = formatDeviceLabel(device.trim(), deviceProfileName);
  // The device field is gone, so the "no device needed" note keys on
  // the METHOD alone: a method with no device concept (required,
  // placeholder, or default) makes the top label informational.
  const showDeviceNote = !methodState
    || (!methodState.device_required && !methodState.device_placeholder && !methodState.default_device);

  return (
    <div className="space-y-4">
      <div className="rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/60 p-3">
        {/* Device heads the card as a LABEL, not a control: step 1 owns
            the device (the wizard's device identity — Next there is
            gated on it), and a second copy of the dropdown here was
            redundant. The `change` link follows the summary-row idiom:
            it jumps to the step that OWNS the value instead of
            inlining another form. */}
        <div className="mb-3 flex items-center gap-2">
          <span className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
            Device
          </span>
          <span
            className="min-w-0 flex-1 truncate font-mono text-xs text-[var(--color-text-primary)]"
            title={deviceLabel || 'method default'}
          >
            {deviceLabel || 'method default'}
          </span>
          <button
            type="button"
            onClick={onEditDevice}
            className="shrink-0 text-xs text-[var(--color-accent)] hover:underline"
          >
            change
          </button>
        </div>
        {/* Profile name sits under the device label: Next upserts THIS
            profile (device-keyed, D3) — the name is the first-class
            identity of what this step configures.
            maxLength mirrors the backend's 120-char cap. */}
        <div className="mb-3 flex items-center gap-2">
          <span className="shrink-0 text-[10px] font-semibold uppercase tracking-[0.12em] text-[var(--color-text-secondary)]">
            Profile
          </span>
          <input
            type="text"
            value={profileName}
            onChange={(event) => onProfileNameChange(event.target.value)}
            placeholder={
              nameAlert && profileName.trim() === ''
                ? 'Name this config before continuing — the profile is saved under its name.'
                : 'Name this config'
            }
            aria-label="Flash profile name"
            maxLength={120}
            className={`min-w-0 flex-1 rounded-md border bg-[var(--color-bg-primary)] px-3 py-2 text-xs text-[var(--color-text-primary)] transition-colors ${
              nameAlert && profileName.trim() === ''
                ? 'border-[var(--color-danger)]'
                : 'border-[var(--color-bg-tertiary)]'
            }`}
          />
          {/* Clear-profile: trash glyph (the SettingsPanel "Delete link"
              path), grey at rest and danger on hover — the destructive
              read rides the hover tone, the resting row stays quiet.
              Same 34px box build as the old refresh button (p-2 + 16px
              svg + 1px border) so the row heights stay flush. */}
          <button
            type="button"
            onClick={onClearProfile}
            disabled={clearingProfile}
            title="Clear the saved profile and reset the fields to the checkout defaults"
            aria-label="Clear profile"
            className="shrink-0 rounded-md border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)] p-2 text-[var(--color-text-secondary)] transition-colors hover:border-[var(--color-danger)]/40 hover:text-[var(--color-danger-text)] disabled:cursor-not-allowed disabled:opacity-50"
          >
            <TrashIcon size={16} />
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
        {showDeviceNote && (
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
