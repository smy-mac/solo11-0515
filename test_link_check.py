"""临载查核（temporary-load audit）回归：

经 commands.execute / CLI 正常入口建立锁定基线、开查核、补交具名点秤回执，
核对首次多解结论、默认点秤建议、冲突回执续办、唯一确定，以及荷载变动后
旧查核结论的可见性。全部量值用 Fraction 口径精确复算。
"""
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from fractions import Fraction
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from bridge import commands, query, seed, storage
from bridge.demo import FIXTURES, read

FIXTURE_NAME = 'link-check-seed.json'


def send_to(db, command, request, at, seq, **payload):
    return commands.execute(db, command, dict(request=request, minute=at, seq=seq, **payload))


def drive_locked_baseline(db, reactions=None, *, obs_request='obs1', obs_at=(3, 8)):
    """Beam 60 N on A/B/C plus the normal T1 tension/assess/lock flow -> T=16."""
    send_to(db, 'support load', 'beam-load', 0, 1, stage='S1', column='beam',
            action='add', value=60, receipt='w-beam')
    steps = [
        ('t1-l1-l', 2, 1, 'L', 4, 'jack-L'),
        ('t1-l1-r', 3, 1, 'R', 4, 'jack-R'),
        ('t1-l2-l', 4, 2, 'L', 10, 'jack-L'),
        ('t1-l2-r', 5, 2, 'R', 10, 'jack-R'),
    ]
    for request, seq, level, side, pressure, jack in steps:
        result = send_to(db, 'tendon step', request, 0, seq, tendon='T1', level=level,
                          side=side, pressure=pressure, jack=jack)
        assert result['category'] == 'ok', result
    assess = send_to(db, 'tendon assess', 't1-assess', 2, 6, tendon='T1',
                     elongation={'L': 20, 'R': 16})
    assert assess['elongation_ok'] is True, assess
    lock = send_to(db, 'tendon lock', 't1-lock', 2, 7, tendon='T1',
                   slip={'L': 2, 'R': 1}, witness='双端见证', receipt='lock-r1')
    assert lock['category'] == 'ok', lock
    assert lock['T'] == '16', lock
    observation = send_to(db, 'support observe', obs_request, obs_at[0], obs_at[1],
                          stage='S1', reactions=reactions or {'A': 24, 'B': 20, 'C': 20})
    return lock, observation


class LinkCheckAudit(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='bridge-check-test-')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.db = self.root / 'training.sqlite'
        storage.init(self.db)
        seed.seed(self.db, read(FIXTURES / FIXTURE_NAME))

    def send(self, command, request, at, seq, **payload):
        return send_to(self.db, command, request, at, seq, **payload)

    def test_first_conclusion_multiple_with_default_recommendation_y(self):
        drive_locked_baseline(self.db)
        opened = self.send('support check open', 'ck-open', 4, 9, stage='S1', check='CK1',
                           columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(opened['category'], 'ok', opened)
        conclusion = opened['conclusion']
        self.assertEqual(conclusion['status'], 'multiple')
        self.assertEqual(conclusion['tolerance'], '0')
        # 24/20/20 vs baseline 24/16/20：三处堆载合计少记恰好 4 N，责任列不唯一。
        self.assertEqual(conclusion['total_missing'], {'lower': '4', 'upper': '4'})
        self.assertEqual(conclusion['columns'], {
            'X': {'lower': '0', 'upper': '2'},
            'Y': {'lower': '0', 'upper': '4'},
            'Z': {'lower': '0', 'upper': '4'}})
        self.assertGreaterEqual(len(conclusion['witnesses']), 2)
        for witness in conclusion['witnesses']:
            for residual in witness['residual'].values():
                self.assertEqual(Fraction(residual), Fraction(0))
            # 每组解释都能按矩阵复算全部读数
            for support, predicted in witness['predicted_reactions'].items():
                self.assertIsInstance(Fraction(predicted), Fraction)

        recommendation = opened['recommendation']
        self.assertEqual(recommendation['strategy'], 'decisive_then_width_then_order')
        self.assertEqual(recommendation['recommended'], 'Y')
        candidates = {item['column']: item for item in recommendation['candidates']}
        self.assertFalse(candidates['X']['decisive'])  # X 上限 2，不可能单独解释 4 N
        self.assertTrue(candidates['Y']['decisive'])
        self.assertTrue(candidates['Z']['decisive'])
        self.assertIn('Y', recommendation['reason'])

        # 基线引用实际采用的锁定与反力观测。
        view = query.query(self.db, 'support', 'S1')
        self.assertEqual([c['id'] for c in view['checks']], ['CK1'])
        stored = view['checks'][0]
        self.assertEqual(stored['baseline']['matrix'], 'M-ABC')
        self.assertEqual(stored['baseline']['matrix_version'], 'v1')
        self.assertEqual(stored['baseline']['force_evidence'], {'T1': 't1-lock'})
        self.assertEqual(stored['baseline']['observation'], 'obs1')
        self.assertEqual(stored['baseline']['baseline_reactions'],
                         {'A': '24', 'B': '16', 'C': '20'})
        self.assertEqual(stored['baseline']['loads'], {'X': '0', 'Y': '0', 'Z': '0'})
        self.assertTrue(stored['baseline_current'])

        # 建议随区间重算：三列上限都放到 4 时，同等可单独定责，次序兜底选 X。
        wider = self.send('support check open', 'ck-wide', 4, 10, stage='S1', check='CKWIDE',
                          columns={'X': [0, 4], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(wider['recommendation']['recommended'], 'X')
        # 称量条件收窄到只允许 X 时，建议只能是仍会变化的 X。
        only_x = self.send('support check open', 'ck-xonly', 4, 11, stage='S1', check='CKXONLY',
                           columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]},
                           weighable=['X'])
        self.assertEqual(only_x['recommendation']['recommended'], 'X')
        self.assertEqual([c['column'] for c in only_x['recommendation']['candidates']], ['X'])
        self.assertTrue(only_x['recommendation']['candidates'][0]['variable'])

    def test_x_only_continuation_conflict_then_unique_and_drift_visibility(self):
        drive_locked_baseline(self.db)
        opened = self.send('support check open', 'ckx-open', 4, 9, stage='S1', check='CKX',
                           columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]},
                           weighable=['X'])
        self.assertEqual(opened['recommendation']['recommended'], 'X')

        # 关库再开：每次命令本就使用新连接，这里经查询入口从 SQLite 重读持久化查核。
        self.assertEqual(query.query(self.db, 'check', 'CKX')['check']['id'], 'CKX')

        wx = self.send('support check weigh', 'wx1', 5, 10, stage='S1', check='CKX',
                       column='X', weight=1, receipt='scale-X-1')
        self.assertTrue(wx['accepted'], wx)
        after_x = wx['conclusion']
        self.assertEqual(after_x['status'], 'multiple')
        self.assertEqual(after_x['columns']['X'], {'lower': '1', 'upper': '1'})
        # X=1 后 x+y+z=4  => y+z=3，Y/Z 上界都从 4 收窄到 3。
        self.assertEqual(after_x['columns']['Y'], {'lower': '0', 'upper': '3'})
        self.assertEqual(after_x['columns']['Z'], {'lower': '0', 'upper': '3'})
        self.assertGreaterEqual(len(after_x['witnesses']), 2)

        # Y=4 单看初查可行（(0,4,0)），与已采信的 X=1 不能同时成立。
        wy4 = self.send('support check weigh', 'wy4', 6, 11, stage='S1', check='CKX',
                        column='Y', weight=4, receipt='scale-Y-4')
        self.assertEqual(wy4['category'], 'ok')
        self.assertFalse(wy4['accepted'])
        self.assertTrue(wy4['conflict'])
        self.assertEqual(wy4['reason'], 'weighing_conflicts_with_accepted_evidence')
        # 冲突回执保存供复核，当前结论仍以 X=1、Y+Z=3 出具。
        self.assertEqual(wy4['conclusion']['columns'], after_x['columns'])
        view = query.query(self.db, 'check', 'CKX')
        self.assertIn(('scale-Y-4', 'conflict'),
                      [(r['receipt'], r['status']) for r in view['check']['receipts']])
        self.assertEqual(view['check']['conclusion']['columns']['Y'],
                         {'lower': '0', 'upper': '3'})

        # 另一张 Y=3 回执使全部漏记量唯一确定为 1、3、0。
        wy3 = self.send('support check weigh', 'wy3', 7, 12, stage='S1', check='CKX',
                        column='Y', weight=3, receipt='scale-Y-3')
        self.assertTrue(wy3['accepted'], wy3)
        final = wy3['conclusion']
        self.assertEqual(final['status'], 'unique')
        self.assertEqual(final['columns'], {
            'X': {'lower': '1', 'upper': '1'},
            'Y': {'lower': '3', 'upper': '3'},
            'Z': {'lower': '0', 'upper': '0'}})
        self.assertEqual(final['witnesses'][0]['amounts'],
                         {'X': '1', 'Y': '3', 'Z': '0'})

        # 重送已采信回执：同请求键返回原裁定，证据不重复改变。
        again = self.send('support check weigh', 'wx1', 5, 10, stage='S1', check='CKX',
                          column='X', weight=1, receipt='scale-X-1')
        self.assertEqual(again, wx)
        # 同一张具名回执换请求键重放，仍命中物理回执去重。
        replay = self.send('support check weigh', 'wx1-replay', 5, 20, stage='S1', check='CKX',
                           column='X', weight=1, receipt='scale-X-1')
        self.assertEqual(replay['evidence'], 'wx1')
        self.assertTrue(replay['accepted'])
        view = query.query(self.db, 'check', 'CKX')
        self.assertEqual([(r['receipt'], r['status']) for r in view['check']['receipts']],
                         [('scale-X-1', 'accepted'),
                          ('scale-Y-4', 'conflict'),
                          ('scale-Y-3', 'accepted')])

        # 称量期间经正常临载入口加过 X 重量，随后又撤回原账面量。
        self.send('support load', 'drift-add', 9, 14, stage='S1', column='X',
                  action='add', value=2, receipt='drift-add-r')
        self.send('support load', 'drift-remove', 10, 15, stage='S1', column='X',
                  action='remove', value=2, receipt='drift-remove-r')
        late = self.send('support check weigh', 'wz-late', 11, 16, stage='S1', check='CKX',
                         column='Z', weight=0, receipt='scale-Z-late')
        self.assertEqual(late['category'], 'refused')
        self.assertEqual(late['reason'], 'check_baseline_load_changed')

        # 旧查核只能回看：确定结论仍可见，新称量未入账。
        view = query.query(self.db, 'check', 'CKX')
        check = view['check']
        self.assertEqual(check['state'], 'frozen_load_changed')
        self.assertFalse(check['baseline_current'])
        self.assertEqual(check['conclusion']['status'], 'unique')
        self.assertEqual(check['conclusion']['columns'], {
            'X': {'lower': '1', 'upper': '1'},
            'Y': {'lower': '3', 'upper': '3'},
            'Z': {'lower': '0', 'upper': '0'}})
        self.assertEqual(len(check['receipts']), 3)
        support_view = query.query(self.db, 'support', 'S1')
        listed = next(c for c in support_view['checks'] if c['id'] == 'CKX')
        self.assertEqual(listed['conclusion']['status'], 'unique')
        self.assertFalse(listed['baseline_current'])
        # 查核不改荷载：X 账面量已回到 0，且没有产生任何卸架许可。
        stage_view = query.query(self.db, 'support', 'S1')
        x_load = next(e for e in stage_view['loads'] if e['column'] == 'X'
                      and e['action'] == 'remove')
        self.assertEqual(x_load['loads']['X'], '0')
        self.assertEqual(stage_view['releases'], [])

    def test_contradictory_A_reading_yields_no_solution(self):
        drive_locked_baseline(self.db,
                              reactions={'A': 25, 'B': 19, 'C': 20}, obs_request='obs-bad')
        opened = self.send('support check open', 'ck-bad', 4, 9, stage='S1', check='CKBAD',
                           columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(opened['category'], 'ok', opened)
        conclusion = opened['conclusion']
        self.assertEqual(conclusion['status'], 'no_solution')
        # 三列都只把重量传给 B，A 的 +1 N 差任何分摊都无法解释。
        self.assertEqual(conclusion['diagnostics']['unexplainable_supports'], ['A'])
        self.assertNotIn('columns', conclusion)
        view = query.query(self.db, 'check', 'CKBAD')
        self.assertEqual(view['check']['conclusion']['status'], 'no_solution')

    def test_open_requires_locked_force_even_when_readings_exist(self):
        self.send('support load', 'beam-load', 0, 1, stage='S1', column='beam',
                  action='add', value=60, receipt='w-beam')
        observation = self.send('support observe', 'pre-obs', 1, 2, stage='S1',
                                reactions={'A': 24, 'B': 20, 'C': 20})
        self.assertEqual(observation['category'], 'ok')
        self.assertIn('missing_matrix_input', observation['reasons'])
        blocked = self.send('support check open', 'ck-pre', 2, 3, stage='S1', check='CKPRE',
                            columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(blocked['category'], 'refused')
        self.assertEqual(blocked['reason'], 'check_baseline_not_ready')
        blockers = blocked['blockers']
        self.assertIn('missing_matrix_input', [b['reason'] for b in blockers])
        missing = next(b['missing'] for b in blockers
                        if b['reason'] == 'missing_matrix_input')
        self.assertIn('T1', missing)
        # 基线不就绪时不创建查核，误差不被分给临载列。
        self.assertEqual(query.query(self.db, 'support', 'S1')['checks'], [])

    def test_stale_and_incomplete_observation_block_open(self):
        drive_locked_baseline(self.db)
        # 正常临载加重量后，原反力观测签名过时。
        self.send('support load', 'temp-move', 4, 9, stage='S1', column='Y',
                  action='add', value=1, receipt='y-add-r')
        stale = self.send('support check open', 'ck-stale', 5, 10, stage='S1', check='CKSTALE',
                          columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(stale['category'], 'refused')
        self.assertIn('stale_observation', [b['reason'] for b in stale['blockers']])

        # 新观测只覆盖 A、B，未覆盖全部在位支承 C。
        partial = self.send('support observe', 'obs-partial', 6, 11, stage='S1',
                            reactions={'A': 24, 'B': 16})
        self.assertIn('incomplete_reaction_coverage', partial['reasons'])
        blocked = self.send('support check open', 'ck-partial', 7, 12, stage='S1',
                            check='CKPART', columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(blocked['category'], 'refused')
        coverage = next(b for b in blocked['blockers']
                        if b['reason'] == 'incomplete_reaction_coverage')
        self.assertEqual(coverage['covered'], ['A', 'B'])
        self.assertEqual(query.query(self.db, 'support', 'S1')['checks'], [])

    def test_fractional_intervals_and_tolerance_boundary_recompute_exactly(self):
        data = read(FIXTURES / FIXTURE_NAME)
        data['stages'][0]['tolerance'] = '1/2'
        frac_db = self.root / 'fractional.sqlite'
        storage.init(frac_db)
        seed.seed(frac_db, data)
        drive_locked_baseline(frac_db, reactions={'A': '24', 'B': '18', 'C': '20'},
                              obs_request='obs-frac')
        opened = send_to(frac_db, 'support check open', 'ck-frac-open', 4, 9,
                          stage='S1', check='CKFR',
                          columns={'X': ['0', '1/2'], 'Y': ['0', '2']})
        self.assertEqual(opened['category'], 'ok', opened)
        conclusion = opened['conclusion']
        self.assertEqual(conclusion['status'], 'multiple')
        self.assertEqual(conclusion['tolerance'], '1/2')
        self.assertEqual(conclusion['columns']['X'], {'lower': '0', 'upper': '1/2'})
        # 下界由 x+y >= 3/2 与 x <= 1/2 共同推出：y 最小为 1（顶点 (1/2,1)）。
        self.assertEqual(conclusion['columns']['Y'], {'lower': '1', 'upper': '2'})
        self.assertEqual(conclusion['total_missing'], {'lower': '3/2', 'upper': '5/2'})
        residual_b = {w['residual']['B'] for w in conclusion['witnesses']}
        # 贴着容差边界（残差恰为 ±1/2）的顶点必须被精确复算保留。
        self.assertIn('1/2', residual_b)
        self.assertIn('-1/2', residual_b)
        for witness in conclusion['witnesses']:
            self.assertLessEqual(abs(Fraction(witness['residual']['B'])), Fraction('1/2'))

        wx = send_to(frac_db, 'support check weigh', 'fx1', 5, 10, stage='S1',
                      check='CKFR', column='X', weight='1/2', receipt='scale-fx')
        self.assertTrue(wx['accepted'], wx)
        self.assertEqual(wx['conclusion']['columns']['X'], {'lower': '1/2', 'upper': '1/2'})
        self.assertEqual(wx['conclusion']['columns']['Y'], {'lower': '1', 'upper': '2'})
        wy = send_to(frac_db, 'support check weigh', 'fy1', 6, 11, stage='S1',
                      check='CKFR', column='Y', weight='3/2', receipt='scale-fy')
        self.assertTrue(wy['accepted'], wy)
        self.assertEqual(wy['conclusion']['status'], 'unique')
        self.assertEqual(wy['conclusion']['columns'],
                         {'X': {'lower': '1/2', 'upper': '1/2'},
                          'Y': {'lower': '3/2', 'upper': '3/2'}})

    def test_two_weighing_routes_use_same_rules(self):
        # 真实漏记为 (X=0, Y=4, Z=0)：两条点秤路线使用同一读数、容差与采信规则。
        drive_locked_baseline(self.db)
        # 路线一：默认策略先称 Y，读到 4 N 即证实全部漏记都在 Y。
        y_first = self.send('support check open', 'ck-y', 4, 9, stage='S1', check='CKY',
                            columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]})
        self.assertEqual(y_first['recommendation']['recommended'], 'Y')

        # 路线二：工位只允许先称 X，称得 0 N 只能排除通道上的 X，Y/Z 仍不能定责。
        x_first = self.send('support check open', 'ck-x0', 4, 10, stage='S1', check='CKX0',
                            columns={'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]},
                            weighable=['X'])
        self.assertEqual(x_first['recommendation']['recommended'], 'X')
        wx0 = self.send('support check weigh', 'wx0-route', 5, 9, stage='S1', check='CKX0',
                        column='X', weight=0, receipt='scale-x0-route')
        self.assertTrue(wx0['accepted'], wx0)
        self.assertEqual(wx0['conclusion']['status'], 'multiple')
        self.assertEqual(wx0['conclusion']['columns']['X'], {'lower': '0', 'upper': '0'})
        self.assertEqual(wx0['conclusion']['columns']['Y'], {'lower': '0', 'upper': '4'})
        self.assertEqual(wx0['conclusion']['columns']['Z'], {'lower': '0', 'upper': '4'})
        # 再称 Y=4，按同一套约束规则确定同一组漏记量。
        wy4 = self.send('support check weigh', 'wy4-route', 6, 9, stage='S1', check='CKX0',
                        column='Y', weight=4, receipt='scale-y4-route')
        self.assertTrue(wy4['accepted'], wy4)
        self.assertEqual(wy4['conclusion']['columns'], {
            'X': {'lower': '0', 'upper': '0'},
            'Y': {'lower': '4', 'upper': '4'},
            'Z': {'lower': '0', 'upper': '0'}})

        # 路线一补交 Y=4（与路线二同一读数、容差与采信规则）。
        wy = self.send('support check weigh', 'wy-route', 7, 9, stage='S1', check='CKY',
                        column='Y', weight=4, receipt='scale-y-route')
        self.assertTrue(wy['accepted'], wy)
        self.assertEqual(wy['conclusion']['status'], 'unique')
        self.assertEqual(wy['conclusion']['columns'], {
            'X': {'lower': '0', 'upper': '0'},
            'Y': {'lower': '4', 'upper': '4'},
            'Z': {'lower': '0', 'upper': '0'}})

    def test_check_column_limits_and_interval_validation(self):
        # 未建基线也先校验查核列契约；拒绝时不落查核记录。
        too_many = self.send('support check open', 'bad-five', 0, 1, stage='S1', check='CK5',
                             columns={c: [0, 1] for c in ('C1', 'C2', 'C3', 'C4', 'C5')})
        self.assertEqual(too_many['category'], 'refused')
        self.assertEqual(too_many['reason'], 'check_requires_1_to_4_columns')
        unknown = self.send('support check open', 'bad-col', 0, 2, stage='S1', check='CKW',
                           columns={'W': [0, 1], 'X': [0, 2]})
        self.assertEqual(unknown['reason'], 'check_column_not_temporary')
        self.assertIn('W', unknown['columns'])
        reversed_interval = self.send('support check open', 'bad-range', 0, 3, stage='S1',
                                     check='CKR', columns={'X': [2, 1]})
        self.assertEqual(reversed_interval['reason'], 'reversed_check_interval')
        missing_columns = self.send('support check open', 'bad-empty', 0, 4, stage='S1',
                                    check='CKE', columns={})
        self.assertEqual(missing_columns['reason'], 'check_requires_1_to_4_columns')
        self.assertEqual(query.query(self.db, 'support', 'S1')['checks'], [])

    def test_cli_check_open_weigh_status_and_support_view(self):
        from bridge.__main__ import main
        drive_locked_baseline(self.db)

        def cli(*argv):
            output = StringIO()
            with patch('sys.argv', ['bridge', '--db', str(self.db), *argv]), redirect_stdout(output):
                code = main()
            self.assertEqual(code, 0, output.getvalue())
            return json.loads(output.getvalue())

        open_file = self.root / 'check-open.json'
        open_file.write_text(json.dumps({
            'request': 'cli-open', 'minute': 4, 'seq': 9, 'stage': 'S1', 'check': 'CKCLI',
            'columns': {'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]}}), encoding='utf-8')
        opened = cli('support', 'check', 'open', '--file', str(open_file))
        self.assertEqual(opened['conclusion']['status'], 'multiple')
        self.assertEqual(opened['recommendation']['recommended'], 'Y')

        weigh_file = self.root / 'check-weigh.json'
        weigh_file.write_text(json.dumps({
            'request': 'cli-wx', 'minute': 5, 'seq': 10, 'stage': 'S1', 'check': 'CKCLI',
            'column': 'X', 'weight': 1, 'receipt': 'cli-scale-X'}), encoding='utf-8')
        weighed = cli('support', 'check', 'weigh', '--file', str(weigh_file))
        self.assertTrue(weighed['accepted'])
        self.assertEqual(weighed['conclusion']['columns']['Y']['upper'], '3')

        view = cli('support', 'check', 'status', '--id', 'CKCLI')
        self.assertEqual(view['check']['id'], 'CKCLI')
        self.assertEqual(view['check']['conclusion']['status'], 'multiple')
        self.assertEqual([r['receipt'] for r in view['check']['receipts']], ['cli-scale-X'])

        support_view = cli('support', 'status', '--id', 'S1')
        self.assertTrue(any(c['id'] == 'CKCLI' for c in support_view['checks']))

    def test_cli_blocked_open_exits_refused_with_missing_force(self):
        from bridge.__main__ import main
        self.send('support load', 'beam-load', 0, 1, stage='S1', column='beam',
                  action='add', value=60, receipt='w-beam')
        payload = self.root / 'blocked-open.json'
        payload.write_text(json.dumps({
            'request': 'cli-blocked', 'minute': 2, 'seq': 3, 'stage': 'S1', 'check': 'CKBLK',
            'columns': {'X': [0, 2], 'Y': [0, 4], 'Z': [0, 4]}}), encoding='utf-8')
        output = StringIO()
        with patch('sys.argv', ['bridge', '--db', str(self.db),
                                'support', 'check', 'open', '--file', str(payload)]), \
                redirect_stdout(output):
            code = main()
        self.assertEqual(code, 3)  # refused
        result = json.loads(output.getvalue())
        self.assertEqual(result['reason'], 'check_baseline_not_ready')
        self.assertIn('T1', next(b['missing'] for b in result['blockers']
                                 if b['reason'] == 'missing_matrix_input'))


if __name__ == '__main__':
    unittest.main()
