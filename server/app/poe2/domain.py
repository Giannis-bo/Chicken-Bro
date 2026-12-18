from dataclasses import dataclass, replace
from datetime import datetime
from enum import Enum
from typing import Mapping
from uuid import UUID


class Poe2JobStatus(str, Enum):
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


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

    def for_source(self, input_sha256: str, engine_version: str) -> "Poe2Job":
        """Keep mismatched historical results out of public read and replay paths."""
        if self.status is not Poe2JobStatus.SUCCEEDED:
            return self
        if (self.result and input_sha256 and engine_version
                and self.result.get('inputSha256') == input_sha256
                and self.result.get('engineVersion') == engine_version):
            return self
        return replace(self, status=Poe2JobStatus.FAILED, result=None,
                       public_error_code='POE2_RESULT_BASELINE_MISMATCH')
