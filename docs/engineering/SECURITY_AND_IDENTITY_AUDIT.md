# Security & Identity Audit

Scope: desktop sidecar auth (FastAPI), desktop frontend, web build (NextAuth/Prisma), secrets, local attack surface. Evidence references are to `main@2cd4ab8`.

## Why login and admin "don't work" (root cause, ranked by evidence)

1. **Wrong backend.** `frontend/.env` and `.env.local` contain `NEXT_PUBLIC_API_URL=http://127.0.0.1:8001/api/v1`. `scripts/build-desktop.mjs` does not exclude `.env*`, so Next inlines it into the static export. `getClientBackendBase()` (`src/lib/backendClient.ts:13-17`) returns that value first, and the desktop guard `if (isDesktopApp() && !base) throw …` can therefore never fire. Whenever the Tauri bridge has no live port (startup race, restart, crash) the WebView silently talks to whatever listens on :8001. The user's log is exactly that: WKWebView user agent, uvicorn on :8001, a token-less dev backend using the 29-byte fallback secret and a different DB → stored JWT rejected (55× 401) → client clears session → user tries to register again → "Email already registered" (400). There are **no** `/auth/login` calls in the 70-minute log.
2. **No owner/admin bootstrap.** `/auth/register` always sets `role="user"`; becoming admin depends on which onboarding button was pressed first. The README's `admin@agentix.com / admin123` is only seeded in development, so it always fails in the shipped app.
3. **Admin UI only hides links.** Desktop build deletes `middleware.ts`; most admin pages call non-admin endpoints; inconsistent 403s.

Ruled out: bcrypt/passlib breakage, per-launch secret regeneration, schema drift, form encoding.

## Findings by severity

| Sev | Finding | Location |
|---|---|---|
| Critical | Onboarding resets any existing account's password with no auth and returns a JWT (bypasses 2FA); new users may self-assign admin | `routes_desktop.py:136-170` |
| Critical | Web: hard-coded admin passwords (`admin123`, `admin`, `admin123SuperSafe!`), `verifiedToken` never checked, publicly known fallback secrets | `auth.config.ts:83-123,207`; `core/auth/__init__.py:23`; `backendJwt.ts:21` |
| Critical (owner action) | `frontend/.env.production.local` holds the fallback JWT/AUTH secrets and live Postgres credentials (gitignored, on disk) | rotate |
| High | Quick-login issues an admin JWT with no credential | `routes_desktop.py` quick-login; `login/page.tsx:293-302` |
| High | JWT not bound to a session → logout/revoke ineffective; 7-day lifetime; `/refresh` forever | `routes_auth.py:129`, `auth/__init__.py:25` |
| High | Users auto-created from any validly signed JWT, role taken from claims | `auth/__init__.py:98-120` |
| High | Session token passed on the sidecar command line (visible in `ps`) | `lib.rs:205-210` |
| Medium | Dev default: missing token ⇒ treated as `admin@agentix.com`; seeds `admin123` | `auth/__init__.py:61-82`, `database.py:115-135` |
| Medium | Any authenticated user can change AI policy / keys / diagnostics | `routes_platform.py:2032,2071,2095`; `routes_desktop.py:643` |
| Medium | Stage tracebacks returned to clients | `orchestrator.py:158`, `/jobs/{id}` |
| Medium | Tests run with an admin override and share the repo DB | `tests/conftest.py` |
| Low | Password truncated by characters not bytes (bcrypt 5 raises on >72 bytes) | `auth/__init__.py:28-39` |
| Low | Inactive user → 400 instead of 403 | `auth/__init__.py:121` |

## Target identity model

* Roles: `owner` (exactly one, cannot be demoted/disabled by others) > `admin` > `user`; `guest` internal only.
* First run: `/auth/desktop/onboarding` works only while zero real users exist; creates the owner. Afterwards: 409.
* Tokens: access JWT includes `sid`; every request checks the `user_sessions` row (not revoked, not expired, user active). Logout/revoke/password change revoke immediately.
* No auto-creation of users from tokens. No hard-coded secret fallback in desktop/frozen mode.
* Admin API: `GET /api/v1/admin/users`, `PATCH /admin/users/{id}` (role, is_active), `POST /admin/users/{id}/reset-password`; self: `POST /auth/change-password`, `GET/POST /auth/sessions…` (existing).
* Recovery: documented CLI `python -m core.auth.recover --email … ` run locally by the machine owner (requires filesystem access to the data dir — same trust level as the DB file itself).
* Migration: back up DB → add nothing destructive → normalise roles → promote one owner → deactivate `default-user` placeholder. Idempotent.
