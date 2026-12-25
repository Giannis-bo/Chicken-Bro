"""Export the aggregate checks for this release. Exclude identities, session material and site configuration."""
from pathlib import Path
import hashlib
import json
import subprocess
import sys

pin = '9ad719296885a0c438382be50af3460df60973c751b9b63cda1afa545d8fe12a'
tools = 'aebec5dc2dd142cec9bfaa623ecbd81542ba70b75529980a8a3c830279d42c67'
root = Path('/var/lib/chickenbro-engines-20261225')
folder = root / pin[:16]
package = folder / 'delivery.json'
assert hashlib.sha256(package.read_bytes()).hexdigest()==pin
meta = json.loads(package.read_bytes())
operators = root / ('tools-'+tools[:16])
assert hashlib.sha256(operators.with_suffix('.tar').read_bytes()).hexdigest()==tools
subprocess.run(['sha256sum','-c','--quiet','SHA256SUMS'],cwd=operators,check=True)
sys.path.insert(0,str(operators))
import release as r


def load(path):
    return json.loads(path.read_bytes())


def export(target):
    pair=r.Pair(pin,target)
    pair.verify(True)
    site=folder/target
    mark=load(site/'activated.json')
    receipt=site/'accept'
    assert all(load(site/file)==mark for file in ['passed.json','business-ok.json','browser-ok.json',
                                                 'chat-ok.json','observe-ok.json'])
    assert [r.d.pid(u) for u in pair.units]==mark['pids'] and all(r.d.show(u,'NRestarts')=='0' for u in pair.units)
    assert r.d.idle(pair.db)
    history=load(receipt/'history.json')
    assert set(history['reports'])=={'complete'}
    chat=[load(p) for game in ('poe2','wow') for p in sorted(receipt.glob(game+'-*.json'))]
    assert {c['game'] for c in chat if c['status']=='succeeded' and c['event']=='completed'}=={'wow','poe2'}
    return dict(activation=mark['since'],switchSeconds=mark['seconds'],sameProcesses=True,emptyQueues=True,
                noRestarts=True,observed=load(site/'observation.json'),history=history,
                simc=load(receipt/'simc.json'),pob=load(receipt/'pob.json'),prior=load(receipt/'original-v2.json'),
                previous=load(receipt/'previous.json'),chat=chat,browser=load(receipt/'browser.json'),sessionsRevoked=True,secondOwnerDenied=True,
                guestRejected=True,csrfRejected=True,verifiedAssets=len(meta[target]),routeCount=3,
                rollback=load(folder/'recovery/verified.json')['databases'][target])


with r.d.locks():
    targets={key:export(key) for key in ('candidate','production')}
    assert [r.d.pid(u) for u in r.d.UNITS['qqbot']]==[3213841,3213844]
    print(json.dumps(dict(sourceCommit=meta['sourceCommit'],parentDelivery=meta['parentDelivery'],deliveryPin=pin,
          toolsSha256=tools,targets=targets,qqbotProcessesUnchanged=True,manualAcceptance=False,
          productionRollbackDrill=False,gameVersion='12.1.7.71586',simcCommit=r.SIM,pob=r.V),indent=2))
