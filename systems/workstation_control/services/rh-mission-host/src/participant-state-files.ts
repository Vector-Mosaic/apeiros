import { createHash, randomUUID } from 'node:crypto'
import fs from 'node:fs'
import path from 'node:path'
import { parentPort, Worker, workerData } from 'node:worker_threads'
import { readControlRecord } from './participant-control-files.js'

const digest = (value: string): string => createHash('sha256').update(value).digest('hex')

/** Only the state owner selects content, references and order. No callback,
 * old snapshot, open handle, native authority or ambient credentials cross. */
export interface ParticipantPublication {
  records: { id: string; kind: 'control' | 'payload'; sha256: string; text: string }[]
  index: string
  obsolete: { id: string; sha256: string }[]
}

const publisherRole = 'participant-state-publication-v1'
type Request = { id: string; filename: string; publication: ParticipantPublication }
  | { id: string; receipt: string; directory: string }
type Reply = { id: string; ok: true; raw?: string | null } | { id: string; ok: false; message: string; code?: string }
type Completion = { reading: boolean; resolve: (raw: string | null | undefined) => void; reject: (error: Error) => void }

/** The existing Store tail still owns every admission through confirmation.
 * Send the complete ordered filesystem operation once. Reentering the Host
 * event loop at each open, write, sync and close can stall an entire switch.
 * An idle isolate carries no Store state and never keeps the Host alive. */
class DiskPublisher {
  private static current?: DiskPublisher
  private readonly worker = new Worker(new URL(import.meta.url), {
    name: 'participant-files', workerData: publisherRole, execArgv: [], env: {},
  })
  private readonly pending = new Map<string, Completion>()
  private idle?: NodeJS.Timeout
  private failure?: Error

  static async submit(filename: string, publication: ParticipantPublication): Promise<void> {
    const owner = DiskPublisher.current ??= new DiskPublisher()
    await owner.send({ id: randomUUID(), filename, publication })
  }

  static async readReceipt(directory: string, receipt: string): Promise<string | null> {
    const owner = DiskPublisher.current ??= new DiskPublisher()
    const raw = await owner.send({ id: randomUUID(), directory, receipt })
    if (raw === undefined) throw new Error('Missing participant receipt response')
    return raw
  }

  private constructor() {
    this.worker.on('message', (reply: Reply) => {
      if (this.failure) return
      const current = this.pending.get(reply?.id)
      if (!current || (reply.ok !== true && reply.ok !== false)
          || (reply.ok && (current.reading ? reply.raw !== null && typeof reply.raw !== 'string' : reply.raw !== undefined))) {
        this.fail(new Error('Unexpected participant publication response'))
        return
      }
      this.pending.delete(reply.id)
      if (reply.ok) current.resolve(reply.raw)
      else current.reject(Object.assign(new Error(reply.message), { code: reply.code }))
      if (!this.pending.size) {
        this.worker.unref()
        this.idle = setTimeout(() => {
          if (this.pending.size || DiskPublisher.current !== this) return
          DiskPublisher.current = undefined
          void this.worker.terminate()
        }, 15_000).unref()
      }
    })
    this.worker.on('messageerror', (error: Error) => this.fail(error))
    this.worker.on('error', (error: Error) => this.fail(error))
    this.worker.on('exit', () => {
      clearTimeout(this.idle)
      if (DiskPublisher.current === this) DiskPublisher.current = undefined
      // Never retry a possibly committed index. Only after the old executor
      // has exited can a fenced Store reconcile actual bytes with load().
      const error = this.failure ?? new Error('Participant publication worker exited without confirmation')
      for (const task of this.pending.values()) task.reject(error)
      this.pending.clear()
    })
  }

  private fail(error: Error): void {
    if (this.failure) return
    this.failure = error
    clearTimeout(this.idle)
    if (DiskPublisher.current === this) DiskPublisher.current = undefined
    void this.worker.terminate()
  }

  private send(request: Request): Promise<string | null | undefined> {
    clearTimeout(this.idle)
    this.worker.ref()
    return new Promise<string | null | undefined>((resolve, reject) => {
      this.pending.set(request.id, { reading: 'receipt' in request, resolve, reject })
      try { this.worker.postMessage(request) }
      catch (error) { this.fail(error instanceof Error ? error : new Error('Participant publication failed')) }
    })
  }
}

/** The control lock owns ordering and interpretation. The existing file
 * worker reads a named receipt on every request, retaining no control state. */
export function readParticipantReceipt(directory: string, receipt: string): Promise<string | null> {
  return DiskPublisher.readReceipt(directory, receipt)
}

export class ParticipantStateFiles {
  constructor(readonly filename: string) {}

  static {
    if (parentPort && workerData === publisherRole) {
      const port = parentPort
      port.on('messageerror', (error: Error) => { throw error })
      port.on('message', async (request: Request) => {
        const { id } = request
        let response: Reply
        try {
          if ('receipt' in request) {
            response = { id, ok: true, raw: await readControlRecord(request.directory, request.receipt, true) }
          } else {
            await new ParticipantStateFiles(request.filename).writePublication(request.publication)
            response = { id, ok: true }
          }
        } catch (error) {
          response = { id, ok: false, message: error instanceof Error ? error.message : 'Participant publication failed',
            code: (error as NodeJS.ErrnoException)?.code }
        }
        port.postMessage(response)
      })
    }
  }

  protected dispatchPublication(publication: ParticipantPublication): Promise<void> {
    return DiskPublisher.submit(this.filename, publication)
  }

  protected async writePublication(publication: ParticipantPublication): Promise<void> {
    for (const { id, kind, sha256, text } of publication.records) await this.writeContent(id, kind, sha256, text)
    await this.atomicWrite(this.filename, publication.index)
    // Superseded controls become unreferenced only after the durable index
    // replacement. Immutable input revisions and original results survive.
    for (const { id, sha256 } of publication.obsolete) {
      await this.removeControl(id, sha256)
      await this.syncDirectory(path.dirname(this.contentPath(id, 'control', sha256)))
    }
  }

  protected contentPath(executionId: string, kind: 'control' | 'payload', sha256: string): string {
    return path.join(`${this.filename}.records`, 'executions', digest(executionId), `${kind}-${sha256}.json`)
  }

  protected async readPrivate(filename: string): Promise<string>
  protected async readPrivate(filename: string, encoding: null): Promise<Buffer>
  protected async readPrivate(filename: string, encoding: null | 'utf8' = 'utf8'): Promise<string | Buffer> {
    const stat = await fs.promises.lstat(filename)
    if (!stat.isFile() || stat.isSymbolicLink() || stat.nlink !== 1 ||
        (process.platform !== 'win32' && (stat.mode & 0o077) !== 0)) throw new Error('Participant state is not a private regular file')
    return encoding === null ? fs.promises.readFile(filename) : fs.promises.readFile(filename, 'utf8')
  }

  protected async readContent(id: string, kind: 'control' | 'payload', sha256: string): Promise<string> {
    const text = await this.readPrivate(this.contentPath(id, kind, sha256))
    if (digest(text) !== sha256) throw new Error('Participant retained record content changed')
    return text
  }

  protected async removeControl(id: string, sha256: string): Promise<void> {
    try {
      await this.readContent(id, 'control', sha256)
      await fs.promises.unlink(this.contentPath(id, 'control', sha256))
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
  }

  protected async confirmIndexDurability(): Promise<void> {
    const file = await fs.promises.open(this.filename, 'r')
    try { await file.sync() } finally { await file.close() }
    await this.syncDirectory(path.dirname(this.filename))
  }

  private async writeContent(id: string, kind: 'control' | 'payload', sha256: string, text: string): Promise<void> {
    const filename = this.contentPath(id, kind, sha256)
    try {
      if (await this.readPrivate(filename) !== text) throw new Error('Participant immutable record content changed')
      // This can be an unreferenced candidate from an interrupted publication.
      // Confirm its durability before a new index makes it authoritative.
      const existing = await fs.promises.open(filename, 'r')
      try { await existing.sync() } finally { await existing.close() }
      await this.syncDirectory(path.dirname(filename))
      return
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    await this.atomicWrite(filename, text)
  }

  private async ensureDirectory(directory: string): Promise<void> {
    try { await fs.promises.mkdir(directory, { mode: 0o700 }) } catch (error) {
      const code = (error as NodeJS.ErrnoException).code
      if (code === 'ENOENT') {
        await this.ensureDirectory(path.dirname(directory))
        await this.ensureDirectory(directory)
        return
      }
      if (code !== 'EEXIST') throw error
    }
    const stat = await fs.promises.lstat(directory)
    if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('Participant state directory is not private')
    // A newly created directory entry must be durable before an index can
    // publish a path beneath it. Existing ancestors are never chmodded.
    await this.syncDirectory(path.dirname(directory))
  }

  protected async syncDirectory(directory: string): Promise<void> {
    if (process.platform === 'win32') return
    const parent = await fs.promises.open(directory, 'r')
    try { await parent.sync() } finally { await parent.close() }
  }

  private async atomicWrite(filename: string, text: string): Promise<void> {
    const directory = path.dirname(filename)
    await this.ensureDirectory(directory)
    const temporary = `${filename}.${randomUUID()}.tmp`
    const file = await fs.promises.open(temporary, 'wx', 0o600)
    try { await file.writeFile(text, 'utf8'); await file.sync() } finally { await file.close() }
    await fs.promises.rename(temporary, filename)
    await this.syncDirectory(directory)
  }
}
