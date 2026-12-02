'use client';

import { ensureDesktopReady, isDesktopApp } from './desktop';
import { getStoredDesktopJwt } from './desktopNextAuthShim';

let cachedToken: string | null = null;
let cachedTokenExpiresAt = 0;
let inFlightTokenPromise: Promise<string | null> | null = null;

/**
 * Resolves the FastAPI backend origin for browser-side or Tauri WebView calls.
 */
export function getClientBackendBase(): string {
  if (isDesktopApp()) {
    // Native app: ONLY the supervised sidecar. Never fall back to a configured
    // or conventional dev URL - an unknown port must surface as "engine
    // starting/offline", not silently route credentials to another process.
    const desktopPort = typeof window !== 'undefined' ? sessionStorage.getItem('agentix_desktop_port') : null;
    return desktopPort && parseInt(desktopPort, 10) > 0 ? `http://127.0.0.1:${desktopPort}` : '';
  }
  const configured = (process.env.NEXT_PUBLIC_API_URL || '').trim();
  if (configured) {
    return configured.replace(/\/api\/v1\/?$/, '').replace(/\/+$/, '');
  }
  if (typeof window !== 'undefined') {
    // Web dev convenience only (never reached inside the native app).
    const host = window.location.hostname;
    if (host === 'localhost' || host === '127.0.0.1') {
      const devPort = process.env.NEXT_PUBLIC_DEV_BACKEND_PORT || '8001';
      return `http://127.0.0.1:${devPort}`;
    }
  }
  return '';
}

export function clearBackendAuthToken(): void {
  cachedToken = null;
  cachedTokenExpiresAt = 0;
  inFlightTokenPromise = null;
}

export async function getBackendAuthToken(forceRefresh = false): Promise<string | null> {
  if (isDesktopApp()) {
    return getStoredDesktopJwt();
  }

  const now = Date.now();
  if (!forceRefresh && cachedToken && now < cachedTokenExpiresAt - 30_000) {
    return cachedToken;
  }

  if (!forceRefresh && inFlightTokenPromise) {
    return inFlightTokenPromise;
  }

  inFlightTokenPromise = (async () => {
    try {
      const res = await fetch('/api/auth/token', {
        method: 'GET',
        credentials: 'same-origin',
        cache: 'no-store',
      });
      if (!res.ok) {
        cachedToken = null;
        cachedTokenExpiresAt = 0;
        return null;
      }
      const data = await res.json();
      if (data?.token) {
        cachedToken = String(data.token);
        const ttlSec = typeof data.expiresIn === 'number' ? data.expiresIn : 3600;
        cachedTokenExpiresAt = Date.now() + ttlSec * 1000;
        return cachedToken;
      }
      return null;
    } catch {
      return null;
    } finally {
      inFlightTokenPromise = null;
    }
  })();

  return inFlightTokenPromise;
}

export async function getBackendAuthHeaders(
  extraHeaders: Record<string, string> = {}
): Promise<Record<string, string>> {
  let desktopInfo: Awaited<ReturnType<typeof ensureDesktopReady>> = null;
  if (isDesktopApp()) {
    desktopInfo = await ensureDesktopReady();
  }
  const token = await getBackendAuthToken();
  const desktopToken =
    desktopInfo?.token ||
    (typeof window !== 'undefined' ? sessionStorage.getItem('agentix_desktop_token') : null);

  return {
    ...extraHeaders,
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...(desktopToken ? { 'X-Agentix-Token': desktopToken } : {}),
  };
}

export async function backendUrl(path: string): Promise<string> {
  let desktopInfo: Awaited<ReturnType<typeof ensureDesktopReady>> = null;
  if (isDesktopApp()) {
    desktopInfo = await ensureDesktopReady();
  }
  const base =
    desktopInfo?.port && desktopInfo.port > 0
      ? `http://127.0.0.1:${desktopInfo.port}`
      : getClientBackendBase();
  if (isDesktopApp() && !base) {
    throw new Error(
      desktopInfo?.last_error || 'Local Agentix desktop engine is still starting or offline.'
    );
  }
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  return `${base}${normalizedPath}`;
}

export async function backendFetch(
  path: string,
  init: RequestInit = {}
): Promise<Response> {
  let desktopInfo: Awaited<ReturnType<typeof ensureDesktopReady>> = null;
  if (isDesktopApp()) {
    desktopInfo = await ensureDesktopReady();
  }

  const base =
    desktopInfo?.port && desktopInfo.port > 0
      ? `http://127.0.0.1:${desktopInfo.port}`
      : getClientBackendBase();
  if (isDesktopApp() && !base) {
    throw new Error(
      desktopInfo?.last_error || 'Local Agentix desktop engine is still starting or offline.'
    );
  }
  const normalizedPath = path.startsWith('/') ? path : `/${path}`;
  const url = `${base}${normalizedPath}`;

  const token = await getBackendAuthToken();
  const desktopToken =
    desktopInfo?.token ||
    (typeof window !== 'undefined' ? sessionStorage.getItem('agentix_desktop_token') : null);

  const headers = new Headers(init.headers);
  if (token && !headers.has('Authorization')) {
    headers.set('Authorization', `Bearer ${token}`);
  }
  if (desktopToken && !headers.has('X-Agentix-Token')) {
    headers.set('X-Agentix-Token', desktopToken);
  }

  const res = await fetch(url, { ...init, headers });
  if (res.status === 401 && token && !isDesktopApp()) {
    const refreshed = await getBackendAuthToken(true);
    if (refreshed && refreshed !== token) {
      const retryHeaders = new Headers(init.headers);
      retryHeaders.set('Authorization', `Bearer ${refreshed}`);
      if (desktopToken && !retryHeaders.has('X-Agentix-Token')) {
        retryHeaders.set('X-Agentix-Token', desktopToken);
      }
      return fetch(url, { ...init, headers: retryHeaders });
    }
  }
  return res;
}

/**
 * Unified helper for calls that hit Next.js `/api/...` routes on Web and
 * corresponding FastAPI endpoints on Desktop (e.g. profile, settings, dashboard, workspaces).
 */
const DESKTOP_API_ROUTE_MAP: Record<string, string> = {
  '/api/users/profile': '/api/v1/platform/users/profile',
  '/api/users/settings': '/api/v1/platform/users/settings',
  '/api/workspaces': '/api/v1/platform/workspaces',
  '/api/dashboard': '/api/v1/platform/desktop/dashboard',
  '/api/notifications': '/api/v1/platform/notifications',
  '/api/datasets': '/api/v1/platform/datasets',
  '/api/activity-logs': '/api/v1/platform/recent-activity',
  '/api/benchmark-stats': '/api/v1/platform/benchmark-stats',
  '/api/admin': '/api/v1/platform/admin/overview',
  '/api/auth/register': '/api/v1/auth/register',
};

export async function appApiFetch(path: string, init: RequestInit = {}): Promise<Response> {
  if (!isDesktopApp()) {
    return fetch(path, init);
  }
  const [pathname, query] = path.split('?');
  const mapped = DESKTOP_API_ROUTE_MAP[pathname] || pathname;
  const target = query ? `${mapped}?${query}` : mapped;
  return backendFetch(target, init);
}
