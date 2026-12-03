import type { Ref } from 'react'
import type { LucideIcon } from 'lucide-react'

export interface Tab {
  key: string
  label: string
  icon: LucideIcon
  badge?: number
  description?: string
  buttonRef?: Ref<HTMLButtonElement>
}

export default function TabBar({
  tabs,
  active,
  onChange,
}: {
  tabs: Tab[]
  active: string
  onChange: (key: string) => void
}) {
  return (
    <nav className="flex w-fit items-center gap-1 rounded-[14px] border border-border/75 bg-bg-base/85 p-1">
      {tabs.map((t) => (
        <button
          key={t.key}
          ref={t.buttonRef}
          onClick={() => onChange(t.key)}
          aria-current={active === t.key ? 'page' : undefined}
          aria-label={t.description}
          title={t.description}
          className={`inline-flex min-h-9 items-center gap-2 whitespace-nowrap rounded-[10px] border px-3 text-sm font-semibold transition-colors ${
            active === t.key
              ? 'selection-active'
              : 'border-transparent text-text-muted hover:bg-bg-input hover:text-text-primary'
          }`}
        >
          <t.icon aria-hidden="true" size={15} />
          {t.label}
          {t.badge !== undefined && (
            <span
              aria-hidden="true"
              className={`inline-flex h-5 min-w-5 items-center justify-center rounded-full px-1 text-xs font-semibold tabular-nums ${active === t.key ? 'bg-white text-purple' : 'bg-purple text-white'}`}
            >
              {t.badge}
            </span>
          )}
        </button>
      ))}
    </nav>
  )
}
