/** @type {import('tailwindcss').Config} */
export default {
  content: { relative: true, files: ['../index.html', '../src/**/*.{js,ts,jsx,tsx}'] },
  theme: {
    extend: {
      colors: {
        bg: {
          deep: 'rgb(var(--bg-deep) / <alpha-value>)',
          base: 'rgb(var(--bg-base) / <alpha-value>)',
          card: 'rgb(var(--bg-card) / <alpha-value>)',
          input: 'rgb(var(--bg-input) / <alpha-value>)',
        },
        border: {
          DEFAULT: 'rgb(var(--border) / <alpha-value>)',
          active: 'rgb(var(--accent) / <alpha-value>)',
        },
        purple: {
          DEFAULT: 'rgb(var(--accent) / <alpha-value>)',
          hover: 'rgb(var(--accent-hover) / <alpha-value>)',
          light: 'rgb(var(--accent-text) / <alpha-value>)',
          ghost: 'rgb(var(--accent-tint) / <alpha-value>)',
        },
        green: {
          quality: 'rgb(var(--success) / <alpha-value>)',
        },
        danger: 'rgb(var(--danger) / <alpha-value>)',
        text: {
          primary: 'rgb(var(--text-primary) / <alpha-value>)',
          secondary: 'rgb(var(--text-secondary) / <alpha-value>)',
          muted: 'rgb(var(--text-muted) / <alpha-value>)',
        },
      },
      fontFamily: {
        sans: ['system-ui', '-apple-system', 'BlinkMacSystemFont', 'Segoe UI', 'sans-serif'],
        mono: ['ui-monospace', 'SFMono-Regular', 'Consolas', 'monospace'],
      },
    },
  },
  plugins: [],
}
