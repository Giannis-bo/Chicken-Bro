import hashlib
import json
from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from itertools import combinations
from typing import Mapping
from uuid import UUID

from server.app.poe2.validation import Poe2Error, validate_result


def job_fingerprint(build_id: UUID, changes: Mapping, engine_version: str | None = None) -> str:
    identity = {'buildId': str(build_id), 'changes': changes}
    if engine_version is not None:
        identity['engineVersion'] = engine_version
    return hashlib.sha256(json.dumps(identity, sort_keys=True, separators=(',', ':'),
                                     ensure_ascii=False).encode()).hexdigest()


def recorded_change_forms(changes: Mapping):
    """JSONB retains decimal scale but drops the sign of old floating-point zeroes."""
    yield changes
    config = changes.get('config', {})
    zeros = [k for k, v in config.items() if type(v) is float and v == 0.0]
    if len(zeros) > 6:  # Only the six numeric config fields allowed floats.
        return
    for count in range(1, len(zeros) + 1):
        for fields in combinations(zeros, count):
            yield {**changes, 'config': {**config, **dict.fromkeys(fields, -0.0)}}


class Poe2JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True)
class BuildImport:
    id: UUID
    status: Poe2JobStatus
    build_id: UUID | None
    error_code: str


@dataclass(frozen=True)
class Poe2Build:
    id: UUID
    user_id: UUID
    title: str
    source_xml: str
    game_version: str
    league: str
    input_sha256: str
    engine_version: str
    export_code: str
    summary: Mapping[str, object]
    created_at: datetime


@dataclass(frozen=True)
class Poe2Job:
    id: UUID
    user_id: UUID
    build_id: UUID
    idempotency_key: str
    request_hash: str
    changes: Mapping[str, object]
    status: Poe2JobStatus
    result: Mapping[str, object] | None
    public_error_code: str
    attempt_count: int
    lease_owner: str
    lease_expires_at: datetime | None
    created_at: datetime
    updated_at: datetime

    def matches_recorded_hash(self, fingerprint: str, engine_version: str) -> bool:
        return any(fingerprint == job_fingerprint(self.build_id, changes, version)
                   for changes in recorded_change_forms(self.changes)
                   for version in (engine_version, None))

    def for_source(self, input_sha256: str, engine_version: str) -> "Poe2Job":
        """Keep mismatched historical results out of public read and replay paths."""
        if self.status is not Poe2JobStatus.SUCCEEDED:
            return self
        try:
            validate_result(self.result)
            if (input_sha256 and engine_version and self.result['inputSha256'] == input_sha256
                    and self.result['engineVersion'] == engine_version
                    and self.result.get('changes', {}) == self.changes):
                return self
        except Poe2Error:
            pass
        return replace(self, status=Poe2JobStatus.FAILED, result=None,
                       public_error_code='POE2_RESULT_BASELINE_MISMATCH')
