"use client";

import React, { useCallback, useEffect, useState } from 'react';
import { AlertCircle, Check, Database, Download, FileText, Printer, RotateCcw } from 'lucide-react';
import { displayDatasetName, usePlatformStore } from '@/store/platformStore';
import { backendFetch } from '@/lib/backendClient';
import { usePermissions } from '@/lib/permissions';
import { fmt, pct, type ReportContext } from '@/lib/reportTypes';
import { Button } from '@/components/ui/Button';
import { Skeleton } from '@/components/ui/Skeleton';
import { EmptyState } from '@/components/ui/EmptyState';

/* ------------------------------------------------------------------------
 * Report: the same document the downloads contain, readable on screen.
 * One primary action (PDF); other formats sit beside it as plain buttons.
 * --------------------------------------------------------------------- */

const FORMATS = [
  { id: 'pdf', label: 'PDF', ext: 'pdf' },
  { id: 'md', label: 'Markdown', ext: 'md' },
  { id: 'json', label: 'JSON', ext: 'json' },
  { id: 'csv', label: 'CSV (models)', ext: 'csv' },
] as const;

function H2({ children }: { children: React.ReactNode }) {
  return <h2 className="mb-3 mt-8 text-base font-semibold first:mt-0">{children}</h2>;
}

export default function ReportPage() {
  const { datasetName } = usePlatformStore();
  const { can, role } = usePermissions();
  const [ctx, setCtx] = useState<ReportContext | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);
  const [exporting, setExporting] = useState<string | null>(null);
  const [exported, setExported] = useState<string | null>(null);
  const [exportError, setExportError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!datasetName) return;
    setError(null);
    try {
      const r = await backendFetch(`/api/v1/platform/reports?dataset_name=${encodeURIComponent(datasetName)}`);
      const j = await r.json();
      if (!r.ok) throw new Error(j?.detail || `Could not load the report (HTTP ${r.status}).`);
      setCtx(j?.data ?? null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Could not load the report.');
      setCtx(null);
    }
  }, [datasetName]);

  useEffect(() => {
    setCtx(undefined);
    load();
  }, [load]);

  const download = async (f: (typeof FORMATS)[number]) => {
    if (!datasetName) return;
    setExporting(f.id);
    setExported(null);
    setExportError(null);
    try {
      const res = await backendFetch('/api/v1/platform/reports/export', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dataset_name: datasetName, format: f.id }),
      });
      if (!res.ok) {
        const j = await res.json().catch(() => ({}));
        throw new Error(j?.detail || `Export failed (HTTP ${res.status}).`);
      }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${displayDatasetName(datasetName).replace(/\.[^.]+$/, '')}_report.${f.ext}`;
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
      setExported(f.label);
    } catch (e: unknown) {
      setExportError(e instanceof Error ? e.message : 'Export failed.');
    } finally {
      setExporting(null);
    }
  };

  if (!datasetName) {
    return (
      <div className="mx-auto flex min-h-[60vh] max-w-4xl items-center justify-center px-6">
        <EmptyState icon={Database} title="No dataset open" description="Open a dataset in the Data Dock to read or download its report." actionLabel="Go to Data Dock" actionHref="/data-dock" />
      </div>
    );
  }

  const hold = ctx?.holdout || {};
  const holdKeys = ['accuracy', 'f1_score', 'precision', 'recall', 'roc_auc', 'pr_auc', 'r2', 'rmse', 'mae'].filter((k) => hold[k] != null);
  const label: Record<string, string> = { accuracy: 'Accuracy', f1_score: 'F1 (weighted)', precision: 'Precision (weighted)', recall: 'Recall (weighted)', roc_auc: 'ROC AUC', pr_auc: 'PR AUC', r2: 'R²', rmse: 'RMSE', mae: 'MAE' };

  return (
    <div className="mx-auto flex w-full max-w-4xl flex-col gap-6 px-6 pb-16 pt-8">
      <header className="flex flex-col gap-4 border-b border-[var(--border-subtle)] pb-6 print:hidden">
        <div className="min-w-0">
          <p className="truncate text-[13px] text-[var(--text-secondary)]">{displayDatasetName(datasetName)}</p>
          <h1 className="text-2xl font-semibold tracking-tight">Report</h1>
          <p className="mt-1 text-sm text-[var(--text-secondary)]">What the downloads contain, built from this file&apos;s latest run.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          {!can('REPORT_GENERATE') && <p className="text-[13px] text-[var(--text-secondary)]">Your role ({role}) can read reports but not download them.</p>}
          {can('REPORT_GENERATE') && FORMATS.map((f) => (
            <Button
              key={f.id}
              variant={f.id === 'pdf' ? 'primary' : 'secondary'}
              size={f.id === 'pdf' ? 'md' : 'sm'}
              onClick={() => download(f)}
              isLoading={exporting === f.id}
              disabled={!ctx || (exporting !== null && exporting !== f.id)}
              leftIcon={f.id === 'pdf' ? <Download size={15} /> : undefined}
            >
              {f.id === 'pdf' ? 'Download PDF' : f.label}
            </Button>
          ))}
          <Button variant="ghost" size="sm" onClick={() => window.print()} leftIcon={<Printer size={14} />} disabled={!ctx}>Print</Button>
        </div>
      </header>

      {exported && (
        <p role="status" className="flex items-center gap-2 text-[13px] text-[var(--success)] print:hidden">
          <Check size={14} /> {exported} downloaded. A copy is also kept in the Agentix data folder, under reports.
        </p>
      )}
      {exportError && (
        <p role="alert" className="flex items-center gap-2 text-[13px] text-[var(--danger)] print:hidden"><AlertCircle size={14} /> {exportError}</p>
      )}
      {error && (
        <p role="alert" className="flex items-center gap-2 text-sm text-[var(--danger)]">
          <AlertCircle size={15} /> {error}
          <Button variant="ghost" size="sm" onClick={load} leftIcon={<RotateCcw size={13} />}>Retry</Button>
        </p>
      )}

      {ctx === undefined && (
        <div className="flex flex-col gap-3" aria-busy="true" aria-label="Loading report">
          <Skeleton className="h-6 w-1/2" />
          <Skeleton className="h-28 w-full" />
          <Skeleton className="h-56 w-full" />
        </div>
      )}

      {ctx === null && !error && (
        <EmptyState icon={FileText} title="No report yet" description="Reports are written at the end of a pipeline run. Add the file in the Data Dock, or wait for its run to finish." actionLabel="Go to Data Dock" actionHref="/data-dock" />
      )}

      {ctx && (
        <article className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)] px-8 py-8 text-[15px] leading-relaxed print:border-0 print:px-0">
          <h2 className="text-xl font-semibold tracking-tight">{ctx.display_name}</h2>
          <p className="mb-6 text-sm text-[var(--text-secondary)]">
            {(ctx.rows ?? 0).toLocaleString()} rows × {ctx.cols ?? 'n/a'} columns
            {ctx.target ? <> · predicting {ctx.target}</> : null}
            {ctx.best_model ? <> · best model {ctx.best_model}</> : null}
          </p>

          <H2>Summary</H2>
          <ul className="flex list-disc flex-col gap-1.5 pl-5 marker:text-[var(--text-muted)]">
            {ctx.findings.map((f, i) => <li key={i}>{f}</li>)}
          </ul>

          {ctx.leaderboard.length > 0 && (
            <>
              <H2>Models compared</H2>
              <p className="mb-2 text-[13px] text-[var(--text-secondary)]">Ranked by {ctx.primary_metric_label} from 3-fold cross-validation on the training split. Hold-out is the untouched 20% test split.</p>
              <table className="w-full text-left text-sm">
                <thead className="border-b border-[var(--border-subtle)] text-[13px] text-[var(--text-secondary)]">
                  <tr><th className="py-2 pr-3 font-medium">#</th><th className="py-2 pr-3 font-medium">Model</th><th className="py-2 pr-3 text-right font-medium">CV</th><th className="py-2 pr-3 text-right font-medium">Hold-out</th><th className="py-2 text-right font-medium">Fit time</th></tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {ctx.leaderboard.map((r) => (
                    <tr key={r.rank} className={r.is_best ? 'font-medium' : ''}>
                      <td className="num py-1.5 pr-3 text-[var(--text-muted)]">{r.rank}</td>
                      <td className="py-1.5 pr-3">{r.model}{r.is_best ? ' (best)' : ''}{r.status !== 'success' ? ' (failed)' : ''}</td>
                      <td className="num py-1.5 pr-3 text-right">{r.cv_mean != null ? `${fmt(r.cv_mean)} ± ${fmt(r.cv_std)}` : 'n/a'}</td>
                      <td className="num py-1.5 pr-3 text-right">{fmt(r.score)}</td>
                      <td className="num py-1.5 text-right">{r.fit_time_sec != null ? `${r.fit_time_sec.toFixed(2)} s` : 'n/a'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}

          {holdKeys.length > 0 && (
            <>
              <H2>Hold-out results: {ctx.best_model}</H2>
              <dl className="grid grid-cols-2 gap-x-8 gap-y-1 text-sm sm:grid-cols-3">
                {holdKeys.map((k) => (
                  <div key={k} className="flex justify-between border-b border-[var(--border-subtle)] py-1.5">
                    <dt className="text-[var(--text-secondary)]">{label[k]}</dt>
                    <dd className="num">{fmt(hold[k], 4)}</dd>
                  </div>
                ))}
                {ctx.baseline_rate != null && (
                  <div className="flex justify-between border-b border-[var(--border-subtle)] py-1.5">
                    <dt className="text-[var(--text-secondary)]">Most-common-class baseline</dt>
                    <dd className="num">{fmt(ctx.baseline_rate, 4)}</dd>
                  </div>
                )}
              </dl>
            </>
          )}

          {ctx.importance_groups.length > 0 && (
            <>
              <H2>What drives the prediction</H2>
              <p className="mb-2 text-[13px] text-[var(--text-secondary)]">{ctx.attribution_label}. Shares add up to 100% across the features measured.</p>
              <table className="w-full text-left text-sm">
                <thead className="border-b border-[var(--border-subtle)] text-[13px] text-[var(--text-secondary)]"><tr><th className="py-2 pr-3 font-medium">Column</th><th className="py-2 pr-3 text-right font-medium">Share</th><th className="py-2 font-medium">Most influential levels</th></tr></thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {ctx.importance_groups.slice(0, 12).map((g) => (
                    <tr key={g.feature}>
                      <td className="py-1.5 pr-3">{g.feature}</td>
                      <td className="num py-1.5 pr-3 text-right">{pct(g.share)}</td>
                      <td className="py-1.5 text-[var(--text-secondary)]">{g.parts.slice(0, 3).map((p) => `${p.level} ${pct(p.share)}`).join(', ') || 'n/a'}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          )}

          <H2>Limits</H2>
          <ul className="flex list-disc flex-col gap-1.5 pl-5 text-[var(--text-secondary)] marker:text-[var(--text-muted)]">
            {ctx.limitations.map((l, i) => <li key={i}>{l}</li>)}
          </ul>
        </article>
      )}
    </div>
  );
}
