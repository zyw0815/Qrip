import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from 'react'

export type Theme = 'system' | 'light' | 'dark'
export type ColorTheme = 'purple' | 'blue'

const storageKey = 'qrip-theme'
const colorStorageKey = 'qrip-color-theme'
const ThemeContext = createContext<{
  theme: Theme
  setTheme: (value: Theme) => void
  colorTheme: ColorTheme
  setColorTheme: (value: ColorTheme) => void
}>({
  theme: 'system',
  setTheme: () => {},
  colorTheme: 'purple',
  setColorTheme: () => {},
})

function readTheme(): Theme {
  try {
    const stored = localStorage.getItem(storageKey)
    if (stored === 'light' || stored === 'dark') return stored
  } catch {
    // The preference still works for the current window without storage.
  }
  return 'system'
}

function readColorTheme(): ColorTheme {
  try {
    if (localStorage.getItem(colorStorageKey) === 'blue') return 'blue'
  } catch {
    // Keep the default palette when preference storage is unavailable.
  }
  return 'purple'
}

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, selectTheme] = useState(readTheme)
  const [colorTheme, selectColorTheme] = useState(readColorTheme)

  useLayoutEffect(() => {
    document.documentElement.dataset.colorTheme = colorTheme
  }, [colorTheme])

  useLayoutEffect(() => {
    const media = window.matchMedia('(prefers-color-scheme: dark)')
    const apply = () => {
      document.documentElement.dataset.theme = theme === 'system'
        ? media.matches ? 'dark' : 'light'
        : theme
    }
    apply()
    if (theme !== 'system') return
    media.addEventListener('change', apply)
    return () => media.removeEventListener('change', apply)
  }, [theme])

  const setTheme = (value: Theme) => {
    selectTheme(value)
    try {
      localStorage.setItem(storageKey, value)
    } catch {
      // Applying a theme does not require a writable preference store.
    }
  }

  const setColorTheme = (value: ColorTheme) => {
    selectColorTheme(value)
    try {
      localStorage.setItem(colorStorageKey, value)
    } catch {
      // Palette switching also works without a writable preference store.
    }
  }

  return <ThemeContext.Provider value={{ theme, setTheme, colorTheme, setColorTheme }}>{children}</ThemeContext.Provider>
}

export const useTheme = () => useContext(ThemeContext)
