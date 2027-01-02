const valid = (value: unknown): value is number =>
  typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 5

// A late config GET or a failed older write must not roll back a newer click.
export class ParallelSetting {
  private confirmed = 1
  private revision = 0
  private pending = 0
  private writes = Promise.resolve()

  constructor(private display: (value: number) => void) {}

  beginRead() {
    const version = this.pending ? -1 : ++this.revision
    return (value: unknown) => {
      if (version !== this.revision || !valid(value)) return
      this.confirmed = value
      this.display(value)
    }
  }

  select(value: number, persist: (value: number) => Promise<boolean>, readBack?: () => Promise<unknown>) {
    if (!valid(value)) return this.writes
    const version = ++this.revision
    this.pending++
    this.display(value)
    this.writes = this.writes.then(async () => {
      let saved = false
      try { saved = await persist(value) } catch { /* Restore the last confirmed value below. */ }
      this.pending--
      if (saved) this.confirmed = value
      else if (version === this.revision) {
        this.display(this.confirmed)
        // A lost HTTP response can follow a successful commit. Check the
        // server again without blocking subsequent writes or applying a stale GET.
        if (readBack) {
          const accept = this.beginRead()
          void readBack().then(accept).catch(() => {})
        }
      }
    })
    return this.writes
  }
}
