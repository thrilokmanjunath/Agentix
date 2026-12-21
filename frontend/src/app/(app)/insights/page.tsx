"use client";

import React, { useCallback, useEffect, useMemo, useState } from 'react';
import Link from 'next/link';
import { AlertCircle, ArrowRight, ChevronDown, Database, FileText, Info, RotateCcw } from 'lucide-react';
import { displayDatasetName, usePlatformStore } from '@/store/platformStore';
import { backendFetch } from '@/lib/backendClient';
import { usePermissions } from '@/lib/permissions';
import { fmt, pct, type ImportanceGroup, type LeaderboardRow, type ReportContext } from '@/lib/reportTypes';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { Skeleton } from '@/components/ui/Skeleton';
import { EmptyState } from '@/components/ui/EmptyState';

/* ------------------------------------------------------------------------
 * Models & explanations.
 * Reading order follows the questions people ask: how good is the model,
 * what drives it, how was it chosen, can I try it, what was done to the data.
 * The first two are open; the rest open on request (progressive disclosure).
 * Every number comes from /platform/reports, the same context the exported
 * report is built from, so screen and file always agree.
 * --------------------------------------------------------------------- */

function Section({ title, subtitle, children, defaultOpen = true, id }: {
  title: string;
  subtitle?: string;
  children: React.ReactNode;
  defaultOpen?: boolean;
  id: string;
}) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <section aria-labelledby={`${id}-h`} className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)]">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        aria-controls={`${id}-body`}
        className="flex w-full items-center justify-between gap-4 px-5 py-4 text-left"
      >
        <span>
          <span id={`${id}-h`} className="block text-[15px] font-semibold text-[var(--text-primary)]">{title}</span>
          {subtitle && <span className="mt-0.5 block text-[13px] text-[var(--text-secondary)]">{subtitle}</span>}
        </span>
        <ChevronDown size={16} className={`shrink-0 text-[var(--text-muted)] transition-transform ${open ? 'rotate-180' : ''}`} aria-hidden />
      </button>
      {open && <div id={`${id}-body`} className="border-t border-[var(--border-subtle)] px-5 py-5">{children}</div>}
    </section>
  );
}

function Stat({ label, value, note }: { label: string; value: string; note?: string }) {
  return (
    <div className="min-w-0">
      <p className="text-[13px] text-[var(--text-secondary)]">{label}</p>
      <p className="num mt-0.5 break-words text-xl font-semibold leading-tight text-[var(--text-primary)]">{value}</p>
      {note && <p className="mt-0.5 text-[12px] text-[var(--text-muted)]">{note}</p>}
    </div>
  );
}

function ImportanceChart({ groups }: { groups: ImportanceGroup[] }) {
  const [expanded, setExpanded] = useState<string | null>(null);
  const top = groups.slice(0, 10);
  const max = Math.max(...top.map((g) => g.share), 0.0001);
  return (
    <ol className="flex flex-col gap-1">
      {top.map((g, i) => {
        const hasParts = g.parts.length > 0;
        const open = expanded === g.feature;
        return (
          <li key={g.feature}>
            <button
              type="button"
              disabled={!hasParts}
              onClick={() => setExpanded(open ? null : g.feature)}
              aria-expanded={hasParts ? open : undefined}
              className="grid w-full grid-cols-[minmax(120px,200px)_1fr_56px] items-center gap-3 rounded-md px-2 py-1.5 text-left text-sm enabled:hover:bg-[var(--surface-secondary)] disabled:cursor-default"
            >
              <span className="flex items-center gap-1 truncate" title={g.feature}>
                {hasParts && <ChevronDown size={13} className={`shrink-0 text-[var(--text-muted)] transition-transform ${open ? 'rotate-180' : '-rotate-90'}`} aria-hidden />}
                <span className="truncate">{g.feature}</span>
              </span>
              <span className="h-2.5 rounded-sm bg-[var(--surface-secondary)]" aria-hidden>
                <span className="block h-full rounded-sm" style={{ width: `${(g.share / max) * 100}%`, background: i === 0 ? 'var(--chart-1)' : 'var(--chart-2)' }} />
              </span>
              <span className="num text-right text-[var(--text-secondary)]">{pct(g.share)}</span>
            </button>
            {open && (
              <ul className="mb-2 ml-6 mt-1 flex flex-col gap-1 border-l border-[var(--border-subtle)] pl-3">
                {g.parts.map((p) => (
                  <li key={p.level} className="grid grid-cols-[minmax(110px,180px)_1fr_56px] items-center gap-3 text-[13px] text-[var(--text-secondary)]">
                    <span className="truncate" title={p.level}>= {p.level}</span>
                    <span className="h-1.5 rounded-sm bg-[var(--surface-secondary)]" aria-hidden>
                      <span className="block h-full rounded-sm bg-[var(--chart-3)]" style={{ width: `${(p.share / max) * 100}%` }} />
                    </span>
                    <span className="num text-right">{pct(p.share)}</span>
                  </li>
                ))}
              </ul>
            )}
          </li>
        );
      })}
    </ol>
  );
}

function Leaderboard({ rows, metricLabel }: { rows: LeaderboardRow[]; metricLabel: string }) {
  return (
    <div className="overflow-x-auto">
      <table className="w-full text-left text-sm">
        <thead className="border-b border-[var(--border-subtle)] text-[13px] text-[var(--text-secondary)]">
          <tr>
            <th className="py-2 pr-3 font-medium">#</th>
            <th className="py-2 pr-3 font-medium">Model</th>
            <th className="py-2 pr-3 text-right font-medium">CV {metricLabel}</th>
            <th className="py-2 pr-3 text-right font-medium">Hold-out</th>
            <th className="py-2 text-right font-medium">Fit time</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-[var(--border-subtle)]">
          {rows.map((r) => (
            <tr key={`${r.rank}-${r.model}`} className={r.is_best ? 'bg-[var(--accent-soft-alpha)]' : ''}>
              <td className="num py-2 pr-3 text-[var(--text-muted)]">{r.rank}</td>
              <td className="py-2 pr-3">
                <span className={r.is_best ? 'font-medium' : ''}>{r.model}</span>
                {r.is_best && <Badge variant="teal" size="sm" className="ml-2">Best</Badge>}
                {r.is_baseline && <span className="ml-2 text-[12px] text-[var(--text-muted)]" title="A simple reference model">simple baseline</span>}
                {r.status !== 'success' && (
                  <span className="ml-2 text-[13px] text-[var(--danger)]" title={r.error_message || ''}>failed</span>
                )}
              </td>
              <td className="num py-2 pr-3 text-right">
                {r.cv_mean != null ? (<>{fmt(r.cv_mean)} <span className="text-[var(--text-muted)]">± {fmt(r.cv_std)}</span></>) : 'n/a'}
              </td>
              <td className="num py-2 pr-3 text-right text-[var(--text-secondary)]">{fmt(r.score)}</td>
              <td className="num py-2 text-right text-[var(--text-secondary)]">{r.fit_time_sec != null ? `${r.fit_time_sec.toFixed(2)} s` : 'n/a'}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

function ConfusionMatrix({ cm, labels }: { cm: number[][]; labels: string[] }) {
  const max = Math.max(...cm.flat(), 1);
  return (
    <table className="text-sm" aria-label="Confusion matrix on the hold-out split">
      <thead>
        <tr>
          <th className="px-2 py-1 text-left text-[12px] font-medium text-[var(--text-muted)]">Actual ↓ / Predicted →</th>
          {labels.map((l) => <th key={l} className="px-3 py-1 text-right text-[13px] font-medium">{l}</th>)}
        </tr>
      </thead>
      <tbody>
        {cm.map((row, i) => (
          <tr key={i}>
            <th className="px-2 py-1 text-left text-[13px] font-medium">{labels[i]}</th>
            {row.map((v, j) => (
              <td
                key={j}
                className="num border border-[var(--surface-primary)] px-3 py-2 text-right"
                style={{ background: `color-mix(in srgb, var(--chart-1) ${Math.round((v / max) * (i === j ? 38 : 22))}%, transparent)` }}
              >
                {v.toLocaleString()}
              </td>
            ))}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function PredictPanel({ datasetName }: { datasetName: string }) {
  const [schema, setSchema] = useState<string[] | null>(null);
  const [ready, setReady] = useState(false);
  const [values, setValues] = useState<Record<string, string>>({});
  const [sample, setSample] = useState<Record<string, unknown> | null>(null);
  const [result, setResult] = useState<{ predictions?: unknown[]; probabilities?: Record<string, number>[] } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    let alive = true;
    backendFetch('/api/v1/platform/predict', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ dataset_name: datasetName }),
    })
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => {
        if (!alive) return;
        setSchema(j?.data?.feature_schema || []);
        setReady(Boolean(j?.data?.model_ready));
      })
      .catch(() => alive && setSchema([]));
    backendFetch(`/api/v1/dataset/${encodeURIComponent(datasetName)}/preview?limit=1`)
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => alive && setSample(j?.dataset?.preview?.[0] || null))
      .catch(() => undefined);
    return () => { alive = false; };
  }, [datasetName]);

  if (schema === null) return <Skeleton className="h-24 w-full" />;
  if (!ready || schema.length === 0) {
    return <p className="text-sm text-[var(--text-secondary)]">No saved model for this dataset yet. Run the pipeline with a column to predict first.</p>;
  }

  const fillSample = () => {
    if (!sample) return;
    const v: Record<string, string> = {};
    for (const c of schema) if (sample[c] !== null && sample[c] !== undefined) v[c] = String(sample[c]);
    setValues(v);
  };

  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      const row: Record<string, string | number> = {};
      for (const c of schema) {
        const raw = (values[c] ?? '').trim();
        if (raw === '') continue;
        const n = Number(raw);
        row[c] = Number.isFinite(n) && raw !== '' ? n : raw;
      }
      const r = await backendFetch('/api/v1/platform/predict', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dataset_name: datasetName, rows: [row] }),
      });
      const j = await r.json();
      if (!r.ok) throw new Error(j?.detail || 'Prediction failed.');
      setResult(j?.data || null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Prediction failed.');
    } finally {
      setBusy(false);
    }
  };

  const probs = result?.probabilities?.[0];
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <p className="text-[13px] text-[var(--text-secondary)]">Leave a field empty to use the typical value from training.</p>
        <Button variant="ghost" size="sm" onClick={fillSample} disabled={!sample}>Fill with the first row of the file</Button>
      </div>
      <div className="grid grid-cols-1 gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {schema.map((c) => (
          <label key={c} className="flex flex-col gap-1 text-[13px] text-[var(--text-secondary)]">
            {c}
            <input
              value={values[c] ?? ''}
              onChange={(e) => setValues((v) => ({ ...v, [c]: e.target.value }))}
              placeholder={sample && sample[c] != null ? String(sample[c]) : ''}
              className="h-8 rounded-md border border-[var(--border-strong)] bg-[var(--surface-primary)] px-2 text-sm text-[var(--text-primary)] placeholder:text-[var(--text-muted)]"
            />
          </label>
        ))}
      </div>
      <div className="flex items-center gap-3">
        <Button variant="primary" onClick={run} isLoading={busy}>Predict</Button>
        {error && <span role="alert" className="text-[13px] text-[var(--danger)]">{error}</span>}
      </div>
      {result?.predictions && (
        <div className="rounded-md border border-[var(--border-subtle)] px-4 py-3" aria-live="polite">
          <p className="text-sm">Prediction: <span className="font-semibold">{String(result.predictions[0])}</span></p>
          {probs && (
            <ul className="mt-2 flex flex-col gap-1">
              {Object.entries(probs).sort((a, b) => b[1] - a[1]).map(([k, p]) => (
                <li key={k} className="grid grid-cols-[120px_1fr_56px] items-center gap-3 text-[13px]">
                  <span className="truncate">{k}</span>
                  <span className="h-2 rounded-sm bg-[var(--surface-secondary)]"><span className="block h-full rounded-sm bg-[var(--chart-1)]" style={{ width: `${p * 100}%` }} /></span>
                  <span className="num text-right text-[var(--text-secondary)]">{pct(p)}</span>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}

function DataChecks({ ctx }: { ctx: ReportContext }) {
  const coerced = Object.entries(ctx.cleaning?.numeric_coercions || {});
  const ids = ctx.cleaning?.identifier_columns || [];
  const imp = Object.entries(ctx.cleaning?.imputation || {});
  return (
    <div className="flex flex-col gap-4 text-sm">
      <dl className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        <Stat label="Rows" value={(ctx.rows ?? 0).toLocaleString()} note="every row counted" />
        <Stat label="Columns" value={String(ctx.cols ?? 'n/a')} />
        <Stat label="Missing values" value={(ctx.missing ?? 0).toLocaleString()} />
        <Stat label="Duplicate rows" value={(ctx.duplicates ?? 0).toLocaleString()} />
      </dl>
      {ctx.working_set?.sampled && (
        <p className="text-[var(--text-secondary)]">
          Models used a random sample of {ctx.working_set.rows?.toLocaleString()} of {ctx.working_set.source_rows?.toLocaleString()} rows (seed 42).
        </p>
      )}
      {coerced.length > 0 && (
        <p className="text-[var(--text-secondary)]">
          Read as numbers: {coerced.map(([c, v]) => `${c} (${v.blank_to_missing ?? 0} blanks set to missing)`).join(', ')}.
        </p>
      )}
      {ids.length > 0 && <p className="text-[var(--text-secondary)]">Left out of modelling as identifiers: {ids.join(', ')}.</p>}
      {imp.length > 0 && (
        <table className="w-full text-left text-[13px]">
          <thead className="text-[var(--text-secondary)]"><tr><th className="py-1.5 pr-3 font-medium">Column</th><th className="py-1.5 pr-3 text-right font-medium">Filled</th><th className="py-1.5 pr-3 font-medium">Method</th><th className="py-1.5 font-medium">Why</th></tr></thead>
          <tbody className="divide-y divide-[var(--border-subtle)]">
            {imp.map(([c, v]) => (
              <tr key={c}><td className="py-1.5 pr-3">{c}</td><td className="num py-1.5 pr-3 text-right">{v.filled ?? 0}</td><td className="py-1.5 pr-3">{v.method}</td><td className="py-1.5 text-[var(--text-secondary)]">{v.reason}</td></tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

function RetrainPanel({ problemType, target, onDone }: { problemType: string | null; target: string | null; onDone: () => void }) {
  const { algorithmCatalog, fetchAlgorithms, runAutoML } = usePlatformStore();
  const [picked, setPicked] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => { fetchAlgorithms(); }, [fetchAlgorithms]);
  const options = (algorithmCatalog || []).filter((a) => a.is_available && (!problemType || a.task_type === problemType));
  const toggle = (id: string) => setPicked((p) => (p.includes(id) ? p.filter((x) => x !== id) : p.length >= 8 ? p : [...p, id]));
  const run = async () => {
    setBusy(true);
    setError(null);
    try {
      await runAutoML(picked, target || undefined);
      onDone();
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Training failed.');
    } finally {
      setBusy(false);
    }
  };
  if (!target) return <p className="text-sm text-[var(--text-secondary)]">Set a column to predict first.</p>;
  if (!options.length) return <Skeleton className="h-24 w-full" />;
  return (
    <div className="flex flex-col gap-4">
      <p className="text-[13px] text-[var(--text-secondary)]">Pick up to 8 algorithms. Each is cross-validated the same way as the first run; the best one replaces the saved model.</p>
      <div className="grid grid-cols-1 gap-1 sm:grid-cols-2 lg:grid-cols-3">
        {options.map((a) => (
          <label key={a.id} className="flex cursor-pointer items-start gap-2 rounded-md px-2 py-1.5 text-sm hover:bg-[var(--surface-secondary)]" title={a.description}>
            <input type="checkbox" className="mt-0.5 accent-[var(--accent-primary)]" checked={picked.includes(a.id)} onChange={() => toggle(a.id)} />
            <span>
              <span className="block">{a.name}</span>
              <span className="block text-[12px] text-[var(--text-muted)]">{a.speed_tier} · {a.interpretability} interpretability</span>
            </span>
          </label>
        ))}
      </div>
      <div className="flex items-center gap-3">
        <Button variant="primary" onClick={run} isLoading={busy} disabled={picked.length === 0}>Train {picked.length || ''} {picked.length === 1 ? 'model' : 'models'}</Button>
        {error && <span role="alert" className="text-[13px] text-[var(--danger)]">{error}</span>}
      </div>
    </div>
  );
}

export default function ModelsPage() {
  const { datasetName } = usePlatformStore();
  const { can } = usePermissions();
  const [ctx, setCtx] = useState<ReportContext | null | undefined>(undefined);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(async () => {
    if (!datasetName) return;
    setError(null);
    try {
      const r = await backendFetch(`/api/v1/platform/reports?dataset_name=${encodeURIComponent(datasetName)}`);
      const j = await r.json();
      if (!r.ok) throw new Error(j?.detail || `Could not load results (HTTP ${r.status}).`);
      setCtx(j?.data ?? null);
    } catch (e: unknown) {
      setError(e instanceof Error ? e.message : 'Could not load results.');
      setCtx(null);
    }
  }, [datasetName]);

  useEffect(() => {
    setCtx(undefined);
    load();
  }, [load]);

  const hold = ctx?.holdout || {};
  const isClass = ctx?.problem_type === 'classification';
  const best = ctx?.best;
  const lift = useMemo(() => {
    if (!isClass || hold.accuracy == null || ctx?.baseline_rate == null) return null;
    return (hold.accuracy as number) - (ctx.baseline_rate as number);
  }, [isClass, hold.accuracy, ctx?.baseline_rate]);

  if (!datasetName) {
    return (
      <div className="mx-auto flex min-h-[60vh] max-w-5xl items-center justify-center px-6">
        <EmptyState icon={Database} title="No dataset open" description="Add or open a dataset in the Data Dock to see its models and explanations." actionLabel="Go to Data Dock" actionHref="/data-dock" />
      </div>
    );
  }

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-6 px-6 pb-16 pt-8">
      <header className="flex flex-col gap-4 border-b border-[var(--border-subtle)] pb-6 md:flex-row md:items-end md:justify-between">
        <div className="min-w-0">
          <p className="truncate text-[13px] text-[var(--text-secondary)]" title={displayDatasetName(datasetName)}>{displayDatasetName(datasetName)}</p>
          <h1 className="text-2xl font-semibold tracking-tight">Models &amp; explanations</h1>
          {ctx?.target && <p className="mt-1 text-sm text-[var(--text-secondary)]">Predicting <span className="font-medium text-[var(--text-primary)]">{ctx.target}</span> ({ctx.problem_type})</p>}
        </div>
        <div className="flex items-center gap-2">
          <Link href="/agent-console"><Button variant="ghost">Ask the assistant</Button></Link>
          <Link href="/intelligence-reports"><Button variant="primary" rightIcon={<ArrowRight size={15} />}>Open report</Button></Link>
        </div>
      </header>

      {error && (
        <p role="alert" className="flex items-center gap-2 text-sm text-[var(--danger)]">
          <AlertCircle size={15} /> {error}
          <Button variant="ghost" size="sm" onClick={load} leftIcon={<RotateCcw size={13} />}>Retry</Button>
        </p>
      )}

      {ctx === undefined && (
        <div className="flex flex-col gap-4" aria-busy="true" aria-label="Loading results">
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-72 w-full" />
          <Skeleton className="h-48 w-full" />
        </div>
      )}

      {ctx === null && !error && (
        <EmptyState icon={FileText} title="No results yet" description="This dataset has no finished pipeline run. If you just added it, it may still be processing in the Data Dock." actionLabel="Go to Data Dock" actionHref="/data-dock" />
      )}

      {ctx && (
        <>
          {/* Headline: how good is it? */}
          <div className="grid grid-cols-2 gap-6 rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)] px-5 py-4 md:grid-cols-4">
            <Stat label="Best model" value={ctx.best_model || 'Not trained'} note={best ? `of ${ctx.leaderboard.filter((r) => r.status === 'success').length} compared` : undefined} />
            <Stat label={`CV ${ctx.primary_metric_label}`} value={best?.cv_mean != null ? fmt(best.cv_mean) : 'n/a'} note={best?.cv_std != null ? `± ${fmt(best.cv_std)} across folds` : undefined} />
            {isClass ? (
              <>
                <Stat label="Hold-out accuracy" value={pct(hold.accuracy)} note={ctx.baseline_rate != null ? `baseline ${pct(ctx.baseline_rate)}` : undefined} />
                <Stat label="ROC AUC" value={fmt(hold.roc_auc)} note={lift != null ? `${lift >= 0 ? '+' : ''}${(lift * 100).toFixed(1)} pts over baseline` : undefined} />
              </>
            ) : (
              <>
                <Stat label="Hold-out R²" value={fmt(hold.r2)} />
                <Stat label="RMSE" value={fmt(hold.rmse)} note={hold.mae != null ? `MAE ${fmt(hold.mae)}` : undefined} />
              </>
            )}
          </div>

          {!ctx.target && (
            <p className="flex items-start gap-2 rounded-md border border-[var(--border-subtle)] bg-[var(--info-soft)] px-4 py-3 text-sm">
              <Info size={15} className="mt-0.5 shrink-0 text-[var(--info)]" />
              <span>No column to predict was set, so only the profile was computed. Choose one in the Data Dock (Preview, then “Column to predict”).</span>
            </p>
          )}

          <Section id="drivers" title="What drives the prediction" subtitle={ctx.importance_groups.length ? `${ctx.attribution_label}. Click a column to see its levels.` : undefined}>
            {ctx.importance_groups.length ? (
              <>
                <ImportanceChart groups={ctx.importance_groups} />
                <p className="mt-4 text-[13px] text-[var(--text-muted)]">Shares add up to 100% across the features measured. Importance shows what the model relies on, not cause and effect.</p>
              </>
            ) : (
              <p className="text-sm text-[var(--text-secondary)]">No feature importance yet: it is computed when a model is trained.</p>
            )}
          </Section>

          {ctx.leaderboard.length > 0 && (
            <Section id="models" title="Models compared" subtitle={`Ranked by ${ctx.primary_metric_label} from 3-fold cross-validation on the training split. Hold-out is the untouched 20% test split.`}>
              <Leaderboard rows={ctx.leaderboard} metricLabel={ctx.primary_metric_label} />
            </Section>
          )}

          {isClass && hold.confusion_matrix && hold.class_labels && hold.confusion_matrix.length <= 10 && (
            <Section id="holdout" title="Where it is right and wrong" subtitle={`Hold-out split, ${(hold.n_samples ?? 0).toLocaleString()} rows`} defaultOpen={false}>
              <ConfusionMatrix cm={hold.confusion_matrix} labels={hold.class_labels} />
            </Section>
          )}

          {can('MODEL_EVALUATE') && (
            <Section id="predict" title="Try a prediction" subtitle="Score one row with the saved model" defaultOpen={false}>
              <PredictPanel datasetName={datasetName} />
            </Section>
          )}

          {can('MODEL_TRAIN') && (
            <Section id="retrain" title="Compare other algorithms" subtitle="Optional: train a different set of models on the same data" defaultOpen={false}>
              <RetrainPanel problemType={ctx.problem_type} target={ctx.target} onDone={load} />
            </Section>
          )}

          <Section id="data" title="Data checks" subtitle="Counts on every row, and what cleaning changed" defaultOpen={false}>
            <DataChecks ctx={ctx} />
          </Section>
        </>
      )}
    </div>
  );
}
