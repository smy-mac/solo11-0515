"""Validation and enrollment of immutable training definitions."""
from contextlib import closing
from .storage import Ledger, canonical, connect, minute, name, q, window


def positive(value):
    result = q(value, 0)
    if not result:
        raise ValueError('positive_quantity_required')
    return result


def bounds(values, minimum=0):
    a, b = (q(v, minimum) for v in values)
    if a > b:
        raise ValueError('reversed_bounds')
    return [a, b]


def unique(values):
    names = [name(v) for v in values]
    if len(set(names)) != len(names):
        raise ValueError('duplicate_identity')
    return names


def seed(path, data):
    d = canonical(data)
    scenario = name(d['scenario'])
    with closing(connect(path)) as db:
        db.execute('BEGIN IMMEDIATE')
        l = Ledger(db)
        if l.all('scenario'):
            raise ValueError('seed_requires_empty_database')
        l.put('scenario', scenario, {'id': scenario})
        for item in d.get('calibrations', []):
            key, jack, version = (name(item[k]) for k in ('id', 'jack', 'version'))
            start, end = map(minute, item['interval'])
            if start >= end or any(c['jack'] == jack and (c['version'] == version or
                    max(start, c['start']) < min(end, c['end'])) for c in l.all('jack_calibration')):
                raise ValueError('calibration_conflict')
            l.put('jack_calibration', key, dict(id=key, jack=jack, version=version,
                  start=start, end=end, k=positive(item['k']), b=q(item['b'])), new=True)
        for item in d.get('tendons', []):
            key, version = name(item['id']), name(item['version'])
            ends = {}
            if set(item['ends']) != {'L', 'R'}:
                raise ValueError('two_ends_required')
            for side, end in item['ends'].items():
                ends[side] = dict(anchor=name(end['anchor']), jack=name(end['jack']),
                                  slip=bounds(end['slip']), stiffness=positive(end['stiffness']),
                                  tolerance=q(end['tolerance'], 0))
            unique([e['anchor'] for e in ends.values()])
            cut, total = positive(item['cut']), positive(item['length'])
            cursor, segments = 0, []
            for segment in item['segments']:
                left, right = bounds(segment['interval'])
                r = positive(segment['r'])
                if left != cursor or left == right or left < cut < right or r > 1:
                    raise ValueError('invalid_tendon_geometry')
                segments.append(dict(interval=[left,right], area=positive(segment['area']),
                                     modulus=positive(segment['modulus']), r=r))
                cursor = right
            levels = [dict(L=bounds(s['L']), R=bounds(s['R']), difference=q(s['difference'], 0))
                      for s in item['levels']]
            if not (0 < cut < total == cursor and levels):
                raise ValueError('incomplete_tendon_definition')
            rule = dict(id=key, version=version, ends=ends, cut=cut, length=total,
                        segments=segments, levels=levels)
            l.put('rule_version', 'tendon:'+key, rule, new=True)
            l.put('tendon', key, {**rule, 'round': 1, 'state': 'pending_loading'}, new=True)
        for item in d.get('batch_rules', []):
            key = name(item['id'])
            rule = dict(id=key, version=name(item['version']), ratio=bounds(item['ratio']),
                        flow=bounds(item['flow']), expansion=bounds(item['expansion'], None),
                        life=minute(item['life']), maturity=minute(item['maturity']))
            if not rule['life']:
                raise ValueError('zero_batch_life')
            l.put('rule_version', 'batch:'+key, rule, new=True)
        for item in d.get('ducts', []):
            key = name(item['id'])
            tendon = item.get('tendon')
            if tendon:
                l.need('tendon', tendon)
            segments = [dict(id=name(s['id']), length=positive(s['length']), area=positive(s['area']))
                        for s in item['segments']]
            unique([s['id'] for s in segments])
            work = unique(item['work'])
            vents = unique([v['id'] for v in item['vents']])
            if not (work and vents and segments):
                raise ValueError('incomplete_duct_definition')
            rule = dict(id=key, tendon=tendon, version=name(item['version']), segments=segments,
                        volume=sum(s['length']*s['area']/1000 for s in segments), work=work,
                        pressure=bounds(item['pressure']), void_limit=q(item['void_limit'], 0), vents=vents)
            l.put('rule_version', 'duct:'+key, rule, new=True)
            l.put('duct', key, {**rule, 'state': 'empty', 'work_index': 0}, new=True)
            for v in item['vents']:
                l.put('vent', f'{key}/{v["id"]}', dict(id=v['id'], duct=key, minimum=positive(v['minimum']),
                      flow=bounds(v['flow']), gap=minute(v['gap']), chain='0', chain_evidence=[]), new=True)
        for item in d.get('stages', []):
            stage(l, item)
        owned_group_tendons = {}
        for item in d.get('tension_groups', []):
            enroll_group(l, item, owned_group_tendons)
        db.commit()
    return {'category': 'ok', 'scenario': scenario}


def stage(l, item):
    key, version = name(item['id']), name(item['version'])
    initial, target, order = (unique(item[k]) for k in ('initial', 'target', 'order'))
    capacities = {name(k): positive(v) for k, v in item['capacities'].items()}
    if set(initial) != set(capacities) or not target or set(order) != set(initial)-set(target):
        raise ValueError('invalid_support_sets')
    if not set(target) <= set(initial):
        raise ValueError('unknown_target_support')
    weights = {name(k): q(v, 0) for k, v in item['weights'].items()}
    temporary = unique(item['temporary'])
    gates = {name(k): bounds(v) for k, v in item.get('tendons', {}).items()}
    ducts = unique(item.get('ducts', []))
    unique([*weights, *temporary, *gates])
    for t in gates:
        l.need('tendon', t)
    for d in ducts:
        l.need('duct', d)
    rule = dict(id=key, version=version, initial=initial, target=target, order=order,
                weights=weights, temporary=temporary, tendons=gates, ducts=ducts,
                tolerance=q(item['tolerance'], 0))
    l.put('rule_version', 'stage:'+key, rule, new=True)
    l.put('construction_stage', key, {**rule, 'state': 'open', 'loads': dict.fromkeys(temporary, '0'),
          'observation': None, 'source': None, 'anomaly': None}, new=True)
    for s, capacity in capacities.items():
        ident = f'{key}/{s}'
        l.put('support', ident, dict(id=s, stage=key, capacity=capacity), new=True)
        l.put('support_presence', ident, dict(id=s, stage=key, generation=1, present=True), new=True)
    for b, weight in weights.items():
        l.put('beam', f'{key}/{b}', dict(id=b, stage=key, weight=weight), new=True)
    sets = set()
    for m in item['matrices']:
        rows = {s: {c: q(v) for c, v in row.items()} for s, row in m['rows'].items()}
        present = tuple(sorted(rows))
        columns = {*weights, *temporary, *gates}
        if not rows or not set(rows) <= set(initial) or present in sets or any(set(r) != columns for r in rows.values()):
            raise ValueError('matrix_dimensions_or_version_conflict')
        for c in columns:
            if sum(r[c] for r in rows.values()) != (0 if c in gates else 1):
                raise ValueError('matrix_column_conservation')
        sets.add(present)
        matrix = dict(id=name(m['id']), version=name(m['version']), stage=key, rows=rows)
        l.put('matrix_version', f'{key}/{matrix["id"]}', matrix, new=True)
    if len(sets) < 2:
        raise ValueError('two_support_matrices_required')


def enroll_group(l, item, owned):
    """Validate and enroll a grouped tensioning definition with its methods."""
    key, version = name(item['id']), name(item['version'])
    stage_id = name(item['stage'])
    stage = l.need('construction_stage', stage_id)
    tendon_ids = unique(item['tendons'])
    if len(tendon_ids) < 2:
        raise ValueError('tension_group_requires_at_least_two_tendons')
    for tendon_id in tendon_ids:
        l.need('tendon', tendon_id)
        if tendon_id not in stage['tendons']:
            raise ValueError('group_tendon_must_be_stage_gate')
        if tendon_id in owned:
            raise ValueError('tendon_registered_in_multiple_groups')
        owned[tendon_id] = key
    order = unique(item.get('order', tendon_ids))
    if set(order) != set(tendon_ids):
        raise ValueError('group_order_must_permute_tendons')
    handover_raw = item['handover']
    supports = unique(handover_raw['supports'])
    if len(supports) != 2:
        raise ValueError('handover_requires_two_designated_supports')
    for support in supports:
        l.need('support', f'{stage_id}/{support}')
    max_difference = q(handover_raw['max_difference'], 0)
    methods_raw = item.get('methods')
    if not isinstance(methods_raw, list) or not methods_raw:
        raise ValueError('group_requires_methods')
    methods, method_ids = [], set()
    for raw in methods_raw:
        method_id = name(raw['id'])
        if method_id in method_ids:
            raise ValueError('duplicate_group_method')
        method_ids.add(method_id)
        tendon_id = name(raw['tendon'])
        if tendon_id not in tendon_ids:
            raise ValueError('method_tendon_not_in_group')
        tendon = l.need('tendon', tendon_id)
        level_targets = raw['levels']
        if not isinstance(level_targets, list) or len(level_targets) != len(tendon['levels']):
            raise ValueError('method_levels_mismatch')
        levels = []
        for index, target_row in enumerate(level_targets):
            row = {}
            for side in ('L', 'R'):
                target = q(target_row[side], 0)
                bounds = tendon['levels'][index][side]
                if not window(target, bounds):
                    raise ValueError('method_target_outside_tendon_window')
                row[side] = target
            levels.append(row)
        branches = []
        for branch in raw['slips']:
            if set(branch) != {'L', 'R'}:
                raise ValueError('method_slip_requires_two_ends')
            normalized = {}
            for side in ('L', 'R'):
                slip = q(branch[side], 0)
                if not window(slip, tendon['ends'][side]['slip']):
                    raise ValueError('method_slip_outside_tendon_window')
                normalized[side] = slip
            branches.append(normalized)
        if not branches:
            raise ValueError('method_requires_slip_branches')
        requires = unique(raw.get('requires_locked', []))
        if any(req not in tendon_ids for req in requires) or tendon_id in requires:
            raise ValueError('invalid_method_prerequisite')
        methods.append(dict(id=method_id, tendon=tendon_id, levels=levels,
                            slips=branches, requires_locked=requires))
    if not any(m['tendon'] == tendon_id for tendon_id in tendon_ids for m in methods):
        raise ValueError('each_group_tendon_needs_a_method')
    covered = {m['tendon'] for m in methods}
    if covered != set(tendon_ids):
        raise ValueError('each_group_tendon_needs_a_method')
    doc = dict(id=key, version=version, stage=stage_id, tendons=tendon_ids, order=order,
               handover=dict(supports=supports, max_difference=max_difference), methods=methods)
    l.put('tension_group', key, doc, new=True)
