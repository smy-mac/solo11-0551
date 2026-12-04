"""Fixed synthetic exercises through the production application service."""

from pathlib import Path

from . import audit, contracts, service
from .store import Store


class DemonstrationInterruption(Exception):
    pass


def interrupt():
    raise DemonstrationInterruption


def cases():
    return contracts.read(Path(__file__).resolve().parent.parent / 'fixtures' / 'demo.json')


def requests(case):
    scene = case['seed']['scene']
    mode = case['seed']['mode']
    for tick, inputs in enumerate(case['steps'], 1):
        yield ('step' if mode == 'joint' else mode), dict(
            scene=scene, event=f'{scene}-{tick}', tick=tick, expected_version=tick - 1, **inputs)


def run(store):
    store.initialize()
    reports = {}
    for case in cases():
        scene = case['seed']['scene']
        service.seed(store, case['seed'])
        receipts = []
        recovery = None
        for operation, request in requests(case):
            if request['tick'] != case.get('interrupt'):
                receipts.append(service.advance(store, operation, request))
                continue
            before = service.show(store, scene)
            try:
                receipt = service.advance(store, operation, request, before_commit=interrupt)
            except DemonstrationInterruption:
                path = store.db.execute('PRAGMA database_list').fetchone()['file']
                if path:
                    with Store(path) as reopened:
                        receipt, recovery = recover(reopened, before, operation, request)
                else:
                    receipt, recovery = recover(store, before, operation, request)
            receipts.append(receipt)
        reports[scene] = dict(receipts=receipts, audit=audit.run(store, scene), recovery=recovery)
    return reports


def recover(store, before, operation, request):
    scene = request['scene']
    tick = request['tick']
    unchanged = service.show(store, scene) == before
    evidence = audit.run(store, scene)
    if not unchanged:
        raise contracts.Error('RECOVERY_DIFFERENCE', scene=scene, tick=tick)
    receipt = service.advance(store, operation, request)
    if service.advance(store, operation, request) != receipt:
        raise contracts.Error('RECOVERY_DIFFERENCE', scene=scene, tick=tick)
    return receipt, dict(rolled_back_version=evidence['version'], resumed_version=receipt['version'])
