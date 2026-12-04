"""Evidence and as-of-minute ledger views."""
from contextlib import closing
from . import batches, filling, reactions, release, turnover
from .storage import Ledger, connect, minute, linked

UNITS = dict(force='N', length='mm', displacement='mm', elongation='mm', slip='mm', area='mm²',
             pressure='MPa', modulus='MPa', mass='g', volume='mL', time='min', stiffness='N/mm')


def query(path, group, key=None, at=None, scenario='training'):
    with closing(connect(path)) as db:
        db.execute('BEGIN')
        if at is None:
            at = db.execute('SELECT COALESCE(MAX(minute),0) FROM event WHERE scenario=?', (scenario,)).fetchone()[0]
        l = Ledger(db, at=minute(at))
        l.need('scenario', scenario)
        history = l.history(scenario, at)
        result = {'category':'ok', 'minute':at, 'units':UNITS}
        if group == 'history':
            result['events'] = history
            return result
        if group == 'tendon':
            t = l.need('tendon', key)
            result.update(tendon=t, steps=linked(l,'tension_step','tendon',key),
                          elongations=linked(l,'elongation_observation','tendon',key),
                          slips=linked(l,'anchor_slip','tendon',key), unloads=linked(l,'tendon_unload','tendon',key))
        elif group == 'grout':
            d = l.need('duct', key)
            ids = {r['batch'] for r in linked(l,'injection_event','duct',key)}
            result.update(duct=filling.status(l,d,at), injections=linked(l,'injection_event','duct',key),
                          outflows=linked(l,'outflow','duct',key),
                          batches=[batches.status(l,l.need('grout_batch',b),at) for b in sorted(ids)])
        elif group == 'batch':
            result.update(batch=batches.status(l,l.need('grout_batch',key),at),
                          specimens=linked(l,'grout_specimen','batch',key))
        elif group == 'support':
            stage = l.need('construction_stage',key)
            active = reactions.present(l,stage)
            calculation = reactions.calculate(l,stage,active)
            result.update(stage=stage, present=active, comparison=reactions.compare(l,stage,calculation,stage['observation']),
                          loads=linked(l,'load_event','stage',key), releases=linked(l,'release_step','stage',key),
                          observations=linked(l,'reaction_observation','stage',key),
                          support_units=l.all('support_unit'),
                          dispatches=[d for d in l.all('support_dispatch')
                                      if any(it['stage'] == key for it in d['items'])],
                          gates=release.gates(l,stage,at), plans=[{**r,'state':release.plan_state(l,stage,r)}
                          for r in linked(l,'transfer_plan','stage',key)])
        elif group == 'support-unit':
            result.update(turnover.unit_chain(l, key))
        field = {'tendon':'tendon','grout':'duct','batch':'batch','support':'stage'}.get(group)
        result['events'] = [r for r in history if field and r['payload'].get(field) == key]
        if group == 'support-unit':
            result['events'] = [r for r in history
                                if r['command'] in ('support dispatch', 'support issue',
                                                    'support allocate', 'support reinstall',
                                                    'support transfer confirm')
                                and key in str(r['payload'])]
        return result
