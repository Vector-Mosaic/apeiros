from __future__ import annotations

import ast
import sys
import tempfile
import unittest
from pathlib import Path


PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
if str(PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.card13_attempt_bridge import (  # noqa: E402
    AttemptRuntimeBinding,
    Card13AttemptBridge,
)
from research_core.card13_nonsecret_qualification import (  # noqa: E402
    NONSECRET_COVERAGE_LEDGER,
    build_card13_nonsecret_fixture,
    run_card13_nonsecret_qualification,
)
from research_core.json_support import canonical_json_bytes  # noqa: E402
from systems.workstation_control.packages.research_attempt_adapter import (  # noqa: E402
    AttemptJournal,
    FakeAttemptProvider,
    FakeProviderBackend,
    FakeSourceVerifier,
    OutputArtifact,
    ProviderObservation,
    ProviderState,
    QualificationScope,
    ResearchAttemptAdapter,
    sha256_file,
)


class Card13NonsecretQualificationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name).resolve()
        self.fixture = build_card13_nonsecret_fixture(repo_root=REPO_ROOT)
        self.backend = FakeProviderBackend()
        self.provider = FakeAttemptProvider(self.backend)
        self.journal = AttemptJournal(self.root / "attempts.sqlite")
        self.adapter = ResearchAttemptAdapter(
            self.journal,
            [self.provider],
            source_verifier=FakeSourceVerifier(),
        )
        self.runtime_bindings = {}
        intent_documents = {}
        for arm in self.fixture.plan.arms:
            arm_root = self.root / "arms" / arm.case_id / arm.arm_id
            working = arm_root / "work"
            working.mkdir(parents=True)
            prompt = arm_root / "prompt.txt"
            prompt.write_bytes(
                canonical_json_bytes(
                    self.fixture.packets[arm.case_id].body_mapping()
                )
            )
            output = arm_root / "outputs"
            self.runtime_bindings[arm.arm_key] = AttemptRuntimeBinding(
                arm_key=arm.arm_key,
                provider_id=self.provider.provider_id,
                working_directory=str(working),
                prompt_path=str(prompt),
                output_root=str(output),
                qualification_scope=QualificationScope.NONSECRET,
            )
            intent_documents[arm.arm_key] = self.fixture.execution_intents[
                arm.arm_key
            ].document

        def finish_on_launch(request) -> None:
            attempt_output = Path(request.output_directory)
            attempt_output.mkdir(parents=True, exist_ok=True)
            artifact = attempt_output / "result.json"
            artifact.write_text(
                '{"kind":"synthetic_card","no_result":false}\n',
                encoding="utf-8",
            )
            self.backend.observations[request.attempt_id] = ProviderObservation(
                provider_id=self.provider.provider_id,
                provider_ref=f"fake:{request.attempt_id}",
                state=ProviderState.SUCCEEDED,
                detail_code="synthetic_succeeded",
                exit_code=0,
                artifacts=(
                    OutputArtifact(
                        name="result",
                        path=str(artifact),
                        sha256=sha256_file(artifact),
                        size_bytes=artifact.stat().st_size,
                    ),
                ),
            )

        self.backend.on_launch = finish_on_launch
        self.bridge = Card13AttemptBridge(
            repo_root=REPO_ROOT,
            attempt_adapter=self.adapter,
            freeze=self.fixture.freeze,
            plan=self.fixture.plan,
            authorization=self.fixture.authorization,
            dispatch_capability_digest=(
                self.fixture.dispatch_capability.capability_digest
            ),
            intent_documents=intent_documents,
            runtime_bindings=self.runtime_bindings,
        )

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_exact_sixteen_attempt_nonsecret_closeout(self) -> None:
        result = run_card13_nonsecret_qualification(
            repo_root=REPO_ROOT,
            fixture=self.fixture,
            attempt_bridge=self.bridge,
        )

        self.assertEqual(len(result.fixture.corpus.cases), 8)
        self.assertEqual(len(result.fixture.plan.arms), 16)
        self.assertEqual(len(result.attempt_ids), 16)
        self.assertEqual(len(set(result.attempt_ids)), 16)
        self.assertEqual(self.backend.launch_calls, 16)
        self.assertEqual(len(result.barrier_digests), 8)
        self.assertEqual(len(result.fake_custody_result_digests), 8)
        self.assertEqual(
            result.fixture.freeze.configuration.document["corpus_sha256"],
            result.fixture.corpus.corpus_content_digest,
        )
        self.assertNotEqual(
            result.fixture.corpus.corpus_content_digest,
            result.fixture.corpus.corpus_digest,
        )
        self.assertEqual(
            [event for event, _ in result.sealing_events],
            ["preselection"] * 16
            + ["output"] * 16
            + ["disposition"] * 16
            + ["barrier"] * 8,
        )

        receipt = result.receipt.document
        self.assertEqual(
            receipt["card13_status"], "software_qualified_restricted_blocked"
        )
        self.assertEqual(receipt["decision"], "restricted_gate_unavailable")
        self.assertEqual(receipt["custody_and_exposure"]["status"], "unavailable")
        self.assertEqual(receipt["blinded_capability"]["status"], "unavailable")
        self.assertEqual(receipt["mission_coordination"], "inactive")
        for field in (
            "canonical_effect",
            "mathematical_effect",
            "strategy_effect",
            "public_effect",
        ):
            self.assertEqual(receipt[field], "none")
        self.assertIn(
            "fake provider/source/custody integration only",
            receipt["operational_qualification"]["scope"],
        )

    def test_coverage_ledger_is_exactly_bound_to_existing_adversarial_tests(self) -> None:
        expected_requirements = {
            "coverage.arm-set-integrity",
            "coverage.unknown-late-cancel",
            "coverage.reveal-replay-binding",
            "coverage.packet-role-hygiene",
            "coverage.crash-recovery-failback",
            "coverage.budget-and-exact-attempt-count",
        }
        self.assertEqual(
            {item.requirement_id for item in NONSECRET_COVERAGE_LEDGER},
            expected_requirements,
        )
        locations = {
            "test_card13_contract.py": Path(__file__).with_name(
                "test_card13_contract.py"
            ),
            "test_card13_corpus.py": Path(__file__).with_name("test_card13_corpus.py"),
            "test_card13_lifecycle.py": Path(__file__).with_name(
                "test_card13_lifecycle.py"
            ),
            "test_card13_qualification.py": Path(__file__).with_name(
                "test_card13_qualification.py"
            ),
            "test_card13_nonsecret_qualification.py": Path(__file__),
            "test_adapter.py": (
                REPO_ROOT
                / "systems"
                / "workstation_control"
                / "packages"
                / "research_attempt_adapter"
                / "tests"
                / "test_adapter.py"
            ),
        }
        parsed_methods = {}
        for name, path in locations.items():
            tree = ast.parse(path.read_text(encoding="utf-8"))
            parsed_methods[name] = {
                node.name
                for parent in tree.body
                if isinstance(parent, ast.ClassDef)
                for node in parent.body
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
        for item in NONSECRET_COVERAGE_LEDGER:
            self.assertTrue(item.non_inference)
            for reference in item.test_refs:
                filename, method = reference.split("::", maxsplit=1)
                self.assertIn(filename, locations)
                self.assertIn(method, parsed_methods[filename], reference)


if __name__ == "__main__":
    unittest.main()
