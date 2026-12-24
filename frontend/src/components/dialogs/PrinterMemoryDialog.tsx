/**
 * Printer Memory Dialog
 *
 * Displays and allows editing of the printer hardware memory.
 * User can view current values, edit fields, and save changes.
 * Also shows a preview when the AI proposes printer memory updates.
 */
import React, { useState, useEffect } from 'react';
import { usePrinterMemoryStore, type PrinterMemory, isPrinterMemoryBlank } from '../../stores/printerMemoryStore';
import { getSaveButtonClass } from '../../utils/saveButtonClass';
import Modal from '../Modal';
import type { DialogMotion } from '../../hooks/useDialogMotion';
import { errorMessage } from '../../utils/errorMessage';

// ── Props ───────────────────────────────────────────────────────────

interface PrinterMemoryDialogProps {
  /** Parent's useDialogMotion result; omitted = today's snap (unwired). */
  motion?: DialogMotion;
  open: boolean;
  onClose: () => void;
  /** When set, shows a preview of AI-proposed printer memory for review. */
  proposedMemory?: PrinterMemory | null;
  /** Called when user accepts the proposed memory. */
  onAcceptProposal?: (memory: PrinterMemory) => void;
}

// ── Field Config ────────────────────────────────────────────────────

interface FieldConfig {
  key: keyof PrinterMemory;
  label: string;
  placeholder: string;
  /** When set, the field renders as a closed-set select. */
  options?: { value: string; label: string }[];
}

const FIELDS: FieldConfig[] = [
  { key: 'mainboard', label: 'Mainboard', placeholder: 'e.g. BTT Octopus Pro v1.1' },
  { key: 'toolheadBoard', label: 'Toolhead Board', placeholder: 'e.g. BTT EBB36 v1.2' },
  { key: 'expanderBoards', label: 'Expander Boards', placeholder: 'e.g. BTT Manta M5P' },
  { key: 'printerName', label: 'Printer Name', placeholder: 'e.g. Voron 2.4 350mm' },
  {
    key: 'kinematics',
    label: 'Kinematics',
    placeholder: '',
    // Mirror of backend parser/config_schema KINEMATICS_TYPES (what
    // Klipper itself accepts); the select prevents typo-drift like the
    // free-text field allowed before.
    options: [
      { value: '', label: 'Unknown' },
      { value: 'cartesian', label: 'Cartesian' },
      { value: 'corexy', label: 'CoreXY' },
      { value: 'corexz', label: 'CoreXZ' },
      { value: 'hybrid_corexy', label: 'Hybrid CoreXY' },
      { value: 'hybrid_corexz', label: 'Hybrid CoreXZ' },
      { value: 'delta', label: 'Delta' },
      { value: 'rotary_delta', label: 'Rotary Delta' },
      { value: 'deltesian', label: 'Deltesian' },
      { value: 'polar', label: 'Polar' },
      { value: 'winch', label: 'Winch' },
      { value: 'generic_cartesian', label: 'Generic Cartesian' },
      { value: 'none', label: 'None' },
    ],
  },
  { key: 'probe', label: 'Probe', placeholder: 'e.g. BLTouch, Klicky, Omron' },
  { key: 'buildVolume', label: 'Build Volume', placeholder: 'e.g. 250x250x210' },
  {
    key: 'extruderType',
    label: 'Extruder Type',
    placeholder: '',
    options: [
      { value: '', label: 'Unknown' },
      { value: 'direct', label: 'Direct Drive' },
      { value: 'bowden', label: 'Bowden' },
    ],
  },
  { key: 'additionalNotes', label: 'Additional Notes', placeholder: 'Any other printer details...' },
];

// ── Component ───────────────────────────────────────────────────────

const PrinterMemoryDialog: React.FC<PrinterMemoryDialogProps> = ({
  open,
  onClose,
  motion,
  proposedMemory,
  onAcceptProposal,
}) => {
  const { memory, save, load, loading, error } = usePrinterMemoryStore();
  // Initialize from proposal (if any) so AI-suggested values populate the fields.
  // Fall back to current saved memory for manual editing.
  const [editValues, setEditValues] = useState<PrinterMemory>(() => ({
    ...(proposedMemory || memory),
  }));
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [saveSuccess, setSaveSuccess] = useState(false);

  // When the component first mounts, load saved memory from backend (async).
  useEffect(() => {
    if (open) {
      void load();
    }
  }, [open, load]);

  // Only update editValues when the proposal itself changes.
  // IMPORTANT: do NOT sync from store memory — that would overwrite the proposal.
  useEffect(() => {
    if (proposedMemory) {
      setEditValues((prev) => {
        const prevStr = JSON.stringify(prev);
        const nextStr = JSON.stringify(proposedMemory);
        return prevStr === nextStr ? prev : { ...proposedMemory };
      });
    }
  }, [proposedMemory]);

  // When no proposal is active (manual edit mode), sync edits from the loaded
  // store memory. Without this the form shows blanks on first open, because
  // load() completes asynchronously AFTER mount and nothing ever copies the
  // fetched values into the form. While a proposal is active, skip syncing so
  // the AI-proposed values stay the source of truth.
  useEffect(() => {
    if (!proposedMemory) {
      setEditValues((prev) => {
        const prevStr = JSON.stringify(prev);
        const nextStr = JSON.stringify(memory);
        return prevStr === nextStr ? prev : { ...memory };
      });
    }
  }, [memory, proposedMemory]);

  // Reset success message after a delay
  useEffect(() => {
    if (saveSuccess) {
      const timer = setTimeout(() => setSaveSuccess(false), 3000);
      return () => clearTimeout(timer);
    }
  }, [saveSuccess]);

  const handleFieldChange = (key: keyof PrinterMemory, value: string) => {
    setEditValues((prev) => ({ ...prev, [key]: value }));
  };

  const handleSave = async () => {
    setSaving(true);
    setSaveError(null);
    try {
      await save(editValues);
      setSaveSuccess(true);
    } catch (err: unknown) {
      setSaveError(errorMessage(err, 'Failed to save'));
    } finally {
      setSaving(false);
    }
  };

  const handleAcceptProposal = () => {
    // Save whatever the user is currently seeing (the proposed values,
    // possibly with user edits applied on top).
    if (onAcceptProposal) {
      onAcceptProposal(editValues);
    }
  };

  if (!open && !motion) return null;

  const blank = isPrinterMemoryBlank(memory);
  // Manual mode: pending edits are whatever differs from the loaded memory —
  // the same JSON comparison the sync effect uses. Proposal mode always has a
  // pending change to commit.
  const hasPendingEdits = proposedMemory
    ? true
    : JSON.stringify(editValues) !== JSON.stringify(memory);

  return (
    <Modal
      motion={motion}
      onClose={onClose}
      label={proposedMemory ? 'Review Printer Memory' : 'Printer Memory'}
      backdropClassName="fixed inset-0 z-[70] flex items-center justify-center bg-black/50"
      panelClassName="bg-[var(--color-bg-secondary)] rounded-xl border border-[var(--color-bg-tertiary)] shadow-2xl w-[520px] max-h-[80vh] overflow-hidden flex flex-col"
    >
        {/* Title bar */}
        <div className="flex items-center justify-between p-4 border-b border-[var(--color-bg-tertiary)]">
          <div className="flex items-center">
            <h2 className="text-sm font-semibold">
              {proposedMemory ? 'Review Printer Memory' : 'Printer Memory'}
            </h2>
          </div>
          <button aria-label="Close" onClick={onClose} className="p-1 rounded hover:bg-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]">
            <svg width="16" height="16" viewBox="0 0 16 16" fill="none">
              <path d="M4 4l8 8M12 4l-8 8" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
            </svg>
          </button>
        </div>

        {/* Body */}
        <div className="p-4 overflow-y-auto flex-1 space-y-3">
          {/* AI proposal banner */}
          {proposedMemory && (
            <div className="p-3 rounded-lg bg-[var(--color-info)]/10 border border-[var(--color-info)]/20 text-xs text-[var(--color-text-secondary)]">
              The AI has proposed the following printer details. Review and edit them below, then click "Accept Proposal" to save.
            </div>
          )}

          {/* Empty state */}
          {blank && !proposedMemory && (
            <div className="p-3 rounded-lg bg-[var(--color-bg-primary)] border border-[var(--color-bg-tertiary)] text-xs text-[var(--color-text-secondary)]">
              No printer details have been saved yet. The AI will try to determine your printer details from your config files and ask you to confirm.
            </div>
          )}

          {/* Error */}
          {(error || saveError) && (
            <div className="p-3 rounded-lg bg-[var(--color-danger)]/10 border border-[var(--color-danger)]/20 text-xs text-[var(--color-danger-text)]">
              {error || saveError}
            </div>
          )}

          {/* Success */}
          {saveSuccess && (
            <div className="p-3 rounded-lg bg-[var(--color-success)]/10 border border-[var(--color-success)]/20 text-xs text-[var(--color-success-text)]">
              Printer memory saved successfully!
            </div>
          )}

          {/* Fields */}
          {FIELDS.map((field) => {
            const currentVal = editValues[field.key] || '';
            const storedVal = memory[field.key] || '';
            const proposedVal = proposedMemory?.[field.key] || '';
            // Show a change indicator if the proposal differs from what's saved
            const isChanged = proposedMemory && proposedVal !== storedVal;

            return (
              <div key={field.key}>
                <label className="block text-[11px] font-medium text-[var(--color-text-secondary)] mb-1">
                  {field.label}
                  {isChanged && (
                    <span className="ml-1.5 text-[10px] text-[var(--color-info-text)] font-normal">
                      (was: {storedVal || <span className="italic opacity-50">blank</span>})
                    </span>
                  )}
                </label>
                {field.key === 'additionalNotes' ? (
                  <textarea
                    value={currentVal}
                    onChange={(e) => handleFieldChange(field.key, e.target.value)}
                    placeholder={field.placeholder}
                    rows={3}
                    className={`w-full px-2.5 py-1.5 rounded text-xs bg-[var(--color-bg-primary)] border ${isChanged ? 'border-[var(--color-info)]/40' : 'border-[var(--color-bg-tertiary)]'} text-[var(--color-text-primary)] placeholder-[var(--color-text-secondary)]/40 focus:outline-none focus:border-[var(--color-info)]/50 resize-none`}
                  />
                ) : field.options ? (
                  <select
                    value={currentVal}
                    onChange={(e) => handleFieldChange(field.key, e.target.value)}
                    className={`w-full px-2.5 py-1.5 rounded text-xs bg-[var(--color-bg-primary)] border ${isChanged ? 'border-[var(--color-info)]/40' : 'border-[var(--color-bg-tertiary)]'} text-[var(--color-text-primary)] focus:outline-none focus:border-[var(--color-info)]/50`}
                  >
                    {field.options.map((opt) => (
                      <option key={opt.value} value={opt.value}>
                        {opt.label}
                      </option>
                    ))}
                  </select>
                ) : (
                  <input
                    type="text"
                    value={currentVal}
                    onChange={(e) => handleFieldChange(field.key, e.target.value)}
                    placeholder={field.placeholder}
                    className={`w-full px-2.5 py-1.5 rounded text-xs bg-[var(--color-bg-primary)] border ${isChanged ? 'border-[var(--color-info)]/40' : 'border-[var(--color-bg-tertiary)]'} text-[var(--color-text-primary)] placeholder-[var(--color-text-secondary)]/40 focus:outline-none focus:border-[var(--color-info)]/50`}
                  />
                )}
              </div>
            );
          })}
        </div>

        {/* Footer */}
        <div className="flex items-center justify-end gap-2 p-4 border-t border-[var(--color-bg-tertiary)]">
          <button
            onClick={onClose}
            className="px-4 py-1.5 rounded-md text-xs font-medium bg-[var(--color-bg-tertiary)] text-[var(--color-text-primary)] hover:bg-[var(--color-bg-primary)] transition-colors"
          >
            Cancel
          </button>
          {proposedMemory ? (
            <button
              onClick={handleAcceptProposal}
              disabled={loading || saving}
              className={`px-4 py-1.5 rounded-md text-xs font-medium transition-colors disabled:opacity-50 ${getSaveButtonClass(hasPendingEdits, {})}`}
            >
              {saving ? 'Saving...' : 'Accept Proposal'}
            </button>
          ) : (
            <button
              onClick={handleSave}
              disabled={loading || saving}
              className={`px-4 py-1.5 rounded-md text-xs font-medium transition-colors disabled:opacity-50 ${getSaveButtonClass(hasPendingEdits, {})}`}
            >
              {saving ? 'Saving...' : 'Save Changes'}
            </button>
          )}
        </div>
      
    </Modal>
  );
};

export default PrinterMemoryDialog;
