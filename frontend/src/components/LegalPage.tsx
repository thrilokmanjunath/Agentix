import Link from 'next/link';
import React from 'react';

/** Shared layout for the Privacy and Terms pages: readable column, plain type. */
export function LegalPage({ title, updated, children }: { title: string; updated: string; children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-[var(--background)] text-[var(--text-primary)]">
      <header className="border-b border-[var(--border-subtle)]">
        <div className="mx-auto flex h-14 max-w-3xl items-center justify-between px-6">
          <Link href="/" className="text-[15px] font-semibold tracking-tight">Agentix</Link>
          <nav className="flex gap-4 text-[13px] text-[var(--text-secondary)]" aria-label="Legal">
            <Link href="/privacy" className="hover:text-[var(--text-primary)]">Privacy</Link>
            <Link href="/terms" className="hover:text-[var(--text-primary)]">Terms</Link>
          </nav>
        </div>
      </header>
      <main className="mx-auto max-w-3xl px-6 py-12">
        <h1 className="text-3xl font-semibold tracking-tight">{title}</h1>
        <p className="mt-2 text-[13px] text-[var(--text-muted)]">Last updated {updated}</p>
        <div className="mt-8 flex flex-col gap-5 text-[15px] leading-relaxed text-[var(--text-secondary)] [&_h2]:mt-6 [&_h2]:text-lg [&_h2]:font-semibold [&_h2]:text-[var(--text-primary)] [&_ul]:list-disc [&_ul]:pl-5 [&_li]:mt-1">
          {children}
        </div>
      </main>
    </div>
  );
}
