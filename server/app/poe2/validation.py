"""Validate recorded engine output before publication or reuse."""
import math

from server.app.poe2.engine import ENGINE_TREES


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
