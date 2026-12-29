/**
 * The single basename rule (#92).
 *
 * Project keys may carry path prefixes (webkitdirectory imports,
 * open-from-host trees, Windows spellings). Comparing two keys on their
 * filename component is basename law — main-file detection included
 * (#R2A): `basenameOf(file) === 'printer.cfg'`, never raw equality and
 * never a private copy of the regex.
 *
 * Semantics (exact, for every input):
 *  - strips everything through the LAST '/' or '\' (greedy);
 *  - a trailing separator yields '' (same as the greedy replace and the
 *    `[\\/]-split + pop` spellings it replaced — `split().pop()` is never
 *    undefined, so the old `?? ''`/`?? p` fallbacks were dead code).
 */
export function basenameOf(path: string): string {
  return path.replace(/^.*[\\/]/, '');
}
