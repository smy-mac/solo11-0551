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


def run(store, scene, version=None):
    contracts.identifier(scene, 'scene')
    with store.transaction(), Store(':memory:') as replay:
        store.require_schema()
        current = store.scene(scene)
        target = current['version'] if version is None else version
        if type(target) is not int or not 0 <= target <= current['version']:
            contracts.invalid('version')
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
            for table, actual_rows in journals.items():
                expected = replay.at_tick(table, scene, tick)
                actual = actual_rows.get(tick)
                if expected is None and actual is None:
                    continue
                if expected is None or actual is None:
                    fail(scene, tick, table, 'row')
                compare(scene, tick, table, expected, actual)
        if version is None:
            extra = [(tick, table) for table, rows in journals.items() for tick in rows if not 1 <= tick <= target]
            if extra:
                tick, table = min(extra)
                fail(scene, tick, table, 'row')
            field = difference(dict(replay.scene(scene)), dict(current))
            if field:
                fail(scene, target, 'scenes', field)
            actual = store.devices(scene)
            for table, expected in replay.devices(scene).items():
                field = difference(expected, actual[table])
                if field:
                    fail(scene, target, table, field)
        return dict(scene=scene, version=target, checked_ticks=target, current_devices=version is None, ok=True)
