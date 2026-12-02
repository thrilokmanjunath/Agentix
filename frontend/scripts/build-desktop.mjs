#!/usr/bin/env node
/**
 * Builds the real Agentix Next.js application cleanly as a static desktop bundle
 * into ../desktop/dist using an isolated staging directory so Vercel server routes
 * and workspace files remain completely intact.
 */
import { execSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);
const frontendRoot = path.resolve(__dirname, '..');
const stageDir = path.join(frontendRoot, '.desktop-stage');
const desktopDist = path.resolve(frontendRoot, '..', 'desktop', 'dist');

function copyDirFiltered(src, dest) {
  fs.mkdirSync(dest, { recursive: true });
  for (const entry of fs.readdirSync(src, { withFileTypes: true })) {
    const name = entry.name;
    if (
      name === 'node_modules' ||
      name === '.next' ||
      name === 'out' ||
      name === '.desktop-stage' ||
      name === '.git' ||
      // Never let developer/web env files leak into the native bundle: Next
      // inlines NEXT_PUBLIC_* at build time, and a baked-in dev API URL made the
      // shipped app talk to a stray :8001 dev backend instead of its sidecar.
      name.startsWith('.env') ||
      name.endsWith('.dmg') ||
      name.endsWith('.msi') ||
      name.endsWith('.exe') ||
      name.endsWith('.app')
    ) {
      continue;
    }
    const srcPath = path.join(src, name);
    const destPath = path.join(dest, name);
    if (entry.isDirectory()) {
      copyDirFiltered(srcPath, destPath);
    } else if (entry.isSymbolicLink()) {
      const linkTarget = fs.readlinkSync(srcPath);
      fs.symlinkSync(linkTarget, destPath);
    } else {
      fs.copyFileSync(srcPath, destPath);
    }
  }
}

function removeIfExists(target) {
  fs.rmSync(target, { recursive: true, force: true });
}

try {
  console.log('=== [AGENTIX] Staging Next.js Desktop Static Export ===');
  removeIfExists(stageDir);
  copyDirFiltered(frontendRoot, stageDir);

  // Symlink node_modules for zero-copy build deps
  const nodeModulesSrc = path.join(frontendRoot, 'node_modules');
  const nodeModulesDest = path.join(stageDir, 'node_modules');
  if (!fs.existsSync(nodeModulesDest)) {
    fs.symlinkSync(nodeModulesSrc, nodeModulesDest, process.platform === 'win32' ? 'junction' : 'dir');
  }

  // Replace server-only RootLayout & strip server-only Next.js routes/actions inside stageDir only
  const desktopLayout = path.join(stageDir, 'src', 'app', 'layout.desktop.tsx');
  const targetLayout = path.join(stageDir, 'src', 'app', 'layout.tsx');
  if (!fs.existsSync(desktopLayout)) {
    throw new Error('Missing src/app/layout.desktop.tsx');
  }
  fs.copyFileSync(desktopLayout, targetLayout);
  removeIfExists(desktopLayout);

  // Replace server-only actions & AuthProvider cleanly inside stageDir so both TypeScript & Webpack resolve
  fs.mkdirSync(path.join(stageDir, 'src', 'app', 'actions'), { recursive: true });
  fs.copyFileSync(
    path.join(stageDir, 'src', 'lib', 'authDesktopActions.ts'),
    path.join(stageDir, 'src', 'app', 'actions', 'auth.ts')
  );
  fs.copyFileSync(
    path.join(stageDir, 'src', 'components', 'providers', 'DesktopAuthProvider.tsx'),
    path.join(stageDir, 'src', 'components', 'providers', 'AuthProvider.tsx')
  );

  for (const serverOnlyPath of [
    path.join(stageDir, 'src', 'app', 'api'),
    path.join(stageDir, 'src', 'app', 'download'),
    path.join(stageDir, 'src', 'middleware.ts'),
    path.join(stageDir, 'src', 'auth.ts'),
    path.join(stageDir, 'src', 'auth.config.ts'),
    path.join(stageDir, 'src', 'lib', 'backendServer.ts'),
    path.join(stageDir, 'src', 'lib', 'backendJwt.ts'),
    path.join(stageDir, 'src', 'lib', 'prisma.ts'),
    path.join(stageDir, 'src', 'lib', 'password.ts'),
    path.join(stageDir, 'src', 'lib', 'githubRelease.ts'),
  ]) {
    removeIfExists(serverOnlyPath);
  }

  console.log('=== [AGENTIX] Running Next.js Static Export (AGENTIX_DESKTOP_BUILD=1) ===');
  execSync('npx next build', {
    cwd: stageDir,
    stdio: 'inherit',
    env: {
      ...process.env,
      AGENTIX_DESKTOP_BUILD: '1',
      NODE_ENV: 'production',
      NEXT_PUBLIC_API_URL: '',
      BACKEND_URL: '',
    },
  });

  const exportOut = path.join(stageDir, 'out');
  if (!fs.existsSync(path.join(exportOut, 'index.html'))) {
    throw new Error('Static export succeeded without producing out/index.html');
  }

  // Release guard: the desktop bundle must only ever talk to its own sidecar.
  const offenders = [];
  const scan = (dir) => {
    for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
      const p = path.join(dir, e.name);
      if (e.isDirectory()) scan(p);
      else if (/\.(js|html)$/.test(e.name) && fs.readFileSync(p, 'utf8').includes('127.0.0.1:8001')) offenders.push(p);
    }
  };
  scan(exportOut);
  if (offenders.length) {
    throw new Error(`Desktop bundle contains a hard-coded dev backend URL (127.0.0.1:8001):\n${offenders.join('\n')}`);
  }

  console.log(`=== [AGENTIX] Syncing Desktop Bundle -> ${desktopDist} ===`);
  removeIfExists(desktopDist);
  copyDirFiltered(exportOut, desktopDist);
  console.log('=== [AGENTIX] Desktop Frontend Build Complete ===');
} finally {
  removeIfExists(stageDir);
}
