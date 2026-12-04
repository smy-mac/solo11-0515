"""Named reusable support units (具名周转支承).

A managed support position is listed in the stage definition's ``turnover``
field.  Every physical unit has a stable id and a rated capacity; units that
are already in place at seed time are bound to the corresponding presence
generation.  A dispatch order is one all-or-nothing transaction over one or
more vacancies; the whole order is matched against the available stock as a
single bipartite assignment, so a per-position greedy pick can never freeze a
unit needed by another line of the same order.
"""
from . import reactions
from .storage import Refused, name, q, require

POLICIES = ('near', 'fit')
MAX_ITEMS = 12


def enabled(stage, support):
    """Whether the position explicitly opts into named-unit turnover rules."""
    return support in stage.get('turnover', [])


def policy_of(p):
    policy = p.get('policy', 'near')
    require(policy in POLICIES, 'unknown_allocation_policy', policy=policy)
    return policy


def parse_applications(p):
    raw = p.get('items')
    if raw is None:
        raw = p.get('positions', p.get('applications', p.get('requests')))
    if raw is None and p.get('stage') is not None and p.get('support') is not None:
        raw = [{'stage': p['stage'], 'support': p['support']}]
    require(isinstance(raw, list) and raw, 'dispatch_items_required')
    require(len(raw) <= MAX_ITEMS, 'dispatch_too_many_items', max=MAX_ITEMS)
    apps, seen = [], set()
    for index, item in enumerate(raw):
        require(isinstance(item, dict), 'invalid_dispatch_item', index=index)
        stage_id = name(item.get('stage') or item.get('stage_id'))
        support = name(item.get('support') or item.get('position') or item.get('column'))
        key = (stage_id, support)
        require(key not in seen, 'duplicate_dispatch_position', position=f'{stage_id}/{support}')
        seen.add(key)
        apps.append({'stage': stage_id, 'support': support})
    return apps


def evaluate(l, apps):
    """Demand for every vacancy using each stage's bundled reinstall set."""
    plans = [None] * len(apps)
    by_stage = {}
    for i, app in enumerate(apps):
        by_stage.setdefault(app['stage'], []).append(i)
    for stage_id, indexes in by_stage.items():
        stage = l.need('construction_stage', stage_id)
        require(stage['state'] != 'closed', 'stage_closed', stage=stage_id)
        current = reactions.present(l, stage)
        # All lines of this order targeting the same stage are reinstalled
        # together: the matrix is selected on that combined in-place set.
        reinstall_set = dict(current)
        for i in indexes:
            support = apps[i]['support']
            require(enabled(stage, support), 'turnover_not_enabled',
                    stage=stage_id, support=support)
            presence = l.need('support_presence', f'{stage_id}/{support}')
            require(not presence['present'], 'position_not_vacant',
                    position=f'{stage_id}/{support}')
            reinstall_set[support] = presence['generation'] + 1
        calc = reactions.calculate(l, stage, reinstall_set)
        require(calc['status'] != 'unknown', 'dispatch_matrix_unavailable',
                stage=stage_id, reasons=calc['reasons'])
        for i in indexes:
            support = apps[i]['support']
            demand = calc['reactions'].get(support)
            require(demand is not None, 'dispatch_matrix_missing_reaction',
                    stage=stage_id, support=support)
            require(demand >= 0, 'negative_demand', stage=stage_id, support=support,
                    demand=str(demand))
            position_cap = reactions.position_capacity(l, stage, support)
            # The reaction must stay inside the registered position limit;
            # the assigned unit's rating is checked separately by matching.
            require(demand <= position_cap, 'demand_over_position_capacity',
                    stage=stage_id, support=support, demand=str(demand),
                    position_capacity=str(position_cap))
            presence = l.need('support_presence', f'{stage_id}/{support}')
            plans[i] = {
                'stage': stage_id, 'support': support, 'demand': demand,
                'position_capacity': position_cap,
                'absent_generation': presence['generation'],
                'expected_generation': presence['generation'] + 1,
                'matrix': calc.get('matrix'), 'matrix_version': calc.get('matrix_version'),
            }
    return plans


def available_units(l):
    return [u for u in l.all('support_unit') if u.get('state') == 'available']


def preference(plan, unit, policy):
    rated = q(unit['rated'])
    order = int(unit.get('pickup_order', 10 ** 9))
    if policy == 'fit':
        # Tightest adequate rating first, preserving high-capacity units.
        return (rated - plan['demand'], order, unit['id'])
    # Default: nearest pickup point first, reducing handling.
    return (order, unit['id'])


def match(plans, units, policy):
    """Find a perfect unit->application assignment.

    Enumerates every feasible matching (orders are tiny training ledgers) and
    returns the one optimal under the order's policy.  Returns None when the
    order cannot be issued as a whole.
    """
    n = len(plans)
    adjacency = []
    for plan in plans:
        candidates = [u for u in units if q(u['rated']) >= plan['demand']]
        candidates.sort(key=lambda u: preference(plan, u, policy))
        adjacency.append(candidates)
    if any(not cand for cand in adjacency):
        return None
    mrv = sorted(range(n), key=lambda i: len(adjacency[i]))
    assignment = {}
    used = set()
    best = None
    best_score = None

    def score():
        return tuple(preference(plans[i], assignment[i], policy) for i in range(n))

    def dfs(k):
        nonlocal best, best_score
        if k == n:
            current_score = score()
            if best_score is None or current_score < best_score:
                best_score = current_score
                best = dict(assignment)
            return
        i = mrv[k]
        for unit in adjacency[i]:
            if unit['id'] in used:
                continue
            used.add(unit['id'])
            assignment[i] = unit
            dfs(k + 1)
            del assignment[i]
            used.discard(unit['id'])

    dfs(0)
    return best


def shortage_details(plans, units):
    details = []
    for plan in plans:
        details.append({
            'position': f"{plan['stage']}/{plan['support']}",
            'demand': str(plan['demand']),
            'position_capacity': str(plan['position_capacity']),
            'qualified_units': [u['id'] for u in units if q(u['rated']) >= plan['demand']],
            'stock_units': [u['id'] for u in units],
        })
    return details


def dispatch(l, p):
    policy = policy_of(p)
    apps = parse_applications(p)
    plans = evaluate(l, apps)
    units = available_units(l)
    assignment = match(plans, units, policy)
    if assignment is None:
        raise Refused('no_qualified_unit', policy=policy, items=shortage_details(plans, units))
    items = []
    for i, app in enumerate(apps):
        plan = plans[i]
        unit = assignment[i]
        item = {
            'stage': app['stage'], 'support': app['support'],
            'absent_generation': plan['absent_generation'],
            'expected_generation': plan['expected_generation'],
            'unit': unit['id'], 'rated': str(q(unit['rated'])),
            'demand': str(plan['demand']),
            'position_capacity': str(plan['position_capacity']),
            'matrix': plan['matrix'], 'matrix_version': plan['matrix_version'],
            'policy': policy, 'status': 'issued',
        }
        items.append(item)
        unit['state'] = 'issued'
        unit['assignment'] = {
            'dispatch': l.request, 'stage': app['stage'], 'support': app['support'],
            'expected_generation': plan['expected_generation'],
        }
        l.put('support_unit', unit['id'], unit)
    row = {'id': l.request, 'command': 'support dispatch', 'policy': policy,
           'items': items, 'status': 'issued'}
    l.put('support_dispatch', l.request, row, new=True)
    return {'dispatch': l.request, 'status': 'issued', 'policy': policy, 'items': items}


def verify_reinstall(l, p, stage, presence):
    """Check the issuance record, the physical unit and the expected generation.

    Returns the issued unit id for turnover-managed positions, else None.
    """
    support = name(p['support'])
    if not enabled(stage, support):
        return None
    dispatch_id = p.get('dispatch')
    require(dispatch_id, 'dispatch_required', stage=stage['id'], support=support)
    name(dispatch_id)
    order = l.get('support_dispatch', dispatch_id)
    require(order is not None, 'unknown_dispatch', dispatch=dispatch_id)
    item = next((it for it in order['items']
                 if it['stage'] == stage['id'] and it['support'] == support), None)
    require(item is not None, 'dispatch_position_mismatch', dispatch=dispatch_id,
            stage=stage['id'], support=support)
    next_generation = presence['generation'] + 1
    require(item['expected_generation'] == next_generation, 'dispatch_generation_mismatch',
            dispatch=dispatch_id, expected_generation=item['expected_generation'],
            next_generation=next_generation)
    require(item['status'] == 'issued', 'dispatch_item_consumed', dispatch=dispatch_id,
            unit=item['unit'])
    unit_id = item['unit']
    if p.get('unit') is not None:
        require(name(p['unit']) == unit_id, 'installed_unit_mismatch',
                issued_unit=unit_id, reported_unit=p['unit'])
    unit = l.need('support_unit', unit_id)
    assignment = unit.get('assignment') or {}
    require(unit.get('state') == 'issued' and assignment.get('dispatch') == dispatch_id
            and assignment.get('stage') == stage['id'] and assignment.get('support') == support,
            'unit_not_awaiting_install', unit=unit_id)
    return unit_id


def mark_installed(l, dispatch_id, unit_id, stage_id, support, generation, request_id):
    unit = l.need('support_unit', unit_id)
    unit.update(state='installed', assignment=None,
                 binding={'stage': stage_id, 'support': support,
                          'generation': generation, 'installation': request_id})
    l.put('support_unit', unit_id, unit)
    order = l.need('support_dispatch', dispatch_id)
    for item in order['items']:
        if item['stage'] == stage_id and item['support'] == support:
            item.update(status='installed', installed_generation=generation,
                        installation=request_id)
    l.put('support_dispatch', dispatch_id, order)


def release_unit(l, presence, stage, support, generation, release_request, receipt_id):
    """Return the unit actually removed by a witnessed release to stock.

    Only the unit bound to the released presence cycle comes back; replaying an
    old install receipt never reaches this path because receipt/request
    deduplication returns the original result first.
    """
    if not enabled(stage, support):
        return None
    unit_id = presence.get('unit')
    if not unit_id:
        return None
    unit = l.get('support_unit', unit_id)
    if unit is None:
        return unit_id
    binding = unit.get('binding') or {}
    if (unit.get('state') != 'installed' or binding.get('stage') != stage['id']
            or binding.get('support') != support or binding.get('generation') != generation):
        return None
    unit.update(state='available', binding=None, assignment=None,
                last_release={'request': release_request, 'stage': stage['id'],
                              'support': support, 'generation': generation,
                              'receipt': receipt_id})
    l.put('support_unit', unit_id, unit)
    presence['unit'] = None
    return unit_id


def unit_chain(l, unit_id):
    unit = l.need('support_unit', unit_id)
    dispatches = [d for d in l.all('support_dispatch')
                  if any(it['unit'] == unit_id for it in d['items'])]
    releases = [r for r in l.all('release_step') if r.get('unit') == unit_id]
    return {'unit': unit, 'dispatches': dispatches, 'releases': releases}
