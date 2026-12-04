"""Validation and enrollment of immutable training definitions."""
from contextlib import closing
from .storage import Ledger, canonical, connect, minute, name, q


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
    transfers, managed, block_positions, initial_loads = [], set(), {}, dict.fromkeys(temporary, q(0))
    for definition in item.get('transfers', []):
        transfer = build_transfer(definition, temporary)
        if any(t['id'] == transfer['id'] for t in transfers):
            raise ValueError('duplicate_identity')
        transfers.append(transfer)
        managed.update(transfer['managed'])
        block_positions.update(transfer['block_positions'])
        for block in transfer['blocks']:
            initial_loads[block['initial']] += q(block['weight'])
    rule = dict(id=key, version=version, initial=initial, target=target, order=order,
                weights=weights, temporary=temporary, tendons=gates, ducts=ducts,
                tolerance=q(item['tolerance'], 0), transfers=transfers)
    l.put('rule_version', 'stage:'+key, rule, new=True)
    l.put('construction_stage', key, {**rule, 'state': 'open', 'loads': initial_loads,
          'block_positions': block_positions, 'active_route': None,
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


def build_transfer(item, temporary):
    key = name(item['id'])
    blocks, positions, managed = [], set(), set()
    unique([b['id'] for b in item['blocks']])
    origins = set()
    for raw in item['blocks']:
        bid, start, finish = name(raw['id']), name(raw['initial']), name(raw['final'])
        weight = positive(raw['weight'])
        if start not in temporary or finish not in temporary or start == finish:
            raise ValueError('invalid_transfer_position')
        edges = []
        for edge in raw['edges']:
            if not isinstance(edge, list) or len(edge) != 2:
                raise ValueError('invalid_transfer_edge')
            pair = (name(edge[0]), name(edge[1]))
            if any(pos not in temporary for pos in pair):
                raise ValueError('invalid_transfer_edge')
            if pair not in edges:
                edges.append(pair)
        adjacency = {}
        for src, dst in edges:
            adjacency.setdefault(src, set()).add(dst)
        seen, stack = {start}, [start]
        while stack:
            for dst in adjacency.get(stack.pop(), ()):  # depth-first reachability walk
                if dst not in seen:
                    seen.add(dst)
                    stack.append(dst)
        if finish not in seen:
            raise ValueError('transfer_final_unreachable')
        if start in origins:
            raise ValueError('duplicate_transfer_origin')
        origins.add(start)
        block = dict(id=bid, weight=weight, initial=start, final=finish, edges=edges)
        blocks.append(block)
        positions.update([start, finish, *(pos for pair in edges for pos in pair)])
    vacate = unique(item['vacate'])
    if not vacate or any(pos not in positions for pos in vacate):
        raise ValueError('invalid_transfer_vacate')
    if any(any(b['final'] == pos for b in blocks) for pos in vacate):
        raise ValueError('transfer_vacate_includes_final')
    managed.update(positions)
    return dict(id=key, blocks=blocks, vacate=vacate, managed=sorted(managed),
                block_positions={b['initial']: b['id'] for b in blocks})
