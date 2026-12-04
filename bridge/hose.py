"""Shared fixed-volume FIFO hose: handover registration and stroke accounting.

The hose holds a fixed capacity of grout segments ordered from outlet to inlet,
each with its source batch. One stroke pumps one inlet batch toward one
destination (a witnessed waste bucket or one duct): whatever is pumped in pushes
the same volume out of the outlet in order, and freshly pumped grout may leave
in the same stroke when the pushed volume exceeds the content.

A handover slip may name several complete arrangements. The ledger keeps every
compatible whole-hose history and advances each per stroke. A duct connection is
approved only when all retained histories agree on the batches that would leave
the hose; anything not yet proven stays marked pending (待核).
"""
from . import filling
from .seed import positive
from .storage import minute, name, q, receipt, require


def segments(content):
    """Normalize outlet-to-inlet segments, merging adjacent runs of one batch."""
    merged = []
    for item in content:
        batch, volume = name(item['batch']), q(item['volume'], 0)
        if not volume:
            continue
        if merged and merged[-1]['batch'] == batch:
            merged[-1]['volume'] += volume
        else:
            merged.append(dict(batch=batch, volume=volume))
    return merged


def key(content):
    return tuple((s['batch'], s['volume']) for s in content)


def composition(content):
    totals = {}
    for s in content:
        totals[s['batch']] = totals.get(s['batch'], q(0)) + s['volume']
    return totals


def aggregated(content):
    """Per-batch totals in first-appearance order (the duct mixes them anyway)."""
    totals = composition(content)
    order = dict.fromkeys(s['batch'] for s in content)
    return [dict(batch=b, volume=totals[b]) for b in order]


def push(content, batch, volume):
    """Pump volume of batch in at the inlet; return (exits, remaining), outlet first."""
    stream = segments([*content, dict(batch=batch, volume=volume)])
    exits, left = [], volume
    while left:
        head = stream[0]
        take = min(head['volume'], left)
        exits.append(dict(batch=head['batch'], volume=take))
        left -= take
        if take == head['volume']:
            stream.pop(0)
        else:
            head['volume'] -= take
    return segments(exits), stream


def advance(histories, batch, volume):
    """Push one inlet batch through every retained whole-hose history."""
    exits, contents = [], []
    for content in histories:
        out, rest = push(content, batch, volume)
        exits.append(out)
        if key(rest) not in {key(c) for c in contents}:
            contents.append(rest)
    return exits, contents


def register(l, p):
    receipt(p)
    hose = name(p['hose'])
    capacity = positive(p['capacity'])
    arrangements = p['arrangements']
    if not isinstance(arrangements, list) or not arrangements:
        raise ValueError('invalid_arrangements')
    histories = []
    for arrangement in arrangements:
        content = segments(arrangement)
        require(sum((s['volume'] for s in content), q(0)) == capacity, 'arrangement_volume_mismatch')
        for s in content:
            l.need('grout_batch', s['batch'])
        if key(content) not in {key(c) for c in histories}:
            histories.append(content)
    row = dict(id=hose, capacity=capacity, histories=histories, pending=len(histories) > 1,
               registration=l.request, receipt=p['receipt'])
    l.put('hose', hose, row, new=True)
    return {**row, 'state': 'pending_verification' if row['pending'] else 'determined'}


def stroke(l, p):
    receipt(p)
    h = l.need('hose', name(p['hose']))
    start, end = map(minute, p['interval'])
    start_seq = minute(p.get('start_seq', p['seq']))
    require(start < end <= p['minute'], 'invalid_injection_interval')
    duct, waste = p.get('duct'), p.get('waste')
    require((duct is None) != (waste is None), 'stroke_destination_required')
    b = l.need('grout_batch', name(p['batch']))
    require((b['mixed'], b['seq']) < (start, start_seq), 'batch_outside_life', batch=b['id'])
    volume = positive(p['input'])
    exits, contents = advance(h['histories'], b['id'], volume)
    agreed = all(composition(e) == composition(exits[0]) for e in exits)
    ordered = all(key(e) == key(exits[0]) for e in exits)
    if waste is not None:
        require(isinstance(p.get('witness'), str) and p['witness'].strip(), 'waste_witness_required')
        record = dict(id=l.request, hose=h['id'], batch=b['id'], interval=[start, end], input=volume,
                      destination=dict(kind='waste', detail=name(waste)),
                      exits=[dict(batch=k, volume=v) for k, v in sorted(composition(exits[0]).items())]
                            if agreed else None,
                      pending=not ordered, witness=name(p['witness']), receipt=p['receipt'],
                      minute=p['minute'], seq=p['seq'])
        h.update(histories=contents, pending=len(contents) > 1)
        l.put('hose', h['id'], h)
        l.put('hose_stroke', record['id'], record, new=True)
        return {**record, 'histories': contents, 'hose_pending': h['pending']}
    require(agreed, 'hose_source_unverified', histories=contents)
    admitted = aggregated(exits[0])
    portions = []
    for seg in admitted:
        source = l.need('grout_batch', seg['batch'])
        tests = filling.check_batch(l, source, start, start_seq, end)
        portions.append((source, seg['volume'], tests))
    d, start, end, start_seq, idx, lock = filling.prepare(l, p)
    row = filling.intake(l, p, d, portions, start, end, idx, lock, hose=h['id'],
                         batches=[s['batch'] for s in admitted],
                         flow_specimens={b['id']: t[-1]['id'] for b, _, t in portions})
    record = dict(id=l.request, hose=h['id'], batch=b['id'], interval=[start, end], input=volume,
                  destination=dict(kind='duct', duct=d['id']), exits=exits[0], pending=not ordered,
                  receipt=p['receipt'], injection=row['id'], minute=p['minute'], seq=p['seq'])
    h.update(histories=contents, pending=len(contents) > 1)
    l.put('hose', h['id'], h)
    l.put('hose_stroke', record['id'], record, new=True)
    return {**row, **filling.totals(l, d), 'exits': exits[0], 'histories': contents,
            'hose_pending': h['pending'], 'sample_input': row['input'],
            'sample_output': row['output'], 'state': d['state']}
