import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react'
import { Check, ChevronDown } from 'lucide-react'

export default function SettingsSelect({ label, value, options, onSelect, disabled, compact = false, inline = false }: {
  label: string
  value: string
  options: string[]
  onSelect: (value: string) => void
  disabled?: boolean
  compact?: boolean
  inline?: boolean
}) {
  const id = useId()
  const labelId = `${id}-label`
  const listId = `${id}-options`
  const optionId = (index: number) => `${listId}-${index}`
  const triggerRef = useRef<HTMLButtonElement>(null)
  const listRef = useRef<HTMLDivElement>(null)
  const [open, setOpen] = useState(false)
  const [activeIndex, setActiveIndex] = useState(0)

  useEffect(() => {
    const list = listRef.current
    if (!list) return
    const syncOpen = () => setOpen(list.matches(':popover-open'))
    list.addEventListener('toggle', syncOpen)
    return () => list.removeEventListener('toggle', syncOpen)
  }, [])

  useEffect(() => {
    if (!open) return
    const list = listRef.current
    const dismissOnMove = (event: Event) => {
      if (list && event.target !== list) list.hidePopover()
    }
    // A top-layer menu sits outside the settings pane's scrolling layout.
    window.addEventListener('scroll', dismissOnMove, true)
    window.addEventListener('resize', dismissOnMove)
    return () => {
      window.removeEventListener('scroll', dismissOnMove, true)
      window.removeEventListener('resize', dismissOnMove)
    }
  }, [open])

  useEffect(() => {
    if (open) listRef.current?.children[activeIndex]?.scrollIntoView({ block: 'nearest' })
  }, [open, activeIndex])

  const prepareMenu = () => {
    const list = listRef.current
    const trigger = triggerRef.current
    if (!list || !trigger || list.matches(':popover-open')) return
    trigger.focus({ preventScroll: true })
    setActiveIndex(Math.max(0, options.indexOf(value)))
    const rect = trigger.getBoundingClientRect()
    const gap = 6
    const below = window.innerHeight - rect.bottom - gap * 2
    const above = rect.top - gap * 2
    const alignAbove = below < options.length * 40 + 10 && above > below
    Object.assign(list.style, {
      left: `${rect.left}px`,
      width: `${rect.width}px`,
      maxHeight: `${alignAbove ? above : below}px`,
      top: alignAbove ? 'auto' : `${rect.bottom + gap}px`,
      bottom: alignAbove ? `${window.innerHeight - rect.top + gap}px` : 'auto',
    })
  }

  const choose = (option: string) => {
    listRef.current?.hidePopover()
    if (option !== value) onSelect(option)
  }

  const handleKey = (event: KeyboardEvent<HTMLButtonElement>) => {
    const isOpen = listRef.current?.matches(':popover-open')
    switch (event.key) {
      case 'ArrowUp':
      case 'ArrowDown':
        event.preventDefault()
        if (!isOpen) {
          event.currentTarget.click()
        } else {
          const direction = event.key === 'ArrowDown' ? 1 : -1
          setActiveIndex((index) => Math.max(0, Math.min(options.length - 1, index + direction)))
        }
        break
      case 'Home':
      case 'End':
        if (!isOpen) break
        event.preventDefault()
        setActiveIndex(event.key === 'Home' ? 0 : options.length - 1)
        break
      case 'Enter':
      case ' ':
        if (!isOpen) break
        event.preventDefault()
        choose(options[activeIndex])
        break
      case 'Escape':
        if (!isOpen) break
        event.preventDefault()
        listRef.current?.hidePopover()
        break
    }
  }

  return (
    <div className={`min-w-0 ${compact || inline ? 'flex shrink-0 items-center gap-3' : ''}`}>
      <label htmlFor={id} id={labelId} className={`${compact || inline ? '' : 'mb-1.5 '}block text-sm font-medium text-text-secondary`}>
        {label}
      </label>
      <button
        {...{ popovertarget: listId }}
        ref={triggerRef}
        id={id}
        type="button"
        role="combobox"
        disabled={disabled}
        aria-labelledby={labelId}
        aria-controls={listId}
        aria-expanded={open}
        aria-activedescendant={open ? optionId(activeIndex) : undefined}
        onClick={prepareMenu}
        onKeyDown={handleKey}
        onBlur={() => listRef.current?.hidePopover()}
        className={`field-control flex h-10 ${compact ? 'w-20 shrink-0' : inline ? 'w-44 shrink-0' : 'w-full'} items-center justify-between gap-2 text-left text-sm enabled:hover:border-purple/45 disabled:opacity-50`}
      >
        <span className="truncate">{value}</span>
        <ChevronDown size={16} aria-hidden="true"
          className={`shrink-0 text-text-muted motion-safe:transition-transform ${open ? 'rotate-180' : ''}`}
        />
      </button>
      <div
        {...{ popover: 'auto' }}
        ref={listRef}
        id={listId}
        role="listbox"
        aria-labelledby={labelId}
        onMouseDown={(event) => event.preventDefault()}
        className="settings-options"
      >
        {options.map((option, index) => (
          <div
            key={option}
            id={optionId(index)}
            role="option"
            aria-selected={value === option}
            data-highlighted={activeIndex === index}
            onClick={() => choose(option)}
            onMouseEnter={() => setActiveIndex(index)}
            className="flex min-h-9 cursor-pointer items-center gap-2 rounded-lg px-2.5 py-1.5 text-sm"
          >
            <Check size={15} aria-hidden="true" className={`shrink-0 ${value === option ? 'text-purple-light' : 'invisible'}`} />
            <span className="min-w-0 break-words">{option}</span>
          </div>
        ))}
      </div>
    </div>
  )
}
