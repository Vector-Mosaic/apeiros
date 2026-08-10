import { StdioServerTransport } from "@modelcontextprotocol/sdk/server/stdio.js";
import { ChildProcessMathematicalResearchValidationClient } from "./adapter.js";
import { stderrAudit, stderrStartupFailure } from "./audit.js";
import { createMathematicalResearchMcpServer } from "./server.js";
import { ExactProtocolVersionTransport } from "./transport.js";

async function main(): Promise<void> {
  const client = new ChildProcessMathematicalResearchValidationClient();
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
