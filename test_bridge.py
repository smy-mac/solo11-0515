import concurrent.futures
import json
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from unittest.mock import patch
from pathlib import Path

from bridge import anchorage, batches, commands, demo, filling, query, reactions, release, seed, storage, tension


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
