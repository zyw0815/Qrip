import { createContext, useContext, useLayoutEffect, useState, type ReactNode } from 'react'

export type Theme = 'system' | 'light' | 'dark'

const storageKey = 'qrip-theme'
const ThemeContext = createContext<{ theme: Theme; setTheme: (value: Theme) => void }>({
  theme: 'system',
  setTheme: () => {},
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

export function ThemeProvider({ children }: { children: ReactNode }) {
  const [theme, selectTheme] = useState(readTheme)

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

  return <ThemeContext.Provider value={{ theme, setTheme }}>{children}</ThemeContext.Provider>
}

export const useTheme = () => useContext(ThemeContext)
