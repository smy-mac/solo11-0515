import concurrent.futures
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
from pathlib import Path

from bridge import anchorage, batches, commands, demo, filling, query, reactions, release, seed, storage, tension, transfer


class Baseline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(__file__).resolve().parent
        for module in (anchorage, batches, commands, demo, filling, query, reactions, release, seed, storage, tension):
            print(module.__file__)
            if not Path(module.__file__).resolve().is_relative_to(root):
                raise AssertionError(module.__file__)

    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='bridge-test-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.db = self.root/'training.sqlite'
        storage.init(self.db)

    def enroll(self, pack):
        return seed.seed(self.db, demo.read(demo.FIXTURES/(pack+'-seed.json')))

    def send(self, command, request, at, seq, **payload):
        return commands.execute(self.db, command, dict(request=request, minute=at, seq=seq, **payload))

    def test_all_examples(self):
        results = {case:demo.run(case) for case in demo.CASES}
        for case, result in results.items():
            with self.subTest(case=case):
                self.assertEqual(result['category'], 'ok', result.get('actual'))
        def views(case, branch='main'):
            return results[case]['branches'][branch]['ledgers']
        t = views('tendon-pass')['T1']['tendon']['lock']
        self.assertEqual((t['T'],t['forces']), ('16',{'L':'16','R':'18'}))
        self.assertEqual([t['assessment']['ends'][s]['theory'] for s in 'LR'], ['20','16'])
        hold = views('tendon-hold')['T1']
        self.assertEqual(hold['tendon']['round'], 2)
        self.assertTrue(any(r['reason']=='slip_outside_window' for r in hold['slips']))
        g = views('grout-pass')['D1']['duct']
        self.assertEqual((g['retained'],g['void']), (9,1))
        self.assertEqual(max(s['mature_at'] for s in g['shares']), 8)
        g = views('grout-hold')['D1']['duct']
        from fractions import Fraction
        self.assertEqual(sum(Fraction(s['volume']) for s in g['shares'] if s['batch']=='B1'), Fraction('72/13'))
        self.assertEqual([s['volume'] for s in g['shares'] if s['batch']=='B2'], ['45/13'])
        self.assertEqual(views('support-pass')['S1']['present'], {'A':1})
        self.assertEqual(views('support-hold','missing')['S1']['present'], {'A':1,'B':1,'C':2})
        for case in ('forming','remeasure','partial-release'):
            for branch in ('normal','recovery'):
                self.assertEqual(views(case,branch)['S1']['stage']['state'], 'closed')
        s = views('partial-release','anomaly')['S1']
        self.assertEqual(s['releases'][0]['status'], 'released_with_anomaly')
        self.assertEqual(s['releases'][0]['present'], {'A':1,'B':1})
        self.assertEqual(len(s['releases']), 2)
        self.assertIn('negative_reaction:A', views('partial-release','negative')['S1']['events'][-1]['result']['target']['reasons'])
        self.assertIn('over_capacity:A', next(r['result']['target']['reasons'] for r in views('partial-release','recovery')['S1']['events']
                      if r['result'].get('reason')=='target_reactions_unacceptable'))

    def test_retry_and_canonical_replay(self):
        self.enroll('support')
        p = dict(request='load',minute=0,seq=1,stage='S1',value='60.0',column='beam',action='add',receipt='weighed')
        def failure():
            raise sqlite3.OperationalError('interrupted')
        self.assertEqual(commands.execute(self.db,'support load',p,fault=failure)['category'],'retry')
        self.assertFalse(query.query(self.db,'support','S1')['loads'])
        first = commands.execute(self.db,'support load',p)
        storage.init(self.db)
        self.assertEqual(commands.execute(self.db,'support load',{**p,'value':60}),first)
        self.assertEqual(commands.execute(self.db,'support load',{**p,'request':'retry-receipt','seq':2}),first)
        self.assertEqual(commands.execute(self.db,'support load',{**p,'value':61})['reason'],'request_conflict')
        self.assertEqual(len(query.query(self.db,'support','S1')['loads']),1)

    def test_order_units_and_versions(self):
        self.enroll('support')
        data = dict(stage='S1',column='beam',action='add',receipt='r')
        self.assertEqual(self.send('support load','float',0,2,value=60.0,**data)['category'],'conflict')
        self.assertEqual(self.send('support load','zero-denominator',0,2,value='1/0',**data)['category'],'conflict')
        self.assertEqual(self.send('support load','load',0,2,value=60,**data)['category'],'ok')
        self.assertEqual(self.send('support observe','early',0,1,stage='S1',reactions={})['reason'],'event_order_conflict')
        old = self.send('support observe','old',0,3,stage='S1',sample_seq=1,reactions=dict.fromkeys('ABC',20))
        self.assertIn('stale_observation',old['reasons'])
        current = self.send('support observe','now',0,4,stage='S1',reactions=dict.fromkeys('ABC',20),displacements={'beam':'-1/2'})
        self.assertEqual(current['matrix_version'],'v1')
        v=query.query(self.db,'support','S1')
        self.assertEqual(v['units']['force'],'N')
        self.assertEqual(v['units']['displacement'],'mm')
        self.assertEqual(v['comparison']['observation']['displacements'],{'beam':'-1/2'})
        other = self.root/'second.sqlite'
        storage.init(other)
        d=demo.read(demo.FIXTURES/'tendon-seed.json')
        d['calibrations'].append({**d['calibrations'][0],'id':'overlap','version':'v2','interval':[9,12]})
        with self.assertRaisesRegex(ValueError,'calibration_conflict'):
            seed.seed(other,d)
        d['calibrations'][-1]['interval']=[10,12]
        seed.seed(other,d)
        p=dict(request='end-boundary',minute=10,seq=1,tendon='T1',jack='jack-L',side='L',pressure=4,level=1)
        self.assertEqual(commands.execute(other,'tendon step',p)['calibration'],'overlap')

    def test_gap_and_low_flow(self):
        self.enroll('grout')
        def mix(at,b):
            self.send('grout mix',b,at,1,batch=b,rule='recipe',water=2,powder=4,receipt=b)
            self.send('grout specimen',b+'-flow',at,2,batch=b,kind='flow',specimen=b+'-flow',value=4)
        def inject(start,end,i,b,flow=4):
            return self.send('grout inject',i,end,3,duct='D1',work='w1',batch=b,receipt=i,interval=[start,end],
                             start_seq=3,input=3,pressure=2,outlets={'last':{'volume':1,'flow':flow}})
        mix(0,'b1')
        inject(1,2,'i1','b1')
        inject(3,4,'i2','b1')
        def last(at=None):
            return next(v for v in query.query(self.db,'grout','D1',at)['duct']['vent_status'] if v['id']=='last')['chain']
        self.assertEqual(last(),'2')
        mix(5,'b2')
        inject(6,7,'i3','b2')
        self.assertEqual(last(),'1')
        result=inject(7,8,'i4','b2',2)
        self.assertEqual((last(),result['output'],result['retained']),('0','4','8'))
        self.assertEqual(last(4),'2')

    def test_competing_injection_writers(self):
        self.enroll('grout')
        self.send('grout mix','b',0,1,batch='b',rule='recipe',water=2,powder=4,receipt='mix')
        self.send('grout specimen','flow',0,2,batch='b',kind='flow',specimen='F',value=4)
        def submit(n):
            return self.send('grout inject',f'i{n}',2,n,duct='D1',work='w1',batch='b',receipt=f'pump{n}',
                             interval=[1,2],input=8,pressure=2,outlets={})['category']
        with concurrent.futures.ThreadPoolExecutor(2) as pool:
            outcome=list(pool.map(submit,(3,4)))
        self.assertEqual(outcome.count('ok'),1)
        self.assertEqual(query.query(self.db,'grout','D1')['duct']['retained'],8)

    def test_cli_production_entry(self):
        from bridge.__main__ import main
        command = ['bridge', '--db', str(self.db)]
        def cli(*argv):
            output = StringIO()
            with patch('sys.argv', [*command, *argv]), redirect_stdout(output):
                self.assertEqual(main(), 0, output.getvalue())
            return output.getvalue()
        cli('seed','--file',str(demo.FIXTURES/'support-seed.json'))
        action=demo.read(demo.FIXTURES/'support-pass-main.json')['actions'][0]
        receipt=self.root/'action.json'
        receipt.write_text(json.dumps(action['payload']))
        cli(*action['command'].split(),'--file',str(receipt))
        view=json.loads(cli('support','status','--id','S1'))
        self.assertEqual(view['loads'][0]['value'],'60')

    def test_maturity_requires_old_and_new_batch_evidence(self):
        recipe = demo.read(demo.FIXTURES/'grout-hold-main.json')
        self.enroll('grout')
        for action in recipe['actions']:
            p = action['payload']
            if p.get('specimen') == 'B1-expansion':
                continue
            result = commands.execute(self.db,action['command'],p)
            self.assertEqual(result['category'],action['expect'])
        def maturity(at):
            return query.query(self.db,'grout','D1',at)['duct']['maturity']
        self.assertEqual(maturity(10),'evidence_incomplete')
        self.send('grout specimen','late-expansion',8,1,batch='B1',kind='expansion',specimen='late-B1',value=1)
        self.assertEqual(maturity(9),'pending_maturity')
        self.assertEqual(maturity(10),'mature')
        self.assertEqual(maturity(7),'evidence_incomplete')

    def test_release_with_invalidated_plan_and_no_readings(self):
        self.enroll('support')
        self.send('support load','beam',0,1,stage='S1',column='beam',action='add',value=60,receipt='weight')
        self.send('support observe','three',0,2,stage='S1',reactions=dict.fromkeys('ABC',20))
        self.assertEqual(self.send('support transfer plan','plan',0,3,stage='S1',support='C')['category'],'ok')
        self.send('support load','temp',0,4,stage='S1',column='temporary',action='add',value=10,receipt='added')
        p = dict(stage='S1',support='C',generation=1,plan='plan',receipt='actual-C',witness='observed')
        physical = self.send('support transfer confirm','actual',0,5,**p)
        self.assertEqual(physical['status'],'released_with_anomaly')
        self.assertIn('release_plan_invalidated',physical['reasons'])
        self.assertIn('incomplete_reaction_coverage',physical['reasons'])
        self.assertEqual(self.send('support transfer confirm','replay',0,6,**p),physical)
        self.assertEqual(self.send('support transfer plan','paused',0,7,stage='S1',support='B')['reason'],'stage_paused_or_closed')
        self.send('support reinstall','restored',0,8,stage='S1',support='C',generation=1,receipt='install-C',witness='observed')
        stale=self.send('support transfer confirm','old-generation',0,9,**{**p,'receipt':'new-id'})
        self.assertEqual(stale['reason'],'release_generation_not_present')
        self.assertEqual(query.query(self.db,'support','S1')['present'],{'A':1,'B':1,'C':2})

    def enroll_file(self, filename):
        return seed.seed(self.db, demo.read(demo.FIXTURES/filename))

    def transfer_base(self, seed_file):
        self.enroll_file(seed_file)
        self.send('support load','beam',0,1,stage='S1',column='beam',action='add',value=60,receipt='beam-r')
        read = self.send('support observe','obs0',0,2,stage='S1',reactions={'A':45,'B':45,'C':20})
        self.assertEqual(read['status'],'ok')

    def fresh_db(self):
        work = tempfile.TemporaryDirectory(prefix='bridge-transfer-')
        self.addCleanup(work.cleanup)
        path = Path(work.name)/'ledger.sqlite'
        storage.init(path)
        return path

    def test_transfer_registration_and_managed_columns(self):
        # Stages without transfer definitions keep the legacy temporary-load rules.
        legacy_db = self.fresh_db()
        seed.seed(legacy_db, demo.read(demo.FIXTURES/'support-seed.json'))
        commands.execute(legacy_db,'support load',dict(request='beam',minute=0,seq=1,stage='S1',
                         column='beam',action='add',value=60,receipt='w'))
        legacy = commands.execute(legacy_db,'support load',dict(request='temp',minute=0,seq=2,
                         stage='S1',column='temporary',action='add',value=5,receipt='t'))
        self.assertEqual(legacy['category'],'ok')
        # Registered blocks pre-load their columns at seed time.
        self.enroll_file('transfer-seed.json')
        view = query.query(self.db,'support','S1')
        self.assertEqual(dict(view['stage']['loads']),
                         {'west':'25','east':'25','X':'0','Y':'0','Z':'0','gear':'0'})
        self.assertEqual(view['stage']['block_positions'],{'west':'P','east':'Q'})
        blocked = self.send('support load','touch-west',0,1,stage='S1',column='west',
                            action='remove',value=1,receipt='bad')
        self.assertEqual(blocked['reason'],'column_managed_by_transfer')
        blocked = self.send('support load','touch-z',0,2,stage='S1',column='Z',
                            action='add',value=1,receipt='bad2')
        self.assertEqual(blocked['reason'],'column_managed_by_transfer')

    def test_transfer_route_refused_without_borrow_and_issued_with_three_steps(self):
        self.transfer_base('transfer-noz-seed.json')
        refused = self.send('support transfer route','no-route',0,3,stage='S1')
        self.assertEqual(refused['reason'],'transfer_route_impossible')
        # Issuing a route leaves ledger positions and loads untouched.
        other = self.fresh_db()
        seed.seed(other, demo.read(demo.FIXTURES/'transfer-seed.json'))
        commands.execute(other,'support load',dict(request='b',minute=0,seq=1,stage='S1',
                         column='beam',action='add',value=60,receipt='rb'))
        commands.execute(other,'support observe',dict(request='o',minute=0,seq=2,stage='S1',
                         reactions={'A':45,'B':45,'C':20}))
        route = commands.execute(other,'support transfer route',
                                 dict(request='rt',minute=0,seq=3,stage='S1'))
        self.assertEqual(route['category'],'ok')
        self.assertEqual([(s['block'],s['source'],s['target']) for s in route['steps']],
                         [('Q','east','Z'),('P','west','X'),('Q','Z','Y')])
        stage = query.query(other,'support','S1')['stage']
        self.assertEqual(stage['block_positions'],{'west':'P','east':'Q'})
        self.assertEqual(stage['loads'],{'west':'25','east':'25','X':'0','Y':'0','Z':'0','gear':'0','beam':'60'})
        # Re-issuing while an untouched route is open replaces it; once a placement is
        # witnessed, the open route cannot be replaced until it completes.
        replacement = commands.execute(other,'support transfer route',
                                       dict(request='rt2',minute=0,seq=4,stage='S1'))
        self.assertEqual(replacement['category'],'ok')
        commands.execute(other,'support transfer move',dict(request='mv1',minute=1,seq=1,
                         stage='S1',block='Q',source='east',target='Z',receipt='mv1',witness='w'))
        duplicate = commands.execute(other,'support transfer route',
                                     dict(request='rt3',minute=1,seq=2,stage='S1'))
        self.assertEqual(duplicate['reason'],'transfer_route_already_active')
        # Missing matrix inputs also block issuance.
        bare = self.fresh_db()
        seed.seed(bare, demo.read(demo.FIXTURES/'transfer-seed.json'))
        no_inputs = commands.execute(bare,'support transfer route',
                                     dict(request='blind',minute=0,seq=1,stage='S1'))
        self.assertEqual(no_inputs['reason'],'transfer_matrix_or_loads_unavailable')

    def test_default_policy_preserves_reaction_headroom(self):
        self.transfer_base('transfer-seed.json')
        route = self.send('support transfer route','rt',0,3,stage='S1')
        first = route['steps'][0]
        self.assertEqual((first['block'],first['source'],first['target']),('Q','east','Z'))
        self.assertEqual(first['reactions'],{'A':'65/2','B':'115/2','C':'20'})
        # The rejected alternative frees the west deck first but overloads A after a 5 N gear.
        from fractions import Fraction
        stage = query.query(self.db,'support','S1')['stage']
        l = storage.Ledger(storage.connect(self.db))
        definition = stage['transfers'][0]
        supports = reactions.present(l, stage)
        west_first = transfer.trial_calculation(l, stage, supports, {**stage['loads'],
            'west': Fraction(0), 'Z': Fraction(25)})['reactions']
        self.assertEqual((west_first['A'],west_first['B']),(Fraction('115/2'),Fraction('65/2')))
        # After Q->Z and a 5 N, all-to-A piece of gear, A stays inside capacity;
        # under the west-first choice the same gear pushes A to 62.5 N.
        self.send('support transfer move','m1',1,1,stage='S1',block='Q',source='east',target='Z',
                  receipt='m1',witness='w')
        self.send('support observe','o1',2,1,stage='S1',
                  reactions={'A':'32.5','B':'57.5','C':20})
        self.send('support load','gear',3,1,stage='S1',column='gear',action='add',value=5,receipt='g')
        measured = self.send('support observe','o2',4,1,stage='S1',
                             reactions={'A':'37.5','B':'57.5','C':20})
        self.assertEqual(measured['status'],'ok')
        self.assertLessEqual(Fraction(measured['reactions']['A']),
                             reactions.capacity(l, stage, 'A'))
        # West-first state plus the same gear: A = 57.5 + 5 = 62.5 N, over the 60 N capacity.
        overload = Fraction('115/2') + Fraction(5)
        self.assertEqual(overload, Fraction('125/2'))
        self.assertGreater(overload, reactions.capacity(l, stage, 'A'))

    def test_witnessed_moves_are_idempotent_and_require_renewed_observation(self):
        self.transfer_base('transfer-seed.json')
        route = self.send('support transfer route','rt',0,3,stage='S1')
        move = dict(stage='S1',block='Q',source='east',target='Z',receipt='m1',witness='w')
        first = self.send('support transfer move','mv1',1,1,**move)
        self.assertEqual(first['category'],'ok')
        # Re-sending the same physical receipt after reopening the database must not double-move.
        storage.connect(self.db).close()
        replay = self.send('support transfer move','mv1-replay',1,2,**move)
        self.assertEqual(replay, first)
        view = query.query(self.db,'support','S1')
        self.assertEqual(len(view['transfer_moves']),1)
        self.assertEqual(view['stage']['loads']['Z'],'25')
        self.assertEqual(view['stage']['loads']['east'],'0')
        # A fresh observation for the old state cannot gate the next placement.
        self.send('support observe','old-state',2,1,stage='S1',reactions={'A':45,'B':45,'C':20})
        stale = self.send('support transfer move','mv2-stale',2,2,stage='S1',block='P',
                          source='west',target='X',receipt='m2',witness='w')
        self.assertEqual(stale['reason'],'transfer_requires_qualified_observation')
        self.send('support observe','new-state',3,1,stage='S1',
                  reactions={'A':'32.5','B':'57.5','C':20})
        second = self.send('support transfer move','mv2',3,2,stage='S1',block='P',
                           source='west',target='X',receipt='m2',witness='w')
        self.assertEqual(second['category'],'ok')
        # Out-of-sequence placement is refused.
        self.send('support observe','o3',4,1,stage='S1',
                  reactions={'A':'57.5','B':'32.5','C':20})
        wrong = self.send('support transfer move','mv3-wrong',4,2,stage='S1',block='P',
                          source='X',target='Z',receipt='m3',witness='w')
        self.assertEqual(wrong['reason'],'transfer_step_out_of_sequence')

    def test_q_only_route_resumes_after_gear_removal_without_redoing_first_step(self):
        self.transfer_base('transfer-qz-seed.json')
        self.send('support transfer route','rt',0,3,stage='S1')
        route = query.query(self.db,'support','S1')['transfer_routes'][0]
        self.assertEqual([(s['block'],s['source'],s['target']) for s in route['steps']],
                         [('Q','east','Z'),('P','west','X'),('Q','Z','Y')])
        self.send('support transfer move','mv1',1,1,stage='S1',block='Q',source='east',
                  target='Z',receipt='m1',witness='w')
        self.send('support observe','o1',2,1,stage='S1',reactions={'A':'32.5','B':'57.5','C':20})
        # 5 N piece of gear landing fully on A keeps current readings qualified...
        self.send('support load','gear',3,1,stage='S1',column='gear',action='add',value=5,receipt='g')
        read = self.send('support observe','o2',4,1,stage='S1',
                         reactions={'A':'75/2','B':'57.5','C':20})
        self.assertEqual(read['status'],'ok')
        # ...but the next planned placement would push A to 62.5 N and cannot be released.
        blocked = self.send('support transfer move','mv2-blocked',4,2,stage='S1',block='P',
                            source='west',target='X',receipt='m2',witness='w')
        self.assertEqual(blocked['reason'],'transfer_step_reactions_unacceptable')
        self.assertEqual(blocked['projected']['reactions']['A'],'125/2')
        # The witnessed Q placement cannot be undone.
        self.assertEqual(query.query(self.db,'support','S1')['stage']['block_positions'],
                         {'west':'P','Z':'Q'})
        # Remove the gear, re-observe, and resume from Q-at-Z without redoing step one.
        self.send('support load','gear-out',5,1,stage='S1',column='gear',action='remove',
                  value=5,receipt='g-out')
        self.send('support observe','o3',6,1,stage='S1',reactions={'A':'32.5','B':'57.5','C':20})
        resumed = self.send('support transfer move','mv2',6,2,stage='S1',block='P',
                            source='west',target='X',receipt='m2',witness='w')
        self.assertEqual(resumed['category'],'ok')
        self.assertEqual(resumed['seq'],2)
        self.send('support observe','o4',7,1,stage='S1',reactions={'A':'57.5','B':'32.5','C':20})
        finished = self.send('support transfer move','mv3',7,2,stage='S1',block='Q',
                             source='Z',target='Y',receipt='m3',witness='w')
        self.assertEqual(finished['state'],'completed')
        self.assertEqual(query.query(self.db,'support','S1')['transfer_clearance'],[])

    def test_release_plan_requires_actual_clearance(self):
        self.transfer_base('transfer-seed.json')
        # Reactions alone are acceptable, but decks and the staging spot are still occupied.
        early = self.send('support transfer plan','early',0,3,stage='S1',support='C')
        self.assertEqual(early['reason'],'transfer_clearance_incomplete')
        self.assertEqual(set(early['occupied']),{'west','east'})
        self.send('support transfer route','rt',0,4,stage='S1')
        moves = [('Q','east','Z'),('P','west','X'),('Q','Z','Y')]
        readings = [('32.5','57.5'),('57.5','32.5'),('45','45')]
        minute = 1
        for step, ((block, src, dst), (a, b)) in enumerate(zip(moves, readings), start=1):
            self.send('support transfer move',f'm{step}',minute,2,stage='S1',block=block,
                      source=src,target=dst,receipt=f'r{step}',witness='w')
            self.send('support observe',f'o{step}',minute+1,1,stage='S1',
                      reactions={'A':a,'B':b,'C':20})
            minute += 2
        plan = self.send('support transfer plan','release-c',minute,2,stage='S1',support='C')
        self.assertEqual(plan['category'],'ok')
        self.assertEqual(plan['target']['reactions'],{'A':'55','B':'55'})
        self.assertEqual(plan['target']['matrix'],'M-AB')
