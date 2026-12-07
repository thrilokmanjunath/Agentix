"use client";

import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { Network, RefreshCw, GitBranch } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { Badge } from '@/components/ui/Badge';
import { backendFetch } from '@/lib/backendClient';

export default function WorkflowManagerPage() {
  const [runs, setRuns] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);

  const loadWorkflows = useCallback(async () => {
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
    loadWorkflows();
  }, [loadWorkflows]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            Workflow Execution Manager
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Real multi-agent DAG executions persisted across datasets and AutoML jobs.
          </p>
        </div>
        <Button variant="teal" size="sm" onClick={loadWorkflows} disabled={loading} className="gap-2">
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          <span>Refresh Runs</span>
        </Button>
      </div>

      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        className="bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-2xl overflow-hidden"
      >
        {loading ? (
          <div className="p-6 text-xs text-[var(--text-secondary)]">Loading workflow history...</div>
        ) : runs.length === 0 ? (
          <div className="p-8 text-center text-xs text-[var(--text-secondary)]">
            No workflow runs executed yet.
          </div>
        ) : (
          <div className="divide-y divide-[var(--border-subtle)]">
            {runs.map((w) => (
              <div key={w.run_id || w.id} className="p-4 flex items-center justify-between text-xs">
                <div className="flex items-center gap-3">
                  <Network size={15} className="text-[var(--text-secondary)]" />
                  <div>
                    <div className="font-semibold text-[var(--text-primary)]">
                      {w.dataset_name || w.run_id || w.id}
                    </div>
                    <div className="font-mono text-[11px] text-[var(--text-secondary)] flex items-center gap-2">
                      <GitBranch size={11} />
                      <span>{w.created_at || w.timestamp || 'Recorded run'}</span>
                    </div>
                  </div>
                </div>
                <Badge variant={w.status === 'completed' ? 'teal' : 'neutral'}>{w.status}</Badge>
              </div>
            ))}
          </div>
        )}
      </motion.div>
    </div>
  );
}
