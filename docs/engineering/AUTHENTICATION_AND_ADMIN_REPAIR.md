# Authentication & Administrator Repair

## Root cause of "login / admin not working"

The diagnosis in `SECURITY_AND_IDENTITY_AUDIT.md` comes from the user's own log.

1. **The desktop bundle pointed at a developer backend.** The bundle had `NEXT_PUBLIC_API_URL=http://127.0.0.1:8001` baked in. Its tokens were signed by the sidecar but checked by the dev server, which uses a different secret and a different database. That produced 55× 401 responses, then "email already registered", then re-registration. The log contains no `/auth/login` calls at all.
2. **No owner bootstrap.** Registration always produced role `user`, and admin status depended on which onboarding button was clicked first.
3. **The admin UI only hid links.**

## What changed

| Area | Change | File |
|---|---|---|
| Desktop backend URL | Inside Tauri only the sidecar port is used. The build strips `.env*` and **fails** if `127.0.0.1:8001` appears in the bundle | `frontend/src/lib/backendClient.ts`, `frontend/scripts/build-desktop.mjs` |
| Roles | `owner > admin > user`; `is_admin_role()` is used by all 28 former `role == "admin"` checks; RBAC gives `owner` the admin permissions | `core/auth/__init__.py`, `core/auth/rbac.py` |
| First run | `/auth/desktop/onboarding` is desktop-only and works only while zero real accounts exist (under a lock). It creates the **owner** and requires a password of ≥8 characters. After that it returns 409 and can never overwrite an account | `routes_desktop.py` |
| Password-less login | `/auth/desktop/quick-login` returns **410** and the button is removed | `routes_desktop.py`, `login/page.tsx` |
| Sessions | The JWT carries `sid`. Every request checks that session (not revoked, not expired, user active). Logout, revoke, password change, admin disable and admin reset take effect immediately. `/refresh` rotates the session. A 2FA ticket can no longer be used as an access token | `core/auth/__init__.py`, `routes_auth.py` |
| Token provisioning | Desktop never creates users from token claims. Web federation provisions role `user` only (it previously trusted the `role` claim) | `core/auth/__init__.py` |
| Secrets | Desktop and frozen builds refuse the hard-coded dev JWT secret. The session token moved from argv (visible in `ps`) to the `AGENTIX_SESSION_TOKEN` env var | `core/auth/__init__.py`, `lib.rs`, `desktop_entry.py` |
| Account management | `GET /api/v1/admin/users`, `PATCH /admin/users/{id}` (role user↔admin, enable/disable), `POST /admin/users/{id}/reset-password`, `POST /admin/users/{id}/revoke-sessions`. Only roles below your own can be managed, `owner` can never be granted, and you cannot disable or demote yourself | `routes_admin_users.py` |
| Self-service | `POST /auth/change-password` requires the current password and revokes other sessions | `routes_auth.py` |
| Admin-only policy | AI privacy mode, cloud fallback, endpoints, API keys and diagnostics require admin. Picking a model does not | `routes_platform.py`, `routes_desktop.py` |
| Recovery | `POST /auth/desktop/recovery/request` writes a one-time code (0600, 15 min) into the local Agentix config folder. `/recovery/complete` exchanges it for a new owner password and revokes the owner's sessions. Possession of the file proves control of this machine's Agentix data, so no default credential is needed | `routes_desktop.py`, login page |
| Web build | Removed the hard-coded demo admin passwords (`admin123`, `admin`, `admin123SuperSafe!`). `verifiedToken` is now verified against the backend `/auth/me`. Removed the `password + "12345!"` padding. Production refuses a missing or public `AUTH_SECRET` | `frontend/src/auth.config.ts` |
| Passwords | bcrypt input is truncated by **bytes** (no 500 on long multibyte passwords). Identical to before for ASCII, so existing hashes still verify | `core/auth/__init__.py` |

## Existing-account migration (`core/auth/identity_migration.py`)

Runs at startup and is idempotent. Before the first change it takes a consistent SQLite backup to `<data>/backups/pre-identity-migration-*.db`. Then it:

- normalises unknown role strings to `user`; no rows are removed;
- promotes exactly one owner: the oldest active admin, otherwise the oldest active real user;
- disables the dev demo admin (`default-user`, public password) outside development.

**What existing users will notice after upgrading**

- Every user signs in once more. Old tokens have no `sid`, so the desktop app rejects them.
- If the owner account was originally created through password-less onboarding, its password was a random value nobody knows. Use **"Forgot the owner password? Recover on this Mac"** on the login screen.
- No accounts, datasets or conversations are deleted.

## Tests

`backend/tests/test_auth_identity_v2.py` has 23 tests. **20 of them fail on the original code and all pass after the change.** They cover:

- the role from the client being ignored, and login with a wrong password;
- multibyte passwords;
- logout revocation, `sid` in the token, and sessionless tokens rejected on desktop;
- no provisioning from claims, and federation never granting admin;
- disabled users get 403, and password change revokes other sessions;
- onboarding returns 409 once accounts exist, the first run creates the owner, and a password is required;
- quick-login returns 410, and the bootstrap status is reported;
- owner recovery, including that a code works only once;
- admin role enforcement, admin disable and reset, owner protection, and the AI policy guard;
- the migration on a legacy schema: one owner, all rows kept, idempotent, and the no-admin fallback.

Two older tests in `test_phase2_desktop_auth_keychain.py` encoded the insecure behaviour (password-less onboarding over existing users, and an admin token from quick-login). They were updated to assert the new behaviour, not disabled.

**Status: PASS on the backend test suite. UNVERIFIED in the installed macOS app**, which needs a rebuilt DMG. See `MACOS_RELEASE_VERIFICATION.md`.
