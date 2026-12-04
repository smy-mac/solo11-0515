"""Offline regression for named reusable support units (周转支承).

Drives the public command dispatcher / CLI only; SQLite is never rewritten to
skip witnessed steps.  The acceptance ledger is built from
``fixtures/support-turnover-seed.json``: S1 (beam 60 N, C matrix sends the
temporary load to C) and S2 (beam 90 N; C demand 60 N), with units X
(rated 65 N, at the dispatch point) and Y (rated 45 N, on the far rack),
initially bound to S2/C and S1/C generation 1.
"""
import concurrent.futures
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bridge import commands, demo, query, seed, storage


SEED = 'support-turnover-seed.json'


class TurnoverTestCase(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='bridge-turnover-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.db = self.root / 'turnover.sqlite'
        storage.init(self.db)
        seed.seed(self.db, demo.read(demo.FIXTURES / SEED))
        self._seq = 0

    # -- public entry helpers -------------------------------------------------
    def next_seq(self):
        self._seq += 1
        return self._seq

    def payload(self, request, **fields):
        return dict(request=request, minute=0, seq=self.next_seq(), **fields)

    def execute_cmd(self, command, payload):
        return commands.execute(self.db, command, payload)

    def call(self, command, request, **fields):
        return self.execute_cmd(command, self.payload(request, **fields))

    def unit(self, unit_id):
        return query.query(self.db, 'support-unit', unit_id)['unit']

    def support_view(self, stage='S1'):
        return query.query(self.db, 'support', stage)

    def remove_c_cleanly(self, stage, beam, abc, ab, tag):
        """Normal load -> observation -> plan -> witnessed release of C."""
        loaded = self.call('support load', f'load-{tag}', stage=stage, column='beam',
                           action='add', value=beam, receipt=f'weigh-{tag}')
        self.assertEqual(loaded['category'], 'ok', loaded)
        observed = self.call('support observe', f'obs-{tag}', stage=stage, reactions=abc)
        self.assertEqual(observed['category'], 'ok', observed)
        planned = self.call('support transfer plan', f'plan-{tag}', stage=stage, support='C')
        self.assertEqual(planned['category'], 'ok', planned)
        released = self.call('support transfer confirm', f'confirm-{tag}', stage=stage,
                             support='C', generation=1, plan=f'plan-{tag}', reactions=ab,
                             witness=f'witness-{tag}', receipt=f'release-{tag}')
        self.assertEqual(released['category'], 'ok', released)
        self.assertEqual(released['status'], 'released', released)
        self.assertEqual(released['unit'], {'S1': 'Y', 'S2': 'X'}[stage])
        return released

    def stock_states(self):
        return {u['id']: u['state'] for u in self.support_view('S1')['support_units']}

    # -- seed binding ----------------------------------------------------------
    def test_seed_binds_initial_units_to_matching_generations(self):
        y = self.unit('Y')
        x = self.unit('X')
        self.assertEqual(y['rated'], '45')
        self.assertEqual(y['location'], 'rack-R2')
        self.assertEqual(y['pickup_order'], 2)
        self.assertEqual(y['state'], 'installed')
        self.assertEqual(y['binding'], {'stage': 'S1', 'support': 'C', 'generation': 1})
        self.assertEqual(x['rated'], '65')
        self.assertEqual(x['location'], 'dispatch-point')
        self.assertEqual(x['pickup_order'], 1)
        self.assertEqual(x['binding'], {'stage': 'S2', 'support': 'C', 'generation': 1})
        self.assertEqual(self.support_view('S1')['present'], {'A': 1, 'B': 1, 'C': 1})
        self.assertEqual(self.support_view('S2')['present'], {'A': 1, 'B': 1, 'C': 1})
        # The ordinary units dictionary is still the query units table.
        view = self.support_view('S1')
        self.assertEqual(view['units']['force'], 'N')

    # -- the headline acceptance path -----------------------------------------
    def test_combo_order_global_matching_y_to_s1_x_to_s2_and_overload(self):
        self.remove_c_cleanly('S1', 60, {'A': 20, 'B': 20, 'C': 20},
                              {'A': 30, 'B': 30}, 's1-y')
        self.remove_c_cleanly('S2', 90, {'A': 15, 'B': 15, 'C': 60},
                              {'A': 45, 'B': 45}, 's2-x')
        self.assertEqual(self.stock_states(), {'X': 'available', 'Y': 'available'})

        # S1 is listed first; the global match must still force Y->S1, X->S2.
        combo = self.payload('combo-issue', items=[
            {'stage': 'S1', 'support': 'C'},
            {'stage': 'S2', 'support': 'C'},
        ])
        first = self.execute_cmd('support dispatch', combo)
        self.assertEqual(first['category'], 'ok', first)
        self.assertEqual(first['policy'], 'near')
        assigned = {(i['stage'], i['support']): i for i in first['items']}
        self.assertEqual(set(assigned), {('S1', 'C'), ('S2', 'C')})
        self.assertEqual(assigned[('S1', 'C')]['unit'], 'Y')
        self.assertEqual(assigned[('S1', 'C')]['expected_generation'], 2)
        self.assertEqual(assigned[('S1', 'C')]['demand'], '20')
        self.assertEqual(assigned[('S1', 'C')]['rated'], '45')
        self.assertEqual(assigned[('S1', 'C')]['position_capacity'], '65')
        self.assertEqual(assigned[('S1', 'C')]['matrix'], 'M1-ABC')
        self.assertEqual(assigned[('S2', 'C')]['unit'], 'X')
        self.assertEqual(assigned[('S2', 'C')]['expected_generation'], 2)
        self.assertEqual(assigned[('S2', 'C')]['demand'], '60')
        self.assertEqual(assigned[('S2', 'C')]['matrix'], 'M2-ABC')
        self.assertEqual(self.stock_states(), {'X': 'issued', 'Y': 'issued'})

        # Same request key + canonical payload replays the original decision.
        replay = self.execute_cmd('support dispatch', dict(combo))
        self.assertEqual(replay, first)

        # Reinstall Y at S1: the record, the physical id and the expected
        # generation are all checked before the vacancy becomes in service.
        install = self.payload('install-Y', stage='S1', support='C', generation=1,
                              dispatch='combo-issue', unit='Y',
                              receipt='install-Y-receipt', witness='install witness')
        installed = self.execute_cmd('support reinstall', install)
        self.assertEqual(installed['category'], 'ok', installed)
        self.assertEqual(installed['generation'], 2)
        self.assertEqual(installed['unit'], 'Y')
        self.assertEqual(self.support_view('S1')['present'],
                         {'A': 1, 'B': 1, 'C': 2})
        self.assertEqual(self.unit('Y')['state'], 'installed')
        self.assertEqual(self.unit('Y')['binding']['generation'], 2)
        combo_row = next(d for d in self.support_view('S1')['dispatches']
                         if d['id'] == 'combo-issue')
        y_item = next(i for i in combo_row['items'] if i['stage'] == 'S1')
        self.assertEqual(y_item['status'], 'installed')
        self.assertEqual(y_item['installed_generation'], 2)

        # Three-point observation matches the matrix and the Y rating (45 N).
        ok_obs = self.call('support observe', 'obs-20', stage='S1',
                           reactions={'A': 20, 'B': 20, 'C': 20})
        self.assertEqual(ok_obs['status'], 'ok', ok_obs)
        self.assertEqual(ok_obs['reasons'], [])

        # Add 30 N temporary load; in M1-ABC the whole increment lands on C.
        self.call('support load', 'temp-add-30', stage='S1', column='temporary',
                  action='add', value=30, receipt='temp-30-receipt')
        over = self.call('support observe', 'obs-50', stage='S1',
                         reactions={'A': 20, 'B': 20, 'C': 50})
        self.assertEqual(over['category'], 'ok')  # observation itself is recorded
        self.assertEqual(over['status'], 'outside', over)
        self.assertIn('over_unit_capacity:C', over['reasons'])
        self.assertIn('observation_over_unit_capacity:C', over['reasons'])
        self.assertNotIn('over_capacity:C', over['reasons'])
        self.assertNotIn('observation_over_capacity:C', over['reasons'])
        limit = over['limits']['C']
        self.assertEqual(limit['limit'], '45')
        self.assertEqual(limit['source'], 'unit')
        self.assertEqual(limit['unit'], 'Y')
        self.assertEqual(limit['position_capacity'], '65')

        # The pre-release plan cannot be approved while the in-service limit is
        # exceeded, even though the position capacity (65 N) is not breached.
        plan = self.call('support transfer plan', 'plan-overload', stage='S1', support='C')
        self.assertEqual(plan['category'], 'refused')
        self.assertEqual(plan['reason'], 'current_reactions_unverified')
        self.assertIn('over_unit_capacity:C', plan['current']['reasons'])
        self.assertEqual(plan['current']['limits']['C']['limit'], '45')

        # A witnessed C removal without a valid pre-approval still records the
        # real removal and pauses the stage; the removed unit returns to stock.
        removed = self.call('support transfer confirm', 'release-Y-overload', stage='S1',
                            support='C', generation=2, reactions={'A': 30, 'B': 60},
                            witness='witness confirms C removed',
                            receipt='release-Y-over-receipt')
        self.assertEqual(removed['category'], 'ok', removed)
        self.assertEqual(removed['status'], 'released_with_anomaly')
        self.assertIn('release_without_plan', removed['reasons'])
        self.assertEqual(removed['unit'], 'Y')
        self.assertEqual(self.support_view('S1')['stage']['state'], 'paused')
        # Only this freshly removed physical unit is back in the pool; X is
        # still consumed by the open combo order for S2.
        self.assertEqual(self.stock_states(), {'X': 'issued', 'Y': 'available'})

        # Replaying the OLD install receipt (new request key) returns the
        # original installation result and must not occupy Y again.
        old_replay = self.execute_cmd('support reinstall',
                              {**install, 'request': 'replay-install-Y', 'seq': 999})
        self.assertEqual(old_replay, installed)
        self.assertEqual(self.unit('Y')['state'], 'available')

        # The old generation's issuance cannot install into the new cycle.
        stale = self.call('support reinstall', 'stale-install', stage='S1', support='C',
                          generation=2, dispatch='combo-issue', unit='Y',
                          receipt='stale-install-receipt', witness='witness')
        self.assertEqual(stale['category'], 'refused')
        self.assertEqual(stale['reason'], 'dispatch_generation_mismatch', stale)
        self.assertEqual(self.unit('Y')['state'], 'available')

        # Saved dispatch and witnessed release remain queryable along the unit.
        chain = query.query(self.db, 'support-unit', 'Y')
        self.assertEqual([d['id'] for d in chain['dispatches']], ['combo-issue'])
        self.assertEqual([r['id'] for r in chain['releases']],
                         ['confirm-s1-y', 'release-Y-overload'])
        self.assertTrue(all(r.get('unit') == 'Y' for r in chain['releases']))
        history = query.query(self.db, 'history')['events']
        dispatch_event = next(e for e in history if e['payload']['request'] == 'combo-issue')
        self.assertEqual(dispatch_event['result']['category'], 'ok')
        self.assertEqual({i['unit'] for i in dispatch_event['result']['items']}, {'X', 'Y'})
        release_event = next(e for e in history
                             if e['payload']['request'] == 'release-Y-overload')
        self.assertEqual(release_event['result']['unit'], 'Y')
        self.assertEqual(release_event['result']['status'], 'released_with_anomaly')

    # -- default policy consequence ------------------------------------------
    def test_default_near_policy_gives_x_to_s1_and_later_s2_waits(self):
        self.remove_c_cleanly('S1', 60, {'A': 20, 'B': 20, 'C': 20},
                              {'A': 30, 'B': 30}, 's1-y')
        self.remove_c_cleanly('S2', 90, {'A': 15, 'B': 15, 'C': 60},
                              {'A': 45, 'B': 45}, 's2-x')

        only_s1 = self.call('support dispatch', 'order-s1-only',
                            items=[{'stage': 'S1', 'support': 'C'}])
        self.assertEqual(only_s1['category'], 'ok', only_s1)
        # Default is nearest pickup point: X at the dispatch point.
        self.assertEqual(only_s1['items'][0]['unit'], 'X')
        self.assertEqual(only_s1['items'][0]['demand'], '20')

        # S2 arrives later (not part of the earlier order): only X can carry
        # 60 N and X is already issued to S1, so the single-line order is
        # rejected as a whole and nothing is occupied.
        later_s2 = self.call('support dispatch', 'order-s2-later',
                             items=[{'stage': 'S2', 'support': 'C'}])
        self.assertEqual(later_s2['category'], 'refused')
        self.assertEqual(later_s2['reason'], 'no_qualified_unit')
        shortage = later_s2['items'][0]
        self.assertEqual(shortage['position'], 'S2/C')
        self.assertEqual(shortage['qualified_units'], [])
        self.assertEqual(shortage['stock_units'], ['Y'])
        self.assertNotIn('order-s2-later',
                         [d['id'] for d in self.support_view('S2')['dispatches']])
        self.assertEqual(self.stock_states(), {'X': 'issued', 'Y': 'available'})

        # After X is actually installed at S1 and then witnessed removed, it
        # returns to stock and the waiting S2 application can be issued.
        installed = self.call('support reinstall', 'install-X-S1', stage='S1', support='C',
                              generation=1, dispatch='order-s1-only', unit='X',
                              receipt='install-X-receipt', witness='install witness')
        self.assertEqual(installed['category'], 'ok', installed)
        removed = self.call('support transfer confirm', 'remove-X-S1', stage='S1',
                            support='C', generation=2, reactions={'A': 30, 'B': 30},
                            witness='witness', receipt='remove-X-receipt')
        self.assertEqual(removed['status'], 'released_with_anomaly')
        self.assertEqual(removed['unit'], 'X')
        self.assertEqual(self.stock_states(), {'X': 'available', 'Y': 'available'})

        retry_s2 = self.call('support dispatch', 'order-s2-when-ready',
                             items=[{'stage': 'S2', 'support': 'C'}])
        self.assertEqual(retry_s2['category'], 'ok', retry_s2)
        self.assertEqual(retry_s2['items'][0]['unit'], 'X')
        self.assertEqual(retry_s2['items'][0]['demand'], '60')

    def test_fit_policy_preserves_high_capacity_unit(self):
        self.remove_c_cleanly('S1', 60, {'A': 20, 'B': 20, 'C': 20},
                              {'A': 30, 'B': 30}, 's1-y')
        self.remove_c_cleanly('S2', 90, {'A': 15, 'B': 15, 'C': 60},
                              {'A': 45, 'B': 45}, 's2-x')
        s1 = self.execute_cmd('support dispatch',
                      self.payload('fit-s1', policy='fit',
                                   items=[{'stage': 'S1', 'support': 'C'}]))
        self.assertEqual(s1['category'], 'ok', s1)
        self.assertEqual(s1['items'][0]['unit'], 'Y')  # tightest adequate rating
        s2 = self.call('support dispatch', 'fit-s2',
                       items=[{'stage': 'S2', 'support': 'C'}])
        self.assertEqual(s2['category'], 'ok', s2)
        self.assertEqual(s2['items'][0]['unit'], 'X')  # high-capacity X preserved

    # -- input completeness and explicit enablement ---------------------------
    def test_dispatch_refused_when_required_load_missing(self):
        # Witnessed removals without any beam load keep the real removal facts
        # but leave the matrix input incomplete.
        for tag, stage, gen in (('y', 'S1', 1), ('x', 'S2', 1)):
            conf = self.call('support transfer confirm', f'dump-{tag}', stage=stage,
                             support='C', generation=gen, reactions={},
                             witness='witness', receipt=f'dump-{tag}-receipt')
            self.assertEqual(conf['category'], 'ok', conf)
            self.assertEqual(conf['unit'], {'S1': 'Y', 'S2': 'X'}[stage])
        self.assertEqual(self.stock_states(), {'X': 'available', 'Y': 'available'})

        missing = self.call('support dispatch', 'combo-no-loads', items=[
            {'stage': 'S1', 'support': 'C'}, {'stage': 'S2', 'support': 'C'}])
        self.assertEqual(missing['category'], 'refused')
        self.assertEqual(missing['reason'], 'dispatch_matrix_unavailable')
        self.assertEqual(self.stock_states(), {'X': 'available', 'Y': 'available'})
        self.assertEqual([d['id'] for d in self.support_view('S1')['dispatches']], [])

        # Supplying the current beam loads makes the same order issuable.
        self.call('support load', 'beam-s1', stage='S1', column='beam', action='add',
                  value=60, receipt='beam-s1-r')
        self.call('support load', 'beam-s2', stage='S2', column='beam', action='add',
                  value=90, receipt='beam-s2-r')
        issued = self.call('support dispatch', 'combo-with-loads', items=[
            {'stage': 'S1', 'support': 'C'}, {'stage': 'S2', 'support': 'C'}])
        self.assertEqual(issued['category'], 'ok', issued)
        self.assertEqual({(i['stage'], i['unit']) for i in issued['items']},
                         {('S1', 'Y'), ('S2', 'X')})

    def test_dispatch_refused_when_matrix_for_reinstall_set_missing(self):
        data = demo.read(demo.FIXTURES / SEED)
        data['stages'].append({
            'id': 'S3', 'version': 'v1',
            'initial': ['A', 'B', 'C'], 'target': ['A'], 'order': ['C', 'B'],
            'capacities': {'A': 65, 'B': 65, 'C': 65},
            'turnover': ['C'], 'tolerance': 1,
            'weights': {'beam': 60}, 'temporary': ['temporary'], 'tendons': {}, 'ducts': [],
            'matrices': [
                {'id': 'M3-AB', 'version': 'v1',
                 'rows': {'A': {'beam': '1/2', 'temporary': 0},
                          'B': {'beam': '1/2', 'temporary': 1}}},
                {'id': 'M3-A', 'version': 'v1',
                 'rows': {'A': {'beam': 1, 'temporary': 1}}},
            ],
        })
        data['units'].append({'id': 'Z', 'rated': 100, 'location': 'rack-Z',
                              'pickup_order': 3, 'initial': {'stage': 'S3', 'support': 'C'}})
        other = self.root / 'matrix-missing.sqlite'
        storage.init(other)
        seed.seed(other, data)
        db = self.db
        try:
            self.db = other  # helper calls below target the custom ledger
            conf = self.call('support transfer confirm', 'dump-z', stage='S3',
                             support='C', generation=1, reactions={},
                             witness='witness', receipt='dump-z-receipt')
            self.assertEqual(conf['unit'], 'Z')
            refused = self.call('support dispatch', 'dispatch-s3',
                                 items=[{'stage': 'S3', 'support': 'C'}])
            self.assertEqual(refused['category'], 'refused')
            self.assertEqual(refused['reason'], 'dispatch_matrix_unavailable')
            self.assertEqual(self.unit('Z')['state'], 'available')
        finally:
            self.db = db

    def test_same_stage_multiple_positions_share_bundled_matrix(self):
        # One stage with two explicitly managed positions B and C; a single
        # order reapplying both must price them on the combined {A,B,C} matrix.
        custom = {
            'scenario': 'training',
            'stages': [{
                'id': 'T1', 'version': 'v1',
                'initial': ['A', 'B', 'C'], 'target': ['A'], 'order': ['C', 'B'],
                'capacities': {'A': 200, 'B': 200, 'C': 200},
                'turnover': ['B', 'C'], 'tolerance': 1,
                'weights': {'beam': 100}, 'temporary': ['temporary'],
                'tendons': {}, 'ducts': [],
                'matrices': [
                    {'id': 'M-ABC', 'version': 'v1', 'rows': {
                        'A': {'beam': '1/3', 'temporary': 0},
                        'B': {'beam': '1/3', 'temporary': 0},
                        'C': {'beam': '1/3', 'temporary': 1}}},
                    {'id': 'M-AB', 'version': 'v1', 'rows': {
                        'A': {'beam': '1/2', 'temporary': 0},
                        'B': {'beam': '1/2', 'temporary': 1}}},
                    {'id': 'M-A', 'version': 'v1',
                     'rows': {'A': {'beam': 1, 'temporary': 1}}},
                ],
            }],
            'units': [
                {'id': 'UB', 'rated': 60, 'location': 'near-rack', 'pickup_order': 1,
                 'initial': {'stage': 'T1', 'support': 'B'}},
                {'id': 'UC', 'rated': 40, 'location': 'far-rack', 'pickup_order': 2,
                 'initial': {'stage': 'T1', 'support': 'C'}},
            ],
        }
        db = self.root / 'same-stage.sqlite'
        storage.init(db)
        seed.seed(db, custom)
        seq = 0

        def emit(command, request, **fields):
            nonlocal seq
            seq += 1
            return commands.execute(db, command, dict(request=request, minute=0, seq=seq, **fields))

        emit('support load', 'beam', stage='T1', column='beam', action='add',
             value=100, receipt='beam-r')
        # Witnessed removals of C then B (order follows the stage release order).
        c_rel = emit('support transfer confirm', 'remove-C', stage='T1', support='C',
                     generation=1, reactions={'A': '50', 'B': '50'},
                     witness='w', receipt='rel-C')
        self.assertEqual(c_rel['unit'], 'UC')
        b_rel = emit('support transfer confirm', 'remove-B', stage='T1', support='B',
                     generation=1, reactions={'A': '100'}, witness='w', receipt='rel-B')
        self.assertEqual(b_rel['unit'], 'UB')
        # Order lists B first; bundling still selects M-ABC for both lines.
        issued = emit('support dispatch', 'bundle-order', items=[
            {'stage': 'T1', 'support': 'B'}, {'stage': 'T1', 'support': 'C'}])
        self.assertEqual(issued['category'], 'ok', issued)
        items = {(i['support']): i for i in issued['items']}
        self.assertEqual(set(items), {'B', 'C'})
        self.assertEqual(items['B']['matrix'], 'M-ABC')
        self.assertEqual(items['C']['matrix'], 'M-ABC')
        self.assertEqual(items['B']['demand'], '100/3')
        self.assertEqual(items['C']['demand'], '100/3')
        self.assertEqual(items['B']['unit'], 'UB')
        self.assertEqual(items['C']['unit'], 'UC')
        self.assertEqual(items['B']['expected_generation'], 2)
        self.assertEqual(items['C']['expected_generation'], 2)

    def test_turnover_rules_only_apply_to_explicitly_enabled_positions(self):
        ordinary = self.root / 'ordinary.sqlite'
        storage.init(ordinary)
        seed.seed(ordinary, demo.read(demo.FIXTURES / 'support-seed.json'))
        result = commands.execute(ordinary, 'support dispatch', dict(
            request='ordinary-dispatch', minute=0, seq=1,
            items=[{'stage': 'S1', 'support': 'C'}]))
        self.assertEqual(result['category'], 'refused')
        self.assertEqual(result['reason'], 'turnover_not_enabled')

    def test_dispatch_rejects_occupied_position_and_installed_unit_swap(self):
        # Fresh seeded ledger: both managed C positions are still occupied.
        occupied = self.call('support dispatch', 'dispatch-occupied',
                             items=[{'stage': 'S1', 'support': 'C'}])
        self.assertEqual(occupied['category'], 'refused')
        self.assertEqual(occupied['reason'], 'position_not_vacant')
        self.assertEqual(self.stock_states(), {'X': 'installed', 'Y': 'installed'})

        self.remove_c_cleanly('S1', 60, {'A': 20, 'B': 20, 'C': 20},
                              {'A': 30, 'B': 30}, 's1-y')
        self.remove_c_cleanly('S2', 90, {'A': 15, 'B': 15, 'C': 60},
                              {'A': 45, 'B': 45}, 's2-x')
        combo = self.call('support dispatch', 'combo-swap', items=[
            {'stage': 'S1', 'support': 'C'}, {'stage': 'S2', 'support': 'C'}])
        self.assertEqual(combo['category'], 'ok', combo)

        # Reporting a different physical unit at reinstall must not swap the
        # frozen assignment and must not change any ledger state.
        swap = self.call('support reinstall', 'install-wrong-unit', stage='S1', support='C',
                         generation=1, dispatch='combo-swap', unit='X',
                         receipt='wrong-unit-receipt', witness='witness')
        self.assertEqual(swap['category'], 'refused')
        self.assertEqual(swap['reason'], 'installed_unit_mismatch', swap)
        # The failed verification changed nothing: C remains an absent gen-1 vacancy.
        self.assertEqual(self.support_view('S1')['present'], {'A': 1, 'B': 1})
        self.assertEqual(self.unit('Y')['state'], 'issued')
        self.assertEqual(self.unit('X')['state'], 'issued')

        # The issued unit Y is still the one that can be installed.
        installed = self.call('support reinstall', 'install-y-ok', stage='S1', support='C',
                              generation=1, dispatch='combo-swap', unit='Y',
                              receipt='right-unit-receipt', witness='witness')
        self.assertEqual(installed['category'], 'ok', installed)
        self.assertEqual(installed['unit'], 'Y')
        self.assertEqual(self.support_view('S1')['present'], {'A': 1, 'B': 1, 'C': 2})

    # -- concurrency ----------------------------------------------------------
    def test_concurrent_dispatches_occupy_unit_once(self):
        self.remove_c_cleanly('S1', 60, {'A': 20, 'B': 20, 'C': 20},
                              {'A': 30, 'B': 30}, 's1-y')
        self.remove_c_cleanly('S2', 90, {'A': 15, 'B': 15, 'C': 60},
                              {'A': 45, 'B': 45}, 's2-x')

        def submit(n):
            return commands.execute(self.db, 'support dispatch', dict(
                request=f'contend-{n}', minute=30, seq=n,
                items=[{'stage': 'S2', 'support': 'C'}]))

        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            outcomes = list(pool.map(submit, (1, 2)))
        oks = [o for o in outcomes if o['category'] == 'ok']
        self.assertEqual(len(oks), 1, outcomes)
        self.assertEqual(oks[0]['items'][0]['unit'], 'X')
        chain = query.query(self.db, 'support-unit', 'X')
        self.assertEqual(chain['unit']['state'], 'issued')
        self.assertEqual([d['id'] for d in chain['dispatches']], [oks[0]['evidence']])

        # A later sequential submission for the same scarce unit is refused.
        again = commands.execute(self.db, 'support dispatch', dict(
            request='contend-sequential', minute=31, seq=1,
            items=[{'stage': 'S2', 'support': 'C'}]))
        self.assertEqual(again['category'], 'refused')
        self.assertEqual(again['reason'], 'no_qualified_unit')
        self.assertEqual(len(query.query(self.db, 'support-unit', 'X')['dispatches']), 1)

    # -- real CLI entry -------------------------------------------------------
    def test_cli_dispatch_and_unit_status(self):
        from bridge.__main__ import main
        self.remove_c_cleanly('S1', 60, {'A': 20, 'B': 20, 'C': 20},
                              {'A': 30, 'B': 30}, 's1-y')
        self.remove_c_cleanly('S2', 90, {'A': 15, 'B': 15, 'C': 60},
                              {'A': 45, 'B': 45}, 's2-x')

        def cli(*argv):
            output = StringIO()
            with patch('sys.argv', ['bridge', '--db', str(self.db), *argv]), redirect_stdout(output):
                code = main()
            return code, json.loads(output.getvalue())

        order_file = self.root / 'cli-combo.json'
        order_file.write_text(json.dumps({
            'request': 'cli-combo', 'minute': 0, 'seq': 100,
            'items': [{'stage': 'S1', 'support': 'C'}, {'stage': 'S2', 'support': 'C'}],
        }), encoding='utf-8')
        code, result = cli('support', 'dispatch', '--file', str(order_file))
        self.assertEqual(code, 0, result)
        self.assertEqual(result['category'], 'ok')
        assigned = {(i['stage'], i['unit']) for i in result['items']}
        self.assertEqual(assigned, {('S1', 'Y'), ('S2', 'X')})

        code, view = cli('support', 'unit-status', '--id', 'Y')
        self.assertEqual(code, 0, view)
        self.assertEqual(view['category'], 'ok')
        self.assertEqual(view['unit']['id'], 'Y')
        self.assertEqual([d['id'] for d in view['dispatches']], ['cli-combo'])

        code, status = cli('support', 'status', '--id', 'S1')
        self.assertEqual(code, 0, status)
        self.assertEqual(status['units']['force'], 'N')  # units dictionary intact
        self.assertEqual({u['id'] for u in status['support_units']}, {'X', 'Y'})

        # Stock is fully consumed by the CLI order: another CLI dispatch exits 3.
        second_file = self.root / 'cli-second.json'
        second_file.write_text(json.dumps({
            'request': 'cli-second', 'minute': 0, 'seq': 101,
            'items': [{'stage': 'S1', 'support': 'C'}],
        }), encoding='utf-8')
        code, refused = cli('support', 'dispatch', '--file', str(second_file))
        self.assertEqual(code, 3)
        self.assertEqual(refused['reason'], 'no_qualified_unit')

    # -- committed demo recipe is itself an offline acceptance trace -----------
    def test_support_turnover_demo_recipe(self):
        result = demo.run('support-turnover')
        self.assertEqual(result['category'], 'ok', result)
        branch = result['branches']['main']
        trace = {entry['request']: entry['result'] for entry in branch['trace']}
        combo = trace['t9']
        self.assertEqual(combo['category'], 'ok')
        self.assertEqual({(i['stage'], i['unit']) for i in combo['items']},
                         {('S1', 'Y'), ('S2', 'X')})
        overload = trace['t13']
        self.assertIn('over_unit_capacity:C', overload['reasons'])
        plan_refused = trace['t14']
        self.assertEqual(plan_refused['category'], 'refused')
        self.assertEqual(plan_refused['reason'], 'current_reactions_unverified')
        released = trace['t15']
        self.assertEqual(released['status'], 'released_with_anomaly')
        self.assertEqual(released['unit'], 'Y')


if __name__ == '__main__':
    unittest.main()
