"use client";

import React, { useState, useEffect } from 'react';
import { motion } from 'framer-motion';
import {
  Brain,
  Cpu,
  ShieldAlert,
  Activity,
  PlayCircle,
  PauseCircle,
  ShieldCheck,
  Lock,
  KeyRound,
  FileCheck2,
} from 'lucide-react';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import { backendFetch } from '@/lib/backendClient';



const SECURITY_CONTROLS = [
  {
    name: 'Owner isolation',
    detail: 'Every dataset, document, run and conversation is checked against its owner.',
    status: 'On',
    icon: Lock,
  },
  {
    name: 'Sign-in and sessions',
    detail: 'bcrypt passwords, sessions revoked on logout, per-account sign-in throttle, optional 2FA.',
    status: 'On',
    icon: KeyRound,
  },
  {
    name: 'Limits and guardrails',
    detail: 'Request rate limits, prompt-injection and personal-data checks on the assistant, audit log of admin actions.',
    status: 'On',
    icon: ShieldCheck,
  },
  {
    name: 'Local inference',
    detail: 'The assistant uses Ollama on this computer. Cloud providers are used only after an admin adds a key and selects them.',
    status: 'On',
    icon: FileCheck2,
  },
];

export default function BrainConsolePage() {
  const [cpuPercent, setCpuPercent] = useState<number | null>(null);
  const [ramPercent, setRamPercent] = useState<number | null>(null);
  const [auditLogs, setAuditLogs] = useState<Array<{ id: string; action: string; detail?: string; created_at?: string }>>([]);

  useEffect(() => {
    backendFetch('/api/v1/platform/system-health')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (d?.data?.cpu?.usage_percent !== undefined) setCpuPercent(d.data.cpu.usage_percent);
        if (d?.data?.ram?.usage_percent !== undefined) setRamPercent(d.data.ram.usage_percent);
      })
      .catch(() => {});
    backendFetch('/api/v1/admin/audit-logs?limit=6')
      .then((r) => (r.ok ? r.json() : null))
      .then((d) => {
        if (Array.isArray(d?.logs)) setAuditLogs(d.logs);
      })
      .catch(() => {});
  }, []);


  return (
    <div className="space-y-6">
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-[var(--text-primary)]">
            Administration
          </h1>
          <p className="text-sm text-[var(--text-secondary)] mt-1">
            Security controls in force, system load and recent account events.
          </p>
        </div>
      </div>

      {/* 8-Layer Security & Governance Matrix */}
      <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-4 gap-4">
        {SECURITY_CONTROLS.map((ctrl, idx) => {
          const Icon = ctrl.icon;
          return (
            <motion.div
              key={ctrl.name}
              initial={{ opacity: 0, y: 10 }}
              animate={{ opacity: 1, y: 0 }}
              transition={{ delay: idx * 0.05 }}
              className="teal-glass-card rounded-2xl p-4 flex flex-col justify-between gap-3"
            >
              <div className="flex items-center justify-between">
                <div className="p-2 rounded-xl bg-[var(--accent-soft-alpha)] border border-[var(--accent-primary)]/20 text-[var(--accent-primary)]">
                  <Icon className="w-4 h-4" />
                </div>
                <Badge variant="success" size="sm">
                  {ctrl.status}
                </Badge>
              </div>
              <div>
                <h3 className="text-sm font-semibold text-[var(--text-primary)]">{ctrl.name}</h3>
                <p className="text-xs text-[var(--text-secondary)] mt-1 leading-relaxed">
                  {ctrl.detail}
                </p>
              </div>
            </motion.div>
          );
        })}
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-2 gap-6">
        {/* Global Control & Alerts */}
        <div className="space-y-6">
          <Card variant="teal">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <Activity className="w-5 h-5 text-[var(--accent-primary)]" />
                Global Metrics
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-4">
              <div>
                <div className="flex justify-between text-sm mb-1.5 text-[var(--text-secondary)]">
                  <span>Host CPU Load</span>
                  <span className="font-mono font-semibold text-[var(--text-primary)]">{cpuPercent !== null ? `${cpuPercent}%` : 'n/a'}</span>
                </div>
                <div className="w-full bg-[var(--surface-secondary)] rounded-full h-2 overflow-hidden">
                  <div
                    className="bg-[var(--accent-primary)] h-2 rounded-full transition-all duration-500"
                    style={{ width: `${Math.min(100, Math.max(0, cpuPercent ?? 0))}%` }}
                  />
                </div>
              </div>
              <div>
                <div className="flex justify-between text-sm mb-1.5 text-[var(--text-secondary)]">
                  <span>Unified Memory (RAM)</span>
                  <span className="font-mono font-semibold text-[var(--text-primary)]">{ramPercent !== null ? `${ramPercent}%` : 'n/a'}</span>
                </div>
                <div className="w-full bg-[var(--surface-secondary)] rounded-full h-2 overflow-hidden">
                  <div
                    className="bg-[var(--success)] h-2 rounded-full transition-all duration-500"
                    style={{ width: `${Math.min(100, Math.max(0, ramPercent ?? 0))}%` }}
                  />
                </div>
              </div>
            </CardContent>
          </Card>

          <Card variant="default">
            <CardHeader>
              <CardTitle className="flex items-center gap-2">
                <ShieldAlert className="w-5 h-5 text-[var(--warning)]" />
                Account events
              </CardTitle>
            </CardHeader>
            <CardContent className="space-y-3.5">
              {auditLogs.length === 0 ? (
                <p className="text-xs text-[var(--text-secondary)]">
                  No recent governance or entitlement events recorded in audit log.
                </p>
              ) : (
                auditLogs.slice(0, 4).map((ev) => (
                  <div key={ev.id} className="flex gap-3 text-sm">
                    <div className="w-2 h-2 rounded-full bg-[var(--success)] mt-1.5 shrink-0" />
                    <div>
                      <p className="font-medium text-[var(--text-primary)]">{ev.action}</p>
                      <p className="text-xs text-[var(--text-secondary)]">
                        {ev.detail || ev.created_at || 'Recorded event'}
                      </p>
                    </div>
                  </div>
                ))
              )}
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}
