"""Dual-end loading and witnessed unloading."""
from . import grouping
from .storage import linked, minute, name, q, receipt, require, sample_order, window


def current(l, p):
    t = l.need('tendon', p['tendon'])
    require(t['state'] != 'locked', 'already_locked')
    require(p.get('round', t['round']) == t['round'], 'wrong_loading_round')
    return t


def loading(l, t):
    return [r for r in linked(l, 'tension_step', 'tendon', t['id']) if r['round'] == t['round'] and r['accepted']]


def save(l, t, state, **updates):
    t.update(state=state, **updates)
    l.put('tendon', t['id'], t)


def step(l, p):
    t = current(l, p)
    side = p['side']
    end = t['ends'][side]
    stamp, sample_seq = sample_order(p)
    pressure, level = q(p['pressure'], 0), minute(p['level'])
    jack = name(p['jack'])
    previous = loading(l, t)
    expected = 1 + len(previous)//2
    other = [r for r in previous if r['level'] == level]
    versions = [c for c in l.all('jack_calibration') if c['jack'] == jack and c['start'] <= stamp < c['end']]
    cal = versions[0] if len(versions) == 1 else None
    force = pressure*q(cal['k'])+q(cal['b']) if cal else None
    reason = None
    failed_level = False
    if t['state'] == 'loading_failed':
        reason = 'unload_required'
    elif level != expected or level > len(t['levels']) or any(r['side'] == side for r in other):
        reason = 'out_of_step_or_duplicate_side'
    elif (stamp, sample_seq) < tuple(t.get('round_started', [0,0])) or (
            previous and (stamp, sample_seq) < (previous[-1]['sample'], previous[-1]['sample_seq'])):
        reason = 'loading_sample_out_of_order'
    elif jack != end['jack'] or p.get('anchor', end['anchor']) != end['anchor']:
        reason = 'wrong_jack_or_anchor'
    elif cal is None or p.get('calibration', cal['id']) != cal['id'] or force < 0:
        reason = 'invalid_calibration_or_force'
    else:
        rule = t['levels'][level-1]
        if not window(force, rule[side]):
            reason, failed_level = 'level_force_outside_window', True
        elif other and abs(force-q(other[0]['force'])) > q(rule['difference']):
            reason, failed_level = 'end_force_difference', True
    row = dict(id=l.request, tendon=t['id'], round=t['round'], level=level, side=side, jack=jack,
               anchor=end['anchor'], sample=stamp, sample_seq=sample_seq, pressure=pressure, force=force,
               calibration=cal['id'] if cal else None, version=t['version'], accepted=reason is None, reason=reason)
    permit = None
    permit_method = None
    if t['state'] != 'loading_failed' and reason is None:
        rule = t['levels'][level-1]
        if window(force, rule[side]) and not (other and abs(force-q(other[0]['force'])) > q(rule['difference'])):
            permit, permit_method, permit_reason = grouping.step_check(l, p, t, level, side, force)
            if permit_reason:
                reason = permit_reason
                row['accepted'] = False
                row['reason'] = reason
    if grouping.group_for_tendon(l, t['id']) is not None:
        row['group_permit_requested'] = p.get('permit')
        if permit is not None:
            row['permit'] = permit['id']
            if permit_method is not None:
                row['method'] = permit_method['id']
    l.put('tension_step', l.request, row, new=True)
    if failed_level:
        save(l, t, 'loading_failed')
    if reason:
        return {**row, 'category': 'refused', 'state': t['state']}
    grouping.mark_started(l, permit, row)
    complete = len(previous)+1 == 2*len(t['levels'])
    save(l, t, 'pending_measurement' if complete else 'loading')
    return {**row, 'state': t['state']}


def unload(l, p):
    t = current(l, p)
    receipt(p)
    require(set(p['ends']) == {'L','R'} and all(isinstance(v, str) and v.strip() for v in p['ends'].values()),
            'two_end_unload_evidence_required')
    require(t['state'] != 'pending_loading', 'nothing_to_unload')
    l.put('tendon_unload', l.request, dict(id=l.request, tendon=t['id'], round=t['round'],
          receipt=p['receipt'], ends=p['ends']), new=True)
    save(l, t, 'pending_loading', round=t['round']+1, round_started=[p['minute'],p['seq']],
         assessment=None, slip_hold=None)
    return {'state': t['state'], 'round': t['round'], 'version': t['version']}
