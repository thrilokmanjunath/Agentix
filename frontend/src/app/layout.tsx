import type { Metadata } from "next";
import { Inter, Space_Grotesk } from 'next/font/google';
import "./globals.css";
import { ReactQueryProvider } from "@/components/providers/ReactQueryProvider";
import { AuthProvider } from "@/components/providers/AuthProvider";
import { ThemeProvider } from "@/components/providers/ThemeProvider";
import { auth } from "@/auth";

const inter = Inter({ subsets: ['latin'], variable: '--font-sans' });
const spaceGrotesk = Space_Grotesk({ subsets: ['latin'], variable: '--font-heading' });

const siteUrl =
  process.env.NEXT_PUBLIC_SITE_URL ||
  (process.env.VERCEL_PROJECT_PRODUCTION_URL
    ? `https://${process.env.VERCEL_PROJECT_PRODUCTION_URL}`
    : 'https://agentix-bay.vercel.app');

export const metadata: Metadata = {
  metadataBase: new URL(siteUrl),
  title: "Agentix • Institutional AI Intelligence Platform",
  description: "Secure, customizable AI and Data Science capabilities unified in one enterprise platform.",
  manifest: '/manifest.webmanifest',
  icons: {
    icon: [
      { url: '/favicon.svg?v=3', type: 'image/svg+xml' },
      { url: '/favicon.ico?v=3', sizes: 'any' },
      { url: '/icon-192.png?v=3', type: 'image/png', sizes: '192x192' },
      { url: '/icon-512.png?v=3', type: 'image/png', sizes: '512x512' },
    ],
    shortcut: '/favicon.svg?v=3',
    apple: [
      { url: '/apple-touch-icon.png?v=3', sizes: '180x180', type: 'image/png' },
    ],
  },
  openGraph: {
    title: "Agentix • Institutional AI Intelligence Platform",
    description: "Secure, customizable AI and Data Science capabilities unified in one enterprise platform.",
    url: '/',
    siteName: 'Agentix',
    type: 'website',
    images: [
      {
        url: '/og-image.png?v=3',
        width: 1200,
        height: 630,
        type: 'image/png',
        alt: 'Agentix • Institutional AI Intelligence Platform',
      },
    ],
  },
  twitter: {
    card: 'summary_large_image',
    title: "Agentix • Institutional AI Intelligence Platform",
    description: "Secure, customizable AI and Data Science capabilities unified in one enterprise platform.",
    images: ['/og-image.png?v=3'],
  },
};

export default async function RootLayout({
  children,
}: Readonly<{
  children: React.ReactNode;
}>) {
  const session = await auth();

  return (
    <html lang="en" data-theme="alabaster" className={`${inter.variable} ${spaceGrotesk.variable}`} suppressHydrationWarning>
      <body className="antialiased font-sans bg-[var(--background)] text-[var(--text-primary)] min-h-screen w-full overflow-x-hidden selection:bg-[var(--accent-soft)] selection:text-[var(--accent-primary)]">
        <ThemeProvider>
          <AuthProvider session={session}>
            <ReactQueryProvider>
              {children}
            </ReactQueryProvider>
          </AuthProvider>
        </ThemeProvider>
      </body>
    </html>
  );
}
