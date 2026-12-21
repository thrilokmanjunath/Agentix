"use client";

import * as React from "react";
import { Monitor, Moon, Sun } from "lucide-react";
import { useTheme } from "next-themes";
import { normalizeThemeId } from "@/lib/themes";

const CHOICES = [
  { id: "light", label: "Light", Icon: Sun },
  { id: "dark", label: "Dark", Icon: Moon },
  { id: "system", label: "Match system", Icon: Monitor },
] as const;

/** Light / Dark / System as one three-button control (no palette menu). */
export function ThemeToggle({ className = "" }: { className?: string }) {
  const { theme, setTheme } = useTheme();
  const [mounted, setMounted] = React.useState(false);
  React.useEffect(() => setMounted(true), []);

  const active = !mounted ? null : theme === "system" ? "system" : normalizeThemeId(theme);

  return (
    <div
      role="radiogroup"
      aria-label="Colour theme"
      className={`inline-flex h-8 items-center rounded-md border border-[var(--border-subtle)] bg-[var(--surface-secondary)] p-0.5 ${className}`}
    >
      {CHOICES.map(({ id, label, Icon }) => {
        const on = active === id;
        return (
          <button
            key={id}
            type="button"
            role="radio"
            aria-checked={on}
            aria-label={label}
            title={label}
            onClick={() => setTheme(id)}
            className={`flex h-full w-7 items-center justify-center rounded-[3px] transition-colors ${
              on
                ?"bg-[var(--surface-primary)] text-[var(--text-primary)] border border-[var(--border-subtle)]"
                :"text-[var(--text-muted)] hover:text-[var(--text-primary)]"
            }`}
          >
            <Icon size={14} strokeWidth={1.75} />
          </button>
        );
      })}
    </div>
  );
}
