import { IBM_Plex_Mono, IBM_Plex_Sans } from 'next/font/google';

// Self-hosted at build time by next/font: no request to Google at runtime,
// so the desktop app stays offline-capable.
export const plexSans = IBM_Plex_Sans({
  subsets: ['latin'],
  weight: ['400', '500', '600', '700'],
  variable: '--font-plex-sans',
  display: 'swap',
});

export const plexMono = IBM_Plex_Mono({
  subsets: ['latin'],
  weight: ['400', '500'],
  variable: '--font-plex-mono',
  display: 'swap',
});
