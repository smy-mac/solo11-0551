"""Replay journal evidence in an isolated SQLite database."""

import json

from . import contracts, service
from .contracts import Error, dumps
from .store import JOURNALS, Store

JSON_COLUMNS = {'request', 'result', 'detail'}


def difference(expected, actual, prefix=''):
    if type(expected) is not type(actual):
        return prefix or 'row'
    if isinstance(expected, dict):
        for key in sorted(expected.keys() | actual.keys()):
            path = f'{prefix}.{key}' if prefix else key
            if key not in expected or key not in actual:
                return path
            found = difference(expected[key], actual[key], path)
            if found:
                return found
    elif isinstance(expected, list):
        if len(expected) != len(actual):
            return prefix or 'row_count'
        for index, (left, right) in enumerate(zip(expected, actual)):
            found = difference(left, right, f'{prefix}[{index}]')
            if found:
                return found
    elif expected != actual:
        return prefix or 'value'
    return None


def fail(scene, tick, table, field, **details):
    raise Error('AUDIT_DIFFERENCE', scene=scene, tick=tick, object=table, field=field, **details)


def compare(scene, tick, table, expected, actual):
    for key in sorted(expected.keys() | actual.keys()):
        if key in JSON_COLUMNS and key in expected and key in actual:
            try:
                parsed = json.loads(actual[key], object_pairs_hook=contracts.pairs,
                                    parse_constant=contracts.invalid)
            except (TypeError, ValueError, Error, RecursionError):
                fail(scene, tick, table, key)
            field = difference(json.loads(expected[key]), parsed, key)
            if field:
                fail(scene, tick, table, field)
            if actual[key] != expected[key]:
                fail(scene, tick, table, key)
    field = difference(expected, actual)
    if field:
        fail(scene, tick, table, field)


def _restored_row(tick, table, value):
    return {'tick': tick, table: dumps(value)}


def run(store, scene, version=None):
    from . import archive
    contracts.identifier(scene, 'scene')
    with store.transaction(), Store(':memory:') as replay:
        store.require_schema()
        current = store.scene(scene)
        target = current['version'] if version is None else version
        if type(target) is not int or not 0 <= target <= current['version']:
            contracts.invalid('version')
        ledger = archive.read_ledger(store, scene)
        replay.initialize()
        try:
            origin = json.loads(current['seed'], object_pairs_hook=contracts.pairs,
                                parse_constant=contracts.invalid)
            service.seed(replay, origin)
        except (Error, ValueError, TypeError, RecursionError):
            fail(scene, 0, 'scenes', 'seed')
        if origin['scene'] != scene or dumps(contracts.seed(origin)) != current['seed']:
            fail(scene, 0, 'scenes', 'seed')
        if target > origin['limit']:
            fail(scene, origin['limit'] + 1, 'scenes', 'version')
        journals = {table: {row['tick']: row for row in store.rows(table, scene, None if version is None else target)}
                    for table in JOURNALS}
        evidence = []
        for tick in range(1, target + 1):
            event = journals['events'].get(tick)
            if event is None:
                fail(scene, tick, 'events', 'row')
            try:
                request = json.loads(event['request'], object_pairs_hook=contracts.pairs,
                                     parse_constant=contracts.invalid)
                if type(request) is not dict or request.get('scene') != scene or request.get('tick') != tick:
                    raise Error('INPUT_INVALID')
                service.advance(replay, event['operation'], request)
            except (Error, KeyError, AttributeError, TypeError, ValueError, RecursionError) as exc:
                fail(scene, tick, 'events', 'request', reason=getattr(exc, 'code', type(exc).__name__))
            batch_id = ledger['tick_batch'].get(tick)
            archived = batch_id is not None
            degraded = archived and batch_id in ledger['missing']
            entry = dict(tick=tick, batch_id=batch_id) if degraded else None
            for table, actual_rows in journals.items():
                expected = replay.at_tick(table, scene, tick)
                actual = actual_rows.get(tick)
                if not archived or table not in archive.DETAIL_TABLES + ('receipts',):
                    if expected is None and actual is None:
                        continue
                    if expected is None or actual is None:
                        fail(scene, tick, table, 'row')
                    compare(scene, tick, table, expected, actual)
                    if entry is not None:
                        entry[table] = 'original'
                    continue
                if not degraded:
                    block = ledger['blocks'][batch_id]
                    if table == 'receipts':
                        restored = block['receipts'][str(tick)]
                        compare(scene, tick, table, expected,
                                _restored_row(tick, 'result', restored))
                        trimmed = {key: value for key, value in restored.items()
                                   if key not in ('line', 'tail')}
                        if actual is None or actual['tick'] != tick or json.loads(actual['result']) != trimmed:
                            fail(scene, tick, table, 'row')
                    else:
                        compare(scene, tick, table, expected,
                                _restored_row(tick, 'detail',
                                              block['details'][str(tick)][table]))
                        if actual is not None:
                            fail(scene, tick, table, 'row')
                    continue
                if table == 'receipts':
                    recomputed = json.loads(expected['result'])
                    trimmed = {key: value for key, value in recomputed.items()
                               if key not in ('line', 'tail')}
                    if actual is None or json.loads(actual['result']) != trimmed:
                        fail(scene, tick, table, 'row')
                    entry['receipts'] = dict(evidence='recomputed', receipt=recomputed)
                    continue
                recomputed = json.loads(expected['detail'])
                backup = ledger['backups'].get((tick, table))
                if backup is not None:
                    mismatch = difference(backup, recomputed, 'detail')
                    if mismatch:
                        fail(scene, tick, table, mismatch)
                    entry[table] = dict(evidence='original', detail=backup)
                else:
                    entry[table] = dict(evidence='recomputed', detail=recomputed)
            if entry is not None:
                evidence.append(entry)
        if version is None:
            extra = [(tick, table) for table, rows in journals.items() for tick in rows if not 1 <= tick <= target]
            if extra:
                tick, table = min(extra)
                fail(scene, tick, table, 'row')
            field = difference(dict(replay.scene(scene)), dict(current))
            if field:
                fail(scene, target, 'scenes', field)
            actual_devices = store.devices(scene)
            for table, expected in replay.devices(scene).items():
                field = difference(expected, actual_devices[table])
                if field:
                    fail(scene, target, table, field)
        result = dict(scene=scene, version=target, checked_ticks=target,
                      current_devices=version is None, ok=not evidence)
        if ledger['batches']:
            result['degraded'] = bool(evidence)
            result['missing_blocks'] = sorted(ledger['missing'])
            result['evidence'] = evidence
        return result
