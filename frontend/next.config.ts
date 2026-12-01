import path from "path";
import type { NextConfig } from "next";

const isDesktopBuild = process.env.AGENTIX_DESKTOP_BUILD === "1";

const rawBackendUrl = (
  process.env.BACKEND_URL ||
  process.env.NEXT_PUBLIC_API_URL ||
  (process.env.NODE_ENV !== "production"
    ? "http://127.0.0.1:8001"
    : "https://agentix-api-lord.onrender.com")
).trim();
const BACKEND_URL = rawBackendUrl.replace(/\/api\/v1\/?$/, "").replace(/\/+$/, "");

const nextConfig: NextConfig = {
  compress: true,
  reactStrictMode: true,
  ...(isDesktopBuild ? { output: "export", trailingSlash: true } : {}),
  images: {
    ...(isDesktopBuild
      ? { unoptimized: true }
      : { formats: ["image/avif", "image/webp"], remotePatterns: [] }),
  },
  experimental: {
    optimizePackageImports: ["recharts", "framer-motion"],
    ...(!isDesktopBuild
      ? {
          serverActions: {
            bodySizeLimit: "50mb",
          },
          middlewareClientMaxBodySize: 52428800,
        }
      : {}),
  },
  ...(isDesktopBuild
    ? {
        webpack: (config) => {
          config.resolve = config.resolve || {};
          config.resolve.alias = {
            ...(config.resolve.alias || {}),
            "next-auth/react": path.resolve(__dirname, "src/lib/desktopNextAuthShim.tsx"),
            "@/app/actions/auth": path.resolve(__dirname, "src/lib/authDesktopActions.ts"),
            "@/components/providers/AuthProvider": path.resolve(
              __dirname,
              "src/components/providers/DesktopAuthProvider.tsx"
            ),
          };
          return config;
        },
      }
    : {
        async rewrites() {
          if (!BACKEND_URL) return [];
          return [
            {
              source: "/api/v1/:path*",
              destination: `${BACKEND_URL}/api/v1/:path*`,
            },
          ];
        },
        async redirects() {
          return [
            {
              source: "/workspace",
              destination: "/dashboard",
              permanent: true,
            },
            {
              source: "/onboarding",
              destination: "/dashboard",
              permanent: true,
            },
          ];
        },
      }),
};

export default nextConfig;
