'use client';

import {
  clearStoredDesktopSession,
  getStoredDesktopJwt,
  setStoredDesktopSession,
} from '@/lib/desktopNextAuthShim';
import { ensureDesktopReady } from '@/lib/desktop';
import { clearBackendAuthToken, getClientBackendBase } from '@/lib/backendClient';

export interface LoginResult {
  success: boolean;
  error?: string;
  redirectTo?: string;
  requires2fa?: boolean;
  ticket?: string;
  email?: string;
}

export interface TwoFactorSetupResult {
  success: boolean;
  error?: string;
  secret?: string;
  otpauth_uri?: string;
  qr_code?: string;
}

export interface TwoFactorConfirmResult {
  success: boolean;
  error?: string;
  backup_codes?: string[];
}

export interface SessionItem {
  id: string;
  ip_address?: string;
  user_agent?: string;
  device_type?: string;
  last_active?: string;
  created_at?: string;
}

async function desktopEndpoint(path: string): Promise<{ url: string; headers: Record<string, string> }> {
  const info = await ensureDesktopReady();
  const base = info?.port && info.port > 0 ? `http://127.0.0.1:${info.port}` : getClientBackendBase();
  if (!base) {
    throw new Error(
      info?.last_error || 'Local Agentix desktop engine is still starting. Please retry in a moment.'
    );
  }
  const deskTok =
    info?.token || (typeof window !== 'undefined' ? sessionStorage.getItem('agentix_desktop_token') || '' : '');
  const jwt = getStoredDesktopJwt();
  const headers: Record<string, string> = {};
  if (deskTok) headers['X-Agentix-Token'] = deskTok;
  if (jwt) headers['Authorization'] = `Bearer ${jwt}`;
  return { url: `${base}${path}`, headers };
}

/**
 * Owner recovery (desktop only). Step 1 writes a one-time code into the local
 * Agentix data folder; step 2 exchanges that code for a new owner password.
 * Reading the file requires access to this machine's Agentix data directory.
 */
export async function requestOwnerRecoveryAction(): Promise<{ success: boolean; location?: string; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/desktop/recovery/request');
    const res = await fetch(url, { method: 'POST', headers, cache: 'no-store' });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Recovery is unavailable.' };
    return { success: true, location: data.location };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Unable to reach local Agentix backend.' };
  }
}

export async function completeOwnerRecoveryAction(
  code: string,
  newPassword: string
): Promise<{ success: boolean; email?: string; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/desktop/recovery/complete');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: code.trim(), new_password: newPassword }),
      cache: 'no-store',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Invalid or expired recovery code.' };
    return { success: true, email: data.email };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Unable to reach local Agentix backend.' };
  }
}

export async function requestPasswordResetAction(
  emailInput: string
): Promise<{ success: boolean; message?: string; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/forgot-password');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ email: emailInput?.trim().toLowerCase() }),
      cache: 'no-store',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Password reset request failed.' };
    return {
      success: true,
      message: data?.message || 'If an account exists for that email address, reset instructions have been issued.',
    };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Unable to reach local Agentix backend.' };
  }
}

export async function completePasswordResetAction(
  token: string,
  newPassword: string
): Promise<{ success: boolean; message?: string; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/reset-password');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ token: token.trim(), new_password: newPassword }),
      cache: 'no-store',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Invalid or expired password reset token.' };
    return { success: true, message: data?.message || 'Password updated successfully.' };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Unable to reach local Agentix backend.' };
  }
}

export async function changePasswordAction(
  currentPassword: string,
  newPassword: string
): Promise<{ success: boolean; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/change-password');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ current_password: currentPassword, new_password: newPassword }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Password change failed.' };
    return { success: true };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Password change failed.' };
  }
}

export async function loginWithCredentials(
  emailInput: string,
  passwordInput: string,
  redirectToParam?: string | null,
  ..._extra: unknown[]
): Promise<LoginResult> {
  void _extra;
  const email = emailInput?.trim().toLowerCase();
  const password = passwordInput ?? '';
  if (!email || !password) {
    return { success: false, error: 'Please provide both email and password.' };
  }
  const targetRedirect = redirectToParam || '/dashboard';

  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/login');
    const res = await fetch(url, {
      method: 'POST',
      headers: {
        ...headers,
        'Content-Type': 'application/x-www-form-urlencoded',
      },
      body: new URLSearchParams({ username: email, password }),
      cache: 'no-store',
    });

    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return { success: false, error: data?.detail || 'Invalid credentials. Please verify your email and password.' };
    }

    if (data?.requires_2fa && data?.ticket) {
      return {
        success: true,
        requires2fa: true,
        ticket: data.ticket,
        email,
      };
    }

    if (data?.access_token && data?.user) {
      setStoredDesktopSession(data.access_token, {
        id: data.user.id,
        email: data.user.email,
        name: data.user.full_name || data.user.email.split('@')[0],
        role: (data.user.role || 'user').toUpperCase(),
      });
      return { success: true, redirectTo: targetRedirect };
    }
    return { success: false, error: 'Authentication response missing session token.' };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Unable to reach local Agentix backend.' };
  }
}

export async function verify2faChallenge(
  ticket: string,
  code: string,
  isBackup: boolean = false,
  redirectToParam?: string | null
): Promise<LoginResult> {
  const endpoint = isBackup ? '/api/v1/auth/2fa/backup' : '/api/v1/auth/2fa/challenge';
  const body = isBackup ? { ticket, backup_code: code } : { ticket, code };
  const targetRedirect = redirectToParam || '/dashboard';

  try {
    const { url, headers } = await desktopEndpoint(endpoint);
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
      cache: 'no-store',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return { success: false, error: data?.detail || 'Invalid verification code.' };
    }
    if (data?.access_token && data?.user) {
      setStoredDesktopSession(data.access_token, {
        id: data.user.id,
        email: data.user.email,
        name: data.user.full_name || data.user.email.split('@')[0],
        role: (data.user.role || 'user').toUpperCase(),
      });
      return { success: true, redirectTo: targetRedirect };
    }
    return { success: false, error: 'Missing session token after 2FA.' };
  } catch {
    return { success: false, error: 'Two-factor verification failed.' };
  }
}

export async function verifyGoogleOAuthAction(credential: string, redirectToParam?: string | null): Promise<LoginResult> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/google/verify');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ id_token: credential }),
      cache: 'no-store',
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) {
      return { success: false, error: data?.detail || 'Google verification failed.' };
    }
    if (data?.requires_2fa && data?.ticket) {
      return { success: true, requires2fa: true, ticket: data.ticket, email: data.email };
    }
    if (data?.access_token && data?.user) {
      setStoredDesktopSession(data.access_token, {
        id: data.user.id,
        email: data.user.email,
        name: data.user.full_name || data.user.email.split('@')[0],
        role: (data.user.role || 'user').toUpperCase(),
      });
      return { success: true, redirectTo: redirectToParam || '/dashboard' };
    }
    return { success: false, error: 'Missing token in response.' };
  } catch {
    return { success: false, error: 'Google verification unavailable offline.' };
  }
}

export async function setup2faAction(): Promise<TwoFactorSetupResult> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/2fa/setup');
    const res = await fetch(url, { method: 'POST', headers: { ...headers, 'Content-Type': 'application/json' } });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Failed to setup 2FA.' };
    return { success: true, secret: data.secret, otpauth_uri: data.otpauth_uri, qr_code: data.qr_code };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : '2FA setup error' };
  }
}

export async function confirm2faAction(code: string): Promise<TwoFactorConfirmResult> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/2fa/verify-setup');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ code: code.trim() }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Invalid verification code.' };
    return { success: true, backup_codes: data.backup_codes || [] };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Failed to confirm 2FA.' };
  }
}

export async function disable2faAction(password: string, code: string): Promise<{ success: boolean; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/2fa/disable');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ password, code: code.trim() }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Failed to disable 2FA.' };
    return { success: true };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Failed to disable 2FA.' };
  }
}

export async function fetchActiveSessionsAction(): Promise<{ success: boolean; sessions?: SessionItem[]; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/sessions');
    const res = await fetch(url, { method: 'GET', headers });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Failed to fetch sessions.' };
    return { success: true, sessions: data.sessions || [] };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Failed to fetch sessions.' };
  }
}

export async function revokeSessionAction(
  sessionId?: string,
  revokeAllOthers?: boolean
): Promise<{ success: boolean; error?: string }> {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/sessions/revoke');
    const res = await fetch(url, {
      method: 'POST',
      headers: { ...headers, 'Content-Type': 'application/json' },
      body: JSON.stringify({ session_id: sessionId, revoke_all_others: revokeAllOthers }),
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) return { success: false, error: data?.detail || 'Failed to revoke session.' };
    return { success: true };
  } catch (e: unknown) {
    return { success: false, error: e instanceof Error ? e.message : 'Failed to revoke session.' };
  }
}

export async function logoutAction() {
  try {
    const { url, headers } = await desktopEndpoint('/api/v1/auth/logout');
    await fetch(url, { method: 'POST', headers }).catch(() => {});
  } finally {
    clearStoredDesktopSession();
    clearBackendAuthToken();
    if (typeof window !== 'undefined') {
      window.location.href = '/login';
    }
  }
}
