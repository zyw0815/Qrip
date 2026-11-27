export default function Toggle({
  enabled,
  onChange,
  labelledBy,
  describedBy,
}: {
  enabled: boolean
  onChange: (v: boolean) => void
  labelledBy: string
  describedBy: string
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={enabled}
      aria-labelledby={labelledBy}
      aria-describedby={describedBy}
      onClick={() => onChange(!enabled)}
      className={`relative h-6 w-11 shrink-0 rounded-full border transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-purple ${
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
