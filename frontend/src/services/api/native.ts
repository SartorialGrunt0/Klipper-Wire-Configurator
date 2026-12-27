import type { BoardInfo, ConfigFile, ValidationResult } from '../../types/config';
import { BASE_URL, request } from './http';

/* ── Native (host) API ───────────────────────────────── */

export interface NativeStatus {
  config_path: string;
}

export interface DeviceList {
  usb_serial: Array<{ path: string; description: string; by_id: string }>;
  can: Array<{ name: string; state: string; bitrate: number | null }>;
  uart: Array<{ path: string; description: string; by_id: string }>;
}

export interface CanbusQueryResult {
  uuids: string[];
  interface: string;
  error: string | null;
}

export interface NativeConfigFile {
  name: string;
  path: string;
  size: number;
  modified: number;
}

export async function getNativeStatus(): Promise<NativeStatus> {
  return request('/native/status');
}

export async function listNativeDevices(): Promise<DeviceList> {
  return request('/native/devices');
}

export async function queryCanbusUuids(iface = 'can0'): Promise<CanbusQueryResult> {
  return request(`/native/canbus-uuids?interface=${encodeURIComponent(iface)}`);
}

export async function getNativeSettings(): Promise<{ config_path: string; moonraker_key_set?: boolean }> {
  return request('/native/settings');
}

export interface ApiKeyMeta {
  id: string;
  name: string;
  key_prefix: string;
  created_at: string | null;
  expires_at: string | null;
  expired: boolean;
  last_used_at: string | null;
}

export async function getApiKeys(): Promise<{ keys: ApiKeyMeta[] }> {
  return request('/native/api-keys');
}

export async function createApiKey(
  name: string, expiresAt: string | null):
  Promise<{ id: string; name: string; key: string; expires_at: string | null }> {
  return request('/native/api-keys', {
    method: 'POST',
    body: JSON.stringify({ name, expires_at: expiresAt })
  });
}

export async function replaceApiKey(id: string): Promise<{ id: string; name: string; key: string; expires_at: string | null }> {
  // Rotate in place: the route that replaced reveal (PR #48 D-2). The
  // backend serves NO existing value anymore — this returns the FRESH
  // one-time value of the rotated row.
  return request(`/native/api-keys/${id}/replace`, { method: 'POST' });
}

export async function deleteApiKey(id: string): Promise<{ status: string }> {
  return request(`/native/api-keys/${id}`, { method: 'DELETE' });
}

export async function updateNativeSettings(
  configPath?: string,
  moonrakerApiKey?: string,
): Promise<{ config_path: string; moonraker_key_set: boolean }> {
  // configPath omitted = keep the stored path — a token-only save must
  // never ship the store's startup default over the real config root
  // (PR #48 L-01). moonrakerApiKey omitted = keep the stored token (the
  // backend never serves the value back; '' clears it explicitly).
  const body: Record<string, string> = {};
  if (configPath !== undefined) body.config_path = configPath;
  if (moonrakerApiKey !== undefined) body.moonraker_api_key = moonrakerApiKey;
  return request('/native/settings', { method: 'PUT', body: JSON.stringify(body) });
}

export async function listNativeConfigFiles(path?: string): Promise<{
  config_path: string;
  files: NativeConfigFile[];
}> {
  const q = path ? `?path=${encodeURIComponent(path)}` : '';
  return request(`/native/config-files${q}`);
}

export async function readNativeConfigFiles(
  filenames: string[],
  configPath?: string,
): Promise<{
  files: Record<string, {
    config: ConfigFile;
    validation: ValidationResult;
    board_info: BoardInfo;
    raw_text: string;
  }>;
  project: {
    main_file: string;
    mcus: Array<{ name: string; file: string; params: Record<string, string> }>;
    includes: Array<{ path: string; resolved: boolean; filename: string | null }>;
    file_count: number;
  };
}> {
  return request('/native/config-files/read', {
    method: 'POST',
    body: JSON.stringify({ filenames, config_path: configPath }),
  });
}

export async function applyNativeConfig(
  files: Record<string, string>,
  configPath?: string,
  deleted: string[] = [],
): Promise<{ status: string; files: string[]; removed: string[]; skipped?: string[]; config_path: string }> {
  return request('/native/apply', {
    method: 'POST',
    body: JSON.stringify({ files, config_path: configPath, deleted }),
  });
}

export async function firmwareRestartKlipper(): Promise<{
  status: string;
  method: string;
  socket_path: string;
}> {
  return request('/native/klipper/firmware-restart', {
    method: 'POST',
  });
}

export interface KlipperStatusResponse {
  status: string;
  socket_path: string;
  state: string;
  state_message: string;
  recent_errors: string[];
  log_path: string | null;
  is_printing: boolean;
  print_state: string | null;
  print_filename: string | null;
}

export async function getKlipperStatus(): Promise<KlipperStatusResponse> {
  return request('/native/klipper/status');
}

export interface KlippyLogExcerptResponse {
  status: string;
  log_path: string | null;
  excerpt: string;
  matched_on: string | null;
}

export async function getKlippyLogExcerpt(
  sectionName?: string,
  errorText?: string,
  contextLines = 40,
): Promise<KlippyLogExcerptResponse> {
  return request('/native/klipper/log-excerpt', {
    method: 'POST',
    body: JSON.stringify({
      section_name: sectionName ?? null,
      error_text: errorText ?? null,
      context_lines: contextLines,
    }),
  });
}

export type FlashTargetKey = 'klipper' | 'katapult';

export interface NativeFlashArtifact {
  name: string;
  path: string;
  size: number;
  modified: number;
}

export interface NativeFlashDeviceCandidate {
  value: string;
  label: string;
  transport?: 'serial' | 'usb_id' | 'can_uuid' | 'mass_storage';
  interface?: string;
  preferred_flash_method?: string;
  /** Which application the board is running right now (display-only). */
  mode?: 'app' | 'bootloader';
}

export interface NativeFlashProfileAssignment {
  symbol: string;
  value: string;
}

export interface NativeFlashProfileSummary {
  name: string;
  target: FlashTargetKey;
  checkout_path: string;
  flash_device: string;
  flash_method: string;
  assignment_count: number;
  created: number;
  modified: number;
}

export interface NativeFlashProfile {
  name: string;
  target: FlashTargetKey;
  checkout_path: string;
  flash_device: string;
  flash_method: string;
  assignments: NativeFlashProfileAssignment[];
  created: number;
  modified: number;
}

export interface NativeFlashMethodCandidate {
  value: string;
  label: string;
  description: string;
  supported: boolean;
  reason: string | null;
  device_required: boolean;
  device_placeholder: string;
  default_device: string;
  help: string;
}

export interface NativeFlashChoiceOption {
  symbol: string;
  prompt: string;
  selected: boolean;
}

export interface NativeFlashField {
  id: string;
  kind: 'bool' | 'tristate' | 'string' | 'int' | 'hex' | 'choice';
  symbol: string | null;
  prompt: string;
  value: string;
  help: string;
  menu_path: string[];
  assignable: string[];
  options?: NativeFlashChoiceOption[];
}

export interface NativeFlashState {
  target: FlashTargetKey;
  display_name: string;
  available: boolean;
  error: string | null;
  checkout_path: string;
  config_path: string;
  out_path: string;
  config_exists: boolean;
  fields: NativeFlashField[];
  artifacts: NativeFlashArtifact[];
  primary_artifact: NativeFlashArtifact | null;
  flash_supported: boolean;
  flash_reason: string | null;
  flash_device_required: boolean;
  flash_device_placeholder: string;
  default_flash_device: string;
  flash_device_candidates: NativeFlashDeviceCandidate[];
  flash_method_candidates: NativeFlashMethodCandidate[];
  default_flash_method: string;
  flash_help: string;
  /** Print guard classification: 'unreadable' = active state could NOT be
   * read — the flash dialog requires an explicit Proceed confirmation. */
  print_guard?: 'ok' | 'printing' | 'unreadable';
}

export interface NativeFlashCommandResult {
  target: FlashTargetKey;
  display_name: string;
  success: boolean;
  error: string | null;
  log: string;
  checkout_path: string;
  out_path: string;
  artifacts: NativeFlashArtifact[];
  primary_artifact: NativeFlashArtifact | null;
  flash_device: string;
  flash_method: string;
}

export async function getNativeFlashState(
  target: FlashTargetKey,
  checkoutPath?: string,
  helpLimit = 400,
): Promise<NativeFlashState> {
  const params = new URLSearchParams();
  if (checkoutPath) {
    params.set('checkout_path', checkoutPath);
  }
  if (helpLimit > 0) {
    params.set('help_limit', String(helpLimit));
  }
  const q = params.toString() ? `?${params.toString()}` : '';
  return request(`/native/flash/${encodeURIComponent(target)}${q}`);
}

export async function setNativeFlashCheckoutPath(
  target: FlashTargetKey,
  checkoutPath: string | null,
): Promise<{ ok: boolean; checkout_path: string | null; error?: string }> {
  // The ONLY sanctioned way to point KWC at a custom checkout: the
  // server validates the tree's identity before storing it. Other
  // routes' checkout_path params are inert (PR #48 round-4).
  return request(`/native/flash/${encodeURIComponent(target)}/checkout-path`, {
    method: 'PUT',
    body: JSON.stringify({ checkout_path: checkoutPath }),
  });
}

export async function getNativeFlashFieldHelp(
  target: FlashTargetKey,
  fieldId: string,
  checkoutPath?: string,
): Promise<{ field_id: string; help: string }> {
  const params = new URLSearchParams({ field_id: fieldId });
  if (checkoutPath) {
    params.set('checkout_path', checkoutPath);
  }
  return request(`/native/flash/${encodeURIComponent(target)}/field-help?${params.toString()}`);
}

export interface NativeFlashDeviceScanResult {
  target: FlashTargetKey;
  candidates: NativeFlashDeviceCandidate[];
  error: string | null;
  cached: boolean;
}

export async function scanNativeFlashDevices(
  target: FlashTargetKey,
  checkoutPath?: string,
  forceRefresh = false,
): Promise<NativeFlashDeviceScanResult> {
  const params = new URLSearchParams();
  if (checkoutPath) {
    params.set('checkout_path', checkoutPath);
  }
  if (forceRefresh) {
    params.set('force_refresh', 'true');
  }
  const q = params.toString() ? `?${params.toString()}` : '';
  // F7: a device scan shells out to hardware probes (lsusb/ls -G/canbus),
  // so a wedged tool could hang the fetch forever and silently wedge the
  // Device step's scan-settled hold. Bounded client-side: the timeout
  // turns a hang into a settled, VISIBLE error. 60 s is far above any
  // healthy Pi-class scan (~seconds).
  return request(`/native/flash/${encodeURIComponent(target)}/scan-devices${q}`, {
    signal: AbortSignal.timeout(60000),
  });
}

/** One DETECTED board's version row (backend services/firmware_status.py).
 *  Single-enum law: verdict is up_to_date|differs|unknown — the payload
 *  carries NO ordering (behind/ahead are banned end to end). */
export interface FirmwareBoardRow {
  device: string;
  mcu_name: string;
  verdict: 'up_to_date' | 'differs' | 'unknown';
  mcu_version: string;
  severity: 'red' | 'yellow' | 'green' | 'neutral';
  note: string | null;
  deprecations: string[];
}

export interface FirmwareStatusPayload {
  host_version: string;
  severity: 'red' | 'yellow' | 'green' | 'neutral';
  error: 'protocol' | 'connect' | null;
  culprit: string[];
  boards: FirmwareBoardRow[];
  target: string;
  config_error: string | null;
}

/** GET /native/flash/{target}/firmware-status. Detected candidates ride
 *  as repeated device= query params (GET + body is illegal on this
 *  fetch client) — the backend deliberately runs NO scan of its own. */
export async function getFirmwareStatus(
  target: FlashTargetKey,
  devices: string[] = [],
): Promise<FirmwareStatusPayload> {
  const params = new URLSearchParams();
  for (const device of devices) {
    params.append('device', device);
  }
  const q = params.toString() ? `?${params.toString()}` : '';
  return request(`/native/flash/${encodeURIComponent(target)}/firmware-status${q}`);
}

export async function previewNativeFlashConfig(
  target: FlashTargetKey,
  assignments: Array<{ symbol: string; value: string }>,
  checkoutPath?: string,
  helpLimit = 400,
): Promise<NativeFlashState> {
  return request(`/native/flash/${encodeURIComponent(target)}/preview`, {
    method: 'POST',
    body: JSON.stringify({ assignments, checkout_path: checkoutPath, help_limit: helpLimit }),
  });
}

export async function updateNativeFlashConfig(
  target: FlashTargetKey,
  assignments: Array<{ symbol: string; value: string }>,
  checkoutPath?: string,
  helpLimit = 400,
): Promise<NativeFlashState> {
  return request(`/native/flash/${encodeURIComponent(target)}/config`, {
    method: 'PUT',
    body: JSON.stringify({ assignments, checkout_path: checkoutPath, help_limit: helpLimit }),
  });
}

/** A build/flash request that started a background job. */
export interface NativeFlashJobStarted {
  job_id: string;
  running: true;
  target: FlashTargetKey;
  kind: 'build' | 'flash';
}

/** A build/flash request that failed validation before any job started. */
export type NativeFlashJobStartResult = NativeFlashJobStarted | NativeFlashCommandResult;

/** A wizard checklist row tracked by the job runner (derived from the
 * planner's own commands — classification lives backend-side). */
export interface NativeFlashJobStep {
  id: string;
  label: string;
  state: 'pending' | 'running' | 'done' | 'failed' | 'cancelled' | 'skipped' | 'attention';
}

export interface NativeFlashJobStatus {
  job_id: string;
  running: boolean;
  target: FlashTargetKey;
  kind: 'build' | 'flash';
  log_tail: string[];
  result: NativeFlashCommandResult | null;
  /** Forwarded by the ROUTE, not just status() — the checklist contract. */
  steps?: NativeFlashJobStep[] | null;
}

export async function startNativeFlashBuild(
  target: FlashTargetKey,
  checkoutPath?: string,
): Promise<NativeFlashJobStartResult> {
  return request(`/native/flash/${encodeURIComponent(target)}/build`, {
    method: 'POST',
    body: JSON.stringify({ checkout_path: checkoutPath }),
  });
}

export async function startNativeFlashFlash(
  target: FlashTargetKey,
  checkoutPath?: string,
  flashDevice?: string,
  flashMethod?: string,
): Promise<NativeFlashJobStartResult> {
  return request(`/native/flash/${encodeURIComponent(target)}/flash`, {
    method: 'POST',
    body: JSON.stringify({ checkout_path: checkoutPath, flash_device: flashDevice, flash_method: flashMethod }),
  });
}

export async function getNativeFlashJobStatus(
  target: FlashTargetKey,
  jobId: string,
): Promise<NativeFlashJobStatus> {
  return request(`/native/flash/${encodeURIComponent(target)}/jobs/${encodeURIComponent(jobId)}`);
}

export async function cancelNativeFlashJob(
  target: FlashTargetKey,
  jobId: string,
): Promise<{ job_id: string; cancelled: boolean }> {
  return request(`/native/flash/${encodeURIComponent(target)}/jobs/${encodeURIComponent(jobId)}/cancel`, {
    method: 'POST',
  });
}

/** Live job discovery (wizard reattach after reload/second tab).
 * `{running:false}` when the target is idle. */
export async function getActiveNativeFlashJob(
  target: FlashTargetKey,
): Promise<{ job_id: string; kind: 'build' | 'flash'; running: true } | { running: false }> {
  return request(`/native/flash/${encodeURIComponent(target)}/jobs/active`);
}

export async function downloadNativeFlashArtifact(
  target: FlashTargetKey,
  filename: string,
  checkoutPath?: string,
): Promise<Blob> {
  const q = checkoutPath ? `?checkout_path=${encodeURIComponent(checkoutPath)}` : '';
  const res = await fetch(
    `${BASE_URL}/native/flash/${encodeURIComponent(target)}/artifacts/${encodeURIComponent(filename)}${q}`,
  );
  if (!res.ok) {
    const err = await res.text();
    throw new Error(`Artifact download failed: ${err}`);
  }
  return res.blob();
}

export async function listNativeFlashProfiles(target: FlashTargetKey): Promise<NativeFlashProfileSummary[]> {
  const result = await request<{ profiles: NativeFlashProfileSummary[] }>(`/native/flash/${encodeURIComponent(target)}/profiles`);
  return result.profiles;
}

export async function loadNativeFlashProfile(target: FlashTargetKey, name: string): Promise<NativeFlashProfile> {
  return request(`/native/flash/${encodeURIComponent(target)}/profiles/${encodeURIComponent(name)}`);
}

export async function saveNativeFlashProfile(
  target: FlashTargetKey,
  profile: {
    name: string;
    checkoutPath?: string;
    flashDevice?: string;
    flashMethod?: string;
    assignments: NativeFlashProfileAssignment[];
    overwrite?: boolean;
  },
): Promise<NativeFlashProfile> {
  return request(`/native/flash/${encodeURIComponent(target)}/profiles`, {
    method: 'POST',
    body: JSON.stringify({
      name: profile.name,
      checkout_path: profile.checkoutPath,
      flash_device: profile.flashDevice,
      flash_method: profile.flashMethod,
      assignments: profile.assignments,
      overwrite: profile.overwrite ?? false,
    }),
  });
}

export async function deleteNativeFlashProfile(target: FlashTargetKey, name: string): Promise<{ status: string; name: string }> {
  return request(`/native/flash/${encodeURIComponent(target)}/profiles/${encodeURIComponent(name)}`, {
    method: 'DELETE',
  });
}

export async function loadNativeLayout(): Promise<{ layout: unknown | null }> {
  return request('/native/layout');
}

export async function saveNativeLayout(
  layout: unknown,
  opts?: { keepalive?: boolean },
): Promise<{ status: string }> {
  const body = JSON.stringify({ layout });
  // Browsers cap keepalive bodies at 64 KiB ENCODED and throw above it —
  // count bytes, not UTF-16 code units (body.length lies for multibyte
  // text). A large graph can exceed that, so fall back to a normal fetch —
  // which the unload path may abort, i.e. no worse than having no flush at all.
  const keepalive = opts?.keepalive === true && new TextEncoder().encode(body).byteLength < 60_000;
  return request('/native/layout', {
    method: 'POST',
    body,
    ...(keepalive ? { keepalive: true } : {}),
  });
}

