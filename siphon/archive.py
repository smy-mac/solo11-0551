"""Optional archival of finished joint-exercise ticks and degraded ledger reads.

A batch archives two to eight consecutive, already committed ticks of one joint
scene.  The archive block keeps the single remaining copy of every ``line`` and
``tail`` detail and of the full receipts; the live journals only retain event
keys, canonical requests, valve gas legs, conservation balances and trimmed
receipt envelopes.  Exactly two complete original details are additionally kept
as on-site backups so that a chosen class of fact can still be checked after the
archive block becomes unreadable.
"""

import json

from . import audit, contracts, service
from .contracts import Error, dumps
from .store import JOURNALS, Store

DETAIL_TABLES = ('line_steps', 'water_legs')
POLICIES = ('auto', 'channel', 'chain')

ARCHIVE_DDL = (
    """CREATE TABLE IF NOT EXISTS archive_batches (
        scene TEXT NOT NULL, batch_id INTEGER NOT NULL,
        first_tick INTEGER NOT NULL, last_tick INTEGER NOT NULL,
        policy TEXT NOT NULL, policy_note TEXT NOT NULL,
        created_version INTEGER NOT NULL,
        PRIMARY KEY (scene, batch_id)
    )""",
    """CREATE TABLE IF NOT EXISTS archive_blocks (
        scene TEXT NOT NULL, batch_id INTEGER NOT NULL, payload TEXT NOT NULL,
        PRIMARY KEY (scene, batch_id),
        FOREIGN KEY (scene, batch_id) REFERENCES archive_batches
    )""",
    """CREATE TABLE IF NOT EXISTS archive_backups (
        scene TEXT NOT NULL, batch_id INTEGER NOT NULL,
        tick INTEGER NOT NULL, kind TEXT NOT NULL, detail TEXT NOT NULL,
        PRIMARY KEY (scene, batch_id, tick, kind)
    )""",
)


def ensure_tables(store):
    for statement in ARCHIVE_DDL:
        store.db.execute(statement)


def tables_present(store):
    row = store.db.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_batches'"
    ).fetchone()
    return row is not None


def parse_archive_request(data):
    value = contracts.fields(data, ('scene', 'ticks'), {'policy': 'auto'})
    contracts.identifier(value['scene'], 'scene')
    ticks = value['ticks']
    if type(ticks) is not list or not ticks or any(type(tick) is not int for tick in ticks):
        contracts.invalid('ticks')
    if not 2 <= len(ticks) <= 8:
        contracts.invalid('ticks')
    if any(ticks[index] + 1 != ticks[index + 1] for index in range(len(ticks) - 1)):
        contracts.invalid('ticks')
    if value['policy'] not in POLICIES:
        contracts.invalid('policy')
    return value


def _load_json(text):
    return json.loads(text, object_pairs_hook=contracts.pairs, parse_constant=contracts.invalid)


def _replay_prefix(store, scene, target):
    replay = Store(':memory:')
    replay.initialize()
    origin = _load_json(store.scene(scene)['seed'])
    service.seed(replay, origin)
    for event in store.rows('events', scene, target):
        request = _load_json(event['request'])
        service.advance(replay, event['operation'], request)
    return replay


def _verify_batch(store, scene, ticks, replay):
    """Compare every original journal row of the batch with a fresh replay."""
    for tick in ticks:
        for table in JOURNALS:
            expected = replay.at_tick(table, scene, tick)
            actual = store.at_tick(table, scene, tick)
            if expected is None or actual is None:
                raise Error('ARCHIVE_VERIFY_DIFFERENCE', scene=scene, tick=tick,
                            object=table, field='row')
            try:
                audit.compare(scene, tick, table, expected, actual)
            except Error as exc:
                if exc.code != 'AUDIT_DIFFERENCE':
                    raise
                raise Error('ARCHIVE_VERIFY_DIFFERENCE', scene=scene, tick=tick,
                            object=exc.details.get('object'), field=exc.details.get('field'))


def _chain_candidate(line_detail, tail_detail):
    """A stop-supply delivery funded by water released from the surge tank."""
    return (line_detail['m'] == 0 and line_detail['H'] < 0
            and tail_detail['b'] > 0 and tail_detail['w'] > 0)


def _select_backups(tick_details, policy):
    candidates = [tick for tick, (line_detail, tail_detail) in tick_details.items()
                  if _chain_candidate(line_detail, tail_detail)]
    if candidates and policy in ('auto', 'chain'):
        tick = sorted(candidates, key=lambda item: (
            -tick_details[item][1]['b'], -tick_details[item][1]['w'], item))[0]
        backups = [dict(tick=tick, kind='line_steps'), dict(tick=tick, kind='water_legs')]
        return 'chain', tick, backups
    if policy == 'chain':
        raise Error('ARCHIVE_POLICY_EMPTY', reason='no stop-supply tank-release tick in batch')
    ordered = sorted(tick_details, key=lambda tick: (
        -tick_details[tick][1]['w'], -tick_details[tick][1]['b'], tick))
    chosen = sorted(ordered[:2])
    return 'channel', None, [dict(tick=tick, kind='water_legs') for tick in chosen]


def _policy_note(resolved, chain_tick, tick_details):
    if resolved == 'chain':
        line_detail, tail_detail = tick_details[chain_tick]
        return (f"第 {chain_tick} 拍末段实出 m={line_detail['m']}、原始锤 H={line_detail['H']}，"
                f"罐放出 b={tail_detail['b']}、实交 w={tail_detail['w']}："
                "停供交水由罐内存水补上，优先留存该拍 line/tail 同拍原件。")
    deliveries = ', '.join(f"第 {tick} 拍 w={detail[1]['w']}" for tick, detail in sorted(tick_details.items()))
    return "本批无停供放罐补交事实，按罐渠连续留档，优先留存两拍罐渠原件以核对整段每拍实交：" + deliveries + "。"


def _block_loss_evidence(resolved, chain_tick, tick_details, backups):
    if resolved == 'chain':
        line_detail, tail_detail = tick_details[chain_tick]
        lines = [
            f"第 {chain_tick} 拍 line_steps 原件：末段实出 m={line_detail['m']}、原始锤 H={line_detail['H']}",
            f"第 {chain_tick} 拍 water_legs 原件：放罐 b={tail_detail['b']}、实交 w={tail_detail['w']}，"
            "可核实该拍停供交水确实由罐里的水补上",
        ]
    else:
        lines = []
        for backup in backups:
            tail_detail = tick_details[backup['tick']][1]
            lines.append(f"第 {backup['tick']} 拍 water_legs 原件：实交 w={tail_detail['w']}、"
                         f"放罐 b={tail_detail['b']}")
        lines.append("备用罐渠原件可逐拍核对整段实交量")
    lines.append("其余各拍 line/tail 分录与全部原回执在主块失读后只能复算，证据不全")
    return lines


def archive(store, data):
    request = parse_archive_request(data)
    scene, ticks, policy = request['scene'], request['ticks'], request['policy']
    with store.transaction(write=True):
        ensure_tables(store)
        store.require_schema()
        row = store.scene(scene)
        origin = json.loads(row['seed'])
        if origin['mode'] != 'joint':
            raise Error('MODE_MISMATCH', scene=scene, mode=origin['mode'], operation='archive')
        version, next_tick = row['version'], row['next_tick']
        if ticks[0] < 1 or ticks[-1] > version:
            raise Error('ARCHIVE_RANGE_INVALID', scene=scene, ticks=ticks, version=version)
        previous_batches = store.db.execute(
            'SELECT batch_id, first_tick, last_tick FROM archive_batches WHERE scene=? ORDER BY batch_id',
            (scene,)).fetchall()
        for earlier in previous_batches:
            if not (ticks[-1] < earlier['first_tick'] or ticks[0] > earlier['last_tick']):
                raise Error('ARCHIVE_RANGE_INVALID', scene=scene, ticks=ticks,
                            batch_id=earlier['batch_id'])
        with _replay_prefix(store, scene, version) as replay:
            _verify_batch(store, scene, ticks, replay)
            receipts = {tick: _load_json(store.at_tick('receipts', scene, tick)['result'])
                        for tick in ticks}
            tick_details = {}
            details = {}
            for tick in ticks:
                line_detail = _load_json(store.at_tick('line_steps', scene, tick)['detail'])
                tail_detail = _load_json(store.at_tick('water_legs', scene, tick)['detail'])
                tick_details[tick] = (line_detail, tail_detail)
                details[tick] = dict(line_steps=line_detail, water_legs=tail_detail)
            resolved, chain_tick, backups = _select_backups(tick_details, policy)
            batch_id = (previous_batches[-1]['batch_id'] + 1) if previous_batches else 1
            payload = dict(scene=scene, batch_id=batch_id, ticks=ticks,
                           receipts={str(tick): receipts[tick] for tick in ticks},
                           details={str(tick): details[tick] for tick in ticks})
            note = _policy_note(resolved, chain_tick, tick_details)
            store.db.execute('INSERT INTO archive_batches VALUES (?,?,?,?,?,?,?)',
                             (scene, batch_id, ticks[0], ticks[-1], resolved, note, version))
            store.db.execute('INSERT INTO archive_blocks VALUES (?,?,?)',
                             (scene, batch_id, dumps(payload)))
            for backup in backups:
                line_detail, tail_detail = tick_details[backup['tick']]
                original = line_detail if backup['kind'] == 'line_steps' else tail_detail
                store.db.execute(
                    'INSERT INTO archive_backups VALUES (?,?,?,?,?)',
                    (scene, batch_id, backup['tick'], backup['kind'], dumps(original)))
            placeholders = ','.join('?' for _ in ticks)
            for table in DETAIL_TABLES:
                store.db.execute(
                    f'DELETE FROM {table} WHERE scene=? AND tick IN ({placeholders})',
                    (scene, *ticks))
            for tick in ticks:
                trimmed = {key: value for key, value in receipts[tick].items()
                           if key not in ('line', 'tail')}
                store.db.execute('UPDATE receipts SET result=? WHERE scene=? AND tick=?',
                                 (dumps(trimmed), scene, tick))
        return dict(
            scene=scene, batch_id=batch_id, ticks=ticks, version=version, next_tick=next_tick,
            policy=resolved,
            retention_priority=('停供拍的罐补因果链（同拍 line 的 m、H 与 tail 的 b、w 原件）'
                                if resolved == 'chain'
                                else '整段每拍实交量（罐渠 water_legs 原件）'),
            policy_note=note,
            block_loss_evidence=_block_loss_evidence(resolved, chain_tick, tick_details, backups),
            backups=backups,
            removed=dict(line_steps=list(ticks), water_legs=list(ticks),
                         receipts_trimmed=list(ticks)),
        )


def read_ledger(store, scene):
    """Map archived ticks to their block payloads and surviving backups."""
    ledger = dict(batches=[], blocks={}, tick_batch={}, missing=set(), backups={})
    if not tables_present(store):
        return ledger
    ledger['batches'] = [dict(row) for row in store.db.execute(
        'SELECT * FROM archive_batches WHERE scene=? ORDER BY batch_id', (scene,))]
    for batch in ledger['batches']:
        batch_id = batch['batch_id']
        row = store.db.execute(
            'SELECT payload FROM archive_blocks WHERE scene=? AND batch_id=?',
            (scene, batch_id)).fetchone()
        if row is None:
            ledger['missing'].add(batch_id)
        else:
            ledger['blocks'][batch_id] = _load_json(row['payload'])
        for tick in range(batch['first_tick'], batch['last_tick'] + 1):
            ledger['tick_batch'][tick] = batch_id
    for row in store.db.execute('SELECT tick, kind, detail FROM archive_backups WHERE scene=?',
                                (scene,)):
        ledger['backups'][(row['tick'], row['kind'])] = _load_json(row['detail'])
    return ledger


def stored_receipt(store, scene, tick):
    """Return the full receipt, restoring line/tail sections from an archive block."""
    row = store.at_tick('receipts', scene, tick)
    if row is None:
        return None
    result = json.loads(row['result'])
    ledger = read_ledger(store, scene)
    batch_id = ledger['tick_batch'].get(tick)
    if batch_id is None:
        return result
    if batch_id in ledger['missing']:
        raise Error('ARCHIVE_BLOCK_MISSING', scene=scene, tick=tick, batch_id=batch_id)
    return ledger['blocks'][batch_id]['receipts'][str(tick)]
