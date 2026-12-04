from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from siphon import audit, contracts, demo, line, service, store, tail, valves
from siphon.__main__ import main
from siphon.contracts import Error
from siphon.store import Store

ROOT = Path(__file__).resolve().parents[1]


class Baseline(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'run.db'
        self.store = self.enterContext(Store(self.path))
        self.store.initialize()

    def cli(self, *args):
        output = StringIO()
        with patch('sys.argv', ['siphon', '--db', str(self.path), *args]), redirect_stdout(output):
            code = main()
        return code, json.loads(output.getvalue())

    def error(self, code, function, *args, **kwargs):
        with self.assertRaises(Error) as caught:
            function(*args, **kwargs)
        self.assertEqual(caught.exception.code, code)
        return caught.exception.details

    def create(self, mode, initial, limit=16):
        return service.seed(self.store, dict(scene=mode, mode=mode, initial=initial, limit=limit))

    def step(self, mode, tick, **inputs):
        return service.advance(self.store, mode, dict(scene=mode, event=f'e{tick}', tick=tick,
                                                      expected_version=tick - 1, **inputs))

    def play(self, name):
        case = next(case for case in demo.cases() if case['seed']['scene'] == 'demo-' + name)
        service.seed(self.store, case['seed'])
        receipts = [service.advance(self.store, op, req) for op, req in demo.requests(case)]
        for receipt in receipts:
            self.check_balances(receipt)
        self.assertTrue(audit.run(self.store, case['seed']['scene'])['ok'])
        return receipts

    def check_balances(self, receipt):
        l, v, t = (receipt.get(key) for key in ('line', 'valves', 'tail'))
        if l or v:
            gas = v or l
            self.assertEqual(gas['G_before'] + gas['gas_in'], gas['G'] + gas['gas_out'])
        if l:
            self.assertEqual(sum(l['V_before']) + l['i'], sum(l['V']) + l['m'])
            self.assertTrue(all(0 <= volume <= 6 for volume in l['V']))
        if t:
            self.assertEqual(t['T_before'] + t['Y_before'] + t['m'], t['T'] + t['Y'] + t['w'] + t['o'])
        if l and t:
            self.assertEqual(sum(l['V_before']) + t['T_before'] + t['Y_before'] + l['i'],
                             sum(l['V']) + t['T'] + t['Y'] + t['w'] + t['o'])
        for balance in receipt['balances'].values():
            self.assertEqual(balance['before'], balance['after'])

    def fields(self, row, **expected):
        self.assertEqual({key: row[key] for key in expected}, expected)

    def test_loaded_business_modules(self):
        for module in (line, valves, tail, store, service, audit):
            print(module.__file__, flush=True)
            self.assertTrue(Path(module.__file__).resolve().is_relative_to(ROOT / 'siphon'))

    def test_a_exhaust_changes_fill_order(self):
        a = self.play('A-normal')
        self.fields(a[0]['valves'], p=3, gas_out=0)
        self.fields(a[0]['valves']['exhaust'], pending=1, open=False)
        self.fields(a[0]['line'], A=0, R=0, section_limited=True)
        self.fields(a[1]['valves'], gas_out=2)
        self.fields(a[1]['valves']['exhaust'], open=True, pending=0)
        self.fields(a[1]['line'], G=4, A=200, R=2, V=[6, 4, 2], m=0)
        self.fields(a[3]['line'], V=[6, 2, 6], m=0, full=[False, True, False])
        self.fields(a[3]['tail'], Y=0)
        self.fields(a[4]['line'], m=6)
        self.fields(a[4]['tail'], Y=5, o=1)
        failed = self.play('A-failure')
        self.fields(failed[1]['line'], V=[6, 6, 0], G=6, R=0)
        self.fields(failed[1]['valves']['exhaust'], pending=0, fault=True)
        self.fields(failed[2]['valves']['exhaust'], pending=1, open=False, fault=False)
        self.fields(failed[3]['valves'], gas_out=2)
        self.fields(failed[3]['line'], V=[6, 4, 2])
        self.fields(failed[4]['tail'], Y=0)
        for suffix, combined in [('normal', a), ('failure', failed)]:
            for single, joint in zip(self.play('line-' + suffix), combined):
                self.assertEqual(single['line'], joint['line'])
            for single, joint in zip(self.play('valves-' + suffix), combined):
                self.assertEqual(single['valves'], joint['valves'])

    def test_b_surge_bypass_changes_spill_and_stock(self):
        b = self.play('B-normal')
        self.fields(b[0]['line'], H=6, m=2)
        self.fields(b[0]['tail'], a=2, T=2, Hr=0, Pt=dict(numerator=20, denominator=3), o=0)
        self.fields(b[1]['line'], H=-6, m=0)
        self.fields(b[1]['tail'], b=2, T=0, Hr=0, w=2, Y=5, Pt=dict(numerator=4, denominator=1))
        failed = self.play('B-failure')
        self.fields(failed[0]['tail'], Hr=6, o=2, T=0, tank_state='BYPASSED')
        self.fields(failed[1]['tail'], Hr=-6, w=2, Y=3, T=0)
        for suffix, combined in [('normal', b), ('failure', failed)]:
            for single, joint in zip(self.play('tail-' + suffix), combined):
                self.assertEqual(single['tail'], joint['tail'])

    def test_c_refill_rollback_reopen_original_key(self):
        c = self.play('C-normal')
        self.fields(c[0]['line'], H=-6, m=2, i=0, phase='OUTAGE')
        self.fields(c[0]['tail'], b=2, Y=3)
        self.fields(c[1]['valves'], p=-2, diagnostic='VACUUM_UNRELIEVED')
        self.fields(c[1]['valves']['vacuum'], pending=1)
        self.fields(c[2]['valves'], p=-4, gas_in=2)
        self.fields(c[2]['line'], V=[6, 6, 4], G=2, R=0)
        self.fields(c[2]['tail'], T=0, Y=1)
        self.fields(c[3]['line'], phase_before='OUTAGE', phase='REFILL', V=[6, 4, 6], G=2, m=0)
        self.fields(c[3]['tail'], w=1, Y=0)
        self.fields(c[4]['valves'], gas_out=2)
        self.fields(c[4]['line'], phase_before='REFILL', phase='DELIVERY', V=[4, 6, 2], G=0, R=4, m=4)
        self.fields(c[4]['tail'], a=2, T=2, Y=1)
        case = next(x for x in demo.cases() if x['seed']['scene'] == 'demo-C-failure')
        scene = case['seed']['scene']
        *prefix, (op, req) = demo.requests(case)
        with Store(self.path) as first:
            service.seed(first, case['seed'])
            for operation, request in prefix:
                service.advance(first, operation, request)
            before = service.show(first, scene)
            self.fields(before, version=4, next_tick=5)
            def abort():
                self.assertEqual(first.scene(scene)['version'], 5)
                self.assertIsNotNone(first.receipt(scene, 5))
                raise RuntimeError('interrupt')
            with self.assertRaisesRegex(RuntimeError, 'interrupt'):
                service.advance(first, op, req, before_commit=abort)
        with Store(self.path) as reopened:
            self.assertEqual(service.show(reopened, scene), before)
            for table in store.JOURNALS:
                self.assertEqual([row['tick'] for row in reopened.rows(table, scene)], [1, 2, 3, 4])
            recovered = service.advance(reopened, op, req)
            for key in ('line', 'valves', 'tail', 'balances'):
                self.assertEqual(recovered[key], c[4][key])
            after = service.show(reopened, scene)
            self.fields(after, version=5, next_tick=6)
            self.assertEqual(service.advance(reopened, op, req), recovered)
            self.assertEqual(service.show(reopened, scene), after)
            self.check_balances(recovered)
            self.assertTrue(audit.run(reopened, scene)['ok'])

    def test_water_gas_and_tank_boundaries(self):
        self.create('line', dict(V=[0, 6, 6], G=4, Q=2))
        self.error('INPUT_INVALID', self.step, 'line', 1, U=6, gas_out=0, gas_in=3)
        a = self.step('line', 1, U=6, gas_in=2, gas_out=0)
        self.fields(a['line'], V=[6, 6, 6], full=[False, True, True], G=6, R=0, H=-6, i=6, j=0, l=0, m=0)
        self.fields(self.step('line', 2, U=6, gas_in=2, gas_out=2)['line'], G=6, R=0)
        self.create('tail', dict(T=2, Y=0))
        self.fields(self.step('tail', 1, m=6, H=18, D=6)['tail'], T=3, Pt=dict(numerator=10, denominator=1),
                    a=1, Hr=15, w=5, deficit=1, Y=0)
        self.fields(self.step('tail', 2, m=0, H=-18, D=0, tank_bypass=True)['tail'], T=3, w=0, Y=0, Hr=-18)
        self.fields(self.step('tail', 3, m=0, H=-18, D=6)['tail'], T=0, b=3, Hr=-9, w=3, deficit=3)
        self.fields(self.step('tail', 4, m=0, H=-6, D=0)['tail'], b=0, Hr=-6, tank_state='IDLE')
        self.fields(self.step('tail', 5, m=0, H=6, D=0)['tail'], a=0, Hr=6, tank_state='IDLE')

    def test_valve_thresholds_clearance_stuck_and_gas_upper_bound(self):
        self.create('valves', dict(G=4))
        pressures = [3, 2, 3, 3, 2, 1, -2, -1, -2, -2, -2, -2, -1, -2, 0]
        results = [self.step('valves', tick, p=p, vacuum_fault=tick == 10)['valves']
                   for tick, p in enumerate(pressures, 1)]
        self.assertEqual([r['exhaust']['pending'] for r in results[:6]], [1, 0, 1, 0, 0, 0])
        self.assertEqual([r['exhaust']['open'] for r in results[:6]], [False, False, False, True, True, False])
        self.assertEqual([r['vacuum']['pending'] for r in results[6:]], [1, 0, 1, 0, 1, 0, 0, 0, 0])
        self.fields(results[9]['vacuum'], fault=True, open=False)
        self.fields(results[9], diagnostic='VACUUM_UNRELIEVED')
        self.fields(results[11], gas_in=2, G=2)
        self.fields(results[13], gas_in=2, G=6)
        self.fields(results[14]['vacuum'], open=False)
        self.create_full_vacuum()

    def create_full_vacuum(self):
        service.seed(self.store, dict(scene='full', mode='valves', limit=2, initial=dict(G=6)))
        for tick in (1, 2):
            r = service.advance(self.store, 'valves', dict(scene='full', event=str(tick), expected_version=tick-1, tick=tick, p=-2))
        self.fields(r['valves'], gas_in=0, G=6, diagnostic='VACUUM_UNRELIEVED')
        self.fields(r['valves']['vacuum'], open=True, pending=0, fault=False)

    def test_versions_limits_modes_defaults_and_idempotency(self):
        initial = dict(V=[0, 0, 0], G=0, Q=0)
        created = self.create('line', initial, 1)
        req = dict(scene='line', event='first', tick=1, expected_version=0, U=6, gas_in=0, gas_out=0)
        first = service.advance(self.store, 'line', req)
        self.assertEqual(self.store.initialize(), {'schema_version': 1})
        self.assertEqual(self.create('line', initial | dict(phase='FILLING'), 1), created)
        self.error('SEED_CONFLICT', self.create, 'line', initial, 2)
        self.assertEqual(service.advance(self.store, 'line', req), first)
        self.error('EVENT_CONFLICT', service.advance, self.store, 'line', req | dict(U=5))
        self.error('MODE_MISMATCH', service.advance, self.store, 'valves', dict(scene='line', event='other', tick=2, expected_version=1, p=3))
        self.error('VERSION_CONFLICT', service.advance, self.store, 'line', req | dict(event='other', tick=2))
        self.error('TICK_MISMATCH', service.advance, self.store, 'line', req | dict(event='other', expected_version=1))
        self.error('LIMIT_REACHED', service.advance, self.store, 'line', req | dict(event='other', tick=2, expected_version=1))
        self.fields(service.show(self.store, 'line'), version=1, next_tick=2, last_receipt=first)
        self.create('valves', dict(G=0))
        result = self.step('valves', 1, p=0)
        self.assertEqual(self.step('valves', 1, p=0, exhaust_fault=False, vacuum_fault=False), result)

    def test_input_cli_errors_and_historical_audit(self):
        self.assertEqual(self.cli('init'), (0, {'schema_version': 1}))
        request = self.path.with_name('request.json')
        request.write_text('{"scene":"a","scene":"b"}')
        self.assertEqual(self.cli('seed', '--input', str(request)), (1, dict(error='INPUT_INVALID', field='scene')))
        self.error('INPUT_INVALID', self.create, 'valves', dict(G=True))
        self.error('INPUT_INVALID', self.create, 'valves', dict(G=0, unknown=1))
        self.error('INPUT_INVALID', self.create, 'line', dict(V=[0, 0, 0], G=5, Q=2))
        self.create('line', dict(V=[0, 0, 0], G=0, Q=0))
        self.error('INPUT_INVALID', self.step, 'line', 1, U=6, gas_in=0, gas_out=1)
        self.step('line', 1, U=6, gas_in=0, gas_out=0)
        self.step('line', 2, U=6, gas_in=0, gas_out=0)
        original = self.store.at_tick('line_steps', 'line', 2)['detail']
        changed = json.loads(original) | dict(m=5)
        self.store.db.execute('UPDATE line_steps SET detail=? WHERE scene=? AND tick=?',
                              (contracts.dumps(changed), 'line', 2))
        self.assertEqual(self.cli('audit', '--scene', 'line', '--version', '1')[0], 0)
        code, error = self.cli('audit', '--scene', 'line')
        self.assertEqual(code, 1)
        self.fields(error, error='AUDIT_DIFFERENCE', tick=2, object='line_steps', field='detail.m')
        self.store.db.execute('UPDATE line_steps SET detail=? WHERE scene=? AND tick=?',
                              (original, 'line', 2))
        self.store.db.execute("UPDATE segments SET V=1 WHERE scene='line' AND segment=1")
        self.assertTrue(audit.run(self.store, 'line', 2)['ok'])
        error = self.error('AUDIT_DIFFERENCE', audit.run, self.store, 'line')
        self.fields(error, tick=2, object='segments', field='[0].V')

    def test_concurrent_connections_and_busy(self):
        self.create('tail', dict(T=0, Y=5))
        request = dict(scene='tail', tick=1, expected_version=0, m=0, H=0, D=2)
        barrier = threading.Barrier(2)
        def worker(event):
            with Store(self.path) as connection:
                barrier.wait(timeout=3)
                try:
                    return service.advance(connection, 'tail', request | dict(event=event))
                except Error as exc:
                    return exc.code
        from concurrent.futures import ThreadPoolExecutor
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(worker, ('one', 'two')))
        self.assertEqual(results.count('VERSION_CONFLICT'), 1)
        self.fields(next(r for r in results if isinstance(r, dict))['tail'], Y=3, w=2)
        self.assertEqual(len(self.store.rows('events', 'tail')), 1)
        self.assertTrue(audit.run(self.store, 'tail')['ok'])
        with self.store.transaction(write=True):
            code, error = self.cli('init')
            self.assertEqual(code, 1)
            self.fields(error, error='BUSY', retryable=True)

    def test_maximum_duration_and_validation_boundaries(self):
        self.error('INPUT_INVALID', self.create, 'tail', dict(T=0, Y=0), 257)
        self.error('INPUT_INVALID', self.create, 'tail', dict(T=0, Y=0), 0)
        self.create('tail', dict(T=0, Y=0), 256)
        self.error('INPUT_INVALID', self.step, 'tail', 1, m=0, H=1, D=0)
        self.error('INPUT_INVALID', self.step, 'tail', 1, m=0, H=0, D=0, tank_bypass=1)
        for tick in range(1, 257):
            receipt = self.step('tail', tick, m=0, H=0, D=0)
            self.check_balances(receipt)
        self.fields(receipt, version=256, next_tick=257)
        self.error('LIMIT_REACHED', self.step, 'tail', 257, m=0, H=0, D=0)
        self.fields(audit.run(self.store, 'tail', 0), version=0, checked_ticks=0)
        self.fields(audit.run(self.store, 'tail'), version=256, checked_ticks=256)

    def test_demo_repetition_preserves_ledger(self):
        first = demo.run(self.store)
        before = list(self.store.db.iterdump())
        second = demo.run(self.store)
        self.assertEqual(list(self.store.db.iterdump()), before)
        self.assertEqual(first.keys(), second.keys())
        self.assertEqual(len(first), 12)
        self.assertEqual(first['demo-C-failure']['recovery'], dict(rolled_back_version=4, resumed_version=5))
        for scene in first:
            self.assertEqual(first[scene]['receipts'], second[scene]['receipts'])
