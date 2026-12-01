/** PRISM design tokens — near-monochrome + one indigo accent (#5E6AD2).
 *  Light and dark mirrors live in app/globals.css as CSS vars; this file
 *  only maps token names to vars. The v1 dark values are kept as the dark
 *  mirror, so existing screens render identically in dark. No gradients. */
const config = {
  content: ["./app/**/*.{ts,tsx}", "./components/**/*.{ts,tsx}", "./lib/**/*.{ts,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        canvas: "rgb(var(--prism-canvas) / <alpha-value>)",
        surface: "rgb(var(--prism-surface) / <alpha-value>)",
        elevated: "rgb(var(--prism-elevated) / <alpha-value>)",
        accent: "rgb(var(--prism-accent) / <alpha-value>)",
        "accent-deep": "rgb(var(--prism-accent-deep) / <alpha-value>)",
        "accent-dim": "rgb(var(--prism-accent-dim) / <alpha-value>)",
        "accent-tint": "rgb(var(--prism-accent-tint) / <alpha-value>)",
        "on-accent": "rgb(var(--prism-on-accent) / <alpha-value>)",
        ink: "rgb(var(--prism-ink) / <alpha-value>)",
        "ink-dim": "rgb(var(--prism-ink-dim) / <alpha-value>)",
        "ink-faint": "rgb(var(--prism-ink-faint) / <alpha-value>)",
        line: "rgb(var(--prism-line) / <alpha-value>)",
        "line-2": "rgb(var(--prism-line-2) / <alpha-value>)",
        ok: "rgb(var(--prism-ok) / <alpha-value>)",
        warn: "rgb(var(--prism-warn) / <alpha-value>)",
        danger: "rgb(var(--prism-danger) / <alpha-value>)",
      },
      fontFamily: {
        sans: ["var(--font-inter)", "system-ui", "sans-serif"],
        mono: ["var(--font-jetbrains-mono)", "ui-monospace", "monospace"],
      },
      fontSize: {
        xs: ["11px", "16px"],
        sm: ["12px", "18px"],
        base: ["13px", "20px"],
        lg: ["14px", "22px"],
      },
      animation: {
        "fade-up": "fade-up 0.5s ease-out both",
        "fade-in": "fade-in 0.4s ease-out both",
      },
    },
  },
  plugins: [],
};

module.exports = config;
