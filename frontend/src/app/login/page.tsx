'use client';

import React, { Suspense, useEffect, useState } from 'react';
import { useSearchParams } from 'next/navigation';
import { useSession } from 'next-auth/react';
import { loginWithCredentials, requestPasswordResetAction, completePasswordResetAction } from '@/app/actions/auth';
import { completeOwnerRecoveryAction, requestOwnerRecoveryAction } from '@/lib/authDesktopActions';
import {
  ArrowRight,
  AlertCircle,
  Shield,
  CheckCircle2,
  Eye,
  EyeOff,
  Loader2,
  UserPlus,
  Laptop,
} from 'lucide-react';
import Link from 'next/link';
import { ThemeToggle } from '@/components/ThemeToggle';
import { AgentixLogo } from '@/components/AgentixLogo';
import { GoogleSignInButton } from '@/components/auth/GoogleSignInButton';
import { TwoFactorChallenge } from '@/components/auth/TwoFactorChallenge';
import { appApiFetch } from '@/lib/backendClient';
import { isDesktopApp } from '@/lib/desktop';
import { setStoredDesktopSession } from '@/lib/desktopNextAuthShim';

const DEMO_MODE = process.env.NEXT_PUBLIC_DEMO_MODE === 'true';
const EMAIL_FORMAT_REGEX = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

function LoginFormContent() {
  const { update: updateSession } = useSession();
  const searchParams = useSearchParams();
  const initialError = searchParams.get('error');

  const [mode, setMode] = useState<'login' | 'register'>('login');
  const [name, setName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [showPassword, setShowPassword] = useState(false);
  const [isLoading, setIsLoading] = useState(false);
  const [isDesktop, setIsDesktop] = useState(false);
  const [pending2fa, setPending2fa] = useState<{ ticket: string; email: string } | null>(null);
  const [errorMessage, setErrorMessage] = useState<string | null>(
    initialError === 'InvalidCredentials' || initialError === 'CredentialsSignin'
      ? 'Invalid credentials. Please verify your email and password.'
      : initialError === 'GoogleNotConfigured'
      ? 'OAuth is unconfigured. Use email and password credentials below.'
      : initialError
      ? 'Authentication failed. Please try again.'
      : null
  );

  useEffect(() => {
    setIsDesktop(isDesktopApp());
  }, []);

  const [recovery, setRecovery] = useState<{ location: string; code: string; password: string } | null>(null);
  const [recoveryNotice, setRecoveryNotice] = useState<string | null>(null);
  const [forgotOpen, setForgotOpen] = useState(false);
  const [resetToken, setResetToken] = useState('');
  const [resetNewPassword, setResetNewPassword] = useState('');

  useEffect(() => {
    const rt = searchParams.get('reset_token');
    if (rt) {
      setResetToken(rt);
      setForgotOpen(true);
    }
  }, [searchParams]);

  const handleRequestWebReset = async () => {
    if (isLoading) return;
    setIsLoading(true);
    setErrorMessage(null);
    setRecoveryNotice(null);
    const res = await requestPasswordResetAction(email);
    setIsLoading(false);
    if (!res.success) {
      setErrorMessage(res.error || 'Could not initiate password reset.');
      return;
    }
    setRecoveryNotice(res.message || 'If an account exists, reset instructions have been issued.');
  };

  const handleCompleteWebReset = async () => {
    if (isLoading || !resetToken.trim()) return;
    if (resetNewPassword.length < 8) {
      setErrorMessage('New password must be at least 8 characters.');
      return;
    }
    setIsLoading(true);
    setErrorMessage(null);
    const res = await completePasswordResetAction(resetToken, resetNewPassword);
    setIsLoading(false);
    if (!res.success) {
      setErrorMessage(res.error || 'Invalid or expired reset token.');
      return;
    }
    setForgotOpen(false);
    setResetToken('');
    setResetNewPassword('');
    setPassword('');
    setRecoveryNotice(res.message || 'Password updated. Sign in with your new password.');
  };

  const handleStartRecovery = async () => {
    if (isLoading) return;
    setIsLoading(true);
    setErrorMessage(null);
    const res = await requestOwnerRecoveryAction();
    setIsLoading(false);
    if (!res.success) {
      setErrorMessage(res.error || 'Recovery is unavailable.');
      return;
    }
    setRecovery({ location: res.location || '', code: '', password: '' });
  };

  const handleCompleteRecovery = async () => {
    if (!recovery || isLoading) return;
    if (recovery.password.length < 8) {
      setErrorMessage('New password must be at least 8 characters.');
      return;
    }
    setIsLoading(true);
    setErrorMessage(null);
    const res = await completeOwnerRecoveryAction(recovery.code, recovery.password);
    setIsLoading(false);
    if (!res.success) {
      setErrorMessage(res.error || 'Invalid or expired recovery code.');
      return;
    }
    setRecovery(null);
    if (res.email) setEmail(res.email);
    setPassword('');
    setRecoveryNotice('Owner password reset. Sign in with your new password.');
  };

  const handleModeSwitch = (nextMode: 'login' | 'register') => {
    setMode(nextMode);
    setErrorMessage(null);
    setPending2fa(null);
    if (nextMode === 'register' && DEMO_MODE && email === 'admin@agentix.com') {
      setEmail('');
      setPassword('');
    }
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!email.trim() || !password.trim() || isLoading) return;

    if (!EMAIL_FORMAT_REGEX.test(email.trim())) {
      setErrorMessage('Please enter a valid email with a domain (e.g., name@organization.com or operator@agentix.local).');
      return;
    }

    setIsLoading(true);
    setErrorMessage(null);

    try {
      const redirectTo = searchParams.get('redirect') || '/dashboard';

      if (mode === 'register') {
        if (password.length < 8) {
          setErrorMessage('Password must be at least 8 characters.');
          setIsLoading(false);
          return;
        }

        const regRes = await appApiFetch('/api/auth/register', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            name: name.trim() || undefined,
            full_name: name.trim() || undefined,
            email: email.trim(),
            password,
          }),
        });

        const regData = await regRes.json().catch(() => ({}));
        if (!regRes.ok) {
          const detailMsg = Array.isArray(regData?.detail)
            ? regData.detail.map((d: any) => d?.msg).filter(Boolean).join('; ')
            : regData?.detail;
          setErrorMessage(
            regData?.error ||
              detailMsg ||
              'Could not create account. Please verify your details and try again.'
          );
          setIsLoading(false);
          return;
        }
        if (isDesktopApp() && regData?.access_token && regData?.user) {
          setStoredDesktopSession(regData.access_token, {
            id: regData.user.id,
            email: regData.user.email,
            name: regData.user.full_name || name.trim() || regData.user.email?.split('@')[0],
            role: (regData.user.role || 'user').toUpperCase(),
          });
          await updateSession().catch(() => {});
          window.location.assign(redirectTo);
          return;
        }
      }

      const res = await loginWithCredentials(email.trim(), password, redirectTo, mode === 'register' ? name.trim() : undefined);

      if (!res.success) {
        if (res.requires2fa && res.ticket && res.email) {
          setPending2fa({ ticket: res.ticket, email: res.email });
          setIsLoading(false);
          return;
        }
        setErrorMessage(res.error || 'Invalid credentials. Check your email and password.');
        setIsLoading(false);
      } else {
        await updateSession().catch(() => {});
        window.location.assign(res.redirectTo || redirectTo);
      }
    } catch (err) {
      setErrorMessage(
        err instanceof Error && err.message
          ? err.message
          : 'An unexpected error occurred during authentication. Please retry.'
      );
      setIsLoading(false);
    }
  };

  return (
    <div className="min-h-screen bg-[var(--background)] text-[var(--text-primary)] w-full flex flex-col md:flex-row relative font-sans transition-colors duration-200">
      {/* Theme Toggle Top Right */}
      <div className="absolute top-5 right-5 z-50">
        <ThemeToggle />
      </div>

      {/* Left Branding Panel */}
      <div className="hidden md:flex flex-col w-1/2 bg-[var(--surface-secondary)]/50 border-r border-[var(--border-subtle)] p-12 lg:p-20 relative overflow-hidden">
        <div className="relative z-10 flex flex-col h-full justify-between">
          <Link href="/" className="flex items-center gap-2.5 group">
            <div className="w-9 h-9 rounded-xl bg-[var(--surface-elevated)] border border-[var(--border-subtle)] flex items-center justify-center shadow-md transition-transform group-hover:scale-105">
              <AgentixLogo size={22} variant="monochrome" />
            </div>
            <span className="text-2xl font-black tracking-tight text-[var(--text-primary)]">AGENTIX</span>
          </Link>

          <div className="flex-1 flex flex-col justify-center gap-6 max-w-lg my-auto">
            <div className="inline-flex items-center gap-2 px-3 py-1 rounded-full border border-[var(--accent-primary)]/20 bg-[var(--accent-soft-alpha)] text-[var(--accent-primary)] text-xs font-mono font-semibold w-fit">
              <Shield size={12} />
              ENTERPRISE AI OPERATING SYSTEM
            </div>
            <h1 className="text-4xl lg:text-5xl font-black leading-[1.1] tracking-tight text-[var(--text-primary)]">
              Autonomous Intelligence with <span className="text-[var(--accent-primary)]">Zero Data Leakage</span>.
            </h1>
            <p className="text-base text-[var(--text-secondary)] leading-relaxed font-normal">
              Ingest structured datasets. Run multi-agent automated data engineering, AutoML, and explainable AI inside isolated tenant workspaces.
            </p>
            <div className="space-y-2.5 pt-2">
              <div className="flex items-center gap-2.5 text-xs text-[var(--text-secondary)]">
                <CheckCircle2 size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
                <span>Strict multi-tenant cryptographic isolation</span>
              </div>
              <div className="flex items-center gap-2.5 text-xs text-[var(--text-secondary)]">
                <CheckCircle2 size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
                <span>Automated feature engineering, cross-validation &amp; SHAP XAI</span>
              </div>
              <div className="flex items-center gap-2.5 text-xs text-[var(--text-secondary)]">
                <CheckCircle2 size={15} className="text-emerald-600 dark:text-emerald-400 shrink-0" />
                <span>Enterprise 8-Layer AI Security Architecture certified</span>
              </div>
            </div>
          </div>

          <div className="text-xs text-[var(--text-muted)] font-mono">
            &copy; {new Date().getFullYear()} Agentix Institutional Platform. All rights reserved.
          </div>
        </div>
      </div>

      {/* Right Login / Registration Panel */}
      <div className="w-full md:w-1/2 flex items-center justify-center p-6 sm:p-12 relative z-10">
        <div className="w-full max-w-[420px] flex flex-col p-8 rounded-2xl teal-glass-card shadow-xl border border-[var(--border-subtle)]">
          <div className="flex md:hidden items-center gap-2 mb-8 justify-center">
            <div className="w-8 h-8 rounded-lg bg-[var(--surface-elevated)] border border-[var(--border-subtle)] flex items-center justify-center">
              <AgentixLogo size={18} variant="monochrome" />
            </div>
            <span className="text-2xl font-bold tracking-tight text-[var(--text-primary)]">Agentix</span>
          </div>

          {pending2fa ? (
            <TwoFactorChallenge
              ticket={pending2fa.ticket}
              email={pending2fa.email}
              redirectTo={searchParams.get('redirect') || '/dashboard'}
              onSuccess={async (targetUrl) => {
                await updateSession().catch(() => {});
                window.location.assign(targetUrl || searchParams.get('redirect') || '/dashboard');
              }}
              onCancel={() => {
                setPending2fa(null);
                setErrorMessage(null);
              }}
            />
          ) : (
            <>
              <div className="flex flex-col text-left gap-1 mb-5">
                <h2 className="text-2xl font-bold tracking-tight text-[var(--text-primary)]">
                  {mode === 'login' ? 'Institutional Access' : 'Create Workspace Account'}
                </h2>
                <p className="text-xs text-[var(--text-secondary)] font-medium">
                  {mode === 'login'
                    ? 'Authenticate to access your isolated workspace'
                    : 'Register a dedicated institutional account to get started'}
                </p>
              </div>

              {/* Mode Toggle */}
              <div className="grid grid-cols-2 gap-1 p-1 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] mb-5">
                <button
                  type="button"
                  onClick={() => handleModeSwitch('login')}
                  className={`py-2 px-3 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                    mode === 'login'
                      ? 'bg-[var(--background)] text-[var(--text-primary)] shadow-sm border border-[var(--border-subtle)]'
                      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  Sign In
                </button>
                <button
                  type="button"
                  onClick={() => handleModeSwitch('register')}
                  className={`py-2 px-3 rounded-lg text-xs font-semibold transition-all cursor-pointer ${
                    mode === 'register'
                      ? 'bg-[var(--background)] text-[var(--text-primary)] shadow-sm border border-[var(--border-subtle)]'
                      : 'text-[var(--text-secondary)] hover:text-[var(--text-primary)]'
                  }`}
                >
                  Create Account
                </button>
              </div>

              <div className="flex flex-col gap-4">
                {errorMessage && (
                  <div className="bg-red-500/10 border border-red-500/30 text-red-700 dark:text-red-300 px-3.5 py-2.5 rounded-xl text-xs flex items-center gap-2">
                    <AlertCircle size={15} className="shrink-0" />
                    <span>{errorMessage}</span>
                  </div>
                )}

                {recoveryNotice && (
                  <div className="bg-emerald-500/10 border border-emerald-500/30 text-emerald-700 dark:text-emerald-300 px-3.5 py-2.5 rounded-xl text-xs flex items-center gap-2">
                    <CheckCircle2 size={15} className="shrink-0" />
                    <span>{recoveryNotice}</span>
                  </div>
                )}

                {/* Desktop owner recovery (replaces password-less operator sign-in) */}
                {isDesktop && mode === 'login' && !recovery && (
                  <button
                    type="button"
                    onClick={handleStartRecovery}
                    disabled={isLoading}
                    className="w-full py-2 px-4 rounded-xl border border-[var(--border-subtle)] text-[var(--text-secondary)] hover:text-[var(--text-primary)] text-xs font-medium flex items-center justify-center gap-2 transition-all cursor-pointer disabled:opacity-60"
                  >
                    <Laptop size={14} />
                    <span>Forgot the owner password? Recover on this Mac</span>
                  </button>
                )}
                {isDesktop && recovery && (
                  <div className="rounded-xl border border-[var(--border-subtle)] p-3.5 flex flex-col gap-2.5 text-xs">
                    <p className="text-[var(--text-secondary)]">
                      A one-time code (valid 15 minutes) was written to:
                      <span className="block font-mono break-all text-[var(--text-primary)] mt-1">{recovery.location}</span>
                      Open that file and paste the code below.
                    </p>
                    <input
                      type="text"
                      value={recovery.code}
                      onChange={(e) => setRecovery({ ...recovery, code: e.target.value })}
                      placeholder="Recovery code"
                      className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] font-mono"
                    />
                    <input
                      type="password"
                      value={recovery.password}
                      onChange={(e) => setRecovery({ ...recovery, password: e.target.value })}
                      placeholder="New owner password (min. 8 characters)"
                      autoComplete="new-password"
                      className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)]"
                    />
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={handleCompleteRecovery}
                        disabled={isLoading || !recovery.code.trim()}
                        className="flex-1 py-2 rounded-xl bg-[var(--accent-primary)] text-white font-semibold disabled:opacity-60 cursor-pointer"
                      >
                        Reset owner password
                      </button>
                      <button
                        type="button"
                        onClick={() => setRecovery(null)}
                        className="py-2 px-3 rounded-xl border border-[var(--border-subtle)] cursor-pointer"
                      >
                        Cancel
                      </button>
                    </div>
                  </div>
                )}

                {forgotOpen && !isDesktop && mode === 'login' && (
                  <div className="rounded-xl border border-[var(--border-subtle)] p-3.5 flex flex-col gap-2.5 text-xs bg-[var(--surface-secondary)]/50">
                    <div className="flex items-center justify-between">
                      <span className="font-semibold text-[var(--text-primary)]">Reset Password</span>
                      <button
                        type="button"
                        onClick={() => setForgotOpen(false)}
                        className="text-[var(--text-muted)] hover:text-[var(--text-primary)] cursor-pointer"
                      >
                        Close
                      </button>
                    </div>
                    <p className="text-[var(--text-secondary)]">
                      Enter your institutional email above to request a single-use reset link, or paste your reset token below.
                    </p>
                    <button
                      type="button"
                      onClick={handleRequestWebReset}
                      disabled={isLoading || !email.trim()}
                      className="py-2 px-3 rounded-xl border border-[var(--border-subtle)] bg-[var(--background)] text-[var(--text-primary)] font-semibold disabled:opacity-60 cursor-pointer"
                    >
                      Send Reset Instructions
                    </button>
                    <input
                      type="text"
                      value={resetToken}
                      onChange={(e) => setResetToken(e.target.value)}
                      placeholder="Paste reset token"
                      className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)] font-mono"
                    />
                    <input
                      type="password"
                      value={resetNewPassword}
                      onChange={(e) => setResetNewPassword(e.target.value)}
                      placeholder="New password (min. 8 characters)"
                      autoComplete="new-password"
                      className="w-full px-3 py-2 rounded-xl bg-[var(--surface-secondary)] border border-[var(--border-subtle)]"
                    />
                    <button
                      type="button"
                      onClick={handleCompleteWebReset}
                      disabled={isLoading || !resetToken.trim() || resetNewPassword.length < 8}
                      className="py-2 rounded-xl bg-[var(--accent-primary)] text-white font-semibold disabled:opacity-60 cursor-pointer"
                    >
                      Confirm New Password
                    </button>
                  </div>
                )}

                {/* Google Sign-In Button */}
                <GoogleSignInButton
                  text={mode === 'login' ? 'Continue with Google' : 'Sign up with Google'}
                  redirectTo={searchParams.get('redirect') || '/dashboard'}
                  onRequires2fa={(ticket, userEmail) => {
                    setPending2fa({ ticket, email: userEmail });
                  }}
                  onSuccess={async (targetUrl) => {
                    await updateSession().catch(() => {});
                    window.location.assign(targetUrl || searchParams.get('redirect') || '/dashboard');
                  }}
                  onError={(err) => setErrorMessage(err)}
                  disabled={isLoading}
                />

                <div className="relative my-1">
                  <div className="absolute inset-0 flex items-center">
                    <div className="w-full border-t border-[var(--border-subtle)]" />
                  </div>
                  <div className="relative flex justify-center text-[10px] uppercase font-mono">
                    <span className="bg-[var(--surface-elevated)] px-2.5 py-0.5 rounded text-[var(--text-muted)] border border-[var(--border-subtle)]/40">
                      Or continue with credentials
                    </span>
                  </div>
                </div>

                <form onSubmit={handleSubmit} className="flex flex-col gap-4">
                  {mode === 'register' && (
                    <div className="flex flex-col gap-1.5">
                      <label className="text-xs font-semibold text-[var(--text-primary)]" htmlFor="name">
                        Full Name
                      </label>
                      <input
                        name="name"
                        value={name}
                        onChange={(e) => setName(e.target.value)}
                        disabled={isLoading}
                        className="w-full px-3.5 py-2.5 bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl text-xs text-[var(--text-primary)] placeholder:text-[var(--text-secondary)] focus:outline-none focus:border-[var(--accent-primary)] focus:ring-1 focus:ring-[var(--accent-primary)]/30 transition-all disabled:opacity-60"
                        id="name"
                        placeholder="Alex Morgan"
                        required
                        type="text"
                        autoComplete="name"
                      />
                    </div>
                  )}

                  <div className="flex flex-col gap-1.5">
                    <label className="text-xs font-semibold text-[var(--text-primary)]" htmlFor="email">
                      Institutional Email
                    </label>
                    <input
                      name="email"
                      value={email}
                      onChange={(e) => setEmail(e.target.value)}
                      disabled={isLoading}
                      className="w-full px-3.5 py-2.5 bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl text-xs text-[var(--text-primary)] placeholder:text-[var(--text-secondary)] focus:outline-none focus:border-[var(--accent-primary)] focus:ring-1 focus:ring-[var(--accent-primary)]/30 transition-all font-mono disabled:opacity-60"
                      id="email"
                      placeholder="name@organization.com"
                      required
                      type="email"
                      autoComplete="email"
                    />
                  </div>

                  <div className="flex flex-col gap-1.5">
                    <div className="flex items-center justify-between">
                      <label className="text-xs font-semibold text-[var(--text-primary)]" htmlFor="password">
                        Password
                      </label>
                      {mode === 'register' ? (
                        <span className="text-[10px] text-[var(--text-muted)] font-mono">Min. 8 characters</span>
                      ) : !isDesktop ? (
                        <button
                          type="button"
                          onClick={() => setForgotOpen((prev) => !prev)}
                          className="text-[10px] text-[var(--accent-primary)] hover:underline font-medium cursor-pointer"
                        >
                          Forgot password?
                        </button>
                      ) : null}
                    </div>
                    <div className="relative flex items-center">
                      <input
                        name="password"
                        value={password}
                        onChange={(e) => setPassword(e.target.value)}
                        disabled={isLoading}
                        className="w-full pl-3.5 pr-10 py-2.5 bg-[var(--surface-secondary)] border border-[var(--border-subtle)] rounded-xl text-xs text-[var(--text-primary)] placeholder:text-[var(--text-secondary)] focus:outline-none focus:border-[var(--accent-primary)] focus:ring-1 focus:ring-[var(--accent-primary)]/30 transition-all font-mono disabled:opacity-60"
                        id="password"
                        placeholder="••••••••"
                        required
                        minLength={mode === 'register' ? 8 : undefined}
                        type={showPassword ? 'text' : 'password'}
                        autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                      />
                      <button
                        type="button"
                        onClick={() => setShowPassword(!showPassword)}
                        className="absolute right-3 text-[var(--text-secondary)] hover:text-[var(--text-primary)] transition-colors p-1 cursor-pointer"
                        title={showPassword ? 'Hide password' : 'Show password'}
                        aria-label={showPassword ? 'Hide password' : 'Show password'}
                      >
                        {showPassword ? <EyeOff size={15} /> : <Eye size={15} />}
                      </button>
                    </div>
                  </div>


                  <button
                    className="w-full mt-1 py-3 px-4 teal-button-primary rounded-xl font-bold text-xs flex items-center justify-center gap-2 shadow-md cursor-pointer disabled:opacity-60 disabled:cursor-not-allowed"
                    type="submit"
                    disabled={isLoading || !email.trim() || !password.trim() || (mode === 'register' && !name.trim())}
                  >
                    {isLoading ? (
                      <>
                        <Loader2 size={14} className="animate-spin" />
                        {mode === 'login' ? 'Authenticating Session...' : 'Creating Workspace...'}
                      </>
                    ) : mode === 'login' ? (
                      <>
                        Sign In to Console
                        <ArrowRight size={14} />
                      </>
                    ) : (
                      <>
                        <UserPlus size={14} />
                        Create Account &amp; Enter Console
                      </>
                    )}
                  </button>
                </form>
              </div>
            </>
          )}
        </div>
      </div>
    </div>
  );
}

export default function LoginPage() {
  return (
    <Suspense
      fallback={
        <div className="min-h-screen bg-[var(--background)] flex items-center justify-center">
          <Loader2 size={24} className="animate-spin text-[var(--accent-primary)]" />
        </div>
      }
    >
      <LoginFormContent />
    </Suspense>
  );
}
