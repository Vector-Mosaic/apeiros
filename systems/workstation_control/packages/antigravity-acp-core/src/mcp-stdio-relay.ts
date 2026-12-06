import net from 'node:net'
import readline from 'node:readline'

/**
 * Tiny standalone MCP stdio-to-Unix-socket relay spawned by `agy acp`.
 * Speaks newline-delimited JSON-RPC 2.0 on stdio and forwards each frame verbatim
 * to the Host-owned Unix domain socket at `process.argv[2]`.
 */
function main(): void {
  const socketPath = process.argv[2]
  if (!socketPath) {
    process.stderr.write('mcp-stdio-relay requires a Unix socket path argument\n')
    process.exit(2)
  }

  const pendingWrites: string[] = []
  let connected = false
  let closed = false

  const socket = net.createConnection(socketPath, () => {
    connected = true
    while (pendingWrites.length > 0 && !closed) {
      const frame = pendingWrites.shift()!
      socket.write(frame)
    }
  })

  const socketReader = readline.createInterface({ input: socket, crlfDelay: Infinity })
  socketReader.on('line', (line) => {
    if (!line.trim()) return
    process.stdout.write(`${line}\n`)
  })

  const stdinReader = readline.createInterface({ input: process.stdin, crlfDelay: Infinity })
  stdinReader.on('line', (line) => {
    if (!line.trim()) return
    const frame = `${line}\n`
    if (connected && !closed) {
      socket.write(frame)
    } else if (!closed) {
      pendingWrites.push(frame)
    }
  })

  const shutdown = (code: number) => {
    if (closed) return
    closed = true
    stdinReader.close()
    socketReader.close()
    socket.destroy()
    process.exit(code)
  }

  stdinReader.once('close', () => shutdown(0))
  socket.once('close', () => shutdown(0))
  socket.once('error', () => shutdown(1))
}

main()
