/**
 * StepProgress — the job checklist + the D6 fold-out.
 *
 * Rows come from stepRowsFromStatus (backend classification — rows flip
 * at the runner's SUCCESS-DECISION branches, the frontend never
 * re-derives from exit codes). The command log is a fold-out that is
 * COLLAPSED BY DEFAULT, including while running (D6, supersedes the
 * rev-2 "tail stays visible" promise): the text comes from
 * commandLogView over the STORE log slice, so it survives step
 * navigation and the finalized FULL log lands here after finish. The
 * auto-scroll applies only while expanded — no invisible scrolling.
 *
 * Cancel law: Cancel disables itself once every command-derived row is
 * terminal (cleanup always completes; a Cancel there would 409).
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import type { NativeFlashArtifact, NativeFlashJobStatus } from '../../services/api';
import { downloadNativeFlashArtifact } from '../../services/api';
import { formatBytes, formatModified } from '../../utils/flashPanel';
import { commandLogView, downloadableArtifacts, stepRowsFromStatus, type WizardStepRow } from '../../utils/flashWizard';
import type { WizardPanelState } from '../../stores/wizardStore';

/** The make_flash plan compiles INSIDE `make flash` (no separate build
 * row) — the flashing row says so (rev-2 display law). */
export function rowSublabel(row: WizardStepRow, makeFlash: boolean): string | null {
  if (row.id === 'flashing_board' && makeFlash) {
    return 'Building & flashing';
  }
  return null;
}

/** Cancel is honest only while a CANCELLABLE command-derived row is still
 * moving. The cleanup's `starting_klipper` row is excluded alongside the
 * terminal marker and the probe row: cleanup is non-cancellable by law (a
 * Cancel there would 409), so a job whose only live row is cleanup must show
 * Cancel disabled — not enabled against a job with no commands left to stop. */
export function cancellableFromRows(rows: WizardStepRow[], running: boolean): boolean {
  if (!running) {
    return false;
  }
  const commandRows = rows.filter((row) => !['flash_successful', 'klipper_running', 'starting_klipper'].includes(row.id));
  return commandRows.some((row) => row.state === 'pending' || row.state === 'running');
}

/** Roadmap language (Cliff 2026-12-16): the checklist circles are the
 * StepRoadmap bubbles' design system — h-6 w-6 bordered circle, state as
 * border/bg/text tokens, glyphs as 12px SVGs in a 16-unit viewBox with
 * stroke 2 and round caps (never text glyphs, which render thin next to
 * the timeline). */
function RowIcon({ state }: { state: WizardStepRow['state'] }) {
  const base = 'flex h-6 w-6 items-center justify-center rounded-full border text-[11px] font-semibold transition-colors';
  switch (state) {
    case 'done':
      return (
        <span className={`${base} border-[var(--color-success-strong)] bg-[var(--color-success-strong)]/10 text-[var(--color-success-text)]`}>
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
            <path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
      );
    case 'running':
      return <span className="h-6 w-6 animate-spin rounded-full border-2 border-[var(--color-accent)] border-t-transparent" aria-hidden />;
    case 'failed':
      return (
        <span className={`${base} border-[var(--color-danger)] bg-[var(--color-danger)]/10 text-[var(--color-danger-text)]`}>
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
            {/* Same 9-unit × as the roadmap's failed bubble. */}
            <path d="M3.5 3.5l9 9M12.5 3.5l-9 9" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
      );
    case 'cancelled':
      return (
        <span className={`${base} border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]`}>
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none">
            {/* Didn't run — the dash in the same SVG language as ✓/×. */}
            <path d="M4 8h8" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
          </svg>
        </span>
      );
    case 'skipped':
      return (
        <span className={`${base} border-[var(--color-bg-tertiary)] text-[var(--color-text-secondary)]/60`}>
          <svg width="12" height="12" viewBox="0 0 16 16" fill="none" className="opacity-50">
            <path d="M3 8.5l3 3 7-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </span>
      );
    case 'attention':
      return (
        <span className={`${base} border-[var(--color-warning)] bg-[var(--color-warning)]/15 text-[var(--color-warning-text)]`}>!</span>
      );
    default:
      return <span className="h-6 w-6 rounded-full border border-[var(--color-bg-tertiary)]" aria-hidden />;
  }
}

export default function StepProgress({
  panel,
  jobStatus,
  liveTail,
  finalLog,
  kind,
  target,
  onDone,
  onBack,
  onCancel,
}: {
  panel: WizardPanelState;
  jobStatus: NativeFlashJobStatus | null;
  liveTail: string[] | null;
  finalLog: string | null;
  kind: 'build' | 'flash' | null;
  target: 'klipper' | 'katapult';
  onDone: () => void;
  onBack: () => void;
  onCancel: () => Promise<void> | void;
}) {
  const [logOpen, setLogOpen] = useState(false);
  const logRef = useRef<HTMLDivElement | null>(null);
  const [downloadBusy, setDownloadBusy] = useState<string | null>(null);

  const running = Boolean(jobStatus?.running);
  // B-1 (round-2 review): W1's dead-job clear leaves jobStatus null with
  // an idle panel carrying a message — but the empty-rows state used to
  // read "Starting the job…" with NO buttons, stranding the user against
  // a dead job. The notice shows only in the cleared state: a fresh start
  // has panel.status 'flashing'/'building' + an activeJobId (adopt), and
  // a live/finalized job has a non-null jobStatus — neither may show it.
  const jobEndedNotice =
    !running && !jobStatus && panel.status === 'idle' && !panel.activeJobId && Boolean(panel.message);
  const rows = useMemo(() => stepRowsFromStatus(jobStatus), [jobStatus]);
  const result = !running && jobStatus?.result ? jobStatus.result : null;
  const failed = Boolean(result && !result.success);
  const succeeded = Boolean(result && result.success);
  const makeFlash = kind === 'flash' && (panel.flashMethod || '').includes('make_flash');
  const logText = commandLogView({ running, liveTail, result: jobStatus?.result || finalLog ? { log: finalLog || jobStatus?.result?.log || '' } : null });

  // Auto-scroll ONLY while expanded — a collapsed fold must not scroll
  // invisibly (D6 spec).
  useEffect(() => {
    if (logOpen && running && logRef.current) {
      logRef.current.scrollTop = logRef.current.scrollHeight;
    }
  }, [logOpen, running, liveTail]);

  const primary = result?.primary_artifact || panel.commandResult?.primary_artifact || panel.flashState?.primary_artifact || null;
  const canCancel = cancellableFromRows(rows, running);

  /** BOTH firmware formats, newest first — never a single "primary" guess.
   * The backend primary ranks by FILENAME (`klipper.uf2` beats `klipper.bin`)
   * and `out/` is never cleaned, so on a non-RP checkout it can be a stale
   * cross-family leftover; the list + mtimes let the user pick. Law lives in
   * `downloadableArtifacts`. The primary-only fallback keeps the affordance
   * alive in the degenerate case where nothing matches a flashable suffix. */
  const downloads = downloadableArtifacts(
    result?.artifacts || panel.commandResult?.artifacts || panel.flashState?.artifacts,
  );
  const downloadList: NativeFlashArtifact[] = downloads.length > 0 ? downloads : primary ? [primary] : [];

  async function download(artifact: NativeFlashArtifact) {
    setDownloadBusy(artifact.name);
    try {
      const blob = await downloadNativeFlashArtifact(target, artifact.name, panel.checkoutPath.trim() || undefined);
      const url = window.URL.createObjectURL(blob);
      const link = document.createElement('a');
      link.href = url;
      link.download = artifact.name;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.URL.revokeObjectURL(url);
    } finally {
      setDownloadBusy(null);
    }
  }

  return (
    <div className="space-y-4">
      <section className="overflow-hidden rounded-xl border border-[var(--color-bg-tertiary)]">
        <div className="divide-y divide-[var(--color-bg-tertiary)]">
          {rows.length === 0 && (
            <p className="px-4 py-3 text-xs text-[var(--color-text-secondary)]">
              {jobEndedNotice ? panel.message : 'Starting the job…'}
            </p>
          )}
          {rows.map((row) => {
            const sublabel = rowSublabel(row, makeFlash);
            return (
              <div key={row.id} className="flex items-center gap-3 px-4 py-2.5">
                <RowIcon state={row.state} />
                <div className="min-w-0">
                  <p className={`text-sm ${['pending', 'cancelled', 'skipped'].includes(row.state) ? 'text-[var(--color-text-secondary)]/70' : 'text-[var(--color-text-primary)]'}`}>
                    {row.label}
                  </p>
                  {sublabel && <p className="text-[11px] text-[var(--color-text-secondary)]">{sublabel}</p>}
                </div>
                {row.state === 'attention' && (
                  <p className="ml-auto shrink-0 text-[11px] text-[var(--color-warning-text)]">still not running — check the log</p>
                )}
              </div>
            );
          })}
        </div>
      </section>

      {/* D6 fold-out — collapsed by default, even while running. */}
      <section className="overflow-hidden rounded-xl border border-[var(--color-bg-tertiary)]">
        <button
          type="button"
          onClick={() => setLogOpen((open) => !open)}
          aria-expanded={logOpen}
          className="flex w-full items-center justify-between border-b border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/70 px-4 py-3 transition-colors hover:bg-[var(--color-bg-primary)]"
        >
          <span className="flex items-center gap-2 text-sm font-semibold text-[var(--color-text-primary)]">
            Command Log
            {running && <span className="inline-block h-1.5 w-1.5 animate-pulse rounded-full bg-[var(--color-accent)]" />}
          </span>
          <svg width="14" height="14" viewBox="0 0 16 16" fill="none" className={`text-[var(--color-text-secondary)] transition-transform ${logOpen ? 'rotate-180' : ''}`}>
            <path d="M4 6l4 4 4-4" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
          </svg>
        </button>
        {logOpen && (
          <div ref={logRef} className="max-h-[320px] overflow-auto bg-black/30 p-4">
            <pre className="whitespace-pre-wrap break-words text-[11px] leading-5 text-[var(--color-text-primary)]">
              {logText || 'No build or flash command has been run in this session yet.'}
            </pre>
          </div>
        )}
      </section>

      {kind === 'build' && succeeded && downloadList.length > 0 && (
        <div className="rounded-xl border border-[var(--color-success-strong)]/40 bg-[var(--color-success-strong)]/5 p-4">
          <h3 className="mb-2 text-sm font-semibold text-[var(--color-text-primary)]">Download firmware</h3>
          <div className="space-y-2">
            {downloadList.map((artifact) => (
              <div
                key={artifact.name}
                className="flex items-center justify-between gap-3 rounded-xl border border-[var(--color-bg-tertiary)] bg-[var(--color-bg-primary)]/50 px-3 py-2"
              >
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium text-[var(--color-text-primary)]">{artifact.name}</p>
                  <p className="mt-1 text-[11px] text-[var(--color-text-secondary)]">
                    {formatBytes(artifact.size)} • {formatModified(artifact.modified)}
                  </p>
                </div>
                <button
                  type="button"
                  onClick={() => void download(artifact)}
                  disabled={downloadBusy !== null}
                  className="flex shrink-0 items-center gap-1.5 rounded-md bg-[var(--color-bg-tertiary)] px-3 py-1.5 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-accent)] hover:text-[var(--color-on-accent)] disabled:opacity-50"
                >
                  <svg width="14" height="14" viewBox="0 0 16 16" fill="none">
                    <path d="M2 10v3a1 1 0 001 1h10a1 1 0 001-1v-3M8 11V2M5 5l3-3 3 3" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round" />
                  </svg>
                  {downloadBusy === artifact.name ? 'Downloading…' : 'Download'}
                </button>
              </div>
            ))}
          </div>
        </div>
      )}

      {failed && (
        <div className="rounded-xl border border-[var(--color-danger)]/30 bg-[var(--color-danger)]/10 p-3">
          <p className="text-xs text-[var(--color-danger-text-faint)]">{result?.error || 'The job failed — open the Command Log for details.'}</p>
        </div>
      )}

      <div className="flex items-center justify-end gap-2">
        {running ? (
          <button
            type="button"
            onClick={() => void onCancel()}
            disabled={!canCancel}
            title={canCancel ? undefined : 'The commands finished — Klipper is being restarted now; this always completes.'}
            className="rounded-md bg-[var(--color-danger)] px-4 py-2 text-xs font-semibold text-[var(--color-on-danger)] transition-colors hover:bg-[var(--color-danger-text)] disabled:bg-[var(--color-bg-tertiary)] disabled:text-[var(--color-text-secondary)]"
          >
            {canCancel ? 'Cancel' : 'Finishing cleanup…'}
          </button>
        ) : succeeded ? (
          <button
            type="button"
            onClick={onDone}
            className="rounded-md bg-[var(--color-accent)] px-4 py-2 text-xs font-semibold text-[var(--color-on-accent)] transition-colors hover:bg-[var(--color-accent-hover)]"
          >
            Done
          </button>
        ) : failed ? (
          <button
            type="button"
            onClick={onBack}
            className="rounded-md bg-[var(--color-bg-tertiary)] px-4 py-2 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-bg-primary)]"
          >
            Back to summary
          </button>
        ) : jobEndedNotice ? (
          // B-1: the cleared-job state gets an exit — the notice above is
          // the only feedback, and without a button the user is stranded.
          <button
            type="button"
            onClick={onBack}
            className="rounded-md bg-[var(--color-bg-tertiary)] px-4 py-2 text-xs font-medium text-[var(--color-text-primary)] transition-colors hover:bg-[var(--color-bg-primary)]"
          >
            Back to summary
          </button>
        ) : null}
      </div>
    </div>
  );
}
