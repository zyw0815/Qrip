export default function Toggle({
  enabled,
  onChange,
  labelledBy,
  describedBy,
  disabled = false,
}: {
  enabled: boolean
  onChange: (v: boolean) => void
  labelledBy: string
  describedBy: string
  disabled?: boolean
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      disabled={disabled}
      onClick={() => onChange(!enabled)}
      className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors disabled:cursor-not-allowed disabled:opacity-50 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-purple ${
        enabled ? 'border-purple bg-purple' : 'border-border bg-bg-input'
      }`}
    >
      <span
        aria-hidden="true"
        className={`absolute left-0.5 top-0.5 h-[18px] w-[18px] rounded-full motion-safe:transition-transform ${
          enabled ? 'translate-x-5 bg-bg-deep shadow-sm' : 'bg-current text-text-muted'
        }`}
      />
    </button>
  )
}
