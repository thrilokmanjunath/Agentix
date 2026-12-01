'use client';

import React, { useEffect, useState } from 'react';
import {
  AlertTriangle,
  FileTerminal,
  RefreshCw,
  X,
  FolderOpen,
  CheckCircle2,
} from 'lucide-react';
import {
  getDesktopInfo,
  getDesktopSidecarLogs,
  isDesktopApp,
  openDesktopDataFolder,
  restartDesktopBackend,
  type DesktopInfo,
} from '@/lib/desktop';

export function DesktopRecoveryBanner() {
  const [desktopInfo, setDesktopInfo] = useState<DesktopInfo | null>(null);
  const [status, setStatus] = useState<string>('running');
  const [lastError, setLastError] = useState<string | null>(null);
  const [isRestarting, setIsRestarting] = useState(false);
  const [logsOpen, setLogsOpen] = useState(false);
  const [logs, setLogs] = useState<string[]>([]);
  const [loadingLogs, setLoadingLogs] = useState(false);
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    if (!isDesktopApp()) return;
    let active = true;
    const unlisteners: Array<() => void> = [];

    const sync = async () => {
      const info = await getDesktopInfo();
      if (!active || !info) return;
      setDesktopInfo(info);
      setStatus(info.status || (info.is_ready ? 'running' : 'starting'));
      setLastError(info.last_error || null);
    };

    sync();

    (async () => {
      try {
        const { listen } = await import('@tauri-apps/api/event');
        unlisteners.push(
          await listen<string>('backend-status', (event) => {
            if (!active) return;
            const next = String(event.payload || '');
            setStatus(next);
            if (next === 'running') {
              setDismissed(false);
              setLastError(null);
            }
          })
        );
        unlisteners.push(
          await listen<string>('backend-crashed', (event) => {
            if (!active) return;
            setStatus('restarting');
            setDismissed(false);
            setLastError(`Runtime exited unexpectedly (${String(event.payload || 'unknown')})`);
          })
        );
        unlisteners.push(
          await listen<number>('backend-ready', () => {
            if (!active) return;
            sync();
          })
        );
      } catch {
        // Ignore outside Tauri WebView
      }
    })();

    return () => {
      active = false;
      for (const unlisten of unlisteners) {
        try {
          unlisten();
        } catch {
          // ignore
        }
      }
    };
  }, []);

  const handleRestart = async () => {
    setIsRestarting(true);
    try {
      const info = await restartDesktopBackend();
      if (info) {
        setDesktopInfo(info);
        setStatus(info.status);
        setLastError(info.last_error || null);
      }
    } finally {
      setIsRestarting(false);
    }
  };

  const handleOpenLogs = async () => {
    setLogsOpen(true);
    setLoadingLogs(true);
    try {
      const lines = await getDesktopSidecarLogs();
      setLogs(lines);
    } finally {
      setLoadingLogs(false);
    }
  };

  if (!isDesktopApp()) return null;

  const isDegraded = !dismissed && (status === 'error' || status === 'restarting' || Boolean(lastError));

  return (
    <>
      {isDegraded && (
        <div
          role="alert"
          className={`w-full px-4 py-2.5 border-b flex flex-wrap items-center justify-between gap-3 text-xs ${
            status === 'error'
              ? 'bg-red-500/10 border-red-500/30 text-red-700 dark:text-red-300'
              : 'bg-amber-500/10 border-amber-500/30 text-amber-800 dark:text-amber-300'
          }`}
        >
          <div className="flex items-center gap-2.5 min-w-0">
            <AlertTriangle size={15} className="shrink-0" />
            <div className="min-w-0">
              <span className="font-semibold">
                {status === 'restarting'
                  ? 'Agentix runtime sidecar is restarting automatically...'
                  : 'Agentix local intelligence engine encountered an error.'}
              </span>
              {lastError && (
                <span className="ml-2 font-mono opacity-80 truncate">{lastError}</span>
              )}
            </div>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleOpenLogs}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--surface-primary)] border border-[var(--border-subtle)] text-[var(--text-primary)] hover:bg-[var(--surface-hover)] transition-colors"
            >
              <FileTerminal size={13} />
              <span>View Logs</span>
            </button>
            <button
              type="button"
              onClick={handleRestart}
              disabled={isRestarting}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg bg-[var(--accent-primary)] text-[var(--accent-foreground)] font-medium hover:opacity-90 disabled:opacity-50 transition-opacity"
            >
              <RefreshCw size={13} className={isRestarting ? 'animate-spin' : ''} />
              <span>{isRestarting ? 'Restarting...' : 'Restart Engine'}</span>
            </button>
            {status !== 'error' && (
              <button
                type="button"
                onClick={() => setDismissed(true)}
                aria-label="Dismiss notification"
                className="p-1 rounded hover:bg-black/10 dark:hover:bg-white/10"
              >
                <X size={14} />
              </button>
            )}
          </div>
        </div>
      )}

      {logsOpen && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-3xl bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-2xl shadow-2xl overflow-hidden flex flex-col max-h-[80vh]">
            <div className="px-5 py-4 border-b border-[var(--border-subtle)] flex items-center justify-between">
              <div className="flex items-center gap-2.5">
                <FileTerminal size={16} className="text-[var(--text-primary)]" />
                <div>
                  <h3 className="text-sm font-semibold text-[var(--text-primary)]">
                    Agentix Desktop Sidecar Diagnostics
                  </h3>
                  <p className="text-[11px] font-mono text-[var(--text-secondary)]">
                    Port: {desktopInfo?.port || 'n/a'} • PID: {desktopInfo?.pid || 'n/a'} • Restarts: {desktopInfo?.restart_count || 0}
                  </p>
                </div>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={() => openDesktopDataFolder()}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] text-xs text-[var(--text-primary)] hover:bg-[var(--surface-hover)]"
                >
                  <FolderOpen size={13} />
                  <span>Open Data Folder</span>
                </button>
                <button
                  type="button"
                  onClick={handleOpenLogs}
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-[var(--border-subtle)] text-xs text-[var(--text-primary)] hover:bg-[var(--surface-hover)]"
                >
                  <RefreshCw size={13} className={loadingLogs ? 'animate-spin' : ''} />
                  <span>Refresh</span>
                </button>
                <button
                  type="button"
                  onClick={() => setLogsOpen(false)}
                  className="p-1.5 rounded-lg text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-hover)]"
                >
                  <X size={16} />
                </button>
              </div>
            </div>
            <div className="flex-1 overflow-y-auto p-4 bg-zinc-950 text-zinc-200 font-mono text-[11px] leading-relaxed space-y-1">
              {loadingLogs ? (
                <div className="text-zinc-400">Loading sidecar logs...</div>
              ) : logs.length === 0 ? (
                <div className="flex items-center gap-2 text-emerald-400">
                  <CheckCircle2 size={14} />
                  <span>No sidecar stderr/stdout anomalies recorded yet.</span>
                </div>
              ) : (
                logs.map((line, idx) => (
                  <div key={idx} className="whitespace-pre-wrap break-all border-b border-zinc-900 pb-0.5">
                    {line}
                  </div>
                ))
              )}
            </div>
          </div>
        </div>
      )}
    </>
  );
}
