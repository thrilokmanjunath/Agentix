"use client";

import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useDropzone, type FileRejection } from 'react-dropzone';
import { useRouter } from 'next/navigation';
import { AlertCircle, ArrowRight, Check, FileUp, RefreshCw, RotateCcw, Trash2, X } from 'lucide-react';
import {
  displayDatasetName,
  fetchJobStatus,
  uploadErrorMessage,
  uploadFileResumable,
  usePlatformStore,
} from '@/store/platformStore';
import { backendFetch } from '@/lib/backendClient';
import { usePermissions } from '@/lib/permissions';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { Skeleton } from '@/components/ui/Skeleton';

/* ------------------------------------------------------------------------
 * Data Dock: add files -> each is uploaded (resumable) and processed by the
 * nine-stage pipeline -> open its results.
 * Several files can be added at once; they upload one after another and the
 * back end queues their pipelines. Every file shows its own progress, error
 * and next action, so nothing has to be remembered between screens.
 * --------------------------------------------------------------------- */

const ACCEPT = {
  'text/csv': ['.csv'],
  'text/tab-separated-values': ['.tsv'],
  'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'],
  'application/json': ['.json'],
  'application/x-ndjson': ['.jsonl', '.ndjson'],
  'application/octet-stream': ['.parquet'],
};
const MAX_FILES_PER_DROP = 10;

const STAGE_LABEL: Record<string, string> = {
  UploadAgent: 'Receiving the file',
  ParserAgent: 'Reading every row',
  ProfilingAgent: 'Profiling every row',
  CleaningAgent: 'Cleaning',
  EDAAgent: 'Exploring',
  FeatureEngineeringAgent: 'Preparing features',
  TrainingAgent: 'Training and comparing models',
  EvaluationAgent: 'Testing the best model',
  ReportAgent: 'Writing the report',
};

type Phase = 'waiting' | 'uploading' | 'processing' | 'ready' | 'failed' | 'cancelled';

interface QueueItem {
  key: string;
  file: File;
  phase: Phase;
  uploadPct: number;
  jobId?: string;
  datasetName?: string;
  stage?: string;
  stageIndex?: number;
  totalStages?: number;
  progress?: number;
  error?: string;
}

interface DatasetRow {
  id: string;
  name: string;
  rows: number | null;
  columns: number | null;
  target_column: string | null;
  problem_type: string | null;
  has_trained_model: boolean;
  created_at: string | null;
}

interface Preview {
  name: string;
  columns: number;
  column_names: string[];
  dtypes?: Record<string, string>;
  target_column?: string | null;
  preview: Record<string, unknown>[];
}

function formatBytes(n: number): string {
  if (n < 1024) return `${n} B`;
  if (n < 1024 ** 2) return `${(n / 1024).toFixed(0)} KB`;
  if (n < 1024 ** 3) return `${(n / 1024 ** 2).toFixed(1)} MB`;
  return `${(n / 1024 ** 3).toFixed(2)} GB`;
}

function formatDate(iso: string | null): string {
  if (!iso) return '';
  const d = new Date(iso);
  return d.toLocaleDateString(undefined, { day: 'numeric', month: 'short' }) + ', ' + d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
}

function StepIndicator({ step }: { step: 1 | 2 | 3 }) {
  const steps = ['Add files', 'Processing', 'Review results'];
  return (
    <ol className="flex shrink-0 items-center gap-2 text-sm" aria-label="Progress">
      {steps.map((label, i) => {
        const n = (i + 1) as 1 | 2 | 3;
        const done = n < step;
        const current = n === step;
        return (
          <li key={label} className="flex items-center gap-2" aria-current={current ? 'step' : undefined}>
            <span
              className={`flex h-5 w-5 items-center justify-center rounded-full border text-[11px] font-medium ${
                done
                  ? 'border-[var(--accent-primary)] bg-[var(--accent-primary)] text-[var(--accent-foreground)]'
                  : current
                  ? 'border-[var(--accent-primary)] text-[var(--accent-primary)]'
                  : 'border-[var(--border-strong)] text-[var(--text-muted)]'
              }`}
            >
              {done ? <Check size={11} strokeWidth={2.5} /> : n}
            </span>
            <span className={`whitespace-nowrap ${current ? 'font-medium text-[var(--text-primary)]' : 'text-[var(--text-secondary)]'}`}>{label}</span>
            {i < steps.length - 1 && <span className="mx-1 h-px w-5 bg-[var(--border-strong)]" aria-hidden />}
          </li>
        );
      })}
    </ol>
  );
}

function QueueRow({ item, onOpen, onRetry, onRemove, onCancel }: {
  item: QueueItem;
  onOpen: () => void;
  onRetry: () => void;
  onRemove: () => void;
  onCancel: () => void;
}) {
  const pct = item.phase === 'uploading' ? item.uploadPct : item.phase === 'processing' ? item.progress ?? 0 : item.phase === 'ready' ? 100 : 0;
  let status: React.ReactNode = <span className="text-[var(--text-muted)]">Waiting</span>;
  if (item.phase === 'uploading') status = <span>Uploading {item.uploadPct}%</span>;
  if (item.phase === 'processing') {
    const label = item.stage ? STAGE_LABEL[item.stage] || item.stage : 'Queued';
    status = (
      <span>
        {label}
        {item.totalStages ? <span className="text-[var(--text-muted)]"> · step {Math.min((item.stageIndex ?? 0) + 1, item.totalStages)} of {item.totalStages}</span> : null}
      </span>
    );
  }
  if (item.phase === 'ready') status = <span className="text-[var(--success)]">Ready</span>;
  if (item.phase === 'cancelled') status = <span className="text-[var(--text-muted)]">Cancelled</span>;
  if (item.phase === 'failed') status = <span className="text-[var(--danger)]">Failed</span>;

  return (
    <li className="grid grid-cols-[1fr_auto] gap-x-4 gap-y-1.5 px-4 py-3">
      <div className="min-w-0">
        <p className="truncate text-sm font-medium text-[var(--text-primary)]" title={item.file.name}>{item.file.name}</p>
        <p className="text-[13px] text-[var(--text-secondary)]">
          {formatBytes(item.file.size)} · {status}
        </p>
      </div>
      <div className="flex items-center gap-2 self-center">
        {item.phase === 'ready' && (
          <Button size="sm" onClick={onOpen} rightIcon={<ArrowRight size={14} />}>Open results</Button>
        )}
        {item.phase === 'failed' && (
          <Button size="sm" onClick={onRetry} leftIcon={<RotateCcw size={13} />}>Retry</Button>
        )}
        {item.phase === 'processing' && (
          <Button variant="ghost" size="sm" onClick={onCancel}>Cancel</Button>
        )}
        {(item.phase === 'waiting' || item.phase === 'failed' || item.phase === 'cancelled' || item.phase === 'ready') && (
          <button
            type="button"
            onClick={onRemove}
            className="flex h-8 w-8 items-center justify-center rounded-md text-[var(--text-muted)] hover:bg-[var(--surface-secondary)] hover:text-[var(--text-primary)]"
            aria-label={`Remove ${item.file.name} from this list`}
            title="Remove from this list"
          >
            <X size={15} />
          </button>
        )}
      </div>
      {(item.phase === 'uploading' || item.phase === 'processing') && (
        <div className="col-span-2 h-1 overflow-hidden rounded-full bg-[var(--surface-secondary)]" role="progressbar" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100} aria-label={`${item.file.name} progress`}>
          <div className="h-full bg-[var(--accent-primary)] transition-[width] duration-300" style={{ width: `${Math.max(2, pct)}%` }} />
        </div>
      )}
      {item.phase === 'failed' && item.error && (
        <p className="col-span-2 flex items-start gap-1.5 text-[13px] text-[var(--danger)]">
          <AlertCircle size={14} className="mt-0.5 shrink-0" />
          <span>{item.error}</span>
        </p>
      )}
    </li>
  );
}

export default function DataDockPage() {
  const router = useRouter();
  const { datasetName, setDatasetName } = usePlatformStore();
  const [queue, setQueue] = useState<QueueItem[]>([]);
  const [rejected, setRejected] = useState<string | null>(null);
  const [datasets, setDatasets] = useState<DatasetRow[] | null>(null);
  const [listError, setListError] = useState<string | null>(null);
  const [preview, setPreview] = useState<Preview | null>(null);
  const [previewLoading, setPreviewLoading] = useState(false);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [targetDraft, setTargetDraft] = useState<string>('');
  const [rerunState, setRerunState] = useState<'idle' | 'saving' | 'started' | 'error'>('idle');
  const uploading = useRef(false);
  const { can, role } = usePermissions();
  const canUpload = can('DATASET_WRITE');

  const loadDatasets = useCallback(async () => {
    try {
      const res = await backendFetch('/api/v1/dataset/list');
      const json = await res.json().catch(() => ({}));
      if (!res.ok) throw new Error(json?.detail || `Could not list datasets (HTTP ${res.status}).`);
      setDatasets(json?.datasets || []);
      setListError(null);
    } catch (e: unknown) {
      setListError(uploadErrorMessage(e));
      setDatasets((prev) => prev ?? []);
    }
  }, []);

  useEffect(() => {
    loadDatasets();
  }, [loadDatasets]);

  const update = useCallback((key: string, patch: Partial<QueueItem>) => {
    setQueue((q) => q.map((it) => (it.key === key ? { ...it, ...patch } : it)));
  }, []);

  // Upload waiting files one at a time (keeps memory and bandwidth predictable).
  useEffect(() => {
    if (uploading.current) return;
    const next = queue.find((it) => it.phase === 'waiting');
    if (!next) return;
    uploading.current = true;
    update(next.key, { phase: 'uploading', uploadPct: 0, error: undefined });
    uploadFileResumable(next.file, (pct) => update(next.key, { uploadPct: pct }))
      .then(({ job_id, dataset_name }) => {
        update(next.key, { phase: 'processing', jobId: job_id, datasetName: dataset_name, progress: 0 });
      })
      .catch((e) => update(next.key, { phase: 'failed', error: uploadErrorMessage(e) }))
      .finally(() => {
        uploading.current = false;
        setQueue((q) => [...q]); // wake the effect for the next file
      });
  }, [queue, update]);

  // Poll every file that is being processed.
  const processingIds = useMemo(() => queue.filter((it) => it.phase === 'processing' && it.jobId).map((it) => `${it.key}|${it.jobId}`).join(','), [queue]);
  useEffect(() => {
    if (!processingIds) return;
    let stop = false;
    const tick = async () => {
      for (const pair of processingIds.split(',')) {
        const [key, jobId] = pair.split('|');
        try {
          const st = await fetchJobStatus(jobId);
          if (stop) return;
          if (st.status === 'completed') {
            update(key, { phase: 'ready', progress: 100 });
            loadDatasets();
          } else if (st.status === 'failed') {
            update(key, { phase: 'failed', error: st.error || 'Processing failed.' });
          } else if ((st.status as string) === 'cancelled') {
            update(key, { phase: 'cancelled' });
          } else {
            update(key, { stage: st.current_stage, stageIndex: st.current_stage_index, totalStages: st.total_stages, progress: st.progress });
          }
        } catch {
          /* transient: keep polling */
        }
      }
    };
    tick();
    const t = setInterval(tick, 1500);
    return () => {
      stop = true;
      clearInterval(t);
    };
  }, [processingIds, update, loadDatasets]);

  const onDrop = useCallback((files: File[]) => {
    setRejected(null);
    setQueue((q) => {
      const known = new Set(q.filter((it) => it.phase !== 'failed' && it.phase !== 'cancelled').map((it) => `${it.file.name}:${it.file.size}`));
      const added = files
        .filter((f) => !known.has(`${f.name}:${f.size}`))
        .map((f) => ({ key: `${f.name}:${f.size}:${f.lastModified}:${Math.random().toString(36).slice(2, 7)}`, file: f, phase: 'waiting' as Phase, uploadPct: 0 }));
      return [...q, ...added];
    });
  }, []);

  const onDropRejected = useCallback((rejections: FileRejection[]) => {
    const tooMany = rejections.some((r) => r.errors.some((e) => e.code === 'too-many-files'));
    const names = rejections.map((r) => r.file.name).slice(0, 3).join(', ');
    setRejected(
      tooMany
        ? `Add up to ${MAX_FILES_PER_DROP} files at a time.`
        : `Not a supported type: ${names}. Use CSV, TSV, Excel (.xlsx), JSON, JSON Lines or Parquet.`,
    );
  }, []);

  const { getRootProps, getInputProps, isDragActive, open } = useDropzone({
    disabled: !canUpload,
    onDrop,
    onDropRejected,
    accept: ACCEPT,
    multiple: true,
    maxFiles: MAX_FILES_PER_DROP,
    noClick: true,
  });

  const openResults = (name?: string) => {
    if (!name) return;
    setDatasetName(name);
    router.push('/insights');
  };

  const cancelJob = async (item: QueueItem) => {
    if (!item.jobId) return;
    try {
      await backendFetch(`/api/v1/jobs/${item.jobId}/cancel`, { method: 'POST' });
    } catch {
      /* the poller reports the final state */
    }
  };

  const showPreview = useCallback(async (name: string) => {
    setPreviewLoading(true);
    setRerunState('idle');
    try {
      const res = await backendFetch(`/api/v1/dataset/${encodeURIComponent(name)}/preview?limit=15`);
      const json = await res.json();
      setPreview(json?.dataset || null);
      setTargetDraft(json?.dataset?.target_column || '');
    } catch {
      setPreview(null);
    } finally {
      setPreviewLoading(false);
    }
  }, []);

  const deleteDataset = async (name: string) => {
    const res = await backendFetch(`/api/v1/dataset/${encodeURIComponent(name)}`, { method: 'DELETE' });
    setConfirmDelete(null);
    if (res.ok) {
      setDatasets((prev) => (prev || []).filter((d) => d.name !== name));
      if (preview?.name === name) setPreview(null);
    }
  };

  const saveTargetAndRerun = async () => {
    if (!preview) return;
    setRerunState('saving');
    try {
      const t = await backendFetch(`/api/v1/dataset/${encodeURIComponent(preview.name)}/target`, {
        method: 'PATCH',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ target_column: targetDraft || null }),
      });
      if (!t.ok) throw new Error('Could not save the target column.');
      const r = await backendFetch('/api/v1/platform/start-workflow', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ dataset_name: preview.name }),
      });
      if (!r.ok) throw new Error('Could not start the pipeline.');
      setPreview({ ...preview, target_column: targetDraft });
      setRerunState('started');
    } catch {
      setRerunState('error');
    }
  };

  const active = queue.filter((it) => it.phase === 'waiting' || it.phase === 'uploading' || it.phase === 'processing').length;
  const ready = queue.filter((it) => it.phase === 'ready');
  const step: 1 | 2 | 3 = active > 0 ? 2 : ready.length > 0 ? 3 : 1;

  return (
    <div className="mx-auto flex w-full max-w-5xl flex-col gap-8 px-6 pb-16 pt-8">
      <header className="flex flex-col gap-4 border-b border-[var(--border-subtle)] pb-6 md:flex-row md:items-end md:justify-between">
        <div>
          <h1 className="text-2xl font-semibold tracking-tight">Data Dock</h1>
          <p className="mt-1 max-w-xl text-sm text-[var(--text-secondary)]">
            Add tabular files. Each one is profiled on every row, modelled and explained on this computer.
          </p>
        </div>
        <StepIndicator step={step} />
      </header>

      {/* 1. Add files */}
      <section aria-labelledby="add-files">
        <h2 id="add-files" className="sr-only">Add files</h2>
        <div
          {...getRootProps()}
          className={`flex flex-col items-center justify-center gap-3 rounded-lg border border-dashed px-6 py-10 text-center transition-colors ${
            isDragActive ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)]' : 'border-[var(--border-strong)] bg-[var(--surface-primary)]'
          }`}
        >
          <input {...getInputProps()} aria-label="Choose data files" />
          <FileUp size={22} strokeWidth={1.5} className="text-[var(--text-muted)]" aria-hidden />
          <div>
            <p className="text-[15px] font-medium">{isDragActive ? 'Drop to add' : 'Drop files here'}</p>
            <p className="mt-1 text-[13px] text-[var(--text-secondary)]">
              CSV, TSV, Excel (.xlsx), JSON, JSON Lines or Parquet · up to {MAX_FILES_PER_DROP} files at once · large files resume if interrupted
            </p>
          </div>
          {canUpload ? (
            <Button variant="primary" size="lg" onClick={open}>Choose files</Button>
          ) : (
            <p className="text-[13px] text-[var(--text-secondary)]">Your role ({role}) can open existing datasets but not add new ones.</p>
          )}
        </div>
        {rejected && (
          <p role="alert" className="mt-3 flex items-center gap-1.5 text-[13px] text-[var(--danger)]">
            <AlertCircle size={14} /> {rejected}
          </p>
        )}
      </section>

      {/* 2. Processing queue */}
      {queue.length > 0 && (
        <section aria-labelledby="queue" className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)]">
          <div className="flex items-center justify-between border-b border-[var(--border-subtle)] px-4 py-3">
            <h2 id="queue" className="text-sm font-semibold">
              This session <span className="font-normal text-[var(--text-secondary)]">· {ready.length} of {queue.length} ready</span>
            </h2>
            {active === 0 && (
              <Button variant="ghost" size="sm" onClick={() => setQueue([])}>Clear list</Button>
            )}
          </div>
          <ul className="divide-y divide-[var(--border-subtle)]" aria-live="polite">
            {queue.map((it) => (
              <QueueRow
                key={it.key}
                item={it}
                onOpen={() => openResults(it.datasetName)}
                onRetry={() => update(it.key, { phase: 'waiting', error: undefined, uploadPct: 0 })}
                onRemove={() => setQueue((q) => q.filter((x) => x.key !== it.key))}
                onCancel={() => cancelJob(it)}
              />
            ))}
          </ul>
          {active === 0 && ready.length > 0 && (
            <div className="flex flex-wrap items-center justify-between gap-3 border-t border-[var(--border-subtle)] bg-[var(--accent-soft-alpha)] px-4 py-3">
              <p className="text-sm">
                {ready.length === 1 ? 'Your file is ready.' : `${ready.length} files are ready.`} Profile, model comparison and explanations are waiting.
              </p>
              <Button variant="primary" onClick={() => openResults(ready[ready.length - 1].datasetName)} rightIcon={<ArrowRight size={15} />}>
                Open {displayDatasetName(ready[ready.length - 1].datasetName)}
              </Button>
            </div>
          )}
        </section>
      )}

      {/* 3. Datasets on this computer */}
      <section aria-labelledby="datasets" className="flex flex-col gap-3">
        <div className="flex items-end justify-between">
          <div>
            <h2 id="datasets" className="text-base font-semibold">Your datasets</h2>
            <p className="text-[13px] text-[var(--text-secondary)]">Open one to see its results, or preview it to change what is predicted.</p>
          </div>
          <Button variant="ghost" size="sm" onClick={loadDatasets} leftIcon={<RefreshCw size={13} />}>Refresh</Button>
        </div>

        {listError && (
          <p role="alert" className="flex items-center gap-1.5 text-[13px] text-[var(--danger)]">
            <AlertCircle size={14} /> {listError}
          </p>
        )}

        {datasets === null ? (
          <div className="space-y-2" aria-busy="true" aria-label="Loading datasets">
            {[0, 1, 2].map((i) => <Skeleton key={i} className="h-11 w-full" />)}
          </div>
        ) : datasets.length === 0 ? (
          <p className="rounded-lg border border-[var(--border-subtle)] px-4 py-6 text-sm text-[var(--text-secondary)]">
            No datasets yet. Add a file above to start.
          </p>
        ) : (
          <div className="overflow-x-auto rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)]">
            <table className="w-full text-left text-sm">
              <thead className="border-b border-[var(--border-subtle)] text-[13px] text-[var(--text-secondary)]">
                <tr>
                  <th className="px-4 py-2.5 font-medium">File</th>
                  <th className="px-4 py-2.5 text-right font-medium">Rows</th>
                  <th className="px-4 py-2.5 text-right font-medium">Columns</th>
                  <th className="px-4 py-2.5 font-medium">Predicts</th>
                  <th className="px-4 py-2.5 font-medium">Added</th>
                  <th className="px-4 py-2.5"><span className="sr-only">Actions</span></th>
                </tr>
              </thead>
              <tbody className="divide-y divide-[var(--border-subtle)]">
                {datasets.map((d) => {
                  const isActive = d.name === datasetName;
                  return (
                    <tr key={d.id} className={isActive ? 'bg-[var(--surface-secondary)]' : ''}>
                      <td className="max-w-[280px] px-4 py-2.5">
                        <div className="flex items-center gap-2">
                          <span className="truncate font-medium" title={displayDatasetName(d.name)}>{displayDatasetName(d.name)}</span>
                          {isActive && <Badge variant="teal" size="sm">Open</Badge>}
                        </div>
                      </td>
                      <td className="num px-4 py-2.5 text-right">{d.rows != null ? d.rows.toLocaleString() : 'n/a'}</td>
                      <td className="num px-4 py-2.5 text-right">{d.columns ?? 'n/a'}</td>
                      <td className="px-4 py-2.5 text-[var(--text-secondary)]">{d.target_column || 'Not set'}</td>
                      <td className="whitespace-nowrap px-4 py-2.5 text-[var(--text-secondary)]">{formatDate(d.created_at)}</td>
                      <td className="px-4 py-2">
                        <div className="flex items-center justify-end gap-1.5">
                          {confirmDelete === d.name ? (
                            <>
                              <span className="text-[13px] text-[var(--text-secondary)]">Delete for good?</span>
                              <Button variant="danger" size="sm" onClick={() => deleteDataset(d.name)}>Delete</Button>
                              <Button variant="ghost" size="sm" onClick={() => setConfirmDelete(null)}>Keep</Button>
                            </>
                          ) : (
                            <>
                              <Button size="sm" onClick={() => openResults(d.name)}>Open</Button>
                              <Button variant="ghost" size="sm" onClick={() => showPreview(d.name)}>Preview</Button>
                              {can('DATASET_DELETE') && <button
                                type="button"
                                onClick={() => setConfirmDelete(d.name)}
                                className="flex h-8 w-8 items-center justify-center rounded-md text-[var(--text-muted)] hover:bg-[var(--danger-soft)] hover:text-[var(--danger)]"
                                aria-label={`Delete ${displayDatasetName(d.name)}`}
                                title="Delete"
                              >
                                <Trash2 size={14} />
                              </button>}
                            </>
                          )}
                        </div>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}

        {previewLoading && <Skeleton className="h-48 w-full" />}
        {preview && !previewLoading && (
          <div className="rounded-lg border border-[var(--border-subtle)] bg-[var(--surface-primary)]">
            <div className="flex flex-wrap items-end justify-between gap-4 border-b border-[var(--border-subtle)] px-4 py-3">
              <div>
                <h3 className="text-sm font-semibold">{displayDatasetName(preview.name)}</h3>
                <p className="text-[13px] text-[var(--text-secondary)]">First {preview.preview?.length || 0} rows · {preview.columns} columns</p>
              </div>
              <div className="flex flex-wrap items-end gap-2">
                <label className="flex flex-col gap-1 text-[13px] text-[var(--text-secondary)]">
                  Column to predict
                  <select
                    value={targetDraft}
                    onChange={(e) => { setTargetDraft(e.target.value); setRerunState('idle'); }}
                    className="h-8 min-w-[200px] rounded-md border border-[var(--border-strong)] bg-[var(--surface-primary)] px-2 text-sm text-[var(--text-primary)]"
                  >
                    <option value="">None (profile only)</option>
                    {(preview.column_names || []).map((col) => (
                      <option key={col} value={col}>{col}{preview.dtypes?.[col] ? ` (${preview.dtypes[col]})` : ''}</option>
                    ))}
                  </select>
                </label>
                {can('MODEL_TRAIN') && can('DATASET_WRITE') && <Button
                  variant={targetDraft !== (preview.target_column || '') ? 'primary' : 'secondary'}
                  size="sm"
                  onClick={saveTargetAndRerun}
                  isLoading={rerunState === 'saving'}
                  disabled={targetDraft === (preview.target_column || '') && rerunState !== 'error'}
                >
                  Save and run again
                </Button>}
                <Button variant="ghost" size="sm" onClick={() => setPreview(null)}>Close</Button>
              </div>
            </div>
            {rerunState === 'started' && (
              <p className="border-b border-[var(--border-subtle)] bg-[var(--success-soft)] px-4 py-2 text-[13px] text-[var(--success)]">
                Running again with “{targetDraft || 'no target'}”. Results update on the Models page when it finishes.
              </p>
            )}
            {rerunState === 'error' && (
              <p className="border-b border-[var(--border-subtle)] bg-[var(--danger-soft)] px-4 py-2 text-[13px] text-[var(--danger)]">
                Could not start the run. Check your role allows training, then try again.
              </p>
            )}
            <div className="max-h-80 overflow-auto">
              <table className="w-full text-left text-[13px]">
                <thead className="sticky top-0 bg-[var(--surface-secondary)]">
                  <tr>
                    {(preview.column_names || []).slice(0, 14).map((col) => (
                      <th key={col} className={`whitespace-nowrap px-3 py-2 font-medium ${col === targetDraft ? 'text-[var(--accent-primary)]' : ''}`}>{col}</th>
                    ))}
                  </tr>
                </thead>
                <tbody className="divide-y divide-[var(--border-subtle)]">
                  {(preview.preview || []).map((row, i) => (
                    <tr key={i}>
                      {(preview.column_names || []).slice(0, 14).map((col) => (
                        <td key={col} className="max-w-[180px] truncate whitespace-nowrap px-3 py-1.5 text-[var(--text-secondary)]">
                          {row[col] === null || row[col] === undefined || row[col] === '' ? <span className="text-[var(--text-muted)]">empty</span> : String(row[col])}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </section>
    </div>
  );
}
