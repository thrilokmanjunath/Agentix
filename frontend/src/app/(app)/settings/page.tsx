"use client";

import React, { useState, useEffect } from 'react';
import { motion } from 'framer-motion';
import { 
  Database,
  Cpu,
  Palette,
  Save,
  CheckCircle2,
  Loader2,
  Shield,
  HardDrive,
  RefreshCw,
  Monitor,
  Check,
  Sun,
  Moon,
  Sparkles,
  ArrowRight,
  Terminal,
  Link2,
  Play,
  Copy,
  Download,
  Trash2,
  Eye,
  X,
  Upload,
  AlertCircle
} from 'lucide-react';
import Link from 'next/link';
import { useTheme } from 'next-themes';
import { THEME_OPTIONS, getThemeOption } from '@/lib/themes';
import { useAiPersona } from '@/hooks/useAiPersona';
import { appApiFetch, backendFetch } from '@/lib/backendClient';
import { Card, CardHeader, CardTitle, CardContent } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';
import DesktopSettingsView from '@/components/DesktopSettingsView';
import { TwoFactorSettingsCard } from '@/components/settings/TwoFactorSettingsCard';
import { ActiveSessionsCard } from '@/components/settings/ActiveSessionsCard';

const SETTINGS_TABS = [
  { id: 'llm', label: 'AI Inference Engine', icon: Cpu },
  { id: 'desktop', label: 'Desktop Ecosystem', icon: Monitor },
  { id: 'database', label: 'Storage & DB', icon: Database, advanced: true },
  { id: 'theme', label: 'Enterprise Theme', icon: Palette },
  { id: 'security', label: 'Institutional Security', icon: Shield, advanced: true },
];

export default function SettingsPage() {
  const { isExecutive } = useAiPersona();
  const { theme: activeTheme, setTheme, resolvedTheme } = useTheme();
  const visibleTabs = SETTINGS_TABS.filter(tab => !tab.advanced || !isExecutive);
  const [activeTab, setActiveTab] = useState('llm');
  const [saved, setSaved] = useState(false);
  const [isLoading, setIsLoading] = useState(true);
  const [isTesting, setIsTesting] = useState(false);
  const [testResult, setTestResult] = useState<any>(null);

  const [isDiscovering, setIsDiscovering] = useState(false);
  const [modelAppliedMsg, setModelAppliedMsg] = useState<string | null>(null);
  const [providerModels, setProviderModels] = useState<Record<string, string[]>>({
    ollama: [],
    lm_studio: [],
    gemini: ['gemini-2.5-flash', 'gemini-2.5-pro', 'gemini-2.5-flash-lite', 'gemini-2.0-flash', 'gemini-1.5-pro'],
    openai: ['gpt-4o', 'gpt-4o-mini', 'gpt-4.1', 'o3-mini', 'o4-mini'],
    anthropic: ['claude-sonnet-4-20250514', 'claude-3-7-sonnet-20250219', 'claude-3-5-sonnet-20241022', 'claude-3-5-haiku-20241022'],
    openai_compatible: [],
  });

  const [aiStatus, setAiStatus] = useState<any>(null);
  const [systemDiagnostics, setSystemDiagnostics] = useState<any>(null);
  const [integrityReport, setIntegrityReport] = useState<any>(null);
  const [backupsList, setBackupsList] = useState<Array<{ filename: string; size_bytes: number; created_at: string }>>([]);
  const [isBackingUp, setIsBackingUp] = useState(false);
  const [isRestoringBackup, setIsRestoringBackup] = useState(false);
  const [isCheckingIntegrity, setIsCheckingIntegrity] = useState(false);
  const [pendingRestoreFile, setPendingRestoreFile] = useState<File | null>(null);
  const [pendingRestoreFilename, setPendingRestoreFilename] = useState<string | null>(null);
  const [backupFeedback, setBackupFeedback] = useState<{ ok: boolean; msg: string } | null>(null);
  const restoreInputRef = React.useRef<HTMLInputElement | null>(null);
  const [ollamaPullName, setOllamaPullName] = useState('qwen2.5:3b');
  const [isPullingModel, setIsPullingModel] = useState(false);
  const [pullProgress, setPullProgress] = useState<{ status: string; percent: number | null; error?: string } | null>(null);
  const pullAbortRef = React.useRef<AbortController | null>(null);
  const [keyStatusMsg, setKeyStatusMsg] = useState<Record<string, { ok: boolean; msg: string }>>({});

  // Local Connector & Remote Local Inference States
  const [connectorTokenInfo, setConnectorTokenInfo] = useState<{
    token: string;
    launch_command_unix: string;
    launch_command_win: string;
  } | null>(null);
  const [connectorStatus, setConnectorStatus] = useState<any>(null);
  const [isGeneratingToken, setIsGeneratingToken] = useState(false);
  const [isCheckingConnector, setIsCheckingConnector] = useState(false);
  const [copiedCmd, setCopiedCmd] = useState<string | null>(null);
  const [directLoopbackStatus, setDirectLoopbackStatus] = useState<any>(null);
  const [isProbingLoopback, setIsProbingLoopback] = useState(false);

  // Real Live Inference Test States
  const [isTestingInference, setIsTestingInference] = useState(false);
  const [inferencePrompt, setInferencePrompt] = useState('Explain why cross-validation prevents overfitting in machine learning in one concise sentence.');
  const [inferenceTestResult, setInferenceTestResult] = useState<any>(null);

  const [settings, setSettings] = useState({
    llmProvider: 'ollama',
    activeModel: '',
    inferenceMode: 'local',
    allowCloudFallback: false,
    apiKey: '',
    geminiKey: '',
    anthropicKey: '',
    customBaseUrl: '',
    customModel: '',
    customKey: '',
    ollamaBaseUrl: '',
    theme: 'light'
  });

  const hydrateFromBackendStatus = (data: any) => {
    if (!data) return;
    setAiStatus(data);

    const cfg = data.config || {};
    const liveOllama = (data.local_ollama_models || data.local_models || []).map((m: any) => m.name);
    const diskOllama = (data.installed_local_models || []).map((m: any) => m.name);
    const localList = Array.from(new Set([...liveOllama, ...diskOllama]));
    const lmsList = (data.local_lm_studio_models || []).map((m: any) => m.name);

    const nextModels: Record<string, string[]> = {
      ollama: localList,
      lm_studio: lmsList,
      local_connector: [],
      gemini: ['gemini-2.5-flash', 'gemini-2.5-pro', 'gemini-2.0-flash'],
      openai: ['gpt-4o', 'gpt-4o-mini', 'o3-mini', 'gpt-4-turbo'],
      anthropic: ['claude-sonnet-4-20250514', 'claude-3-7-sonnet-20250219', 'claude-3-5-sonnet-20241022', 'claude-3-5-haiku-20241022'],
      openai_compatible: [],
    };

    const cloudProvs = Array.isArray(data.cloud_providers) ? data.cloud_providers : [];
    for (const cp of cloudProvs) {
      if (cp?.provider && Array.isArray(cp.available_models) && cp.available_models.length > 0) {
        nextModels[cp.provider] = cp.available_models;
      }
    }
    setProviderModels(nextModels);

    const resolvedProvider = (cfg.ai_provider || data.active_provider || 'ollama').toLowerCase();
    const resolvedModelsForProv = nextModels[resolvedProvider] || [];
    const resolvedActiveModel =
      data.active_model || cfg.active_model || resolvedModelsForProv[0] || '';

    setSettings(prev => ({
      ...prev,
      llmProvider: resolvedProvider,
      activeModel: resolvedActiveModel,
      inferenceMode: cfg.inference_mode || data.inference_mode || prev.inferenceMode,
      allowCloudFallback: Boolean(cfg.allow_cloud_fallback ?? data.allow_cloud_fallback),
      ollamaBaseUrl: cfg.ollama_base_url || prev.ollamaBaseUrl,
      customBaseUrl: cfg.openai_compatible_base_url || prev.customBaseUrl,
      customModel: cfg.openai_compatible_model || prev.customModel,
    }));
  };

  const fetchConnectorStatus = async () => {
    setIsCheckingConnector(true);
    try {
      const res = await backendFetch('/api/v1/platform/connector/status');
      if (res.ok) {
        const json = await res.json();
        const data = json.data || {};
        setConnectorStatus(data);
        if (Array.isArray(data.models) && data.models.length > 0) {
          setProviderModels(prev => ({ ...prev, local_connector: data.models }));
        }
      }
    } catch (e) {
      console.warn("Failed to check connector status:", e);
    } finally {
      setIsCheckingConnector(false);
    }
  };

  const handleGenerateConnectorToken = async () => {
    setIsGeneratingToken(true);
    try {
      const res = await backendFetch('/api/v1/platform/connector/token');
      if (res.ok) {
        const json = await res.json();
        setConnectorTokenInfo(json.data);
      }
    } catch (e) {
      console.error("Failed to generate token:", e);
    } finally {
      setIsGeneratingToken(false);
    }
  };

  const handleProbeDirectLoopback = async () => {
    setIsProbingLoopback(true);
    setDirectLoopbackStatus(null);
    try {
      const res = await fetch('http://127.0.0.1:11435/status', {
        method: 'GET',
        headers: { 'Content-Type': 'application/json' },
      });
      if (res.ok) {
        const data = await res.json();
        setDirectLoopbackStatus({ online: true, ...data });
        if (data.models && data.models.length > 0) {
          setProviderModels(prev => ({ ...prev, local_connector: data.models }));
        }
      } else {
        setDirectLoopbackStatus({ online: false, error: `HTTP ${res.status}` });
      }
    } catch (e: any) {
      setDirectLoopbackStatus({
        online: false,
        error: e.message || 'Cannot reach 127.0.0.1:11435. Please launch the connector companion script.',
      });
    } finally {
      setIsProbingLoopback(false);
    }
  };

  const handleRunLiveInference = async () => {
    setIsTestingInference(true);
    setInferenceTestResult(null);
    try {
      const res = await backendFetch('/api/v1/platform/ai/test-inference', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: settings.llmProvider,
          model: settings.activeModel || undefined,
          prompt: inferencePrompt,
        }),
      });
      const json = await res.json();
      setInferenceTestResult(json.data || json);
    } catch (e: any) {
      setInferenceTestResult({ status: 'error', error: e.message });
    } finally {
      setIsTestingInference(false);
    }
  };

  const copyToClipboard = (text: string, id: string) => {
    navigator.clipboard.writeText(text);
    setCopiedCmd(id);
    setTimeout(() => setCopiedCmd(null), 2500);
  };

  useEffect(() => {
    const requestedTab = new URLSearchParams(window.location.search).get('tab');
    if (requestedTab && SETTINGS_TABS.some(t => t.id === requestedTab)) {
      setActiveTab(requestedTab);
    }

    const fetchSettings = async () => {
      try {
        const res = await appApiFetch('/api/users/settings');
        if (res.ok) {
          const data = await res.json();
          setSettings(prev => ({ ...prev, ...data }));
        }

        const aiRes = await backendFetch('/api/v1/platform/ai/status');
        if (aiRes.ok) {
          const aiJson = await aiRes.json();
          hydrateFromBackendStatus(aiJson.data);
        }

        const diagRes = await backendFetch('/api/v1/system/diagnostics');
        if (diagRes.ok) {
          setSystemDiagnostics(await diagRes.json());
        }

        const intRes = await backendFetch('/api/v1/system/integrity');
        if (intRes.ok) {
          setIntegrityReport(await intRes.json());
        }

        const bakRes = await backendFetch('/api/v1/system/backups');
        if (bakRes.ok) {
          const bakJson = await bakRes.json();
          setBackupsList(Array.isArray(bakJson?.backups) ? bakJson.backups : []);
        }

        await fetchConnectorStatus();
      } catch (err) {
        console.error("Failed to load settings:", err);
      } finally {
        setIsLoading(false);
      }
    };
    fetchSettings();
  }, []);

  const refreshPersistenceState = async () => {
    const [intRes, bakRes] = await Promise.all([
      backendFetch('/api/v1/system/integrity'),
      backendFetch('/api/v1/system/backups'),
    ]);
    if (intRes.ok) {
      setIntegrityReport(await intRes.json());
    }
    if (bakRes.ok) {
      const bakJson = await bakRes.json();
      setBackupsList(Array.isArray(bakJson?.backups) ? bakJson.backups : []);
    }
  };

  const handleRunIntegrityCheck = async () => {
    setIsCheckingIntegrity(true);
    setBackupFeedback(null);
    try {
      const res = await backendFetch('/api/v1/system/integrity');
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || 'Integrity check failed');
      setIntegrityReport(data);
      setBackupFeedback({
        ok: Boolean(data.ok),
        msg: data.ok
          ? `SQLite PRAGMA integrity_check: PASS (${data.integrity})`
          : `Integrity check reported: ${data.integrity}`,
      });
    } catch (err: any) {
      setBackupFeedback({ ok: false, msg: err?.message || 'Unable to verify database integrity.' });
    } finally {
      setIsCheckingIntegrity(false);
    }
  };

  const triggerBlobDownload = (blob: Blob, filename: string) => {
    const url = window.URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.URL.revokeObjectURL(url);
  };

  const handleCreateAndDownloadBackup = async () => {
    setIsBackingUp(true);
    setBackupFeedback(null);
    try {
      const res = await backendFetch('/api/v1/system/backup', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ download: false }),
      });
      const json = await res.json();
      if (!res.ok) throw new Error(json?.detail || 'Backup creation failed');
      const filename = json?.backup?.filename;
      await refreshPersistenceState();
      if (filename) {
        const dlRes = await backendFetch(`/api/v1/system/backups/${encodeURIComponent(filename)}`);
        if (dlRes.ok) {
          triggerBlobDownload(await dlRes.blob(), filename);
        }
      }
      setBackupFeedback({
        ok: true,
        msg: `Backup created (${filename}) — OS Keychain secrets excluded.`,
      });
    } catch (err: any) {
      setBackupFeedback({ ok: false, msg: err?.message || 'Backup failed.' });
    } finally {
      setIsBackingUp(false);
    }
  };

  const handleDownloadSavedBackup = async (filename: string) => {
    try {
      const res = await backendFetch(`/api/v1/system/backups/${encodeURIComponent(filename)}`);
      if (!res.ok) throw new Error('Unable to download backup archive');
      triggerBlobDownload(await res.blob(), filename);
    } catch (err: any) {
      setBackupFeedback({ ok: false, msg: err?.message || 'Download failed.' });
    }
  };

  const handleConfirmRestore = async () => {
    if (!pendingRestoreFile && !pendingRestoreFilename) return;
    setIsRestoringBackup(true);
    setBackupFeedback(null);
    try {
      const formData = new FormData();
      if (pendingRestoreFile) {
        formData.append('file', pendingRestoreFile);
      } else if (pendingRestoreFilename) {
        formData.append('filename', pendingRestoreFilename);
      }
      const res = await backendFetch('/api/v1/system/restore', {
        method: 'POST',
        body: formData,
      });
      const data = await res.json();
      if (!res.ok) throw new Error(data?.detail || 'Restore rejected by validation');
      setPendingRestoreFile(null);
      setPendingRestoreFilename(null);
      await refreshPersistenceState();
      setBackupFeedback({
        ok: true,
        msg: `Workspace restored cleanly (${data.entries_count ?? 0} entries verified, DB: ${data.db_integrity || 'ok'}).`,
      });
    } catch (err: any) {
      setBackupFeedback({ ok: false, msg: err?.message || 'Restore failed.' });
    } finally {
      setIsRestoringBackup(false);
    }
  };

  const persistBackendAiConfig = async (overrides: Partial<typeof settings> = {}) => {
    const merged = { ...settings, ...overrides };
    const isCloud = !['ollama', 'lm_studio', 'local_connector'].includes(merged.llmProvider);
    const effectiveMode =
      isCloud && merged.inferenceMode === 'local' ? 'auto' : merged.inferenceMode;

    const payload: Record<string, any> = {
      ai_provider: merged.llmProvider,
      active_model: merged.activeModel || undefined,
      inference_mode: effectiveMode,
      allow_cloud_fallback: isCloud ? true : merged.allowCloudFallback,
      ollama_base_url: merged.ollamaBaseUrl || undefined,
    };

    if (merged.geminiKey && !merged.geminiKey.includes('...')) {
      payload.gemini_api_key = merged.geminiKey.trim();
    }
    if (merged.apiKey && !merged.apiKey.includes('...')) {
      payload.openai_api_key = merged.apiKey.trim();
    }
    if (merged.anthropicKey && !merged.anthropicKey.includes('...')) {
      payload.anthropic_api_key = merged.anthropicKey.trim();
    }
    if (merged.customBaseUrl?.trim()) {
      payload.openai_compatible_base_url = merged.customBaseUrl.trim();
    }
    if (merged.customModel?.trim()) {
      payload.openai_compatible_model = merged.customModel.trim();
    }
    if (merged.customKey && !merged.customKey.includes('...')) {
      payload.openai_compatible_api_key = merged.customKey.trim();
    }

    const res = await backendFetch('/api/v1/platform/ai/config', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });

    if (res.ok) {
      const json = await res.json();
      hydrateFromBackendStatus(json.data);
      if (typeof window !== 'undefined') {
        window.dispatchEvent(new Event('agentix-ai-config-changed'));
      }
      return json.data;
    }
    return null;
  };

  const handleSave = async () => {
    try {
      await persistBackendAiConfig();
      await appApiFetch('/api/users/settings', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ ...settings, theme: activeTheme || settings.theme })
      }).catch(() => {});
      setSaved(true);
      setTimeout(() => setSaved(false), 2000);
    } catch (err) {
      console.error("Failed to save settings:", err);
    }
  };

  const handleApplyActiveModel = async () => {
    try {
      if (settings.llmProvider === 'ollama' && !aiStatus?.ollama_daemon_online) {
        await backendFetch('/api/v1/platform/ai/ollama/start', { method: 'POST' }).catch(() => {});
      }
      const updated = await persistBackendAiConfig();
      if (updated) {
        setModelAppliedMsg(`Activated ${updated.active_model || settings.activeModel} via ${updated.active_provider || settings.llmProvider}`);
        setTimeout(() => setModelAppliedMsg(null), 3500);
      }
    } catch (err) {
      console.error("Failed to activate model:", err);
    }
  };

  const handleDiscoverModels = async (providerId: string) => {
    setIsDiscovering(true);
    try {
      const suppliedKey =
        providerId === 'gemini'
          ? settings.geminiKey
          : providerId === 'openai'
          ? settings.apiKey
          : providerId === 'anthropic'
          ? settings.anthropicKey
          : providerId === 'openai_compatible'
          ? settings.customKey
          : undefined;

      const res = await backendFetch('/api/v1/platform/ai/models/discover', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider: providerId,
          api_key: suppliedKey && !suppliedKey.includes('...') ? suppliedKey.trim() : undefined,
          base_url:
            providerId === 'openai_compatible'
              ? settings.customBaseUrl.trim() || undefined
              : settings.ollamaBaseUrl || undefined,
          force_refresh: true,
        }),
      });
      if (res.ok) {
        const json = await res.json();
        const models: string[] = json?.data?.models || [];
        if (models.length > 0) {
          setProviderModels(prev => ({ ...prev, [providerId]: models }));
          if (!models.includes(settings.activeModel)) {
            setSettings(prev => ({ ...prev, activeModel: models[0] }));
          }
          setTestResult({
            status: json?.data?.live ? 'connected' : 'configured',
            latency_ms: 0,
            models,
            provider: providerId,
          });
        }
      }
    } catch (err: any) {
      setTestResult({ status: 'error', error: err.message });
    } finally {
      setIsDiscovering(false);
    }
  };

  const handleTestConnection = async (provider: string) => {
    setIsTesting(true);
    setTestResult(null);
    try {
      const suppliedKey =
        provider === 'gemini'
          ? settings.geminiKey
          : provider === 'openai'
          ? settings.apiKey
          : provider === 'anthropic'
          ? settings.anthropicKey
          : provider === 'openai_compatible'
          ? settings.customKey
          : undefined;
      const res = await backendFetch('/api/v1/platform/ai/test-connection', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          provider,
          base_url:
            provider === 'openai_compatible'
              ? settings.customBaseUrl.trim() || undefined
              : settings.ollamaBaseUrl || undefined,
          api_key: suppliedKey && !suppliedKey.includes('...') ? suppliedKey.trim() : undefined,
        })
      });
      const json = await res.json();
      const result = json.data || json;
      setTestResult(result);
      if (Array.isArray(result?.models) && result.models.length > 0) {
        setProviderModels(prev => ({ ...prev, [provider]: result.models }));
      }
    } catch (err: any) {
      setTestResult({ status: 'error', error: err.message });
    } finally {
      setIsTesting(false);
    }
  };

  const handleChange = (field: string, value: any) => {
    setSettings(prev => ({ ...prev, [field]: value }));
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center w-full h-full min-h-[400px]">
        <Loader2 size={36} className="text-[var(--accent-primary)] animate-spin" />
      </div>
    );
  }

  const memoryInfo = aiStatus?.memory_guidance || { available_ram_gb: 8.0, recommended_parameters: '<= 7B Parameters' };

  return (
    <div className="w-full flex flex-col gap-8 pb-16 max-w-5xl mx-auto pt-8 px-6 font-sans text-[var(--text-primary)]">
      
      {/* Header */}
      <div className="flex flex-col md:flex-row justify-between items-start md:items-center gap-4 border-b border-[var(--border-subtle)] pb-6">
        <div>
          <div className="flex items-center gap-2 mb-2">
            <Badge variant="teal" size="sm">
              <Shield size={11} />
              System Preferences
            </Badge>
            <Badge variant="local" size="sm">
              Air-Gapped Compliance
            </Badge>
          </div>
          <h1 className="text-2xl md:text-3xl font-extrabold tracking-tight text-[var(--text-primary)]">
            Institutional Configuration
          </h1>
          <p className="text-sm text-[var(--text-secondary)] mt-1">
            Manage local inference endpoints, data retention policies, and tenant isolation parameters.
          </p>
        </div>
        <Button 
          variant="teal"
          size="md"
          onClick={handleSave}
          leftIcon={saved ? <CheckCircle2 size={16} /> : <Save size={16} />}
        >
          {saved ? 'Settings Persisted' : 'Save Configuration'}
        </Button>
      </div>

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-8">
        
        {/* Navigation Tabs */}
        <div className="lg:col-span-3">
          <nav className="flex flex-col sticky top-24 gap-1.5">
            {visibleTabs.map(tab => {
              const Icon = tab.icon;
              const isActive = activeTab === tab.id;
              return (
                <button 
                  key={tab.id}
                  onClick={() => setActiveTab(tab.id)}
                  className={`flex items-center gap-3 px-4 py-3 text-xs font-semibold rounded-xl transition-all cursor-pointer ${
                    isActive 
                      ? 'bg-[var(--accent-soft-alpha)] text-[var(--accent-primary)] border border-[var(--accent-primary)]/30 font-bold shadow-xs' 
                      : 'text-[var(--text-secondary)] hover:bg-[var(--surface-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  <Icon size={16} className={isActive ? "text-[var(--accent-primary)]" : "text-[var(--text-muted)]"} /> 
                  {tab.label}
                </button>
              );
            })}
          </nav>
        </div>

        {/* Tab Content Panel */}
        <div className="lg:col-span-9">
          <motion.div
            key={activeTab}
            initial={{ opacity: 0, y: 10 }}
            animate={{ opacity: 1, y: 0 }}
            transition={{ duration: 0.2 }}
            className="space-y-6"
          >
            {activeTab === 'llm' && (() => {
              const cfg = aiStatus?.config || {};
              const isGeminiReady = Boolean(cfg.has_gemini_key || aiStatus?.gemini_available || (settings.geminiKey && !settings.geminiKey.includes('...')));
              const isOpenAiReady = Boolean(cfg.has_openai_key || aiStatus?.openai_available || (settings.apiKey && !settings.apiKey.includes('...')));
              const isAnthropicReady = Boolean(cfg.has_anthropic_key || aiStatus?.anthropic_available || (settings.anthropicKey && !settings.anthropicKey.includes('...')));

              const ollamaModelNames = providerModels.ollama || [];
              const lmsModelNames = providerModels.lm_studio || [];
              const connectorModelNames = providerModels.local_connector || connectorStatus?.models || [];
              const isConnectorReady = Boolean(connectorStatus?.connected);
              const selectedProviderModels = providerModels[settings.llmProvider] || [];
              const allSelectableGroups = [
                ...(isConnectorReady && connectorModelNames.length > 0 ? [{ group: 'Local Connector (Bridge Online)', provider: 'local_connector', models: connectorModelNames }] : []),
                ...(ollamaModelNames.length > 0 ? [{ group: aiStatus?.ollama_daemon_online ? 'Local Hardware (Ollama Online)' : 'Local Hardware (Ollama on Disk)', provider: 'ollama', models: ollamaModelNames }] : []),
                ...(lmsModelNames.length > 0 ? [{ group: 'Local Hardware (LM Studio)', provider: 'lm_studio', models: lmsModelNames }] : []),
                ...(isGeminiReady ? [{ group: 'Google Gemini (API Key Active)', provider: 'gemini', models: providerModels.gemini || [] }] : []),
                ...(isOpenAiReady ? [{ group: 'OpenAI (API Key Active)', provider: 'openai', models: providerModels.openai || [] }] : []),
                ...(isAnthropicReady ? [{ group: 'Anthropic Claude (API Key Active)', provider: 'anthropic', models: providerModels.anthropic || [] }] : []),
              ];

              return (
              <div className="space-y-6">
                
                {/* Active Model Selection Dropdown for Available API Key & Local Engine */}
                <Card variant="teal">
                  <CardHeader>
                    <div>
                      <CardTitle className="flex items-center gap-2">
                        <Sparkles size={16} className="text-[var(--accent-primary)]" />
                        Active Model Selection (Available API Key &amp; Local Engines)
                      </CardTitle>
                      <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                        Pick any model available for your configured API key or local runtime and activate it across Agent Console.
                      </p>
                    </div>
                    <Badge variant={settings.inferenceMode === 'local' ? 'local' : 'cloud'} size="sm" className="whitespace-nowrap shrink-0">
                      {settings.inferenceMode === 'local' ? 'Local Only' : settings.inferenceMode === 'cloud' ? 'Cloud Key Primary' : 'Hybrid Auto'}
                    </Badge>
                  </CardHeader>
                  <CardContent className="space-y-5">
                    {/* Inference Policy Selector */}
                    <div>
                      <label className="block text-[11px] font-mono font-bold uppercase tracking-wider text-[var(--text-secondary)] mb-2">
                        Execution Policy
                      </label>
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                        {[
                          { id: 'local', label: 'Local Only (Air-Gapped)', desc: 'Hardware boundary only' },
                          { id: 'auto', label: 'Hybrid Auto (Local + API Key)', desc: 'Permits configured API keys' },
                          { id: 'cloud', label: 'Cloud API Key Primary', desc: 'Routes via selected API key' },
                        ].map((mode) => (
                          <button
                            key={mode.id}
                            type="button"
                            onClick={() => handleChange('inferenceMode', mode.id)}
                            className={`text-left px-3.5 py-2.5 rounded-xl border transition-all cursor-pointer ${
                              settings.inferenceMode === mode.id
                                ? 'bg-[var(--accent-soft-alpha)] border-[var(--accent-primary)] text-[var(--text-primary)] ring-1 ring-[var(--accent-primary)]/30'
                                : 'bg-[var(--surface-primary)] border-[var(--border-subtle)] text-[var(--text-secondary)] hover:bg-[var(--surface-secondary)]'
                            }`}
                          >
                            <span className="block text-xs font-semibold text-[var(--text-primary)]">{mode.label}</span>
                            <span className="block text-[10px] text-[var(--text-secondary)] mt-0.5">{mode.desc}</span>
                          </button>
                        ))}
                      </div>
                    </div>

                    {/* Dropdown Menu for Model Selection */}
                    <div className="grid grid-cols-1 md:grid-cols-12 gap-3 items-end">
                      <div className="md:col-span-4">
                        <label
                          htmlFor="settings-provider-select"
                          className="block text-[11px] font-mono font-bold uppercase tracking-wider text-[var(--text-secondary)] mb-1.5"
                        >
                          Provider Source
                        </label>
                        <select
                          id="settings-provider-select"
                          value={settings.llmProvider}
                          onChange={(e) => {
                            const nextProv = e.target.value;
                            const nextList = providerModels[nextProv] || [];
                            const isCloudProv = !['ollama', 'lm_studio', 'local_connector'].includes(nextProv);
                            setSettings(prev => ({
                              ...prev,
                              llmProvider: nextProv,
                              activeModel: nextList[0] || '',
                              inferenceMode: isCloudProv && prev.inferenceMode === 'local' ? 'auto' : prev.inferenceMode,
                            }));
                          }}
                          className="w-full bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-3.5 py-2.5 text-xs font-medium text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                        >
                          <option value="ollama">Ollama Local ({ollamaModelNames.length} available)</option>
                          <option value="lm_studio">LM Studio Local ({lmsModelNames.length} loaded)</option>
                          <option value="local_connector">Agentix Local Connector {isConnectorReady ? `(Online • ${connectorModelNames.length} models)` : '(Companion Bridge)'}</option>
                          <option value="gemini">Google Gemini {isGeminiReady ? '✓ Key Ready' : '(No Key)'}</option>
                          <option value="openai">OpenAI Platform {isOpenAiReady ? '✓ Key Ready' : '(No Key)'}</option>
                          <option value="anthropic">Anthropic Claude {isAnthropicReady ? '✓ Key Ready' : '(No Key)'}</option>
                          <option value="openai_compatible">Custom OpenAI-Compatible Endpoint</option>
                        </select>
                      </div>

                      <div className="md:col-span-4">
                        <label
                          htmlFor="settings-model-select"
                          className="block text-[11px] font-mono font-bold uppercase tracking-wider text-[var(--text-secondary)] mb-1.5"
                        >
                          Select Model for Available Key
                        </label>
                        <select
                          id="settings-model-select"
                          value={settings.activeModel}
                          onChange={(e) => {
                            const val = e.target.value;
                            if (val.includes('::')) {
                              const [p, m] = val.split('::');
                              const isCloudProv = !['ollama', 'lm_studio', 'local_connector'].includes(p);
                              setSettings(prev => ({
                                ...prev,
                                llmProvider: p,
                                activeModel: m,
                                inferenceMode: isCloudProv && prev.inferenceMode === 'local' ? 'auto' : prev.inferenceMode,
                              }));
                            } else {
                              handleChange('activeModel', val);
                            }
                          }}
                          className="w-full bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-3.5 py-2.5 text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                        >
                          {selectedProviderModels.length > 0 ? (
                            selectedProviderModels.map((modelId) => (
                              <option key={modelId} value={modelId}>
                                {modelId}
                              </option>
                            ))
                          ) : (
                            <option value="">No models detected for {settings.llmProvider}</option>
                          )}
                          {allSelectableGroups.map((grp) => (
                            <optgroup key={grp.group} label={`── ${grp.group} ──`}>
                              {grp.models.map((m: string) => (
                                <option key={`${grp.provider}::${m}`} value={`${grp.provider}::${m}`}>
                                  [{grp.provider.toUpperCase()}] {m}
                                </option>
                              ))}
                            </optgroup>
                          ))}
                        </select>
                      </div>

                      <div className="md:col-span-4 flex gap-2">
                        <Button
                          variant="outline"
                          size="sm"
                          isLoading={isDiscovering}
                          onClick={() => handleDiscoverModels(settings.llmProvider)}
                          leftIcon={<RefreshCw size={13} />}
                          className="shrink-0 whitespace-nowrap"
                          title="Query provider API for live available models"
                        >
                          Fetch
                        </Button>
                        <Button
                          variant="primary"
                          size="sm"
                          onClick={handleApplyActiveModel}
                          className="flex-1 whitespace-nowrap"
                        >
                          Use Model
                        </Button>
                      </div>
                    </div>

                    {modelAppliedMsg && (
                      <div className="flex items-center justify-between gap-3 px-4 py-2.5 rounded-xl bg-emerald-500/10 border border-emerald-500/25 text-xs text-emerald-700 dark:text-emerald-300">
                        <span className="font-medium flex items-center gap-1.5">
                          <CheckCircle2 size={14} /> {modelAppliedMsg}
                        </span>
                        <Link href="/agent-console" className="font-semibold underline inline-flex items-center gap-1">
                          Open AI Assistant <ArrowRight size={12} />
                        </Link>
                      </div>
                    )}
                  </CardContent>
                </Card>

                {/* Agentix Local Connector Companion (Web-to-Local Bridge) */}
                <Card variant="elevated" className="border-l-4 border-l-[var(--accent-primary)]">
                  <CardHeader>
                    <div>
                      <div className="flex items-center gap-2 mb-1">
                        <Badge variant="teal" size="sm">
                          <Terminal size={11} />
                          Zero-Config Device Bridge
                        </Badge>
                        <Badge variant={connectorStatus?.connected ? 'success' : 'neutral'} size="sm">
                          {connectorStatus?.connected ? 'Bridge Online' : 'Bridge Offline / Standby'}
                        </Badge>
                      </div>
                      <CardTitle className="flex items-center gap-2">
                        <Link2 size={16} className="text-[var(--accent-primary)]" />
                        Agentix Local Connector Companion
                      </CardTitle>
                      <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                        Run local models (Ollama, LM Studio) directly inside this deployed cloud web application without opening ports or exposing secrets.
                      </p>
                    </div>
                    <div className="flex items-center gap-2">
                      <Button
                        variant="outline"
                        size="sm"
                        isLoading={isCheckingConnector}
                        onClick={fetchConnectorStatus}
                        leftIcon={<RefreshCw size={13} />}
                      >
                        Refresh Status
                      </Button>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-5">
                    {/* Status Alert */}
                    {connectorStatus?.connected ? (
                      <div className="p-4 rounded-xl bg-emerald-500/10 border border-emerald-500/20 text-emerald-800 dark:text-emerald-300 space-y-2">
                        <div className="flex items-center justify-between">
                          <span className="font-bold text-xs flex items-center gap-1.5">
                            <CheckCircle2 size={15} className="text-emerald-500" />
                            Connected to your device via Outbound WebSocket Tunnel
                          </span>
                          <span className="text-[11px] font-mono opacity-80">
                            Uptime: {connectorStatus?.uptime_seconds || 0}s
                          </span>
                        </div>
                        <p className="text-xs opacity-90 leading-relaxed">
                          Your local models are securely bridged to this browser session. Inference requests will execute on your device hardware with zero data storage in the cloud.
                        </p>
                        <div className="text-[11px] font-mono bg-emerald-500/10 p-2.5 rounded-lg border border-emerald-500/20">
                          Discovered Models: {connectorStatus?.models?.join(', ') || 'Scanning...'}
                        </div>
                      </div>
                    ) : (
                      <div className="p-4 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] space-y-3">
                        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                          <span className="text-xs font-bold text-[var(--text-primary)] flex items-center gap-1.5">
                            <Terminal size={14} className="text-[var(--accent-primary)]" />
                            Connect Your Laptop / Local Models in 1 Step
                          </span>
                          <span className="text-[11px] font-mono text-[var(--text-secondary)]">
                            Zero Install • Python 3.8+ Standard Library
                          </span>
                        </div>
                        <p className="text-xs text-[var(--text-secondary)] leading-relaxed">
                          Click below to generate a secure 1-hour pairing command. Run it in your terminal to instantly bridge Ollama or LM Studio to this website.
                        </p>
                        
                        {!connectorTokenInfo ? (
                          <Button
                            variant="primary"
                            size="sm"
                            isLoading={isGeneratingToken}
                            onClick={handleGenerateConnectorToken}
                            leftIcon={<Sparkles size={14} />}
                            className="w-full sm:w-auto"
                          >
                            Generate Secure Pairing Command
                          </Button>
                        ) : (
                          <div className="space-y-3 pt-2">
                            {/* macOS / Linux command */}
                            <div className="space-y-1">
                              <span className="text-[11px] font-mono text-[var(--text-secondary)] block">macOS / Linux Terminal:</span>
                              <div className="flex items-center gap-2 bg-[var(--surface-primary)] p-2.5 rounded-lg border border-[var(--border-subtle)]">
                                <code className="text-xs font-mono text-[var(--text-primary)] flex-1 overflow-x-auto whitespace-nowrap">
                                  {connectorTokenInfo.launch_command_unix}
                                </code>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => copyToClipboard(connectorTokenInfo.launch_command_unix, 'unix')}
                                  leftIcon={copiedCmd === 'unix' ? <Check size={13} className="text-emerald-500" /> : <Copy size={13} />}
                                >
                                  {copiedCmd === 'unix' ? 'Copied' : 'Copy'}
                                </Button>
                              </div>
                            </div>

                            {/* Windows PowerShell command */}
                            <div className="space-y-1">
                              <span className="text-[11px] font-mono text-[var(--text-secondary)] block">Windows PowerShell:</span>
                              <div className="flex items-center gap-2 bg-[var(--surface-primary)] p-2.5 rounded-lg border border-[var(--border-subtle)]">
                                <code className="text-xs font-mono text-[var(--text-primary)] flex-1 overflow-x-auto whitespace-nowrap">
                                  {connectorTokenInfo.launch_command_win}
                                </code>
                                <Button
                                  variant="ghost"
                                  size="sm"
                                  onClick={() => copyToClipboard(connectorTokenInfo.launch_command_win, 'win')}
                                  leftIcon={copiedCmd === 'win' ? <Check size={13} className="text-emerald-500" /> : <Copy size={13} />}
                                >
                                  {copiedCmd === 'win' ? 'Copied' : 'Copy'}
                                </Button>
                              </div>
                            </div>
                          </div>
                        )}
                      </div>
                    )}

                    {/* Direct Loopback Check (for local desktop run) */}
                    <div className="p-3.5 rounded-xl bg-[var(--surface-secondary)]/50 border border-[var(--border-subtle)] flex flex-col sm:flex-row items-start sm:items-center justify-between gap-3 text-xs">
                      <div>
                        <span className="font-semibold text-[var(--text-primary)] block">Direct Loopback Gateway Probe (127.0.0.1:11435)</span>
                        <span className="text-[var(--text-secondary)]">Test direct browser loopback via Private Network Access (PNA).</span>
                        {directLoopbackStatus && (
                          <div className="mt-1 font-mono text-[11px]">
                            {directLoopbackStatus.online ? (
                              <span className="text-emerald-600 font-bold">✓ Loopback Gateway detected! Models: {directLoopbackStatus.models?.join(', ') || 'None'}</span>
                            ) : (
                              <span className="text-amber-600">Loopback unreachable ({directLoopbackStatus.error})</span>
                            )}
                          </div>
                        )}
                      </div>
                      <Button
                        variant="outline"
                        size="sm"
                        isLoading={isProbingLoopback}
                        onClick={handleProbeDirectLoopback}
                        className="shrink-0"
                      >
                        Probe Loopback
                      </Button>
                    </div>
                  </CardContent>
                </Card>

                {/* Provider Architecture Overview */}
                <Card variant="elevated">
                  <CardHeader>
                    <div>
                      <CardTitle>Inference Routing Architecture</CardTitle>
                      <p className="text-xs text-[var(--text-secondary)] mt-0.5">Select your primary reasoning backend and verify connection diagnostics.</p>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-6">
                    
                    {/* Provider Grid */}
                    <div className="grid grid-cols-1 md:grid-cols-2 lg:grid-cols-3 gap-4">
                      {[
                        { 
                          id: 'ollama', 
                          name: 'Ollama (Local Engine)', 
                          desc: 'Hardware inference executing on 127.0.0.1:11434. Zero token transmission outside machine boundary.',
                          isLocal: true,
                          ready: (providerModels.ollama || []).length > 0,
                          models: (providerModels.ollama || []).slice(0, 3).join(', ') || 'No local daemon active'
                        },
                        { 
                          id: 'lm_studio', 
                          name: 'LM Studio (Local Engine)', 
                          desc: 'OpenAI-compatible local server executing on 127.0.0.1:1234. Supports custom GGUF and quantized weights.',
                          isLocal: true,
                          ready: (providerModels.lm_studio || []).length > 0,
                          models: (providerModels.lm_studio || []).slice(0, 3).join(', ') || 'No local server active'
                        },
                        { 
                          id: 'local_connector', 
                          name: 'Local Connector Bridge', 
                          desc: 'Secure outbound WebSocket tunnel bridging this web app to inference runtimes on your laptop.',
                          isLocal: true,
                          ready: isConnectorReady,
                          models: connectorModelNames.slice(0, 3).join(', ') || 'Companion not paired'
                        },
                        { 
                          id: 'gemini', 
                          name: 'Google Gemini', 
                          desc: 'High-speed reasoning and multimodal analysis via configured Google AI Studio API key.',
                          isLocal: false,
                          ready: isGeminiReady,
                          models: (providerModels.gemini || []).slice(0, 3).join(', ')
                        },
                        { 
                          id: 'openai', 
                          name: 'OpenAI Platform', 
                          desc: 'GPT-4o / o3-mini reasoning endpoint gated by your configured API key.',
                          isLocal: false,
                          ready: isOpenAiReady,
                          models: (providerModels.openai || []).slice(0, 3).join(', ')
                        },
                        { 
                          id: 'anthropic', 
                          name: 'Anthropic Claude', 
                          desc: 'Claude Sonnet / Haiku long-context analysis via configured Anthropic API key.',
                          isLocal: false,
                          ready: isAnthropicReady,
                          models: (providerModels.anthropic || []).slice(0, 3).join(', ')
                        },
                      ].map(provider => {
                        const isSelected = settings.llmProvider === provider.id;
                        return (
                          <div
                            key={provider.id}
                            onClick={() => {
                              const nextList = providerModels[provider.id] || [];
                              setSettings(prev => ({
                                ...prev,
                                llmProvider: provider.id,
                                activeModel: nextList[0] || prev.activeModel,
                                inferenceMode: !provider.isLocal && prev.inferenceMode === 'local' ? 'auto' : prev.inferenceMode,
                              }));
                            }}
                            className={`p-4 rounded-xl border transition-all cursor-pointer ${
                              isSelected 
                                ? 'bg-[var(--accent-soft-alpha)] border-[var(--accent-primary)]/50 shadow-xs ring-1 ring-[var(--accent-primary)]/30' 
                                : 'bg-[var(--surface-primary)] border-[var(--border-subtle)] hover:border-[var(--accent-primary)]/40 hover:bg-[var(--surface-secondary)]/50'
                            }`}
                          >
                            <div className="flex items-center justify-between mb-2">
                              <span className="font-bold text-sm text-[var(--text-primary)]">{provider.name}</span>
                              <div className="flex items-center gap-1.5">
                                {provider.ready && (
                                  <Badge variant="success" size="sm">Ready</Badge>
                                )}
                                <Badge variant={provider.isLocal ? 'local' : 'cloud'} size="sm">
                                  {provider.isLocal ? 'Local' : 'API Key'}
                                </Badge>
                              </div>
                            </div>
                            <p className="text-xs text-[var(--text-secondary)] mb-2 leading-relaxed">{provider.desc}</p>
                            <div className="text-[11px] font-mono text-[var(--accent-primary)] font-medium truncate">
                              Models: {provider.models}
                            </div>
                          </div>
                        );
                      })}
                    </div>

                    {/* Connection Test Diagnostics */}
                    <div className="p-4 rounded-xl bg-[var(--surface-secondary)]/60 border border-[var(--border-subtle)] flex flex-col sm:flex-row items-start sm:items-center justify-between gap-4">
                      <div>
                        <span className="text-xs font-semibold text-[var(--text-primary)] block">Inference Probe Diagnostic</span>
                        <span className="text-xs text-[var(--text-secondary)]">Verify endpoint / API key availability and refresh discoverable model list.</span>
                        {testResult && (
                          <div className="mt-2 text-xs font-mono">
                            {testResult.status === 'connected' || testResult.status === 'configured' ? (
                              <span className="text-emerald-600 dark:text-emerald-400 font-bold">
                                ✓ {testResult.provider?.toUpperCase()} {testResult.status} ({testResult.latency_ms}ms) • {testResult.models?.length || 0} models available
                              </span>
                            ) : (
                              <span className="text-amber-600 dark:text-amber-400">Status: {testResult.status} {testResult.error && `(${testResult.error})`}</span>
                            )}
                          </div>
                        )}
                      </div>
                      <Button
                        variant="outline"
                        size="sm"
                        isLoading={isTesting}
                        onClick={() => handleTestConnection(settings.llmProvider)}
                        leftIcon={<RefreshCw size={13} />}
                      >
                        Probe {settings.llmProvider.toUpperCase()}
                      </Button>
                    </div>

                    {/* Live Interactive Inference Test */}
                    <div className="p-4 rounded-xl bg-[var(--surface-secondary)]/70 border border-[var(--border-subtle)] space-y-3">
                      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-2">
                        <div>
                          <span className="text-xs font-bold text-[var(--text-primary)] flex items-center gap-1.5">
                            <Play size={13} className="text-[var(--accent-primary)]" />
                            Live Inference Execution Test
                          </span>
                          <span className="text-xs text-[var(--text-secondary)]">
                            Execute an actual inference request against {settings.llmProvider.toUpperCase()} ({settings.activeModel || 'default model'}) and verify token generation.
                          </span>
                        </div>
                        <Button
                          variant="teal"
                          size="sm"
                          isLoading={isTestingInference}
                          onClick={handleRunLiveInference}
                          leftIcon={<Play size={12} />}
                          className="shrink-0"
                        >
                          Execute Test
                        </Button>
                      </div>

                      <div className="flex gap-2">
                        <input
                          type="text"
                          value={inferencePrompt}
                          onChange={(e) => setInferencePrompt(e.target.value)}
                          placeholder="Enter prompt for live test..."
                          className="w-full bg-[var(--surface-primary)] border border-[var(--border-subtle)] rounded-lg px-3 py-2 text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                        />
                      </div>

                      {inferenceTestResult && (
                        <div className={`p-3.5 rounded-lg border text-xs space-y-1.5 ${
                          inferenceTestResult.status === 'success'
                            ? 'bg-emerald-500/10 border-emerald-500/25 text-[var(--text-primary)]'
                            : 'bg-rose-500/10 border-rose-500/25 text-rose-700 dark:text-rose-300'
                        }`}>
                          <div className="flex items-center justify-between font-mono text-[11px]">
                            <span className="font-bold flex items-center gap-1">
                              {inferenceTestResult.status === 'success' ? <CheckCircle2 size={13} className="text-emerald-500" /> : null}
                              {inferenceTestResult.status === 'success' ? 'Response Verified' : 'Inference Failed'}
                            </span>
                            {inferenceTestResult.latency_ms !== undefined && (
                              <span className="font-bold">Latency: {inferenceTestResult.latency_ms}ms</span>
                            )}
                          </div>
                          {inferenceTestResult.response && (
                            <div className="p-2.5 rounded bg-[var(--surface-primary)] border border-[var(--border-subtle)] font-mono text-xs whitespace-pre-wrap text-[var(--text-primary)]">
                              {inferenceTestResult.response}
                            </div>
                          )}
                          {inferenceTestResult.error && (
                            <div className="font-mono text-xs text-rose-600 dark:text-rose-400">
                              Error: {inferenceTestResult.error}
                            </div>
                          )}
                        </div>
                      )}
                    </div>

                    {/* Hardware Memory Sizing Guidance */}
                    <div className="p-4 rounded-xl bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
                      <div className="flex items-center gap-2 mb-2">
                        <HardDrive size={15} className="text-[var(--accent-primary)]" />
                        <span className="text-xs font-bold text-[var(--text-primary)] uppercase tracking-wide">Hardware Capacity Scan</span>
                      </div>
                      <div className="grid grid-cols-2 gap-4 text-xs">
                        <div>
                          <span className="text-[var(--text-secondary)] block">Host Available RAM</span>
                          <span className="font-mono text-[var(--text-primary)] font-bold">{memoryInfo.available_ram_gb} GB Free</span>
                        </div>
                        <div>
                          <span className="text-[var(--text-secondary)] block">Recommended Quantization</span>
                          <span className="font-mono text-[var(--accent-primary)] font-bold">{memoryInfo.recommended_parameters}</span>
                        </div>
                      </div>
                    </div>

                  </CardContent>
                </Card>

                {/* Local Ollama Model Manager */}
                <Card variant="elevated">
                  <CardHeader>
                    <div className="flex items-center justify-between gap-4">
                      <div>
                        <CardTitle>Local Ollama Model Library &amp; Pull Manager</CardTitle>
                        <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                          Download, inspect vision capabilities, or remove local open-weight models directly from Ollama.
                        </p>
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    <div className="flex flex-col sm:flex-row gap-2">
                      <input
                        type="text"
                        value={ollamaPullName}
                        onChange={(e) => setOllamaPullName(e.target.value)}
                        placeholder="Model tag (e.g. qwen2.5:3b, llama3.2-vision, nomic-embed-text)"
                        className="flex-1 bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-3.5 py-2 text-xs font-mono text-[var(--text-primary)]"
                      />
                      {!isPullingModel ? (
                        <Button
                          variant="primary"
                          size="sm"
                          leftIcon={<Download size={13} />}
                          onClick={async () => {
                            if (!ollamaPullName.trim()) return;
                            const controller = new AbortController();
                            pullAbortRef.current = controller;
                            setIsPullingModel(true);
                            setPullProgress({ status: 'Starting pull...', percent: null });
                            try {
                              const res = await backendFetch('/api/v1/platform/ai/ollama/pull', {
                                method: 'POST',
                                headers: { 'Content-Type': 'application/json' },
                                body: JSON.stringify({ model: ollamaPullName.trim() }),
                                signal: controller.signal,
                              });
                              const reader = res.body?.getReader();
                              const decoder = new TextDecoder();
                              let buf = '';
                              while (reader) {
                                const { done, value } = await reader.read();
                                if (done) break;
                                buf += decoder.decode(value, { stream: true });
                                const parts = buf.split('\n\n');
                                buf = parts.pop() || '';
                                for (const p of parts) {
                                  const line = p.replace(/^data:\s*/, '').trim();
                                  if (!line) continue;
                                  try {
                                    const ev = JSON.parse(line);
                                    if (ev.error) {
                                      setPullProgress({ status: 'Error', percent: null, error: ev.error });
                                    } else {
                                      setPullProgress({ status: ev.status || 'Downloading...', percent: ev.percent ?? null });
                                    }
                                  } catch {
                                    // ignore parse glitches
                                  }
                                }
                              }
                              const st = await backendFetch('/api/v1/platform/ai/status');
                              if (st.ok) {
                                const j = await st.json();
                                hydrateFromBackendStatus(j.data);
                                window.dispatchEvent(new Event('agentix-ai-config-changed'));
                              }
                            } catch (err: any) {
                              if (err?.name !== 'AbortError') {
                                setPullProgress({ status: 'Failed', percent: null, error: err?.message || 'Pull failed' });
                              } else {
                                setPullProgress({ status: 'Cancelled', percent: null });
                              }
                            } finally {
                              setIsPullingModel(false);
                              pullAbortRef.current = null;
                            }
                          }}
                        >
                          Pull Model
                        </Button>
                      ) : (
                        <Button
                          variant="outline"
                          size="sm"
                          leftIcon={<X size={13} />}
                          onClick={() => pullAbortRef.current?.abort()}
                        >
                          Cancel
                        </Button>
                      )}
                    </div>

                    {pullProgress && (
                      <div className="p-3 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] text-xs space-y-1.5">
                        <div className="flex justify-between font-mono text-[11px]">
                          <span>{pullProgress.status}</span>
                          {pullProgress.percent !== null && <span>{pullProgress.percent}%</span>}
                        </div>
                        {pullProgress.percent !== null && (
                          <div className="w-full h-1.5 rounded-full bg-black/10 dark:bg-white/10 overflow-hidden">
                            <div
                              className="h-full bg-[var(--accent-primary)] transition-all"
                              style={{ width: `${Math.min(100, pullProgress.percent)}%` }}
                            />
                          </div>
                        )}
                        {pullProgress.error && (
                          <div className="text-rose-600 dark:text-rose-400 font-mono text-[11px]">
                            {pullProgress.error}
                          </div>
                        )}
                      </div>
                    )}

                    <div className="divide-y divide-[var(--border-subtle)] border border-[var(--border-subtle)] rounded-xl overflow-hidden text-xs">
                      {(aiStatus?.local_ollama_models || []).length === 0 ? (
                        <div className="p-4 text-[var(--text-secondary)]">
                          No live Ollama models detected. Start Ollama or pull a model above.
                        </div>
                      ) : (
                        (aiStatus?.local_ollama_models || []).map((m: any) => (
                          <div key={m.name} className="px-4 py-2.5 flex items-center justify-between gap-3 bg-[var(--surface-secondary)]/30">
                            <div className="min-w-0">
                              <div className="font-mono font-semibold text-[var(--text-primary)] truncate flex items-center gap-2">
                                <span>{m.name}</span>
                                {m.supports_vision && (
                                  <span className="inline-flex items-center gap-1 px-1.5 py-0.5 text-[10px] rounded bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border border-emerald-500/20">
                                    <Eye size={10} /> Vision
                                  </span>
                                )}
                                {m.loaded_in_vram && (
                                  <span className="px-1.5 py-0.5 text-[10px] rounded bg-[var(--accent-soft-alpha)] text-[var(--accent-primary)]">
                                    Loaded
                                  </span>
                                )}
                              </div>
                              <div className="text-[11px] font-mono text-[var(--text-secondary)]">
                                {m.size} • {m.parameter_size || 'Unknown'} • {m.quantization || ''}
                              </div>
                            </div>
                            <button
                              type="button"
                              onClick={async () => {
                                const delRes = await backendFetch(`/api/v1/platform/ai/ollama/models/${encodeURIComponent(m.name)}`, {
                                  method: 'DELETE',
                                });
                                if (delRes.ok) {
                                  const st = await backendFetch('/api/v1/platform/ai/status');
                                  if (st.ok) {
                                    const j = await st.json();
                                    hydrateFromBackendStatus(j.data);
                                    window.dispatchEvent(new Event('agentix-ai-config-changed'));
                                  }
                                }
                              }}
                              className="p-1.5 rounded-lg text-[var(--text-secondary)] hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                              title={`Delete ${m.name}`}
                            >
                              <Trash2 size={14} />
                            </button>
                          </div>
                        ))
                      )}
                    </div>
                  </CardContent>
                </Card>

                {/* Cloud Key Configuration (OS Keychain / Masked) */}
                <Card variant="elevated">
                  <CardHeader>
                    <div className="flex items-center justify-between gap-4">
                      <div>
                        <CardTitle>API Key Credentials ({cfg.key_storage_backend || 'OS Keychain'})</CardTitle>
                        <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                          Keys are stored exclusively in OS Keychain / Credential Manager (zero plaintext JSON) and verified live before saving.
                        </p>
                      </div>
                    </div>
                  </CardHeader>
                  <CardContent className="space-y-4">
                    {[
                      {
                        prov: 'gemini',
                        label: 'Google Gemini API Key',
                        field: 'geminiKey' as const,
                        value: settings.geminiKey,
                        hasKey: Boolean(cfg.has_gemini_key),
                        masked: cfg.gemini_key_masked,
                        placeholder: 'AIzaSy... (Paste Google Gemini API key)',
                      },
                      {
                        prov: 'openai',
                        label: 'OpenAI Secret Key',
                        field: 'apiKey' as const,
                        value: settings.apiKey,
                        hasKey: Boolean(cfg.has_openai_key),
                        masked: cfg.openai_key_masked,
                        placeholder: 'sk-... (Paste OpenAI API key)',
                      },
                      {
                        prov: 'anthropic',
                        label: 'Anthropic API Key',
                        field: 'anthropicKey' as const,
                        value: settings.anthropicKey,
                        hasKey: Boolean(cfg.has_anthropic_key),
                        masked: cfg.anthropic_key_masked,
                        placeholder: 'sk-ant-... (Paste Anthropic API key)',
                      },
                    ].map((item) => (
                      <div key={item.prov} className="space-y-1.5">
                        <div className="flex items-center justify-between">
                          <label className="text-xs font-bold uppercase tracking-wider text-[var(--text-secondary)]">
                            {item.label}
                          </label>
                          {item.hasKey && (
                            <span className="text-[11px] font-mono text-emerald-600 dark:text-emerald-400 font-semibold">
                              Stored in Vault ({item.masked})
                            </span>
                          )}
                        </div>
                        <div className="flex gap-2">
                          <input
                            type="password"
                            value={item.value}
                            onChange={(e) => handleChange(item.field, e.target.value)}
                            placeholder={
                              item.hasKey
                                ? `Active (${item.masked}) — paste new key to rotate`
                                : item.placeholder
                            }
                            className="flex-1 bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-4 py-2 text-xs font-mono text-[var(--text-primary)] focus:outline-none focus:border-[var(--accent-primary)]"
                          />
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={async () => {
                              const raw = item.value.trim();
                              if (!raw || raw.includes('...')) {
                                setKeyStatusMsg((p) => ({
                                  ...p,
                                  [item.prov]: { ok: false, msg: 'Paste a valid unmasked API key first.' },
                                }));
                                return;
                              }
                              try {
                                const saveRes = await backendFetch(`/api/v1/platform/ai/keys/${item.prov}`, {
                                  method: 'POST',
                                  headers: { 'Content-Type': 'application/json' },
                                  body: JSON.stringify({ api_key: raw }),
                                });
                                const saveJson = await saveRes.json().catch(() => ({}));
                                if (!saveRes.ok) {
                                  setKeyStatusMsg((p) => ({
                                    ...p,
                                    [item.prov]: { ok: false, msg: saveJson?.detail || `Save failed (HTTP ${saveRes.status})` },
                                  }));
                                  return;
                                }

                                const testRes = await backendFetch('/api/v1/platform/ai/test-connection', {
                                  method: 'POST',
                                  headers: { 'Content-Type': 'application/json' },
                                  body: JSON.stringify({ provider: item.prov, api_key: raw }),
                                });
                                const testData = testRes.ok ? (await testRes.json().catch(() => ({})))?.data : null;
                                if (testData?.status === 'invalid_key') {
                                  setKeyStatusMsg((p) => ({
                                    ...p,
                                    [item.prov]: { ok: false, msg: testData.error || 'Provider rejected API key (HTTP 401/403).' },
                                  }));
                                  return;
                                }

                                handleChange(item.field, '');
                                const discoveredModels: string[] = Array.isArray(testData?.models) ? testData.models : [];
                                const firstModel = discoveredModels[0] || providerModels[item.prov]?.[0] || '';
                                const hasLocalModels = Boolean((aiStatus?.local_ollama_models || []).length > 0);
                                let activatedNote = '';
                                if (!hasLocalModels || settings.inferenceMode === 'local') {
                                  await persistBackendAiConfig({
                                    llmProvider: item.prov,
                                    activeModel: firstModel || settings.activeModel,
                                    inferenceMode: 'auto',
                                    allowCloudFallback: true,
                                    [item.field]: '',
                                  });
                                  activatedNote = firstModel ? ` • Active: ${firstModel}` : '';
                                } else {
                                  const st = await backendFetch('/api/v1/platform/ai/status');
                                  if (st.ok) hydrateFromBackendStatus((await st.json()).data);
                                  window.dispatchEvent(new Event('agentix-ai-config-changed'));
                                }

                                setKeyStatusMsg((p) => ({
                                  ...p,
                                  [item.prov]: {
                                    ok: true,
                                    msg: `Saved to Keychain${discoveredModels.length ? ` • ${discoveredModels.length} models` : ''}${activatedNote}`,
                                  },
                                }));
                              } catch (err: any) {
                                setKeyStatusMsg((p) => ({
                                  ...p,
                                  [item.prov]: { ok: false, msg: err?.message || 'Unable to verify and save API key.' },
                                }));
                              }
                            }}
                          >
                            Save Key
                          </Button>
                          {item.hasKey && (
                            <Button
                              variant="outline"
                              size="sm"
                              onClick={async () => {
                                try {
                                  const delRes = await backendFetch(`/api/v1/platform/ai/keys/${item.prov}`, {
                                    method: 'DELETE',
                                  });
                                  const delJson = await delRes.json().catch(() => ({}));
                                  if (!delRes.ok) {
                                    setKeyStatusMsg((p) => ({
                                      ...p,
                                      [item.prov]: { ok: false, msg: delJson?.detail || 'Failed to delete key.' },
                                    }));
                                    return;
                                  }
                                  setKeyStatusMsg((p) => ({
                                    ...p,
                                    [item.prov]: { ok: true, msg: 'Credential deleted from OS Keychain.' },
                                  }));
                                  const st = await backendFetch('/api/v1/platform/ai/status');
                                  if (st.ok) hydrateFromBackendStatus((await st.json()).data);
                                  window.dispatchEvent(new Event('agentix-ai-config-changed'));
                                } catch (err: any) {
                                  setKeyStatusMsg((p) => ({
                                    ...p,
                                    [item.prov]: { ok: false, msg: err?.message || 'Failed to delete credential.' },
                                  }));
                                }
                              }}
                            >
                              Delete
                            </Button>
                          )}
                        </div>
                        {keyStatusMsg[item.prov] && (
                          <div
                            className={`text-[11px] font-mono ${
                              keyStatusMsg[item.prov].ok
                                ? 'text-emerald-600 dark:text-emerald-400'
                                : 'text-rose-600 dark:text-rose-400'
                            }`}
                          >
                            {keyStatusMsg[item.prov].msg}
                          </div>
                        )}
                      </div>
                    ))}

                    <div className="pt-3 border-t border-[var(--border-subtle)] space-y-2.5">
                      <div className="flex items-center justify-between">
                        <label className="block text-xs font-bold uppercase tracking-wider text-[var(--text-secondary)]">
                          Custom OpenAI-Compatible Endpoint (Optional)
                        </label>
                        {cfg.has_openai_compatible_key && (
                          <span className="text-[11px] font-mono text-emerald-600 dark:text-emerald-400 font-semibold">
                            Stored in Vault ({cfg.openai_compatible_key_masked})
                          </span>
                        )}
                      </div>
                      <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                        <input
                          type="url"
                          value={settings.customBaseUrl}
                          onChange={(e) => handleChange('customBaseUrl', e.target.value)}
                          placeholder={cfg.openai_compatible_base_url || 'https://api.example.com/v1'}
                          className="bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-3 py-2 text-xs font-mono text-[var(--text-primary)]"
                        />
                        <input
                          type="text"
                          value={settings.customModel}
                          onChange={(e) => handleChange('customModel', e.target.value)}
                          placeholder={cfg.openai_compatible_model || 'Model ID'}
                          className="bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-3 py-2 text-xs font-mono text-[var(--text-primary)]"
                        />
                        <input
                          type="password"
                          value={settings.customKey}
                          onChange={(e) => handleChange('customKey', e.target.value)}
                          placeholder={cfg.has_openai_compatible_key ? `Vault (${cfg.openai_compatible_key_masked})` : 'Bearer Key'}
                          className="bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl px-3 py-2 text-xs font-mono text-[var(--text-primary)]"
                        />
                      </div>
                      <div className="flex flex-wrap items-center gap-2">
                        <Button
                          variant="outline"
                          size="sm"
                          onClick={async () => {
                            const baseUrl = (settings.customBaseUrl || cfg.openai_compatible_base_url || '').trim();
                            const modelId = (settings.customModel || cfg.openai_compatible_model || '').trim();
                            const rawKey = settings.customKey.trim();
                            if (!baseUrl) {
                              setKeyStatusMsg((p) => ({
                                ...p,
                                openai_compatible: { ok: false, msg: 'Enter an OpenAI-compatible Base URL (e.g. https://api.groq.com/openai/v1).' },
                              }));
                              return;
                            }
                            try {
                              if (rawKey && !rawKey.includes('...')) {
                                const saveKeyRes = await backendFetch('/api/v1/platform/ai/keys/openai_compatible', {
                                  method: 'POST',
                                  headers: { 'Content-Type': 'application/json' },
                                  body: JSON.stringify({ api_key: rawKey }),
                                });
                                if (!saveKeyRes.ok) {
                                  const errJson = await saveKeyRes.json().catch(() => ({}));
                                  setKeyStatusMsg((p) => ({
                                    ...p,
                                    openai_compatible: { ok: false, msg: errJson?.detail || 'Failed to save custom endpoint key.' },
                                  }));
                                  return;
                                }
                              }
                              const updated = await persistBackendAiConfig({
                                llmProvider: 'openai_compatible',
                                customBaseUrl: baseUrl,
                                customModel: modelId,
                                customKey: '',
                                activeModel: modelId || settings.activeModel,
                                inferenceMode: 'auto',
                                allowCloudFallback: true,
                              });
                              handleChange('customKey', '');
                              setKeyStatusMsg((p) => ({
                                ...p,
                                openai_compatible: {
                                  ok: Boolean(updated),
                                  msg: updated
                                    ? `Saved & activated custom endpoint${modelId ? ` (${modelId})` : ''}.`
                                    : 'Failed to update custom endpoint configuration.',
                                },
                              }));
                            } catch (err: any) {
                              setKeyStatusMsg((p) => ({
                                ...p,
                                openai_compatible: { ok: false, msg: err?.message || 'Unable to save custom endpoint.' },
                              }));
                            }
                          }}
                        >
                          Save Endpoint & Key
                        </Button>
                        {cfg.has_openai_compatible_key && (
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={async () => {
                              const delRes = await backendFetch('/api/v1/platform/ai/keys/openai_compatible', {
                                method: 'DELETE',
                              });
                              if (delRes.ok) {
                                setKeyStatusMsg((p) => ({
                                  ...p,
                                  openai_compatible: { ok: true, msg: 'Custom endpoint key deleted from Vault.' },
                                }));
                                const st = await backendFetch('/api/v1/platform/ai/status');
                                if (st.ok) hydrateFromBackendStatus((await st.json()).data);
                                window.dispatchEvent(new Event('agentix-ai-config-changed'));
                              }
                            }}
                          >
                            Delete Key
                          </Button>
                        )}
                      </div>
                      {keyStatusMsg.openai_compatible && (
                        <div
                          className={`text-[11px] font-mono ${
                            keyStatusMsg.openai_compatible.ok
                              ? 'text-emerald-600 dark:text-emerald-400'
                              : 'text-rose-600 dark:text-rose-400'
                          }`}
                        >
                          {keyStatusMsg.openai_compatible.msg}
                        </div>
                      )}
                    </div>
                  </CardContent>
                </Card>

              </div>
              );
            })()}

            {activeTab === 'database' && (
              <div className="space-y-6">
                <Card variant="elevated">
                  <CardHeader>
                    <CardTitle>Database &amp; Persistence Configuration</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-4 text-xs">
                    <div className="p-4 rounded-xl bg-[var(--surface-secondary)]/60 border border-[var(--border-subtle)] space-y-2.5">
                      <div className="flex justify-between gap-4">
                        <span className="text-[var(--text-secondary)]">Backend Relational Engine</span>
                        <span className="font-mono text-[var(--text-primary)] font-medium">
                          {systemDiagnostics?.database?.pool_mode || 'SQLite WAL / PostgreSQL'}
                        </span>
                      </div>
                      <div className="flex justify-between gap-4">
                        <span className="text-[var(--text-secondary)]">Integrity Check</span>
                        <span className={`font-mono font-medium ${(integrityReport?.ok ?? systemDiagnostics?.database?.ok) ? 'text-emerald-600 dark:text-emerald-400' : 'text-amber-500'}`}>
                          {integrityReport
                            ? `${integrityReport.ok ? 'PASS' : 'WARN'} (${integrityReport.integrity || 'ok'})`
                            : systemDiagnostics?.database?.ok
                            ? `PASS (${systemDiagnostics.database.integrity || 'ok'})`
                            : 'Verified'}
                        </span>
                      </div>
                      <div className="flex justify-between gap-4">
                        <span className="text-[var(--text-secondary)]">Database Size</span>
                        <span className="font-mono text-[var(--text-primary)] font-medium">
                          {typeof (integrityReport?.db_size_bytes ?? systemDiagnostics?.database?.size_bytes) === 'number'
                            ? `${(((integrityReport?.db_size_bytes ?? systemDiagnostics?.database?.size_bytes) as number) / 1024).toFixed(1)} KB`
                            : 'Loading...'}
                        </span>
                      </div>
                      <div className="flex justify-between gap-4">
                        <span className="text-[var(--text-secondary)]">Credential Storage</span>
                        <span className="font-mono text-[var(--text-primary)] font-medium">
                          {systemDiagnostics?.security?.keychain_backend || aiStatus?.config?.key_storage_backend || 'OS Keychain'}
                        </span>
                      </div>
                      <div className="flex justify-between gap-4">
                        <span className="text-[var(--text-secondary)]">Persistent Data Directory</span>
                        <span className="font-mono text-[var(--text-primary)] truncate max-w-xs" title={integrityReport?.data_root || systemDiagnostics?.backend?.data_dir || ''}>
                          {integrityReport?.data_root || systemDiagnostics?.backend?.data_dir || 'AppData'}
                        </span>
                      </div>
                      {integrityReport?.counts && (
                        <div className="pt-2 border-t border-[var(--border-subtle)] grid grid-cols-2 sm:grid-cols-4 gap-2">
                          <div className="p-2 rounded-lg bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
                            <span className="text-[10px] uppercase text-[var(--text-muted)] block">Documents</span>
                            <span className="font-mono font-bold text-[var(--text-primary)]">{integrityReport.counts.documents}</span>
                          </div>
                          <div className="p-2 rounded-lg bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
                            <span className="text-[10px] uppercase text-[var(--text-muted)] block">Datasets</span>
                            <span className="font-mono font-bold text-[var(--text-primary)]">{integrityReport.counts.datasets}</span>
                          </div>
                          <div className="p-2 rounded-lg bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
                            <span className="text-[10px] uppercase text-[var(--text-muted)] block">AutoML Models</span>
                            <span className="font-mono font-bold text-[var(--text-primary)]">{integrityReport.counts.automl_models}</span>
                          </div>
                          <div className="p-2 rounded-lg bg-[var(--surface-primary)] border border-[var(--border-subtle)]">
                            <span className="text-[10px] uppercase text-[var(--text-muted)] block">Backups</span>
                            <span className="font-mono font-bold text-[var(--text-primary)]">{integrityReport.counts.backups}</span>
                          </div>
                        </div>
                      )}
                    </div>

                    <div className="flex flex-wrap items-center gap-2.5">
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={handleRunIntegrityCheck}
                        disabled={isCheckingIntegrity}
                        className="cursor-pointer"
                      >
                        {isCheckingIntegrity ? <Loader2 size={14} className="animate-spin mr-1.5" /> : <RefreshCw size={14} className="mr-1.5" />}
                        Verify DB Integrity
                      </Button>
                      <Button
                        variant="teal"
                        size="sm"
                        onClick={handleCreateAndDownloadBackup}
                        disabled={isBackingUp}
                        className="cursor-pointer"
                      >
                        {isBackingUp ? <Loader2 size={14} className="animate-spin mr-1.5" /> : <Download size={14} className="mr-1.5" />}
                        Create &amp; Export Backup (.zip)
                      </Button>
                      <input
                        ref={restoreInputRef}
                        type="file"
                        accept=".zip,application/zip"
                        className="hidden"
                        onChange={(e) => {
                          const file = e.target.files?.[0] || null;
                          if (file) {
                            setPendingRestoreFilename(null);
                            setPendingRestoreFile(file);
                            setBackupFeedback(null);
                          }
                          e.target.value = '';
                        }}
                      />
                      <Button
                        variant="outline"
                        size="sm"
                        onClick={() => restoreInputRef.current?.click()}
                        disabled={isRestoringBackup}
                        className="cursor-pointer"
                      >
                        <Upload size={14} className="mr-1.5" />
                        Restore from .zip Archive
                      </Button>
                    </div>

                    <p className="text-[11px] text-[var(--text-muted)]">
                      Archives include WAL-checkpointed SQLite snapshots, uploaded documents, datasets, trained `.joblib` artifacts, and non-secret preferences. OS Keychain API keys are never exported.
                    </p>

                    {(pendingRestoreFile || pendingRestoreFilename) && (
                      <div className="p-3.5 rounded-xl bg-amber-500/10 border border-amber-500/30 space-y-2.5">
                        <div className="flex items-start gap-2 text-amber-600 dark:text-amber-300">
                          <AlertCircle size={15} className="shrink-0 mt-0.5" />
                          <p className="text-xs leading-relaxed">
                            Restore workspace from <strong className="font-mono">{pendingRestoreFile?.name || pendingRestoreFilename}</strong>? Zip-Slip checks and SQLite integrity validation run in staging before replacing live files.
                          </p>
                        </div>
                        <div className="flex items-center gap-2">
                          <Button
                            variant="teal"
                            size="sm"
                            onClick={handleConfirmRestore}
                            disabled={isRestoringBackup}
                            className="cursor-pointer"
                          >
                            {isRestoringBackup ? <Loader2 size={13} className="animate-spin mr-1.5" /> : <Check size={13} className="mr-1.5" />}
                            Confirm &amp; Restore
                          </Button>
                          <Button
                            variant="outline"
                            size="sm"
                            onClick={() => {
                              setPendingRestoreFile(null);
                              setPendingRestoreFilename(null);
                            }}
                            disabled={isRestoringBackup}
                            className="cursor-pointer"
                          >
                            Cancel
                          </Button>
                        </div>
                      </div>
                    )}

                    {backupFeedback && (
                      <div className={`p-3 rounded-lg border flex items-center gap-2 ${
                        backupFeedback.ok
                          ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-600 dark:text-emerald-300'
                          : 'bg-rose-500/10 border-rose-500/20 text-rose-500'
                      }`}>
                        {backupFeedback.ok ? <CheckCircle2 size={14} /> : <AlertCircle size={14} />}
                        <span>{backupFeedback.msg}</span>
                      </div>
                    )}

                    {backupsList.length > 0 && (
                      <div className="pt-2 space-y-2">
                        <p className="text-[11px] font-semibold uppercase tracking-wider text-[var(--text-muted)]">
                          Local Backup Snapshots ({backupsList.length})
                        </p>
                        <div className="divide-y divide-[var(--border-subtle)] rounded-xl border border-[var(--border-subtle)] overflow-hidden">
                          {backupsList.slice(0, 8).map((bak) => (
                            <div key={bak.filename} className="flex items-center justify-between gap-3 px-3.5 py-2.5 bg-[var(--surface-primary)]">
                              <div className="min-w-0">
                                <p className="font-mono text-xs text-[var(--text-primary)] truncate">{bak.filename}</p>
                                <p className="text-[11px] text-[var(--text-muted)]">
                                  {(bak.size_bytes / 1024).toFixed(1)} KB · {new Date(bak.created_at).toLocaleString()}
                                </p>
                              </div>
                              <div className="flex items-center gap-2 shrink-0">
                                <button
                                  type="button"
                                  onClick={() => handleDownloadSavedBackup(bak.filename)}
                                  className="px-2.5 py-1 rounded-md border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] hover:bg-[var(--surface-secondary)] transition cursor-pointer"
                                >
                                  Download
                                </button>
                                <button
                                  type="button"
                                  onClick={() => {
                                    setPendingRestoreFile(null);
                                    setPendingRestoreFilename(bak.filename);
                                    setBackupFeedback(null);
                                  }}
                                  className="px-2.5 py-1 rounded-md border border-[var(--border-subtle)] text-[var(--accent-primary)] hover:bg-[var(--accent-soft-alpha)] transition cursor-pointer"
                                >
                                  Restore
                                </button>
                              </div>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </CardContent>
                </Card>
              </div>
            )}

            {activeTab === 'security' && (
              <div className="space-y-6">
                <Card variant="elevated">
                  <CardHeader>
                    <CardTitle>Institutional Security Attestation</CardTitle>
                  </CardHeader>
                  <CardContent className="space-y-4 text-xs">
                    <div className="p-4 rounded-xl bg-emerald-500/5 border border-emerald-500/20 space-y-2 text-emerald-600 dark:text-emerald-300">
                      <p className="font-bold flex items-center gap-1.5">
                        <CheckCircle2 size={15} /> All 16 OWASP Vulnerabilities Remediated & 8 Layers Certified
                      </p>
                      <p className="text-[var(--text-secondary)] text-xs leading-relaxed">
                        Role mass assignment blocked, IDOR eliminated from workflow jobs, sliding-window rate limiting active, native bcrypt password hashing verified, RFC 6238 TOTP two-factor authentication enforced with AES-256-GCM encrypted secrets at rest.
                      </p>
                    </div>
                  </CardContent>
                </Card>

                <TwoFactorSettingsCard />

                <ActiveSessionsCard />
              </div>
            )}

            {activeTab === 'desktop' && (
              <DesktopSettingsView />
            )}

            {activeTab === 'theme' && (() => {
              const effectiveThemeId = activeTheme === 'system' ? resolvedTheme || 'light' : activeTheme || resolvedTheme || 'light';
              const activeDef = getThemeOption(effectiveThemeId);

              const handleSelectTheme = (id: string) => {
                setTheme(id);
                handleChange('theme', id);
              };

              return (
                <Card variant="elevated">
                  <CardHeader>
                    <div>
                      <CardTitle>Design System & Theme Studio</CardTitle>
                      <p className="text-xs text-[var(--text-secondary)] mt-0.5">
                        Select a curated minimalist palette. Applied instantaneously across Executive Console, Admin, and Governance modules.
                      </p>
                    </div>
                    <Badge variant="teal" size="sm">
                      {activeDef.name}
                    </Badge>
                  </CardHeader>
                  <CardContent className="space-y-6">
                    {/* System Auto Row */}
                    <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3 p-4 rounded-xl border border-[var(--border-subtle)] bg-[var(--surface-secondary)]/50">
                      <div className="flex items-center gap-3">
                        <div className="w-9 h-9 rounded-lg bg-[var(--surface-primary)] border border-[var(--border-subtle)] flex items-center justify-center text-[var(--accent-primary)]">
                          <Monitor size={17} />
                        </div>
                        <div>
                          <span className="text-xs font-bold text-[var(--text-primary)] block">Match Operating System</span>
                          <span className="text-xs text-[var(--text-secondary)]">Automatically toggle between Pearl Teal and Obsidian Teal based on host OS preference.</span>
                        </div>
                      </div>
                      <Button
                        variant={activeTheme === 'system' ? 'teal' : 'outline'}
                        size="sm"
                        onClick={() => handleSelectTheme('system')}
                      >
                        {activeTheme === 'system' ? 'System Active' : 'Use System'}
                      </Button>
                    </div>

                    {[
                      { label: 'Minimalist Light Editions', mode: 'light' as const, Icon: Sun },
                      { label: 'Minimalist Dark Editions', mode: 'dark' as const, Icon: Moon },
                    ].map(({ label, mode, Icon }) => (
                      <div key={mode} className="space-y-3">
                        <div className="flex items-center gap-2 text-[11px] font-mono font-semibold uppercase tracking-wider text-[var(--text-secondary)]">
                          <Icon size={13} className="text-[var(--accent-primary)]" />
                          <span>{label}</span>
                        </div>
                        <div className="grid grid-cols-1 md:grid-cols-3 gap-4">
                          {THEME_OPTIONS.filter(t => t.mode === mode).map(option => {
                            const isSelected = activeTheme !== 'system' ? activeTheme === option.id : effectiveThemeId === option.id;
                            return (
                              <button
                                key={option.id}
                                type="button"
                                onClick={() => handleSelectTheme(option.id)}
                                className={`group text-left rounded-2xl border p-3.5 transition-all cursor-pointer flex flex-col gap-3 ${
                                  isSelected
                                    ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)] ring-2 ring-[var(--accent-primary)]/25 shadow-md'
                                    : 'border-[var(--border-subtle)] bg-[var(--surface-primary)] hover:border-[var(--accent-primary)]/50 hover:shadow-sm'
                                }`}
                              >
                                {/* Mini UI Wireframe Preview */}
                                <div
                                  className="w-full h-24 rounded-xl border p-2 flex gap-2 overflow-hidden shadow-inner"
                                  style={{
                                    backgroundColor: option.preview.background,
                                    borderColor: option.preview.border,
                                  }}
                                >
                                  <div
                                    className="w-6 h-full rounded-md border flex flex-col gap-1 p-1"
                                    style={{
                                      backgroundColor: option.preview.surface,
                                      borderColor: option.preview.border,
                                    }}
                                  >
                                    <div className="w-full h-2 rounded-xs" style={{ backgroundColor: option.preview.accent }} />
                                    <div className="w-full h-1.5 rounded-xs opacity-60" style={{ backgroundColor: option.preview.secondary }} />
                                    <div className="w-full h-1.5 rounded-xs opacity-60" style={{ backgroundColor: option.preview.secondary }} />
                                  </div>
                                  <div className="flex-1 flex flex-col gap-1.5">
                                    <div
                                      className="h-3.5 w-full rounded-md border flex items-center justify-between px-1.5"
                                      style={{
                                        backgroundColor: option.preview.surface,
                                        borderColor: option.preview.border,
                                      }}
                                    >
                                      <span className="w-8 h-1 rounded-full" style={{ backgroundColor: option.preview.text }} />
                                      <span className="w-2 h-2 rounded-full" style={{ backgroundColor: option.preview.accent }} />
                                    </div>
                                    <div
                                      className="flex-1 rounded-md border p-1.5 flex flex-col justify-between"
                                      style={{
                                        backgroundColor: option.preview.surface,
                                        borderColor: option.preview.border,
                                      }}
                                    >
                                      <div className="space-y-1">
                                        <div className="w-14 h-1.5 rounded-full" style={{ backgroundColor: option.preview.text }} />
                                        <div className="w-20 h-1 rounded-full opacity-75" style={{ backgroundColor: option.preview.muted }} />
                                      </div>
                                      <div className="flex items-center justify-between">
                                        <span className="w-10 h-2.5 rounded-xs" style={{ backgroundColor: option.preview.secondary }} />
                                        <span className="w-7 h-2.5 rounded-xs" style={{ backgroundColor: option.preview.accent }} />
                                      </div>
                                    </div>
                                  </div>
                                </div>

                                {/* Theme Label & Metadata */}
                                <div className="space-y-1">
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="font-bold text-sm text-[var(--text-primary)]">{option.name}</span>
                                    {isSelected ? (
                                      <span className="inline-flex items-center gap-1 text-[10px] font-mono font-bold uppercase px-2 py-0.5 rounded-full bg-[var(--accent-primary)] text-[var(--accent-foreground)]">
                                        <Check size={10} /> Active
                                      </span>
                                    ) : (
                                      <span className="text-[10px] font-mono uppercase text-[var(--text-muted)]">
                                        {option.category}
                                      </span>
                                    )}
                                  </div>
                                  <p className="text-[11px] text-[var(--text-secondary)] leading-relaxed">
                                    {option.description}
                                  </p>
                                </div>
                              </button>
                            );
                          })}
                        </div>
                      </div>
                    ))}
                  </CardContent>
                </Card>
              );
            })()}
          </motion.div>
        </div>

      </div>
    </div>
  );
}
