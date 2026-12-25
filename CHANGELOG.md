# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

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
