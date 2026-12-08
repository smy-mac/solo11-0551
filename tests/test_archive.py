"""Unittests for joint-scene archival and the degraded audit interpretation."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from siphon import archive, audit, service
from siphon.contracts import Error, dumps
from siphon.store import Store


class ArchiveCase(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / 'run.db'
        self.store = self.enterContext(Store(self.path))
        self.store.initialize()

    def cli(self, *args):
        output = StringIO()
        with patch('sys.argv', ['siphon', '--db', str(self.path), *args]), redirect_stdout(output):
            from siphon.__main__ import main
            code = main()
        return code, json.loads(output.getvalue())

    def error(self, code, function, *args):
        with self.assertRaises(Error) as caught:
            function(*args)
        self.assertEqual(caught.exception.code, code)
        return caught.exception.details

    def seed_joint(self, initial=None, limit=8):
        initial = initial or dict(V=[6, 6, 6], G=0, Q=0, T=1, Y=0)
        service.seed(self.store, dict(scene='joint-demo', mode='joint',
                                      limit=limit, initial=initial))

    def step(self, tick, **inputs):
        return service.advance(
            self.store, 'step',
            dict(scene='joint-demo', event=f'e{tick}', tick=tick,
                 expected_version=tick - 1, **inputs))

    def play_two_ticks(self):
        self.seed_joint()
        first = self.step(1, U=1, D=1)
        second = self.step(2, U=0, D=2)
        self.assertEqual(first['line']['m'], 2)
        self.assertEqual(first['line']['H'], 6)
        self.assertEqual(first['tail']['a'], 2)
        self.assertEqual(first['tail']['w'], 0)
        self.assertEqual(second['line']['m'], 0)
        self.assertEqual(second['line']['H'], -6)
        self.assertEqual(second['tail']['b'], 2)
        self.assertEqual(second['tail']['w'], 2)
        return first, second

    def remove_block(self, batch_id=1):
        self.store.db.execute('DELETE FROM archive_blocks WHERE scene=? AND batch_id=?',
                              ('joint-demo', batch_id))

    def test_real_ledger_collects_repeated_details(self):
        first, second = self.play_two_ticks()
        result = archive.archive(self.store, dict(scene='joint-demo', ticks=[1, 2]))

        # The default keeps the stop-supply causal chain, chosen from the real figures.
        self.assertEqual(result['policy'], 'chain')
        self.assertEqual(result['backups'],
                         [dict(tick=2, kind='line_steps'), dict(tick=2, kind='water_legs')])
        self.assertIn('m=0', result['policy_note'])
        self.assertIn('H=-6', result['policy_note'])
        self.assertIn('b=2', result['policy_note'])
        self.assertIn('w=2', result['policy_note'])
        self.assertEqual(result['retention_priority'],
                         '停供拍的罐补因果链（同拍 line 的 m、H 与 tail 的 b、w 原件）')
        block_loss = '\n'.join(result['block_loss_evidence'])
        self.assertIn('停供交水确实由罐里的水补上', block_loss)
        self.assertIn('只能复算', block_loss)

        # The repeated details are actually removed from the live journals,
        # not merely copied into an archive side table.
        self.assertEqual(self.store.rows('line_steps', 'joint-demo'), [])
        self.assertEqual(self.store.rows('water_legs', 'joint-demo'), [])
        backups = self.store.db.execute(
            'SELECT tick, kind FROM archive_backups ORDER BY batch_id, tick, kind').fetchall()
        self.assertEqual([tuple(row) for row in backups],
                         [(2, 'line_steps'), (2, 'water_legs')])
        for tick in (1, 2):
            trimmed = json.loads(self.store.at_tick('receipts', 'joint-demo', tick)['result'])
            self.assertNotIn('line', trimmed)
            self.assertNotIn('tail', trimmed)
            self.assertIn('valves', trimmed)
            self.assertIn('balances', trimmed)

        # Event keys, canonical requests, valves and conservation accounts remain.
        self.assertEqual([row['tick'] for row in self.store.rows('events', 'joint-demo')], [1, 2])
        self.assertEqual(len(self.store.rows('gas_legs', 'joint-demo')), 2)
        self.assertEqual(len(self.store.rows('balances', 'joint-demo')), 2)
        self.assertEqual(self.store.scene('joint-demo')['version'], 2)

        # show, original-key resend and full audit read the pre-archive receipts via the ledger.
        self.assertEqual(service.show(self.store, 'joint-demo')['last_receipt'], second)
        resent = self.step(1, U=1, D=1)
        self.assertEqual(resent, first)
        report = audit.run(self.store, 'joint-demo')
        self.assertTrue(report['ok'])
        self.assertFalse(report['degraded'])
        self.assertEqual(report['missing_blocks'], [])
        self.assertEqual(report['evidence'], [])
        self.assertEqual(audit.run(self.store, 'joint-demo', 1)['ok'], True)

        # The single surviving block holds one copy of every line/tail detail and receipt.
        payload = json.loads(self.store.db.execute(
            'SELECT payload FROM archive_blocks').fetchone()[0])
        self.assertEqual(sorted(payload['details']['1']), ['line_steps', 'water_legs'])
        self.assertEqual(payload['receipts']['1'], first)
        self.assertEqual(payload['receipts']['2'], second)

        # The same-key different-text conflict is still enforced.
        self.error('EVENT_CONFLICT', service.advance, self.store, 'step',
                   dict(scene='joint-demo', event='e1', tick=1,
                        expected_version=0, U=2, D=1))

    def test_any_difference_returns_the_whole_batch(self):
        first, second = self.play_two_ticks()
        original = self.store.at_tick('line_steps', 'joint-demo', 2)['detail']
        tampered = json.loads(original) | dict(m=5)
        self.store.db.execute('UPDATE line_steps SET detail=? WHERE scene=? AND tick=?',
                              (dumps(tampered), 'joint-demo', 2))
        details = self.error('ARCHIVE_VERIFY_DIFFERENCE',
                             archive.archive, self.store,
                             dict(scene='joint-demo', ticks=[1, 2]))
        self.assertEqual(details, dict(scene='joint-demo', tick=2,
                                       object='line_steps', field='detail.m'))

        # Everything is returned: no archive objects, every original still in place.
        table_count = self.store.db.execute(
            "SELECT COUNT(*) FROM sqlite_master WHERE type='table' AND name LIKE 'archive_%'").fetchone()[0]
        self.assertEqual(table_count, 0)
        self.assertEqual(self.store.at_tick('line_steps', 'joint-demo', 2)['detail'],
                         dumps(tampered))
        self.assertIsNotNone(self.store.at_tick('line_steps', 'joint-demo', 1))
        self.assertIsNotNone(self.store.at_tick('water_legs', 'joint-demo', 1))
        self.assertEqual(self.store.rows('receipts', 'joint-demo')[0]['result'], dumps(first))

        # Repair the ledger, archive successfully, then fail a later non-overlapping batch.
        self.store.db.execute('UPDATE line_steps SET detail=? WHERE scene=? AND tick=?',
                              (original, 'joint-demo', 2))
        first_batch = archive.archive(self.store, dict(scene='joint-demo', ticks=[1, 2]))
        self.assertEqual(first_batch['batch_id'], 1)
        self.step(3, U=1, D=1)
        fourth = self.step(4, U=0, D=1)
        tail_original = self.store.at_tick('water_legs', 'joint-demo', 4)['detail']
        self.store.db.execute('UPDATE water_legs SET detail=? WHERE scene=? AND tick=?',
                              (dumps(json.loads(tail_original) | dict(w=5)),
                               'joint-demo', 4))
        self.error('ARCHIVE_VERIFY_DIFFERENCE',
                   archive.archive, self.store,
                   dict(scene='joint-demo', ticks=[3, 4]))
        # The first archive survives and the second batch's originals are not collected.
        self.assertEqual(self.store.db.execute(
            'SELECT COUNT(*) FROM archive_batches').fetchone()[0], 1)
        self.assertEqual(self.store.db.execute(
            'SELECT COUNT(*) FROM archive_backups').fetchone()[0], 2)
        self.assertIsNotNone(self.store.at_tick('line_steps', 'joint-demo', 3))
        self.assertIsNotNone(self.store.at_tick('water_legs', 'joint-demo', 4))
        self.assertTrue(audit.run(self.store, 'joint-demo', 2)['ok'])

        # Overlapping and out-of-range batches are rejected.
        self.store.db.execute('UPDATE water_legs SET detail=? WHERE scene=? AND tick=?',
                              (tail_original, 'joint-demo', 4))
        self.error('ARCHIVE_RANGE_INVALID',
                   archive.archive, self.store,
                   dict(scene='joint-demo', ticks=[2, 3]))
        for bad_ticks in ([1], [1, 2, 3, 4, 5, 6, 7, 8, 9], [1, 3]):
            self.error('INPUT_INVALID',
                       archive.archive, self.store,
                       dict(scene='joint-demo', ticks=bad_ticks))
        self.error('ARCHIVE_RANGE_INVALID',
                   archive.archive, self.store,
                   dict(scene='joint-demo', ticks=[5, 6]))

    def test_block_loss_evidence_scope_for_both_policies(self):
        first, second = self.play_two_ticks()

        # Default chain retention: the outage tick's causal chain stays original.
        archive.archive(self.store, dict(scene='joint-demo', ticks=[1, 2]))
        self.remove_block()
        report = audit.run(self.store, 'joint-demo')
        self.assertFalse(report['ok'])
        self.assertTrue(report['degraded'])
        self.assertEqual(report['missing_blocks'], [1])
        evidence = {entry['tick']: entry for entry in report['evidence']}
        self.assertEqual(sorted(evidence), [1, 2])
        tick_two = evidence[2]
        self.assertEqual(tick_two['line_steps']['evidence'], 'original')
        self.assertEqual(tick_two['line_steps']['detail']['m'], 0)
        self.assertEqual(tick_two['line_steps']['detail']['H'], -6)
        self.assertEqual(tick_two['water_legs']['evidence'], 'original')
        self.assertEqual(tick_two['water_legs']['detail']['b'], 2)
        self.assertEqual(tick_two['water_legs']['detail']['w'], 2)
        # The first tick's delivery can only be recomputed; it is never sold as original.
        tick_one = evidence[1]
        self.assertEqual(tick_one['water_legs']['evidence'], 'recomputed')
        self.assertEqual(tick_one['water_legs']['detail']['w'], 0)
        self.assertEqual(tick_one['line_steps']['evidence'], 'recomputed')
        self.assertEqual(tick_one['receipts']['evidence'], 'recomputed')
        self.assertEqual(tick_one['receipts']['receipt'], first)
        self.assertEqual(tick_two['receipts']['receipt'], second)
        # Event keys, gas legs and balances were never collected and remain original.
        self.assertEqual(tick_one['events'], 'original')
        self.assertEqual(tick_one['gas_legs'], 'original')
        self.assertEqual(tick_one['balances'], 'original')

        # Degraded interpretation is read-only: the block is not rebuilt.
        self.assertEqual(self.store.db.execute(
            'SELECT COUNT(*) FROM archive_blocks').fetchone()[0], 0)
        self.error('ARCHIVE_BLOCK_MISSING',
                   archive.stored_receipt, self.store, 'joint-demo', 1)

        # A difference in a surviving original is reported with tick and journal kind.
        self.store.db.execute(
            "UPDATE archive_backups SET detail=? WHERE tick=2 AND kind='line_steps'",
            (dumps(tick_two['line_steps']['detail'] | dict(m=4)),))
        mismatch = self.error('AUDIT_DIFFERENCE', audit.run, self.store, 'joint-demo')
        self.assertEqual(mismatch['tick'], 2)
        self.assertEqual(mismatch['object'], 'line_steps')
        self.assertEqual(mismatch['field'], 'detail.m')

    def test_channel_retention_covers_every_delivery(self):
        first, second = self.play_two_ticks()
        result = archive.archive(self.store,
                                 dict(scene='joint-demo', ticks=[1, 2], policy='channel'))
        self.assertEqual(result['policy'], 'channel')
        self.assertEqual(result['backups'],
                         [dict(tick=1, kind='water_legs'), dict(tick=2, kind='water_legs')])
        self.assertIn('逐拍核对整段实交量', '\n'.join(result['block_loss_evidence']))
        # With the block healthy both retention styles restore every full receipt.
        self.assertEqual(service.show(self.store, 'joint-demo')['last_receipt'], second)
        self.assertTrue(audit.run(self.store, 'joint-demo')['ok'])

        self.remove_block()
        report = audit.run(self.store, 'joint-demo')
        self.assertFalse(report['ok'])
        evidence = {entry['tick']: entry for entry in report['evidence']}
        deliveries = [evidence[tick]['water_legs']['detail']['w'] for tick in (1, 2)]
        self.assertEqual(deliveries, [0, 2])
        for tick in (1, 2):
            self.assertEqual(evidence[tick]['water_legs']['evidence'], 'original')
            self.assertEqual(evidence[tick]['line_steps']['evidence'], 'recomputed')

    def test_continuation_then_historical_resend_and_full_replay(self):
        first, second = self.play_two_ticks()
        archive.archive(self.store, dict(scene='joint-demo', ticks=[1, 2]))

        # Reopen the library and run the next tick normally.
        with Store(self.path) as reopened:
            third = service.advance(
                reopened, 'step',
                dict(scene='joint-demo', event='e3', tick=3, expected_version=2, U=1, D=1))
            snapshot = service.show(reopened, 'joint-demo')
            self.assertEqual(snapshot['version'], 3)
            self.assertEqual(snapshot['next_tick'], 4)
            self.assertEqual(snapshot['last_receipt'], third)

            # Resending an archived event returns the byte-identical original receipt,
            # while the version, pending tick and devices stay at the new tick.
            resent = service.advance(
                reopened, 'step',
                dict(scene='joint-demo', event='e2', tick=2, expected_version=1, U=0, D=2))
            self.assertEqual(resent, second)
            again = service.show(reopened, 'joint-demo')
            self.assertEqual(again['version'], 3)
            self.assertEqual(again['next_tick'], 4)
            self.assertEqual(again['devices'], snapshot['devices'])
            self.assertEqual(service.advance(
                reopened, 'step',
                dict(scene='joint-demo', event='e1', tick=1, expected_version=0, U=1, D=1)), first)

            # Historical prefix and full replay still cross the archive boundary.
            self.assertTrue(audit.run(reopened, 'joint-demo', 2)['ok'])
            full = audit.run(reopened, 'joint-demo')
            self.assertTrue(full['ok'])
            self.assertEqual(full['checked_ticks'], 3)
            self.assertFalse(full['degraded'])

    def test_archive_cli_and_independent_bench_untouched(self):
        self.play_two_ticks()
        request = self.path.with_name('archive.json')
        request.write_text(json.dumps(dict(scene='joint-demo', ticks=[1, 2])))
        code, output = self.cli('archive', '--input', str(request))
        self.assertEqual(code, 0)
        self.assertEqual(output['policy'], 'chain')
        self.assertEqual(output['ticks'], [1, 2])
        # An independent line bench keeps the original accounting rules.
        service.seed(self.store, dict(scene='line-bench', mode='line', limit=4,
                                      initial=dict(V=[0, 0, 0], G=0, Q=0)))
        receipt = service.advance(
            self.store, 'line',
            dict(scene='line-bench', event='x', tick=1, expected_version=0,
                 U=6, gas_in=0, gas_out=0))
        self.error('MODE_MISMATCH',
                   archive.archive, self.store,
                   dict(scene='line-bench', ticks=[1, 2]))
        self.assertIsNotNone(self.store.at_tick('line_steps', 'line-bench', 1))
        self.assertTrue(audit.run(self.store, 'line-bench')['ok'])
        self.assertIn('line', receipt)


if __name__ == '__main__':
    unittest.main()
