import type {
  ConfigFile,
  ConfigSection,
  ValidationResult,
  BoardInfo,
  ExampleConfig,
  SectionSchema,
} from '../types/config';
import type { ChatReference } from '../utils/chatReferences';
import type { WorkLedgerRow } from '../utils/chatWorkLedger';

const BASE_URL = (import.meta.env.VITE_API_URL as string | undefined) || '/api';

/** HTTP error with the response status attached, so callers can branch on it (e.g. 409). */
export class ApiError extends Error {
  status: number;

  constructor(status: number, message: string) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
  }
}

async function request<T>(url: string, options?: RequestInit): Promise<T> {
  const res = await fetch(`${BASE_URL}${url}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  const text = await res.text();
  if (!res.ok) {
    throw new ApiError(res.status, `API error ${res.status}: ${text}`);
  }

  const contentType = res.headers.get('content-type') || '';
  if (contentType.includes('application/json')) {
    return JSON.parse(text) as T;
  }

  const trimmed = text.trimStart().toLowerCase();
  if (trimmed.startsWith('<!doctype') || trimmed.startsWith('<html')) {
    throw new Error(
      'The frontend received HTML instead of JSON from the backend. '
      + 'This usually means the backend service is older than the frontend bundle or the firmware API route is missing. '
      + 'Update and restart the backend service, then refresh the page.',
    );
  }

  try {
    return JSON.parse(text) as T;
  } catch {
    throw new Error(`Invalid API response from ${url}`);
  }
}

/* ── Import ──────────────────────────────────────────── */

export async function importConfig(file: File): Promise<{
  config: ConfigFile;
  validation: ValidationResult;
  board_info: BoardInfo;
}> {
  const formData = new FormData();
  formData.append('file', file);
  const res = await fetch(`${BASE_URL}/import`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) throw new Error(`Import failed: ${res.statusText}`);
  return res.json();
}

export interface ProjectImportResult {
  files: Record<string, {
    config: ConfigFile;
    validation: ValidationResult;
    board_info: BoardInfo;
  }>;
  project: {
    main_file: string;
    mcus: Array<{ name: string; file: string; params: Record<string, string> }>;
    includes: Array<{ path: string; resolved: boolean; filename: string | null }>;
    file_count: number;
  };
}

export async function importProject(files: File[]): Promise<ProjectImportResult> {
  const formData = new FormData();
  for (const file of files) {
    formData.append('files', file);
  }
  const res = await fetch(`${BASE_URL}/import-project`, {
    method: 'POST',
    body: formData,
  });
  if (!res.ok) throw new Error(`Project import failed: ${res.statusText}`);
  return res.json();
}

export async function parseConfigText(
  text: string,
  filename = 'printer.cfg',
): Promise<{ config: ConfigFile; validation: ValidationResult }> {
  return request('/parse', {
    method: 'POST',
    body: JSON.stringify({ text, filename }),
  });
}

/* ── Validate ────────────────────────────────────────── */

export async function validateConfig(
  config: ConfigFile,
  options?: { gcodeRegistry?: boolean },
): Promise<ValidationResult> {
  return request('/validate', {
    method: 'POST',
    body: JSON.stringify(
      options?.gcodeRegistry === false
        ? { ...config, gcode_registry: false }
        : config,
    ),
  });
}

export async function validateProject(
  configFiles: Record<string, ConfigFile>,
  options?: { gcodeRegistry?: boolean },
): Promise<Record<string, ValidationResult>> {
  const result = await request<{ files: Record<string, ValidationResult> }>('/validate-project', {
    method: 'POST',
    body: JSON.stringify({
      config_files: Object.values(configFiles),
      // gcode command registry scan: ON for the editor UI; the AI-draft
      // pipeline passes false so command-name findings stay out of the
      // chat retry loop (they would join the blocking issue set).
      ...(options?.gcodeRegistry === false ? { gcode_registry: false } : {}),
    }),
  });
  return result.files;
}

export async function acknowledgeWarning(section: ConfigSection): Promise<{ status: string; file: string }> {
  return request('/warning-acknowledgements', {
    method: 'POST',
    body: JSON.stringify({ section }),
  });
}

export async function acknowledgeDuplicateWarning(section: ConfigSection): Promise<{ status: string; file: string; section_type: string }> {
  return request('/warning-acknowledgements/duplicate', {
    method: 'POST',
    body: JSON.stringify({ section }),
  });
}

/** Bulk-acknowledge warning findings by stable identity (Phase 4 save gate).
 *  Send each finding's `extra` back verbatim (gcode registry findings carry
 *  the command name; everything else ''). The backend normalizes per code. */
export async function acknowledgeWarningsBulk(identities: Array<{
  file: string;
  code: string;
  section: string;
  param: string;
  extra?: string;
}>): Promise<{ status: string; file: string; count: number }> {
  return request('/warning-acknowledgements/bulk', {
    method: 'POST',
    body: JSON.stringify({ identities }),
  });
}

/** Every stored acknowledgement across the three ack stores (Settings >
 *  Acknowledgements manager). Keys are verbatim store entries. */
export interface AcknowledgementList {
  sections: string[];
  duplicate_section_types: string[];
  identities: string[];
}

export async function listAcknowledgements(): Promise<AcknowledgementList> {
  return request<AcknowledgementList>('/warning-acknowledgements');
}

export type AcknowledgementKind = 'section' | 'duplicate' | 'identity';

export async function removeAcknowledgement(
  kind: AcknowledgementKind,
  key: string,
): Promise<{ status: string; kind: string; removed: number }> {
  return request('/warning-acknowledgements', {
    method: 'DELETE',
    body: JSON.stringify({ kind, key }),
  });
}

export async function clearAllAcknowledgements(): Promise<{
  status: string;
  sections: number;
  duplicate_section_types: number;
  identities: number;
}> {
  return request('/warning-acknowledgements/all', { method: 'DELETE' });
}

/* ── Export ───────────────────────────────────────────── */

export async function exportConfig(config: ConfigFile): Promise<string> {
  const res = await fetch(`${BASE_URL}/export`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(config),
  });
  if (!res.ok) throw new Error(`Export failed: ${res.statusText}`);
  return res.text();
}

export async function exportProject(project: unknown): Promise<{ files: Record<string, string> }> {
  return request('/export-project', {
    method: 'POST',
    body: JSON.stringify({ project }),
  });
}

/* ── Generate ────────────────────────────────────────── */

export async function generateConfig(opts: {
  template?: string;
  kinematics?: string;
  board_name?: string;
}): Promise<{ config: ConfigFile; validation: ValidationResult }> {
  return request('/generate', {
    method: 'POST',
    body: JSON.stringify(opts),
  });
}

/* ── Examples ────────────────────────────────────────── */

/** Client-side fuzzy match — mirrors backend logic, used when API unavailable. */
function _fuzzyMatchStatic(query: string, examples: ExampleConfig[]): ExampleConfig[] {
  const qLower = query.toLowerCase();
  const parts = qLower.split(/\s+/).filter(Boolean);
  const scored: [number, ExampleConfig][] = [];
  for (const ex of examples) {
    let score = 0;
    const n = ex.name.toLowerCase();
    const tags = ex.tags.map((t) => t.toLowerCase());
    if (qLower === n) {
      score += 100;
    } else if (n.includes(qLower)) {
      score += 50;
    } else {
      const all = n + ' ' + tags.join(' ');
      const hits = parts.filter((p) => all.includes(p)).length;
      if (hits > 0) score += (hits / parts.length) * 30;
    }
    for (const p of parts) for (const t of tags) {
      if (t.includes(p)) score += 5;
      if (t === p) score += 10;
    }
    if (score > 0) scored.push([score, ex]);
  }
  scored.sort((a, b) => b[0] - a[0]);
  return scored.slice(0, 100).map(([, ex]) => ex);
}

let _staticExamples: ExampleConfig[] | null = null;
async function _loadStaticExamples(): Promise<ExampleConfig[]> {
  if (_staticExamples) return _staticExamples;
  const res = await fetch('/reference/examples.json');
  if (!res.ok) throw new Error('Static examples unavailable');
  const data = await res.json() as { examples: ExampleConfig[] };
  _staticExamples = data.examples;
  return _staticExamples;
}

export async function listExamples(): Promise<{ examples: ExampleConfig[] }> {
  try {
    return await request('/examples');
  } catch {
    const examples = await _loadStaticExamples();
    return { examples };
  }
}

export async function searchExamples(q: string): Promise<{ results: ExampleConfig[] }> {
  try {
    return await request(`/examples/search?q=${encodeURIComponent(q)}`);
  } catch {
    const examples = await _loadStaticExamples();
    return { results: q.trim() ? _fuzzyMatchStatic(q, examples) : examples };
  }
}

export async function getExample(filename: string): Promise<{
  config: ConfigFile;
  raw_text: string;
}> {
  return request(`/examples/${encodeURIComponent(filename)}`);
}

export async function getConfigReference(): Promise<{ content: string; source?: 'installed' | 'bundled' }> {
  return request('/reference/config-reference');
}

export interface KlipperDocResponse {
  filename: string;
  content: string;
}

export async function getKlipperDoc(filename: string): Promise<KlipperDocResponse> {
  return request(`/reference/klipper-docs/${encodeURIComponent(filename)}`);
}

/* ── Schema ──────────────────────────────────────────── */

async function fetchSchema(): Promise<{ schemas: Record<string, SectionSchema> }> {
  try {
    return await request('/schema');
  } catch {
    const res = await fetch('/reference/schema.json');
    if (!res.ok) throw new Error('Static schema unavailable');
    return res.json() as Promise<{ schemas: Record<string, SectionSchema> }>;
  }
}

// In-flight dedupe: the App mount effect and the startup read both call this
// on every cold start; without it the host answers /schema twice per load.
// Deduped per FLIGHT, not cached per session — the next page load fetches
// fresh schemas.
let schemaInFlight: Promise<{ schemas: Record<string, SectionSchema> }> | null = null;

export function getSchema(): Promise<{ schemas: Record<string, SectionSchema> }> {
  if (!schemaInFlight) {
    schemaInFlight = fetchSchema().finally(() => {
      schemaInFlight = null;
    });
  }
  return schemaInFlight;
}

export async function getSectionSchema(sectionType: string): Promise<SectionSchema> {
  return request(`/schema/${encodeURIComponent(sectionType)}`);
}

/* ── Projects ────────────────────────────────────────── */

export async function saveProject(data: unknown): Promise<{ status: string; name: string }> {
  return request('/projects/save', {
    method: 'POST',
    body: JSON.stringify(data),
  });
}

export async function listProjects(): Promise<{
  projects: Array<{ name: string; files: string[]; has_layout: boolean }>;
}> {
  return request('/projects');
}

export async function loadProject(name: string): Promise<{
  name: string;
  configs: Record<string, ConfigFile>;
  layout: unknown;
}> {
  return request(`/projects/${encodeURIComponent(name)}`);
}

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

export interface NativeFlashArtifactDeleteResult {
  status: string;
  target: FlashTargetKey;
  display_name: string;
  filename: string;
  checkout_path: string;
  out_path: string;
  artifacts: NativeFlashArtifact[];
  primary_artifact: NativeFlashArtifact | null;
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

export type NativeFirmwareArtifact = NativeFlashArtifact;
export type NativeFirmwareChoiceOption = NativeFlashChoiceOption;
export type NativeFirmwareField = NativeFlashField;
export type NativeFirmwareState = NativeFlashState;
export type NativeFirmwareBuildResult = NativeFlashCommandResult;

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

export async function deleteNativeFlashArtifact(
  target: FlashTargetKey,
  filename: string,
  checkoutPath?: string,
): Promise<NativeFlashArtifactDeleteResult> {
  const q = checkoutPath ? `?checkout_path=${encodeURIComponent(checkoutPath)}` : '';
  return request(`/native/flash/${encodeURIComponent(target)}/artifacts/${encodeURIComponent(filename)}${q}`, {
    method: 'DELETE',
  });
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

export async function getNativeFirmwareState(klipperPath?: string): Promise<NativeFirmwareState> {
  return getNativeFlashState('klipper', klipperPath);
}

export async function updateNativeFirmwareConfig(
  assignments: Array<{ symbol: string; value: string }>,
  klipperPath?: string,
): Promise<NativeFirmwareState> {
  return updateNativeFlashConfig('klipper', assignments, klipperPath);
}

export async function downloadNativeFirmwareArtifact(
  filename: string,
  klipperPath?: string,
): Promise<Blob> {
  return downloadNativeFlashArtifact('klipper', filename, klipperPath);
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

export async function deleteNativeLayout(): Promise<{ status: string }> {
  return request('/native/layout', {
    method: 'DELETE',
  });
}



/* ── AI Chat ─────────────────────────────────────────── */

export type AiChatRole = 'system' | 'user' | 'assistant';

export interface AiChatRequest {
  messages: Array<{ role: AiChatRole; content: string }>;
  apiKey: string;
  model?: string;
  apiUrl?: string;
  apiProvider?: string;
  /** Client-generated id used to signal a user-initiated stop. */
  requestId?: string;
  /** Maximum number of tokens the provider should generate. */
  maxTokens?: number;
  /** Sampling temperature for the provider (0-2). Omit for provider default. */
  temperature?: number;
  /** Tool-calling protocol override: 'auto' (scheme split), 'native', 'text'. */
  toolProtocol?: 'auto' | 'native' | 'text';
  /**
   * Reasoning effort for openai-compatible endpoints ('default' = send
   * nothing). The backend forwards the string verbatim as top-level
   * reasoning_effort and ONLY for that provider.
   */
  reasoningEffort?: string;
  /**
   * Loaded user-config content (filename -> {content, label}) for the
   * backend's config-grounding fallback. Held server-side only — it is NOT
   * injected into the prompt; the backend uses it when the model answers a
   * question without calling any tool.
   */
  contextFiles?: Record<string, { content: string; label: string }>;
  /**
   * Context the user attached explicitly in the docked panel — highlighted
   * line ranges, pinned tree rows. Sent structured; the backend renders them
   * into one trailing system message (omitted entirely when empty, so an
   * ordinary turn's prompt is byte-identical to before this feature).
   */
  context_references?: ChatReference[];
  /**
   * Names of the skills whose load_skill actually ran in this conversation
   * (derived client-side from the stored tool trace — utils/chatSkillTrace).
   * Conversation-scoped sticky armament (W4-R2 generalization of the old
   * editSkillLoaded boolean): names whose load_skill actually ran —
   * 'config-editing' starts the backend gate open and re-injects the edit
   * body with the write tools (atomic armament); sticky knowledge skills
   * ('macro-authoring') re-inject their body at the trailing seam and
   * NEVER arm write tools. Harness `editSkill` (backend-only field) still
   * wins for the edit gate.
   */
  loadedSkills?: string[];
  /**
   * Conversation work-ledger (W6): per-section outcomes of the model's
   * write tools — staged rows plus kept/undone decisions plus failures
   * with the harness's own error line (derived client-side from the
   * stored tool trace + workLedgerStore, utils/chatWorkLedger). Names +
   * verdicts only — no payloads. The backend renders it verbatim as one
   * trailing system message and never interprets it (review law).
   * Omitted when empty.
   */
  workLedger?: WorkLedgerRow[];
  /**
   * C1 cache-stability: the absolute user-turn count of the sent trail
   * INCLUDING the message being sent — the same count law as each row's
   * turnOrdinal (utils/chatWorkLedger.countUserTurns). Lets the backend
   * renderer anchor offset-only rows on an absolute turn instead of
   * re-deriving a moving "previous turn" label, keeping the ledger block
   * append-only so the provider's prefix cache survives across turns.
   * Meaningless without a workLedger; ignored when absent (legacy).
   */
  workLedgerCurrentTurn?: number;
  /**
   * W8 pre-flight: the model's REAL context window already probed this
   * session via /ai/context-window (contextPressureStore). Lets the
   * backend refuse an obviously-over prompt without a provider round-trip
   * (llama.cpp hangs instead of erroring there). Omitted/null when the
   * probe hasn't settled or doesn't match this exact apiUrl+model — the
   * backend then never blocks (W7 law: silence over guessing).
   */
  knownContextWindow?: number | null;
}


export interface AiToolCallDetail {
  name: string;
  /** JSON string of the tool arguments (capped server-side). */
  arguments: string;
  /** Text result of the tool execution (capped server-side). */
  output: string;
  outputTruncated?: boolean;
}

/** One provider call inside a /ai/chat run (W7 keeps promptTokens for pressure). */
export interface AiChatUsageEvent {
  promptTokens?: number | null;
  completionTokens: number;
  reasoningTokens?: number | null;
  /** C3: cached prefix tokens of this request's prompt (llama.cpp/OpenAI
   *  prompt_tokens_details.cached_tokens; Anthropic cache_read_input_tokens).
   *  Undefined when the provider doesn't report cache telemetry. */
  cachedTokens?: number | null;
  finishReason: string;
  /** Which leg of the loop produced it ('initial', 'steer-N', 'retry', …). */
  context?: string;
}

export interface AiChatUsage {
  completionTokens: number;
  reasoningTokens: number;
  ackReprompts?: number;
  /** Prompt tokens of the LAST provider call that reported usage. */
  lastPromptTokens?: number | null;
  /** C3: cached prefix tokens of that same last call — the prefix the NEXT
   *  turn continues from. Null/undefined when no call reported it. */
  lastCachedTokens?: number | null;
  events: AiChatUsageEvent[];
  truncated: boolean;
}

export interface AiChatResponse {
  content?: string;
  error?: string;
  /**
   * W8: structured error kind on the /ai/chat error payload. Currently
   * only 'context_overflow' (pre-flight refusal or mapped provider
   * context-length error) — the banner keys on THIS, never on the prose.
   */
  errorCode?: string;
  stopped?: boolean;
  mcpToolTurns?: number;
  mcpToolNames?: string[];
  /**
   * Per-request provider usage (W7): `lastPromptTokens` is the prompt size
   * of the LATEST provider call in the loop — the context-pressure signal.
   * Null/undefined whenever a provider omits usage.prompt_tokens.
   */
  usage?: AiChatUsage;
  /** Executed tool calls with arguments + output, in execution order. */
  toolCalls?: AiToolCallDetail[];
  /** Number of empty-response re-prompts the backend performed before content. */
  repromptCount?: number;
  /**
   * Tool-mediated editing (product behavior): changes staged by the
   * config_edit/config_write write tools. Server-validated (delta vs the
   * sent live state); the approval-card rail consumes these INSTEAD of
   * parsing prose cfg blocks. Null when nothing was staged.
   */
  pendingEdits?: PendingConfigEdit[] | null;
  /** Write-tool call count for this reply (Gate 1 oscillation telemetry). */
  editAttempts?: number | null;
  /**
   * Post-hoc edit review: the request's whole change set — one record per
   * edit the model made, in order, plus the summary grouped by file and
   * section. Null when nothing was staged.
   */
  changeSet?: ChangeSetPayload | null;
  /** Mid-loop steers the user sent while this request ran ({turn, text}). */
  steers?: Array<{ turn: number; text: string }>;
}

/**
 * One edit the model made (backend: EditSession._record_edit). Identity is
 * its file and section — never a line number, which is navigation plumbing.
 */
export interface ChangeSetEdit {
  id: string;
  file: string;
  section: string;
  /** set_param only; '' for body ops. */
  key: string;
  op: string;
  summary: string;
  added: number;
  removed: number;
  /** Compact unified diff of this op alone — what a collapsed row unfolds. */
  diffText: string;
  advisories?: Array<{ severity?: string; section?: string; param?: string; message?: string }>;
  /** A later edit rewrote this same target: shown, but not counted. */
  superseded: boolean;
  supersededBy: string;
}

export interface ChangeSetSection {
  file: string;
  section: string;
  added: number;
  removed: number;
  /** Ids of the surviving edits in this section, in order. */
  edits: string[];
  advisories: { error: number; warning: number; other: number };
}

export interface ChangeSetFile {
  file: string;
  added: number;
  removed: number;
  sections: ChangeSetSection[];
  /**
   * The file as it stood BEFORE this request's first edit to it — the frame
   * the text view's pane diffs against, so it can show the WHOLE document
   * with the changed lines marked instead of the neighbourhood of each hunk
   * (SIR 2026-10-03). The client already holds the current text (it is the
   * buffer); this half only ever existed server-side. Shipped once per FILE,
   * never once per edit — that is what `ChangeSetEdit.diffText` is for.
   *
   * Absent on a payload from a server that predates it; the pane then falls
   * back to rendering the rows' own diffs.
   */
  beforeText?: string;
}

export interface ChangeSetPayload {
  /** Chronological — the transcript is history, so order carries meaning. */
  edits: ChangeSetEdit[];
  /** Grouped — the decision surface, so identity is what matters. */
  files: ChangeSetFile[];
  totalAdded: number;
  totalRemoved: number;
  createdFiles: string[];
}

/** One staged write-tool change (backend services/ai_edit_tools.py). */
export interface PendingConfigEdit {
  file: string;
  op: string;
  summary: string;
  /** Full post-op content of the file ('' when op === 'delete_file'). */
  newText: string;
  /** New warnings the server attached (non-blocking). */
  advisories?: Array<{
    filename: string;
    severity: string;
    section: string;
    param: string;
    message: string;
    code?: string;
  }>;
}

/**
 * Thrown when the user presses Stop and the backend confirms cancellation
 * (or the client-side AbortController fires).
 */
export class ChatStoppedError extends Error {
  constructor() {
    super('Chat stopped by user.');
    this.name = 'ChatStoppedError';
  }
}

/**
 * W8: thrown when the backend answers the structured context-overflow
 * error (its own pre-flight refusal, or a provider context-length error it
 * mapped). Typed so ChatDialog can show the actionable overflow banner
 * instead of the generic red error text — the two share no prose matching.
 */
export class AiContextOverflowError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'AiContextOverflowError';
  }
}

export interface ListModelsResponse {
  models: string[];
  error?: string;
}

/** Credentials shape for the W7 context-window probe (same as /ai/models). */
export interface ContextWindowCredentials {
  apiKey: string
  apiUrl: string;
  /** Provider id ('openai-compatible', 'chatgpt', …) — the backend validates. */
  apiProvider: string;
  model: string;
}

/**
 * Probe the provider for the model's REAL context window (router n_ctx,
 * not the model card). Best-effort by contract: any failure answers null
 * and the caller stays silent rather than guessing a budget.
 */
export async function fetchContextWindow(creds: ContextWindowCredentials): Promise<number | null> {
  try {
    const res = await fetch('/ai/context-window', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(creds),
    });
    if (!res.ok) return null;
    const data = (await res.json()) as { contextWindow?: number | null };
    return typeof data.contextWindow === 'number' && data.contextWindow > 0 ? data.contextWindow : null;
  } catch {
    return null;
  }
}

/**
 * List models available from the configured provider.
 *
 * Goes through the backend (/ai/models) instead of the browser hitting the
 * provider directly: cloud endpoints would CORS-fail from the SPA, and the
 * API key belongs in a request body, not a query string. The backend derives
 * the provider's model-list URL from the chat URL and returns just the ids.
 */
export async function listModels(
  provider: string,
  apiUrl: string,
  apiKey = '',
): Promise<ListModelsResponse> {
  try {
    const res = await fetch('/ai/models', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ apiProvider: provider, apiUrl, apiKey }),
    });
    if (!res.ok) {
      return { models: [], error: `Failed to list models (HTTP ${res.status})` };
    }
    const data = (await res.json()) as ListModelsResponse;
    return {
      models: Array.isArray(data.models) ? data.models : [],
      error: data.error,
    };
  } catch {
    return { models: [], error: 'Failed to reach the backend' };
  }
}

export interface ReasoningLevelsResponse {
  levels: string[];
  /** 'props' = authoritative from the endpoint; null = nothing advertised. */
  source: 'props' | null;
  error?: string;
}

/**
 * Probe the reasoning-effort levels an OpenAI-compatible endpoint accepts
 * for ONE model (same server-side-proxy rationale as listModels: CORS + key
 * handling). Probing a router may boot the model, so only the SELECTED model
 * is ever probed — never the whole list.
 */
export async function probeReasoningLevels(
  provider: string,
  apiUrl: string,
  apiKey: string,
  model: string,
): Promise<ReasoningLevelsResponse> {
  try {
    const res = await fetch('/ai/reasoning-levels', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ apiProvider: provider, apiUrl, apiKey, model }),
    });
    if (!res.ok) {
      return { levels: [], source: null, error: `Failed to probe reasoning levels (HTTP ${res.status})` };
    }
    const data = (await res.json()) as ReasoningLevelsResponse;
    return {
      levels: Array.isArray(data.levels) ? data.levels : [],
      source: data.source === 'props' ? 'props' : null,
      error: data.error,
    };
  } catch {
    return { levels: [], source: null, error: 'Failed to reach the backend' };
  }
}

export async function aiChat(req: AiChatRequest, signal?: AbortSignal): Promise<AiChatResponse> {
  const res = await fetch('/ai/chat', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
    signal,
  });
  if (!res.ok) throw new Error(`AI chat failed: ${res.statusText}`);
  const data = (await res.json()) as AiChatResponse;
  if (data.stopped) throw new ChatStoppedError();
  return data;
}

/**
 * Best-effort request to cancel an in-flight /ai/chat call.
 * The client-side AbortController already stops the UI wait; this tells
 * the backend to stop spending provider calls / tool work.
 */
export async function stopChat(requestId: string): Promise<void> {
  try {
    await fetch('/ai/chat/stop', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requestId }),
    });
  } catch {
    // Best-effort only — ignore network failures here.
  }
}

// ── Mid-loop progress (Phase 6.5.4) ──────────────────────────────────

export interface ChatProgressPoll {
  pending: boolean;
  turn?: number;
  narration?: string;
  toolNames?: string[];
  elapsedMs?: number;
  /**
   * The change set as it accumulates (post-hoc review): per-file NET text,
   * the same shape the finished reply carries, so the client applies
   * snapshots idempotently instead of replaying deltas.
   */
  stagedEdits?: PendingConfigEdit[];
  changeSet?: ChangeSetPayload | null;
}

/** Poll mid-loop progress for an in-flight /ai/chat request. Best-effort:
 *  any network/parse failure reads as "no progress" (display-only rail). */
export async function pollChatProgress(requestId: string): Promise<ChatProgressPoll> {
  try {
    const res = await fetch(`/ai/chat/progress?requestId=${encodeURIComponent(requestId)}`);
    if (!res.ok) return { pending: false };
    const data = (await res.json()) as ChatProgressPoll;
    return data && data.pending === true ? data : { pending: false };
  } catch {
    return { pending: false };
  }
}

// ── Mid-loop steering (post-hoc review, 2026-10-02) ──────────────────

export interface SteerResult {
  accepted: boolean;
  queued?: number;
  reason?: string;
}

/**
 * Send a mid-request steer: the user's message is queued and injected as a
 * real user turn at the next tool-turn boundary of the in-flight request.
 * `accepted: false` means there is nothing in flight — the caller should
 * treat the message as an ordinary new turn instead.
 */
export async function steerChat(requestId: string, message: string): Promise<SteerResult> {
  try {
    const res = await fetch('/ai/chat/steer', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ requestId, message }),
    });
    if (!res.ok) return { accepted: false };
    return (await res.json()) as SteerResult;
  } catch {
    return { accepted: false };
  }
}

// ── Approval gate (tool-mediated edits, Phase 2) ─────────────────────

export interface ApprovalCard {
  approvalId: string;
  file: string;
  op: string;
  summary: string;
  diff: { file: string; before: string; after: string } | null;
  advisories: Array<{ severity?: string; section?: string; param?: string; message?: string }>;
  /** Seconds remaining before auto-decline (backend clock, per poll). */
  timeoutSeconds: number;
}

export type ApprovalPoll = ({ pending: false } | ({ pending: true } & ApprovalCard));

/** Poll the pending approval card for an in-flight /ai/chat request. */
export async function pollChatApproval(requestId: string): Promise<ApprovalPoll> {
  try {
    const res = await fetch(`/ai/chat/approval?requestId=${encodeURIComponent(requestId)}`);
    if (!res.ok) return { pending: false };
    const data = (await res.json()) as ApprovalPoll;
    return data && data.pending === true ? data : { pending: false };
  } catch {
    return { pending: false };
  }
}

export interface ApprovalDecisionResult {
  status: 'ok' | 'not_found' | 'already_decided' | 'invalid' | 'invalidated';
  reason?: string;
  newErrors?: Array<{ section?: string; param?: string; message?: string }>;
}

/**
 * Decide a pending approval card. An approve carries the frontend's
 * LATEST file contents so the server re-validates (manual edits during
 * the pending window never clobber); 'invalidated' means the card is
 * still open with a reason.
 */
export async function decideChatApproval(
  approvalId: string,
  decision: 'approve' | 'decline',
  contextFiles: Record<string, { content: string; label: string }>,
  reason = '',
): Promise<ApprovalDecisionResult> {
  const res = await fetch('/ai/chat/approval', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ approvalId, decision, reason, contextFiles }),
  });
  if (!res.ok) throw new Error(`Approval decision failed: ${res.statusText}`);
  return (await res.json()) as ApprovalDecisionResult;
}

// ── AI state + chat history (local files, gitignored) ────────────────

export interface AiStateFile {
  settings?: unknown;
  messages?: unknown[];
}

export interface AiHistoryFile {
  conversations?: unknown[];
}

/** Load AI settings + the in-progress conversation from the local file. */
export async function loadAiState(): Promise<AiStateFile> {
  try {
    const res = await fetch('/ai/state');
    if (!res.ok) return {};
    return (await res.json()) as AiStateFile;
  } catch {
    return {};
  }
}

/** Persist AI settings + the in-progress conversation to the local file. */
export async function saveAiState(state: AiStateFile): Promise<void> {
  try {
    const res = await fetch('/ai/state', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(state),
    });
    // Best-effort — a failed save must not break the chat UI, but a
    // rejected POST (500, proxy error) is invisible without this line:
    // the transcript just never persists (PR #50 C3).
    if (!res.ok) console.warn(`ai state save rejected: HTTP ${res.status}`);
  } catch {
    // transport-level failure — same best-effort posture
  }
}

/** One saved conversation WITHOUT its message bodies (slim list entry).
 *  The archive's bodies are mostly tool traces + edit-diff text (multi-MB
 *  on a well-used printer); a page load only renders this list. */
export interface AiConversationMeta {
  id: string;
  title: string;
  timestamp: number;
  messageCount: number;
  userCount: number;
  assistantCount: number;
}

/** Slim history list — the default page-load payload. */
export async function loadAiHistoryMeta():
  Promise<{ slim?: boolean; conversations?: AiConversationMeta[] | unknown[] }> {
  try {
    const res = await fetch('/ai/history');
    if (!res.ok) return {};
    return await res.json();
  } catch {
    return {};
  }
}

/** One conversation's full body, fetched lazily when it is opened.
 *  Resolves null when the conversation is gone (404 or transport error). */
export async function getAiHistoryConversation(id: string): Promise<unknown | null> {
  try {
    const res = await fetch(`/ai/history/${encodeURIComponent(id)}`);
    if (!res.ok) return null;
    return (await res.json())?.conversation ?? null;
  } catch {
    return null;
  }
}

/** Prepend one conversation server-side (the meta-only store cannot
 *  rewrite the whole archive — it does not hold the other bodies). */
export async function appendAiHistoryConversation(conversation: unknown): Promise<void> {
  try {
    const res = await fetch('/ai/history/append', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conversation }),
    });
    // A silently rejected append loses a whole conversation at reload
    // (PR #50 C3) — same best-effort posture, but say so.
    if (!res.ok) console.warn(`ai history append rejected: HTTP ${res.status}`);
  } catch {
    // Best-effort — a failed save shouldn't break the chat UI.
  }
}

/** Remove one conversation from the file server-side. */
export async function deleteAiHistoryConversationFile(id: string): Promise<void> {
  try {
    await fetch('/ai/history/delete', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id }),
    });
  } catch {
    // Best-effort.
  }
}

/** Empty the history file server-side. */
export async function clearAiHistoryFile(): Promise<void> {
  try {
    await fetch('/ai/history/clear', { method: 'POST' });
  } catch {
    // Best-effort.
  }
}

/** Persist the saved chat history to the local file. */
export async function saveAiHistory(history: AiHistoryFile): Promise<void> {
  try {
    await fetch('/ai/history', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(history),
    });
  } catch {
    // Best-effort — a failed save shouldn't break the chat UI.
  }
}

/** G-code registry projection for editor completion (same source as validation). */
export interface GcodeCommandsPayload {
  source_rev: string | null;
  commands: Record<
    string,
    {
      requires_sections: string[];
      requires_mode: string | null;
      requires_flags: Record<string, string>;
      extra: string | null;
      simulated: boolean;
    }
  >;
}

/** Load the G-code command registry once for completion. Returns null when the
 *  backend is unreachable — completion then falls back to project symbols. */
export async function getGcodeCommands(): Promise<GcodeCommandsPayload | null> {
  try {
    const res = await fetch('/api/gcode-commands');
    if (!res.ok) return null;
    return (await res.json()) as GcodeCommandsPayload;
  } catch {
    return null;
  }
}
