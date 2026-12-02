'use client';

export interface DesktopInfo {
  port: number;
  token: string;
  data_dir: string;
  pid: number;
  is_ready: boolean;
  status: string;
  restart_count: number;
  last_error?: string | null;
  platform: string;
  version: string;
}

let cachedDesktopInfo: DesktopInfo | null = null;
let readyPromise: Promise<DesktopInfo | null> | null = null;

/**
 * Returns true if the frontend is currently running inside the Tauri native desktop webview.
 */
export function isDesktopApp(): boolean {
  if (typeof window === 'undefined') return false;
  return Boolean(
    (window as unknown as { __TAURI_INTERNALS__?: unknown }).__TAURI_INTERNALS__ ||
      (window as unknown as { __TAURI__?: unknown }).__TAURI__
  );
}

function cacheDesktopInfo(info: DesktopInfo | null) {
  if (!info || info.port <= 0) return;
  cachedDesktopInfo = info;
  if (typeof window !== 'undefined') {
    sessionStorage.setItem('agentix_desktop_port', String(info.port));
    sessionStorage.setItem('agentix_desktop_token', info.token);
  }
}

export function clearDesktopCache(): void {
  cachedDesktopInfo = null;
  if (typeof window !== 'undefined') {
    sessionStorage.removeItem('agentix_desktop_port');
    sessionStorage.removeItem('agentix_desktop_token');
  }
}

/**
 * Queries current Tauri sidecar metadata immediately.
 */
export async function getDesktopInfo(): Promise<DesktopInfo | null> {
  if (!isDesktopApp()) return null;
  if (cachedDesktopInfo && cachedDesktopInfo.is_ready && cachedDesktopInfo.port > 0) {
    return cachedDesktopInfo;
  }

  try {
    const { invoke } = await import('@tauri-apps/api/core');
    const info = await invoke<DesktopInfo>('get_desktop_info');
    if (info && info.is_ready && info.port > 0) {
      cacheDesktopInfo(info);
    }
    return info;
  } catch {
    if (typeof window !== 'undefined') {
      const storedPort = sessionStorage.getItem('agentix_desktop_port');
      const storedToken = sessionStorage.getItem('agentix_desktop_token');
      if (storedPort && storedToken && parseInt(storedPort, 10) > 0) {
        return {
          port: parseInt(storedPort, 10),
          token: storedToken,
          data_dir: '',
          pid: 0,
          is_ready: true,
          status: 'running',
          restart_count: 0,
          last_error: null,
          platform: 'desktop',
          version: '1.0.3',
        };
      }
    }
    return null;
  }
}

/**
 * Waits until the supervised Python sidecar emits readiness or times out.
 */
export async function ensureDesktopReady(timeoutMs = 90000): Promise<DesktopInfo | null> {
  if (!isDesktopApp()) return null;

  const existing = await getDesktopInfo();
  if (existing && existing.is_ready && existing.port > 0) {
    return existing;
  }

  if (readyPromise) return readyPromise;

  readyPromise = (async () => {
    let unlisten: (() => void) | null = null;
    try {
      try {
        const { listen } = await import('@tauri-apps/api/event');
        unlisten = await listen('backend-ready', async () => {
          const info = await getDesktopInfo();
          if (info && info.is_ready && info.port > 0) {
            cacheDesktopInfo(info);
          }
        });
      } catch {
        // Event listener optional; polling loop below still resolves
      }

      const deadline = Date.now() + timeoutMs;
      while (Date.now() < deadline) {
        const info = await getDesktopInfo();
        if (info && info.is_ready && info.port > 0) {
          cacheDesktopInfo(info);
          return info;
        }
        if (info && info.status === 'error') {
          return info;
        }
        await new Promise((r) => setTimeout(r, 150));
      }
      return await getDesktopInfo();
    } finally {
      if (unlisten) unlisten();
      readyPromise = null;
    }
  })();

  return readyPromise;
}

export async function restartDesktopBackend(): Promise<DesktopInfo | null> {
  if (!isDesktopApp()) return null;
  clearDesktopCache();
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke<DesktopInfo>('restart_backend');
    return await ensureDesktopReady(90000);
  } catch (err) {
    console.error('Failed to restart backend sidecar:', err);
    return null;
  }
}

export async function getDesktopSidecarLogs(): Promise<string[]> {
  if (!isDesktopApp()) return [];
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    return await invoke<string[]>('get_sidecar_logs');
  } catch {
    return [];
  }
}

export async function getDesktopHeaders(): Promise<Record<string, string>> {
  const info = await ensureDesktopReady();
  if (info && info.token) {
    return { 'X-Agentix-Token': info.token };
  }
  return {};
}

export async function openDesktopDataFolder(): Promise<void> {
  if (!isDesktopApp()) return;
  try {
    const { invoke } = await import('@tauri-apps/api/core');
    await invoke('open_data_folder');
  } catch (err) {
    console.error('Failed to open data folder via Tauri IPC:', err);
  }
}
