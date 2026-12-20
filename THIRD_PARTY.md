# Third-party notices

The [current license](LICENSE) applies only to material Justin Sublette
can license under those terms. [Previous MIT grants](LICENSES/MIT-previous.txt)
and third-party licenses remain in effect.

This repository also includes modifications
to the source of OpenAI Codex, distributed as seven patch files under
[the native runtime directory](systems/workstation_control/ops/native_codex/README.md#what-changes-upstream).
The patches identify the changes to the pinned upstream release. Preserve
the upstream [Apache License 2.0](systems/workstation_control/ops/native_codex/upstream/LICENSE)
and [NOTICE](systems/workstation_control/ops/native_codex/upstream/NOTICE),
including the credits for Ratatui. This project is independent of OpenAI.

The build recipes, manifests and lockfiles identify dependencies fetched
separately. Their respective licenses and terms apply to them. The software
checkout does not ship model weights, model access, a compiled Codex client,
a provider catalog, a literature collection or a live research database.
The [native build guide](systems/workstation_control/ops/native_codex/README.md#dependency-and-notices)
explains the additional inputs to an operator's local build.

The [BSD research edition](https://github.com/Vector-Mosaic/apeiros/releases/tag/bsd-research-97152)
and [separate manuscripts](https://github.com/Vector-Mosaic/mathematical-proofs)
have their own provenance and use terms. A reference to a paper, model
or dataset does not grant permission to redistribute it.
