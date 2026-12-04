"""Acceptance tests for grouped round-by-round tensioning release permits.

Covers the small worked ledger from the task brief: A/B beam reactions 30 N
each, capacities 50 N, X adds T to A / subtracts from B and Y is opposite,
a zero-reaction C present initially with an A/B-only matrix after C removal,
handover A==B, per-tendon gates 15..20 N, final force windows 16..20 N and
slip stiffness 2 N/mm.
"""
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bridge import commands, demo, grouping, query, reactions, seed, storage
from bridge.storage import Ledger, connect, q

FIXTURES = demo.FIXTURES


class GroupTensionLedger(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='bridge-group-test-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.db = self.root / 'ledger.sqlite'
        storage.init(self.db)

    # -- helpers -----------------------------------------------------------

    def seed_fixture(self, name='group-tension-seed'):
        seed.seed(self.db, demo.read(FIXTURES / (name + '.json')))

    def seed_data(self, data):
        seed.seed(self.db, data)

    def sender(self):
        state = {'seq': 0}

        def send(request, command, **payload):
            state['seq'] += 1
            return commands.execute(self.db, command,
                                    dict(request=request, minute=0, seq=state['seq'], **payload))
        return send

    def group_view(self, gid='G1'):
        return query.query(self.db, 'group', gid)

    def support_calc(self, stage='S1'):
        with connect(self.db) as db:
            ledger = Ledger(db)
            stage_doc = ledger.need('construction_stage', stage)
            return reactions.calculate(ledger, stage_doc, reactions.present(ledger, stage_doc))

    def load_beam(self, send):
        return send('load-beam', 'support load', stage='S1', column='beam', action='add',
                    value=60, receipt='w-beam')

    def run_x_round(self, send, *, slips=None, target=20, tag='X'):
        """Issue the X permit and complete steps/assess/lock for X."""
        slips = slips if slips is not None else {'L': 2, 'R': 0}
        permit = send('perm-' + tag, 'tendon permit', group='G1')
        self.assertEqual(permit['category'], 'ok', permit)
        pid = permit['id']
        step_l = send('step-' + tag + '-L', 'tendon step', tendon=tag, level=1, side='L',
                       jack='jack-' + tag + 'L', pressure=target, permit=pid)
        step_r = send('step-' + tag + '-R', 'tendon step', tendon=tag, level=1, side='R',
                       jack='jack-' + tag + 'R', pressure=target, permit=pid)
        assess = send('assess-' + tag, 'tendon assess', tendon=tag,
                      elongation={'L': target, 'R': target})
        lock = send('lock-' + tag, 'tendon lock', tendon=tag, receipt='lock-' + tag + '-r',
                    witness=tag + ' witness', slip=slips)
        return {'permit': permit, 'step_l': step_l, 'step_r': step_r,
                'assess': assess, 'lock': lock, 'permit_id': pid}

    def run_y_round(self, send, *, slips=None, target=16, permit_req='perm-Y',
                    lock_req='lock-Y', assess_req='assess-Y', step_prefix='Y', method='auto'):
        permit_payload = dict(group='G1', tendon='Y')
        if method != 'auto':
            permit_payload['method'] = method
        permit = send(permit_req, 'tendon permit', **permit_payload)
        self.assertEqual(permit['category'], 'ok', permit)
        pid = permit['id']
        step_l = send(step_prefix + '-L', 'tendon step', tendon='Y', level=1, side='L',
                       jack='jack-YL', pressure=target, permit=pid)
        step_r = send(step_prefix + '-R', 'tendon step', tendon='Y', level=1, side='R',
                       jack='jack-YR', pressure=target, permit=pid)
        assess = send(assess_req, 'tendon assess', tendon='Y',
                      elongation={'L': target, 'R': target})
        lock = send(lock_req, 'tendon lock', tendon='Y', receipt=lock_req + '-r',
                    witness='Y witness', slip=slips if slips is not None else {'L': 0, 'R': 0})
        return {'permit': permit, 'step_l': step_l, 'step_r': step_r,
                'assess': assess, 'lock': lock, 'permit_id': pid}

    # -- first-round release decision -------------------------------------

    def test_first_permit_branch_coverage_and_bypass_blocked(self):
        self.seed_fixture()
        send = self.sender()
        self.assertEqual(self.load_beam(send)['category'], 'ok')

        permit = send('perm-X', 'tendon permit', group='G1')
        self.assertEqual(permit['category'], 'ok', permit)
        self.assertEqual((permit['tendon'], permit['method'], permit['status']),
                         ('X', 'm-X-20', 'issued'))
        self.assertEqual(permit['basis']['present_supports'], {'A': 1, 'B': 1, 'C': 1})
        self.assertEqual(permit['basis']['matrix']['id'], 'M-ABC')
        self.assertEqual(permit['basis']['locked_evidence'], [])

        branches = {b['T']: b for b in permit['branches']}
        self.assertEqual(set(branches), {'20', '16'})
        b20 = branches['20']
        self.assertEqual((b20['slips'], b20['forces']),
                         ({'L': '0', 'R': '0'}, {'L': '20', 'R': '20'}))
        self.assertTrue(b20['feasible'])
        self.assertEqual(b20['continuation']['method'], 'm-Y-20')
        b16 = branches['16']
        self.assertEqual((b16['slips'], b16['forces']),
                         ({'L': '2', 'R': '0'}, {'L': '16', 'R': '20'}))
        self.assertTrue(b16['feasible'])
        self.assertEqual(b16['continuation']['method'], 'm-Y-16')
        # The preview reactions match the brief's post-first-lock numbers.
        self.assertEqual(b16['post_lock']['reactions_view'],
                         {'A': '46', 'B': '14', 'C': '0'})
        self.assertEqual(b20['post_lock']['reactions_view'],
                         {'A': '50', 'B': '10', 'C': '0'})

        # Same request key replays the original release decision exactly.
        replay = commands.execute(self.db, 'tendon permit',
                                  dict(request='perm-X', minute=permit['minute'],
                                       seq=permit['seq'], group='G1'))
        self.assertEqual(replay, permit)
        self.assertEqual(len(self.group_view()['permits']), 1)

        # Ordinary tension entry cannot bypass the release sheet.
        bypass = send('bypass-X', 'tendon step', tendon='X', level=1, side='L',
                      jack='jack-XL', pressure=20)
        self.assertEqual(bypass['category'], 'refused')
        self.assertEqual(bypass['reason'], 'tension_group_permit_required')
        self.assertFalse(bypass['accepted'])
        unknown = send('unknown-permit', 'tendon step', tendon='X', level=1, side='L',
                       jack='jack-XL', pressure=20, permit='ghost')
        self.assertEqual(unknown['reason'], 'unknown_tension_permit')
        tendon_view = query.query(self.db, 'tendon', 'X')
        self.assertTrue(tendon_view['tendon']['state'] == 'pending_loading')
        self.assertFalse(any(s['accepted'] for s in tendon_view['steps']))

    def test_coverage_gap_refuses_start_when_second_target_fixed_16(self):
        data = demo.read(FIXTURES / 'group-tension-seed.json')
        data['tension_groups'][0]['methods'] = [
            m for m in data['tension_groups'][0]['methods'] if m['id'] != 'm-Y-20']
        self.seed_data(data)
        send = self.sender()
        self.load_beam(send)
        result = send('perm-X-gap', 'tendon permit', group='G1', tendon='X',
                      method='m-X-20')
        self.assertEqual(result['category'], 'refused')
        self.assertEqual(result['reason'], 'permit_continuation_unavailable')
        by_t = {b['T']: b for b in result['branches']}
        self.assertFalse(by_t['20']['feasible'])   # X settles 20 but Y only has 16
        self.assertTrue(by_t['16']['feasible'])    # X settles 16 -> Y/16 closes
        self.assertEqual(self.group_view()['permits'], [])

    def test_only_16_fine_methods_with_mutual_gate_refuses_start(self):
        self.seed_fixture('group-refuse-seed')
        send = self.sender()
        self.load_beam(send)
        result = send('perm-G2', 'tendon permit', group='G2')
        self.assertEqual(result['category'], 'refused')
        self.assertEqual(result['reason'], 'no_executable_permit')
        explicit = send('perm-G2-X', 'tendon permit', group='G2', tendon='X',
                        method='m-X-fine16')
        self.assertEqual(explicit['reason'], 'method_prerequisites_unmet')
        bypass = send('bypass-G2-X', 'tendon step', tendon='X', level=1, side='L',
                      jack='jack-XL', pressure=16)
        self.assertEqual(bypass['reason'], 'tension_group_permit_required')
        self.assertEqual(self.group_view('G2')['permits'], [])

    # -- chosen X-first walkthrough, reopen, contingent continuation --------

    def test_x_first_walkthrough_reopen_and_y16_continuation(self):
        self.seed_fixture()
        send = self.sender()
        self.load_beam(send)
        self.assertEqual(send('bypass', 'tendon step', tendon='X', level=1, side='L',
                             jack='jack-XL', pressure=20)['reason'],
                         'tension_group_permit_required')

        perm = send('perm-X', 'tendon permit', group='G1')
        self.assertEqual(perm['category'], 'ok', perm)
        pid = perm['id']

        # A reported force that does not match the authorized method target is
        # refused as a loading step and never starts the permit.
        mismatch = send('step-X-mismatch', 'tendon step', tendon='X', level=1, side='L',
                        jack='jack-XL', pressure=16, permit=pid)
        self.assertEqual(mismatch['category'], 'refused')
        self.assertEqual(mismatch['reason'], 'method_target_mismatch')
        self.assertFalse(mismatch['accepted'])

        step_l = send('step-X-L', 'tendon step', tendon='X', level=1, side='L',
                      jack='jack-XL', pressure=20, permit=pid)
        self.assertEqual(step_l['category'], 'ok', step_l)
        self.assertEqual((step_l['force'], step_l['permit'], step_l['method']),
                         ('20', 'perm-X', 'm-X-20'))
        # Once loading has started, re-signing to swap methods is blocked until
        # a real unload advances the tendon round.
        resign = send('perm-X-resign', 'tendon permit', group='G1', tendon='X',
                      method='m-X-20')
        self.assertEqual(resign['category'], 'refused')
        self.assertEqual(resign['reason'], 'round_in_flight_permit_exists')

        step_r = send('step-X-R', 'tendon step', tendon='X', level=1, side='R',
                      jack='jack-XR', pressure=20, permit=pid)
        self.assertEqual(step_r['category'], 'ok', step_r)
        assess = send('assess-X', 'tendon assess', tendon='X',
                      elongation={'L': 20, 'R': 20})
        self.assertEqual(assess['category'], 'ok', assess)
        self.assertTrue(assess['elongation_ok'])
        lock = send('lock-X', 'tendon lock', tendon='X', receipt='lock-X-r',
                    witness='X witness', slip={'L': 2, 'R': 0})
        self.assertEqual(lock['category'], 'ok', lock)
        self.assertEqual((lock['T'], lock['forces']),
                         ('16', {'L': '16', 'R': '20'}))

        # Reopen the ledger from a fresh connection (and through the CLI view):
        # the lock receipt and the permit outcome are durably booked.
        reopened = query.query(self.db, 'tendon', 'X')
        self.assertEqual(reopened['tendon']['round'], 1)
        self.assertEqual(reopened['tendon']['state'], 'locked')
        self.assertEqual(reopened['tendon']['lock']['id'], 'lock-X')
        permit_doc = next(p for p in self.group_view()['permits'] if p['id'] == 'perm-X')
        self.assertEqual(permit_doc['status'], 'locked')
        self.assertEqual(permit_doc['actual_branch_index'], 1)
        self.assertEqual(permit_doc['lock_evidence']['T'], '16')
        # Post-lock preview convention: the not-yet-locked Y contributes zero.
        with connect(self.db) as db:
            ledger = Ledger(db)
            stage_doc = ledger.need('construction_stage', 'S1')
            group_doc = ledger.need('tension_group', 'G1')
            preview = grouping.step_evaluation(
                ledger, stage_doc, group_doc, reactions.present(ledger, stage_doc),
                {'X': q(16)}, ['Y'])
        self.assertEqual(preview['reactions_view'], {'A': '46', 'B': '14', 'C': '0'})

        self._cli_tendon_status_x()

        # With actual X=16, the Y-20 target no longer closes the handover and
        # must not be signed; Y/16 is the matching contingent method.
        wrong_y = send('perm-Y-20', 'tendon permit', group='G1', tendon='Y',
                        method='m-Y-20')
        self.assertEqual(wrong_y['category'], 'refused')
        self.assertEqual(wrong_y['reason'], 'permit_continuation_unavailable')
        self.assertEqual(wrong_y['branches'][0]['continuation']['handover'][0]['difference'], '8')

        yperm = send('perm-Y-16', 'tendon permit', group='G1', tendon='Y',
                      method='m-Y-16')
        self.assertEqual(yperm['category'], 'ok', yperm)
        self.assertEqual(yperm['method'], 'm-Y-16')
        self.assertEqual(yperm['branches'][0]['T'], '16')
        self.assertTrue(yperm['branches'][0]['feasible'])
        handover = yperm['branches'][0]['continuation']['handover'][0]
        self.assertEqual((handover['difference'], handover['ok']), ('0', True))

    def _cli_tendon_status_x(self):
        output = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db),
                                'tendon', 'status', '--id', 'X']), redirect_stdout(output):
            from bridge.__main__ import main
            self.assertEqual(main(), 0, output.getvalue())
        view = json.loads(output.getvalue())
        self.assertEqual(view['tendon']['lock']['T'], '16')
        self.assertEqual(view['units']['force'], 'N')

    def test_auto_method_follows_actual_t20_branch(self):
        self.seed_fixture()
        send = self.sender()
        self.load_beam(send)
        x = self.run_x_round(send, slips={'L': 0, 'R': 0}, target=20)
        self.assertEqual(x['lock']['T'], '20')
        # After X really settles at 20, auto selection must pick Y/20, not Y/16.
        y = self.run_y_round(send, slips={'L': 0, 'R': 0}, target=20,
                             permit_req='perm-Y-auto', lock_req='lock-Y20',
                             assess_req='assess-Y20', step_prefix='Y20', method='auto')
        self.assertEqual(y['permit']['method'], 'm-Y-20')
        self.assertEqual(y['lock']['T'], '20')
        obs = send('obs-30300', 'support observe', stage='S1',
                   reactions={'A': 30, 'B': 30, 'C': 0})
        self.assertEqual(obs['category'], 'ok', obs)
        plan = send('plan-C', 'support transfer plan', stage='S1', support='C')
        self.assertEqual(plan['category'], 'ok', plan)
        self.assertTrue(all(h['ok'] for h in plan['handover']))

    # -- final acceptance: actual Y=15 blocks C pre-check; Y=16 passes ----

    def test_actual_y15_keeps_both_locks_but_blocks_c_release_precheck(self):
        self.seed_fixture()
        send = self.sender()
        self.load_beam(send)
        x = self.run_x_round(send)  # X actually locks T=16 via L slip 2
        self.assertEqual(x['lock']['T'], '16')
        y = self.run_y_round(send, slips={'L': '1/2', 'R': 0}, target=16,
                             lock_req='lock-Y15', assess_req='assess-Y15',
                             step_prefix='Y15', permit_req='perm-Y15')
        # A qualified receipt outside the method's forecast branches is booked
        # at its measured value: 16 - (1/2)*2 = 15 on L, min with R=16.
        self.assertEqual(y['lock']['category'], 'ok', y['lock'])
        self.assertEqual(y['lock']['T'], '15')
        self.assertEqual(y['lock']['forces'], {'L': '15', 'R': '16'})
        y_permit = next(p for p in self.group_view()['permits'] if p['id'] == 'perm-Y15')
        self.assertEqual(y_permit['status'], 'locked')
        self.assertIsNone(y_permit['actual_branch_index'])
        self.assertEqual(y_permit['lock_evidence']['T'], '15')

        calc = self.support_calc()
        self.assertEqual({s: str(v) for s, v in calc['reactions'].items()},
                         {'A': '31', 'B': '29', 'C': '0'})
        self.assertEqual(calc['status'], 'ok')  # within capacities 50

        obs = send('obs-3129', 'support observe', stage='S1',
                   reactions={'A': 31, 'B': 29, 'C': 0})
        self.assertEqual(obs['category'], 'ok', obs)
        self.assertEqual(obs['status'], 'ok', obs)

        plan = send('plan-C-bad', 'support transfer plan', stage='S1', support='C')
        self.assertEqual(plan['category'], 'refused')
        self.assertEqual(plan['reason'], 'group_handover_unbalanced')
        finding = plan['handover'][0]
        self.assertEqual((finding['difference'], finding['max_difference'], finding['ok']),
                         ('2', '0', False))

        # The refused pre-check writes no plan; both lock receipts remain.
        support_view = query.query(self.db, 'support', 'S1')
        self.assertEqual(support_view['plans'], [])
        self.assertEqual(support_view['present'], {'A': 1, 'B': 1, 'C': 1})
        self.assertEqual(query.query(self.db, 'tendon', 'X')['tendon']['lock']['id'], 'lock-X')
        self.assertEqual(query.query(self.db, 'tendon', 'Y')['tendon']['lock']['id'], 'lock-Y15')
        self.assertEqual(len(query.query(self.db, 'tendon', 'Y')['slips']), 1)

    def test_y16_observation_30300_allows_c_release_precheck(self):
        self.seed_fixture()
        send = self.sender()
        self.load_beam(send)
        self.assertEqual(self.run_x_round(send)['lock']['T'], '16')
        y = self.run_y_round(send, slips={'L': 0, 'R': 0}, target=16,
                             lock_req='lock-Y16', assess_req='assess-Y16',
                             step_prefix='Y16', permit_req='perm-Y16-ok')
        self.assertEqual(y['lock']['T'], '16')
        obs = send('obs-30300', 'support observe', stage='S1',
                   reactions={'A': 30, 'B': 30, 'C': 0})
        self.assertEqual(obs['category'], 'ok', obs)
        plan = send('plan-C-ok', 'support transfer plan', stage='S1', support='C')
        self.assertEqual(plan['category'], 'ok', plan)
        self.assertEqual(plan['support'], 'C')
        self.assertEqual(plan['target']['reactions'], {'A': '30', 'B': '30'})
        self.assertEqual(plan['handover'][0]['difference'], '0')
        support_view = query.query(self.db, 'support', 'S1')
        self.assertEqual(len(support_view['plans']), 1)
        self.assertEqual(support_view['plans'][0]['state'], 'valid')
        gate_y = support_view['gates']['tendon:Y']
        self.assertEqual((gate_y['ok'], gate_y['T']), (True, '16'))

    # -- default order tradeoff: Y-first ledger produces 14/46 --------------

    def test_y_first_order_symmetric_and_continues_with_x16(self):
        data = demo.read(FIXTURES / 'group-tension-seed.json')
        group = data['tension_groups'][0]
        group['order'] = ['Y', 'X']
        group['methods'] = [
            {'id': 'm-Y-20', 'tendon': 'Y', 'levels': [{'L': 20, 'R': 20}],
             'slips': [{'L': 0, 'R': 0}, {'L': 2, 'R': 0}], 'requires_locked': []},
            {'id': 'm-X-16', 'tendon': 'X', 'levels': [{'L': 16, 'R': 16}],
             'slips': [{'L': 0, 'R': 0}], 'requires_locked': ['Y']},
            {'id': 'm-X-20', 'tendon': 'X', 'levels': [{'L': 20, 'R': 20}],
             'slips': [{'L': 0, 'R': 0}], 'requires_locked': ['Y']},
        ]
        self.seed_data(data)
        send = self.sender()
        self.load_beam(send)

        y = self.run_y_round(send, slips={'L': 2, 'R': 0}, target=20,
                            permit_req='perm-Y-first', lock_req='lock-Y-first',
                            assess_req='assess-Y-first', step_prefix='Yf',
                            method='m-Y-20')
        self.assertEqual(y['permit']['category'], 'ok')
        self.assertEqual((y['permit']['tendon'], y['permit']['method']), ('Y', 'm-Y-20'))
        self.assertEqual(y['lock']['T'], '16')

        # Y at 16 with X still unlocked (zero preview contribution) leaves
        # A=14, B=46 -- the mirror image of the X-first 46/14.
        with connect(self.db) as db:
            ledger = Ledger(db)
            stage = ledger.need('construction_stage', 'S1')
            gdoc = ledger.need('tension_group', 'G1')
            preview = grouping.step_evaluation(
                ledger, stage, gdoc, reactions.present(ledger, stage),
                {'Y': q(16)}, ['X'])
        self.assertEqual(preview['reactions_view'], {'A': '14', 'B': '46', 'C': '0'})

        # Reopen with the Y lock receipt and apply for X: the matching 16 method
        # is signed even though the default order now puts X second.
        reopened = query.query(self.db, 'tendon', 'Y')
        self.assertEqual(reopened['tendon']['lock']['id'], 'lock-Y-first')
        perm_x = send('perm-X-after-Y', 'tendon permit', group='G1')
        self.assertEqual(perm_x['category'], 'ok', perm_x)
        self.assertEqual((perm_x['tendon'], perm_x['method']), ('X', 'm-X-16'))

    # -- permit staleness and one-round persistence ------------------------

    def test_unstarted_permit_goes_stale_after_load_change(self):
        self.seed_fixture()
        send = self.sender()
        self.load_beam(send)
        perm = send('perm-X-stale', 'tendon permit', group='G1')
        self.assertEqual(perm['category'], 'ok', perm)
        added = send('load-temp', 'support load', stage='S1', column='temp',
                     action='add', value=5, receipt='w-temp')
        self.assertEqual(added['category'], 'ok', added)
        stale_step = send('step-stale', 'tendon step', tendon='X', level=1, side='L',
                          jack='jack-XL', pressure=20, permit='perm-X-stale')
        self.assertEqual(stale_step['reason'], 'permit_stale')
        fresh = send('perm-X-fresh', 'tendon permit', group='G1')
        self.assertEqual(fresh['category'], 'ok', fresh)
        statuses = {p['id']: p['status'] for p in self.group_view()['permits']}
        self.assertEqual(statuses['perm-X-stale'], 'superseded')
        self.assertEqual(statuses['perm-X-fresh'], 'issued')
        self.assertEqual(fresh['stamp']['source'], 'load-temp')
        dead = send('step-old-permit', 'tendon step', tendon='X', level=1, side='L',
                     jack='jack-XL', pressure=20, permit='perm-X-stale')
        self.assertEqual(dead['reason'], 'permit_not_active')
        new_step = send('step-fresh-ok', 'tendon step', tendon='X', level=1, side='L',
                        jack='jack-XL', pressure=20, permit='perm-X-fresh')
        self.assertEqual(new_step['category'], 'ok', new_step)
        fresh_doc = next(p for p in self.group_view()['permits'] if p['id'] == 'perm-X-fresh')
        self.assertEqual(fresh_doc['status'], 'active')

    def test_three_tendon_group_builds_deep_contingent_tree(self):
        data = demo.read(FIXTURES / 'group-tension-seed.json')
        x_tendon = next(t for t in data['tendons'] if t['id'] == 'X')
        z_tendon = json.loads(json.dumps(x_tendon))
        z_tendon['id'] = 'Z'
        z_tendon['ends']['L']['anchor'] = 'anchor-ZL'
        z_tendon['ends']['L']['jack'] = 'jack-ZL'
        z_tendon['ends']['R']['anchor'] = 'anchor-ZR'
        z_tendon['ends']['R']['jack'] = 'jack-ZR'
        data['tendons'].append(z_tendon)
        data['calibrations'] += [
            {'id': 'cal-ZL', 'jack': 'jack-ZL', 'version': 'v1',
             'interval': [0, 100], 'k': 1, 'b': 0},
            {'id': 'cal-ZR', 'jack': 'jack-ZR', 'version': 'v1',
             'interval': [0, 100], 'k': 1, 'b': 0},
        ]
        stage = data['stages'][0]
        stage['tendons']['Z'] = [15, 20]
        for matrix in stage['matrices']:
            for row in matrix['rows'].values():
                row['Z'] = 0
        group = data['tension_groups'][0]
        group['tendons'] = ['X', 'Y', 'Z']
        group['order'] = ['X', 'Y', 'Z']
        group['methods'].append({
            'id': 'm-Z-16', 'tendon': 'Z', 'levels': [{'L': 16, 'R': 16}],
            'slips': [{'L': 0, 'R': 0}], 'requires_locked': ['Y']})
        self.seed_data(data)
        send = self.sender()
        self.load_beam(send)
        permit = send('perm-X-3', 'tendon permit', group='G1')
        self.assertEqual(permit['category'], 'ok', permit)
        self.assertEqual(permit['tendon'], 'X')
        b20 = next(b for b in permit['branches'] if b['T'] == '20')
        self.assertTrue(b20['feasible'])
        self.assertEqual(b20['continuation']['kind'], 'choose_method')
        self.assertEqual(b20['continuation']['tendon'], 'Y')
        self.assertEqual(b20['continuation']['method'], 'm-Y-20')
        y_branch = b20['continuation']['branches'][0]
        self.assertEqual(y_branch['continuation']['tendon'], 'Z')
        self.assertEqual(y_branch['continuation']['method'], 'm-Z-16')
        b16 = next(b for b in permit['branches'] if b['T'] == '16')
        self.assertEqual(b16['continuation']['method'], 'm-Y-16')
        self.assertEqual(b16['continuation']['branches'][0]['continuation']['method'], 'm-Z-16')

    # -- CLI business entry -------------------------------------------------

    def test_cli_permit_issue_group_status_and_refused_step(self):
        self.seed_fixture()
        load_file = self.root / 'load.json'
        load_file.write_text(json.dumps({
            'request': 'cli-load-beam', 'minute': 0, 'seq': 1, 'stage': 'S1',
            'column': 'beam', 'action': 'add', 'value': 60, 'receipt': 'cli-w-beam'}),
            encoding='utf-8')
        load_out = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db),
                                'support', 'load', '--file', str(load_file)]), \
                redirect_stdout(load_out):
            from bridge.__main__ import main
            self.assertEqual(main(), 0, load_out.getvalue())
        self.assertEqual(json.loads(load_out.getvalue())['category'], 'ok')

        permit_file = self.root / 'permit.json'
        permit_file.write_text(json.dumps({
            'request': 'cli-perm-X', 'minute': 0, 'seq': 2, 'group': 'G1'}),
            encoding='utf-8')
        output = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db),
                                'tendon', 'permit', '--file', str(permit_file)]), \
                redirect_stdout(output):
            self.assertEqual(main(), 0, output.getvalue())
        permit = json.loads(output.getvalue())
        self.assertEqual(permit['category'], 'ok')
        self.assertEqual((permit['tendon'], permit['method']), ('X', 'm-X-20'))

        status_out = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db),
                                'group', 'status', '--id', 'G1']), redirect_stdout(status_out):
            self.assertEqual(main(), 0, status_out.getvalue())
        group_view = json.loads(status_out.getvalue())
        self.assertEqual(group_view['tension_group']['id'], 'G1')
        self.assertEqual(len(group_view['permits']), 1)
        self.assertEqual(len(group_view['tension_group']['methods']), 3)

        step_file = self.root / 'step.json'
        step_file.write_text(json.dumps({
            'request': 'cli-bypass', 'minute': 0, 'seq': 3, 'tendon': 'X',
            'level': 1, 'side': 'L', 'jack': 'jack-XL', 'pressure': 20}),
            encoding='utf-8')
        step_out = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db),
                                'tendon', 'step', '--file', str(step_file)]), \
                redirect_stdout(step_out):
            from bridge.__main__ import main as cli_main
            self.assertEqual(cli_main(), 3)
        refused = json.loads(step_out.getvalue())
        self.assertEqual(refused['reason'], 'tension_group_permit_required')

    # -- ungrouped scenarios keep the original flow ------------------------

    def test_ungrouped_tendon_flow_requires_no_permit(self):
        seed.seed(self.db, demo.read(FIXTURES / 'tendon-seed.json'))
        send = self.sender()
        result = send('plain-step', 'tendon step', tendon='T1', level=1, side='L',
                      jack='jack-L', pressure=4)
        self.assertEqual(result['category'], 'ok', result)
        self.assertNotIn('permit', result)
        with connect(self.db) as conn:
            ledger = Ledger(conn)
            self.assertIsNone(grouping.group_for_tendon(ledger, 'T1'))


if __name__ == '__main__':
    unittest.main()
