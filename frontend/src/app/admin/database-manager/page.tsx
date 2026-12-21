"use client";

import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { Database, Table as TableIcon, RefreshCcw, CheckCircle2, ShieldCheck, AlertTriangle } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { backendFetch } from '@/lib/backendClient';

interface TableRow {
  name: string;
  rows: number;
  engine: string;
  status: string;
}

export default function DatabaseManagerPage() {
  const [tables, setTables] = useState<TableRow[]>([]);
  const [diagnostics, setDiagnostics] = useState<any>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [overviewRes, diagRes] = await Promise.all([
        backendFetch('/api/v1/platform/admin/overview'),
        backendFetch('/api/v1/system/diagnostics'),
      ]);
      const diagJson = diagRes.ok ? await diagRes.json() : null;
      setDiagnostics(diagJson);
      const poolMode = diagJson?.database?.pool_mode || 'SQLite WAL';
      const healthy = diagJson?.database?.ok !== false ? 'Healthy' : 'Needs Check';

      if (overviewRes.ok) {
        const overviewJson = await overviewRes.json();
        const counts: Record<string, number> = overviewJson?.data?.table_counts || {};
        setTables(
          Object.entries(counts).map(([name, rows]) => ({
            name,
            rows: Number(rows) || 0,
            engine: poolMode,
            status: healthy,
          }))
        );
      } else {
        setError('Administrator privileges required or backend unreachable.');
      }
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Failed to inspect database metadata.');
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadData();
  }, [loadData]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            Database Inspector
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Live SQLite/PostgreSQL schema row counts, integrity checks, and storage telemetry.
          </p>
        </div>
        <Button variant="teal" onClick={loadData} disabled={loading} className="gap-2">
          <RefreshCcw size={14} className={loading ? 'animate-spin' : ''} />
          <span>Run Integrity &amp; Refresh</span>
        </Button>
      </div>

      {error && (
        <div className="p-3 rounded-xl bg-[var(--danger-soft)] border border-[var(--danger)]/20 text-xs text-[var(--danger)] flex items-center gap-2">
          <AlertTriangle size={14} />
          <span>{error}</span>
        </div>
      )}

      {diagnostics && (
        <div className="grid grid-cols-1 md:grid-cols-3 gap-4 text-xs">
          <div className="p-4 rounded-xl bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
            <div className="text-[var(--text-secondary)] text-[10px] mb-1">Database Mode</div>
            <div className="font-bold text-sm text-[var(--text-primary)]">{diagnostics.database?.pool_mode}</div>
            <div className="font-mono text-[11px] text-[var(--text-secondary)] mt-1 truncate">
              {diagnostics.database?.file_path}
            </div>
          </div>
          <div className="p-4 rounded-xl bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
            <div className="text-[var(--text-secondary)] text-[10px] mb-1">PRAGMA integrity_check</div>
            <div className="font-bold text-sm text-[var(--success)] flex items-center gap-1.5">
              <ShieldCheck size={16} />
              <span>{diagnostics.database?.integrity || 'ok'}</span>
            </div>
            <div className="font-mono text-[11px] text-[var(--text-secondary)] mt-1">
              Size: {((diagnostics.database?.size_bytes || 0) / 1024).toFixed(1)} KB
            </div>
          </div>
          <div className="p-4 rounded-xl bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
            <div className="text-[var(--text-secondary)] text-[10px] mb-1">Total Workspace Storage</div>
            <div className="font-bold text-sm text-[var(--text-primary)]">
              {((diagnostics.queues?.storage_used_bytes || 0) / (1024 * 1024)).toFixed(2)} MB
            </div>
            <div className="font-mono text-[11px] text-[var(--text-secondary)] mt-1 truncate">
              {diagnostics.backend?.data_dir}
            </div>
          </div>
        </div>
      )}

      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        className="bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-2xl overflow-hidden"
      >
        <div className="px-5 py-3 border-b border-[var(--border-subtle)] bg-[var(--surface-secondary)]/50 flex items-center justify-between">
          <div className="flex items-center gap-2 text-xs font-semibold text-[var(--text-primary)]">
            <Database size={14} />
            <span>Registered Relational Tables ({tables.length})</span>
          </div>
        </div>
        <div className="divide-y divide-[var(--border-subtle)]">
          {loading ? (
            <div className="p-6 text-xs text-[var(--text-secondary)]">Loading table row counts...</div>
          ) : tables.length === 0 ? (
            <div className="p-6 text-xs text-[var(--text-secondary)]">No tables returned.</div>
          ) : (
            tables.map((t) => (
              <div key={t.name} className="px-5 py-3 flex items-center justify-between text-xs hover:bg-[var(--surface-hover)]/40">
                <div className="flex items-center gap-3">
                  <TableIcon size={14} className="text-[var(--text-secondary)]" />
                  <span className="font-mono font-semibold text-[var(--text-primary)]">{t.name}</span>
                </div>
                <div className="flex items-center gap-6">
                  <span className="font-mono text-[var(--text-secondary)]">{t.rows} rows</span>
                  <span className="font-mono text-[11px] text-[var(--text-secondary)]">{t.engine}</span>
                  <span className="inline-flex items-center gap-1 text-[var(--success)] font-medium">
                    <CheckCircle2 size={13} /> {t.status}
                  </span>
                </div>
              </div>
            ))
          )}
        </div>
      </motion.div>
    </div>
  );
}
