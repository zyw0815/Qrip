// The renderer never supplies URLs, filenames, versions, commands or hashes.
import { createHash, randomBytes, verify } from 'node:crypto'
import { promises as fs } from 'node:fs'
import path from 'node:path'
import { spawn } from 'node:child_process'
import { createInterface } from 'node:readline'
import { setTimeout as sleep } from 'node:timers/promises'

const releases = 'https://github.com/zyw0815/Qrip/releases/'
export const feed = releases + 'latest/download/Qrip-update.json'
const day = 86400000
const stable = /^(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})\.(0|[1-9]\d{0,4})$/
const maxManifest = 96 * 1024
type Phase = 'idle' | 'checking' | 'current' | 'available' | 'downloading' | 'waiting' | 'preparing' | 'installing' | 'error' | 'disabled'
type Failure = 'network' | 'invalid' | 'storage' | 'install' | 'rollback' | 'unpublished' | 'busy'
type Snapshot = { phase: Phase; automatic: boolean; version?: string; notes?: string; percent?: number; error?: Failure }
type Asset = { version: string; name: string; notes: string; bytes: number; sha256: string; url: string; envelope: string }
type Get = (url: string, signal: AbortSignal) => Promise<Response>
type Prepared = { commit(): void | Promise<void>; cancel(): void }
type Options = {
  current: string; platform: string; arch: string; enabled: boolean; publicKey: string
  cache: string; get: Get; store: { get(key: string): unknown; set(key: string, value: any): void }
  notify(state: Snapshot): void; idle(reserve: boolean): Promise<boolean>
  prepare(file: string, asset: Asset, signal: AbortSignal): Promise<Prepared>
  quit(): void; now?: () => number; delay?: (ms: number, signal: AbortSignal) => Promise<void>
}
class UpdateError extends Error {
  constructor(readonly code: Failure) { super(code) }
}
export function newer(a: string, b: string) {
  if (!stable.test(a) || !stable.test(b)) return false
  const left = a.split('.').map(Number), right = b.split('.').map(Number)
  const index = left.findIndex((part, i) => part !== right[i])
  return index >= 0 && left[index] > right[index]
}

export function readManifest(envelope: string, publicKey: string, platform: string, arch: string): Asset {
  try {
    if (envelope.length > maxManifest) throw Error()
    const { payload, signature } = JSON.parse(envelope)
    if (typeof payload !== 'string' || typeof signature !== 'string') throw Error()
    const data = Buffer.from(payload, 'base64')
    if (!verify(null, data, publicKey, Buffer.from(signature, 'base64'))) throw Error()
    const { schema, product, version, notes, files } = JSON.parse(data.toString('utf8'))
    if (schema !== 1 || product !== 'com.qrip.app' || typeof version !== 'string' || !stable.test(version)
        || typeof notes !== 'string' || notes.length > 12000) throw Error()
    const name = platform === 'darwin' && arch === 'arm64' ? 'Qrip-' + version + '-arm64.dmg'
      : platform === 'win32' && arch === 'x64' ? 'Qrip.Setup.' + version + '.exe' : ''
    if (!name) throw Error()
    const { bytes, sha256 } = files[name]
    if (!Number.isSafeInteger(bytes) || bytes < 1 || bytes > 1024 ** 3
        || typeof sha256 !== 'string' || !/^[a-f0-9]{64}$/.test(sha256)) throw Error()
    return { version, name, bytes, sha256, notes, envelope, url: releases + 'download/v' + version + '/' + name }
  } catch { throw new UpdateError('invalid') }
}

// Timeout inactivity, not the total download on slow connections. Never reuse
// a partial response or accept an unsigned fallback when GitHub is unreachable.
async function receive(get: Get, url: string, signal: AbortSignal, max: number, write: (data: Uint8Array) => Promise<void>) {
  const controller = new AbortController()
  const abort = () => controller.abort()
  signal.throwIfAborted()
  signal.addEventListener('abort', abort, { once: true })
  let timeout = setTimeout(abort, 30000)
  try {
    const response = await get(url, controller.signal)
    if (response.status === 404 && url === feed) throw new UpdateError('unpublished')
    if (response.status !== 200 || !response.body) throw new UpdateError('network')
    const final = new URL(response.url || url)
    if (final.protocol !== 'https:' || !['github.com', 'release-assets.githubusercontent.com',
      'objects.githubusercontent.com'].includes(final.hostname)) throw new UpdateError('invalid')
    if (Number(response.headers.get('content-length')) > max) throw new UpdateError('invalid')
    const reader = response.body.getReader()
    let size = 0
    for (;;) {
      const { done, value } = await reader.read()
      if (done) break
      size += value.byteLength
      if (size > max) throw new UpdateError('invalid')
      await write(value)
      clearTimeout(timeout)
      timeout = setTimeout(abort, 30000)
    }
    return size
  } catch (error) {
    if (error instanceof UpdateError) throw error
    throw new UpdateError('network')
  } finally {
    clearTimeout(timeout)
    signal.removeEventListener('abort', abort)
    abort()
  }
}

export class PublicUpdater {
  private state: Snapshot
  private candidate?: Asset
  private operation?: AbortController
  private timer?: ReturnType<typeof setTimeout>
  private now: () => number
  private delay: (ms: number, signal: AbortSignal) => Promise<void>
  constructor(private o: Options) {
    this.now = o.now || Date.now
    this.delay = o.delay || ((ms, signal) => sleep(ms, undefined, { signal }))
    const enabled = o.enabled && stable.test(o.current) && !!o.publicKey &&
      ((o.platform === 'darwin' && o.arch === 'arm64') || (o.platform === 'win32' && o.arch === 'x64'))
    this.state = { phase: enabled ? 'idle' : 'disabled', automatic: enabled && o.store.get('update-auto') !== false }
  }
  snapshot() { return { ...this.state } }
  private send(phase: Phase, fields: Partial<Snapshot> = {}) {
    this.state = { automatic: this.state.automatic, phase, ...fields }
    this.o.notify(this.snapshot())
  }
  start() {
    if (this.timer || this.state.phase === 'disabled') return
    void cleanCache(this.o.cache)
    const poll = () => {
      void this.check(false)
      this.timer = setTimeout(poll, 3600000)
    }
    this.timer = setTimeout(poll, 8000)
  }
  stop() { clearTimeout(this.timer); this.operation?.abort() }
  reportRollback() {
    if (this.state.phase !== 'disabled') this.send('error', { error: 'rollback' })
  }
  async check(manual: boolean) {
    if (this.operation || this.state.phase === 'disabled' || this.state.phase === 'installing' || this.state.phase === 'available') return
    const last = Number(this.o.store.get('update-last') || 0)
    if (!manual && (!this.state.automatic || !['idle', 'current'].includes(this.state.phase) ||
        (this.now() >= last && this.now() - last < day))) return
    const op = this.operation = new AbortController()
    this.candidate = undefined
    this.send('checking')
    try {
      const chunks: Buffer[] = []
      await receive(this.o.get, feed, op.signal, maxManifest, async chunk => { chunks.push(Buffer.from(chunk)) })
      const asset = readManifest(Buffer.concat(chunks).toString('utf8'), this.o.publicKey, this.o.platform, this.o.arch)
      if (op.signal.aborted || (!manual && !this.state.automatic)) return this.send('idle')
      this.o.store.set('update-last', this.now())
      if (!newer(asset.version, this.o.current)) return this.send(manual ? 'current' : 'idle')
      if (!manual && this.o.store.get('update-skip') === asset.version) return this.send('idle')
      this.candidate = asset
      this.send('available', { version: asset.version, notes: asset.notes })
    } catch (error) {
      if (!manual || op.signal.aborted) this.send('idle')
      else this.send('error', { error: error instanceof UpdateError ? error.code : 'network' })
    } finally { this.operation = undefined }
  }
  action(action: string) {
    if (this.state.phase === 'disabled' || this.state.phase === 'installing') return this.snapshot()
    if (action === 'enable' || action === 'disable') {
      const automatic = action === 'enable'
      this.o.store.set('update-auto', automatic)
      this.send(this.state.phase, { ...this.state, automatic })
    } else if (action === 'check' && !this.operation) {
      void this.check(true)
    } else if (action === 'cancel' && this.operation) {
      this.operation.abort()
    } else if (!this.operation && action === 'install' && this.state.phase === 'available' && this.candidate) {
      void this.install(this.candidate)
    } else if (!this.operation && ['later', 'skip'].includes(action)) {
      if (this.state.phase === 'available' && this.candidate) {
        if (action === 'skip') this.o.store.set('update-skip', this.candidate.version)
        this.o.store.set('update-last', this.now())
      }
      this.candidate = undefined
      this.send('idle')
    }
    return this.snapshot()
  }
  private async download(asset: Asset, file: string, signal: AbortSignal) {
    for (let attempt = 0; ; attempt++) {
      signal.throwIfAborted()
      const out = await fs.open(file, 'wx', 0o600)
      try {
        const digest = createHash('sha256')
        let bytes = 0, previous = -1
        const size = await receive(this.o.get, asset.url, signal, asset.bytes, async data => {
          try { await out.writeFile(data) } catch { throw new UpdateError('storage') }
          digest.update(data)
          bytes += data.length
          const percent = Math.floor(100 * bytes / asset.bytes)
          if (previous !== percent) {
            this.send('downloading', { version: asset.version, percent })
            previous = percent
          }
        })
        if (size < asset.bytes) throw new UpdateError('network')
        if (digest.digest('hex') !== asset.sha256) throw new UpdateError('invalid')
        return
      } catch (error) {
        if (!(error instanceof UpdateError) || error.code !== 'network' || attempt === 2) throw error
      } finally { await out.close() }
      await fs.unlink(file)
      await this.delay(1000 * (attempt + 1), signal)
    }
  }
  private async install(asset: Asset) {
    const op = this.operation = new AbortController()
    let dir: string | undefined, prepared: Prepared | undefined, committed = false
    const version = asset.version
    this.send('downloading', { version, percent: 0 })
    try {
      await fs.mkdir(this.o.cache, { recursive: true, mode: 0o700 })
      dir = await fs.mkdtemp(path.join(this.o.cache, 'job-'))
      const file = path.join(dir, asset.name)
      await this.download(asset, file, op.signal)
      op.signal.throwIfAborted()
      for (;;) {
        op.signal.throwIfAborted()
        if (await this.o.idle(false)) {
          op.signal.throwIfAborted()
          this.send('preparing', { version })
          prepared = await this.o.prepare(file, asset, op.signal)
          op.signal.throwIfAborted()
          // The second check also closes the backend's admission gate. A new
          // download queued while mounting the DMG must win this race.
          if (await this.o.idle(true)) break
          prepared.cancel()
          prepared = undefined
        }
        op.signal.throwIfAborted()
        this.send('waiting', { version })
        await this.delay(4000, op.signal)
      }
      op.signal.throwIfAborted()
      this.send('installing', { version })
      await prepared!.commit()
      committed = true
      this.o.quit()
    } catch (error) {
      if (op.signal.aborted) this.send('idle')
      else this.send('error', { error: error instanceof UpdateError ? error.code : this.state.phase === 'preparing' ? 'install' : 'storage' })
    } finally {
      if (!committed) {
        prepared?.cancel()
        if (dir) await removeJob(dir).catch(() => {})
      }
      this.operation = undefined
    }
  }
}

// The running Windows helper cannot delete itself. Pick up only our own
// expired jobs on a later startup, never traverse a mounted disk image.
export async function cleanCache(cache: string) {
  const entries = await fs.readdir(cache, { withFileTypes: true }).catch(() => [])
  for (const entry of entries) {
    if (!entry.isDirectory() || !/^job-[a-zA-Z0-9]{6}$/.test(entry.name)) continue
    const dir = path.join(cache, entry.name)
    try {
      if (Date.now() - (await fs.lstat(dir)).mtimeMs < day) continue
      await removeJob(dir)
    } catch { /* Another updater or a read-only volume owns the files. */ }
  }
}

async function removeJob(dir: string) {
  for (const entry of await fs.readdir(dir, { withFileTypes: true })) {
    if (entry.isFile() && /^(?:qrip-update(?:\.exe)?|Qrip-(?:[0-9]+\.){2}[0-9]+-arm64\.dmg|Qrip\.Setup\.(?:[0-9]+\.){2}[0-9]+\.exe)$/.test(entry.name)) {
      await fs.unlink(path.join(dir, entry.name))
    }
  }
  await fs.rmdir(dir)
}

// Run the packaged helper from a private scratch folder, not the installation
// it will replace. It may stage a candidate, but cannot install on EOF.
export async function prepareInstaller(resources: string, cache: string, file: string, asset: Asset,
  signal: AbortSignal, backendPid: number, current: string): Promise<Prepared> {
  const name = process.platform === 'win32' ? 'qrip-update.exe' : 'qrip-update'
  const helper = path.join(path.dirname(file), name)
  await fs.copyFile(path.join(resources, 'public-updater', name), helper)
  signal.throwIfAborted()
  return new Promise((resolve, reject) => {
    const child = spawn(helper, [], {
      detached: true, windowsHide: true, stdio: ['pipe', 'pipe', 'ignore'], cwd: path.dirname(file),
    })
    let accepted: (() => void) | undefined
    let declined: ((error: Error) => void) | undefined
    let closed = false
    const lines = createInterface({ input: child.stdout })
    const fail = () => {
      if (closed) return
      closed = true
      clearTimeout(timer)
      signal.removeEventListener('abort', cancel)
      child.stdin.destroy()
      lines.close()
      const error = new UpdateError('install')
      reject(error)
      declined?.(error)
    }
    const cancel = () => { child.stdin.end(); fail() }
    let timer = setTimeout(cancel, 180000)
    signal.addEventListener('abort', cancel, { once: true })
    child.once('error', fail)
    child.once('exit', fail)
    child.stdin.on('error', fail)
    child.stdout.on('error', fail)
    lines.on('line', line => {
      if (closed) return
      if (line === 'committed' && accepted) {
        closed = true
        clearTimeout(timer)
        lines.close()
        child.stdout.destroy()
        child.unref()
        accepted()
        return
      }
      if (line !== 'ready' || accepted) return fail()
      clearTimeout(timer)
      resolve({
        cancel,
        commit() {
          signal.removeEventListener('abort', cancel)
          if (closed || child.exitCode !== null || child.stdin.destroyed) throw new UpdateError('install')
          return new Promise<void>((ok, rejectCommit) => {
            accepted = ok
            declined = rejectCommit
            timer = setTimeout(fail, 5000)
            child.stdin.end('commit\n')
          })
        },
      })
    })
    child.stdin.write(JSON.stringify({
      executable: process.execPath, parent: process.pid, backend: backendPid, current,
      version: asset.version, file, envelope: asset.envelope, cache, nonce: randomBytes(16).toString('hex'),
    }) + '\n')
  })
}
