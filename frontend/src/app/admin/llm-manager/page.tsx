"use client";

import React, { useCallback, useEffect, useState } from 'react';
import { motion } from 'framer-motion';
import Link from 'next/link';
import { Bot, Key, Settings, RefreshCw, ShieldCheck } from 'lucide-react';
import { Button } from '@/components/ui/Button';
import { backendFetch } from '@/lib/backendClient';

interface ProviderCard {
  id: string;
  name: string;
  activeModel: string;
  status: string;
  detail: string;
  keyBackend: string;
}

export default function LLMManagerPage() {
  const [providers, setProviders] = useState<ProviderCard[]>([]);
  const [loading, setLoading] = useState(true);

  const loadProviders = useCallback(async () => {
    setLoading(true);
    try {
      const res = await backendFetch('/api/v1/platform/ai/status');
      if (res.ok) {
        const json = await res.json();
        const data = json?.data || {};
        const localModels: any[] = data.local_models || [];
        const configuredKeys: Record<string, any> = data.config?.key_status || {};
        const cards: ProviderCard[] = [
          {
            id: 'ollama',
            name: 'Local Ollama',
            activeModel: localModels[0]?.name || data.active_model || 'None installed',
            status: data.has_local_llm ? 'Online' : 'Offline',
            detail: `${localModels.length} local models available`,
            keyBackend: 'Local Loopback',
          },
          {
            id: 'openai',
            name: 'OpenAI',
            activeModel: data.config?.openai_model || 'gpt-4o-mini',
            status: configuredKeys?.openai?.configured ? 'Key Ready' : 'Not Configured',
            detail: configuredKeys?.openai?.masked || 'No API key stored',
            keyBackend: data.config?.key_storage_backend || 'OS Keychain',
          },
          {
            id: 'anthropic',
            name: 'Anthropic Claude',
            activeModel: data.config?.anthropic_model || 'claude-3-5-sonnet-20241022',
            status: configuredKeys?.anthropic?.configured ? 'Key Ready' : 'Not Configured',
            detail: configuredKeys?.anthropic?.masked || 'No API key stored',
            keyBackend: data.config?.key_storage_backend || 'OS Keychain',
          },
          {
            id: 'gemini',
            name: 'Google Gemini',
            activeModel: data.config?.gemini_model || 'gemini-2.5-flash',
            status: configuredKeys?.gemini?.configured ? 'Key Ready' : 'Not Configured',
            detail: configuredKeys?.gemini?.masked || 'No API key stored',
            keyBackend: data.config?.key_storage_backend || 'OS Keychain',
          },
        ];
        setProviders(cards);
      }
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => {
    loadProviders();
  }, [loadProviders]);

  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            LLM Orchestrator &amp; Key Vault
          </h1>
          <p className="text-[var(--text-secondary)] text-sm mt-1">
            Live local Ollama daemon and OS Keychain credential status across configured inference providers.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={loadProviders} disabled={loading}>
            <RefreshCw size={14} className={loading ? 'animate-spin mr-1.5' : 'mr-1.5'} />
            Refresh
          </Button>
          <Link href="/settings">
            <Button variant="teal" size="sm">
              <Settings size={14} className="mr-1.5" /> Configure Keys &amp; Models
            </Button>
          </Link>
        </div>
      </div>

      <div className="grid grid-cols-1 md:grid-cols-2 gap-4">
        {providers.map((p, idx) => (
          <motion.div
            key={p.id}
            initial={{ opacity: 0, y: 12 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ delay: idx * 0.05 }}
            className="p-5 rounded-2xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] space-y-3"
          >
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <span className="w-8 h-8 rounded-lg bg-[var(--surface-secondary)] border border-[var(--border-subtle)] flex items-center justify-center">
                  <Bot size={16} />
                </span>
                <div>
                  <div className="font-semibold text-sm text-[var(--text-primary)]">{p.name}</div>
                  <div className="font-mono text-[11px] text-[var(--text-secondary)]">{p.activeModel}</div>
                </div>
              </div>
              <span
                className={`text-[11px] font-mono px-2 py-0.5 rounded-full border ${
                  p.status === 'Online' || p.status === 'Key Ready'
                    ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20'
                    : 'bg-[var(--surface-secondary)] text-[var(--text-secondary)] border-[var(--border-subtle)]'
                }`}
              >
                {p.status}
              </span>
            </div>
            <div className="flex items-center justify-between text-xs pt-2 border-t border-[var(--border-subtle)] text-[var(--text-secondary)]">
              <span className="flex items-center gap-1.5 font-mono">
                <Key size={12} /> {p.detail}
              </span>
              <span className="flex items-center gap-1 text-[11px]">
                <ShieldCheck size={12} /> {p.keyBackend}
              </span>
            </div>
          </motion.div>
        ))}
      </div>
    </div>
  );
}
