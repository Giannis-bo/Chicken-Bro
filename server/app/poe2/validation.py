"""Validate recorded engine output before publication or reuse."""
import hashlib
import math
import re

from server.app.poe2.engine import ENGINE_TREES, decode_build


class Poe2Error(ValueError):
    def __init__(self, code: str, status: int = 422):
        self.code = code
        self.status = status
        super().__init__(code)


def validate_result(result: dict) -> None:
    if (not isinstance(result, dict) or not isinstance(result.get('stats'), dict)
            or not isinstance(result.get('inputSha256'), str) or not result['inputSha256']
            or not isinstance(result.get('exportCode'), str) or not result['exportCode']
            or not result.get('engineVersion') or result['engineVersion'] == 'unverified'):
        raise Poe2Error('POE2_RESULT_PROVENANCE_MISSING')
    if not isinstance(result['engineVersion'], str) or result['engineVersion'] not in ENGINE_TREES:
        raise Poe2Error('POE2_ENGINE_VERSION_MISMATCH', 503)
    summary = result.get('summary')
    if not isinstance(summary, dict) or not isinstance(summary.get('treeVersion'), str) \
            or summary.get('treeVersion') not in ENGINE_TREES[result['engineVersion']]:
        raise Poe2Error('POE2_TREE_VERSION_MISMATCH', 409)
    stats = result['stats']
    try:
        invalid = any(type(value) not in (float, int) or not math.isfinite(value) for value in stats.values())
    except OverflowError:
        invalid = True
    if invalid:
        raise Poe2Error('POE2_RESULT_METRICS_INVALID')
    if not any(stats.get(key, 0) > 0 for key in ('Life', 'EnergyShield')):
        raise Poe2Error('POE2_RESULT_METRICS_INVALID')

    # These fields are required by the typed client. Quarantine an invalid result
    # before it can invalidate the rest of a history page or be reused for Chat.
    if (not re.fullmatch('[0-9a-f]{64}', result['inputSha256'])
            or not isinstance(result.get('outputSha256'), str)
            or not re.fullmatch('[0-9a-f]{64}', result['outputSha256'])
            or not isinstance(result.get('scope'), str) or not result['scope'].strip()
            or not all(isinstance(result.get(k), dict) for k in ('changes','effectiveConfig'))
            or not all(isinstance(result.get(k), list) for k in ('skills','allocatedNodes','unsupported'))
            or not all(isinstance(row, str) for row in result['unsupported'])
            or {'userId','user_id','owner','ownerId','skillSetup'}.intersection(result)):
        # skillSetup is derived server-side from the checked export, never a stored input.
        raise Poe2Error('POE2_RESULT_PROVENANCE_MISSING')
    try:
        if result['exportCode'].lstrip().startswith('<'):
            raise ValueError()
        # Old share codes preserve trailing XML whitespace in their output digest.
        exported = decode_build(result['exportCode'], preserve_export_bytes=True)
    except (ValueError, LookupError, OverflowError):
        raise Poe2Error('POE2_RESULT_EXPORT_INVALID') from None
    if hashlib.sha256(exported.encode()).hexdigest() != result['outputSha256']:
        raise Poe2Error('POE2_RESULT_EXPORT_INVALID')
