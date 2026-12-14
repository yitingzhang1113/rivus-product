import React, {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
} from "react";
import { getStorageItem, setStorageItem } from "./safeStorage";

// ── Token model ────────────────────────────────────────────────────
//
// The Rivus redesign exposes three orthogonal style axes. Each is
// applied to <html> as a `data-*` attribute so CSS selectors in
// `index.css` (e.g. `html[data-theme="dark"]`) pick the right token
// values without re-rendering the React tree.
//
//   theme   : "dark" | "light"
//   accent  : "teal" | "lime" | "amber" | "violet" | "aqua"
//   density : "compact" | "comfortable" | "airy"
//
// "comfortable" is the design's default density; we map it to the CSS
// attribute value "default" because the CSS targets
// `html[data-density="default"]` for the in-between row height.

export const THEMES = ["dark", "light"];
export const ACCENTS = ["aqua"];
export const DENSITIES = ["compact", "comfortable", "airy"];

const DEFAULTS = Object.freeze({
  theme: "dark",
  accent: "aqua",
  density: "comfortable",
});

const STORAGE_KEY = "rivus_theme_v2";

function applyAttributes({ theme, accent, density }) {
  if (typeof document === "undefined") return;
  const root = document.documentElement;
  root.setAttribute("data-theme", theme);
  root.setAttribute("data-accent", accent);
  // CSS uses `data-density="default"` for the medium variant; map our
  // friendlier "comfortable" label to that.
  root.setAttribute(
    "data-density",
    density === "comfortable" ? "default" : density
  );
}

function readInitial() {
  try {
    const raw = getStorageItem(STORAGE_KEY);
    if (!raw) return { ...DEFAULTS };
    const parsed = JSON.parse(raw);
    return {
      theme: THEMES.includes(parsed.theme) ? parsed.theme : DEFAULTS.theme,
      accent: ACCENTS.includes(parsed.accent) ? parsed.accent : DEFAULTS.accent,
      density: DENSITIES.includes(parsed.density) ? parsed.density : DEFAULTS.density,
    };
  } catch {
    return { ...DEFAULTS };
  }
}

// Apply attributes immediately at module load so the CSS tokens are in
// place before first paint (no flash of default theme).
if (typeof document !== "undefined") {
  applyAttributes(readInitial());
}

const ThemeContext = createContext({
  ...DEFAULTS,
  setTheme: () => {},
  setAccent: () => {},
  setDensity: () => {},
});

export function ThemeProvider({ children }) {
  const [state, setState] = useState(readInitial);

  useEffect(() => {
    applyAttributes(state);
    setStorageItem(STORAGE_KEY, JSON.stringify(state));
  }, [state.theme, state.accent, state.density]);

  const setTheme = useCallback((next) => {
    // Accepts either a {theme,accent,density} object or a single theme
    // string ("dark" / "light").
    setState((cur) => {
      if (next && typeof next === "object") {
        return {
          theme: THEMES.includes(next.theme) ? next.theme : cur.theme,
          accent: ACCENTS.includes(next.accent) ? next.accent : cur.accent,
          density: DENSITIES.includes(next.density) ? next.density : cur.density,
        };
      }
      if (typeof next === "string" && THEMES.includes(next)) {
        return { ...cur, theme: next };
      }
      return cur;
    });
  }, []);

  const setAccent = useCallback((next) => {
    if (!ACCENTS.includes(next)) return;
    setState((cur) => ({ ...cur, accent: next }));
  }, []);

  const setDensity = useCallback((next) => {
    if (!DENSITIES.includes(next)) return;
    setState((cur) => ({ ...cur, density: next }));
  }, []);

  const value = useMemo(() => {
    return {
      ...state,
      setTheme,
      setAccent,
      setDensity,
    };
  }, [state, setTheme, setAccent, setDensity]);

  return <ThemeContext.Provider value={value}>{children}</ThemeContext.Provider>;
}

export function useTheme() {
  return useContext(ThemeContext);
}
