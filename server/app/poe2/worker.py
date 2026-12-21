import re
from uuid import uuid4

from server.app.poe2.application import Poe2Application, validate_result
from server.app.poe2.engine import pinned_engine
from server.app.poe2.repository import LeaseLost, QueuedImport


class Poe2Worker:
    def __init__(self, repository, engine, worker_id: str | None = None, *, monitor=None):
        self.monitor = monitor
        self.repository=repository; self.engine=engine
        self.application = Poe2Application(repository, engine)
        self.prefer_import = True
        self.worker_id=(worker_id or 'poe2-'+str(uuid4()))[:128]

    def run_once(self) -> bool:
        # Share one engine consumer, alternating when both queues have work.
        if self.prefer_import:
            job = self.repository.claim_build_import() or self.repository.claim_next(self.worker_id)
        else:
            job = self.repository.claim_next(self.worker_id) or self.repository.claim_build_import()
        if self.monitor:
            self.monitor.polled("poe2")
        if job is None:
            return False
        self.prefer_import = not isinstance(job, QueuedImport)
        try:
            if isinstance(job, QueuedImport):
                try:
                    self.application.run_build_import(job)
                except (ValueError, RuntimeError) as exc:
                    self.repository.fail_build_import(job, self._error_code(exc))
            else:
                self._run_claim(job)
        except LeaseLost:
            # A newer attempt owns the only valid outcome.
            pass
        return True

    @staticmethod
    def _error_code(exc):
        code = str(exc)
        return code if re.fullmatch(r'POE2_[A-Z0-9_]{1,80}',code) else 'POE2_CALCULATION_FAILED'

    def _run_claim(self, job):
        try:
            build=self.repository.get_build(job.user_id,job.build_id)
            if build is None:raise RuntimeError('POE2_BUILD_NOT_FOUND')
            engine = pinned_engine(self.engine, build.engine_version)
            result=engine.calculate(build.source_xml,dict(job.changes))
            validate_result(result)
            if result['engineVersion'] != build.engine_version:
                raise RuntimeError('POE2_ENGINE_VERSION_MISMATCH')
            if result.get('inputSha256') != build.input_sha256:
                raise RuntimeError('POE2_RESULT_BASELINE_MISMATCH')
        except Exception as exc:
            self.repository.fail(job.id, self.worker_id, self._error_code(exc), attempt=job.attempt_count)
        else:
            self.repository.complete(job.id, self.worker_id, result, attempt=job.attempt_count)
