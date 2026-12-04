"""Named matrix joins and measured reaction comparison."""
from .storage import linked, name, q, receipt, require, sample_order


def present(l, stage):
    return {r['id']: r['generation'] for r in linked(l, 'support_presence', 'stage', stage['id']) if r['present']}


def capacity(l, stage, support):
    return q(l.need('support', f'{stage["id"]}/{support}')['capacity'])


def calculate(l, stage, supports):
    result = dict(status='unknown', reasons=[], version=stage['version'], supports=supports,
                  reactions={}, columns={}, force_evidence={})
    matrices = [m for m in linked(l, 'matrix_version', 'stage', stage['id']) if set(m['rows']) == set(supports)]
    if len(matrices) != 1:
        result['reasons'].append('missing_matrix' if not matrices else 'matrix_version_conflict')
        return result
    m = matrices[0]
    result.update(matrix=m['id'], matrix_version=m['version'])
    values = {k: q(v) for k,v in stage['loads'].items()}
    for t in stage['tendons']:
        lock = l.need('tendon', t).get('lock')
        if lock:
            values[t] = q(lock['T'])
            result['force_evidence'][t] = lock['id']
    result['columns'] = values
    missing = (set(stage['weights']) | set(stage['tendons'])) - set(values)
    if missing:
        result.update(reasons=['missing_matrix_input'], missing=sorted(missing))
        return result
    rs = {s: sum((q(coef)*values[col] for col,coef in row.items()), q(0)) for s,row in m['rows'].items()}
    result['reactions'] = rs
    if sum(rs.values()) != sum(v for k,v in values.items() if k not in stage['tendons']):
        raise ArithmeticError('reaction_conservation')
    for s, value in rs.items():
        if value < 0:
            result['reasons'].append(f'negative_reaction:{s}')
        elif value > capacity(l, stage, s):
            result['reasons'].append(f'over_capacity:{s}')
    result['status'] = 'outside' if result['reasons'] else 'ok'
    return result


def signature(stage, calculation):
    return [stage['source'], calculation['supports'], calculation.get('matrix_version'),
            calculation['force_evidence']]


def compare(l, stage, calculation, observation):
    result = {**calculation, 'reasons': list(calculation['reasons']), 'observation': observation}
    if not observation or observation['signature'] != signature(stage, calculation):
        result['reasons'].append('missing_current_observation' if not observation else 'stale_observation')
        result['status'] = 'unknown' if result['status'] == 'ok' else result['status']
        return result
    actual = observation['reactions']
    if set(actual) != set(calculation['supports']):
        result['reasons'].append('incomplete_reaction_coverage')
        if result['status'] == 'ok':
            result['status'] = 'unknown'
    outside = []
    deviations = {}
    for s, raw in actual.items():
        value = q(raw)
        if value < 0:
            outside.append(f'negative_observation:{s}')
        elif value > capacity(l, stage, s):
            outside.append(f'observation_over_capacity:{s}')
        if s in calculation['reactions']:
            deviations[s] = abs(value-q(calculation['reactions'][s]))
            if deviations[s] > q(stage['tolerance']):
                outside.append(f'reaction_deviation:{s}')
    if outside:
        result['status'] = 'outside'
        result['reasons'].extend(outside)
    result['deviations'] = deviations
    return result


def stage_for(l, p):
    return l.need('construction_stage', p['stage'])


def managed_columns(stage):
    managed = set()
    for definition in stage.get('transfers', []):
        managed.update(definition['managed'])
    return managed


def save(l, stage):
    l.put('construction_stage', stage['id'], stage)


def load(l, p):
    stage = stage_for(l, p)
    require(stage['state'] != 'closed', 'stage_closed')
    receipt(p)
    col, action = name(p['column']), p['action']
    value = q(p['value'], 0)
    loads = stage['loads']
    if col in stage['weights']:
        require(col not in loads and action == 'add' and value == q(stage['weights'][col]), 'invalid_beam_weight_event')
        loads[col] = value
    else:
        require(col in stage['temporary'] and action in ('add','remove') and value > 0, 'invalid_temporary_load_event')
        require(col not in managed_columns(stage), 'column_managed_by_transfer')
        balance = q(loads[col]) + (value if action == 'add' else -value)
        require(balance >= 0, 'load_not_present')
        loads[col] = balance
    row = dict(id=l.request, stage=stage['id'], column=col, action=action, value=value, loads=loads,
               version=stage['version'], receipt=p['receipt'], minute=p['minute'], seq=p['seq'])
    l.put('load_event', l.request, row, new=True)
    stage.update(source=l.request, source_time=[p['minute'], p['seq']])
    save(l, stage)
    return row


def record(l, p, stage, *, after_release=False):
    calc = calculate(l, stage, present(l, stage))
    stamp, sample_seq = sample_order(p)
    read = p.get('reactions', {})
    require(set(read) <= set(calc['supports']), 'reading_for_absent_support')
    displacements = p.get('displacements', {})
    require(set(displacements) <= set(stage['weights']), 'unknown_displacement_beam')
    source_time = stage.get('source_time', [0,0])
    locks = [l.need('anchor_slip', e) for e in calc['force_evidence'].values()]
    applicable = (stamp, sample_seq) >= max([tuple(source_time), *((r['minute'],r['seq']) for r in locks)])
    prior = stage['observation']
    replaces = p.get('replaces')
    if replaces:
        old = l.need('reaction_observation', replaces)
        require(old['stage'] == stage['id'] and stamp >= old['sample'], 'invalid_reaction_reference')
    if prior and not after_release:
        applicable = applicable and (stamp, sample_seq) >= (prior['sample'], prior.get('sample_seq', prior['seq']))
    row = dict(id=l.request, stage=stage['id'], sample=stamp, sample_seq=sample_seq, minute=p['minute'], seq=p['seq'],
               reactions={s:q(v) for s,v in read.items()}, displacements={s:q(v) for s,v in displacements.items()},
               replaces=replaces, signature=signature(stage, calc) if applicable else None, version=stage['version'])
    l.put('reaction_observation', l.request, row, new=True)
    result = compare(l, stage, calc, row)
    if applicable:
        stage['observation'] = row
        save(l, stage)
    return result


def observe(l, p):
    stage = stage_for(l, p)
    require(stage['state'] != 'closed', 'stage_closed')
    return record(l, p, stage)
