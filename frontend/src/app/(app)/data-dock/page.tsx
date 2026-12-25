"use client";

import React, { useState, useCallback, useEffect, useRef } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { useDropzone } from 'react-dropzone';
import {
  UploadCloud,
  Loader2,
  AlertCircle,
  CheckCircle2,
  ArrowRight,
  Clock,
  Cpu,
  Lock,
  Database,
  Table as TableIcon,
  Trash2,
  RefreshCw
} from 'lucide-react';
import { usePlatformStore } from '@/store/platformStore';
import { backendFetch } from '@/lib/backendClient';
import { useRouter } from 'next/navigation';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';

export default function DatasetsPage() {
  const router = useRouter();
  const { datasetName, uploadDataset, pollJobStatus, jobStatus, clearJob, setDatasetName, uploadProgress } = usePlatformStore();
  const [file, setFile] = useState<File | null>(null);
  const [phase, setPhase] = useState<'idle' | 'uploading' | 'processing' | 'completed' | 'error'>('idle');
  const [uploadError, setUploadError] = useState<string | null>(null);
  const pollingRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const [datasets, setDatasets] = useState<any[]>([]);
  const [loadingDatasets, setLoadingDatasets] = useState(false);
  const [datasetListError, setDatasetListError] = useState<string | null>(null);
  const [previewData, setPreviewData] = useState<any | null>(null);

  const fetchDatasetList = useCallback(async () => {
    setLoadingDatasets(true);
    try {
      const res = await backendFetch('/api/v1/dataset/list');
      if (res.ok) {
        const json = await res.json();
        setDatasets(json?.datasets || []);
        setDatasetListError(null);
      } else {
        const errJson = await res.json().catch(() => ({}));
        setDatasetListError(errJson?.detail || `Unable to list datasets (HTTP ${res.status}).`);
      }
    } catch (err: any) {
      const msg = err?.message || 'Unable to reach dataset backend.';
      setDatasetListError(
        msg === 'Load failed' || msg === 'Network Error'
          ? 'Unable to connect to local Agentix dataset engine. Please retry.'
          : msg
      );
    } finally {
      setLoadingDatasets(false);
    }
  }, []);

  const fetchPreview = useCallback(async (name: string) => {
    try {
      const res = await backendFetch(`/api/v1/dataset/${encodeURIComponent(name)}/preview?limit=15`);
      if (res.ok) {
        const json = await res.json();
        setPreviewData(json?.dataset || null);
      }
    } catch {
      setPreviewData(null);
    }
  }, []);

  useEffect(() => {
    fetchDatasetList();
    return () => {
      if (pollingRef.current) clearInterval(pollingRef.current);
    };
  }, [fetchDatasetList]);

  useEffect(() => {
    if (datasetName) fetchPreview(datasetName);
  }, [datasetName, fetchPreview]);

  useEffect(() => {
    if (!jobStatus) return;
    if (jobStatus.status === 'completed') {
      if (phase === 'idle') {
        clearJob();
        return;
      }
      setPhase('completed');
      if (pollingRef.current) {
        clearInterval(pollingRef.current);
        pollingRef.current = null;
      }
      const timer = setTimeout(() => {
        router.push('/insights');
      }, 2000);
      return () => clearTimeout(timer);
    }
    if (jobStatus.status === 'failed') {
      if (phase === 'idle') {
        clearJob();
        return;
      }
      setPhase('error');
      setUploadError(jobStatus.error || 'Pipeline processing failed.');
      if (pollingRef.current) {
        clearInterval(pollingRef.current);
        pollingRef.current = null;
      }
    }
  }, [jobStatus, router, phase, clearJob]);

  const startPolling = useCallback((jobId: string) => {
    if (pollingRef.current) clearInterval(pollingRef.current);
    pollingRef.current = setInterval(async () => {
      const status = await pollJobStatus(jobId);
      if (status && (status.status === 'completed' || status.status === 'failed')) {
        if (pollingRef.current) {
          clearInterval(pollingRef.current);
          pollingRef.current = null;
        }
      }
    }, 3000);
  }, [pollJobStatus]);

  const onDrop = useCallback(async (acceptedFiles: File[]) => {
    if (acceptedFiles.length === 0) return;
    const selectedFile = acceptedFiles[0];
    setFile(selectedFile);
    setPhase('uploading');
    setUploadError(null);
    clearJob();

    try {
      const result = await uploadDataset(selectedFile);
      if (result) {
        setDatasetName(result.dataset_name);
        setPhase('processing');
        startPolling(result.job_id);
      } else {
        setUploadError(usePlatformStore.getState().error || 'Upload failed. Please check file format.');
        setPhase('error');
      }
    } catch (err: any) {
      setUploadError(err?.message || 'Upload failed');
      setPhase('error');
    }
  }, [uploadDataset, setDatasetName, clearJob, startPolling]);

  const handleRetry = () => {
    setFile(null);
    setPhase('idle');
    setUploadError(null);
    clearJob();
  };

  const onDropRejected = useCallback(() => {
    setUploadError('Invalid file format. Supported: .csv, .tsv, .xlsx, .json, .jsonl, .ndjson, .parquet.');
    setPhase('error');
    clearJob();
  }, [clearJob]);

  const { getRootProps, getInputProps, isDragActive } = useDropzone({
    onDrop,
    onDropRejected,
    accept: {
      'text/csv': ['.csv'],
      'text/tab-separated-values': ['.tsv'],
      'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': ['.xlsx'],
      'application/json': ['.json'],
      'application/x-ndjson': ['.jsonl', '.ndjson'],
      'application/octet-stream': ['.parquet'],
    },
    maxFiles: 1,
  });

  const progress = jobStatus?.progress ?? 0;
  const currentStageIndex = jobStatus?.current_stage_index ?? 0;
  const estimatedRemaining = jobStatus?.estimated_remaining ?? 0;

  const formatETA = (seconds: number) => {
    if (seconds <= 0) return 'Analyzing stages...';
    if (seconds < 60) return `${seconds}s remaining`;
    const mins = Math.floor(seconds / 60);
    const secs = seconds % 60;
    return `${mins}m ${secs}s remaining`;
  };

  return (
    <div className="w-full flex flex-col gap-8 pb-16 max-w-5xl mx-auto pt-8 px-6 font-sans text-[var(--text-primary)]">
      
      {/* Header */}
      <div className="flex flex-col md:flex-row justify-between items-start md:items-center gap-4 border-b border-[var(--border-subtle)] pb-6">
        <div>
          <div className="flex items-center gap-2 mb-2">
            <Badge variant="teal" size="sm">
              <Database size={11} />
              Data Engineering Dock
            </Badge>
            <Badge variant="local" size="sm">
              <Lock size={11} />
              Isolated Storage
            </Badge>
          </div>
          <h1 className="text-2xl md:text-3xl font-extrabold tracking-tight text-[var(--text-primary)]">
            Dataset Ingestion & Profiling
          </h1>
          <p className="text-sm text-[var(--text-secondary)] mt-1">
            Ingest structured tabular files for automated 9-stage profiling, cleaning, feature engineering, and model training.
          </p>
        </div>
      </div>

      <AnimatePresence mode="wait">
        {phase === 'idle' && (
          <motion.div
            key="upload"
            initial={{ opacity: 0, y: 15 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98 }}
          >
            <div
              {...getRootProps()}
              className={`border-2 border-dashed rounded-2xl p-14 flex flex-col items-center justify-center text-center cursor-pointer transition-all duration-300 min-h-[420px] ${
                isDragActive
                  ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)] scale-[1.01]'
                  : 'border-[var(--border-subtle)] bg-[var(--surface-primary)] hover:border-[var(--accent-primary)] hover:bg-[var(--surface-secondary)]/50 shadow-md'
              }`}
            >
              <input {...getInputProps()} />
              <div
                className={`w-20 h-20 rounded-2xl flex items-center justify-center mb-6 transition-all duration-300 ${
                  isDragActive ? 'bg-[var(--accent-primary)] text-[var(--accent-foreground)] shadow-lg scale-110' : 'bg-[var(--accent-soft-alpha)] border border-[var(--accent-primary)]/30 text-[var(--accent-primary)] shadow-md'
                }`}
              >
                <UploadCloud size={36} />
              </div>
              <h3 className="text-xl md:text-2xl font-bold text-[var(--text-primary)] mb-2 font-heading">
                {isDragActive ? 'Release dataset to begin ingestion' : 'Ingest Tabular Dataset'}
              </h3>
              <p className="text-[var(--text-secondary)] text-sm max-w-sm mb-6 leading-relaxed">
                Drag and drop your dataset here or click to browse. Supports CSV, TSV, Parquet, JSON/JSONL and XLSX. Large CSV and Parquet files are streamed with bounded memory (limited by free disk space; resumable if interrupted).
              </p>
              <div className="flex flex-wrap items-center justify-center gap-2 text-xs font-mono text-[var(--text-secondary)]">
                <span className="px-2.5 py-1 rounded bg-[var(--surface-secondary)] border border-[var(--border-subtle)]">.CSV</span>
                <span className="px-2.5 py-1 rounded bg-[var(--surface-secondary)] border border-[var(--border-subtle)]">.TSV</span>
                <span className="px-2.5 py-1 rounded bg-[var(--surface-secondary)] border border-[var(--border-subtle)]">.XLSX</span>
                <span className="px-2.5 py-1 rounded bg-[var(--surface-secondary)] border border-[var(--border-subtle)]">.JSON / .JSONL</span>
                <span className="px-2.5 py-1 rounded bg-[var(--surface-secondary)] border border-[var(--border-subtle)]">.PARQUET</span>
              </div>
            </div>
          </motion.div>
        )}

        {phase === 'uploading' && (
          <motion.div
            key="uploading"
            initial={{ opacity: 0, scale: 0.98 }}
            animate={{ opacity: 1, scale: 1 }}
            exit={{ opacity: 0, scale: 0.98 }}
            className="border border-[var(--border-subtle)] rounded-2xl p-14 flex flex-col items-center justify-center text-center bg-[var(--surface-primary)] shadow-xl min-h-[400px]"
          >
            <div className="w-18 h-18 rounded-2xl bg-[var(--accent-soft-alpha)] border border-[var(--accent-primary)]/30 flex items-center justify-center mb-6 text-[var(--accent-primary)]">
              <Loader2 size={36} className="animate-spin" />
            </div>
            <h3 className="text-xl font-bold text-[var(--text-primary)] mb-2">
              Ingesting {file?.name}...
            </h3>
            <p className="text-[var(--text-secondary)] text-sm mb-6">Uploading securely to isolated tenant storage.</p>
            
            <div className="w-full max-w-md">
              <div className="flex justify-between mb-2 text-xs font-mono">
                <span className="text-[var(--text-secondary)]">Stream Progress</span>
                <span className="text-[var(--accent-primary)] font-bold">{uploadProgress}%</span>
              </div>
              <div className="w-full h-2.5 bg-[var(--surface-secondary)] rounded-full overflow-hidden border border-[var(--border-subtle)]">
                <motion.div
                  className="h-full bg-gradient-to-r from-[var(--accent-primary)] to-emerald-400 rounded-full"
                  initial={{ width: 0 }}
                  animate={{ width: `${uploadProgress}%` }}
                  transition={{ duration: 0.3, ease: 'easeOut' }}
                />
              </div>
            </div>
          </motion.div>
        )}

        {phase === 'processing' && (
          <motion.div
            key="processing"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.98 }}
            className="bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-2xl shadow-xl overflow-hidden font-mono"
          >
            <div className="p-8 border-b border-[var(--border-subtle)]">
              <div className="flex items-center gap-4 mb-6">
                <div className="w-12 h-12 rounded-xl bg-[var(--accent-soft-alpha)] border border-[var(--accent-primary)]/30 text-[var(--accent-primary)] flex items-center justify-center shrink-0">
                  <Cpu size={24} />
                </div>
                <div>
                  <h2 className="text-lg font-bold text-[var(--text-primary)] font-sans">Executing Pipeline: {file?.name}</h2>
                  <p className="text-[var(--text-secondary)] text-xs flex items-center gap-2 mt-1 font-mono">
                    <Clock size={13} className="text-[var(--accent-primary)]" />
                    {formatETA(estimatedRemaining)}
                  </p>
                </div>
                <div className="ml-auto text-right">
                  <div className="text-2xl font-bold text-[var(--accent-primary)]">{progress}%</div>
                  <div className="text-[11px] text-[var(--text-secondary)] font-sans">
                    Multi-Stage Autonomous ML
                  </div>
                </div>
              </div>

              <div className="w-full flex items-center gap-4 mb-2">
                <div className="text-[var(--accent-primary)] font-bold text-xs">
                  {progress < 10 ? `0${progress}` : progress}%
                </div>
                <div className="w-full h-2 bg-[var(--surface-secondary)] rounded-full overflow-hidden border border-[var(--border-subtle)]">
                  <div 
                    className="h-full bg-gradient-to-r from-[var(--accent-primary)] to-emerald-400 transition-all duration-300"
                    style={{ width: `${progress}%` }}
                  />
                </div>
              </div>
            </div>

            <div className="p-6 bg-[var(--surface-secondary)]/50 text-xs space-y-3">
              {[
                { label: 'Ingestion & Validation', index: -1 },
                { label: 'Data Quality & Imputation', index: 0 },
                { label: 'Profiling & Distribution', index: 1 },
                { label: 'Feature Engineering', index: 2 },
                { label: 'AutoML Model Training', index: 3 },
                { label: 'XAI Explainability', index: 4 },
                { label: 'Report Compilation', index: 5 },
              ].map((stage) => {
                const isDone = stage.index < currentStageIndex;
                const isActive = stage.index === currentStageIndex;

                let statusText = 'Queued';
                let statusColor = 'text-[var(--text-muted)]';
                
                if (stage.index === -1 || isDone) {
                   statusText = 'Completed';
                   statusColor = 'text-emerald-600 dark:text-emerald-400';
                } else if (isActive) {
                  statusText = 'Executing';
                  statusColor = 'text-[var(--accent-primary)] font-bold';
                }

                return (
                  <div key={stage.label} className="flex items-center justify-between py-1.5 border-b border-[var(--border-subtle)] last:border-none">
                    <span className="text-[var(--text-primary)] font-sans">{stage.label}</span>
                    <span className={`font-mono text-xs ${statusColor} flex items-center gap-1.5`}>
                      {isActive && <Loader2 size={11} className="animate-spin text-[var(--accent-primary)]" />}
                      {statusText}
                    </span>
                  </div>
                );
              })}
            </div>
          </motion.div>
        )}

        {phase === 'completed' && (
          <motion.div
            key="completed"
            initial={{ opacity: 0, scale: 0.95 }}
            animate={{ opacity: 1, scale: 1 }}
            className="border border-emerald-500/30 rounded-2xl p-14 flex flex-col items-center justify-center text-center bg-[var(--surface-primary)] shadow-xl min-h-[400px]"
          >
            <div className="w-18 h-18 rounded-2xl bg-emerald-500/15 border border-emerald-500/30 flex items-center justify-center mb-6 text-emerald-600 dark:text-emerald-400">
              <CheckCircle2 size={38} />
            </div>
            <h3 className="text-2xl font-bold text-[var(--text-primary)] mb-2 font-heading">Pipeline Complete</h3>
            <p className="text-[var(--text-secondary)] text-sm max-w-sm mb-6 leading-relaxed">
              All 9 autonomous stages executed successfully. Transitioning to Analysis & XAI Console...
            </p>
            <div className="flex items-center gap-2 text-[var(--accent-primary)] text-xs font-mono font-medium">
              <Loader2 size={14} className="animate-spin" />
              Redirecting
              <ArrowRight size={14} />
            </div>
          </motion.div>
        )}

        {phase === 'error' && (
          <motion.div
            key="error"
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            className="border border-rose-500/30 rounded-2xl p-14 flex flex-col items-center justify-center text-center bg-[var(--surface-primary)] shadow-xl min-h-[400px]"
          >
            <div className="w-18 h-18 rounded-2xl bg-rose-500/15 border border-rose-500/30 flex items-center justify-center mb-6 text-rose-500">
              <AlertCircle size={38} />
            </div>
            <h3 className="text-2xl font-bold text-[var(--text-primary)] mb-2 font-heading">Processing Interrupted</h3>
            <p className="text-[var(--text-secondary)] text-sm max-w-md mb-6 leading-relaxed">{uploadError}</p>
            <Button
              variant="teal"
              size="md"
              onClick={handleRetry}
            >
              Try Again
            </Button>
          </motion.div>
        )}
      </AnimatePresence>

      {/* Registered Datasets Switcher & Live Preview */}
      <div className="space-y-4 pt-2 border-t border-[var(--border-subtle)]">
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-lg font-bold text-[var(--text-primary)] flex items-center gap-2">
              <TableIcon size={17} className="text-[var(--accent-primary)]" />
              Registered Datasets ({datasets.length})
            </h2>
            <p className="text-xs text-[var(--text-secondary)]">
              Switch active workspace dataset, inspect rows, or change the target prediction column.
            </p>
          </div>
          <Button variant="outline" size="sm" onClick={fetchDatasetList} disabled={loadingDatasets}>
            <RefreshCw size={13} className={loadingDatasets ? 'animate-spin mr-1.5' : 'mr-1.5'} />
            Refresh
          </Button>
        </div>

        {datasetListError && (
          <div className="p-3 rounded-xl bg-rose-500/10 border border-rose-500/20 text-xs text-rose-600 dark:text-rose-400 flex items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <AlertCircle size={14} className="shrink-0" />
              <span>{datasetListError}</span>
            </div>
            <Button variant="outline" size="sm" onClick={fetchDatasetList}>
              Retry
            </Button>
          </div>
        )}

        {datasets.length === 0 ? (
          <div className="p-6 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-primary)] text-xs text-[var(--text-secondary)]">
            No registered datasets found yet. Drop a file above to run the 9-stage pipeline.
          </div>
        ) : (
          <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-3">
            {datasets.map((ds) => {
              const isActive = ds.name === datasetName;
              return (
                <div
                  key={ds.id}
                  onClick={() => setDatasetName(ds.name)}
                  className={`p-4 rounded-xl border cursor-pointer transition-all text-xs space-y-2 ${
                    isActive
                      ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)]'
                      : 'border-[var(--border-subtle)] bg-[var(--surface-primary)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <span className="font-semibold text-[var(--text-primary)] truncate">{ds.name}</span>
                    <button
                      type="button"
                      onClick={async (e) => {
                        e.stopPropagation();
                        const res = await backendFetch(`/api/v1/dataset/${encodeURIComponent(ds.name)}`, { method: 'DELETE' });
                        if (res.ok) {
                          setDatasets((prev) => prev.filter((x) => x.name !== ds.name));
                          if (isActive) setPreviewData(null);
                        }
                      }}
                      className="p-1 rounded text-[var(--text-secondary)] hover:text-rose-500 hover:bg-rose-500/10"
                      title={`Delete ${ds.name}`}
                    >
                      <Trash2 size={13} />
                    </button>
                  </div>
                  <div className="font-mono text-[11px] text-[var(--text-secondary)]">
                    {ds.rows} rows &bull; {ds.columns} cols &bull; {ds.problem_type || 'tabular'}
                  </div>
                </div>
              );
            })}
          </div>
        )}

        {previewData && (
          <div className="p-5 rounded-2xl border border-[var(--border-subtle)] bg-[var(--surface-primary)] space-y-4">
            <div className="flex flex-wrap items-center justify-between gap-3">
              <div>
                <h3 className="text-sm font-bold text-[var(--text-primary)]">
                  Preview: {previewData.name}
                </h3>
                <p className="text-[11px] font-mono text-[var(--text-secondary)]">
                  Showing first {previewData.preview?.length || 0} rows across {previewData.columns} columns
                </p>
              </div>
              <div className="flex items-center gap-2 text-xs">
                <label className="text-[var(--text-secondary)] font-mono">Target Column:</label>
                <select
                  value={previewData.target_column || ''}
                  onChange={async (e) => {
                    const nextTarget = e.target.value;
                    await backendFetch(`/api/v1/dataset/${encodeURIComponent(previewData.name)}/target`, {
                      method: 'PATCH',
                      headers: { 'Content-Type': 'application/json' },
                      body: JSON.stringify({ target_column: nextTarget || null }),
                    });
                    setPreviewData((prev: any) => ({ ...prev, target_column: nextTarget }));
                  }}
                  className="bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-lg px-2.5 py-1.5 text-xs font-mono"
                >
                  <option value="">Auto / Unsupervised</option>
                  {(previewData.column_names || []).map((col: string) => (
                    <option key={col} value={col}>
                      {col} ({previewData.dtypes?.[col] || 'unknown'})
                    </option>
                  ))}
                </select>
                <Button variant="primary" size="sm" onClick={() => router.push('/insights')}>
                  Inspect AutoML
                </Button>
              </div>
            </div>

            <div className="overflow-x-auto border border-[var(--border-subtle)] rounded-xl max-h-72">
              <table className="w-full text-left font-mono text-[11px] border-collapse">
                <thead className="bg-[var(--surface-secondary)] border-b border-[var(--border-subtle)]">
                  <tr>
                    {(previewData.column_names || []).slice(0, 12).map((col: string) => (
                      <th key={col} className="p-2 font-semibold whitespace-nowrap">
                        {col}
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {(previewData.preview || []).slice(0, 10).map((row: any, rIdx: number) => (
                    <tr key={rIdx} className="border-t border-[var(--border-subtle)]">
                      {(previewData.column_names || []).slice(0, 12).map((col: string) => (
                        <td key={col} className="p-2 whitespace-nowrap max-w-[160px] truncate">
                          {row[col] !== null && row[col] !== undefined ? String(row[col]) : ''}
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </div>
        )}
      </div>
    </div>
  );
}
