interface ProgressProps {
  label: string
  value?: number
  max?: number
  paused?: boolean
  verifying?: boolean
}

export default function ProgressBar({ label, value, max = 100, paused, verifying }: ProgressProps) {
  const current = typeof value === 'number' && Number.isFinite(value) && max > 0
    ? Math.min(max, Math.max(0, value)) : undefined
  // Keep a visible track as verification starts at 0/N. Unknown totals
  // pulse without pretending we know a percentage.
  const pulse = !paused && (current === undefined || (verifying && current === 0))
  return (
    <div role="progressbar" aria-label={label} aria-valuenow={current}
      aria-valuemin={current === undefined ? undefined : 0} aria-valuemax={current === undefined ? undefined : max}
      className={`relative h-1.5 overflow-hidden rounded-full ${verifying ? 'bg-purple/25' : 'bg-purple-ghost'}`}>
      {pulse && <div className="absolute inset-0 rounded-full bg-purple/30 motion-safe:animate-pulse" />}
      {current !== undefined && <div
        className="relative h-full rounded-full bg-gradient-to-r from-purple to-purple-light motion-safe:transition-[width] motion-safe:duration-300"
        style={{ width: `${100 * current / max}%` }}
      />}
    </div>
  )
}
