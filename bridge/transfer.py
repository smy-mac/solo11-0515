"""Counterweight transfer (倒运) route issuance and witnessed placements.

A transfer definition registers named counterweights on temporary-load columns.
Issuing a route searches every legal single-block sequence under the current
support set, then applies one deterministic policy: keep the lexicographically
smallest reaction vector (supports sorted by name) at each placement, which
maximises reaction headroom at the most-loaded named supports.  The applicant
never selects a computation mode.
"""
from . import reactions
from .storage import name, q, receipt, require


def definitions(stage):
    return {d['id']: d for d in stage.get('transfers', [])}


def block_weight(definition, block_id):
    return q(next(b['weight'] for b in definition['blocks'] if b['id'] == block_id))


def occupied(stage):
    return {position: block for position, block in stage['block_positions'].items()}


def trial_calculation(l, stage, supports, loads):
    probe = dict(stage, loads=loads)
    return reactions.calculate(l, probe, supports)


def search(l, stage, definition, supports, loads, positions):
    """Depth-first enumeration of complete routes, ranked by the headroom policy."""
    finals = {b['id']: b['final'] for b in definition['blocks']}
    at = {block: position for position, block in positions.items()}
    routes = []

    def walk(pos, loads_now, steps, seen_states, vectors):
        if all(pos[b] == finals[b] for b in finals):
            vacate_empty = all(p not in pos.values() for p in definition['vacate'])
            if vacate_empty:
                routes.append((tuple(vectors), tuple(steps)))
            return
        for block_id in sorted(finals):
            src = pos[block_id]
            block = next(b for b in definition['blocks'] if b['id'] == block_id)
            for edge_src, dst in block['edges']:
                if edge_src != src or dst == src or dst in pos.values():
                    continue
                weight = q(block['weight'])
                trial = dict(loads_now)
                trial[src] = q(trial[src]) - weight
                trial[dst] = q(trial[dst]) + weight
                calc = trial_calculation(l, stage, supports, trial)
                if calc['status'] != 'ok':
                    continue
                next_pos = dict(pos)
                next_pos[block_id] = dst
                state_key = tuple(sorted(next_pos.items()))
                if state_key in seen_states:
                    continue
                walk(next_pos, trial, [*steps, dict(block=block_id, source=src, target=dst,
                     reactions={s: str(v) for s, v in sorted(calc['reactions'].items())})],
                     seen_states | {state_key}, [*vectors, tuple((s, calc['reactions'][s])
                     for s in sorted(calc['reactions']))])
    walk(at, dict(loads), [], {tuple(sorted(at.items()))}, [])
    if not routes:
        return None
    vectors, steps = min(routes, key=lambda item: item[0])
    return dict(steps=steps, decision=[dict(policy='minimum_lexicographic_reactions',
                reactions=dict(vector)) for vector in vectors])


def current_comparison(l, stage, supports):
    calc = reactions.calculate(l, stage, supports)
    comparison = reactions.compare(l, stage, calc, stage['observation'])
    return calc, comparison


def issue(l, p):
    stage = reactions.stage_for(l, p)
    require(stage['state'] == 'open', 'stage_paused_or_closed')
    catalog = definitions(stage)
    require(catalog, 'transfer_not_registered')
    transfer_id = p.get('transfer')
    if transfer_id is None:
        require(len(catalog) == 1, 'transfer_identity_required')
        transfer_id = next(iter(catalog))
    definition = catalog.get(name(transfer_id))
    require(definition is not None, 'unknown_transfer_definition')
    active_id = stage.get('active_route')
    if active_id:
        active = l.need('transfer_route', active_id)
        executed = [m for m in l.all('transfer_move')
                    if m['stage'] == stage['id'] and m['route'] == active_id]
        require(active['state'] == 'completed' or not executed,
                'transfer_route_already_active', route=active_id)
    live_positions = stage['block_positions']
    expected = definition['block_positions']
    require(live_positions == expected, 'transfer_position_drift',
            positions=live_positions, registered=expected)
    supports = reactions.present(l, stage)
    calc, comparison = current_comparison(l, stage, supports)
    require(calc['status'] == 'ok', 'transfer_matrix_or_loads_unavailable', calculation=calc)
    require(comparison['status'] == 'ok', 'transfer_requires_qualified_observation', current=comparison)
    found = search(l, stage, definition, supports, stage['loads'], live_positions)
    require(found, 'transfer_route_impossible', definition=definition['id'])
    if active_id and active['state'] == 'issued':
        active.update(state='superseded')
        l.put('transfer_route', active_id, active)
    row = dict(id=l.request, stage=stage['id'], transfer=definition['id'], state='issued',
               steps=found['steps'], decision=found['decision'], position_snapshot=dict(live_positions),
               loads_snapshot=dict(stage['loads']), stamp=[reactions.signature(stage, calc),
               stage['observation']['id']], version=stage['version'])
    l.put('transfer_route', l.request, row, new=True)
    stage.update(active_route=l.request)
    reactions.save(l, stage)
    return {**row, 'state': 'issued'}


def take(l, p):
    stage = reactions.stage_for(l, p)
    require(stage['state'] != 'closed', 'stage_closed')
    receipt(p)
    route_id = p.get('route', stage.get('active_route'))
    route = l.get('transfer_route', route_id) if route_id else None
    require(route is not None and route['stage'] == stage['id'], 'unknown_transfer_route')
    require(route['state'] in ('issued', 'active'), 'transfer_route_not_open')
    moves = [m for m in l.all('transfer_move') if m['stage'] == stage['id'] and m['route'] == route['id']]
    index = len(moves)
    require(index < len(route['steps']), 'transfer_route_finished')
    planned = route['steps'][index]
    block_id, src, dst = name(p['block']), name(p['source']), name(p['target'])
    require((block_id, src, dst) == (planned['block'], planned['source'], planned['target']),
            'transfer_step_out_of_sequence', planned=planned)
    live = occupied(stage)
    require(live.get(src) == block_id and dst not in live, 'transfer_position_occupied',
            positions=stage['block_positions'])
    definition = definitions(stage)[route['transfer']]
    supports = reactions.present(l, stage)
    calc, comparison = current_comparison(l, stage, supports)
    obs = stage['observation']
    require(obs is not None and obs['signature'] == reactions.signature(stage, calc)
            and comparison['status'] == 'ok', 'transfer_requires_qualified_observation',
            current=comparison)
    weight = block_weight(definition, block_id)
    loads = stage['loads']
    require(q(loads[src]) >= weight, 'transfer_load_mismatch')
    trial = dict(loads)
    trial[src] = q(trial[src]) - weight
    trial[dst] = q(trial[dst]) + weight
    projected = trial_calculation(l, stage, supports, trial)
    require(projected['status'] == 'ok', 'transfer_step_reactions_unacceptable', projected=projected)
    loads[src], loads[dst] = trial[src], trial[dst]
    positions = dict(stage['block_positions'])
    del positions[src]
    positions[dst] = block_id
    event = dict(id=l.request + ':load', stage=stage['id'], column=dst, action='transfer',
                 source_column=src, block=block_id, value=weight, loads=loads,
                 version=stage['version'], receipt=p['receipt'], minute=p['minute'], seq=p['seq'])
    l.put('load_event', event['id'], event, new=True)
    move = dict(id=l.request, stage=stage['id'], route=route['id'], seq=index + 1,
                block=block_id, source=src, target=dst, weight=str(weight),
                receipt=p['receipt'], witness=p['witness'], loads=loads,
                positions=positions, reactions=projected['reactions'],
                observation=obs['id'], version=stage['version'])
    l.put('transfer_move', l.request, move, new=True)
    route.update(state='active' if index + 1 < len(route['steps']) else 'completed')
    l.put('transfer_route', route['id'], route)
    stage.update(block_positions=positions, active_route=route['id'],
                 source=l.request, source_time=[p['minute'], p['seq']], observation=None)
    reactions.save(l, stage)
    return {**move, 'state': route['state'], 'projected': projected}


def clearance(stage):
    """Positions that must be empty before a support release may be planned."""
    blocked = []
    live = set(stage.get('block_positions', {}))
    for definition in stage.get('transfers', []):
        blocked.extend(pos for pos in definition['vacate'] if pos in live)
    return blocked
