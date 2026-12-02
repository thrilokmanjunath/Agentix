'use client';

import React, { createContext, useCallback, useContext, useEffect, useState } from 'react';
import { getClientBackendBase } from './backendClient';
import { ensureDesktopReady } from './desktop';

export interface DesktopSessionUser {
  id: string;
  email: string;
  name?: string | null;
  role?: string;
}

export interface DesktopSession {
  user: DesktopSessionUser;
  backendAccessToken?: string;
}

interface DesktopAuthContextValue {
  data: DesktopSession | null;
  status: 'loading' | 'authenticated' | 'unauthenticated';
  update: () => Promise<DesktopSession | null>;
}

const DesktopAuthContext = createContext<DesktopAuthContextValue>({
  data: null,
  status: 'loading',
  update: async () => null,
});

export const DESKTOP_JWT_KEY = 'agentix_desktop_jwt';
export const DESKTOP_USER_KEY = 'agentix_desktop_user';

export function getStoredDesktopJwt(): string | null {
  if (typeof window === 'undefined') return null;
  return localStorage.getItem(DESKTOP_JWT_KEY) || sessionStorage.getItem(DESKTOP_JWT_KEY);
}

export function setStoredDesktopSession(token: string, user: DesktopSessionUser): void {
  if (typeof window === 'undefined') return;
  localStorage.setItem(DESKTOP_JWT_KEY, token);
  localStorage.setItem(DESKTOP_USER_KEY, JSON.stringify(user));
  window.dispatchEvent(new Event('agentix-desktop-auth-changed'));
}

export function clearStoredDesktopSession(): void {
  if (typeof window === 'undefined') return;
  localStorage.removeItem(DESKTOP_JWT_KEY);
  localStorage.removeItem(DESKTOP_USER_KEY);
  sessionStorage.removeItem(DESKTOP_JWT_KEY);
  window.dispatchEvent(new Event('agentix-desktop-auth-changed'));
}

export async function syncDesktopSessionFromBackend(): Promise<DesktopSession | null> {
  if (typeof window === 'undefined') return null;
  const info = await ensureDesktopReady();
  const base = info?.port ? `http://127.0.0.1:${info.port}` : getClientBackendBase();
  const desktopToken = info?.token || sessionStorage.getItem('agentix_desktop_token') || '';
  const jwt = getStoredDesktopJwt();
  if (!base || !jwt) return null;

  try {
    const res = await fetch(`${base}/api/v1/auth/me`, {
      headers: {
        Authorization: `Bearer ${jwt}`,
        ...(desktopToken ? { 'X-Agentix-Token': desktopToken } : {}),
      },
      cache: 'no-store',
    });
    if (!res.ok) {
      if (res.status === 401) {
        clearStoredDesktopSession();
      }
      return null;
    }
    const me = await res.json();
    const user: DesktopSessionUser = {
      id: me.id,
      email: me.email,
      name: me.full_name || me.email?.split('@')[0] || 'Operator',
      role: (me.role || 'user').toUpperCase(),
    };
    localStorage.setItem(DESKTOP_USER_KEY, JSON.stringify(user));
    return { user, backendAccessToken: jwt };
  } catch {
    return null;
  }
}

export function DesktopSessionProvider({ children }: { children: React.ReactNode }) {
  const [session, setSession] = useState<DesktopSession | null>(null);
  const [status, setStatus] = useState<'loading' | 'authenticated' | 'unauthenticated'>('loading');

  const refresh = useCallback(async (): Promise<DesktopSession | null> => {
    const jwt = getStoredDesktopJwt();
    if (!jwt) {
      setSession(null);
      setStatus('unauthenticated');
      return null;
    }

    const cachedUserRaw = localStorage.getItem(DESKTOP_USER_KEY);
    if (cachedUserRaw) {
      try {
        const parsed = JSON.parse(cachedUserRaw) as DesktopSessionUser;
        setSession({ user: parsed, backendAccessToken: jwt });
        setStatus('authenticated');
      } catch {
        // Ignore parse error; live sync below verifies token
      }
    }

    const synced = await syncDesktopSessionFromBackend();
    if (synced) {
      setSession(synced);
      setStatus('authenticated');
      return synced;
    }
    if (!getStoredDesktopJwt()) {
      setSession(null);
      setStatus('unauthenticated');
    }
    return null;
  }, []);

  useEffect(() => {
    refresh();
    const handler = () => {
      refresh();
    };
    window.addEventListener('agentix-desktop-auth-changed', handler);
    return () => window.removeEventListener('agentix-desktop-auth-changed', handler);
  }, [refresh]);

  return (
    <DesktopAuthContext.Provider value={{ data: session, status, update: refresh }}>
      {children}
    </DesktopAuthContext.Provider>
  );
}

export function SessionProvider({ children }: { children: React.ReactNode; [key: string]: unknown }) {
  return <DesktopSessionProvider>{children}</DesktopSessionProvider>;
}

export function useSession() {
  return useContext(DesktopAuthContext);
}

export async function signIn() {
  return { ok: true };
}

export async function signOut() {
  clearStoredDesktopSession();
}
