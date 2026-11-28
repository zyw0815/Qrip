export default function ProgressBar({ percent }: { percent: number }) {
  const clamped = Math.min(100, Math.max(0, percent))
  return (
    <div className="h-1.5 overflow-hidden rounded-full bg-purple-ghost">
      <div
        className="h-full rounded-full bg-gradient-to-r from-purple to-purple-light motion-safe:transition-[width] motion-safe:duration-300"
        style={{ width: `${clamped}%` }}
      />
    </div>
  )
}
