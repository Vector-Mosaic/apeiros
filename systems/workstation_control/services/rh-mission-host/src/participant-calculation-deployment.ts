import fs from 'node:fs'
import type { JsonObject } from './mission-bridge.js'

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
    return { workspaceAvailableBytes, physical: { state: 'unconfigured' } }
  }
}
