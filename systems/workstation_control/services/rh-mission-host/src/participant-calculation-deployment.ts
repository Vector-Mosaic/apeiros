import fs from 'node:fs'
import type { JsonObject } from './mission-bridge.js'

/** Shared guest conditions. A reading never grants RAM and never reports
 * other participants' identities, processes, commands or scientific data. */
export function sharedGuestMemory(info: string, pressure: string | null): JsonObject {
  const bytes = (key: string): number | null => {
    const match = new RegExp('^' + key + ':\\s*(\\d+) kB$', 'm').exec(info)
    const value = match ? Number(match[1]) * 1024 : NaN
    return Number.isSafeInteger(value) && value >= 0 ? value : null
  }
  const available = bytes('MemAvailable'), total = bytes('MemTotal')
  if (available === null || !total || available > total) return { state: 'unavailable' }
  const stalls = pressure && /^full avg10=(\d+(?:\.\d+)?)(?: |$)/m.exec(pressure)
  const full = stalls ? Number(stalls[1]) : NaN
  return { state: 'observed', observedAt: new Date().toISOString(), totalBytes: total, availableBytes: available,
    anonymousBytes: bytes('AnonPages'), fileCacheBytes: bytes('Cached'), swapFreeBytes: bytes('SwapFree'),
    fullStallPercent10s: full >= 0 && full <= 100 ? full : null }
}

// Linux PSI counts time in which at least one runnable task was delayed.
// It is not utilization, and cannot identify the cause or owner of a stall.
export function sharedGuestContention(cpu: string | null, io: string | null, memory: string | null) {
  const delay = (reading: string | null) => {
    const field = reading && /^some avg10=(\d+(?:\.\d+)?)(?: |$)/m.exec(reading)
    const value = field ? Number(field[1]) : NaN
    return value >= 0 && value <= 100 ? value : null
  }
  return { cpuSomePercent10s: delay(cpu), ioSomePercent10s: delay(io), memorySomePercent10s: delay(memory) }
}

export async function sharedMemory(): Promise<JsonObject> {
  if (process.platform !== 'linux') return { state: 'unavailable' }
  const [info, pressure, cpu, io] = await Promise.all([
    fs.promises.readFile('/proc/meminfo', 'utf8').catch(() => ''),
    fs.promises.readFile('/proc/pressure/memory', 'utf8').catch(() => null),
    fs.promises.readFile('/proc/pressure/cpu', 'utf8').catch(() => null),
    fs.promises.readFile('/proc/pressure/io', 'utf8').catch(() => null),
  ])
  return { ...sharedGuestMemory(info, pressure), contention: sharedGuestContention(cpu, io, pressure) }
}

/** A source kit is distinct from a measured, immutable installation. Never
 * accept a managed package pin in a standalone researcher workspace. */
export class CalculationDeployment {
  async tools(): Promise<JsonObject> { return { state: 'unconfigured' } }

  async checkPackage(parameters: JsonObject): Promise<void> {
    if (Object.hasOwn(parameters, 'calculationPackage')) throw new Error('calculation_package_unavailable')
  }

  async storage(workspaceRoot: string): Promise<JsonObject> {
    let workspaceAvailableBytes: number | null = null
    try {
      if (await fs.promises.realpath(workspaceRoot) === workspaceRoot) {
        const stat = await fs.promises.statfs(workspaceRoot)
        const available = stat.bavail * stat.bsize
        if (Number.isSafeInteger(available) && available >= 0) workspaceAvailableBytes = available
      }
    } catch { /* A retained calculation can outlive its workspace. */ }
    return { workspaceAvailableBytes, physical: { state: 'unconfigured' }, sharedMemory: await sharedMemory() }
  }
}
