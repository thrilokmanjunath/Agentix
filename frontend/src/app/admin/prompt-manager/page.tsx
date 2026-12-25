"use client";

import React, { useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import { FileText, ShieldCheck } from 'lucide-react';
import { backendFetch } from '@/lib/backendClient';

const SYSTEM_PERSONAS = [
  {
    name: 'Executive Analyst',
    scope: 'Chat, Reports, and Business Intelligence',
    description: 'Concise, grounded summaries backed strictly by ingested dataset and document citations.',
  },
  {
    name: 'Quantitative Data Scientist',
    scope: 'AutoML, Cross-Validation & SHAP Explanations',
    description: 'Technical focus on leakage-free CV splits, distribution drift, and feature attributions.',
  },
  {
    name: 'Document Compliance Auditor',
    scope: 'PaddleOCR Document Intelligence',
    description: 'Page-anchored extraction with OCR confidence thresholds and audit warnings.',
  },
];

export default function PromptManagerPage() {
  const [recentEvents, setRecentEvents] = useState<any[]>([]);

  useEffect(() => {
    backendFetch('/api/v1/platform/recent-activity')
      .then((res) => (res.ok ? res.json() : null))
      .then((json) => {
        const list = json?.data?.activities || json?.data || [];
        if (Array.isArray(list)) setRecentEvents(list.slice(0, 10));
      })
      .catch(() => {});
  }, []);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            System Prompt &amp; Persona Profiles
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Active prompt templates and grounded persona policies enforced at runtime.
          </p>
        </div>
      </div>

      <motion.div
        initial={{ opacity: 0, y: 10 }}
        animate={{ opacity: 1, y: 0 }}
        className="grid grid-cols-1 md:grid-cols-3 gap-4"
      >
        {SYSTEM_PERSONAS.map((p) => (
          <div
            key={p.name}
            className="p-5 rounded-2xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] space-y-2"
          >
            <div className="flex items-center justify-between">
              <FileText size={16} className="text-[var(--text-primary)]" />
              <span className="inline-flex items-center gap-1 text-[10px] font-mono text-emerald-600 dark:text-emerald-400">
                <ShieldCheck size={12} /> Active
              </span>
            </div>
            <div className="font-semibold text-sm text-[var(--text-primary)]">{p.name}</div>
            <div className="text-[11px] font-mono text-[var(--text-secondary)]">{p.scope}</div>
            <p className="text-xs text-[var(--text-secondary)] leading-relaxed">{p.description}</p>
          </div>
        ))}
      </motion.div>

      <div className="p-5 rounded-2xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] space-y-3">
        <div className="text-xs font-semibold text-[var(--text-primary)]">
          Recent Grounded Activity ({recentEvents.length})
        </div>
        {recentEvents.length === 0 ? (
          <div className="text-xs text-[var(--text-secondary)]">No recent runtime events logged yet.</div>
        ) : (
          <div className="space-y-2 text-xs">
            {recentEvents.map((ev, i) => (
              <div key={ev.id || i} className="flex justify-between border-b border-[var(--border-subtle)] pb-1.5 last:border-0">
                <span className="text-[var(--text-primary)]">{ev.title || ev.action}</span>
                <span className="font-mono text-[11px] text-[var(--text-secondary)]">{ev.timestamp || ev.created_at || ''}</span>
              </div>
            ))}
          </div>
        )}
      </div>
    </div>
  );
}
