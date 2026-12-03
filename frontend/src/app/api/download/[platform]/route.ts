import { NextRequest, NextResponse } from 'next/server';
import fs from 'fs';
import path from 'path';
import { resolveGitHubReleaseAsset } from '@/lib/githubRelease';

export async function GET(
  request: NextRequest,
  { params }: { params: Promise<{ platform: string }> }
) {
  const { platform } = await params;
  const { searchParams } = new URL(request.url);
  const arch = searchParams.get('arch');

  let filename = '';
  let contentType = 'application/octet-stream';
  let patterns: RegExp[] = [];

  if (platform === 'mac' || platform === 'macos') {
    const isIntel = arch === 'intel' || arch === 'x64';
    filename = isIntel ? 'Agentix-1.1.0-x64.dmg' : 'Agentix-1.1.0-arm64.dmg';
    contentType = 'application/x-apple-diskimage';
    patterns = isIntel
      ? [/^Agentix[-_].*[-_](x64|x86_64).*\.dmg$/i]
      : [/^Agentix[-_].*[-_](arm64|aarch64).*\.dmg$/i, /^Agentix.*\.dmg$/i];
  } else if (platform === 'windows' || platform === 'win') {
    filename = 'Agentix-1.1.0-x64.msi';
    contentType = 'application/x-msi';
    patterns = [/^Agentix[-_].*x64.*\.msi$/i, /\.msi$/i, /^Agentix[-_].*setup\.exe$/i];
  } else if (platform === 'connector' || platform === 'python') {
    filename = 'agentix_connector.py';
    contentType = 'text/x-python; charset=utf-8';
    patterns = [/^agentix_connector\.py$/i];
  } else {
    return NextResponse.json({ error: 'Unsupported platform' }, { status: 400 });
  }

  let filePath = path.join(process.cwd(), 'public', 'downloads', filename);
  if (!fs.existsSync(filePath) && filename === 'agentix_connector.py') {
    filePath = path.join(process.cwd(), 'public', 'connector.py');
  }

  if (fs.existsSync(filePath)) {
    const stat = fs.statSync(filePath);
    if (filename === 'agentix_connector.py' || stat.size > 10 * 1024 * 1024) {
      const fileBuffer = fs.readFileSync(filePath);
      return new NextResponse(fileBuffer, {
        status: 200,
        headers: {
          'Content-Type': contentType,
          'Content-Disposition': `attachment; filename="${filename}"`,
          'Content-Length': fileBuffer.length.toString(),
          'Cache-Control': 'public, max-age=3600',
        },
      });
    }
  }

  const resolved = await resolveGitHubReleaseAsset(patterns, filename);
  if (resolved) {
    return NextResponse.redirect(resolved.url, 307);
  }

  return NextResponse.json(
    {
      error: `Installer ${filename} is not yet published in the release artifacts.`,
      releasesUrl: 'https://github.com/thrilokmanjunath/Agentix/releases',
    },
    { status: 404 }
  );
}
