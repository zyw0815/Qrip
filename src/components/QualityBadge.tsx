export default function QualityBadge({ label }: { label: string }) {
  return (
    <span className="rounded-md bg-green-quality/10 px-2 py-0.5 text-xs font-medium text-green-quality">
      {label}
    </span>
  )
}
