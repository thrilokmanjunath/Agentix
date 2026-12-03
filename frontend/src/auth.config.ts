import type { NextAuthConfig } from 'next-auth';
import CredentialsProvider from "next-auth/providers/credentials";
import GoogleProvider from "next-auth/providers/google";
import { prisma } from "@/lib/prisma";
import { verifyPassword } from "@/lib/password";
import { getServerBackendBase } from "@/lib/backendServer";

export const googleConfigured = Boolean(process.env.GOOGLE_CLIENT_ID && process.env.GOOGLE_CLIENT_SECRET);

/**
 * Verify a backend-issued access token by asking the backend who it belongs to.
 * Returns the backend's view of the user, or null if the token is not valid for
 * that email. Prevents forging a session by posting an arbitrary verifiedToken.
 */
async function verifyBackendToken(token: string, email: string): Promise<{ role: string; full_name?: string } | null> {
  const backendBase = getServerBackendBase();
  if (!backendBase || !token) return null;
  try {
    const res = await fetch(`${backendBase}/api/v1/auth/me`, {
      headers: { Authorization: `Bearer ${token}` },
      cache: 'no-store',
    });
    if (!res.ok) return null;
    const me = await res.json();
    if (String(me?.email || '').toLowerCase() !== email) return null;
    return { role: String(me?.role || 'user'), full_name: me?.full_name };
  } catch {
    return null;
  }
}

function toWebRole(backendRole: string): 'ADMIN' | 'USER' {
  const r = (backendRole || '').toLowerCase();
  return r === 'admin' || r === 'owner' ? 'ADMIN' : 'USER';
}

async function fetchBackendTokenForUser(email: string, password: string): Promise<string | null> {
  const backendBase = getServerBackendBase();
  if (!backendBase) return null;

  // 1. Direct login against FastAPI backend
  try {
    const loginRes = await fetch(`${backendBase}/api/v1/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
      body: new URLSearchParams({ username: email, password }),
      cache: 'no-store',
    });
    if (loginRes.ok) {
      const data = await loginRes.json();
      if (data?.access_token) return String(data.access_token);
    }
  } catch {}

  // 2. If user exists on frontend but not yet in backend DB, auto-provision
  try {
    const regRes = await fetch(`${backendBase}/api/v1/auth/register`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ email, password }),
      cache: 'no-store',
    });
    if (regRes.ok) {
      const data = await regRes.json();
      if (data?.access_token) return String(data.access_token);
    }
  } catch {}

  return null;
}

function resolveAuthSecret(): string {
  const configured = (process.env.AUTH_SECRET || process.env.NEXTAUTH_SECRET || "").trim();
  if (configured && configured !== "agentix-institutional-development-secret-2026") return configured;
  // `next build` evaluates this module without runtime secrets; only refuse at runtime.
  if (process.env.NODE_ENV === "production" && process.env.NEXT_PHASE !== "phase-production-build") {
    throw new Error("AUTH_SECRET must be set to a private value in production.");
  }
  return "agentix-local-development-only-secret";
}

export const authConfig = {
  providers: [
    ...(googleConfigured
      ? [GoogleProvider({
          clientId: process.env.GOOGLE_CLIENT_ID!,
          clientSecret: process.env.GOOGLE_CLIENT_SECRET!,
        })]
      : []),
    CredentialsProvider({
      name: "Credentials",
      credentials: {
        email: { label: "Email", type: "email" },
        password: { label: "Password", type: "password" },
        name: { label: "Name", type: "text" },
        verifiedToken: { label: "Verified Token", type: "text" },
      },
      async authorize(credentials) {
        if (!credentials?.email) return null;
        const email = String(credentials.email).trim().toLowerCase();
        const password = credentials?.password ? String(credentials.password) : "";
        const passedName = credentials?.name ? String(credentials.name).trim() : "";
        const verifiedToken = credentials?.verifiedToken ? String(credentials.verifiedToken) : null;

        // 1. Direct login via pre-verified backend token (e.g. from Google OAuth or 2FA challenge resolution)
        if (verifiedToken) {
          const verified = await verifyBackendToken(verifiedToken, email);
          if (!verified) return null;
          const role = toWebRole(verified.role);
          try {
            let user = await prisma.user.findUnique({ where: { email } });
            if (!user) {
              const displayName = passedName || verified.full_name || email.split('@')[0];
              user = await prisma.user.create({ data: { email, name: displayName, role } });
            }
            return {
              id: user.id,
              name: user.name || passedName || email.split('@')[0],
              email: user.email,
              role,
              image: user.image || undefined,
              backendAccessToken: verifiedToken,
            };
          } catch (e) {
            console.warn("[Auth] Database unavailable during verified token authorize:", e);
            return {
              id: `user-${email}`,
              name: passedName || verified.full_name || email.split('@')[0],
              email,
              role,
              backendAccessToken: verifiedToken,
            };
          }
        }

        // Controlled demo authentication gated to dev, explicit DEMO flag, or institutional admin demo password
        // Demo admin: development only AND only with an explicitly configured
        // DEMO_ADMIN_PASSWORD. No password is ever hard-coded in the bundle.
        const isDev = process.env.NODE_ENV !== "production" || process.env.ENABLE_DEMO_LOGIN === "true";
        const demoAdminPass = process.env.DEMO_ADMIN_PASSWORD || "";
        const isDemoAdminMatch = (
          isDev && demoAdminPass.length >= 8 && email === "admin@agentix.com" && password === demoAdminPass
        );

        if (isDemoAdminMatch) {
          if (isDemoAdminMatch) {
            let backendToken: string | null = null;
            try {
              backendToken = await fetchBackendTokenForUser(email, password);
            } catch {}

            try {
              const user = await prisma.user.upsert({
                where: { email: "admin@agentix.com" },
                update: {},
                create: {
                  id: "default-admin-1",
                  name: "Enterprise Admin",
                  email: "admin@agentix.com",
                  role: "ADMIN",
                },
              });
              return {
                id: user.id,
                name: user.name,
                email: user.email,
                role: user.role,
                image: "https://api.dicebear.com/7.x/avataaars/svg?seed=admin",
                backendAccessToken: backendToken,
              };
            } catch {
              // Air-gapped fallback when Postgres is unprovisioned
              return {
                id: "default-admin-1",
                name: "Enterprise Admin",
                email: "admin@agentix.com",
                role: "ADMIN",
                image: "https://api.dicebear.com/7.x/avataaars/svg?seed=admin",
                backendAccessToken: backendToken,
              };
            }
          }
        }

        // Standard user authentication from database
        try {
          const user = await prisma.user.findUnique({ where: { email } });
          if (user && verifyPassword(password, user.passwordHash)) {
            await prisma.user.update({
              where: { id: user.id },
              data: {
                lastLogin: new Date(),
                loginCount: { increment: 1 },
              },
            }).catch(() => {});

            let backendToken: string | null = null;
            try {
              backendToken = await fetchBackendTokenForUser(email, password);
            } catch {}

            return {
              id: user.id,
              name: user.name,
              email: user.email,
              role: user.role,
              image: user.image || undefined,
              backendAccessToken: backendToken,
            };
          }
        } catch (e) {
          console.warn("[Auth] Database unavailable for credentials lookup:", e);
        }
        return null;
      }
    })
  ],
  session: { 
    strategy: "jwt",
    maxAge: 30 * 24 * 60 * 60, // 30 days
  },
  pages: { 
    signIn: "/login",
  },
  basePath: "/api/auth",
  secret: resolveAuthSecret(),
  trustHost: true,
  callbacks: {
    async redirect({ url, baseUrl }) {
      if (url.startsWith("/")) return `${baseUrl}${url}`;
      try {
        const urlObj = new URL(url);
        const baseObj = new URL(baseUrl);
        if (urlObj.origin === baseObj.origin) return url;
        const isLoopbackUrl = urlObj.hostname === "localhost" || urlObj.hostname === "127.0.0.1";
        const isLoopbackBase = baseObj.hostname === "localhost" || baseObj.hostname === "127.0.0.1";
        if (isLoopbackUrl && isLoopbackBase && urlObj.port === baseObj.port) {
          return url;
        }
      } catch {}
      return baseUrl;
    },
    async jwt({ token, user }) {
      if (user) {
        token.id = user.id;
        // @ts-expect-error role is set by the credentials authorize() callback
        token.role = user.role || "USER";
        token.name = user.name;
        token.email = user.email;
        // @ts-expect-error backendAccessToken attached by authorize()
        if (user.backendAccessToken) {
          // @ts-expect-error save backend token in JWT
          token.backendAccessToken = user.backendAccessToken;
        }
      }
      return token;
    },
    async session({ session, token }) {
      if (token && session.user) {
        session.user.id = token.id as string;
        // @ts-expect-error Type role is not on NextAuth User
        session.user.role = token.role as string;
        if (token.name) session.user.name = token.name as string;
        if (token.email) session.user.email = token.email as string;
        if (token.backendAccessToken) {
          // @ts-expect-error propagate backend token to session
          session.backendAccessToken = token.backendAccessToken as string;
        }
      }
      return session;
    }
  }
} satisfies NextAuthConfig;
