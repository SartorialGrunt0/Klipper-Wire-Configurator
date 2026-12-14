/**
 * Shared prop surface for the wizard's step components. The ENGINE
 * (config load/save, preview, profiles, job start) lives in
 * FlashWizardDialog — steps are pure views calling back into it. The
 * per-target panel state shape is unchanged from FirmwareDialog's
 * (wizardStore.WizardPanelState) — engine reuse, not a fork.
 */
import type { FlashTargetKey, NativeFlashProfile } from '../../services/api';
import type { JobStartOutcome } from '../../hooks/useFlashJob';

export interface WizardEngine {
  /** GET /flash/{target} → panel load (port of loadState). */
  loadState: (target: FlashTargetKey, overridePath?: string) => Promise<void>;
  scanDevices: (target: FlashTargetKey, forceRefresh?: boolean) => Promise<void>;
  /** Preview from the panel's CURRENT assignments (debounced variant). */
  schedulePreview: (target: FlashTargetKey) => void;
  previewNow: (target: FlashTargetKey) => Promise<void>;
  /** PUT /flash/{target}/config from panel state — the persist-before-run
   * law runs it before ANY build/flash. Returns success. */
  persistConfig: (target: FlashTargetKey, showSuccessMessage?: boolean) => Promise<boolean>;
  /** Silent device-keyed profile upsert (D3). Returns the profile name. */
  autoSaveProfile: (target: FlashTargetKey) => Promise<{ name: string } | { error: string }>;
  /** Load + preview a profile's assignments into the panel (params-skipped). */
  applyProfileToPanel: (target: FlashTargetKey, name: string) => Promise<NativeFlashProfile | { error: string }>;
  /** Persist-before-run then start. On failure the error renders on the summary. */
  runJob: (target: FlashTargetKey, kind: 'build' | 'flash') => Promise<JobStartOutcome>;
  /** Lazy full field help (module-cached in the dialog). */
  loadFieldHelp: (target: FlashTargetKey, fieldId: string) => Promise<string>;
  /** The ONE sanctioned checkout-path writer (PUT + reload + rescan). */
  applyCheckoutPath: (target: FlashTargetKey, path: string) => Promise<string | null>;
  cancelJob: () => Promise<{ ok: boolean; error?: string }>;
}
