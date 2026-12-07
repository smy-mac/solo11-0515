"""Local end-to-end tests for the shift handover batch check and grout-age sign-off.

Every scenario goes through the public entries:
  * writes via ``commands.execute`` (the same dispatcher as the CLI) and
    ``bridge.__main__.main`` for the command-line entry;
  * ordinary duct maturity via ``query.query`` / ``release.gates``;
  * the batch check and sign-off re-review via ``handover.check`` / the CLI.

The canonical S1/S2/S3 trade-off, the A/B/B+C/C packing trap, the two-injection
maturity boundary, shared-batch qualification caching and the replacement /
re-submission continuation are all exercised with repeatable assertions.
"""
import json
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bridge import batches, commands, handover, query, release, seed, storage


RULE = {'id': 'recipe', 'version': 'v1', 'ratio': ['1/2', '1/2'],
        'flow': [3, 5], 'expansion': [0, 1], 'life': 5, 'maturity': 2}


def duct_def(did, *, length=1, area=1000, void_limit=0, vent_min=1, vent_id='v'):
    return {'id': did, 'version': 'v1', 'tendon': None,
            'segments': [{'id': did + '-seg', 'length': length, 'area': area}],
            'work': ['w1'], 'pressure': [1, 3], 'void_limit': void_limit,
            'vents': [{'id': vent_id, 'minimum': vent_min, 'flow': [3, 5], 'gap': 1}]}


def stage_def(sid, ducts):
    """Minimal valid support stage (two matrices) whose grout ducts are ``ducts``."""
    return {'id': sid, 'version': 'v1',
            'initial': ['A', 'B'], 'target': ['A'], 'order': ['B'],
            'capacities': {'A': 65, 'B': 65}, 'tolerance': 1,
            'weights': {'beam': 10}, 'temporary': [], 'ducts': ducts,
            'matrices': [
                {'id': f'M-{sid}-AB', 'version': 'v1',
                 'rows': {'A': {'beam': '1/2'}, 'B': {'beam': '1/2'}}},
                {'id': f'M-{sid}-A', 'version': 'v1',
                 'rows': {'A': {'beam': 1}}},
            ]}


def make_sender(db):
    """Return a command sender with one monotonic (minute, seq) timeline."""
    seq = {'n': 0}

    def send(command, request, minute, **payload):
        seq['n'] += 1
        return commands.execute(db, command,
                                dict(request=request, minute=minute, seq=seq['n'], **payload))

    return send


def setup_batch(send, bid, *, minute=0, alt=False, exp_value=1):
    result = send('grout mix', f'mix-{bid}', minute, batch=bid, rule='recipe',
                  water=2, powder=4, receipt=f'rmix-{bid}')
    assert result['category'] == 'ok', result
    result = send('grout specimen', f'flow-{bid}', minute, batch=bid, kind='flow',
                  specimen=f'{bid}-flow', value=4)
    assert result['category'] == 'ok', result
    result = send('grout specimen', f'exp-{bid}', minute, batch=bid, kind='expansion',
                  specimen=f'{bid}-exp', value=exp_value)
    assert result['category'] == 'ok', result
    if alt:
        result = send('grout specimen', f'exp-alt-{bid}', minute, batch=bid,
                      kind='expansion', specimen=f'{bid}-exp-alt', value='1/2')
        assert result['category'] == 'ok', result


def inject_duct(send, did, bid, *, minute=2, interval=(1, 2), input=2, out=1, vent='v'):
    result = send('grout inject', f'inj-{did}', minute, duct=did, work='w1', batch=bid,
                  interval=[interval[0], interval[1]], input=input, pressure=2,
                  outlets={vent: {'volume': out, 'flow': 4}}, receipt=f'pump-{did}')
    assert result['category'] == 'ok', f'inject {did}: {result}'


def finish_duct(send, did, *, minute=3):
    result = send('grout finish', f'fin-{did}', minute, duct=did)
    assert result['category'] == 'ok', f'finish {did}: {result}'


def build_canonical(db, *, alt=True):
    """S1->B2, S2->B1, S3->B1: the shared-report handover example."""
    storage.init(db)
    data = {'scenario': 'training', 'batch_rules': [RULE],
            'ducts': [duct_def('D1'), duct_def('D2'), duct_def('D3')],
            'stages': [stage_def('S1', ['D1']), stage_def('S2', ['D2']),
                       stage_def('S3', ['D3'])]}
    seed.seed(db, data)
    send = make_sender(db)
    setup_batch(send, 'B1', alt=alt)
    setup_batch(send, 'B2')
    # All injections share minute 2, all finishes minute 3 so the event timeline
    # stays strictly ordered.
    for did, bid in [('D2', 'B1'), ('D3', 'B1'), ('D1', 'B2')]:
        inject_duct(send, did, bid)
    for did in ('D2', 'D3', 'D1'):
        finish_duct(send, did)
    return send


class HandoverTests(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory(prefix='bridge-handover-test-')
        self.addCleanup(self.work.cleanup)
        self.db = Path(self.work.name) / 'ledger.sqlite'
        storage.init(self.db)

    # -- the worked S1/S2/S3 trade-off plus the full sign-off lifecycle ------
    def test_canonical_tradeoff_two_sheets_replacement_and_continuation(self):
        send = build_canonical(self.db, alt=True)

        plan = handover.check(self.db, ['S1', 'S2', 'S3'], 1, urgent='S1', at=20)
        self.assertEqual(plan['category'], 'ok')
        self.assertEqual([r['verdict'] for r in plan['stage_reviews']],
                         ['ready', 'ready', 'ready'])
        self.assertEqual({r['stage']: r['required_batches'] for r in plan['stage_reviews']},
                         {'S1': ['B2'], 'S2': ['B1'], 'S3': ['B1']})

        # Without an urgent constraint the shared B1 original packs two sets.
        self.assertEqual(plan['maximum_sets'], 2)
        self.assertEqual([s['id'] for s in plan['recommended']['specimens']], ['B1-exp'])
        self.assertEqual(plan['recommended']['batches'], ['B1'])
        self.assertEqual(plan['recommended']['originals'], 1)
        self.assertEqual(plan['recommended']['stages'], ['S2', 'S3'])
        self.assertEqual(plan['recommended']['coverage']['S2'], ['B1-exp'])
        self.assertEqual(plan['recommended']['coverage']['S3'], ['B1-exp'])

        # Including the urgent S1 forces the independent B2 original: one set.
        self.assertTrue(plan['urgent_feasible'])
        self.assertEqual(plan['urgent_maximum_sets'], 1)
        self.assertEqual([s['id'] for s in plan['urgent_plan']['specimens']], ['B2-exp'])
        self.assertEqual(plan['urgent_plan']['stages'], ['S1'])
        comparison = plan['comparison']
        self.assertEqual(comparison['stages_in_default_only'], ['S2', 'S3'])
        self.assertEqual(comparison['stages_in_urgent_only'], ['S1'])
        self.assertEqual({c['stage'] for c in comparison['changed_stages']},
                         {'S1', 'S2', 'S3'})
        self.assertIn('默认', plan['policy'])
        self.assertIn('急交', plan['policy'])

        # The ordinary per-stage query still rules mature on its own path.
        for duct in ('D1', 'D2', 'D3'):
            self.assertEqual(query.query(self.db, 'grout', duct, 20)['duct']['maturity'],
                             'mature')

        # Two actual submission sheets through the normal command entry.
        shared = send('handover submit', 'sheet-b1-shared', 20,
                      stages=['S2', 'S3'], specimens=['B1-exp'], receipt='receipt-B1-shared')
        self.assertEqual(shared['category'], 'ok', shared)
        self.assertEqual([s['stage'] for s in shared['signoffs']], ['S2', 'S3'])
        independent = send('handover submit', 'sheet-b2-s1', 20,
                           stages=['S1'], specimens=['B2-exp'], receipt='receipt-B2-S1')
        self.assertEqual(independent['category'], 'ok', independent)

        # A grout-age sign-off does not bypass the independent close gates:
        # the stage still lacks the witnessed support release.
        close = send('support close', 'close-s1-attempt', 20, stage='S1')
        self.assertEqual(close['category'], 'refused')
        self.assertEqual(close['reason'], 'stage_target_not_present')

        # Current re-review sees both sheets as valid at the latest cutoff.
        current = handover.check(self.db, ['S1', 'S2', 'S3'], 1, urgent='S1')
        states = {r['stage']: r['signoff']['state'] for r in current['stage_reviews']}
        self.assertEqual(states, {'S1': 'valid', 'S2': 'valid', 'S3': 'valid'})
        self.assertEqual({s['id'] for s in current['sheets']},
                         {'sheet-b1-shared', 'sheet-b2-s1'})

        # A signed physical receipt can be re-sent with a new request key and
        # returns the original adjudication.
        replay = send('handover submit', 'sheet-b1-replay', 20,
                      stages=['S2', 'S3'], specimens=['B1-exp'], receipt='receipt-B1-shared')
        self.assertEqual(replay['category'], 'ok', replay)
        self.assertEqual(replay['sheet']['id'], 'sheet-b1-shared')
        self.assertEqual(replay['evidence'], 'sheet-b1-shared')

        # Reopen the database (a fresh connection) and confirm the sheets persist.
        with closing(storage.connect(self.db)) as conn:
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM grout_signoff').fetchone()[0], 2)

        # Through the normal sampling entry, replace the shared B1 original with
        # an unqualified expansion specimen (the replacement chain excludes B1-exp).
        replaced = send('grout specimen', 'replace-b1-bad', 30, batch='B1',
                        specimen='B1-exp-bad', kind='expansion', value=5,
                        replaces='B1-exp', sample=30)
        self.assertEqual(replaced['category'], 'ok', replaced)

        after = handover.check(self.db, ['S1', 'S2', 'S3'], 1, urgent='S1', at=30)
        states = {r['stage']: r['signoff'] for r in after['stage_reviews']}
        # The independent B2 sign-off remains valid.
        self.assertEqual(states['S1']['state'], 'valid')
        self.assertEqual(states['S1']['sheet'], 'sheet-b2-s1')
        # Both stages on the shared B1 sheet are now pending re-review, and the
        # original sheet is still on record with its receipt.
        self.assertEqual(states['S2']['state'], 'needs_review')
        self.assertEqual(states['S3']['state'], 'needs_review')
        self.assertIn('referenced_original_no_longer_qualified', states['S2']['reasons'])
        old_sheet = next(s for s in after['sheets'] if s['id'] == 'sheet-b1-shared')
        self.assertEqual(old_sheet['state'], 'needs_review')
        self.assertEqual(old_sheet['receipt'], 'receipt-B1-shared')
        self.assertIn('specimen_replaced', old_sheet['specimen_checks'][0]['reasons'])

        # B1 still has the other, never-replaced qualified report, so the
        # ordinary duct query remains mature ...
        self.assertEqual(query.query(self.db, 'grout', 'D2', 30)['duct']['maturity'], 'mature')
        self.assertEqual(query.query(self.db, 'grout', 'D3', 30)['duct']['maturity'], 'mature')
        # ... but the handover check must not treat that un-reviewed original as
        # already checked: the fresh plan names B1-exp-alt while S2/S3 stay stale.
        self.assertEqual([s['id'] for s in after['recommended']['specimens']], ['B1-exp-alt'])
        self.assertEqual(states['S2']['state'], 'needs_review')

        # Continuation: physically review the alternative B1 report and sign a
        # new shared sheet; only then does the current handover result recover.
        renewed = send('handover submit', 'sheet-b1-alt', 31,
                       stages=['S2', 'S3'], specimens=['B1-exp-alt'],
                       receipt='receipt-B1-alt')
        self.assertEqual(renewed['category'], 'ok', renewed)
        again = handover.check(self.db, ['S1', 'S2', 'S3'], 1, urgent='S1', at=31)
        states = {r['stage']: r['signoff'] for r in again['stage_reviews']}
        self.assertEqual(states['S1']['state'], 'valid')
        self.assertEqual(states['S2']['state'], 'valid')
        self.assertEqual(states['S3']['state'], 'valid')
        self.assertEqual(states['S2']['sheet'], 'sheet-b1-alt')
        self.assertEqual(states['S3']['sheet'], 'sheet-b1-alt')
        old_sheet = next(s for s in again['sheets'] if s['id'] == 'sheet-b1-shared')
        self.assertEqual(old_sheet['state'], 'needs_review')
        alt_sheet = next(s for s in again['sheets'] if s['id'] == 'sheet-b1-alt')
        self.assertEqual(alt_sheet['state'], 'valid')

        # After recovery, re-sending the invalidated original is still refused.
        stale_submit = send('handover submit', 'try-old-b1', 32,
                            stages=['S2', 'S3'], specimens=['B1-exp'],
                            receipt='receipt-try-old')
        self.assertEqual(stale_submit['category'], 'refused')
        self.assertEqual(stale_submit['reason'], 'referenced_specimen_not_qualified')

    # -- same-minute ordering must converge on the same re-review result ------
    def test_same_minute_sign_before_replacement_matches_cross_minute(self):
        send_same = build_canonical(self.db, alt=False)
        signed = send_same('handover submit', 'same-min-sheet', 10,
                           stages=['S2', 'S3'], specimens=['B1-exp'],
                           receipt='same-min-receipt')
        self.assertEqual(signed['category'], 'ok', signed)
        replaced = send_same('grout specimen', 'same-min-bad', 10, batch='B1',
                             specimen='B1-bad', kind='expansion', value=9,
                             replaces='B1-exp', sample=10)
        self.assertEqual(replaced['category'], 'ok', replaced)
        same = handover.check(self.db, ['S2', 'S3'], 1, at=10)

        other = Path(self.work.name) / 'other.sqlite'
        send_cross = build_canonical(other, alt=False)
        self.assertEqual(send_cross('handover submit', 'cross-sheet', 9,
                                    stages=['S2', 'S3'], specimens=['B1-exp'],
                                    receipt='cross-receipt')['category'], 'ok')
        self.assertEqual(send_cross('grout specimen', 'cross-bad', 10, batch='B1',
                                   specimen='B1-bad', kind='expansion', value=9,
                                   replaces='B1-exp', sample=10)['category'], 'ok')
        cross = handover.check(other, ['S2', 'S3'], 1, at=10)

        for label, result in (('same-minute', same), ('cross-minute', cross)):
            states = {r['stage']: r['signoff']['state'] for r in result['stage_reviews']}
            self.assertEqual(states, {'S2': 'needs_review', 'S3': 'needs_review'}, label)
            verdicts = {r['stage']: r['verdict'] for r in result['stage_reviews']}
            self.assertEqual(verdicts, {'S2': 'missing_original', 'S3': 'missing_original'},
                             label)
        sheet_same = next(s for s in same['sheets'] if s['id'] == 'same-min-sheet')
        sheet_cross = next(s for s in cross['sheets'] if s['id'] == 'cross-sheet')
        self.assertEqual(sheet_same['state'], 'needs_review')
        self.assertEqual(sheet_cross['state'], 'needs_review')
        self.assertEqual(sorted(sheet_same['reasons']), sorted(sheet_cross['reasons']))
        self.assertEqual(sheet_same['receipt'], 'same-min-receipt')

    # -- the A / B / B+C / C quota-two combined-packing example ---------------
    def test_combined_packing_selects_shared_batches(self):
        data = {'scenario': 'training', 'batch_rules': [RULE],
                'ducts': [duct_def('DA'), duct_def('DB'), duct_def('DBC1'),
                          duct_def('DBC2'), duct_def('DC')],
                'stages': [stage_def('SA', ['DA']), stage_def('SB', ['DB']),
                           stage_def('SBC', ['DBC1', 'DBC2']), stage_def('SC', ['DC'])]}
        seed.seed(self.db, data)
        send = make_sender(self.db)
        for batch in ('A', 'B', 'C'):
            setup_batch(send, batch)
        plan = [('DA', 'A'), ('DB', 'B'), ('DBC1', 'B'), ('DBC2', 'C'), ('DC', 'C')]
        for did, batch in plan:
            inject_duct(send, did, batch)
        for did, _ in plan:
            finish_duct(send, did)

        result = handover.check(self.db, ['SA', 'SB', 'SBC', 'SC'], 2, at=20)
        self.assertEqual(result['maximum_sets'], 3)
        self.assertEqual([s['id'] for s in result['recommended']['specimens']],
                         ['B-exp', 'C-exp'])
        self.assertEqual(result['recommended']['batches'], ['B', 'C'])
        self.assertEqual(result['recommended']['stages'], ['SB', 'SBC', 'SC'])
        self.assertEqual(result['recommended']['coverage']['SBC'], ['B-exp', 'C-exp'])
        # The greedy "take the first A-only set" trap is avoided regardless of
        # input ordering.
        reversed_result = handover.check(self.db, ['SC', 'SBC', 'SB', 'SA'], 2, at=20)
        self.assertEqual(sorted(reversed_result['recommended']['stages']),
                         ['SB', 'SBC', 'SC'])
        self.assertEqual([s['id'] for s in reversed_result['recommended']['specimens']],
                         ['B-exp', 'C-exp'])
        one = handover.check(self.db, ['SA', 'SB', 'SBC', 'SC'], 1, at=20)
        self.assertEqual(one['maximum_sets'], 1)
        self.assertEqual(len(one['alternatives']), 1)

    # -- missing original vs. cannot fit this shift ---------------------------
    def test_missing_original_distinct_from_shift_capacity(self):
        data = {'scenario': 'training', 'batch_rules': [RULE],
                'ducts': [duct_def('DX'), duct_def('DY'), duct_def('DZ')],
                'stages': [stage_def('SX', ['DX']), stage_def('SY', ['DY']),
                           stage_def('SZ', ['DZ'])]}
        seed.seed(self.db, data)
        send = make_sender(self.db)
        setup_batch(send, 'X')
        setup_batch(send, 'Y')
        # Z is mixed and has flow evidence but no expansion original at all.
        self.assertEqual(send('grout mix', 'mix-Z', 0, batch='Z', rule='recipe',
                              water=2, powder=4, receipt='rmix-Z')['category'], 'ok')
        self.assertEqual(send('grout specimen', 'flow-Z', 0, batch='Z', kind='flow',
                               specimen='Z-flow', value=4)['category'], 'ok')
        for did, batch in [('DX', 'X'), ('DY', 'Y'), ('DZ', 'Z')]:
            inject_duct(send, did, batch)
        for did in ('DX', 'DY', 'DZ'):
            finish_duct(send, did)

        result = handover.check(self.db, ['SX', 'SY', 'SZ'], 1, urgent='SZ', at=20)
        reviews = {r['stage']: r for r in result['stage_reviews']}
        self.assertEqual(reviews['SX']['verdict'], 'ready')
        self.assertEqual(reviews['SY']['verdict'], 'ready')
        self.assertEqual(reviews['SZ']['verdict'], 'missing_original')
        self.assertEqual(reviews['SZ']['missing_batches'], ['Z'])
        self.assertEqual(reviews['SY']['blockers'], [])  # capacity, not immaturity
        self.assertEqual(result['maximum_sets'], 1)
        self.assertEqual(result['recommended']['stages'], ['SX'])
        self.assertEqual(result['summary']['ready_but_not_selected'], ['SY'])
        self.assertEqual(result['summary']['missing_original'], ['SZ'])
        self.assertFalse(result['urgent_feasible'])
        self.assertEqual(result['urgent_maximum_sets'], 0)
        self.assertEqual(result['urgent_detail']['reason'], 'missing_original')

        wider = handover.check(self.db, ['SX', 'SY', 'SZ'], 2, at=20)
        self.assertEqual(wider['maximum_sets'], 2)
        self.assertEqual(wider['recommended']['stages'], ['SX', 'SY'])
        self.assertEqual(wider['summary']['missing_original'], ['SZ'])

    # -- two injections of one batch: the later share's maturity boundary ----
    def test_maturity_boundary_for_two_shares_of_same_batch(self):
        rule4 = dict(RULE, maturity=4)
        wide_duct = {'id': 'DB', 'version': 'v1', 'tendon': None,
                     'segments': [{'id': 'DB-seg', 'length': 10, 'area': 1000}],
                     'work': ['w1'], 'pressure': [1, 3], 'void_limit': 1,
                     'vents': [{'id': 'v', 'minimum': 2, 'flow': [3, 5], 'gap': 1}]}
        data = {'scenario': 'training', 'batch_rules': [rule4], 'ducts': [wide_duct],
                'stages': [stage_def('ST', ['DB'])]}
        seed.seed(self.db, data)
        send = make_sender(self.db)
        setup_batch(send, 'B')
        first = send('grout inject', 'inj-DB-1', 2, duct='DB', work='w1', batch='B',
                     interval=[1, 2], input=8, pressure=2,
                     outlets={'v': {'volume': 1, 'flow': 4}}, receipt='pump-DB-1')
        self.assertEqual(first['category'], 'ok', first)
        second = send('grout inject', 'inj-DB-2', 4, duct='DB', work='w1', batch='B',
                      interval=[2, 4], input=5, pressure=2,
                      outlets={'v': {'volume': 2, 'flow': 4}}, receipt='pump-DB-2')
        self.assertEqual(second['category'], 'ok', second)
        finished = send('grout finish', 'fin-DB', 4, duct='DB')
        self.assertEqual(finished['category'], 'ok', finished)

        before = handover.check(self.db, ['ST'], 1, at=7)  # late share matures at 8
        review = before['stage_reviews'][0]
        self.assertEqual(review['verdict'], 'shares_too_young')
        self.assertEqual(review['latest_mature_at'], 8)
        self.assertEqual(sorted(s['mature_at'] for s in review['shares']), [6, 8])
        late = next(s for s in review['shares'] if s['source'] == 'inj-DB-2')
        self.assertFalse(late['arrived'])
        self.assertEqual(before['maximum_sets'], 0)
        self.assertEqual(before['recommended']['stages'], [])
        # The existing per-stage query and release gate carry the same boundary.
        self.assertEqual(query.query(self.db, 'grout', 'DB', 7)['duct']['maturity'],
                         'pending_maturity')
        with closing(storage.connect(self.db)) as conn:
            ledger = storage.Ledger(conn, at=7)
            gates = release.gates(ledger, ledger.need('construction_stage', 'ST'), 7)
            self.assertFalse(gates['duct:DB']['ok'])

        at_age = handover.check(self.db, ['ST'], 1, at=8)  # maturity minute is inclusive
        review = at_age['stage_reviews'][0]
        self.assertEqual(review['verdict'], 'ready')
        self.assertTrue(all(s['arrived'] for s in review['shares']))
        self.assertEqual(at_age['maximum_sets'], 1)
        self.assertEqual([s['id'] for s in at_age['recommended']['specimens']], ['B-exp'])
        self.assertEqual(query.query(self.db, 'grout', 'DB', 8)['duct']['maturity'], 'mature')
        with closing(storage.connect(self.db)) as conn:
            ledger = storage.Ledger(conn, at=8)
            gates = release.gates(ledger, ledger.need('construction_stage', 'ST'), 8)
            self.assertTrue(gates['duct:DB']['ok'])

    # -- one batch qualification filter per check, regardless of duct count ---
    def test_shared_batch_qualification_filtered_once(self):
        build_canonical(self.db, alt=True)
        with patch('bridge.batches.qualified', wraps=batches.qualified) as mocked:
            handover.check(self.db, ['S2', 'S3'], 1, at=20)
            b1_calls = [call for call in mocked.call_args_list if call.args[1]['id'] == 'B1']
            self.assertEqual(len(b1_calls), 1)
            self.assertEqual(mocked.call_count, 1)  # only B1 is required by S2/S3
            mocked.reset_mock()
            handover.check(self.db, ['S1', 'S2', 'S3'], 1, at=20)
            per_batch = {}
            for call in mocked.call_args_list:
                per_batch[call.args[1]['id']] = per_batch.get(call.args[1]['id'], 0) + 1
            self.assertEqual(per_batch, {'B1': 1, 'B2': 1})
        # The report itself records the single evaluation per batch.
        report = handover.check(self.db, ['S2', 'S3'], 1, at=20)
        self.assertEqual(report['stage_reviews'][0]['batch_evidence']['B1']
                         ['qualification_runs'], 1)

    # -- the CLI entry path (check file + submit file + re-check) ------------
    def test_cli_handover_check_and_submit(self):
        from bridge.__main__ import main
        build_canonical(self.db, alt=True)
        plan_file = Path(self.work.name) / 'plan.json'
        plan_file.write_text(json.dumps(
            {'stages': ['S2', 'S3'], 'limit': 1, 'urgent': None, 'at': 20}),
            encoding='utf-8')

        output = StringIO()
        argv = ['bridge', '--db', str(self.db), 'handover', 'check', '--file', str(plan_file)]
        with patch('sys.argv', argv), redirect_stdout(output):
            self.assertEqual(main(), 0, output.getvalue())
        plan = json.loads(output.getvalue())
        self.assertEqual(plan['category'], 'ok')
        self.assertEqual(plan['recommended']['specimens'][0]['id'], 'B1-exp')

        sheet_file = Path(self.work.name) / 'sheet.json'
        sheet_file.write_text(json.dumps({
            'request': 'cli-sheet', 'minute': 20, 'seq': 100,
            'stages': plan['recommended']['stages'],
            'specimens': [s['id'] for s in plan['recommended']['specimens']],
            'receipt': 'cli-receipt-B1'}), encoding='utf-8')
        output = StringIO()
        argv = ['bridge', '--db', str(self.db), 'handover', 'submit', '--file', str(sheet_file)]
        with patch('sys.argv', argv), redirect_stdout(output):
            self.assertEqual(main(), 0, output.getvalue())
        submitted = json.loads(output.getvalue())
        self.assertEqual(submitted['category'], 'ok', output.getvalue())
        self.assertEqual(submitted['sheet']['id'], 'cli-sheet')

        output = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db), 'handover', 'check',
                                '--file', str(plan_file)]), redirect_stdout(output):
            self.assertEqual(main(), 0, output.getvalue())
        recheck = json.loads(output.getvalue())
        states = {r['stage']: r['signoff']['state'] for r in recheck['stage_reviews']}
        self.assertEqual(states, {'S2': 'valid', 'S3': 'valid'})

    def test_cli_alias_entry(self):
        from bridge.__main__ import main
        build_canonical(self.db)
        plan_file = Path(self.work.name) / 'alias-plan.json'
        plan_file.write_text(json.dumps(
            {'stages': ['S1', 'S2', 'S3'], 'limit': 1, 'urgent': 'S1', 'at': 20}),
            encoding='utf-8')
        output = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db), 'handover', 'plan',
                                '--file', str(plan_file)]), redirect_stdout(output):
            self.assertEqual(main(), 0, output.getvalue())
        result = json.loads(output.getvalue())
        self.assertEqual(result['category'], 'ok')
        self.assertEqual(result['maximum_sets'], 2)
        self.assertEqual(result['urgent_maximum_sets'], 1)

    def test_dispatcher_check_entry_requires_payload(self):
        build_canonical(self.db)
        result = commands.execute(self.db, 'handover check',
                                   {'request': 'cli-api-check', 'minute': 20, 'seq': 99,
                                    'stages': ['S1', 'S2', 'S3'], 'limit': 1,
                                    'urgent': 'S1'})
        self.assertEqual(result['category'], 'ok', result)
        self.assertEqual(result['maximum_sets'], 2)
        # The alias command name reaches the same handler.
        alias = commands.execute(self.db, 'handover plan',
                                  {'request': 'cli-api-alias', 'minute': 20, 'seq': 100,
                                   'stages': ['S2', 'S3'], 'limit': 1})
        self.assertEqual(alias['category'], 'ok', alias)
        self.assertEqual(alias['maximum_sets'], 2)
        # A malformed plan is a conflict through the same dispatcher.
        bad = commands.execute(self.db, 'handover check',
                               {'request': 'bad-check', 'minute': 21, 'seq': 101,
                                'stages': ['S1'], 'limit': -1})
        self.assertEqual(bad['category'], 'conflict')


if __name__ == '__main__':
    unittest.main()
