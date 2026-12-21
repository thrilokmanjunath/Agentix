export type ThemeId =
  | "light"
  | "alabaster"
  | "nordic"
  | "dark"
  | "carbon"
  | "midnight";

export interface ThemeOption {
  id: ThemeId;
  name: string;
  subtitle: string;
  mode: "light" | "dark";
  category: string;
  description: string;
  preview: {
    background: string;
    surface: string;
    secondary: string;
    border: string;
    text: string;
    muted: string;
    accent: string;
    accentForeground: string;
  };
}

// Two themes. Fewer choices, and both are tuned for long reading sessions.
export const THEME_OPTIONS: ThemeOption[] = [
  {
    id: "light",
    name: "Paper",
    subtitle: "Light",
    mode: "light",
    category: "Light",
    description: "Warm off-white with dark text.",
    preview: {
      background: "#F4F3EF",
      surface: "#FBFAF7",
      secondary: "#EFEDE7",
      border: "#E1DED5",
      text: "#1F1E1B",
      muted: "#5A574F",
      accent: "#2F5E5A",
      accentForeground: "#FBFAF7",
    },
  },
  {
    id: "dark",
    name: "Graphite",
    subtitle: "Dark",
    mode: "dark",
    category: "Dark",
    description: "Near-black with soft light text.",
    preview: {
      background: "#151514",
      surface: "#1C1C1A",
      secondary: "#242422",
      border: "#2E2D2A",
      text: "#ECEAE4",
      muted: "#ADAAA1",
      accent: "#86B5AE",
      accentForeground: "#151514",
    },
  },
];

// Older releases offered six palettes; a saved choice still resolves to one of
// the two above (see globals.css), so these ids stay valid for next-themes.
const LEGACY_LIGHT = ["alabaster", "nordic"];
const LEGACY_DARK = ["carbon", "midnight"];

export const ALL_THEME_IDS: string[] = [...THEME_OPTIONS.map((t) => t.id), ...LEGACY_LIGHT, ...LEGACY_DARK];

export const DARK_THEME_IDS = new Set<string>(["dark", ...LEGACY_DARK]);

export function isDarkTheme(themeId?: string | null): boolean {
  if (!themeId) return false;
  return DARK_THEME_IDS.has(themeId);
}

export function normalizeThemeId(themeId?: string | null): ThemeId {
  if (!themeId) return "light";
  return isDarkTheme(themeId) ? "dark" : "light";
}

export function getThemeOption(themeId?: string | null): ThemeOption {
  const id = normalizeThemeId(themeId);
  return THEME_OPTIONS.find((t) => t.id === id) || THEME_OPTIONS[0];
}
