"""Independent elongation decisions and once-only anchorage."""
from . import grouping, tension
from .storage import linked, q, receipt, require, sample_order, window, name


def assess(l, p):
    t = tension.current(l, p)
    loads = tension.loading(l, t)
    complete = t['state'] != 'loading_failed' and len(loads) == 2*len(t['levels'])
    observations = {r['side']: r for r in linked(l, 'elongation_observation', 'tendon', t['id'])
                    if r['round'] == t['round'] and r['eligible']}
    actual = p.get('elongation', {})
    stamp, sample_seq = sample_order(p)
    for side, value in actual.items():
        t['ends'][side]
        prior = observations.get(side)
        if prior:
            require(p.get('replaces', {}).get(side) == prior['id'], 'elongation_replacement_reference_required')
            require((stamp,sample_seq) >= (prior['sample'],prior['sample_seq']), 'elongation_sample_out_of_order')
        row = dict(id=f'{l.request}/{side}', request=l.request, tendon=t['id'], round=t['round'], side=side,
                   value=q(value, 0), sample=stamp, sample_seq=sample_seq, replaces=prior['id'] if prior else None,
                   eligible=complete and (stamp, sample_seq) >= max((r['sample'],r['sample_seq']) for r in loads), version=t['version'])
        l.put('elongation_observation', row['id'], row, new=True)
        if row['eligible']:
            observations[side] = row
        else:
            observations.pop(side, None)
    result = dict(final_force_ok=complete, elongation_ok=False, ends={}, version=t['version'], round=t['round'])
    if complete:
        force = {r['side']: r for r in loads[-2:]}
        for side in ('L', 'R'):
            f = q(force[side]['force'])
            theory = sum((q(s['interval'][1])-q(s['interval'][0]))*f*q(s['r'])/(q(s['modulus'])*q(s['area']))
                         for s in t['segments'] if (q(s['interval'][0]) < q(t['cut'])) == (side == 'L'))
            measured = observations.get(side)
            deviation = abs(q(measured['value'])-theory) if measured else None
            result['ends'][side] = dict(force=f, force_evidence=force[side]['id'], theory=theory,
                actual=measured['value'] if measured else None, elongation_evidence=measured['id'] if measured else None,
                deviation=deviation, acceptable=deviation is not None and deviation <= q(t['ends'][side]['tolerance']))
        result['elongation_ok'] = all(e['acceptable'] for e in result['ends'].values())
        tension.save(l, t, 'pending_anchor' if result['elongation_ok'] and not t.get('slip_hold') else 'pending_measurement',
                     assessment={**result, 'id': l.request})
    result['state'] = t['state']
    if not (complete and result['elongation_ok']):
        result.update(category='refused', reason='elongation_missing_or_outside_tolerance' if complete else 'loading_incomplete')
    return result


def lock(l, p):
    t = tension.current(l, p)
    receipt(p)
    name(p['witness'])
    require(set(p['slip']) == {'L', 'R'}, 'two_end_slip_required')
    stamp, sample_seq = sample_order(p)
    held = t.get('slip_hold')
    if held:
        require(p.get('replaces') == held, 'slip_replacement_reference_required')
        old = l.need('anchor_slip', held)
        require((stamp,sample_seq) >= (old['sample'],old['sample_seq']), 'slip_sample_out_of_order')
    slip = {side: q(v, 0) for side, v in p['slip'].items()}
    assessment = t.get('assessment')
    eligible = bool(assessment and assessment['elongation_ok'])
    if eligible:
        evidence = [l.need('elongation_observation', e['elongation_evidence']) for e in assessment['ends'].values()]
        eligible = all((stamp,sample_seq) >= (r['sample'],r['sample_seq']) for r in evidence)
    outside = [side for side in slip if not window(slip[side], t['ends'][side]['slip'])]
    reason = 'anchorage_not_authorized' if not eligible else 'slip_outside_window' if outside else None
    row = dict(id=l.request, tendon=t['id'], round=t['round'], sample=stamp, sample_seq=sample_seq, receipt=p['receipt'],
               witness=p['witness'], minute=p['minute'], seq=p['seq'], slip=slip, replaces=held, version=t['version'], reason=reason)
    if not reason:
        forces = {s: max(q(0), q(assessment['ends'][s]['force'])-slip[s]*q(t['ends'][s]['stiffness'])) for s in slip}
        row.update(forces=forces, T=min(forces.values()), assessment=assessment)
        tension.save(l, t, 'locked', lock=row, slip_hold=None)
        grouping.note_lock(l, t, row)
    elif eligible:
        tension.save(l, t, 'pending_measurement', slip_hold=l.request)
    l.put('anchor_slip', l.request, row, new=True)
    if reason:
        return {**row, 'category': 'refused', 'state': t['state'], 'consume_receipt': True}
    return {**row, 'state': t['state']}
