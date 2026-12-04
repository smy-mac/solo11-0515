"""Conservative volume ledger, independent vent chains, and maturity."""
from . import batches
from .storage import linked, minute, q, receipt, require, window


def vents(l, d):
    return linked(l, 'vent', 'duct', d['id'])


def shares(l, d):
    return linked(l, 'retained_share', 'duct', d['id'])


def mutable(l, p):
    d = l.need('duct', p['duct'])
    require(d['state'] != 'filled', 'filling_frozen')
    return d


def totals(l, d):
    injected = linked(l, 'injection_event', 'duct', d['id'])
    volume_in = sum((q(r['input']) for r in injected), q(0))
    volume_out = sum((q(r['output']) for r in injected), q(0))
    retained = sum((q(s['volume']) for s in shares(l, d)), q(0))
    if volume_in-volume_out != retained:
        raise ArithmeticError('volume_conservation')
    return dict(input=volume_in, output=volume_out, retained=retained, void=q(d['volume'])-retained)


def prepare(l, p):
    """Duct-side gates shared by direct injection and hose-fed intake."""
    d = mutable(l, p)
    receipt(p)
    start, end = map(minute, p['interval'])
    start_seq = minute(p.get('start_seq', p['seq']))
    require(start < end <= p['minute'], 'invalid_injection_interval')
    require(start >= d.get('last_end', 0) and (start, start_seq) >= tuple(d.get('interrupted_at', [0,0])),
            'overlapping_injection')
    idx = d['work'].index(p['work'])
    allowed = {d['work_index']}
    if d.get('last_end') is not None and d['state'] != 'interrupted':
        allowed.add(d['work_index']+1)
    require(idx in allowed, 'work_out_of_order')
    lock = None
    if d['tendon']:
        lock = l.need('tendon', d['tendon']).get('lock')
        require(lock and (lock['minute'], lock['seq']) < (start, start_seq), 'tendon_lock_required')
    return d, start, end, start_seq, idx, lock


def check_batch(l, b, start, start_seq, end):
    """Ratio, applicable flow specimen, and life over the intake window."""
    require((b['mixed'], b['seq']) < (start, start_seq) and end <= b['expires'],
            'batch_outside_life', batch=b['id'])
    require(b['ratio_ok'], 'batch_off_ratio', batch=b['id'])
    tests = batches.qualified(l, b, 'flow', start, start_seq)
    require(tests, 'qualified_flow_specimen_required', batch=b['id'])
    return tests


def intake(l, p, d, portions, start, end, idx, lock, **extra):
    """Record one intake of mixed portions and spread actual outflow over all shares."""
    pressure = q(p['pressure'], 0)
    require(window(pressure, d['pressure']), 'pressure_outside_window')
    reported = p['outlets']
    require(set(reported) <= set(d['vents']), 'unknown_vent')
    outputs = {key: dict(volume=q(v['volume'], 0), flow=q(v['flow'], 0) if v.get('flow') is not None else None)
               for key, v in reported.items()}
    old = shares(l, d)
    incoming = sum((volume for _, volume, _ in portions), q(0))
    fresh = [dict(id=l.request if len(portions) == 1 else f'{l.request}/{b["id"]}', duct=d['id'],
                  batch=b['id'], end=end, volume=volume, mature_at=end+b['rule']['maturity'],
                  version=b['version']) for b, volume, _ in portions]
    mixed = incoming + sum(q(s['volume']) for s in old)
    out = sum((v['volume'] for v in outputs.values()), q(0))
    require(out <= mixed and mixed-out <= q(d['volume']), 'volume_outside_bounds')
    for s in [*old, *fresh]:
        fraction = q(s['volume'])/mixed if mixed else q(0)
        remaining = fraction*(mixed-out)
        for key, v in outputs.items():
            ident = f'{l.request}/{key}/{s["id"]}'
            l.put('outflow', ident, dict(id=ident, duct=d['id'], injection=l.request, vent=key,
                  share=s['id'], batch=s['batch'], volume=v['volume']*fraction), new=True)
        if remaining:
            l.put('retained_share', s['id'], {**s, 'volume': remaining})
        else:
            l.delete('retained_share', s['id'])
    for v in vents(l, d):
        was = v.get('last_end')
        row = outputs.get(v['id'])
        if row and row['volume'] and row['flow'] is not None and window(row['flow'], v['flow']):
            linked_chain = was is not None and start-was <= v['gap']
            v.update(last_end=end, chain=(q(v['chain']) if linked_chain else 0)+row['volume'],
                     chain_evidence=[*(v['chain_evidence'] if linked_chain else []), l.request])
        else:
            v.update(last_end=None, chain='0', chain_evidence=[])
        l.put('vent', f'{d["id"]}/{v["id"]}', v)
    d.update(last_end=end, work_index=idx, state='filling')
    l.put('duct', d['id'], d)
    row = dict(id=l.request, duct=d['id'], work=p['work'], interval=[start, end], input=incoming,
               output=out, outlets=outputs, pressure=pressure, receipt=p['receipt'],
               lock=lock['id'] if lock else None, version=d['version'], **extra)
    l.put('injection_event', l.request, row, new=True)
    return row


def inject(l, p):
    d, start, end, start_seq, idx, lock = prepare(l, p)
    b = l.need('grout_batch', p['batch'])
    tests = check_batch(l, b, start, start_seq, end)
    incoming = q(p['input'], 0)
    row = intake(l, p, d, [(b, incoming, tests)], start, end, idx, lock,
                 batch=b['id'], flow_specimen=tests[-1]['id'])
    return {**row, **totals(l, d), 'sample_input': incoming, 'sample_output': row['output'],
            'state': d['state']}


def interrupt(l, p):
    d = mutable(l, p)
    require(d['state'] == 'filling', 'no_continuous_injection')
    for v in vents(l, d):
        v.update(last_end=None, chain='0', chain_evidence=[])
        l.put('vent', f'{d["id"]}/{v["id"]}', v)
    d.update(state='interrupted', interrupted_at=[p['minute'], p['seq']])
    l.put('duct', d['id'], d)
    return {'state': d['state'], 'version': d['version'], **totals(l, d)}


def finish(l, p):
    d = mutable(l, p)
    amounts = totals(l, d)
    rows = vents(l, d)
    missing = [v['id'] for v in rows if q(v['chain']) < q(v['minimum'])]
    require(not missing and amounts['void'] <= q(d['void_limit']) and d['work_index'] == len(d['work'])-1,
            'filling_incomplete', missing_vents=missing, work=d['work'][d['work_index']], **amounts)
    d.update(state='filled', finish=dict(id=l.request, minute=p['minute'], seq=p['seq'], vents=rows, **amounts))
    l.put('duct', d['id'], d)
    return {'state': d['state'], 'version': d['version'], **amounts}


def status(l, d, at):
    details = []
    for s in shares(l, d):
        b = l.get('grout_batch', s['batch'])
        tests = batches.qualified(l, b, 'expansion', at) if b else []
        reasons = []
        if not tests:
            reasons.append('expansion_evidence_missing')
        if s['mature_at'] > at:
            reasons.append('share_too_young')
        details.append({**s, 'expansion_evidence': [t['id'] for t in tests], 'reasons': reasons})
    maturity = 'mature'
    if d['state'] != 'filled' or not details:
        maturity = 'not_filled' if d['state'] != 'filled' else 'evidence_incomplete'
    elif any(not s['expansion_evidence'] for s in details):
        maturity = 'evidence_incomplete'
    elif any(s['reasons'] for s in details):
        maturity = 'pending_maturity'
    return {**d, **totals(l, d), 'vent_status': vents(l, d), 'maturity': maturity, 'shares': details}
