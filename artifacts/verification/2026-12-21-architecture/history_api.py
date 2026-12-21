import json,os,sys,threading,psycopg
from uuid import uuid4
from fastapi import FastAPI
from fastapi.testclient import TestClient
from server.app.api.dependencies import poe2_application, require_mutating_principal, require_principal
from server.app.api.errors import ApiProblem, api_problem_handler
from server.app.api.routes.poe2 import router
from server.app.identity.domain import Principal
from server.app.poe2.application import Poe2Application
from server.app.poe2.engine import PobEngine
from server.app.poe2.repository import PostgresPoe2Repository
from server.app.poe2.worker import Poe2Worker
from server.migrations.product.apply import apply_product_migrations
from pathlib import Path

url=os.environ['BROWSER_DSN']
owner=Principal(uuid4(),'web_cookie')
with psycopg.connect(url,autocommit=True) as db:
    if not __debug__ or not db.execute("SELECT inet_server_addr() IS NULL AND current_database() LIKE 'p1_browser_%'").fetchone()[0]: raise RuntimeError("private test database required")
    apply_product_migrations(db,Path("server/migrations/product"))
    db.execute("INSERT INTO identity.users(id) VALUES (%s)",(owner.user_id,))
def connect():
    db=psycopg.connect(url)
    db.execute('SET ROLE wow_app')
    return db
repo=PostgresPoe2Repository(connect)
engine=PobEngine()
app=Poe2Application(repo,engine)
worker=Poe2Worker(repo,engine)
api=FastAPI()
api.include_router(router)
api.add_exception_handler(ApiProblem,api_problem_handler)
api.dependency_overrides[require_mutating_principal]=lambda:owner
api.dependency_overrides[require_principal]=lambda:owner
api.dependency_overrides[poe2_application]=lambda:app
posted=0

from concurrent.futures import ThreadPoolExecutor
from time import monotonic
output_lock=threading.Lock()
def handle(client, record):
    global posted
    started=monotonic()
    try:
        if record.get('seed'):
            from server.app.poe2.domain import job_fingerprint
            build, = app.list_builds(owner)
            with psycopg.connect(url) as db:
                for i in range(51):
                    changes={'level':i + 40}
                    db.execute("""INSERT INTO poe2.jobs(id,user_id,build_id,idempotency_key,request_hash,changes_json,
                        status,public_error_code,created_at,updated_at)
                        VALUES(%s,%s,%s,%s,%s,%s::jsonb,'failed','POE2_CALCULATION_FAILED',now(),now())""",
                        (uuid4(), owner.user_id, build.id, 'fixture-'+str(i),
                         job_fingerprint(build.id, changes, build.engine_version), json.dumps(changes)))
            response={'ok':True}
        elif record.get('stop'):
            assert posted==2
            assert len(app.list_builds(owner))==1
            imported,=app.list_builds(owner)
            rows=app.list_jobs(owner,imported.id,100)
            assert len(rows)==52 and sum(j.status.value=='failed' for j in rows)==51
            baseline,=[j for j in rows if not j.changes]
            assert app.baseline_job(owner,imported.id).id == baseline.id
            assert baseline.result['stats']['Life']>0 and baseline.result['engineVersion']==imported.engine_version
            response={'ok':True}
        else:
            res=client.request(record['method'],record['path'],json=record.get('body'))
            if record['method']=='POST' and record['path']=='/api/v2/poe2/build-imports':
                posted+=1
                if posted==2:
                    threading.Thread(target=worker.run_once).start()
            response={'status':res.status_code,'json':res.json()}
            print("route", record['path'].split('/')[4].split('?')[0], res.status_code,round((monotonic()-started)*1000),file=sys.stderr)
    except Exception as exc:
        print('harness_exception',type(exc).__name__,file=sys.stderr)
        response={'status':500,'json':{'error':{'code':'TEST_HARNESS'}}}
    with output_lock:
        print(json.dumps({'n':record['n'],'resp':response}), flush=True)
with TestClient(api) as client, ThreadPoolExecutor(max_workers=5) as pool:
    for line in sys.stdin:
        record=json.loads(line)
        pool.submit(handle,client,record)
        if record.get('stop'):break
