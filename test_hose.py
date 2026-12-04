"""Shared-hose acceptance: connection approval, stroke ledger, handover attribution.

Scenarios distinguish grout still in the hose, grout witnessed into the waste
bucket, and grout retained in each duct using only stroke receipts, the duct
ledger, and release pre-check results.
"""
import json
import tempfile
import unittest
from pathlib import Path

from bridge import commands, query, seed, storage

FIXTURES = Path(__file__).resolve().parent / 'fixtures'


def portion(batch, volume):
    return {'batch': batch, 'volume': volume}


class Hose(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='bridge-hose-')
        self.addCleanup(work.cleanup)
        self.db = Path(work.name) / 'training.sqlite'
        storage.init(self.db)
        seed.seed(self.db, json.loads((FIXTURES / 'hose-seed.json').read_text(encoding='utf-8')))

    def send(self, command, request, minute, seq, **payload):
        return commands.execute(self.db, command, dict(request=request, minute=minute, seq=seq, **payload))

    def mix(self, batch, minute, seq, *, expansion=None):
        made = self.send('grout mix', f'mix-{batch}', minute, seq, batch=batch, rule='recipe',
                         water=2, powder=4, receipt=f'receipt-mix-{batch}')
        self.assertEqual(made['category'], 'ok', made)
        flow = self.send('grout specimen', f'flow-{batch}', minute, seq+1, batch=batch,
                         specimen=f'{batch}-flow', kind='flow', value=4)
        self.assertEqual(flow['category'], 'ok', flow)
        if expansion is not None:
            grown = self.send('grout specimen', f'expansion-{batch}', minute, seq+2, batch=batch,
                              specimen=f'{batch}-expansion', kind='expansion', value=expansion)
            self.assertEqual(grown['category'], 'ok', grown)

    def enroll_hose(self, hose, capacity, arrangements, minute, seq, receipt='handover'):
        return self.send('grout hose', f'register-{hose}', minute, seq, hose=hose, capacity=capacity,
                         arrangements=arrangements, receipt=receipt)

    def stroke(self, request, minute, seq, **payload):
        return self.send('grout stroke', request, minute, seq, **payload)

    def content(self, hose):
        return query.query(self.db, 'hose', hose)['hose']['histories']

    def strokes(self, hose):
        return query.query(self.db, 'hose', hose)['strokes']

    def shares(self, duct):
        return {s['batch']: s['volume'] for s in query.query(self.db, 'grout', duct)['duct']['shares']}

    def injections(self, duct):
        return query.query(self.db, 'grout', duct)['injections']

    def chain(self, duct, vent='last'):
        view = query.query(self.db, 'grout', duct)['duct']
        return next(v for v in view['vent_status'] if v['id'] == vent)['chain']

    def test_switch_duct_and_receipt_replay(self):
        # 6 mL 满管登记 A、B、C 各 2 mL（A 最靠近出口），前孔、后孔共用一根软管。
        for batch, seq in [('A', 1), ('B', 4), ('C', 7), ('N', 10)]:
            self.mix(batch, 0, seq)
        reg = self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)]], 0, 13)
        self.assertEqual((reg['category'], reg['pending']), ('ok', False), reg)
        first = self.stroke('stroke-1', 2, 1, hose='H1', batch='N', interval=[1, 2], input=4,
                            duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r1')
        self.assertEqual(first['category'], 'ok', first)
        self.assertEqual(first['exits'], [portion('A', '2'), portion('B', '2')])
        self.assertEqual(self.shares('D1'), {'A': '2', 'B': '2'})
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')]])
        storage.init(self.db)  # 数据库重开
        replay = self.stroke('stroke-1-again', 2, 9, hose='H1', batch='N', interval=[1, 2], input=4,
                             duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r1')
        self.assertEqual(replay, first)  # 重送回执只入账一次
        self.assertEqual(self.shares('D1'), {'A': '2', 'B': '2'})
        self.assertEqual(len(self.injections('D1')), 1)
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')]])
        second = self.stroke('stroke-2', 4, 1, hose='H1', batch='N', interval=[3, 4], input=3,
                             duct='D2', work='w1', pressure=2, outlets={}, receipt='stroke-r2')
        self.assertEqual(second['category'], 'ok', second)
        self.assertEqual(second['exits'], [portion('C', '2'), portion('N', '1')])
        self.assertEqual(self.shares('D2'), {'C': '2', 'N': '1'})
        self.assertEqual(self.shares('D1'), {'A': '2', 'B': '2'})  # 前孔入量保持原样
        self.assertEqual(self.content('H1'), [[portion('N', '6')]])
        # 仅凭行程回执区分去向：两笔都入孔，废浆桶为空。
        self.assertEqual([s['destination']['kind'] for s in self.strokes('H1')], ['duct', 'duct'])

    def test_expired_source_refused_then_witnessed_flush(self):
        for batch, seq in [('A', 1), ('B', 4), ('C', 7)]:
            self.mix(batch, 0, seq)  # 第 5 分钟过期
        self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)]], 0, 10)
        self.mix('N', 4, 1)  # 第 9 分钟过期
        first = self.stroke('stroke-1', 5, 1, hose='H1', batch='N', interval=[4, 5], start_seq=3,
                            input=4, duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r1')
        self.assertEqual(first['category'], 'ok', first)
        held = self.stroke('stroke-2', 7, 1, hose='H1', batch='N', interval=[6, 7], input=3,
                           duct='D2', work='w1', pressure=2, outlets={}, receipt='stroke-r2')
        self.assertEqual(held['category'], 'refused', held)
        self.assertEqual((held['reason'], held['batch']), ('batch_outside_life', 'C'))
        # 拒绝后管内余量与后孔入量与申请前一致。
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')]])
        self.assertEqual(self.shares('D2'), {})
        self.assertEqual(self.injections('D2'), [])
        waste = self.stroke('stroke-waste', 8, 1, hose='H1', batch='N', interval=[7, 8], input=2,
                            waste='废浆桶', witness='班组见证', receipt='stroke-w1')
        self.assertEqual(waste['category'], 'ok', waste)
        self.assertEqual(waste['destination'], {'kind': 'waste', 'detail': '废浆桶'})
        self.assertEqual(waste['exits'], [portion('C', '2')])
        self.assertFalse(waste['pending'])
        self.assertEqual(self.content('H1'), [[portion('N', '6')]])
        # 排废不增加孔道留置量与排气口连续量。
        self.assertEqual(self.shares('D1'), {'A': '2', 'B': '2'})
        self.assertEqual(self.shares('D2'), {})
        self.assertEqual(self.chain('D2'), '0')
        third = self.stroke('stroke-3', 9, 1, hose='H1', batch='N', interval=[8, 9], input=3,
                            duct='D2', work='w1', pressure=2, outlets={}, receipt='stroke-r3')
        self.assertEqual(third['category'], 'ok', third)
        self.assertEqual(third['exits'], [portion('N', '3')])
        self.assertEqual(self.shares('D2'), {'N': '3'})
        # 仅凭回执与台账对账：N 共泵入 9 mL，管中 6、后孔 3；废浆桶 C 2；前孔 A、B 各 2。
        delivered = {s['destination']['kind']: s for s in self.strokes('H1')}
        self.assertEqual(delivered['waste']['exits'], [portion('C', '2')])

    def test_unqualified_specimen_refused_then_witnessed_flush(self):
        for batch, seq in [('A', 1), ('B', 4), ('C', 7)]:
            self.mix(batch, 0, seq)
        self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)]], 0, 10)
        self.mix('N', 3, 1)  # 第 8 分钟过期
        first = self.stroke('stroke-1', 4, 1, hose='H1', batch='N', interval=[3, 4], start_seq=3,
                            input=4, duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r1')
        self.assertEqual(first['category'], 'ok', first)
        bad = self.send('grout specimen', 'bad-flow-c', 4, 2, batch='C', specimen='C-flow-bad',
                        kind='flow', value=9, replaces='C-flow')
        self.assertEqual((bad['category'], bad['acceptable']), ('ok', False), bad)
        held = self.stroke('stroke-2', 5, 1, hose='H1', batch='N', interval=[4, 5], start_seq=3,
                           input=3, duct='D2', work='w1', pressure=2, outlets={}, receipt='stroke-r2')
        self.assertEqual(held['category'], 'refused', held)
        self.assertEqual((held['reason'], held['batch']), ('qualified_flow_specimen_required', 'C'))
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')]])
        self.assertEqual(self.shares('D2'), {})
        waste = self.stroke('stroke-waste', 6, 1, hose='H1', batch='N', interval=[5, 6], input=2,
                            waste='废浆桶', witness='班组见证', receipt='stroke-w1')
        self.assertEqual(waste['category'], 'ok', waste)
        self.assertEqual(waste['exits'], [portion('C', '2')])
        third = self.stroke('stroke-3', 7, 1, hose='H1', batch='N', interval=[6, 7], input=3,
                            duct='D2', work='w1', pressure=2, outlets={}, receipt='stroke-r3')
        self.assertEqual(third['category'], 'ok', third)
        self.assertEqual(self.shares('D2'), {'N': '3'})

    def test_handover_histories_determined_by_witnessed_waste(self):
        # 交接单给出 A、B、C 与 B、A、C 两种整管排列，C 为同一浆段。
        for batch, seq in [('A', 1), ('B', 4), ('C', 7), ('N', 10)]:
            self.mix(batch, 0, seq)
        reg = self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)],
                                         [portion('B', 2), portion('A', 2), portion('C', 2)]],
                               0, 13, receipt='handover-slip')
        self.assertEqual((reg['category'], reg['pending']), ('ok', True), reg)
        self.assertEqual(len(reg['histories']), 2)
        waste = self.stroke('stroke-waste', 2, 1, hose='H1', batch='N', interval=[1, 2], input=4,
                            waste='废浆桶', witness='班组见证', receipt='stroke-w1')
        self.assertEqual(waste['category'], 'ok', waste)
        self.assertEqual(waste['exits'], [portion('A', '2'), portion('B', '2')])  # 来源一致
        self.assertTrue(waste['pending'])  # 排出顺序仍待核
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')]])
        # 两种历史留下同一管内排列，下一笔入孔来源可证实，立即核定。
        stroke = self.stroke('stroke-2', 3, 1, hose='H1', batch='N', interval=[2, 3], input=3,
                             duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r2')
        self.assertEqual(stroke['category'], 'ok', stroke)
        self.assertEqual(stroke['exits'], [portion('C', '2'), portion('N', '1')])
        self.assertEqual(self.shares('D1'), {'C': '2', 'N': '1'})
        kept = self.strokes('H1')
        self.assertEqual([s['destination']['kind'] for s in kept], ['waste', 'duct'])  # 排废保留

    def test_handover_held_until_witnessed_full_replacement(self):
        # 两种排列首尾互换，4 mL 排废后来源仍不一致，接管被扣住。
        for batch, seq in [('A', 1), ('B', 4), ('C', 7), ('N', 10)]:
            self.mix(batch, 0, seq)
        reg = self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)],
                                         [portion('C', 2), portion('B', 2), portion('A', 2)]],
                               0, 13, receipt='handover-slip')
        self.assertTrue(reg['pending'])
        waste = self.stroke('stroke-waste', 2, 1, hose='H1', batch='N', interval=[1, 2], input=4,
                            waste='废浆桶', witness='班组见证', receipt='stroke-w1')
        self.assertEqual(waste['category'], 'ok', waste)
        self.assertIsNone(waste['exits'])  # 来源待核
        self.assertTrue(waste['pending'])
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')],
                                              [portion('A', '2'), portion('N', '4')]])
        held = self.stroke('stroke-2', 3, 1, hose='H1', batch='N', interval=[2, 3], input=3,
                           duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r2')
        self.assertEqual((held['category'], held['reason']), ('refused', 'hose_source_unverified'), held)
        self.assertEqual(self.shares('D1'), {})
        flush = self.stroke('stroke-flush', 4, 1, hose='H1', batch='N', interval=[3, 4], input=2,
                            waste='废浆桶', witness='班组见证', receipt='stroke-w2')
        self.assertEqual(flush['category'], 'ok', flush)
        self.assertIsNone(flush['exits'])
        self.assertEqual(self.content('H1'), [[portion('N', '6')]])  # 全管置换完成
        third = self.stroke('stroke-3', 5, 1, hose='H1', batch='N', interval=[4, 5], input=3,
                            duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r3')
        self.assertEqual(third['category'], 'ok', third)
        self.assertEqual(third['exits'], [portion('N', '3')])
        self.assertEqual(self.shares('D1'), {'N': '3'})
        wastes = [s for s in self.strokes('H1') if s['destination']['kind'] == 'waste']
        self.assertEqual(len(wastes), 2)  # 已发生的排废全部保留

    def test_overstroke_flushes_inlet_batch(self):
        # 推量超过管内容积时，新进的浆在同一笔行程出管。
        for batch, seq in [('A', 1), ('B', 4), ('C', 7), ('N', 10)]:
            self.mix(batch, 0, seq)
        self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)]], 0, 13)
        waste = self.stroke('stroke-waste', 2, 1, hose='H1', batch='N', interval=[1, 2], input=8,
                            waste='废浆桶', witness='班组见证', receipt='stroke-w1')
        self.assertEqual(waste['category'], 'ok', waste)
        self.assertEqual(waste['exits'], [portion('A', '2'), portion('B', '2'),
                                          portion('C', '2'), portion('N', '2')])
        self.assertEqual(self.content('H1'), [[portion('N', '6')]])

    def test_repeated_batch_segments_merge_on_intake(self):
        # 同一批次在管内可成多段；入孔按批归并记账，出管顺序仍如实保留。
        for batch, seq in [('A', 1), ('B', 4), ('N', 7)]:
            self.mix(batch, 0, seq)
        self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('A', 2)]], 0, 10)
        stroke = self.stroke('stroke-1', 2, 1, hose='H1', batch='N', interval=[1, 2], input=5,
                             duct='D1', work='w1', pressure=2, outlets={}, receipt='stroke-r1')
        self.assertEqual(stroke['category'], 'ok', stroke)
        self.assertEqual(stroke['exits'], [portion('A', '2'), portion('B', '2'), portion('A', '1')])
        self.assertEqual(stroke['batches'], ['A', 'B'])
        self.assertEqual(self.shares('D1'), {'A': '3', 'B': '2'})
        self.assertEqual(self.content('H1'), [[portion('A', '1'), portion('N', '5')]])

    def test_hose_fed_duct_maturity_gates_release_precheck(self):
        self.mix('E', 0, 1, expansion=1)
        self.mix('A', 0, 4)
        self.mix('B', 0, 7)
        load = self.send('support load', 'load-beam', 0, 20, stage='S1', column='beam',
                         action='add', value=40, receipt='weighed-beam')
        self.assertEqual(load['category'], 'ok', load)
        seen = self.send('support observe', 'observe-0', 0, 21, stage='S1', reactions={'A': 20, 'B': 20})
        self.assertEqual(seen['status'], 'ok', seen)
        early = self.send('grout inject', 'inject-e', 2, 1, duct='D2', work='w1', batch='E',
                          interval=[1, 2], input=3, pressure=2, outlets={}, receipt='inject-e1')
        self.assertEqual(early['category'], 'ok', early)
        self.assertEqual(self.shares('D2'), {'E': '3'})
        self.mix('C', 3, 1)  # 缺膨胀试样
        self.enroll_hose('H1', 6, [[portion('A', 2), portion('B', 2), portion('C', 2)],
                                   [portion('B', 2), portion('A', 2), portion('C', 2)]],
                         3, 4, receipt='handover-slip')
        self.mix('N', 6, 1, expansion=1)
        waste = self.stroke('stroke-waste', 7, 1, hose='H1', batch='N', interval=[6, 7], start_seq=2,
                            input=4, waste='废浆桶', witness='班组见证', receipt='stroke-w1')
        self.assertEqual(waste['category'], 'ok', waste)
        self.assertEqual(self.content('H1'), [[portion('C', '2'), portion('N', '4')]])
        stroke = self.stroke('stroke-1', 8, 1, hose='H1', batch='N', interval=[7, 8], input=3,
                             duct='D2', work='w1', pressure=2,
                             outlets={'last': {'volume': 2, 'flow': 4}}, receipt='stroke-r1')
        self.assertEqual(stroke['category'], 'ok', stroke)
        self.assertEqual(stroke['exits'], [portion('C', '2'), portion('N', '1')])
        # 全孔混合口径：入孔 6 mL 后实排 2 mL，留置 E 2、C 4/3、N 2/3。
        self.assertEqual(self.shares('D2'), {'E': '2', 'C': '4/3', 'N': '2/3'})
        self.assertEqual(self.chain('D2'), '2')
        done = self.send('grout finish', 'finish-d2', 8, 2, duct='D2')
        self.assertEqual((done['category'], done['state']), ('ok', 'filled'), done)
        # 此时 C 龄期 5 分钟、N 龄期 2 分钟；C 缺膨胀证据，挡住卸架预核。
        plan = self.send('support transfer plan', 'plan-1', 8, 3, stage='S1', support='B')
        self.assertEqual((plan['category'], plan['reason']), ('refused', 'stage_gates_unsatisfied'), plan)
        gate = plan['gates']['duct:D2']
        self.assertEqual(gate['status'], 'evidence_incomplete')
        share_c = next(s for s in gate['shares'] if s['batch'] == 'C')
        self.assertIn('expansion_evidence_missing', share_c['reasons'])
        supply = self.send('grout specimen', 'expansion-c', 12, 1, batch='C',
                           specimen='C-expansion', kind='expansion', value=1)
        self.assertEqual(supply['category'], 'ok', supply)
        again = self.send('support transfer plan', 'plan-2', 12, 2, stage='S1', support='B')
        self.assertEqual((again['category'], again['reason']), ('refused', 'stage_gates_unsatisfied'), again)
        self.assertEqual(again['gates']['duct:D2']['status'], 'pending_maturity')  # 须等到第 13 分钟
        before = query.query(self.db, 'grout', 'D2')
        final = self.send('support transfer plan', 'plan-3', 13, 1, stage='S1', support='B')
        self.assertEqual((final['category'], final['state']), ('ok', 'valid'), final)
        self.assertEqual(final['gates']['duct:D2']['status'], 'mature')
        after = query.query(self.db, 'grout', 'D2')
        # 补试样与再次申请保留已成立的充填、批次份额及排出记录。
        retained = lambda view: {s['batch']: s['volume'] for s in view['duct']['shares']}
        self.assertEqual(retained(after), retained(before))
        self.assertEqual(retained(after), {'E': '2', 'C': '4/3', 'N': '2/3'})
        self.assertEqual(after['outflows'], before['outflows'])
        self.assertEqual(after['injections'], before['injections'])
        outflow = {o['batch']: o['volume'] for o in after['outflows']}
        self.assertEqual(outflow, {'E': '1', 'C': '2/3', 'N': '1/3'})


if __name__ == '__main__':
    unittest.main()
