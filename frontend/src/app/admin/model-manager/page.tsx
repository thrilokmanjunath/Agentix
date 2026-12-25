"use client";

import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { Box, CheckCircle2, RefreshCw } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { backendFetch } from '@/lib/backendClient';

export default function ModelManagerPage() {
  const [runs, setRuns] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);

  const loadRuns = useCallback(async () => {
    setLoading(true);
    try {
      const res = await backendFetch('/api/v1/platform/experiment-runs');
      if (res.ok) {
        const json = await res.json();
        const items = json?.data?.runs || json?.runs || json?.data || [];
        setRuns(Array.isArray(items) ? items : []);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadRuns();
  }, [loadRuns]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            AutoML Model Registry
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Trained tabular ML artifacts, cross-validation scores, and execution status persisted in SQLite.
          </p>
        </div>
        <Button variant="teal" size="sm" onClick={loadRuns} disabled={loading} className="gap-2">
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          <span>Refresh Models</span>
        </Button>
      </div>

      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        className="bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-2xl overflow-hidden"
      >
        {loading ? (
          <div className="p-6 text-xs text-[var(--text-secondary)]">Loading registered AutoML models...</div>
        ) : runs.length === 0 ? (
          <div className="p-8 text-center text-xs text-[var(--text-secondary)]">
            No AutoML training runs recorded yet. Upload a dataset in Data Dock and execute AutoML to populate model artifacts.
          </div>
        ) : (
          <div className="divide-y divide-[var(--border-subtle)]">
            {runs.map((r) => (
              <div key={r.run_id || r.id} className="p-4 flex items-center justify-between text-xs">
                <div className="flex items-center gap-3">
                  <Box size={16} className="text-[var(--text-secondary)]" />
                  <div>
                    <div className="font-semibold text-[var(--text-primary)]">
                      {r.best_model || 'Pipeline Run'} &bull; {r.dataset_name || r.dataset_id || r.run_id}
                    </div>
                    <div className="font-mono text-[11px] text-[var(--text-secondary)]">
                      Task: {r.task_type || 'tabular'} &bull; Status: {r.status}
                    </div>
                  </div>
                </div>
                <div className="flex items-center gap-3 font-mono">
                  {typeof r.accuracy === 'number' && (
                    <span className="text-emerald-600 dark:text-emerald-400 font-semibold flex items-center gap-1">
                      <CheckCircle2 size={13} /> {r.accuracy <= 1 ? `${(r.accuracy * 100).toFixed(1)}%` : r.accuracy.toFixed(3)}
                    </span>
                  )}
                </div>
              </div>
            ))}
          </div>
        )}
      </motion.div>
    </div>
  );
}
