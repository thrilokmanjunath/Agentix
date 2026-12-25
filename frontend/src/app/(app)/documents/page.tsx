'use client';

import React, { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  CheckCircle2,
  Download,
  FileSearch,
  FileText,
  Loader2,
  Search,
  Sparkles,
  Table as TableIcon,
  Trash2,
  Upload,
  XCircle,
} from 'lucide-react';
import { backendFetch } from '@/lib/backendClient';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/Card';
import { Badge } from '@/components/ui/Badge';
import { Button } from '@/components/ui/Button';

const STAGE_ORDER = [
  { key: 'upload', label: '1. Upload & Hash' },
  { key: 'classify', label: '2. Classify' },
  { key: 'extract', label: '3. Extract / OCR' },
  { key: 'layout', label: '4. Layout & Tables' },
  { key: 'normalize', label: '5. Normalize' },
  { key: 'verify', label: '6. Verify Quality' },
  { key: 'index', label: '7. Index FTS5' },
  { key: 'report', label: '8. Artifacts' },
];

export default function DocumentsIntelligencePage() {
  const [documents, setDocuments] = useState<any[]>([]);
  const [selectedDocId, setSelectedDocId] = useState<string | null>(null);
  const [detail, setDetail] = useState<any | null>(null);
  const [activeTab, setActiveTab] = useState<'pages' | 'tables' | 'qa'>('pages');
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);

  const [searchQuery, setSearchQuery] = useState('');
  const [searchHits, setSearchHits] = useState<any[]>([]);
  const [searching, setSearching] = useState(false);

  const [askQuestion, setAskQuestion] = useState('');
  const [askAnswer, setAskAnswer] = useState<{ answer: string; citations: any[] } | null>(null);
  const [asking, setAsking] = useState(false);

  const inputRef = useRef<HTMLInputElement>(null);

  const fetchDocuments = useCallback(async () => {
    try {
      const res = await backendFetch('/api/v1/documents');
      if (res.ok) {
        const json = await res.json();
        const docs = json?.data?.documents || [];
        setDocuments(docs);
        setLoadError(null);
        if (!selectedDocId && docs.length > 0) {
          setSelectedDocId(docs[0].id);
        }
      } else {
        const errJson = await res.json().catch(() => ({}));
        setLoadError(errJson?.detail || `Failed to load documents (HTTP ${res.status}).`);
      }
    } catch (err) {
      const msg = err instanceof Error ? err.message : 'Unable to reach document backend.';
      setLoadError(
        msg === 'Load failed'
          ? 'Unable to connect to local Agentix document service. Please verify the local engine is running and retry.'
          : msg
      );
    }
  }, [selectedDocId]);

  const fetchDetail = useCallback(async (docId: string) => {
    try {
      const res = await backendFetch(`/api/v1/documents/${docId}`);
      if (res.ok) {
        const json = await res.json();
        setDetail(json?.data || null);
      }
    } catch {
      // ignore transient poll failures
    }
  }, []);

  useEffect(() => {
    fetchDocuments();
  }, [fetchDocuments]);

  useEffect(() => {
    if (selectedDocId) {
      fetchDetail(selectedDocId);
    } else {
      setDetail(null);
    }
  }, [selectedDocId, fetchDetail]);

  // Poll active running/queued document jobs cleanly
  useEffect(() => {
    const hasRunning = documents.some((d) => d.status === 'queued' || d.status === 'running');
    if (!hasRunning && detail?.status !== 'queued' && detail?.status !== 'running') return;
    const t = setInterval(() => {
      fetchDocuments();
      if (selectedDocId) fetchDetail(selectedDocId);
    }, 1200);
    return () => clearInterval(t);
  }, [documents, detail?.status, selectedDocId, fetchDocuments, fetchDetail]);

  const handleUploadFiles = async (files: FileList | File[]) => {
    const list = Array.from(files || []);
    if (!list.length) return;
    setUploading(true);
    setUploadError(null);
    try {
      for (const file of list) {
        const fd = new FormData();
        fd.append('file', file);
        const res = await backendFetch('/api/v1/documents/upload', {
          method: 'POST',
          body: fd,
        });
        const json = await res.json().catch(() => ({}));
        if (!res.ok) {
          setUploadError(json?.detail || `Failed to ingest ${file.name}`);
        } else if (json?.data?.id) {
          setSelectedDocId(json.data.id);
        }
      }
      await fetchDocuments();
    } catch (err) {
      const rawMsg = err instanceof Error ? err.message : 'Document upload failed.';
      setUploadError(
        rawMsg === 'Load failed'
          ? 'Unable to reach local Agentix backend while uploading document. Please ensure the desktop backend is running and retry.'
          : rawMsg
      );
    } finally {
      setUploading(false);
    }
  };

  const handleCancelJob = async (docId: string) => {
    await backendFetch(`/api/v1/documents/${docId}/cancel`, { method: 'POST' });
    await fetchDocuments();
    await fetchDetail(docId);
  };

  const handleDeleteDoc = async (docId: string) => {
    const res = await backendFetch(`/api/v1/documents/${docId}`, { method: 'DELETE' });
    if (res.ok) {
      setDocuments((prev) => prev.filter((d) => d.id !== docId));
      if (selectedDocId === docId) {
        setSelectedDocId(null);
        setDetail(null);
      }
    }
  };

  const handleExport = async (fmt: 'json' | 'markdown' | 'csv' | 'pdf') => {
    if (!detail?.id) return;
    const res = await backendFetch(`/api/v1/documents/${detail.id}/export?format=${fmt}`);
    if (!res.ok) return;
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    const ext = fmt === 'markdown' ? 'md' : fmt;
    a.href = url;
    a.download = `${detail.filename.replace(/\.[^.]+$/, '')}_report.${ext}`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    URL.revokeObjectURL(url);
  };

  const handleSearchChunks = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!searchQuery.trim()) return;
    setSearching(true);
    try {
      const res = await backendFetch('/api/v1/documents/search', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: searchQuery.trim(),
          document_ids: detail?.id ? [detail.id] : undefined,
        }),
      });
      if (res.ok) {
        const json = await res.json();
        setSearchHits(json?.data?.results || []);
      }
    } finally {
      setSearching(false);
    }
  };

  const handleAskDocument = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!askQuestion.trim()) return;
    setAsking(true);
    try {
      const res = await backendFetch('/api/v1/documents/ask', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          query: askQuestion.trim(),
          document_ids: detail?.id ? [detail.id] : undefined,
        }),
      });
      if (res.ok) {
        const json = await res.json();
        setAskAnswer(json?.data || null);
      }
    } finally {
      setAsking(false);
    }
  };

  const pages: any[] = detail?.normalized?.pages || [];
  const tables: any[] = detail?.normalized?.tables || [];
  const warnings: string[] = detail?.warnings || [];

  return (
    <div className="p-4 md:p-8 max-w-7xl mx-auto space-y-6 pb-16">
      <div className="flex flex-col md:flex-row md:items-end justify-between gap-4 border-b border-[var(--border-subtle)] pb-5">
        <div>
          <div className="flex items-center gap-2 mb-2">
            <Badge variant="teal">
              <FileSearch className="w-3 h-3 mr-1" />
              PADDLEOCR DOCUMENT ENGINE
            </Badge>
          </div>
          <h1 className="text-2xl md:text-3xl font-extrabold tracking-tight text-[var(--text-primary)]">
            Document Intelligence &amp; OCR Pipeline
          </h1>
          <p className="text-sm text-[var(--text-secondary)] mt-1">
            Ingest digital &amp; scanned PDFs, images (PNG/JPG/WebP), DOCX, PPTX, XLSX, CSV, and TXT locally with page-anchored FTS5 indexing and citations.
          </p>
        </div>
        <div className="flex items-center gap-2">
          <input
            ref={inputRef}
            type="file"
            multiple
            className="hidden"
            accept=".pdf,.png,.jpg,.jpeg,.webp,.txt,.csv,.xlsx,.docx,.pptx"
            onChange={(e) => {
              if (e.target.files?.length) handleUploadFiles(e.target.files);
              e.target.value = '';
            }}
          />
          <Button
            variant="primary"
            size="sm"
            isLoading={uploading}
            leftIcon={<Upload size={14} />}
            onClick={() => inputRef.current?.click()}
          >
            Ingest Documents
          </Button>
        </div>
      </div>

      {/* Drag & Drop Dropzone */}
      <div
        onDragOver={(e) => {
          e.preventDefault();
          setDragging(true);
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(e) => {
          e.preventDefault();
          setDragging(false);
          if (e.dataTransfer.files?.length) handleUploadFiles(e.dataTransfer.files);
        }}
        onClick={() => inputRef.current?.click()}
        className={`p-5 rounded-2xl border-2 border-dashed transition-all cursor-pointer flex items-center justify-between gap-4 ${
          dragging
            ? 'border-[var(--accent-primary)] bg-[var(--accent-soft-alpha)]'
            : 'border-[var(--border-subtle)] bg-[var(--surface-primary)] hover:border-[var(--border-strong)]'
        }`}
      >
        <div className="flex items-center gap-3 text-xs">
          <div className="w-10 h-10 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] flex items-center justify-center">
            {uploading ? <Loader2 size={18} className="animate-spin" /> : <Upload size={18} />}
          </div>
          <div>
            <div className="font-semibold text-[var(--text-primary)]">
              Drop PDF, PNG, JPG, WebP, DOCX, PPTX, XLSX, CSV, or TXT files here
            </div>
            <div className="text-[11px] text-[var(--text-secondary)]">
              Runs locally via PyMuPDF + PaddleOCR + PPStructureV3 + SQLite FTS5 indexing (zero external cloud transmission).
            </div>
          </div>
        </div>
      </div>

      {(uploadError || loadError) && (
        <div className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-xs text-red-600 dark:text-red-400 flex items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <AlertTriangle size={14} className="shrink-0" />
            <span>{uploadError || loadError}</span>
          </div>
          <Button
            variant="outline"
            size="sm"
            onClick={() => {
              setUploadError(null);
              setLoadError(null);
              fetchDocuments();
            }}
          >
            Retry
          </Button>
        </div>
      )}

      <div className="grid grid-cols-1 lg:grid-cols-12 gap-6">
        {/* Left List: Documents */}
        <div className="lg:col-span-4 space-y-3">
          <Card variant="elevated">
            <CardHeader>
              <CardTitle className="text-sm">Ingested Documents ({documents.length})</CardTitle>
            </CardHeader>
            <CardContent className="p-0">
              {documents.length === 0 ? (
                <div className="p-6 text-center text-xs text-[var(--text-secondary)]">
                  No documents ingested yet. Upload a PDF, screenshot, or Office file to run the 8-stage pipeline.
                </div>
              ) : (
                <div className="divide-y divide-[var(--border-subtle)] max-h-[580px] overflow-y-auto">
                  {documents.map((d) => {
                    const isSelected = d.id === selectedDocId;
                    const job = d.job;
                    return (
                      <div
                        key={d.id}
                        onClick={() => setSelectedDocId(d.id)}
                        className={`p-3.5 cursor-pointer transition-colors ${
                          isSelected ? 'bg-[var(--surface-secondary)]' : 'hover:bg-[var(--surface-hover)]/40'
                        }`}
                      >
                        <div className="flex items-start justify-between gap-2">
                          <div className="min-w-0">
                            <div className="text-xs font-semibold text-[var(--text-primary)] truncate flex items-center gap-1.5">
                              <FileText size={13} className="shrink-0" />
                              <span className="truncate">{d.filename}</span>
                            </div>
                            <div className="text-[10px] font-mono text-[var(--text-secondary)] mt-1">
                              {d.classification} &bull; {d.page_count || 0}p &bull; {d.word_count || 0} words
                            </div>
                          </div>
                          <div className="flex items-center gap-1 shrink-0">
                            {(d.status === 'running' || d.status === 'queued') && (
                              <button
                                type="button"
                                onClick={(e) => {
                                  e.stopPropagation();
                                  handleCancelJob(d.id);
                                }}
                                title="Cancel job"
                                className="p-1 rounded hover:bg-amber-500/20 text-amber-600"
                              >
                                <XCircle size={13} />
                              </button>
                            )}
                            <button
                              type="button"
                              onClick={(e) => {
                                e.stopPropagation();
                                handleDeleteDoc(d.id);
                              }}
                              title="Delete document"
                              className="p-1 rounded hover:bg-red-500/15 text-[var(--text-secondary)] hover:text-red-500"
                            >
                              <Trash2 size={13} />
                            </button>
                          </div>
                        </div>

                        <div className="mt-2 flex items-center justify-between text-[10px] font-mono">
                          <span
                            className={
                              d.status === 'completed'
                                ? 'text-emerald-600 dark:text-emerald-400'
                                : d.status === 'failed'
                                ? 'text-red-500'
                                : 'text-[var(--accent-primary)]'
                            }
                          >
                            {d.status.toUpperCase()}
                            {job && (d.status === 'running' || d.status === 'queued') ? ` (${job.progress}%)` : ''}
                          </span>
                          <span>{d.extraction_method || ''}</span>
                        </div>
                      </div>
                    );
                  })}
                </div>
              )}
            </CardContent>
          </Card>
        </div>

        {/* Right Detail Panel */}
        <div className="lg:col-span-8 space-y-5">
          {!detail ? (
            <Card variant="elevated">
              <CardContent className="p-12 text-center text-xs text-[var(--text-secondary)]">
                Select an ingested document on the left or upload a new file to inspect pages, OCR confidence, tables, and grounded Q&amp;A.
              </CardContent>
            </Card>
          ) : (
            <>
              {/* Summary + 8-stage Stepper */}
              <Card variant="elevated">
                <CardHeader>
                  <div className="flex flex-wrap items-center justify-between gap-3">
                    <div>
                      <CardTitle className="text-base">{detail.filename}</CardTitle>
                      <p className="text-[11px] font-mono text-[var(--text-secondary)] mt-1">
                        {detail.classification} &bull; {detail.extraction_method || 'pending'} &bull;{' '}
                        {detail.page_count} pages &bull; {detail.word_count} words &bull; {detail.table_count} tables
                        {typeof detail.confidence_avg === 'number' && detail.confidence_avg > 0
                          ? ` • OCR Confidence ${(detail.confidence_avg * 100).toFixed(1)}%`
                          : ''}
                      </p>
                    </div>
                    <div className="flex flex-wrap items-center gap-1.5">
                      {(['json', 'markdown', 'csv', 'pdf'] as const).map((fmt) => (
                        <Button
                          key={fmt}
                          variant="outline"
                          size="sm"
                          leftIcon={<Download size={12} />}
                          onClick={() => handleExport(fmt)}
                        >
                          {fmt.toUpperCase()}
                        </Button>
                      ))}
                    </div>
                  </div>
                </CardHeader>
                <CardContent className="space-y-4">
                  <div className="grid grid-cols-2 sm:grid-cols-4 gap-2">
                    {STAGE_ORDER.map((st, idx) => {
                      const currentIdx = detail.job?.stage_index || 1;
                      const done = detail.status === 'completed' || idx + 1 < currentIdx;
                      const active = (detail.status === 'running' || detail.status === 'queued') && idx + 1 === currentIdx;
                      return (
                        <div
                          key={st.key}
                          className={`p-2 rounded-lg border text-[11px] font-mono flex items-center gap-1.5 ${
                            done
                              ? 'bg-emerald-500/10 border-emerald-500/25 text-emerald-700 dark:text-emerald-300'
                              : active
                              ? 'bg-[var(--accent-soft-alpha)] border-[var(--accent-primary)] text-[var(--text-primary)]'
                              : 'bg-[var(--surface-secondary)]/50 border-[var(--border-subtle)] text-[var(--text-secondary)]'
                          }`}
                        >
                          {done ? (
                            <CheckCircle2 size={12} className="shrink-0" />
                          ) : active ? (
                            <Loader2 size={12} className="animate-spin shrink-0" />
                          ) : null}
                          <span className="truncate">{st.label}</span>
                        </div>
                      );
                    })}
                  </div>

                  {detail.error_message && (
                    <div className="p-3 rounded-xl bg-red-500/10 border border-red-500/20 text-xs text-red-600 dark:text-red-400">
                      {detail.error_message}
                    </div>
                  )}

                  {warnings.length > 0 && (
                    <div className="p-3 rounded-xl bg-amber-500/10 border border-amber-500/20 text-xs text-amber-800 dark:text-amber-300 space-y-1">
                      <div className="font-semibold flex items-center gap-1.5">
                        <AlertTriangle size={13} /> Quality Warnings
                      </div>
                      {warnings.map((w, i) => (
                        <div key={i} className="text-[11px]">
                          &bull; {w}
                        </div>
                      ))}
                    </div>
                  )}
                </CardContent>
              </Card>

              {/* Content Tabs */}
              <div className="flex items-center gap-2 border-b border-[var(--border-subtle)] pb-2">
                {[
                  { id: 'pages' as const, label: `Extracted Text (${pages.length}p)` },
                  { id: 'tables' as const, label: `Tables (${tables.length})` },
                  { id: 'qa' as const, label: 'Search & Grounded Q&A' },
                ].map((t) => (
                  <button
                    key={t.id}
                    type="button"
                    onClick={() => setActiveTab(t.id)}
                    className={`px-3 py-1.5 rounded-lg text-xs font-medium transition-colors ${
                      activeTab === t.id
                        ? 'bg-[var(--accent-primary)] text-[var(--accent-foreground)]'
                        : 'text-[var(--text-secondary)] hover:bg-[var(--surface-secondary)]'
                    }`}
                  >
                    {t.label}
                  </button>
                ))}
              </div>

              {activeTab === 'pages' && (
                <div className="space-y-3">
                  {pages.length === 0 ? (
                    <div className="p-6 text-xs text-[var(--text-secondary)] bg-[var(--surface-primary)] rounded-xl border border-[var(--border-subtle)]">
                      No page text available yet.
                    </div>
                  ) : (
                    pages.map((p, idx) => (
                      <Card key={idx} variant="elevated">
                        <CardHeader className="py-3">
                          <div className="flex items-center justify-between text-xs">
                            <span className="font-semibold text-[var(--text-primary)]">
                              Page {p.page_number} {p.section ? `• ${p.section}` : ''}
                            </span>
                            <span className="font-mono text-[11px] text-[var(--text-secondary)]">
                              {p.method}
                              {typeof p.confidence === 'number' ? ` • ${(p.confidence * 100).toFixed(1)}% conf` : ''}
                            </span>
                          </div>
                        </CardHeader>
                        <CardContent>
                          <pre className="whitespace-pre-wrap font-mono text-xs text-[var(--text-primary)] leading-relaxed max-h-80 overflow-y-auto">
                            {p.text || '[No legible text on page]'}
                          </pre>
                        </CardContent>
                      </Card>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'tables' && (
                <div className="space-y-3">
                  {tables.length === 0 ? (
                    <div className="p-6 text-xs text-[var(--text-secondary)] bg-[var(--surface-primary)] rounded-xl border border-[var(--border-subtle)]">
                      No structured tables detected in this document.
                    </div>
                  ) : (
                    tables.map((t, idx) => (
                      <Card key={idx} variant="elevated">
                        <CardHeader className="py-3">
                          <CardTitle className="text-xs flex items-center gap-2">
                            <TableIcon size={14} /> Table #{idx + 1} (Page {t.page || 1})
                          </CardTitle>
                        </CardHeader>
                        <CardContent className="overflow-x-auto text-xs">
                          {Array.isArray(t.rows) ? (
                            <table className="w-full border-collapse text-left font-mono text-[11px]">
                              <tbody>
                                {t.rows.slice(0, 30).map((row: any[], rIdx: number) => (
                                  <tr key={rIdx} className={rIdx === 0 ? 'bg-[var(--surface-secondary)] font-bold' : 'border-t border-[var(--border-subtle)]'}>
                                    {row.map((cell, cIdx) => (
                                      <td key={cIdx} className="p-2 border-r border-[var(--border-subtle)] last:border-r-0">
                                        {String(cell)}
                                      </td>
                                    ))}
                                  </tr>
                                ))}
                              </tbody>
                            </table>
                          ) : (
                            <pre className="font-mono text-[11px] whitespace-pre-wrap">{t.html || JSON.stringify(t)}</pre>
                          )}
                        </CardContent>
                      </Card>
                    ))
                  )}
                </div>
              )}

              {activeTab === 'qa' && (
                <div className="space-y-4">
                  {/* Search Chunks */}
                  <Card variant="elevated">
                    <CardHeader>
                      <CardTitle className="text-xs flex items-center gap-2">
                        <Search size={14} /> Full-Text Search (SQLite FTS5)
                      </CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      <form onSubmit={handleSearchChunks} className="flex gap-2">
                        <input
                          value={searchQuery}
                          onChange={(e) => setSearchQuery(e.target.value)}
                          placeholder="Search keywords or exact values..."
                          className="flex-1 px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] text-xs"
                        />
                        <Button type="submit" variant="outline" size="sm" isLoading={searching}>
                          Search
                        </Button>
                      </form>
                      {searchHits.length > 0 && (
                        <div className="space-y-2">
                          {searchHits.map((h, i) => (
                            <div key={i} className="p-3 rounded-xl bg-[var(--surface-secondary)]/60 border border-[var(--border-subtle)] text-xs space-y-1">
                              <div className="font-mono text-[10px] text-[var(--accent-primary)]">
                                {h.filename} &bull; Page {h.page}
                              </div>
                              <p className="text-[var(--text-primary)] whitespace-pre-wrap">{h.snippet}</p>
                            </div>
                          ))}
                        </div>
                      )}
                    </CardContent>
                  </Card>

                  {/* Grounded Q&A */}
                  <Card variant="elevated">
                    <CardHeader>
                      <CardTitle className="text-xs flex items-center gap-2">
                        <Sparkles size={14} /> Ask Grounded Question with Citations
                      </CardTitle>
                    </CardHeader>
                    <CardContent className="space-y-3">
                      <form onSubmit={handleAskDocument} className="flex gap-2">
                        <input
                          value={askQuestion}
                          onChange={(e) => setAskQuestion(e.target.value)}
                          placeholder="Ask a question grounded on extracted document text..."
                          className="flex-1 px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] text-xs"
                        />
                        <Button type="submit" variant="primary" size="sm" isLoading={asking}>
                          Ask
                        </Button>
                      </form>
                      {askAnswer && (
                        <div className="p-4 rounded-xl bg-[var(--surface-secondary)]/60 border border-[var(--border-subtle)] space-y-3 text-xs">
                          <div className="whitespace-pre-wrap text-[var(--text-primary)] leading-relaxed">
                            {askAnswer.answer}
                          </div>
                          {askAnswer.citations && askAnswer.citations.length > 0 && (
                            <div className="flex flex-wrap gap-1.5 pt-2 border-t border-[var(--border-subtle)]">
                              {askAnswer.citations.map((c: any, idx: number) => (
                                <span
                                  key={idx}
                                  className="px-2 py-0.5 rounded bg-[var(--surface-primary)] border border-[var(--border-subtle)] font-mono text-[10px]"
                                >
                                  {c.filename} &bull; p.{c.page}
                                </span>
                              ))}
                            </div>
                          )}
                        </div>
                      )}
                    </CardContent>
                  </Card>
                </div>
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
