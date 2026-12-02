import { NextRequest, NextResponse } from 'next/server';
import fs from 'fs';
import path from 'path';
import { resolveGitHubReleaseAsset } from '@/lib/githubRelease';

export async function GET(request: NextRequest) {
  const { searchParams } = new URL(request.url);
  const arch = searchParams.get('arch');
  const isIntel = arch === 'intel' || arch === 'x64';
  const filename = isIntel ? 'Agentix-1.0.4-x64.dmg' : 'Agentix-1.0.4-arm64.dmg';

  const filePath = path.join(process.cwd(), 'public', 'downloads', filename);

  // If a genuine installer binary (> 10MB) exists locally on the server
  if (fs.existsSync(filePath)) {
    try {
      const stat = fs.statSync(filePath);
      if (stat.size > 10 * 1024 * 1024) {
        const fileBuffer = fs.readFileSync(filePath);
        return new NextResponse(fileBuffer, {
          status: 200,
          headers: {
            'Content-Type': 'application/x-apple-diskimage',
            'Content-Disposition': `attachment; filename="${filename}"`,
            'Content-Length': fileBuffer.length.toString(),
            'Cache-Control': 'public, max-age=3600',
          },
        });
      }
    } catch {}
  }

  const patterns = isIntel
    ? [/^Agentix[-_].*[-_](x64|x86_64).*\.dmg$/i]
    : [/^Agentix[-_].*[-_](arm64|aarch64).*\.dmg$/i, /^Agentix.*\.dmg$/i];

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
