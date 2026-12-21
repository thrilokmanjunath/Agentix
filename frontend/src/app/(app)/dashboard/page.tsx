"use client";

import React, { useEffect, useState } from 'react';
import Link from 'next/link';
import { useSession } from 'next-auth/react';
import { ArrowRight, FileUp, MessageSquare } from 'lucide-react';
import { appApiFetch, backendFetch } from '@/lib/backendClient';
import { displayDatasetName, usePlatformStore } from '@/store/platformStore';
import { fmt, type ReportContext } from '@/lib/reportTypes';
import { Button } from '@/components/ui/Button';
import { Skeleton } from '@/components/ui/Skeleton';
import { EmptyState } from '@/components/ui/EmptyState';

/*
 * Overview: where to continue. Most recent dataset first with its headline
 * result, then the rest. No system internals here; those live in Settings
 * and Administration.
 */

interface DatasetRow {
  id: string;
  name: string;
  rows: number | null;
  columns: number | null;
  target_column: string | null;
  has_trained_model: boolean;
  created_at: string | null;
}

export default function OverviewPage() {
  const { data: session } = useSession();
  const { setDatasetName } = usePlatformStore();
  const [firstName, setFirstName] = useState<string | null>(null);
  const [datasets, setDatasets] = useState<DatasetRow[] | null>(null);
  const [latest, setLatest] = useState<ReportContext | null | undefined>(undefined);

  useEffect(() => {
    let alive = true;
    appApiFetch('/api/users/profile')
      .then((r) => (r.ok ? r.json() : null))
      .then((p) => alive && p?.firstName && setFirstName(p.firstName))
      .catch(() => undefined);
    backendFetch('/api/v1/dataset/list')
      .then((r) => (r.ok ? r.json() : { datasets: [] }))
      .then(async (j) => {
        if (!alive) return;
        const list: DatasetRow[] = j?.datasets || [];
        setDatasets(list);
        if (!list.length) return setLatest(null);
        const r = await backendFetch(`/api/v1/platform/reports?dataset_name=${encodeURIComponent(list[0].name)}`);
        const rj = r.ok ? await r.json() : null;
        if (alive) setLatest(rj?.data ?? null);
      })
      .catch(() => alive && setDatasets([]));
    return () => { alive = false; };
  }, []);

  const name = firstName || session?.user?.name?.split(' ')[0] || session?.user?.email?.split('@')[0] || '';
  const recent = datasets?.[0];
  const best = latest?.best;

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-8 px-6 pb-16 pt-8">
      <header className="flex flex-col gap-4 border-b border-[var(--border-subtle)] pb-6 md:flex-row md:items-end md:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">{name ? `Welcome back, ${name}` : 'Welcome back'}</h1>
          <p className="mt-1 text-sm text-[var(--text-secondary)]">Continue where you left off, or add a new file.</p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <Link href="/agent-console"><Button variant="ghost" leftIcon={<MessageSquare size={16} />}>Ask the assistant</Button></Link>
          <Link href="/data-dock"><Button variant={recent ? 'secondary' : 'primary'} leftIcon={<FileUp size={16} />}>Add data</Button></Link>
        </div>
      </header>

      {datasets === null && (
        <div className="flex flex-col gap-3" aria-busy="true" aria-label="Loading">
          <Skeleton className="h-32 w-full" />
          <Skeleton className="h-48 w-full" />
        </div>
      )}

      {datasets && datasets.length === 0 && (
        <EmptyState icon={FileUp} title="Add your first file" description="Drop a CSV, Excel, JSON or Parquet file. Agentix profiles every row, compares models and explains the best one, on this computer." actionLabel="Go to Data Dock" actionHref="/data-dock" />
      )}

      {recent && (
        <section aria-labelledby="continue" className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)] px-5 py-5">
          <p id="continue" className="text-[13px] text-[var(--text-secondary)]">Most recent</p>
          <div className="mt-1 flex flex-col gap-4 md:flex-row md:items-end md:justify-between">
            <div className="min-w-0">
              <h2 className="truncate text-lg font-semibold">{displayDatasetName(recent.name)}</h2>
              <p className="text-sm text-[var(--text-secondary)]">
                {(recent.rows ?? 0).toLocaleString()} rows × {recent.columns ?? 'n/a'} columns
                {recent.target_column ? ` · predicting ${recent.target_column}` : ' · no column to predict yet'}
              </p>
              {latest === undefined ? (
                <Skeleton className="mt-3 h-5 w-72" />
              ) : best ? (
                <p className="mt-3 text-sm">
                  Best model <span className="font-medium">{best.model}</span>, cross-validated {latest?.primary_metric_label} <span className="num font-medium">{fmt(best.cv_mean)}</span>
                  {latest?.importance_groups?.[0] ? <> · top driver <span className="font-medium">{latest.importance_groups[0].feature}</span></> : null}
                </p>
              ) : (
                <p className="mt-3 text-sm text-[var(--text-secondary)]">No model results yet.</p>
              )}
            </div>
            <div className="flex shrink-0 items-center gap-2">
              <Link href="/intelligence-reports" onClick={() => setDatasetName(recent.name)}><Button variant="ghost">Report</Button></Link>
              <Link href="/insights" onClick={() => setDatasetName(recent.name)}><Button variant="primary" rightIcon={<ArrowRight size={15} />}>Open results</Button></Link>
            </div>
          </div>
        </section>
      )}

      {datasets && datasets.length > 1 && (
        <section aria-labelledby="others" className="flex flex-col gap-3">
          <div className="flex items-end justify-between">
            <h2 id="others" className="text-base font-semibold">Other datasets</h2>
            <Link href="/data-dock" className="text-[13px] text-[var(--accent-primary)] hover:underline">See all in Data Dock</Link>
          </div>
          <ul className="divide-y divide-[var(--border-subtle)] rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)]">
            {datasets.slice(1, 6).map((d) => (
              <li key={d.id} className="flex items-center justify-between gap-4 px-4 py-3">
                <div className="min-w-0">
                  <p className="truncate text-sm font-medium">{displayDatasetName(d.name)}</p>
                  <p className="text-[13px] text-[var(--text-secondary)]">{(d.rows ?? 0).toLocaleString()} rows{d.target_column ? ` · predicting ${d.target_column}` : ''}</p>
                </div>
                <Link href="/insights" onClick={() => setDatasetName(d.name)}><Button size="sm">Open</Button></Link>
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
