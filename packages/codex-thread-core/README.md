# codex-thread-core

Codex CLI `app-server` boundary used by the [Mission Host](../../services/rh-mission-host/README.md).

The boundary binds each Goal to an explicit model/version policy, isolated working
directory and filesystem/network permission profile. It validates native identity,
delegation lineage, shared research reads and claim-specific submission grants.
Reads run independently of queued owner writes and capture custody. Completed
worker answers are captured once across duplicate native events. The boundary also
records observable execution, handles cancellation, and reconciles interrupted
Goals without silently relaunching them.

This package wraps the pinned Codex CLI with the narrow dynamic-tool inheritance
patch documented in [the runtime recipe](../../ops/native-codex/README.md).
It retains Codex's Linux sandbox. The Host supplies the pinned runtime configuration.
