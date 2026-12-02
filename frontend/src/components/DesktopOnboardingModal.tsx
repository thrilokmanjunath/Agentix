'use client';

import React, { useEffect, useState } from 'react';
import {
  CheckCircle2,
  Cpu,
  Globe,
  Loader2,
  Palette,
  ShieldCheck,
  UserCheck,
  ArrowRight,
} from 'lucide-react';
import { AgentixLogo } from '@/components/AgentixLogo';
import { backendFetch } from '@/lib/backendClient';
import { ensureDesktopReady, isDesktopApp } from '@/lib/desktop';
import { setStoredDesktopSession } from '@/lib/desktopNextAuthShim';
import { THEME_OPTIONS, type ThemeId } from '@/lib/themes';
import { useTheme } from 'next-themes';

interface DesktopOnboardingModalProps {
  onComplete: () => void;
}

export function DesktopOnboardingModal({ onComplete }: DesktopOnboardingModalProps) {
  const { setTheme } = useTheme();
  const [fullName, setFullName] = useState('Local Operator');
  const [email, setEmail] = useState('operator@agentix.local');
  const [password, setPassword] = useState('');
  const [inferenceMode, setInferenceMode] = useState<'local' | 'auto'>('local');
  const [ollamaBaseUrl, setOllamaBaseUrl] = useState('http://127.0.0.1:11434');
  const [selectedTheme, setSelectedTheme] = useState<ThemeId>('alabaster');
  const [ollamaOnline, setOllamaOnline] = useState<boolean | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (!isDesktopApp()) return;
    let mounted = true;
    (async () => {
      await ensureDesktopReady();
      try {
        const res = await backendFetch('/api/v1/platform/ai/status');
        if (res.ok && mounted) {
          const json = await res.json();
          const data = json?.data || json;
          setOllamaOnline(Boolean(data?.has_local_llm || data?.ollama_connection?.ok));
        }
      } catch {
        if (mounted) setOllamaOnline(false);
      }
    })();
    return () => {
      mounted = false;
    };
  }, []);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    if (password.length < 8) {
      setError('Choose a password of at least 8 characters. It protects the owner account of this workspace.');
      return;
    }

    setSubmitting(true);
    try {
      const res = await backendFetch('/api/v1/auth/desktop/onboarding', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          full_name: fullName.trim() || 'Local Operator',
          email: email.trim().toLowerCase() || 'operator@agentix.local',
          password,
          use_local_operator: true,
          ai_provider: inferenceMode === 'local' ? 'ollama' : 'gemini',
          ollama_base_url: ollamaBaseUrl.trim() || 'http://127.0.0.1:11434',
          inference_mode: inferenceMode,
          theme: selectedTheme,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setError(data?.detail || 'Could not initialize desktop workspace.');
        return;
      }
      if (data?.access_token && data?.user) {
        setStoredDesktopSession(data.access_token, {
          id: data.user.id,
          email: data.user.email,
          name: data.user.full_name || fullName.trim() || 'Local Operator',
          role: (data.user.role || 'owner').toUpperCase(),
        });
      }
      setTheme(selectedTheme);
      onComplete();
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Unable to reach local Agentix runtime.');
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-md flex items-center justify-center p-4 overflow-y-auto">
      <div className="w-full max-w-2xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-2xl shadow-2xl overflow-hidden my-8">
        <div className="px-6 py-5 border-b border-[var(--border-subtle)] flex items-center justify-between bg-[var(--surface-secondary)]/50">
          <div className="flex items-center gap-3">
            <div className="w-10 h-10 rounded-xl bg-zinc-950 text-white border border-zinc-800 flex items-center justify-center shadow-sm">
              <AgentixLogo size={22} variant="white" />
            </div>
            <div>
              <h2 className="text-base font-bold text-[var(--text-primary)] tracking-tight">
                Welcome to Agentix Desktop
              </h2>
              <p className="text-xs text-[var(--text-secondary)]">
                Initialize your local-first AI workspace, identity, and runtime preferences.
              </p>
            </div>
          </div>
          <span className="inline-flex items-center gap-1.5 text-[11px] font-mono px-2.5 py-1 rounded-full bg-[var(--surface-primary)] border border-[var(--border-subtle)] text-[var(--text-secondary)]">
            <ShieldCheck size={12} className="text-emerald-500" />
            SQLite + OS Keychain
          </span>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-5">
          {error && (
            <div className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-red-600 dark:text-red-400 text-xs">
              {error}
            </div>
          )}

          {/* Operator Identity */}
          <div className="space-y-3">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
              <UserCheck size={14} />
              <span>Workspace Operator Profile</span>
            </div>
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <div>
                <label className="block text-xs font-medium text-[var(--text-primary)] mb-1">
                  Display Name
                </label>
                <input
                  type="text"
                  value={fullName}
                  onChange={(e) => setFullName(e.target.value)}
                  placeholder="Local Operator"
                  className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                />
              </div>
              <div>
                <label className="block text-xs font-medium text-[var(--text-primary)] mb-1">
                  Local Account Identifier
                </label>
                <input
                  type="email"
                  value={email}
                  onChange={(e) => setEmail(e.target.value)}
                  placeholder="operator@agentix.local"
                  className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                />
              </div>
            </div>
            <div>
              <label className="block text-xs font-medium text-[var(--text-primary)] mb-1">
                Owner password (required, min. 8 characters)
              </label>
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder="Min. 8 characters"
                autoComplete="new-password"
                required
                minLength={8}
                className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
              />
            </div>
          </div>

          {/* Inference Mode */}
          <div className="space-y-3">
            <div className="flex items-center justify-between">
              <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
                <Cpu size={14} />
                <span>Intelligence Engine</span>
              </div>
              {ollamaOnline !== null && (
                <span className={`text-[11px] font-mono flex items-center gap-1.5 ${ollamaOnline ? 'text-emerald-600 dark:text-emerald-400' : 'text-[var(--text-secondary)]'}`}>
                  <span className={`w-1.5 h-1.5 rounded-full ${ollamaOnline ? 'bg-emerald-500' : 'bg-zinc-400'}`} />
                  {ollamaOnline ? 'Ollama Detected Locally' : 'Ollama Offline (can configure later)'}
                </span>
              )}
            </div>

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <button
                type="button"
                onClick={() => setInferenceMode('local')}
                className={`p-3.5 rounded-xl border text-left transition-all ${
                  inferenceMode === 'local'
                    ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)]'
                    : 'border-[var(--border-subtle)] bg-[var(--surface-secondary)]/50 hover:bg-[var(--surface-secondary)]'
                }`}
              >
                <div className="flex items-center justify-between mb-1">
                  <span className="text-xs font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
                    <Cpu size={14} />
                    Local Only (Air-Gapped)
                  </span>
                  {inferenceMode === 'local' && <CheckCircle2 size={14} className="text-[var(--accent-primary)]" />}
                </div>
                <p className="text-[11px] text-[var(--text-secondary)]">
                  Runs via local Ollama & local PaddleOCR with zero external cloud calls.
                </p>
              </button>

              <button
                type="button"
                onClick={() => setInferenceMode('auto')}
                className={`p-3.5 rounded-xl border text-left transition-all ${
                  inferenceMode === 'auto'
                    ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)]'
                    : 'border-[var(--border-subtle)] bg-[var(--surface-secondary)]/50 hover:bg-[var(--surface-secondary)]'
                }`}
              >
                <div className="flex items-center justify-between mb-1">
                  <span className="text-xs font-semibold text-[var(--text-primary)] flex items-center gap-1.5">
                    <Globe size={14} />
                    Hybrid (Local + Cloud Keys)
                  </span>
                  {inferenceMode === 'auto' && <CheckCircle2 size={14} className="text-[var(--accent-primary)]" />}
                </div>
                <p className="text-[11px] text-[var(--text-secondary)]">
                  Prefer local models, with optional OpenAI, Anthropic, or Gemini stored in OS Keychain.
                </p>
              </button>
            </div>

            <div>
              <label className="block text-xs font-medium text-[var(--text-primary)] mb-1">
                Ollama Endpoint URL
              </label>
              <input
                type="url"
                value={ollamaBaseUrl}
                onChange={(e) => setOllamaBaseUrl(e.target.value)}
                className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] font-mono text-xs text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
              />
            </div>
          </div>

          {/* Theme */}
          <div className="space-y-2">
            <div className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
              <Palette size={14} />
              <span>Workspace Surface</span>
            </div>
            <div className="grid grid-cols-3 sm:grid-cols-6 gap-2">
              {THEME_OPTIONS.slice(0, 6).map((t) => (
                <button
                  key={t.id}
                  type="button"
                  onClick={() => {
                    setSelectedTheme(t.id);
                    setTheme(t.id);
                  }}
                  className={`p-2 rounded-xl border text-center transition-all ${
                    selectedTheme === t.id
                      ? 'border-[var(--accent-primary)] ring-1 ring-[var(--accent-primary)]'
                      : 'border-[var(--border-subtle)] hover:border-[var(--border-strong)]'
                  }`}
                >
                  <span
                    className="block w-full h-5 rounded-md border border-black/10 mb-1.5"
                    style={{ backgroundColor: t.preview.background }}
                  />
                  <span className="block text-[10px] font-medium text-[var(--text-primary)] truncate">
                    {t.name}
                  </span>
                </button>
              ))}
            </div>
          </div>

          <div className="pt-2 flex items-center justify-between gap-4 border-t border-[var(--border-subtle)]">
            <span className="text-[11px] text-[var(--text-secondary)]">
              You can manage API keys, Ollama models, and backups anytime in Settings.
            </span>
            <button
              type="submit"
              disabled={submitting}
              className="inline-flex items-center gap-2 px-5 py-2.5 rounded-xl bg-[var(--accent-primary)] text-[var(--accent-foreground)] text-xs font-semibold hover:opacity-90 disabled:opacity-50 transition-opacity shrink-0"
            >
              {submitting ? (
                <>
                  <Loader2 size={14} className="animate-spin" />
                  <span>Initializing...</span>
                </>
              ) : (
                <>
                  <span>Launch Workspace</span>
                  <ArrowRight size={14} />
                </>
              )}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
