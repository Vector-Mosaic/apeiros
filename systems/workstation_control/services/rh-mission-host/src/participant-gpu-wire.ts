import { createHash } from 'node:crypto'
import net from 'node:net'

/** Numerical data only. The release and job are selected by the Host. No path,
 * language source, shell text, account or participant identity goes on the wire. */
export const GPU_TILE_BYTES = 16 * 1024 * 1024
export const GPU_TILE_COST = 2 ** 37
export const GPU_TILE_BATCHES = 4096
const HEADER = 144
const EMPTY = '0'.repeat(64)
export const gpuDigest = (data: string | Buffer): string => createHash('sha256').update(data).digest('hex')
export function gpuHex(value: unknown): value is string {
  return typeof value === 'string' && value.length === 64 && value !== EMPTY && /^[0-9a-f]{64}$/.test(value)
}
function check(condition: unknown): asserts condition {
  if (!condition) throw new Error('invalid GPU numerical frame')
}

/** Reject malformed, nonresident and overlarge requests before touching the
 * transport. The controller also checks the complete typed expression and
 * reserves resources against the physical device before dispatch. */
export function recurrenceOutputSize(request: Buffer): number {
  check(request.length >= 56 && request.length <= GPU_TILE_BYTES &&
    request.subarray(0, 8).equals(Buffer.from('RHMATH02')))
  const u = (word: number) => request.readUInt32LE(4 * word)
  const lanes = u(3), nodes = u(4), columns = u(5), batches = u(6)
  check(u(2) === 6 && lanes > 0 && nodes > 0 && nodes <= 255 && columns <= 32
    && batches > 0 && batches <= GPU_TILE_BATCHES && u(7) === nodes && u(8) === 1 && u(9) === 1)
  const resultSize = 4 * lanes * batches
  check(request.length === 40 + 16 * (1 + nodes) + 4 * lanes * columns + 16 * batches && resultSize <= GPU_TILE_BYTES)
  const modulus = u(10), rounds = u(11), inputs = 8 + columns
  check(modulus !== 1 && modulus < 2 ** 31 && rounds > 0 && rounds <= 65535
    && BigInt(Math.max(lanes, 65536)) * BigInt(nodes * batches * rounds) <= BigInt(GPU_TILE_COST)
    && u(12) < inputs + nodes && u(13) < inputs + nodes)
  for (let i = 0; i < nodes; i++) {
    const at = 14 + 4 * i, bound = inputs + i
    const tag = u(at), a = u(at + 1), b = u(at + 2), c = u(at + 3)
    check(tag <= 13 && (modulus === 0 || tag <= 6))
    if (tag === 0) check((modulus === 0 || a < modulus) && b === 0 && c === 0)
    else check(a < bound && (tag === 12 ? b === 0 : b < bound) && (tag === 6 ? c < bound : c === 0))
  }
  return resultSize
}

export type TilePin = { release: string; job: string; input_sha256: string; output_bytes: number }
export type TileCall =
  | { kind: 1; request: Buffer }
  | { kind: 2 }
  | { kind: 3; result_sha256: string }
export type TileResponse =
  | { code: 1; result_sha256: string; result: Buffer }
  | { code: 3; result_sha256: string }
  | { code: 2 | 4 | 5 | 6 }

function encode(pin: TilePin, call: TileCall): Buffer {
  const size = call.kind === 1 ? call.request.length : 0
  check(gpuHex(pin.release) && gpuHex(pin.job) && gpuHex(pin.input_sha256)
    && Number.isSafeInteger(pin.output_bytes) && pin.output_bytes > 0 && pin.output_bytes <= GPU_TILE_BYTES)
  if (call.kind === 1) check(recurrenceOutputSize(call.request) === pin.output_bytes && gpuDigest(call.request) === pin.input_sha256)
  if (call.kind === 3) check(gpuHex(call.result_sha256) && call.result_sha256 !== EMPTY)
  const header = Buffer.alloc(HEADER)
  header.write('RHGPUT01')
  header.writeUInt32LE(call.kind, 8)
  header.writeUInt32LE(size, 12)
  header.write(pin.release, 16, 32, 'hex')
  header.write(pin.job, 48, 32, 'hex')
  header.write(pin.input_sha256, 80, 32, 'hex')
  if (call.kind === 3) header.write(call.result_sha256, 112, 32, 'hex')
  return header
}

function decode(pin: TilePin, call: TileCall, sent: Buffer, response: Buffer): TileResponse {
  check(response.length >= HEADER && response.subarray(0, 8).equals(Buffer.from('RHGPUA01'))
    && response.subarray(16, 112).equals(sent.subarray(16, 112)))
  const code = response.readUInt32LE(8)
  const result_sha256 = response.toString('hex', 112, HEADER)
  const size = response.readUInt32LE(12)
  check(size === response.length - HEADER)
  if (code === 1) {
    const result = response.subarray(HEADER)
    check(call.kind !== 3 && size === pin.output_bytes && result_sha256 !== EMPTY && gpuDigest(result) === result_sha256)
    return { code, result_sha256, result }
  }
  check(size === 0)
  if (code === 3) {
    check(result_sha256 !== EMPTY && (call.kind !== 3 || result_sha256 === call.result_sha256))
    return { code, result_sha256 }
  }
  check(result_sha256 === EMPTY && (code === 2 || code === 4 || code === 5 || code === 6))
  return { code }
}

/** Exactly one request plus write EOF and one authenticated reply plus EOF.
 * A timeout is an unknown outcome. It never proves a deferred attempt. */
export async function exchangeTile(socketPath: string, pin: TilePin, call: TileCall,
  beforeSend: () => Promise<void>, deadlineMs = call.kind === 3 ? 15_000 : 180_000,
  active: () => boolean = () => true): Promise<TileResponse> {
  const sent = encode(pin, call)
  return new Promise<TileResponse>((resolve, reject) => {
    const socket = net.createConnection({ path: socketPath, allowHalfOpen: true })
    const maximum = HEADER + (call.kind === 3 ? 0 : pin.output_bytes)
    let frame: Buffer | undefined
    let bytes = 0, issued = false, ended = false
    const timer = setTimeout(() => socket.destroy(new Error('GPU response deadline')), deadlineMs)
    // The controller keeps responsibility for all received requests. Release
    // this reader promptly on a hold without cancelling an admitted tile.
    const monitor = setInterval(() => {
      try { if (active()) return } catch { /* lost admission */ }
      socket.destroy(new Error('GPU reader held'))
    }, 250)
    socket.on('connect', () => {
      void beforeSend().then(() => {
        if (socket.destroyed) return
        issued = true
        if (call.kind === 1) { socket.write(sent); socket.end(call.request) }
        else socket.end(sent)
      }).catch(() => socket.destroy(new Error('GPU operation no longer current')))
    })
    socket.on('data', (chunk: Buffer) => {
      if (!issued || bytes + chunk.length > maximum) return socket.destroy(new Error('unexpected GPU response'))
      frame ??= Buffer.allocUnsafe(maximum)
      chunk.copy(frame, bytes)
      bytes += chunk.length
    })
    socket.once('error', reject)
    socket.once('end', () => {
      ended = true
      try {
        check(issued && frame)
        resolve(decode(pin, call, sent, frame.subarray(0, bytes)))
      } catch (error) { reject(error) }
      socket.destroy()
    })
    socket.once('close', () => {
      clearTimeout(timer)
      clearInterval(monitor)
      if (!ended) reject(new Error('GPU response interrupted'))
    })
  })
}
