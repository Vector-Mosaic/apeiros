"""Authenticated participant facts for the continuing Mission organization.

These values carry the original actor and the authority observed while preparing
an operation.  They are not durable grants: the Store revalidates the relevant
current responsibility, assignment and maintenance permission in its committing
transaction.  Historical Executive Epoch authority retains its separate format.
"""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from typing import Any, Mapping

from .json_support import canonical_json_bytes
from .research_model import deep_freeze, deep_thaw


_KEYS = frozenset({"schema_version", "project_id", "root_identity",
                  "canonical_authority_digest", "mission_id", "binding", "authorization"})
_BINDING_KEYS = frozenset({"participant_id", "execution_id", "native_thread_id"})


def validated_participant_binding(value: Mapping[str, Any]) -> Mapping[str, str]:
    if not isinstance(value, Mapping) or set(value) != _BINDING_KEYS:
        raise ValueError("participant binding must identify the exact participant and execution")
    if any(not isinstance(value[key], str) or not value[key].strip() for key in _BINDING_KEYS):
        raise ValueError("participant binding identities must be nonempty text")
    return deep_freeze(dict(value))


@dataclass(frozen=True, slots=True)
class ParticipantAuthority:
    material: Mapping[str, Any]
    authority_sha256: str

    def __post_init__(self) -> None:
        value = self.material
        if not isinstance(value, Mapping) or set(value) != _KEYS or type(value["schema_version"]) is not int or value["schema_version"] != 1:
            raise ValueError("participant authority has the wrong closed shape")
        for key in ("project_id", "root_identity", "mission_id"):
            if not isinstance(value[key], str) or not value[key].strip():
                raise ValueError(f"participant authority {key} is invalid")
        if not isinstance(value["canonical_authority_digest"], str) or re.fullmatch(r"[0-9a-f]{64}", value["canonical_authority_digest"]) is None:
            raise ValueError("participant canonical authority digest is invalid")
        validated_participant_binding(value["binding"])
        if not isinstance(value["authorization"], Mapping):
            raise ValueError("participant authorization must be resolved owner facts")
        frozen = deep_freeze(deep_thaw(value))
        if self.authority_sha256 != hashlib.sha256(canonical_json_bytes(frozen)).hexdigest():
            raise ValueError("participant authority digest differs from its facts")
        object.__setattr__(self, "material", frozen)

    def verify_integrity(self) -> None:
        if type(self) is not ParticipantAuthority:
            raise TypeError("participant authority subclasses are not issued values")
        self.__post_init__()

    def to_mapping(self) -> Mapping[str, Any]:
        self.verify_integrity()
        return deep_thaw(self.material)

    @property
    def binding(self) -> Mapping[str, str]:
        return self.material["binding"]

    @property
    def project_id(self) -> str:
        return str(self.material["project_id"])

    @property
    def root_identity(self) -> str:
        return str(self.material["root_identity"])

    @property
    def canonical_authority_digest(self) -> str:
        return str(self.material["canonical_authority_digest"])

    @property
    def mission_id(self) -> str:
        return str(self.material["mission_id"])

    @property
    def participant_id(self) -> str:
        return self.binding["participant_id"]

    @property
    def execution_id(self) -> str:
        return self.binding["execution_id"]

    @property
    def native_thread_id(self) -> str:
        return self.binding["native_thread_id"]

    @property
    def responsibility_id(self) -> str:
        return str(self.material["authorization"]["responsibility_id"])

    @property
    def assignment_id(self) -> str | None:
        value = self.material["authorization"].get("assignment_id")
        return None if value is None else str(value)

    @property
    def role(self) -> str:
        return str(self.material["authorization"]["role"])

    @property
    def executive_epoch_id(self) -> None:
        """New participants do not acquire a historical Executive Epoch identity."""
        return None

    @property
    def goal_thread_id(self) -> str:
        return self.native_thread_id


def issue_participant_authority(*, project_id: str, root_identity: str,
                                canonical_authority_digest: str, mission_id: str,
                                binding: Mapping[str, Any], authorization: Mapping[str, Any]) -> ParticipantAuthority:
    material = {"schema_version": 1, "project_id": project_id, "root_identity": root_identity,
                "canonical_authority_digest": canonical_authority_digest, "mission_id": mission_id,
                "binding": deep_thaw(validated_participant_binding(binding)),
                "authorization": deep_thaw(authorization)}
    return ParticipantAuthority(material, hashlib.sha256(canonical_json_bytes(material)).hexdigest())


def authority_store_kwargs(authority: Any) -> dict[str, Any]:
    return {"participant_authority": authority.to_mapping()} if type(authority) is ParticipantAuthority else {}


def authority_actor(authority: Any, legacy_actor: str = "rh-mission-interface") -> str:
    if type(authority) is ParticipantAuthority:
        return "mission-participant:" + authority.participant_id + ":" + authority.execution_id
    return legacy_actor


def authority_provenance(authority: Any) -> dict[str, Any]:
    if type(authority) is ParticipantAuthority:
        return {"kind": "mission_participant", "participant_id": authority.participant_id,
                "execution_id": authority.execution_id, "native_thread_id": authority.native_thread_id,
                "responsibility_id": authority.responsibility_id, "assignment_id": authority.assignment_id,
                "authority_sha256": authority.authority_sha256}
    return {"kind": "native_executive_epoch", "executive_epoch_id": authority.executive_epoch_id,
            "executive_epoch_authority_sha256": authority.authority_sha256}
