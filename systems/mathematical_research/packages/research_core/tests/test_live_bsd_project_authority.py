"""The selected live target must agree across canonical bytes, Mission and Store."""
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[5]
sys.path.insert(0, str(PACKAGE_ROOT))

from research_core.canonical_snapshot import (
    CANONICAL_STATE_REPO_PATH, load_canonical_snapshot, verify_snapshot_current,
)
from research_core.mission_interface import MissionInterface, MissionInterfaceError
from research_core.mission_owner import (
    BSD_MISSION_PURPOSE, CURRENT_MISSION_PURPOSE, successor_mission_contract,
)
from research_core.project_preparation import BSD_STATE_PATH
from research_core.research_model import deep_thaw
from research_core.scientific_target import BSD, RH
from research_core.workspace_store import WorkspaceStore


class LiveBSDProjectAuthorityTests(unittest.TestCase):
    def test_same_release_cannot_exchange_projects_or_change_the_bound_bytes(self):
        with TemporaryDirectory() as tmp:
            root = Path(tmp)
            for path in (BSD_STATE_PATH, CANONICAL_STATE_REPO_PATH):
                (root / path).parent.mkdir(parents=True)
                (root / path).write_bytes((REPO_ROOT / path).read_bytes())
            sha = "d" * 40
            bsd = load_canonical_snapshot(root, project_id=BSD.project_id, source_commit=sha)
            rh = load_canonical_snapshot(root, project_id=RH.project_id, source_commit=sha)
            self.assertTrue(bsd.ok, bsd.failure)
            self.assertTrue(rh.ok, rh.failure)
            self.assertEqual(bsd.value.state["project"]["active_target"], BSD.claim_id)
            for project, foreign in ((RH, BSD_STATE_PATH), (BSD, CANONICAL_STATE_REPO_PATH)):
                with self.subTest(project=project):
                    mismatch = load_canonical_snapshot(root, project_id=project.project_id,
                                                       state_path=foreign, source_commit=sha)
                    self.assertEqual(mismatch.failure.code, "canonical_source_not_authoritative")
            with (root / BSD_STATE_PATH).open("ab") as f:
                f.write(b"\n")
            self.assertEqual(verify_snapshot_current(bsd.value).code, "authority_surface_changed")
            self.assertIsNone(verify_snapshot_current(rh.value))

    def test_cross_project_seed_and_goal_refused_before_allocating_store(self):
        path = REPO_ROOT / "systems/mathematical_research/contracts/bsd_autonomous_mission_seed.v1.json"
        seed = json.loads(path.read_bytes())
        mission_id = seed["mission"]["mission_id"]
        with TemporaryDirectory() as tmp:
            root = Path(tmp) / "unexpected"
            rh = load_canonical_snapshot(REPO_ROOT, source_commit="a" * 40).value
            with self.assertRaises(MissionInterfaceError) as error:
                MissionInterface.initialize_from_owner(root, project_id=BSD.project_id,
                    mission_id=mission_id, canonical_snapshot=rh, genesis_seed=seed, owner_command_id="cross")
            self.assertEqual(error.exception.code, "mission_interface_project_mismatch")
            self.assertFalse(root.exists())
        self.assertEqual(seed["mission"]["purpose"], deep_thaw(BSD_MISSION_PURPOSE))
        self.assertEqual(successor_mission_contract(project_id=BSD.project_id)["purpose"], BSD_MISSION_PURPOSE)
        seed["mission"]["purpose"] = deep_thaw(CURRENT_MISSION_PURPOSE)
        with self.assertRaises(ValueError):
            WorkspaceStore.validate_direct_mission_genesis_seed(seed, project_id=BSD.project_id,
                                                               mission_id=mission_id)
