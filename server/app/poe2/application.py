"""POE2 business contracts; metrics always originate from a recorded engine job."""

import hashlib
import json
import math
from concurrent.futures import Future
from threading import Lock
from datetime import datetime, timezone
from uuid import UUID, uuid4

from server.app.identity.domain import Principal
from server.app.poe2.domain import BuildImport, Poe2Build, Poe2Job, Poe2JobStatus, job_fingerprint
from server.app.poe2.engine import (ENGINE_TREES, LEGACY_VERSION, calculation_version, crafting_import_link, decode_build,
                                    pinned_engine, validate_changes)
from server.app.poe2.repository import IdempotencyConflict, ImportClaim, ImportPending, InvalidJobCursor, LeaseLost, QueuedImport
from server.app.poe2.research import candidate_keys
from server.app.poe2.tree_translation import translate_tree
from server.app.poe2.skill_setup import skill_setup
from server.app.poe2.validation import Poe2Error, validate_result


def compare_results(jobs: list[dict]) -> dict:
    if len(jobs) != 2 or any(job.get('status') != 'succeeded' for job in jobs):
        raise Poe2Error('POE2_COMPARISON_NOT_READY', 409)
    a, b = jobs
    left, right = a['result'], b['result']
    if (a['buildId'] != b['buildId'] or
            any(not left.get(key) or left.get(key) != right.get(key)
                for key in ('inputSha256', 'engineVersion'))):
        raise Poe2Error('POE2_COMPARISON_BASELINE_MISMATCH', 409)
    metrics = {}
    for key in sorted(left['stats'].keys() & right['stats'].keys()):
        baseline, candidate = left['stats'][key], right['stats'][key]
        if type(baseline) not in (int, float) or type(candidate) not in (int, float):
            continue
        if not math.isfinite(baseline) or not math.isfinite(candidate):
            continue
        delta = candidate - baseline
        metrics[key] = {'baseline': baseline, 'candidate': candidate, 'delta': delta,
                        'percent': delta / abs(baseline) * 100 if baseline else None}
    return {'metrics': metrics, 'baselineChanges': left.get('changes', {}),
            'candidateChanges': right.get('changes', {}), 'engineVersion': left['engineVersion'],
            'scope': 'configured_theoretical_calculation'}


class Poe2Application:
    def __init__(self, repository, engine):
        self.repository=repository
        self.engine=engine
        self._tree_lock = Lock()
        self._inflight_trees: dict[tuple, Future] = {}

    @staticmethod
    def _import_input(source, title, game_version, league, key, *, queued):
        if not isinstance(title,str) or not 1 <= len(title.strip()) <= 128:
            raise Poe2Error('POE2_TITLE_INVALID')
        if (queued or key is not None) and (not isinstance(key, str) or not key.strip()
                                           or len(key) > 128 or '\x00' in key):
            raise Poe2Error('POE2_IDEMPOTENCY_KEY_INVALID')
        payload = {'xml': decode_build(source), 'title': title.strip(),
                   'game_version': str(game_version or '')[:64], 'league': str(league or '')[:64]}
        fingerprint = hashlib.sha256(json.dumps([queued, payload], sort_keys=True, ensure_ascii=False,
                                                separators=(',', ':')).encode()).hexdigest()
        return payload, fingerprint

    def enqueue_build_import(self, principal: Principal, source: str, *, idempotency_key: str,
                             title: str = 'Imported build', game_version: str = '', league: str = '') -> BuildImport:
        payload, fingerprint = self._import_input(source, title, game_version, league, idempotency_key, queued=True)
        try:
            return self.repository.enqueue_build_import(principal.user_id, idempotency_key, fingerprint, payload)
        except IdempotencyConflict:
            raise Poe2Error('POE2_IDEMPOTENCY_CONFLICT', 409) from None

    def read_build_import(self, principal: Principal, request_id: UUID) -> BuildImport:
        task = self.repository.get_build_import(principal.user_id, request_id)
        if task is None:
            raise Poe2Error('POE2_IMPORT_NOT_FOUND', 404)
        return task

    def build_import_packet(self, principal: Principal, task: BuildImport):
        build = self.read_build(principal, task.build_id) if task.build_id is not None else None
        return {'id': str(task.id), 'status': task.status.value, 'errorCode': task.error_code or None,
                'build': build_packet(build) if build else None}

    def run_build_import(self, claim: QueuedImport):
        return self._calculate_import(claim.user_id, **claim.payload, claim=claim)

    def import_build(self, principal: Principal, source: str, *, title: str = 'Imported build',
                     game_version: str = '', league: str = '', idempotency_key: str | None = None) -> Poe2Build:
        payload, fingerprint = self._import_input(source, title, game_version, league, idempotency_key, queued=False)
        if idempotency_key is None:
            return self._calculate_import(principal.user_id, **payload)
        claim = ImportClaim(principal.user_id, idempotency_key, uuid4())
        try:
            existing = self.repository.reserve_import(claim, fingerprint)
            if existing is not None:
                return self.read_build(principal, existing)
            try:
                return self._calculate_import(principal.user_id, **payload, claim=claim)
            except Exception:
                # Release only this attempt. A crashed process is fenced by the expiring claim.
                self.repository.release_import(claim)
                raise
        except IdempotencyConflict:
            raise Poe2Error('POE2_IDEMPOTENCY_CONFLICT', 409) from None
        except (ImportPending, LeaseLost):
            raise Poe2Error('POE2_IMPORT_PENDING', 409) from None

    def _calculate_import(self, user_id, xml, title, game_version, league, claim=None):
        try:
            result=self.engine.calculate(xml,{})
        except RuntimeError as exc:
            raise _engine_error(exc) from None
        validate_result(result)
        if result['inputSha256'] != hashlib.sha256(xml.encode()).hexdigest():
            raise Poe2Error('POE2_RESULT_INPUT_MISMATCH')
        now=datetime.now(timezone.utc)
        build=Poe2Build(uuid4(),user_id,title.strip(),xml,str(result.get('summary',{}).get('treeVersion') or game_version or 'unknown')[:64],str(league or '')[:64],
            result['inputSha256'],result['engineVersion'],result['exportCode'],result.get('summary') or {},now)
        request_hash=job_fingerprint(build.id, {}, build.engine_version)
        baseline=Poe2Job(uuid4(),user_id,build.id,'import:'+str(build.id),request_hash,{},
            Poe2JobStatus.SUCCEEDED,result,'',0,'',None,now,now)
        return self.repository.create_build(build, baseline=baseline, claim=claim)

    def list_builds(self, principal: Principal, limit: int = 50):
        return self.repository.list_builds(principal.user_id,limit)

    def build_history(self, principal: Principal, limit: int = 50) -> dict:
        # A worker may commit between reads. Check pending first so the client
        # will see either the request to follow or its committed build.
        pending = self.repository.pending_build_import(principal.user_id)
        packet = {'items': [build_packet(build) for build in self.list_builds(principal, limit)]}
        if pending is not None:
            packet['pendingImport'] = self.build_import_packet(principal, pending)
        return packet

    def read_build(self, principal: Principal, build_id: UUID) -> Poe2Build:
        build=self.repository.get_build(principal.user_id,build_id)
        if build is None: raise Poe2Error('POE2_BUILD_NOT_FOUND',404)
        return build

    def delete_build(self, principal: Principal, build_id: UUID):
        if not self.repository.delete_build(principal.user_id, build_id):
            raise Poe2Error('POE2_BUILD_NOT_FOUND',404)
        return {'deleted': True}

    def baseline_job(self, principal: Principal, build_id: UUID):
        return self._baseline(self.read_build(principal, build_id))

    def _baseline(self, build: Poe2Build):
        if build.engine_version not in ENGINE_TREES:
            return None
        job = self.repository.reusable_job(build.user_id, build.id, {}, build.engine_version)
        if (job is None or job.user_id != build.user_id or job.build_id != build.id or job.changes
                or job.for_source(build.input_sha256, build.engine_version).status != Poe2JobStatus.SUCCEEDED):
            return None
        return job

    def build_detail(self, principal: Principal, build_id: UUID):
        build = self.read_build(principal, build_id)
        baseline = self._baseline(build)
        return {**build_packet(build, include_source=True), 'baselineJobId': str(baseline.id) if baseline else None}

    def job_history(self, principal: Principal, build_id: UUID | None, limit: int = 50, cursor: str | None = None):
        build = self.read_build(principal, build_id) if build_id else None
        limit = min(max(limit, 1), 100)
        try:
            anchor = UUID(cursor) if cursor is not None else None
        except ValueError:
            raise Poe2Error('POE2_CURSOR_INVALID') from None
        try:
            rows = self.repository.job_page(principal.user_id, build_id, limit + 1, anchor)
        except InvalidJobCursor:
            raise Poe2Error('POE2_CURSOR_INVALID') from None
        result = {'items': [job_packet(row) for row in rows[:limit]],
                  'nextCursor': str(rows[limit-1].id) if len(rows) > limit else None}
        if build and anchor is None:
            baseline = self._baseline(build)
            result['baselineJobId'] = str(baseline.id) if baseline else None
            if baseline:
                # A recalculation can finish between the history read and baseline lookup.
                # Keep the page order and replace its earlier pending version in place.
                for index, row in enumerate(rows[:limit]):
                    if row.id == baseline.id:
                        result['items'][index] = job_packet(baseline)
                        break
                else:
                    result['baseline'] = job_packet(baseline)
        return result

    def submit_job(self, principal: Principal, build_id: UUID, changes: dict | None, idempotency_key: str,
                   *, reuse=False, admit=None) -> Poe2Job:
        build = self.read_build(principal, build_id)
        if not isinstance(idempotency_key,str) or not 1 <= len(idempotency_key) <= 128:
            raise Poe2Error('POE2_IDEMPOTENCY_KEY_INVALID')
        normalized=validate_changes(changes)
        try:
            version = calculation_version(build.engine_version)
            self.engine.preflight(build.source_xml, version)
        except RuntimeError as exc:
            raise _engine_error(exc) from None
        request_hash = job_fingerprint(build_id, normalized, version)
        now=datetime.now(timezone.utc)
        job=Poe2Job(uuid4(),principal.user_id,build_id,idempotency_key,request_hash,normalized,
            Poe2JobStatus.QUEUED,None,'',0,'',None,now,now)
        try:
            def charge(cursor):
                if reuse and admit:
                    previous = self.repository.previous_configs(cursor, build, normalized)
                    admit(candidate_keys(build, normalized, previous), cursor)
            # Legacy H5 requests an overview when its first page lacks the baseline.
            # Keep this read intent idempotent without disabling explicit Web recalculation.
            overview = not normalized and idempotency_key == f'overview:{build_id}'
            created = self.repository.create_job(job, engine_version=version, reuse_success=reuse or overview, admit=charge)
            return created.for_source(build.input_sha256, version)
        except IdempotencyConflict:raise Poe2Error('POE2_IDEMPOTENCY_CONFLICT',409) from None
        except KeyError:raise Poe2Error('POE2_BUILD_NOT_FOUND',404) from None

    def read_tree(self, principal: Principal, build_id: UUID, job_id: UUID | None = None):
        build = self.read_build(principal, build_id)
        source, version = build.source_xml, build.engine_version
        expected_hash = build.input_sha256
        if job_id is not None:
            job = self.read_job(principal, job_id)
            if job.build_id != build_id:
                raise Poe2Error('POE2_JOB_NOT_FOUND', 404)
            if job.status != Poe2JobStatus.SUCCEEDED or not job.result or not job.result.get('exportCode'):
                raise Poe2Error('POE2_TREE_NOT_READY', 409)
            if (job.result.get('engineVersion') != version or job.result.get('inputSha256') != build.input_sha256
                    or not job.result.get('outputSha256')):
                raise Poe2Error('POE2_TREE_VERSION_MISMATCH', 409)
            source, expected_hash = job.result['exportCode'], job.result['outputSha256']
        # Both ownership checks and the job/source verification above must run
        # for each reader. Never retain finished trees or share across identities.
        key = (principal.user_id, build_id, job_id, version, expected_hash,
               hashlib.sha256(source.encode()).digest())
        with self._tree_lock:
            work = self._inflight_trees.get(key)
            leader = work is None
            if leader:
                work = Future()
                self._inflight_trees[key] = work
        if not leader:
            try:
                return work.result(timeout=60)
            except TimeoutError:
                raise Poe2Error('POE2_ENGINE_TIMEOUT', 503) from None
        try:
            result = self._load_tree(source, version, expected_hash, build_id, job_id)
        except BaseException as exc:
            work.set_exception(exc)
            raise
        else:
            work.set_result(result)
            return result
        finally:
            with self._tree_lock:
                del self._inflight_trees[key]

    def _load_tree(self, source, version, expected_hash, build_id, job_id):
        try:
            tree = pinned_engine(self.engine, version).tree(source)
        except RuntimeError as exc:
            raise _engine_error(exc) from None
        if tree.get('engineVersion') != version or tree.get('inputSha256') != expected_hash:
            raise Poe2Error('POE2_TREE_VERSION_MISMATCH', 409)
        return {**translate_tree(tree), 'buildId': str(build_id), 'jobId': str(job_id) if job_id else None}

    def read_job(self, principal: Principal, job_id: UUID) -> Poe2Job:
        job=self.repository.get_job(principal.user_id,job_id)
        if job is None: raise Poe2Error('POE2_JOB_NOT_FOUND',404)
        return job

    def list_jobs(self, principal: Principal, build_id: UUID | None = None, limit: int = 50):
        if build_id is not None:self.read_build(principal,build_id)
        return self.repository.list_jobs(principal.user_id,build_id,limit)

    def compare(self, principal: Principal, job_ids: list[UUID]):
        if not isinstance(job_ids,list) or len(job_ids)!=2 or job_ids[0]==job_ids[1]:
            raise Poe2Error('POE2_COMPARISON_INVALID')
        return compare_results([job_packet(self.read_job(principal,j)) for j in job_ids])

    def export(self, principal: Principal, build_id: UUID):
        build=self.read_build(principal,build_id)
        return {'buildId':str(build.id),'exportCode':build.export_code,'inputSha256':build.input_sha256,
                'engineVersion':build.engine_version}

    def crafting_link(self, item_text: str):
        return {'url':crafting_import_link(item_text),'source':'item_text','verifiedProbability':False}


def _engine_error(exc: RuntimeError) -> Poe2Error:
    code = str(exc)
    return Poe2Error(code if code.startswith('POE2_') else 'POE2_ENGINE_FAILED', 503)


def _display_summary(summary, version):
    data = dict(summary)
    points = data.get('weaponSetPoints')
    if version == LEGACY_VERSION and isinstance(points, list) and len(points) == 3 and points[2] == 0:
        data['weaponSetPoints'] = points[:2]
    return data


def build_packet(build: Poe2Build, *, include_source=False):
    packet={'id':str(build.id),'title':build.title,'gameVersion':build.game_version,'league':build.league,
        'sourceType':'pob2','inputSha256':build.input_sha256,'engineVersion':build.engine_version,
        'summary':_display_summary(build.summary, build.engine_version),'createdAt':build.created_at.isoformat()}
    if include_source:packet['source']=build.source_xml
    return packet


def job_packet(job: Poe2Job):
    result = dict(job.result) if job.result is not None else None
    if result is not None:
        if isinstance(result.get('summary'), dict):
            result['summary'] = _display_summary(result['summary'], result.get('engineVersion'))
        setup = skill_setup(result.get('exportCode'))
        if setup is not None:
            result['skillSetup'] = setup
    return {'id':str(job.id),'buildId':str(job.build_id),'status':job.status.value,'changes':dict(job.changes),
        'errorCode':job.public_error_code or None,'createdAt':job.created_at.isoformat(),
        'updatedAt':job.updated_at.isoformat(),'result':result}
