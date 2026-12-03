"""Batch eligibility and independently identified specimens."""
from .storage import linked, name, q, receipt, require, sample, window
from .seed import positive


def mix(l, p):
    receipt(p)
    key = name(p['batch'])
    rule = l.need('rule_version', 'batch:'+p['rule'])
    water, powder = q(p['water'], 0), positive(p['powder'])
    ratio = water/powder
    row = dict(id=key, rule=rule, version=rule['version'], water=water, powder=powder, ratio=ratio,
               ratio_ok=window(ratio, rule['ratio']), mixed=p['minute'], seq=p['seq'],
               expires=p['minute']+rule['life'], evidence=l.request, receipt=p['receipt'])
    l.put('grout_batch', key, row, new=True)
    return {**row, 'state': 'pending_test' if row['ratio_ok'] else 'off_ratio'}


def specimen(l, p):
    b = l.need('grout_batch', p['batch'])
    key, kind, stamp = name(p['specimen']), p['kind'], sample(p)
    if kind not in ('flow', 'expansion'):
        raise ValueError('unknown_specimen_kind')
    require(stamp >= b['mixed'], 'sample_before_mixing')
    value = q(p['value'], 0 if kind == 'flow' else None)
    prior = p.get('replaces')
    if prior:
        old = l.need('grout_specimen', prior)
        require(old['batch'] == b['id'] and old['kind'] == kind and stamp >= old['sample'], 'invalid_specimen_reference')
    row = dict(id=key, batch=b['id'], kind=kind, sample=stamp, minute=p['minute'], seq=p['seq'],
               value=value, acceptable=window(value, b['rule'][kind]), evidence=l.request,
               version=b['version'], replaces=prior)
    l.put('grout_specimen', key, row, new=True)
    return row


def qualified(l, b, kind, at, seq=None):
    specimens = [s for s in linked(l, 'grout_specimen', 'batch', b['id'])
                 if s['kind'] == kind and s['sample'] <= at and s['minute'] <= at
                 and (seq is None or (s['minute'], s['seq']) < (at, seq))]
    replaced = {s['replaces'] for s in specimens}
    return [s for s in specimens if s['acceptable'] and s['id'] not in replaced]


def status(l, b, at):
    tests = qualified(l, b, 'flow', at)
    if at < b['mixed']:
        state = 'not_mixed'
    elif b['expires'] <= at:
        state = 'expired'
    elif not b['ratio_ok']:
        state = 'off_ratio'
    elif tests:
        state = 'usable'
    elif any(s['kind'] == 'flow' and s['minute'] <= at for s in linked(l, 'grout_specimen', 'batch', b['id'])):
        state = 'off_flow'
    else:
        state = 'pending_test'
    return {**b, 'state': state, 'flow_evidence': [s['id'] for s in tests]}
