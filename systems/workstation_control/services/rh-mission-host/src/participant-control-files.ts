import fs from 'node:fs'
import path from 'node:path'

/** Plain control files, shared by the control owner and its receipt reader.
 * An observation of an existing hold may never recreate the directory. */
export async function prepareControlDirectory(directory: string, existingOnly = false): Promise<void> {
  if (!path.isAbsolute(directory)) throw new Error('participant_control_path_invalid')
  if (!existingOnly) await fs.promises.mkdir(directory, { recursive: true, mode: 0o700 })
  let current = directory
  while (true) {
    const stat = await fs.promises.lstat(current)
    if (!stat.isDirectory() || stat.isSymbolicLink()) throw new Error('participant_control_directory_invalid')
    if (current === directory && process.platform !== 'win32') {
      if ((stat.mode & 0o077) !== 0 || (process.geteuid && stat.uid !== process.geteuid())) throw new Error('participant_control_directory_not_private')
    }
    const parent = path.dirname(current)
    if (parent === current) break
    current = parent
  }
}

export async function readControlRecord(directory: string, name: string, existingOnly = false): Promise<string | null> {
  if (!/^operation\.[a-f0-9]{64}\.json$/.test(name) && (existingOnly || name !== 'state.json')) {
    throw new Error('participant_control_path_invalid')
  }
  await prepareControlDirectory(directory, existingOnly)
  const filename = path.join(directory, name)
  let file: fs.promises.FileHandle
  try { file = await fs.promises.open(filename, fs.constants.O_RDONLY | (fs.constants.O_NOFOLLOW ?? 0)) }
  catch (error) { if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null; throw error }
  try {
    const before = await file.stat({ bigint: true })
    if (!before.isFile() || before.nlink !== 1n || (process.platform !== 'win32' && (before.mode & 0o077n) !== 0n)) {
      throw new Error('participant_control_file_invalid')
    }
    const raw = await file.readFile('utf8')
    const after = await file.stat({ bigint: true })
    if (before.size !== BigInt(Buffer.byteLength(raw)) || before.size !== after.size
        || before.mtimeNs !== after.mtimeNs || before.ctimeNs !== after.ctimeNs) throw new Error('participant_control_file_changed')
    if (existingOnly) {
      // An opened inode can remain readable through an unannounced rename.
      const named = await fs.promises.lstat(filename, { bigint: true })
      if (named.dev !== after.dev || named.ino !== after.ino || named.ctimeNs !== after.ctimeNs
          || named.mtimeNs !== after.mtimeNs || named.size !== after.size) throw new Error('participant_control_file_changed')
    }
    return raw
  } finally { await file.close() }
}
