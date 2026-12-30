/**
 * Shared utility functions and constants for the AI Chat feature.
 *
 * Pure functions — no React state or hooks.
 *
 * Phase 3 cleanup: the provider config and printer-memory groups moved to
 * dedicated modules (chatProviders.ts, printerMemory.ts). The draft
 * validation group (draftValidation.ts) was deleted with the prose edit
 * path in the Phase-4 ratchet (2026-09-22).
 */

// ── Config Context Helpers ──────────────────────────────────────────

const CONFIG_CODE_LANGUAGES = new Set(['', 'cfg', 'conf', 'ini', 'klipper', 'printercfg']);

// ── Config Separator Normalisation ─────────────────────────────────

/**
 * Rewrite `key = value` parameter assignments to `key: value` inside
 * fenced cfg code blocks.
 *
 * Deterministic post-processing that replaces the previous AI re-query
 * (which asked the model to rewrite its own reply). Only touches lines
 * that look like a Klipper parameter assignment (`name = value` at line
 * start, optionally commented), leaving gcode, Jinja expressions, and
 * prose untouched.
 */
export function rewriteConfigEqualsSeparators(content: string): string {
  const codeBlockPattern = /```([^\n`]*)\n([\s\S]*?)```/g;
  return content.replace(codeBlockPattern, (whole, language: string, block: string) => {
    if (!CONFIG_CODE_LANGUAGES.has(language.trim().toLowerCase())) {
      return whole;
    }
    const rewritten = block
      .split(/\r?\n/)
      .map((line) => line.replace(
        /^(\s*)(#?\s*[A-Za-z0-9_][A-Za-z0-9_-]*)\s*=\s*(.*)$/,
        (_match, indent: string, name: string, value: string) => `${indent}${name}: ${value}`,
      ))
      .join('\n');
    return `\`\`\`${language}\n${rewritten}\`\`\``;
  });
}
