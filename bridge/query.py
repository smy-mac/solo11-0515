"""Evidence and as-of-minute ledger views."""
from contextlib import closing
from . import batches, filling, grouping, reactions, release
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
                          slips=linked(l,'anchor_slip','tendon',key), unloads=linked(l,'tendon_unload','tendon',key),
                          permits=linked(l,'tension_permit','tendon',key),
                          tension_group=grouping.group_for_tendon(l, key))
        elif group == 'group':
            g = l.need('tension_group', key)
            stage = l.need('construction_stage', g['stage'])
            active = reactions.present(l, stage)
            calculation = reactions.calculate(l, stage, active)
            result.update(tension_group=g, stage_id=g['stage'], present=active,
                          calculation=calculation,
                          handover=grouping.stage_handover(l, stage, calculation),
                          permits=linked(l,'tension_permit','group',key))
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
                          tension_groups=[g for g in grouping.all_groups(l) if g['stage'] == key],
                          gates=release.gates(l,stage,at), plans=[{**r,'state':release.plan_state(l,stage,r)}
                          for r in linked(l,'transfer_plan','stage',key)])
        field = {'tendon':'tendon','grout':'duct','batch':'batch','support':'stage',
                 'group':'group'}[group]
        result['events'] = [r for r in history if r['payload'].get(field) == key]
        return result
