"use client";

import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { Database, RefreshCw, Search } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { backendFetch } from '@/lib/backendClient';

export default function MemoryInspectorPage() {
  const [search, setSearch] = useState('');
  const [cacheMetrics, setCacheMetrics] = useState<any>(null);
  const [diagnostics, setDiagnostics] = useState<any>(null);
  const [loading, setLoading] = useState(true);

  const loadMemory = useCallback(async () => {
    setLoading(true);
    try {
      const [cacheRes, diagRes] = await Promise.all([
        backendFetch('/api/v1/platform/ai/cache/metrics'),
        backendFetch('/api/v1/system/diagnostics'),
      ]);
      if (cacheRes.ok) {
        const c = await cacheRes.json();
        setCacheMetrics(c?.data || c);
      }
      if (diagRes.ok) {
        setDiagnostics(await diagRes.json());
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadMemory();
  }, [loadMemory]);

  const entries = [
    {
      id: 'ram',
      name: 'Host Memory Utilization',
      detail: diagnostics?.hardware?.ram
        ? `${diagnostics.hardware.ram.used_gb} / ${diagnostics.hardware.ram.total_gb} GB (${diagnostics.hardware.ram.usage_percent}%)`
        : 'Scanning hardware...',
      type: 'Hardware',
    },
    {
      id: 'cache',
      name: 'Exact-Match Prompt Cache (SHA-256)',
      detail: cacheMetrics
        ? `${cacheMetrics.hits || 0} hits • ${cacheMetrics.misses || 0} misses • ${cacheMetrics.entries || 0} cached`
        : 'Loading cache stats...',
      type: 'Cache',
    },
    {
      id: 'queues',
      name: 'Active Queues',
      detail: diagnostics?.queues
        ? `${diagnostics.queues.active_ingestion_jobs || 0} doc jobs • ${diagnostics.queues.active_automl_jobs || 0} ML runs`
        : 'Loading queue telemetry...',
      type: 'Runtime',
    },
    {
      id: 'ocr',
      name: 'Document OCR Runtime',
      detail: diagnostics?.ocr?.detail || 'Checking PaddleOCR status...',
      type: 'OCR',
    },
  ].filter(
    (item) =>
      !search.trim() ||
      item.name.toLowerCase().includes(search.toLowerCase()) ||
      item.detail.toLowerCase().includes(search.toLowerCase())
  );

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            Runtime Cache &amp; Memory Inspector
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Live host RAM, prompt cache hit telemetry, and active background queues.
          </p>
        </div>
        <Button variant="teal" size="sm" onClick={loadMemory} disabled={loading} className="gap-2">
          <RefreshCw size={14} className={loading ? 'animate-spin' : ''} />
          <span>Refresh Telemetry</span>
        </Button>
      </div>

      <div className="relative max-w-sm">
        <Search size={14} className="absolute left-3 top-1/2 -translate-y-1/2 text-[var(--text-secondary)]" />
        <input
          value={search}
          onChange={(e) => setSearch(e.target.value)}
          placeholder="Filter runtime blocks..."
          className="w-full pl-9 pr-3 py-2 rounded-xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] text-xs"
        />
      </div>

      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        className="grid grid-cols-1 md:grid-cols-2 gap-4"
      >
        {entries.map((e) => (
          <div key={e.id} className="p-5 rounded-2xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] space-y-1.5">
            <div className="flex items-center justify-between text-xs">
              <span className="font-semibold text-[var(--text-primary)] flex items-center gap-2">
                <Database size={14} /> {e.name}
              </span>
              <span className="font-mono text-[10px] uppercase text-[var(--text-secondary)]">{e.type}</span>
            </div>
            <div className="font-mono text-xs text-[var(--text-secondary)]">{e.detail}</div>
          </div>
        ))}
      </motion.div>
    </div>
  );
}
