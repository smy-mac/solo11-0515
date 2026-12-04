"""Release permissions and irreversible witnessed changes in presence."""
from . import filling, reactions, turnover
from .storage import linked, minute, name, q, receipt, require, window


def gates(l, stage, at):
    findings = {}
    for t, limits in stage['tendons'].items():
        lock = l.need('tendon', t).get('lock')
        findings['tendon:'+t] = dict(ok=bool(lock and window(q(lock['T']), limits)),
                                     evidence=lock['id'] if lock else None, T=lock['T'] if lock else None)
    for d in stage['ducts']:
        s = filling.status(l, l.need('duct', d), at)
        findings['duct:'+d] = dict(ok=s['maturity'] == 'mature', status=s['maturity'],
                                  evidence=s.get('finish'), shares=s['shares'])
    return findings


def gate_stamp(l, stage):
    ducts = [l.need('duct', d) for d in stage['ducts']]
    batches = {s['batch'] for d in ducts for s in filling.shares(l, d)}
    return [[d.get('finish', {}).get('id') for d in ducts],
            [r['id'] for r in l.all('grout_specimen') if r['batch'] in batches and r['kind'] == 'expansion']]


def stamp(l, stage, calc):
    obs = stage['observation']
    return [reactions.signature(stage, calc), obs['id'] if obs else None, gate_stamp(l, stage)]


def plan_state(l, stage, plan):
    if any(r.get('plan') == plan['id'] for r in linked(l, 'release_step', 'stage', stage['id'])):
        return 'executed'
    calc = reactions.calculate(l, stage, reactions.present(l, stage))
    return 'valid' if stage['state'] == 'open' and plan['stamp'] == stamp(l, stage, calc) else 'invalid'


def plan(l, p):
    stage = reactions.stage_for(l, p)
    require(stage['state'] == 'open', 'stage_paused_or_closed')
    s = name(p['support'])
    present = reactions.present(l, stage)
    next_support = next((key for key in stage['order'] if key in present), None)
    require(s in present and s == next_support, 'release_order')
    calc = reactions.calculate(l, stage, present)
    current = reactions.compare(l, stage, calc, stage['observation'])
    require(current['status'] == 'ok', 'current_reactions_unverified', current=current)
    target = reactions.calculate(l, stage, {k:g for k,g in present.items() if k != s})
    require(target['status'] == 'ok', 'target_reactions_unacceptable', target=target)
    checks = gates(l, stage, p['minute'])
    require(all(v['ok'] for v in checks.values()), 'stage_gates_unsatisfied', gates=checks)
    row = dict(id=l.request, stage=stage['id'], support=s, generation=present[s], stamp=stamp(l, stage, calc),
               target=target, current=current, gates=checks, version=stage['version'])
    l.put('transfer_plan', l.request, row, new=True)
    return {**row, 'state': 'valid'}


def witness(p):
    receipt(p)
    name(p['witness'])


def confirm(l, p):
    stage = reactions.stage_for(l, p)
    witness(p)
    s = name(p['support'])
    key = f'{stage["id"]}/{s}'
    presence = l.need('support_presence', key)
    generation = minute(p['generation'])
    require(presence['present'] and generation == presence['generation'], 'release_generation_not_present')
    reasons = []
    planned = l.get('transfer_plan', p.get('plan'))
    matching = planned and (planned['stage'], planned['support'], planned['generation']) == (stage['id'],s,generation)
    if not matching:
        reasons.append('release_without_plan')
    elif plan_state(l, stage, planned) != 'valid':
        reasons.append('release_plan_invalidated')
    if stage['state'] != 'open':
        reasons.append('release_outside_open_stage')
    prior_anomaly = stage['anomaly']
    presence.update(present=False, release=l.request)
    returned_unit = turnover.release_unit(l, presence, stage, s, generation,
                                          l.request, p['receipt'])
    l.put('support_presence', key, presence)
    stage.update(source=l.request, source_time=[p['minute'], p['seq']], observation=None)
    # Partial or misplaced reports still belong to the witnessed receipt.
    actual = p.get('reactions', {})
    current = reactions.present(l, stage)
    if set(actual) - set(current):
        reasons.append('reading_for_absent_support')
    if set(p.get('displacements', {})) - set(stage['weights']):
        reasons.append('unknown_displacement_beam')
    p = {**p, 'reactions': {k:v for k,v in actual.items() if k in current},
         'displacements': {k:v for k,v in p.get('displacements', {}).items() if k in stage['weights']}, 'replaces': None}
    comparison = reactions.record(l, p, stage, after_release=True)
    reasons.extend(comparison['reasons'])
    if reasons:
        stage.update(state='paused', anomaly=l.request)
    reactions.save(l, stage)
    row = dict(id=l.request, stage=stage['id'], support=s, generation=generation, present=current,
               unit=returned_unit,
               plan=planned['id'] if matching else None, receipt=p['receipt'], witness=p['witness'],
               status='released_with_anomaly' if reasons else 'released', reasons=reasons,
               comparison=comparison, prior_anomaly=prior_anomaly, version=stage['version'])
    l.put('release_step', l.request, row, new=True)
    return {**row, 'state': stage['state']}


def reinstall(l, p):
    stage = reactions.stage_for(l, p)
    witness(p)
    s = name(p['support'])
    key = f'{stage["id"]}/{s}'
    row = l.need('support_presence', key)
    require(stage['state'] != 'closed' and not row['present'] and minute(p['generation']) == row['generation'],
            'reinstall_requires_absent_generation')
    unit_id = turnover.verify_reinstall(l, p, stage, row)
    new_generation = row['generation'] + 1
    row.update(present=True, generation=new_generation, installation=l.request)
    if unit_id:
        row['unit'] = unit_id
    l.put('support_presence', key, row)
    if unit_id:
        turnover.mark_installed(l, p['dispatch'], unit_id, stage['id'], s,
                                new_generation, l.request)
    stage.update(source=l.request, source_time=[p['minute'], p['seq']], observation=None)
    reactions.save(l, stage)
    return {**row, 'state': stage['state'], 'version': stage['version'], 'unit': unit_id}


def reconcile(l, p):
    stage = reactions.stage_for(l, p)
    require(stage['state'] != 'closed', 'stage_closed')
    prior = stage['anomaly']
    if prior:
        require(p.get('anomaly') == prior, 'anomaly_reference_required')
    require(p.get('reactions'), 'new_reaction_readings_required')
    result = reactions.record(l, p, stage)
    if result['status'] != 'ok':
        return {**result, 'category': 'refused', 'reason': 'reconciliation_failed', 'state': stage['state']}
    stage.update(state='open', anomaly=None)
    reactions.save(l, stage)
    return {**result, 'state': 'open', 'resolved': prior}


def close(l, p):
    stage = reactions.stage_for(l, p)
    require(stage['state'] == 'open', 'stage_paused_or_closed')
    supports = reactions.present(l, stage)
    checks = gates(l, stage, p['minute'])
    require(all(v['ok'] for v in checks.values()), 'stage_gates_unsatisfied', gates=checks, present=supports)
    require(set(supports) == set(stage['target']), 'stage_target_not_present', present=supports)
    current = reactions.compare(l, stage, reactions.calculate(l, stage, supports), stage['observation'])
    require(current['status'] == 'ok', 'current_reactions_unverified', current=current)
    stage.update(state='closed', close=dict(id=l.request, current=current, gates=checks))
    reactions.save(l, stage)
    return {'state': 'closed', 'version': stage['version'], 'current': current, 'gates': checks}
