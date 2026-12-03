# Security Audit (post-remediation)

Pre-change findings: `SECURITY_AND_IDENTITY_AUDIT.md`. Remediation detail: `AUTHENTICATION_AND_ADMIN_REPAIR.md`.

## Closed

| Severity | Issue | Fix |
|---|---|---|
| Critical | Unauthenticated onboarding overwrote any account's password and bypassed 2FA | First-run only, desktop only, locked; 409 afterwards |
| Critical | A crafted `upload_id` (`.`, `""`, `C:\…`) made `rmtree` delete the shared upload folder (introduced mid-work and caught by the independent review before delivery) | Server-issued UUIDs only; must be a strict child of the upload root |
| Critical (web) | Hard-coded demo admin passwords; unverified `verifiedToken`; public fallback `AUTH_SECRET` | Removed / verified against the backend / refused in production |
| High | Password-less admin via quick-login | 410 |
| High | Logout and revocation ineffective (JWT not bound to a session) | `sid` binding; cut-off timestamp for sessionless web tokens |
| High | Users auto-created from token claims, trusting the role claim | Never on desktop; role always `user` on web |
| High | Session token visible in `ps` | Passed via env |
| High | 2FA ticket accepted as an access token | Rejected |
| High | Silent fallback to a dev backend on :8001 | Removed; the build guard fails on the literal |
| Medium | Any user could change the AI privacy policy, keys and diagnostics | Admin-only |
| Medium | Dev fallback secret usable in desktop or frozen builds | Refused |
| Medium | Owner recovery file briefly world-readable | `O_CREAT|O_EXCL` with mode 0600 |
| Low | bcrypt 5 raised on long multibyte passwords (500) | Byte truncation, same hashes as before |

## Open: owner action required

1. **Rotate** the secrets in `frontend/.env.production.local`: the `JWT_SECRET_KEY` and `AUTH_SECRET` that equal the public fallbacks, and the Neon Postgres password. The file is gitignored but on disk, and its values were public in the code.
2. Pipeline stage tracebacks are still returned to the job owner by `/jobs/{id}`. This is low risk on a single-user desktop; strip them for the web deployment.
3. The `/auth/*` rate limiter keys on a spoofable `X-Forwarded-For` header. This matters for web only.

**Verdict:** no known critical or high issue remains in the desktop code path. The web deployment needs item 1 before it can be considered secure.
