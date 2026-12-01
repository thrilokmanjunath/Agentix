'use client';

import React from 'react';
import { DesktopSessionProvider } from '@/lib/desktopNextAuthShim';

export function AuthProvider({ children }: { children: React.ReactNode; session?: unknown }) {
  return <DesktopSessionProvider>{children}</DesktopSessionProvider>;
}
