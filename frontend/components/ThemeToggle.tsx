"use client";

import { useEffect, useState } from "react";
import { Moon, Sun } from "lucide-react";

/** Theme toggle: light / dark. Stored choice wins over the OS preference. */
export default function ThemeToggle() {
  const [dark, setDark] = useState<boolean | null>(null);

  useEffect(() => {
    setDark(document.documentElement.classList.contains("dark"));
  }, []);

  const toggle = () => {
    const next = !(dark ?? false);
    document.documentElement.classList.toggle("dark", next);
    try {
      localStorage.setItem("prism-theme", next ? "dark" : "light");
    } catch {
      // Private mode or blocked storage: theme still applies for the session.
    }
    setDark(next);
  };

  return (
    <button
      type="button"
      onClick={toggle}
      aria-label={dark ? "Switch to light theme" : "Switch to dark theme"}
      title={dark ? "Switch to light theme" : "Switch to dark theme"}
      className="inline-flex h-8 w-8 items-center justify-center rounded border hairline bg-surface text-ink-dim transition-colors duration-150 hover:bg-elevated hover:text-ink"
    >
      {dark === null ? (
        <Sun size={15} aria-hidden />
      ) : dark ? (
        <Sun size={15} aria-hidden />
      ) : (
        <Moon size={15} aria-hidden />
      )}
    </button>
  );
}
