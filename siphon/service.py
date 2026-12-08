"""Application service shared by the independent benches and joint exercise."""

import json

from . import archive, contracts, line, tail, valves
from .contracts import Error, dumps


def save_line(store, scene, V, Q, phase):
    for segment, volume in enumerate(V, 1):
        store.put_device('segments', scene, segment, volume)
    store.put_device('line_state', scene, Q, phase)


def save_tail(store, scene, T, Y, Pt):
    store.put_device('surge_tanks', scene, T, Pt['numerator'], Pt['denominator'])
    store.put_device('channels', scene, Y)


def seed(store, data):
    data = contracts.seed(data)
    scene, mode, initial = data['scene'], data['mode'], data['initial']
    result = dict(scene=scene, mode=mode, limit=data['limit'], version=0, next_tick=1)
    with store.transaction(write=True):
        store.require_schema()
        canonical = dumps(data)
        row = store.db.execute('SELECT seed FROM scenes WHERE scene=?', (scene,)).fetchone()
        if row:
            if row[0] != canonical:
                raise Error('SEED_CONFLICT', scene=scene)
            return result
        store.db.execute('INSERT INTO scenes VALUES (?,?,0,1)', (scene, canonical))
        if 'G' in initial:
            store.put_device('crown_pockets', scene, initial['G'])
        if 'V' in initial:
            save_line(store, scene, initial['V'], initial['Q'], initial['phase'])
        if mode in ('valves', 'joint'):
            for name, state in valves.initial().items():
                store.put_device('valves', scene, name, state['open'], state['pending'])
        if 'T' in initial:
            save_tail(store, scene, initial['T'], initial['Y'], tail.pressure(initial['T']))
    return result


def balance(before, after):
    if before != after:
        raise Error('BALANCE_ERROR', before=before, after=after)
    return dict(before=before, after=after)


def advance(store, operation, data, *, before_commit=None):
    request = contracts.request(operation, data)
    scene, event, tick = request['scene'], request['event'], request['tick']
    canonical = dumps(request)
    with store.transaction(write=True):
        store.require_schema()
        row = store.scene(scene)
        previous = store.db.execute(
            'SELECT tick, operation, request FROM events WHERE scene=? AND event=?', (scene, event)
        ).fetchone()
        if previous:
            if (previous['operation'], previous['request']) != (operation, canonical):
                raise Error('EVENT_CONFLICT', scene=scene, event=event)
            return archive.stored_receipt(store, scene, previous['tick'])
        origin = json.loads(row['seed'])
        mode = origin['mode']
        if mode != ('joint' if operation == 'step' else operation):
            raise Error('MODE_MISMATCH', scene=scene, mode=mode, operation=operation)
        if request['expected_version'] != row['version']:
            raise Error('VERSION_CONFLICT', scene=scene, expected_version=request['expected_version'], version=row['version'])
        if tick != row['next_tick']:
            raise Error('TICK_MISMATCH', scene=scene, tick=tick, next_tick=row['next_tick'])
        if tick > origin['limit']:
            raise Error('LIMIT_REACHED', scene=scene, limit=origin['limit'])
        contracts.check_bounds(operation, request)
        result = dict(scene=scene, event=event, tick=tick, operation=operation,
                      version=row['version'] + 1, next_tick=tick + 1)
        devices = store.devices(scene)
        store.db.execute('INSERT INTO events VALUES (?,?,?,?,?)', (scene, tick, event, operation, canonical))
        result.update(advance_devices(store, scene, tick, mode, devices, request))
        store.journal('receipts', scene, tick, result)
        store.db.execute('UPDATE scenes SET version=?,next_tick=? WHERE scene=?',
                         (result['version'], result['next_tick'], scene))
        if before_commit is not None:
            before_commit()
    return result


def advance_devices(store, scene, tick, mode, devices, request):
    result = {}
    balances = {}
    if mode != 'tail':
        G = devices['crown_pockets'][0]['G']
    if mode in ('line', 'joint'):
        V = [row['V'] for row in devices['segments']]
        Q, phase = (devices['line_state'][0][key] for key in ('Q', 'phase'))
    if mode in ('valves', 'joint'):
        p = request['p'] if mode == 'valves' else line.pressure(V, Q, request['U'])
        valve_before = {row['type']: dict(open=bool(row['open']), pending=row['pending'])
                        for row in devices['valves']}
        gas = valves.advance(G, valve_before, p, request['exhaust_fault'], request['vacuum_fault'])
        result['valves'] = gas
        store.journal('gas_legs', scene, tick, gas)
        for name in valves.TYPES:
            state = gas[name]
            store.put_device('valves', scene, name, state['open'], state['pending'])
    elif mode == 'line':
        gas = request
        if gas['gas_out'] > G:
            contracts.invalid('gas_out')
        if gas['gas_in'] > 6 - G + gas['gas_out']:
            contracts.invalid('gas_in')
    if mode != 'tail':
        gas_in, gas_out = gas['gas_in'], gas['gas_out']
        G1 = G - gas_out + gas_in
        balances['gas'] = balance(G + gas_in, G1 + gas_out)
        store.put_device('crown_pockets', scene, G1)
    if mode in ('line', 'joint'):
        column = line.advance(V, G, Q, phase, request['U'], gas_in, gas_out)
        result['line'] = column
        balances['line_water'] = balance(sum(V) + column['i'], sum(column['V']) + column['m'])
    if mode in ('tail', 'joint'):
        T, Y = devices['surge_tanks'][0]['T'], devices['channels'][0]['Y']
        source = column if mode == 'joint' else request
        delivery = tail.advance(T, Y, source['m'], source['H'], request['D'], request['tank_bypass'])
        result['tail'] = delivery
        store.journal('water_legs', scene, tick, delivery)
        save_tail(store, scene, delivery['T'], delivery['Y'], delivery['Pt'])
        tail_after = sum(delivery[key] for key in ('T', 'Y', 'w', 'o'))
        balances['tail_water'] = balance(T + Y + source['m'], tail_after)
        if mode == 'joint':
            balances['joint_water'] = balance(sum(V) + T + Y + column['i'], sum(column['V']) + tail_after)
    if mode in ('line', 'joint'):
        column['phase'] = line.next_phase(phase, request['U'], column['m'])
        store.journal('line_steps', scene, tick, column)
        save_line(store, scene, column['V'], column['R'], column['phase'])
    result['balances'] = balances
    store.journal('balances', scene, tick, balances)
    return result


def show(store, scene):
    contracts.identifier(scene, 'scene')
    with store.transaction():
        store.require_schema()
        row = store.scene(scene)
        origin = json.loads(row['seed'])
        return dict(scene=scene, mode=origin['mode'], limit=origin['limit'], version=row['version'],
                    next_tick=row['next_tick'], devices=store.devices(scene),
                    last_receipt=archive.stored_receipt(store, scene, row['version']))
