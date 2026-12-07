const GITHUB_REPO = 'thrilokmanjunath/Agentix';
const DEFAULT_RELEASE_TAG = 'v1.2.0';

export interface ResolvedReleaseAsset {
  url: string;
  name: string;
  tag: string;
}

/**
 * Resolves a verified download asset URL from the latest published GitHub Release
 * (falling back cleanly to the configured release tag) without blind-redirecting to 404.
 */
export async function resolveGitHubReleaseAsset(
  candidatePatterns: RegExp[],
  fallbackFilename: string
): Promise<ResolvedReleaseAsset | null> {
  const endpoints = [
    `https://api.github.com/repos/${GITHUB_REPO}/releases/latest`,
    `https://api.github.com/repos/${GITHUB_REPO}/releases/tags/${DEFAULT_RELEASE_TAG}`,
  ];

  for (const endpoint of endpoints) {
    try {
      const res = await fetch(endpoint, {
        headers: {
          Accept: 'application/vnd.github+json',
          'User-Agent': 'Agentix-Download-Resolver',
        },
        next: { revalidate: 60 },
      });
      if (!res.ok) continue;

      const release = await res.json();
      const assets: Array<{ name: string; browser_download_url: string; size?: number }> =
        Array.isArray(release?.assets) ? release.assets : [];

      for (const pattern of candidatePatterns) {
        const match = assets.find((a) => pattern.test(a.name) && (a.size ?? 1) > 0);
        if (match?.browser_download_url) {
          return {
            url: match.browser_download_url,
            name: match.name,
            tag: release?.tag_name || DEFAULT_RELEASE_TAG,
          };
        }
      }
    } catch {
      // Try next release endpoint
    }
  }

  // Last-resort direct HEAD verification on default release tag
  const directUrl = `https://github.com/${GITHUB_REPO}/releases/download/${DEFAULT_RELEASE_TAG}/${fallbackFilename}`;
  try {
    const headRes = await fetch(directUrl, { method: 'HEAD', redirect: 'follow' });
    if (headRes.ok) {
      return { url: directUrl, name: fallbackFilename, tag: DEFAULT_RELEASE_TAG };
    }
  } catch {
    // Asset does not exist
  }

  return null;
}
