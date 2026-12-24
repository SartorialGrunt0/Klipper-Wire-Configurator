/**
 * restartAnalysis — pure restart-failure analysis helpers behind the Apply
 * dialog's "Analyze with AI" flow (LF-F8b move-only extraction; bodies
 * moved verbatim from components/dialogs/ApplyDialog.tsx). Pure: no store,
 * no api, no JSX — ApplyDialog's restart poll is deliberately NOT here
 * (D-19 defers the poll adoption; it stays byte-identical in the dialog).
 */
import type { ConfigFile } from '../types/config';

const ERROR_SECTION_RE = /section ['"]([^'"]+)['"]/i;
const AI_CONTEXT_CHAR_LIMIT = 40_000;

export function truncateAiContext(content: string, limit = AI_CONTEXT_CHAR_LIMIT): string {
  if (content.length <= limit) {
    return content;
  }

  return `${content.slice(0, limit)}\n\n# Context truncated after ${limit} characters.`;
}

export function normalizeSectionHeader(value: string): string {
  return value
    .trim()
    .replace(/^\[/, '')
    .replace(/\]$/, '')
    .replace(/\s+/g, ' ')
    .toLowerCase();
}

export function findPrinterConfigFilename(filenames: string[]): string | null {
  return filenames.find((filename) => filename.toLowerCase() === 'printer.cfg')
    ?? filenames.find((filename) => filename.toLowerCase().endsWith('/printer.cfg'))
    ?? null;
}

export function extractSectionNameFromRestartFailure(restartMessage: string, restartErrors: string[]): string | null {
  for (const candidate of [restartMessage, ...restartErrors]) {
    const match = ERROR_SECTION_RE.exec(candidate);
    if (match?.[1]) {
      return match[1].trim();
    }
  }

  return null;
}

export function findSectionLocation(
  configFiles: Record<string, ConfigFile>,
  sectionName: string,
): { filename: string; sectionIndex: number } | null {
  const normalizedTarget = normalizeSectionHeader(sectionName);

  for (const [filename, configFile] of Object.entries(configFiles)) {
    for (let sectionIndex = 0; sectionIndex < configFile.sections.length; sectionIndex += 1) {
      const section = configFile.sections[sectionIndex];
      const normalizedCandidates = [
        section.full_header,
        `[${section.full_header}]`,
        section.section_name ? `${section.section_type} ${section.section_name}` : section.section_type,
      ].map(normalizeSectionHeader);

      if (normalizedCandidates.includes(normalizedTarget)) {
        return { filename, sectionIndex };
      }
    }
  }

  return null;
}

export function extractSectionSnippet(fileText: string, configFile: ConfigFile, sectionIndex: number): string | null {
  const section = configFile.sections[sectionIndex];
  if (!section) {
    return null;
  }

  const lines = fileText.split(/\r?\n/);
  const startLine = Math.max(section.line_number - 1, 0);
  const nextSection = configFile.sections[sectionIndex + 1];
  const endLine = nextSection
    ? Math.max(nextSection.line_number - 1, startLine + 1)
    : lines.length;
  const snippet = lines.slice(startLine, endLine).join('\n').trim();

  return snippet || null;
}

export function buildRestartAnalysisPrompt(args: {
  restartMessage: string;
  restartErrors: string[];
  logPath: string | null;
  logExcerpt: string;
  printerConfigFilename: string | null;
  printerConfigText: string | null;
  sectionName: string | null;
  sectionFilename: string | null;
  sectionText: string | null;
}): string {
  const sections: string[] = [
    'A Klipper FIRMWARE_RESTART failed immediately after saving the current config. Diagnose the root cause and provide the minimal config fix.',
    'Return only the changed Klipper sections inside fenced cfg code blocks. If the fix belongs in a file other than printer.cfg, start that cfg block with a first comment line exactly like "# file: <filename>". After the cfg block, briefly explain the fix.',
    `Restart result:\n${args.restartMessage}`,
  ];

  if (args.restartErrors.length > 0) {
    sections.push([
      'Recent Klipper error lines:',
      '```text',
      args.restartErrors.join('\n'),
      '```',
    ].join('\n'));
  }

  if (args.logExcerpt.trim()) {
    sections.push([
      `Relevant klippy.log excerpt${args.logPath ? ` from ${args.logPath}` : ''}:`,
      '```text',
      args.logExcerpt,
      '```',
    ].join('\n'));
  }

  if (args.printerConfigFilename && args.printerConfigText) {
    sections.push([
      `Current ${args.printerConfigFilename}:`,
      '```cfg',
      truncateAiContext(args.printerConfigText),
      '```',
    ].join('\n'));
  }

  if (args.sectionName && args.sectionText) {
    sections.push([
      `Config section mentioned by the error${args.sectionFilename ? ` in ${args.sectionFilename}` : ''}:`,
      '```cfg',
      args.sectionText,
      '```',
    ].join('\n'));
  }

  return sections.join('\n\n');
}
