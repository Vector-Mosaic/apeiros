# Research Attempt adapter

This Python package supplies the concrete execution and journal interfaces
imported by Research Core. An Attempt concerns a particular formal
assignment. A successful process invocation cannot approve the mathematics.

Read the [contracts](contracts.py), [adapter](adapter.py) and [journal](journal.py)
together. The [local fixture provider](fake_provider.py) can exercise
the interface without an external service. The [Codex provider](codex_exec_provider.py)
depends on a compatible installation and explicit operator authority.

Use the [Host guide](../../services/rh-mission-host/README.md) for service
startup and [the offline investigation](../../../../docs/reproducing.md)
to exercise the scientific authority checks without model requests.
