import React from 'react';

export interface BadgeProps extends React.HTMLAttributes<HTMLSpanElement> {
  variant?: 'teal' | 'gold' | 'local' | 'cloud' | 'success' | 'warning' | 'danger' | 'neutral' | 'outline' | 'emerald';
  size?: 'sm' | 'md';
  children: React.ReactNode;
  className?: string;
}

// Colour carries meaning only: accent for "selected/best", state colours for
// status. Everything else is neutral.
const VARIANTS: Record<string, string> = {
  accent: 'bg-[var(--accent-soft-alpha)] text-[var(--accent-primary)] border-[var(--accent-primary)]/25',
  success: 'bg-[var(--success-soft)] text-[var(--success)] border-[var(--success)]/25',
  warning: 'bg-[var(--warning-soft)] text-[var(--warning)] border-[var(--warning)]/25',
  danger: 'bg-[var(--danger-soft)] text-[var(--danger)] border-[var(--danger)]/25',
  info: 'bg-[var(--info-soft)] text-[var(--info)] border-[var(--info)]/25',
  neutral: 'bg-[var(--surface-secondary)] text-[var(--text-secondary)] border-[var(--border-subtle)]',
  outline: 'bg-transparent text-[var(--text-secondary)] border-[var(--border-strong)]',
};

const ALIAS: Record<string, string> = { teal: 'accent', gold: 'accent', local: 'success', emerald: 'success', cloud: 'info' };

export function Badge({ variant = 'neutral', size = 'md', children, className = '', ...props }: BadgeProps) {
  const key = ALIAS[variant] || variant;
  const sizeStyles = size === 'sm' ? 'h-5 px-1.5 text-[11px]' : 'h-6 px-2 text-xs';
  return (
    <span
      className={`inline-flex items-center gap-1 whitespace-nowrap rounded-sm border font-medium ${sizeStyles} ${VARIANTS[key] || VARIANTS.neutral} ${className}`}
      {...props}
    >
      {children}
    </span>
  );
}
