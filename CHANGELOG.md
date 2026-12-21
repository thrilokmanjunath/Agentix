# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [1.3.0] - 2026-12-21
### Models, explanations and reports
- Candidates are ranked and the best model is chosen by cross-validated score on the training split; the hold-out split is only reported.
- Feature importance shows the method that was actually computed (TreeSHAP, LinearSHAP, built-in or permutation) and folds encoded columns back into their source column.
- One report builder feeds the Models page, the Reports page and the PDF, Markdown, JSON and CSV exports, so they always agree. Exported scores no longer show "N/A", and the CSV lists every model once.
- Numeric columns stored as text with blank cells are read as numbers, identifier columns are left out of modelling, and imputation and encoding are fitted on the training split only.
- A full pipeline run now records its model, so predictions work without a separate AutoML run, and the prediction form asks for the original columns.
- Stage memory and total run time are recorded.

### Data Dock
- Add up to 10 files at once; each uploads, resumes and processes with its own progress, cancel and retry.
- Step indicator, dataset table with confirmation before delete, and "Save and run again" after changing the column to predict.

### Security and access control
- Fixed the signed-in user being dropped before most routes ran (requests were handled as the shared guest account).
- Added permission checks to AutoML training, prediction, evaluations, tool execution, model discovery and connection tests.
- Per-account sign-in throttle after repeated failed passwords.
- `/auth/me` returns the role's permissions; the interface hides actions a role cannot take.

### Interface
- New visual system: IBM Plex Sans and Mono, Paper and Graphite themes, one accent colour, flat surfaces, small corners, focus outlines and reduced-motion support.
- Rewritten Overview, Data Dock, Models & explanations, Reports, login and public pages; grouped navigation.
- Removed unsupported claims and placeholder data from the admin and settings screens.
- Added Privacy and Terms pages.

## [1.2.0] - 2026-12-07
### Security & Access Control
- Enforced deny-by-default RBAC across all API endpoints and background worker dataset persistence.
- Eliminated upload session IDOR, cross-tenant `DataService` cache/DB leakage, and SSRF risks on model discovery/connection test endpoints.
- Separated Pro subscription entitlements (`entitlement_tier="pro"`) from administrative authority and added company registry validation/reconciliation with audit logging.
- Hardened Google OIDC `aud` verification (fail-closed), TOTP replay/rate-limit protection, active session revocation, and enumeration-resistant self-service password recovery.

### Retrieval & Document Intelligence
- Added structure-aware hierarchical chunking with section headings, header-retaining Markdown tables, content deduplication, and deterministic chunk IDs.
- Built unified hybrid retrieval combining SQLite FTS5 BM25, normalized dense embeddings, optional grounded-safe HyDE expansion, Reciprocal Rank Fusion (RRF), cross-signal reranking, and token-budgeted citations.
- Added multi-file batch upload (`POST /api/v1/documents/upload-batch`) with partial-failure isolation, per-batch status tracking, document reindexing, and clean artifact deletion.

### Desktop & Admin Console
- Fixed Admin Console 404 routes and replaced static fallbacks with live SQLite/host telemetry and Pro entitlement/audit management.
- Synchronized desktop sidecar, web download endpoints, and Tauri macOS/Windows packaging metadata to `1.2.0`.

## [0.4.0] - 2026-07-06
### Added
- **Strategy Intelligence Engine**: Added Procedural Memory.
- **Strategy Miner**: Identifies recurring patterns from episodic logs.
- **Strategy Learner**: Mathematically updates success/confidence bounds.
- **Agentix Brain**: Re-architected cognitive loop to integrate `Strategy Recall` and `Strategy Learning`.

## [0.3.0] - 2026-07-01
### Added
- **Episodic Memory System**: Deterministic fingerprinting and retrieval of past executions.
- **Deliberation Engine**: System 2 reasoning introduced before workflow generation.

## [0.2.0] - 2026-06-15
### Added
- Agent Orchestration Layer.
- Next.js Dashboard v2.

## [0.1.0] - 2026-05-01
### Added
- Initial Open Source Release.
- FastAPI backend foundation.
