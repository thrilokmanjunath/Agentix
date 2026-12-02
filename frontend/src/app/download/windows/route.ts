import { NextRequest, NextResponse } from 'next/server';
import fs from 'fs';
import path from 'path';
import { resolveGitHubReleaseAsset } from '@/lib/githubRelease';

export async function GET(request: NextRequest) {
  const { searchParams } = new URL(request.url);
  const type = searchParams.get('type');

  if (type === 'connector' || type === 'bat') {
    const filename = type === 'bat' ? 'Agentix-Connector.bat' : 'agentix_connector.py';
    const filePath = path.join(process.cwd(), 'public', 'downloads', filename);
    if (fs.existsSync(filePath)) {
      const fileBuffer = fs.readFileSync(filePath);
      return new NextResponse(fileBuffer, {
        status: 200,
        headers: {
          'Content-Type': type === 'bat' ? 'application/x-bat' : 'text/x-python',
          'Content-Disposition': `attachment; filename="${filename}"`,
          'Content-Length': fileBuffer.length.toString(),
          'Cache-Control': 'public, max-age=3600',
        },
      });
    }
  }

  const filename = 'Agentix-1.0.3-x64.msi';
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
            'Content-Type': 'application/x-msi',
            'Content-Disposition': `attachment; filename="${filename}"`,
            'Content-Length': fileBuffer.length.toString(),
            'Cache-Control': 'public, max-age=3600',
          },
        });
      }
    } catch {}
  }

  const resolved = await resolveGitHubReleaseAsset(
    [/^Agentix[-_].*x64.*\.msi$/i, /\.msi$/i, /^Agentix[-_].*setup\.exe$/i],
    filename
  );
  if (resolved) {
    return NextResponse.redirect(resolved.url, 307);
  }

  return NextResponse.json(
    {
      error: `Windows installer ${filename} is not yet published in the release artifacts.`,
      releasesUrl: 'https://github.com/thrilokmanjunath/Agentix/releases',
    },
    { status: 404 }
  );
}
