"use client";

import React from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { ThemeToggle } from '@/components/ThemeToggle';
import DownloadButton from '@/components/DownloadButton';
import { AgentixLogo } from '@/components/AgentixLogo';
import { isDesktopApp } from '@/lib/desktop';

/*
 * Public page. Plain facts, real screenshots of the product, two actions.
 * Every claim here is something the app does and the MSc report measured.
 */

const STEPS = [
  {
    title: 'Add a file',
    body: 'CSV, Excel, JSON or Parquet, up to 10 GB by default. Uploads resume if your laptop sleeps.',
  },
  {
    title: 'Agentix works through it',
    body: 'Every row is profiled exactly. Models are compared with cross-validation on a disclosed sample, and the best one is explained with SHAP.',
  },
  {
    title: 'Read, ask, export',
    body: 'See what drives the prediction, try a row, ask the local assistant, and download the report as PDF, Markdown, JSON or CSV.',
  },
];

const FACTS = [
  ['Runs where', 'On your Mac or Windows PC. The engine listens only on this computer.'],
  ['AI assistant', 'A local model through Ollama. Cloud models are off unless you turn them on.'],
  ['Large files', 'A 5 GB, 80.8-million-row CSV processed in about two minutes on a 16 GB MacBook Air, with memory under 1.7 GB.'],
  ['Accounts', 'Seven roles, from owner to viewer. Every request is checked against the role.'],
];

export default function LandingPage() {
  const router = useRouter();
  React.useEffect(() => {
    if (isDesktopApp()) router.replace('/dashboard');
  }, [router]);

  return (
    <div className="min-h-screen bg-[var(--background)] text-[var(--text-primary)]">
      <header className="border-b border-[var(--border-subtle)]">
        <div className="mx-auto flex h-14 max-w-6xl items-center justify-between px-6">
          <Link href="/" className="flex items-center gap-2">
            <AgentixLogo size={20} variant="monochrome" />
            <span className="text-[15px] font-semibold tracking-tight">Agentix</span>
          </Link>
          <nav className="flex items-center gap-3" aria-label="Site">
            <a href="#how" className="hidden text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)] sm:block">How it works</a>
            <a href="#facts" className="hidden text-sm text-[var(--text-secondary)] hover:text-[var(--text-primary)] sm:block">Details</a>
            <ThemeToggle />
            <Link href="/login" className="inline-flex h-8 items-center rounded-md border border-[var(--border-strong)] px-3 text-[13px] font-medium hover:bg-[var(--surface-secondary)]">Sign in</Link>
          </nav>
        </div>
      </header>

      <main>
        <section className="mx-auto max-w-6xl px-6 pb-12 pt-16">
          <div className="max-w-2xl">
            <h1 className="text-4xl font-semibold leading-tight tracking-tight sm:text-[44px]">
              Analyse confidential data without uploading it anywhere.
            </h1>
            <p className="mt-4 text-lg leading-relaxed text-[var(--text-secondary)]">
              Agentix profiles a spreadsheet or a multi-gigabyte file, compares models, explains the best one and writes the report, all on your own computer.
            </p>
            <div className="mt-8 flex flex-wrap items-center gap-3">
              <DownloadButton />
              <Link href="/login" className="text-sm font-medium text-[var(--accent-primary)] underline-offset-4 hover:underline">or sign in to the web version</Link>
            </div>
          </div>
          <figure className="mt-12 overflow-hidden rounded-lg border border-[var(--border-subtle)]">
            <img src="/screens/models-and-explanations.png" alt="The Models and explanations screen for a customer churn file: best model, cross-validated score, and the columns that drive the prediction." className="w-full" width={1200} height={800} />
            <figcaption className="border-t border-[var(--border-subtle)] bg-[var(--surface-primary)] px-4 py-2 text-[13px] text-[var(--text-secondary)]">
              Models &amp; explanations for a 7,043-row churn file: five models compared, the best one explained by SHAP.
            </figcaption>
          </figure>
        </section>

        <section id="how" className="border-t border-[var(--border-subtle)] bg-[var(--surface-primary)]">
          <div className="mx-auto grid max-w-6xl gap-12 px-6 py-16 lg:grid-cols-[1fr_1.2fr]">
            <div>
              <h2 className="text-2xl font-semibold tracking-tight">How it works</h2>
              <ol className="mt-6 flex flex-col gap-6">
                {STEPS.map((s, i) => (
                  <li key={s.title} className="grid grid-cols-[28px_1fr] gap-3">
                    <span className="num flex h-7 w-7 items-center justify-center rounded-full border border-[var(--border-strong)] text-[13px] text-[var(--text-secondary)]">{i + 1}</span>
                    <div>
                      <h3 className="font-medium">{s.title}</h3>
                      <p className="mt-1 text-[15px] leading-relaxed text-[var(--text-secondary)]">{s.body}</p>
                    </div>
                  </li>
                ))}
              </ol>
            </div>
            <figure className="self-start overflow-hidden rounded-lg border border-[var(--border-subtle)]">
                <img src="/screens/data-dock.png" alt="The Data Dock after adding two files, both ready, with a button to open the results." className="w-full" width={1200} height={700} />
              <figcaption className="border-t border-[var(--border-subtle)] px-4 py-2 text-[13px] text-[var(--text-secondary)]">Two files added at once, both processed and ready.</figcaption>
            </figure>
          </div>
        </section>

        <section id="facts" className="mx-auto max-w-6xl px-6 py-16">
          <h2 className="text-2xl font-semibold tracking-tight">Details</h2>
          <dl className="mt-6 divide-y divide-[var(--border-subtle)] border-y border-[var(--border-subtle)]">
            {FACTS.map(([k, v]) => (
              <div key={k} className="grid gap-1 py-4 sm:grid-cols-[200px_1fr]">
                <dt className="font-medium">{k}</dt>
                <dd className="text-[15px] text-[var(--text-secondary)]">{v}</dd>
              </div>
            ))}
          </dl>
          <p className="mt-6 text-[13px] text-[var(--text-muted)]">
            Limits worth knowing: models are trained on a sample of up to 200,000 rows, processing needs free disk of about 2.5× the file, and the assistant answers questions but does not run tools on its own yet.
          </p>
        </section>
      </main>

      <footer className="border-t border-[var(--border-subtle)]">
        <div className="mx-auto flex max-w-6xl flex-wrap items-center justify-between gap-3 px-6 py-6 text-[13px] text-[var(--text-secondary)]">
          <span>Agentix</span>
          <nav className="flex gap-4" aria-label="Legal">
            <Link href="/privacy" className="hover:text-[var(--text-primary)]">Privacy</Link>
            <Link href="/terms" className="hover:text-[var(--text-primary)]">Terms</Link>
          </nav>
        </div>
      </footer>
    </div>
  );
}
