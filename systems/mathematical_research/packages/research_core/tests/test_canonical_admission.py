from __future__ import annotations

import copy
import hashlib
import json
import subprocess
import tempfile
import unittest
from pathlib import Path

from research_core.project_preparation import BSD_STATE_PATH, load_bsd_preparation_source, validate_bsd_research_state
from research_core.scientific_target import BSD, RH
from research_core.candidate_a1_triage import CandidateA1Ref
from research_core.canonical_admission import (
    CanonicalAdmissionError,
    admitted_result_from_decision,
    prepare_admitted_research_state,
    preview_admitted_result,
    write_admitted_result,
)
from research_core.complete_claim_admission import (
    ADMISSION_ADMITTER_ROLE,
    ADMISSION_DECISION_AUTHORIZE,
    ADMISSION_DECISION_REJECT,
    AdmissionActorProvenance,
    AdmissionEvidenceRef,
    AdmissionMaterialObjection,
    AdmissionOwnerRevisionRef,
    prepare_admission_decision,
)


REPO_ROOT = Path(__file__).resolve().parents[5]
STATE_RELATIVE = Path(
    "systems/mathematical_research/projects/riemann_hypothesis/research_state.json"
)
STATE_PATH = REPO_ROOT / STATE_RELATIVE


def _sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


class CanonicalAdmissionTests(unittest.TestCase):
    def decision(self, candidate_disposition: str = "proof", disposition: str = ADMISSION_DECISION_AUTHORIZE, *,
                 project=RH, candidate_id=None):
        candidate = CandidateA1Ref(
            mission_id=f"mission.{project.selector}.autonomous.test",
            candidate_id=candidate_id if candidate_id is not None else f"candidate.{project.selector}.{candidate_disposition}.test",
            revision=3,
            digest_sha256="a" * 64,
        )
        reject_kwargs = {}
        if disposition == ADMISSION_DECISION_REJECT:
            reject_kwargs = {
                "objections": (
                    AdmissionMaterialObjection(
                        "The terminal implication omits one required case.",
                        "the exact frozen final implication",
                        "Without it the complete claim does not follow.",
                    ),
                ),
                "cited_basis": (
                    AdmissionOwnerRevisionRef(
                        "candidate", candidate.candidate_id, candidate.revision,
                        candidate.digest_sha256,
                    ),
                ),
            }
        return prepare_admission_decision(
            project_id=project.project_id,
            candidate_ref=candidate,
            case_ref=AdmissionEvidenceRef(
                evidence_id="evidence:complete-claim-admission-case:" + "b" * 64,
                revision=1,
                payload_sha256="c" * 64,
            ),
            review_ref=AdmissionEvidenceRef(
                evidence_id="evidence:complete-claim-admission-review:" + "d" * 64,
                revision=1,
                payload_sha256="e" * 64,
            ),
            admitter=AdmissionActorProvenance(
                role=ADMISSION_ADMITTER_ROLE,
                identity="admitter:test",
                thread_id="thread:admitter",
                root_thread_id="thread:root",
                parent_thread_id="thread:root",
                assignment_id="assignment:admit",
                context_id="context:admit",
                context_revision=1,
                context_digest_sha256="f" * 64,
                grant_id="grant:admit",
                grant_digest_sha256="1" * 64,
            ),
            disposition=disposition,
            decision_basis="Exact independent Admission review has no material objection.",
            candidate_disposition=candidate_disposition,
            exact_claim=(
                project.statement if candidate_disposition == "proof" else
                ("There exists an elliptic curve over Q whose analytic and Mordell–Weil ranks differ."
                 if project == BSD else "A nontrivial zeta zero has real part other than 1/2.")
            ),
            **reject_kwargs,
        )

    def test_symmetric_authorized_decisions_derive_exact_project_results(self) -> None:
        for candidate_disposition, result_disposition in (
            ("proof", "proved"),
            ("disproof", "disproved"),
        ):
            with self.subTest(candidate_disposition=candidate_disposition):
                decision = self.decision(candidate_disposition)
                result = admitted_result_from_decision(decision)
                self.assertEqual(result["disposition"], result_disposition)
                self.assertEqual(result["candidate_ref"], decision.candidate_ref.to_payload())
                self.assertEqual(
                    result["admission_decision_ref"],
                    {
                        "decision_id": decision.evidence.evidence_id,
                        "digest_sha256": decision.payload_digest,
                    },
                )

    def test_decision_alone_changes_only_project_terminal_truth(self) -> None:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"))
        original = copy.deepcopy(state)
        decision = self.decision("proof", candidate_id="2-hankel-ladders")
        prepared, result, replayed = prepare_admitted_research_state(state, decision)
        self.assertFalse(replayed)
        self.assertEqual(prepared["project"]["proof_status"], "proved")
        self.assertEqual(prepared["project"]["admitted_result"], result)
        self.assertEqual(result["candidate_ref"], decision.candidate_ref.to_payload())
        self.assertNotIn("active_target", prepared["project"])
        self.assertEqual(
            {key: value for key, value in prepared.items() if key != "project"},
            {key: value for key, value in original.items() if key != "project"},
        )
        for key in (
            "id",
            "title",
            "conjecture",
            "lifecycle_status",
            "as_of",
            "owners",
            "source_artifact_ref",
            "epistemic_rule",
        ):
            self.assertEqual(prepared["project"][key], original["project"][key])

    def test_bsd_terminal_writer_uses_the_selected_committed_file_and_preserves_rh(self) -> None:
        rh_bytes = STATE_PATH.read_bytes()
        bsd_bytes = (REPO_ROOT / BSD_STATE_PATH).read_bytes()
        for claim, result in (("proof", "proved"), ("disproof", "disproved")):
            with self.subTest(claim=claim), tempfile.TemporaryDirectory() as directory:
                root = Path(directory)
                for relative, raw in ((STATE_RELATIVE, rh_bytes), (BSD_STATE_PATH, bsd_bytes)):
                    path = root / relative
                    path.parent.mkdir(parents=True)
                    path.write_bytes(raw)
                def git(*args):
                    return subprocess.check_output(["git", "-C", directory, *args], text=True).strip()
                git("init", "--quiet")
                git("add", ".")
                def commit(message):
                    git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                        "commit", "--quiet", "-m", message)
                    return git("rev-parse", "HEAD")
                decision = self.decision(claim, project=BSD, candidate_id="389-rank-comparison")
                args = dict(source_commit=commit("Open projects"), decision=decision,
                            expected_prestate_sha256=_sha256(bsd_bytes))
                preview = preview_admitted_result(root, **args)
                self.assertEqual(git("status", "--porcelain"), "")
                self.assertEqual(write_admitted_result(root, **args), preview)
                self.assertEqual(git("diff", "--name-only"), BSD_STATE_PATH)
                self.assertEqual((root / STATE_RELATIVE).read_bytes(), rh_bytes)
                state = json.loads((root / BSD_STATE_PATH).read_bytes())
                self.assertEqual(state["target"], json.loads(bsd_bytes)["target"])
                self.assertEqual(state["project"]["proof_status"], result)
                self.assertEqual(state["project"]["admitted_result"]["target"], BSD.selector)
                self.assertEqual(state["project"]["admitted_result"]["candidate_ref"], decision.candidate_ref.to_payload())
                validate_bsd_research_state(state)
                git("add", BSD_STATE_PATH)
                written = commit("Synthetic admitted result")
                replay = write_admitted_result(root, source_commit=written,
                    expected_prestate_sha256=preview.poststate_sha256, decision=decision)
                self.assertTrue(replay.replayed)
                self.assertEqual(git("status", "--porcelain"), "")
                with self.assertRaisesRegex(ValueError, "open scientific target"):
                    load_bsd_preparation_source(root, source_commit=written)
                state["project"]["proof_status"] = "disproved" if result == "proved" else "proved"
                with self.assertRaisesRegex(ValueError, "disposition"):
                    validate_bsd_research_state(state)
        for raw, decision in ((bsd_bytes, self.decision()), (rh_bytes, self.decision(project=BSD))):
            with self.assertRaisesRegex(CanonicalAdmissionError, "Decision target"):
                prepare_admitted_research_state(json.loads(raw), decision)

    def test_non_authorizing_decision_has_no_canonical_route(self) -> None:
        with self.assertRaisesRegex(
            CanonicalAdmissionError, "only authorize_exact_delta"
        ) as raised:
            admitted_result_from_decision(self.decision(disposition=ADMISSION_DECISION_REJECT))
        self.assertEqual(raised.exception.code, "admission_decision_not_authorizing")

    def test_writer_is_exact_atomic_and_replayable(self) -> None:
        raw = STATE_PATH.read_bytes()
        source_commit = "2" * 40
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / STATE_RELATIVE
            target.parent.mkdir(parents=True)
            target.write_bytes(raw)
            decision = self.decision("disproof")
            preview = preview_admitted_result(
                root,
                source_commit=source_commit,
                expected_prestate_sha256=_sha256(raw),
                decision=decision,
                _commit_reader=lambda _root, _commit: raw,
                _worktree_verifier=lambda _root, _commit: None,
            )
            self.assertFalse(preview.replayed)
            self.assertEqual(preview.disposition, "disproved")
            self.assertEqual(target.read_bytes(), raw)
            self.assertNotEqual(preview.poststate_sha256, _sha256(raw))

            result = write_admitted_result(
                root,
                source_commit=source_commit,
                expected_prestate_sha256=_sha256(raw),
                decision=decision,
                _commit_reader=lambda _root, _commit: raw,
                _worktree_verifier=lambda _root, _commit: None,
            )
            self.assertFalse(result.replayed)
            self.assertEqual(result, preview)
            self.assertEqual(result.disposition, "disproved")
            post_raw = target.read_bytes()
            self.assertEqual(result.poststate_sha256, _sha256(post_raw))
            self.assertNotEqual(post_raw, raw)
            post_state = json.loads(post_raw)
            self.assertEqual(post_state["project"]["proof_status"], "disproved")
            self.assertNotIn("active_target", post_state["project"])

            replay = write_admitted_result(
                root,
                source_commit=source_commit,
                expected_prestate_sha256=_sha256(post_raw),
                decision=decision,
                _commit_reader=lambda _root, _commit: post_raw,
                _worktree_verifier=lambda _root, _commit: None,
            )
            self.assertTrue(replay.replayed)
            self.assertEqual(target.read_bytes(), post_raw)

    def test_stale_or_conflicting_write_leaves_bytes_unchanged(self) -> None:
        raw = STATE_PATH.read_bytes()
        source_commit = "3" * 40
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / STATE_RELATIVE
            target.parent.mkdir(parents=True)
            target.write_bytes(raw)
            with self.assertRaises(CanonicalAdmissionError) as stale:
                write_admitted_result(
                    root,
                    source_commit=source_commit,
                    expected_prestate_sha256="0" * 64,
                    decision=self.decision("proof"),
                    _commit_reader=lambda _root, _commit: raw,
                    _worktree_verifier=lambda _root, _commit: None,
                )
            self.assertEqual(stale.exception.code, "canonical_prestate_stale")
            self.assertEqual(target.read_bytes(), raw)

            first = write_admitted_result(
                root,
                source_commit=source_commit,
                expected_prestate_sha256=_sha256(raw),
                decision=self.decision("proof"),
                _commit_reader=lambda _root, _commit: raw,
                _worktree_verifier=lambda _root, _commit: None,
            )
            terminal = target.read_bytes()
            self.assertFalse(first.replayed)
            with self.assertRaises(CanonicalAdmissionError) as conflict:
                write_admitted_result(
                    root,
                    source_commit=source_commit,
                    expected_prestate_sha256=_sha256(terminal),
                    decision=self.decision("disproof"),
                    _commit_reader=lambda _root, _commit: terminal,
                    _worktree_verifier=lambda _root, _commit: None,
                )
            self.assertEqual(conflict.exception.code, "canonical_result_conflict")
            self.assertEqual(target.read_bytes(), terminal)

    def test_writer_requires_exact_clean_selected_git_worktree(self) -> None:
        raw = STATE_PATH.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / STATE_RELATIVE
            target.parent.mkdir(parents=True)
            target.write_bytes(raw)
            subprocess.run(["git", "init"], cwd=root, check=True, capture_output=True)
            subprocess.run(
                ["git", "config", "user.email", "admission-test@example.invalid"],
                cwd=root,
                check=True,
            )
            subprocess.run(
                ["git", "config", "user.name", "Admission Test"],
                cwd=root,
                check=True,
            )
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(
                ["git", "commit", "-m", "canonical prestate"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            selected = subprocess.run(
                ["git", "rev-parse", "HEAD"],
                cwd=root,
                check=True,
                capture_output=True,
                text=True,
            ).stdout.strip()

            unrelated = root / "unrelated.txt"
            unrelated.write_text("dirty\n", encoding="utf-8")
            with self.assertRaises(CanonicalAdmissionError) as dirty:
                write_admitted_result(
                    root,
                    source_commit=selected,
                    expected_prestate_sha256=_sha256(raw),
                    decision=self.decision("proof"),
                )
            self.assertEqual(dirty.exception.code, "canonical_worktree_dirty")
            self.assertEqual(target.read_bytes(), raw)

            unrelated.write_text("committed\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(
                ["git", "commit", "-m", "advance head"],
                cwd=root,
                check=True,
                capture_output=True,
            )
            with self.assertRaises(CanonicalAdmissionError) as wrong_head:
                write_admitted_result(
                    root,
                    source_commit=selected,
                    expected_prestate_sha256=_sha256(raw),
                    decision=self.decision("proof"),
                )
            self.assertEqual(
                wrong_head.exception.code, "canonical_worktree_head_mismatch"
            )
            self.assertEqual(target.read_bytes(), raw)

    def test_clean_operator_preview_and_write_use_actual_git_boundary(self) -> None:
        """The real writer changes only its authorized file in a fixture repo."""
        raw = STATE_PATH.read_bytes()
        decision = self.decision("proof")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            target = root / STATE_RELATIVE
            target.parent.mkdir(parents=True)
            target.write_bytes(raw)
            unrelated = root / "operator-boundary.txt"
            unrelated.write_bytes(b"The research service does not own canonical writes.\n")
            subprocess.run(["git", "init", "--quiet"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.name", "Admission Fixture"], cwd=root, check=True)
            subprocess.run(["git", "config", "user.email", "fixture@example.invalid"], cwd=root, check=True)
            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "--quiet", "-m", "Isolated canonical prestate"], cwd=root, check=True)
            source_commit = subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True
            ).strip()
            before_unrelated = unrelated.read_bytes()

            preview = preview_admitted_result(
                root, source_commit=source_commit,
                expected_prestate_sha256=_sha256(raw), decision=decision,
            )
            self.assertEqual(target.read_bytes(), raw)
            self.assertEqual(subprocess.check_output(
                ["git", "status", "--porcelain"], cwd=root
            ), b"")
            result = write_admitted_result(
                root, source_commit=source_commit,
                expected_prestate_sha256=_sha256(raw), decision=decision,
            )
            self.assertEqual(result, preview)
            self.assertEqual(result.poststate_sha256, _sha256(target.read_bytes()))
            self.assertEqual(unrelated.read_bytes(), before_unrelated)
            self.assertEqual(subprocess.check_output(
                ["git", "diff", "--name-only"], cwd=root, text=True
            ).splitlines(), [STATE_RELATIVE.as_posix()])
            self.assertEqual(subprocess.check_output(
                ["git", "ls-files", "--others", "--exclude-standard"], cwd=root
            ), b"")
            expected, _binding, _replayed = prepare_admitted_research_state(
                json.loads(raw), decision
            )
            self.assertEqual(json.loads(target.read_bytes()), expected)
            self.assertEqual(subprocess.check_output(
                ["git", "rev-parse", "HEAD"], cwd=root, text=True
            ).strip(), source_commit)




if __name__ == "__main__":
    unittest.main()
