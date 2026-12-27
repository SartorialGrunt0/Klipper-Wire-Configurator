import type {
  BoardInfo,
  ConfigFile,
  ConfigSection,
  ExampleConfig,
  SectionSchema,
  ValidationResult,
} from '../../types/config';
import { BASE_URL, request } from './http';

/* ── Import ──────────────────────────────────────────── */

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

