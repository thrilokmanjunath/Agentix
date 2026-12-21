'use client';

import { useEffect, useState } from 'react';
import { backendFetch } from '@/lib/backendClient';

/** Server permission names (backend/core/auth/rbac.py). */
export type Permission =
  | 'DATASET_READ'
  | 'DATASET_WRITE'
  | 'DATASET_DELETE'
  | 'MODEL_TRAIN'
  | 'MODEL_EVALUATE'
  | 'REPORT_GENERATE'
  | 'SYSTEM_ADMIN';

interface Me {
  role: string;
  permissions: string[];
}

let cached: Promise<Me | null> | null = null;

function loadMe(): Promise<Me | null> {
  if (!cached) {
    cached = backendFetch('/api/v1/auth/me')
      .then((r) => (r.ok ? r.json() : null))
      .then((j) => (j ? { role: String(j.role || 'viewer'), permissions: Array.isArray(j.permissions) ? j.permissions : [] } : null))
      .catch(() => null);
    cached.then((me) => { if (!me) cached = null; });
  }
  return cached;
}

/** Forget the cached role, e.g. after sign-out or a role change. */
export function resetPermissions(): void {
  cached = null;
}

/**
 * What the signed-in role may do, for showing or hiding controls.
 * Until the answer arrives `can` returns true, so nothing flickers away; the
 * server still refuses anything the role lacks.
 */
export function usePermissions() {
  const [me, setMe] = useState<Me | null>(null);
  useEffect(() => {
    let alive = true;
    loadMe().then((m) => alive && setMe(m));
    return () => { alive = false; };
  }, []);
  const can = (p: Permission) => !me || me.permissions.includes(p) || me.permissions.includes('SYSTEM_ADMIN');
  return { role: me?.role ?? null, can, loaded: me !== null };
}
