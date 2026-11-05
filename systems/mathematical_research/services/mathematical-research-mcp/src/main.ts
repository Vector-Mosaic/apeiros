import { fileURLToPath } from "node:url";
import { verifyInstalledClient } from "./installation.js";
import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { ChildProcessMathematicalResearchValidationClient, installedAdapterOptions } from "./adapter.js";
import { stderrAudit, stderrStartupFailure } from "./audit.js";
import { createMathematicalResearchMcpServer } from "./server.js";
import { ExactProtocolVersionTransport } from "./transport.js";

async function main(): Promise<void> {
  const binding = await installedAdapterOptions(process.env);
  await verifyInstalledClient(binding, fileURLToPath(import.meta.url));
  const client = new ChildProcessMathematicalResearchValidationClient(binding);
  const server = createMathematicalResearchMcpServer(client, stderrAudit);
  const transport = new ExactProtocolVersionTransport(
    new StdioServerTransport(),
    undefined,
    stderrAudit,
  );
  await server.connect(transport);
}

main().catch(() => {
  stderrStartupFailure();
  process.exitCode = 1;
});
