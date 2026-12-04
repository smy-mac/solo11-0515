"""Named matrix joins and measured reaction comparison."""
from fractions import Fraction
from itertools import combinations

from .storage import linked, name, q, receipt, require, sample_order

CHECK_MAX_COLUMNS = 4
CHECK_STRATEGY = 'decisive_then_width_then_order'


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
    calc_reactions = calculation.get('reactions', {})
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
        if s in calc_reactions:
            deviations[s] = abs(value-q(calc_reactions[s]))
            if deviations[s] > q(stage['tolerance']):
                outside.append(f'reaction_deviation:{s}')
    if outside:
        result['status'] = 'outside'
        result['reasons'].extend(outside)
    result['deviations'] = deviations
    return result


def stage_for(l, p):
    return l.need('construction_stage', p['stage'])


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


# ---------------------------------------------------------------------------
# 临载查核：用同一组非负漏记量同时解释全部在位支承的反力差
#
# 变量 d_c 为查核列 c 上未入账的临载量（N，精确有理数）。查核开列时给出每列
# 非负可行区间 [lo, hi]；点秤回执给出该列实测总重与查核基线账面量之差，作为
# d_c 的等值约束。所有支承沿用 stage.tolerance 的偏差容许量。可行域是箱约束与
# 容差板约束的交（有界凸多胞体，变量至多 4 个），这里用精确分数高斯消元枚举
# 活动约束交点（顶点），从而得到每列上下界、两组以上复算解释与无解诊断。
# ---------------------------------------------------------------------------

def _linear_solve(matrix, rhs):
    """Solve an n×n rational system exactly; return None when singular."""
    n = len(rhs)
    aug = [[Fraction(x) for x in row] + [Fraction(y)] for row, y in zip(matrix, rhs)]
    for col in range(n):
        pivot = next((r for r in range(col, n) if aug[r][col] != 0), None)
        if pivot is None:
            return None
        aug[col], aug[pivot] = aug[pivot], aug[col]
        pivot_value = aug[col][col]
        aug[col] = [x / pivot_value for x in aug[col]]
        for r in range(n):
            if r == col:
                continue
            factor = aug[r][col]
            if factor:
                aug[r] = [x - factor * y for x, y in zip(aug[r], aug[col])]
    return tuple(aug[i][n] for i in range(n))


def _feasible_vertices(constraints, n):
    """Enumerate vertices of {d : A d <= b} by trying every n-active-set."""
    vertices = set()
    if len(constraints) < n:
        return vertices
    for combo in combinations(range(len(constraints)), n):
        point = _linear_solve([constraints[i][0] for i in combo],
                              [constraints[i][1] for i in combo])
        if point is None:
            continue
        if all(sum(a[j] * point[j] for j in range(n)) <= b for a, b in constraints):
            vertices.add(point)
    return vertices


def solve_check_model(*, columns, declared, matrix_rows, supports, observed, baseline,
                      tolerance, pins):
    """Build and solve the shared explanation model.

    ``declared`` maps each column to its original (lo, hi) Fraction interval;
    ``pins`` maps a column to the list of exact accepted weighing deltas.
    Returns an internal Fraction-rich result (see render_conclusion).
    """
    n = len(columns)
    tau = Fraction(tolerance)
    delta = {s: Fraction(observed[s]) - Fraction(baseline[s]) for s in supports}

    low, high = {}, {}
    for c in columns:
        lo, hi = Fraction(declared[c][0]), Fraction(declared[c][1])
        for value in pins.get(c, ()):
            value = Fraction(value)
            lo, hi = max(lo, value), min(hi, value)
        low[c], high[c] = lo, hi

    constraints = []
    for j, c in enumerate(columns):
        unit = [Fraction(0)] * n
        unit[j] = Fraction(1)
        constraints.append((unit, high[c]))                 # d_c <= hi
        constraints.append(([-x for x in unit], -low[c]))   # -d_c <= -lo

    for s in supports:
        coef = [Fraction(matrix_rows[s][c]) for c in columns]
        gap = delta[s]
        constraints.append((coef, gap + tau))               # A d <= delta + tol
        constraints.append(([-x for x in coef], tau - gap))  # -A d <= tol - delta

    points = _feasible_vertices(constraints, n)
    if not points:
        unexplainable = []
        box_rows = constraints[:2 * n]
        for s in supports:
            coef = [Fraction(matrix_rows[s][c]) for c in columns]
            gap = delta[s]
            sub = list(box_rows)
            sub.append((coef, gap + tau))
            sub.append(([-x for x in coef], tau - gap))
            if not _feasible_vertices(sub, n):
                unexplainable.append(s)
        return {'status': 'no_solution', 'delta': delta, 'unexplainable': unexplainable,
                'ranges': None, 'total': None, 'points': [], 'witnesses': []}

    ranges = {c: (min(p[j] for p in points), max(p[j] for p in points))
              for j, c in enumerate(columns)}
    total = (min(sum(p) for p in points), max(sum(p) for p in points))
    status = 'unique' if all(lo == hi for lo, hi in ranges.values()) else 'multiple'

    ordered = sorted(points)
    if status == 'multiple':
        chosen = []
        for j, c in enumerate(columns):
            if ranges[c][0] < ranges[c][1]:
                for point in (min(ordered, key=lambda p, j=j: p[j]),
                             max(ordered, key=lambda p, j=j: p[j])):
                    if point not in chosen:
                        chosen.append(point)
        for point in (min(ordered, key=sum), max(ordered, key=sum)):
            if point not in chosen:
                chosen.append(point)
    else:
        chosen = [ordered[0]]

    witnesses = []
    for point in chosen:
        amounts = {c: point[j] for j, c in enumerate(columns)}
        predicted, residual = {}, {}
        for s in supports:
            predicted[s] = (Fraction(baseline[s])
                            + sum(Fraction(matrix_rows[s][c]) * amounts[c] for c in columns))
            residual[s] = Fraction(observed[s]) - predicted[s]
        witnesses.append({'amounts': amounts, 'predicted': predicted, 'residual': residual})

    return {'status': status, 'delta': delta, 'unexplainable': [], 'ranges': ranges,
            'total': total, 'points': sorted(points), 'witnesses': witnesses}


def render_conclusion(model, tolerance):
    """JSON-safe conclusion with canonical exact rational text."""
    tolerance = str(Fraction(tolerance))
    discrepancy = {s: str(v) for s, v in model['delta'].items()}
    if model['status'] == 'no_solution':
        return {'status': 'no_solution', 'tolerance': tolerance, 'discrepancy': discrepancy,
                'diagnostics': {'unexplainable_supports': model['unexplainable']}}
    return {
        'status': model['status'],
        'strategy': CHECK_STRATEGY,
        'tolerance': tolerance,
        'discrepancy': discrepancy,
        'columns': {c: {'lower': str(lo), 'upper': str(hi)}
                    for c, (lo, hi) in model['ranges'].items()},
        'total_missing': {'lower': str(model['total'][0]), 'upper': str(model['total'][1])},
        'vertex_count': len(model['points']),
        'witnesses': [
            {'amounts': {c: str(v) for c, v in w['amounts'].items()},
             'predicted_reactions': {s: str(v) for s, v in w['predicted'].items()},
             'residual': {s: str(v) for s, v in w['residual'].items()}}
            for w in model['witnesses']],
    }


def recommend_check(*, columns, declared, weighable, model, pins, matrix_rows, supports,
                    observed, baseline, tolerance):
    """Pick one weighable column whose weight still varies across explanations.

    Default policy ``decisive_then_width_then_order``:
    1. prefer a column for which some exact point-scale reading would make the
       whole shared model unique (one station can settle responsibility);
    2. then prefer the widest still-open feasible interval;
    3. then the check's declared column order (deterministic tie-break).
    Every fact is recomputed from the current feasible model and the current
    station's weighable set — sample column names are never treated as rules.
    """
    candidates = []
    for index, c in enumerate(columns):
        if c not in weighable:
            continue
        if model['status'] == 'no_solution':
            lo, hi = declared[c]
            info = {'column': c, 'order': index, 'variable': False, 'decisive': False,
                    'lower': str(lo), 'upper': str(hi), 'width': str(hi - lo)}
            candidates.append(info)
            continue
        lo, hi = model['ranges'][c]
        variable = lo < hi
        decisive = False
        decisive_readings = []
        if variable:
            j = columns.index(c)
            for value in {p[j] for p in model['points']}:
                trial_pins = {k: list(vs) for k, vs in pins.items()}
                trial_pins[c] = [*trial_pins.get(c, ()), value]
                trial = solve_check_model(columns=columns, declared=declared,
                                          matrix_rows=matrix_rows, supports=supports,
                                          observed=observed, baseline=baseline,
                                          tolerance=tolerance, pins=trial_pins)
                if trial['status'] == 'unique':
                    decisive = True
                    decisive_readings.append(str(value))
        candidates.append({'column': c, 'order': index, 'variable': variable,
                           'decisive': decisive,
                           'decisive_readings': sorted(set(decisive_readings), key=Fraction),
                           'lower': str(lo), 'upper': str(hi), 'width': str(hi - lo)})
    variable_candidates = [c for c in candidates if c['variable']]
    if not variable_candidates:
        return {'strategy': CHECK_STRATEGY, 'weighable': list(weighable), 'recommended': None,
                'reason': '本次可称列在当前可行解释中均已唯一确定，没有值得占用点秤工位的变化列。',
                'candidates': candidates}
    chosen = min(variable_candidates,
                 key=lambda c: (0 if c['decisive'] else 1,
                                -Fraction(c['width']), c['order']))
    c = chosen['column']
    if chosen['decisive']:
        readings = '、'.join(chosen['decisive_readings'][:4])
        reason = (f'按默认取舍 {CHECK_STRATEGY}：{c} 在当前可行解释中的漏记量为 '
                  f'[{chosen["lower"]}, {chosen["upper"]}] N（宽度 {chosen["width"]} N），'
                  f'且存在可一次定责的点秤读数（如 {readings} N），称该列后其余列将随之唯一；'
                  f'优先于仅能收窄区间的列，同分时按区间宽度与查核列次序确定。')
    else:
        reason = (f'本次点秤工位只可称 {", ".join(weighable)}；{c} 是其中仍随可行解释变化的列'
                  f'（漏记量 [{chosen["lower"]}, {chosen["upper"]}] N，宽度 {chosen["width"]} N），'
                  f'称量该列能把共享模型收窄到新的区间，为后续定责或排除堆位提供证据，故先称 {c}。')
    return {'strategy': CHECK_STRATEGY, 'weighable': list(weighable), 'recommended': c,
            'reason': reason,
            'selection': {'first': 'one_receipt_can_unique', 'second': 'feasible_width_desc',
                          'third': 'check_column_order'},
            'candidates': candidates}


def baseline_review(l, stage):
    """Validate the pinned reaction baseline; return blockers that forbid attribution."""
    supports = present(l, stage)
    calc = calculate(l, stage, supports)
    obs = stage.get('observation')
    comp = compare(l, stage, calc, obs)
    blockers = []
    for reason in calc.get('reasons', []):
        if reason in ('missing_matrix', 'matrix_version_conflict'):
            blockers.append({'reason': reason})
        elif reason == 'missing_matrix_input':
            blockers.append({'reason': 'missing_matrix_input', 'missing': calc.get('missing', [])})
    if not obs:
        blockers.append({'reason': 'missing_current_observation'})
    elif 'stale_observation' in comp.get('reasons', []):
        blockers.append({'reason': 'stale_observation', 'observation': obs['id'],
                         'expected_signature': signature(stage, calc),
                         'observation_signature': obs.get('signature')})
    if 'incomplete_reaction_coverage' in comp.get('reasons', []):
        blockers.append({'reason': 'incomplete_reaction_coverage',
                         'present': list(supports),
                         'covered': sorted(obs['reactions']) if obs else []})
    matrix = (l.get('matrix_version', f'{stage["id"]}/{calc["matrix"]}')
              if calc.get('matrix') else None)
    return supports, calc, comp, blockers, matrix


def _parse_columns_spec(spec):
    require(isinstance(spec, dict) and 1 <= len(spec) <= CHECK_MAX_COLUMNS,
            'check_requires_1_to_4_columns')
    columns, declared = [], {}
    for raw_name, interval in spec.items():
        c = name(raw_name)
        if isinstance(interval, (list, tuple)):
            require(len(interval) == 2, 'check_interval_requires_pair', column=c)
            lo, hi = q(interval[0], 0), q(interval[1], 0)
        else:
            lo, hi = Fraction(0), q(interval, 0)
        require(lo <= hi, 'reversed_check_interval', column=c)
        columns.append(c)
        declared[c] = (lo, hi)
    return columns, declared


def _baseline_context(check, matrix):
    baseline = check['baseline']
    return dict(columns=list(check['columns']),
                declared={c: (q(check['bounds'][c][0]), q(check['bounds'][c][1]))
                          for c in check['columns']},
                matrix_rows=matrix['rows'],
                supports=list(baseline['present']),
                observed={s: q(v) for s, v in baseline['observed_reactions'].items()},
                baseline={s: q(v) for s, v in baseline['baseline_reactions'].items()},
                tolerance=q(baseline['tolerance']))


def check_open(l, p):
    stage = stage_for(l, p)
    require(stage['state'] != 'closed', 'stage_closed')
    cid = name(p.get('check') or p['request'])
    require(l.get('load_check', cid) is None, 'duplicate_load_check', check=cid)
    columns, declared = _parse_columns_spec(p.get('columns'))
    unknown = [c for c in columns if c not in stage['temporary']]
    require(not unknown, 'check_column_not_temporary', columns=unknown)
    weighable = p.get('weighable', columns)
    require(isinstance(weighable, list) and weighable, 'check_weighable_required')
    weighable = [name(c) for c in weighable]
    require(len(set(weighable)) == len(weighable), 'duplicate_weighable_column')
    require(set(weighable) <= set(columns), 'weighable_not_in_check_columns')

    supports, calc, _comp, blockers, matrix = baseline_review(l, stage)
    if blockers:
        return {'category': 'refused', 'reason': 'check_baseline_not_ready', 'check': cid,
                'stage': stage['id'], 'blockers': blockers}

    obs = stage['observation']
    tau = q(stage['tolerance'])
    observed = {s: q(obs['reactions'][s]) for s in supports}
    baseline_reactions = {s: q(calc['reactions'][s]) for s in supports}
    model = solve_check_model(columns=columns, declared=declared, matrix_rows=matrix['rows'],
                              supports=list(supports), observed=observed,
                              baseline=baseline_reactions, tolerance=tau, pins={})
    conclusion = render_conclusion(model, tau)
    recommendation = recommend_check(columns=columns, declared=declared, weighable=weighable,
                                     model=model, pins={}, matrix_rows=matrix['rows'],
                                     supports=list(supports), observed=observed,
                                     baseline=baseline_reactions, tolerance=tau)
    check = {
        'id': cid, 'stage': stage['id'], 'request': l.request,
        'opened': {'minute': p['minute'], 'seq': p['seq']},
        'columns': columns,
        'bounds': {c: [str(declared[c][0]), str(declared[c][1])] for c in columns},
        'weighable': weighable, 'strategy': CHECK_STRATEGY, 'state': 'open',
        'baseline': {
            'stage_version': stage['version'],
            'source': stage.get('source'), 'source_time': stage.get('source_time'),
            'matrix': calc['matrix'], 'matrix_version': calc['matrix_version'],
            'present': dict(supports),
            'force_evidence': dict(calc.get('force_evidence', {})),
            'observation': obs['id'],
            'observation_sample': [obs['sample'], obs.get('sample_seq', obs['seq'])],
            'observation_signature': obs.get('signature'),
            'tolerance': str(tau),
            'loads': {c: str(q(stage['loads'].get(c, '0'))) for c in stage.get('temporary', [])},
            'baseline_reactions': {s: str(v) for s, v in baseline_reactions.items()},
            'observed_reactions': {s: str(v) for s, v in observed.items()},
        },
        'accepted': [], 'conflicts': [],
        'conclusion': conclusion, 'recommendation': recommendation,
    }
    l.put('load_check', cid, check, new=True)
    return {'check': cid, 'stage': stage['id'], 'state': 'open',
            'baseline': check['baseline'], 'conclusion': conclusion,
            'recommendation': recommendation}


def check_weigh(l, p):
    cid = name(p['check'])
    check = l.need('load_check', cid)
    stage = l.need('construction_stage', check['stage'])
    require(stage['state'] != 'closed', 'stage_closed')
    receipt(p)
    col = name(p['column'])
    require(col in check['columns'], 'column_not_in_check', column=col)
    if p.get('stage') is not None:
        require(name(p['stage']) == check['stage'], 'check_stage_mismatch')

    baseline = check['baseline']
    if (stage.get('source') != baseline.get('source')
            or stage.get('source_time') != baseline.get('source_time')):
        # 基线之后正常临载入口动过荷载（哪怕加后又撤回）：旧查核冻结，只可回看。
        check['state'] = 'frozen_load_changed'
        check['drift'] = {
            'baseline_source': baseline.get('source'), 'current_source': stage.get('source'),
            'baseline_source_time': baseline.get('source_time'),
            'current_source_time': stage.get('source_time'),
            'attempted_at': [p['minute'], p['seq']]}
        l.put('load_check', cid, check)
        return {'category': 'refused', 'reason': 'check_baseline_load_changed', 'check': cid,
                'state': check['state'], 'drift': check['drift'],
                'conclusion': check.get('conclusion')}

    receipt_id = p['receipt']
    prior = next((r for r in linked(l, 'load_check_receipt', 'check', cid)
                  if r.get('receipt') == receipt_id), None)
    if prior is not None:
        return {'check': cid, 'accepted': prior['status'] == 'accepted', 'replayed': True,
                'receipt': receipt_id, 'receipt_record': prior,
                'conclusion': check['conclusion'], 'recommendation': check.get('recommendation')}

    weight = q(p['weight'], 0)
    book = q(baseline['loads'][col])
    delta = weight - book
    matrix = l.need('matrix_version', f'{check["stage"]}/{baseline["matrix"]}')
    ctx = _baseline_context(check, matrix)
    pins = {}
    for item in check['accepted']:
        pins.setdefault(item['column'], []).append(q(item['delta']))
    trial_pins = {k: list(vs) for k, vs in pins.items()}
    trial_pins[col] = [*trial_pins.get(col, ()), delta]
    model = solve_check_model(**ctx, pins=trial_pins)

    record = dict(id=l.request, check=cid, stage=check['stage'], kind='scale_point',
                 receipt=receipt_id, column=col, weight=str(weight), book=str(book),
                 delta=str(delta), sample=p.get('sample', p['minute']),
                 sample_seq=p.get('sample_seq', p['seq']),
                 minute=p['minute'], seq=p['seq'], version=stage['version'])

    if model['status'] == 'no_solution':
        record.update(status='conflict',
                      reason='weighing_inconsistent_with_accepted_evidence',
                      current_conclusion=check.get('conclusion'))
        l.put('load_check_receipt', l.request, record, new=True)
        check['conflicts'].append({k: record[k] for k in
                                   ('id', 'receipt', 'column', 'weight', 'book', 'delta',
                                    'minute', 'seq', 'status', 'reason')})
        l.put('load_check', cid, check)
        return {'check': cid, 'accepted': False, 'conflict': True,
                'reason': 'weighing_conflicts_with_accepted_evidence',
                'receipt': receipt_id, 'receipt_record': record,
                'conclusion': check['conclusion'],
                'recommendation': check.get('recommendation')}

    conclusion = render_conclusion(model, ctx['tolerance'])
    if p.get('weighable') is not None:
        next_weighable = [name(c) for c in p['weighable']]
        require(next_weighable and set(next_weighable) <= set(check['columns']),
                'weighable_not_in_check_columns')
        check['weighable'] = next_weighable
    record.update(status='accepted', conclusion=conclusion)
    l.put('load_check_receipt', l.request, record, new=True)
    check['accepted'].append({k: record[k] for k in
                              ('id', 'receipt', 'column', 'weight', 'book', 'delta',
                               'minute', 'seq', 'status')})
    check['conclusion'] = conclusion
    check['recommendation'] = recommend_check(
        columns=ctx['columns'], declared=ctx['declared'], weighable=check['weighable'],
        model=model, pins=trial_pins, matrix_rows=ctx['matrix_rows'], supports=ctx['supports'],
        observed=ctx['observed'], baseline=ctx['baseline'], tolerance=ctx['tolerance'])
    check['state'] = 'open'
    l.put('load_check', cid, check)
    return {'check': cid, 'accepted': True, 'receipt': receipt_id, 'receipt_record': record,
            'conclusion': conclusion, 'recommendation': check['recommendation']}


def check_view(l, check, stage=None):
    """Stored check plus live baseline-drift annotation and named receipts."""
    stage = stage or l.need('construction_stage', check['stage'])
    baseline = check['baseline']
    drifted = (stage.get('source') != baseline.get('source')
               or stage.get('source_time') != baseline.get('source_time'))
    return {**check, 'baseline_current': not drifted, 'current_source': stage.get('source'),
            'receipts': linked(l, 'load_check_receipt', 'check', check['id'])}


def checks_for_stage(l, stage):
    return [check_view(l, doc, stage) for doc in linked(l, 'load_check', 'stage', stage['id'])]
