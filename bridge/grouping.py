"""Grouped round-by-round tensioning with contingent release permits.

A tension group registers at least two tendons on one construction stage, the
allowed reaction difference between designated handover supports, and the
tensioning methods available to each tendon.  A method names exact per-level,
per-end target forces plus several possible final-level two-end retraction
pairs, and may require other group tendons to already be locked.

Prediction uses exactly the same口径 as :mod:`bridge.anchorage`: the effective
force of an end is ``max(0, target - slip * stiffness)`` and the tendon T is
the smaller of the two ends; each registered retraction pair keeps its two-end
pairing.  Predicted and zero contributions are preview-only: they are never
written into performance records, and missing matrix inputs other than unlocked
group members are never zero-filled.

A permit authorizes exactly one tendon and one method for the tendon's current
round.  Issuance is allowed only when every registered retraction branch of the
chosen method has at least one contingent continuation to a full group completion
that stays within capacity and satisfies the handover difference.  The actual lock
receipt is booked at its measured T afterwards and drives the next application.
"""
from . import reactions
from .storage import linked, name, q, require

PERMIT_TABLE = 'tension_permit'
GROUP_TABLE = 'tension_group'


# ---------------------------------------------------------------------------
# Registration lookups
# ---------------------------------------------------------------------------

def all_groups(l):
    return l.all(GROUP_TABLE)


def get_group(l, gid):
    return l.need(GROUP_TABLE, gid)


def group_for_tendon(l, tendon_id):
    for group in all_groups(l):
        if tendon_id in group['tendons']:
            return group
    return None


def find_method(group, method_id):
    for method in group['methods']:
        if method['id'] == method_id:
            return method
    return None


def methods_for_tendon(group, tendon_id):
    return [m for m in group['methods'] if m['tendon'] == tendon_id]


def tendon_rule(l, tendon_id):
    return l.need('tendon', tendon_id)


# ---------------------------------------------------------------------------
# Prediction (same formula as anchorage.lock; never persisted as fact)
# ---------------------------------------------------------------------------

def predict_branch(tendon, method, branch):
    """Return the predicted two-end effective forces and T for one slip pair."""
    final_targets = method['levels'][-1]
    slips = {side: q(branch[side], 0) for side in ('L', 'R')}
    forces = {}
    for side in ('L', 'R'):
        target = q(final_targets[side])
        stiffness = q(tendon['ends'][side]['stiffness'])
        forces[side] = max(q(0), target - slips[side] * stiffness)
    return {
        'slips': {side: str(value) for side, value in slips.items()},
        'forces': {side: str(value) for side, value in forces.items()},
        'T': str(min(forces.values())),
        '_T': min(forces.values()),
    }


def _reaction_view(reactions):
    return {support: str(value) for support, value in reactions.items()}


def evaluate(l, stage, supports, T):
    """Evaluate the matrix for ``supports`` with the supplied T column values.

    ``T`` must cover every stage gate tendon.  Real loads come from the ledger;
    callers decide which T values are actual locks and which are preview values.
    """
    result = {'status': 'unknown', 'reasons': [], 'supports': dict(supports)
              if isinstance(supports, dict) else list(supports), 'reactions': {}}
    matrices = [m for m in linked(l, 'matrix_version', 'stage', stage['id'])
                if set(m['rows']) == set(supports)]
    if len(matrices) != 1:
        result['reasons'].append('missing_matrix' if not matrices else 'matrix_version_conflict')
        return result
    matrix = matrices[0]
    result.update(matrix=matrix['id'], matrix_version=matrix['version'])
    columns = set(stage['weights']) | set(stage['temporary']) | set(stage['tendons'])
    values = {key: q(value) for key, value in stage['loads'].items() if key in columns}
    for tendon_id, value in T.items():
        values[tendon_id] = q(value)
    missing = columns - set(values)
    if missing:
        result['reasons'].append('missing_matrix_input')
        result['missing'] = sorted(missing)
        return result
    reactions_map = {
        support: sum((q(coef) * values[col] for col, coef in row.items()), q(0))
        for support, row in matrix['rows'].items()
    }
    result['reactions'] = reactions_map
    for support, value in reactions_map.items():
        if value < 0:
            result['reasons'].append(f'negative_reaction:{support}')
        elif value > reactions.capacity(l, stage, support):
            result['reasons'].append(f'over_capacity:{support}')
    result['status'] = 'ok' if not result['reasons'] else 'outside'
    result['reactions_view'] = _reaction_view(reactions_map)
    return result


def actual_lock_T(l, stage):
    """Real booked T for every stage gate tendon that currently has a lock."""
    locked = {}
    evidence = {}
    for tendon_id in stage['tendons']:
        tendon = l.need('tendon', tendon_id)
        lock = tendon.get('lock')
        if lock:
            locked[tendon_id] = q(lock['T'])
            evidence[tendon_id] = lock['id']
    return locked, evidence


def step_evaluation(l, stage, group, supports, locked, remaining):
    """Post-lock capacity preview for one hypothetical lock.

    Already locked group tendons carry actual/predicted T from ``locked``; group
    tendons still in ``remaining`` contribute zero by the preview convention.
    Other stage gate tendons without a real lock are missing inputs and are not
    zero-filled.
    """
    real_T, _ = actual_lock_T(l, stage)
    T = dict(real_T)
    T.update(locked)
    for tendon_id in remaining:
        T.setdefault(tendon_id, q(0))
    return evaluate(l, stage, supports, T)


def handover_findings(group, reactions):
    a, b = group['handover']['supports']
    ra, rb = q(reactions[a]), q(reactions[b])
    difference = abs(ra - rb)
    bound = q(group['handover']['max_difference'])
    return {
        'group': group['id'], 'supports': [a, b],
        'reactions': {a: str(ra), b: str(rb)},
        'difference': str(difference), 'max_difference': str(bound),
        'ok': difference <= bound,
    }


def stage_handover(l, stage, calculation):
    findings = []
    for group in all_groups(l):
        if group['stage'] != stage['id']:
            continue
        supports = group['handover']['supports']
        reactions_map = calculation.get('reactions', {})
        if any(s not in reactions_map for s in supports):
            findings.append({'group': group['id'], 'ok': False,
                             'reason': 'handover_supports_not_in_matrix', 'supports': supports})
        else:
            findings.append(handover_findings(group, reactions_map))
    return findings


# ---------------------------------------------------------------------------
# Contingent continuation tree
# ---------------------------------------------------------------------------

def _method_available(method, locked):
    return all(req in locked for req in method.get('requires_locked', []))


def _cover(l, stage, group, supports, locked, todo):
    """Check that every branch of every future choice can finish the group.

    Returns ``(ok, plan)`` where ``plan`` records the first viable contingent
    method at each step and the per-branch recursion.  This is prediction only;
    no permit or lock is written here.
    """
    if not todo:
        evaluation = step_evaluation(l, stage, group, supports, locked, [])
        handover = stage_handover(l, stage, evaluation)
        ok = not evaluation['reasons'] and all(item['ok'] for item in handover)
        return ok, {'kind': 'complete', 'evaluation': _public_eval(evaluation),
                    'handover': handover}
    tendon_id = todo[0]
    rest = todo[1:]
    candidates = methods_for_tendon(group, tendon_id)
    last = {'kind': 'missing_continuation', 'tendon': tendon_id,
            'reason': 'no_viable_method', 'methods': [m['id'] for m in candidates]}
    for method in candidates:
        if not _method_available(method, locked):
            continue
        branch_plans = []
        all_ok = True
        for index, branch in enumerate(method['slips']):
            prediction = predict_branch(tendon_rule(l, tendon_id), method, branch)
            next_locked = {**locked, tendon_id: prediction['_T']}
            evaluation = step_evaluation(l, stage, group, supports, next_locked, rest)
            node = {'index': index, 'slips': prediction['slips'],
                    'forces': prediction['forces'], 'T': prediction['T'],
                    'post_lock': _public_eval(evaluation)}
            if evaluation['reasons']:
                node['feasible'] = False
                node['reasons'] = evaluation['reasons']
                branch_plans.append(node)
                all_ok = False
                continue
            ok, subplan = _cover(l, stage, group, supports, next_locked, rest)
            node['feasible'] = ok
            node['continuation'] = subplan
            branch_plans.append(node)
            all_ok = all_ok and ok
        if all_ok:
            return True, {'kind': 'choose_method', 'tendon': tendon_id,
                          'method': method['id'], 'branches': branch_plans}
        last = {'kind': 'choose_method', 'tendon': tendon_id,
                'method': method['id'], 'branches': branch_plans, 'feasible': False}
    return False, last


def _public_eval(evaluation):
    return {key: evaluation[key] for key in ('matrix', 'matrix_version', 'reactions_view',
                                             'reasons', 'status') if key in evaluation}


def analyze_permit_method(l, stage, group, supports, actual_locked, order_after,
                          tendon_id, method):
    """Branch-by-branch release analysis for the method about to be authorized."""
    branches = []
    all_feasible = True
    for index, branch in enumerate(method['slips']):
        prediction = predict_branch(tendon_rule(l, tendon_id), method, branch)
        locked_after = {**actual_locked, tendon_id: prediction['_T']}
        evaluation = step_evaluation(l, stage, group, supports, locked_after, order_after)
        node = {'index': index, 'slips': prediction['slips'], 'forces': prediction['forces'],
                'T': prediction['T'], 'post_lock': _public_eval(evaluation)}
        if evaluation['reasons']:
            node['feasible'] = False
            node['reasons'] = evaluation['reasons']
            node['continuation'] = None
            branches.append(node)
            all_feasible = False
            continue
        ok, continuation = _cover(l, stage, group, supports, locked_after, list(order_after))
        node['feasible'] = ok
        node['continuation'] = continuation
        branches.append(node)
        all_feasible = all_feasible and ok
    return branches, all_feasible


# ---------------------------------------------------------------------------
# Permit stamp (world facts an unstarted permit is bound to)
# ---------------------------------------------------------------------------

def build_stamp(l, stage, group):
    present = reactions.present(l, stage)
    matrices = [m for m in linked(l, 'matrix_version', 'stage', stage['id'])
                if set(m['rows']) == set(present)]
    matrix = matrices[0] if len(matrices) == 1 else None
    locks = {}
    for tendon_id in group['tendons']:
        tendon = l.need('tendon', tendon_id)
        lock = tendon.get('lock')
        if lock:
            locks[tendon_id] = {'id': lock['id'], 'T': str(q(lock['T'])),
                                'minute': lock['minute'], 'seq': lock['seq']}
    return {'present': {support: int(generation) for support, generation in present.items()},
            'matrix': {'id': matrix['id'], 'version': matrix['version']} if matrix else None,
            'source': stage.get('source'), 'source_time': stage.get('source_time'),
            'locks': locks}


def stamp_equal(a, b):
    return a == b


def live_permits(l, group_id, tendon_id, round_no):
    return [p for p in linked(l, PERMIT_TABLE, 'group', group_id)
            if p.get('tendon') == tendon_id and p.get('round') == round_no
            and p.get('status') in ('issued', 'active')]


# ---------------------------------------------------------------------------
# Issuance entry: `tendon permit`
# ---------------------------------------------------------------------------

def issue(l, p):
    gid = name(p['group'])
    group = get_group(l, gid)
    stage = l.need('construction_stage', group['stage'])
    require(stage['state'] == 'open', 'stage_paused_or_closed', stage=stage['state'])
    supports = reactions.present(l, stage)
    require(supports, 'no_present_support')
    matrices = [m for m in linked(l, 'matrix_version', 'stage', stage['id'])
                if set(m['rows']) == set(supports)]
    require(len(matrices) == 1, 'missing_matrix' if not matrices else 'matrix_version_conflict')

    actual_locked_q, _lock_evidence = actual_lock_T(l, stage)
    actual_group = {t: actual_locked_q[t] for t in group['tendons'] if t in actual_locked_q}
    locked_tendons = {t for t in group['tendons'] if l.need('tendon', t).get('lock')}
    next_tendon = next((t for t in group['order'] if t not in locked_tendons), None)
    require(next_tendon is not None, 'group_already_locked', group=gid)
    requested_tendon = p.get('tendon')
    if requested_tendon is not None:
        requested_tendon = name(requested_tendon)
        require(requested_tendon == next_tendon, 'group_order',
                group=gid, default_order=group['order'], next_tendon=next_tendon,
                requested_tendon=requested_tendon)
    tendon_id = next_tendon
    tendon = tendon_rule(l, tendon_id)
    round_no = tendon['round']

    existing = live_permits(l, gid, tendon_id, round_no)
    active = [permit for permit in existing if permit['status'] == 'active']
    require(not active, 'round_in_flight_permit_exists',
            active_permits=[permit['id'] for permit in active],
            tendon=tendon_id, round=round_no)
    unstarted = [permit for permit in existing if permit['status'] == 'issued']

    requested_method = p.get('method')
    chosen = None
    analyses = {}
    if requested_method is not None:
        requested_method = name(requested_method)
        method = find_method(group, requested_method)
        require(method is not None, 'unknown_group_method', method=requested_method)
        require(method['tendon'] == tendon_id, 'method_tendon_mismatch',
                method=requested_method, tendon=tendon_id, authorized_tendon=tendon_id)
        require(_method_available(method, locked_tendons), 'method_prerequisites_unmet',
                method=method['id'], requires_locked=method.get('requires_locked', []),
                locked=sorted(locked_tendons))
        branches, feasible = analyze_permit_method(
            l, stage, group, supports, actual_group,
            group['order'][group['order'].index(tendon_id) + 1:], tendon_id, method)
        analyses[method['id']] = {'branches': branches, 'feasible': feasible}
        require(feasible, 'permit_continuation_unavailable', group=gid, tendon=tendon_id,
                method=method['id'], branches=branches)
        chosen = method
    else:
        candidates = [m for m in methods_for_tendon(group, tendon_id)
                      if _method_available(m, locked_tendons)]
        for method in candidates:
            branches, feasible = analyze_permit_method(
                l, stage, group, supports, actual_group,
                group['order'][group['order'].index(tendon_id) + 1:], tendon_id, method)
            analyses[method['id']] = {'branches': branches, 'feasible': feasible}
            if feasible and chosen is None:
                chosen = method
        require(chosen is not None, 'no_executable_permit', group=gid, tendon=tendon_id,
                candidates=[m['id'] for m in candidates], analyses=analyses)

    stamp = build_stamp(l, stage, group)
    for old in unstarted:
        old['status'] = 'superseded'
        old['superseded_by'] = l.request
        l.put(PERMIT_TABLE, old['id'], old)

    analysis = analyses[chosen['id']]['branches']
    permit = {
        'id': l.request, 'group': gid, 'group_version': group.get('version'),
        'stage': stage['id'], 'order': group['order'],
        'tendon': tendon_id, 'method': chosen['id'], 'round': round_no,
        'minute': p['minute'], 'seq': p['seq'],
        'status': 'issued', 'stamp': stamp,
        'basis': {
            'present_supports': stamp['present'], 'matrix': stamp['matrix'],
            'stage_source': stamp['source'], 'stage_source_time': stamp['source_time'],
            'locked_evidence': [{'tendon': t, **info} for t, info in sorted(stamp['locks'].items())],
        },
        'handover': group['handover'],
        'branches': analysis,
        'lock_evidence': None, 'actual_branch_index': None,
    }
    l.put(PERMIT_TABLE, l.request, permit, new=True)
    return permit


# ---------------------------------------------------------------------------
# Hooks used by the ordinary tendon entry and the lock receipt
# ---------------------------------------------------------------------------

def step_check(l, p, tendon, level, side, force):
    """Validate the permit bound to a grouped tendon step.

    Returns ``(permit, method, reason)``; ``(None, None, None)`` for tendons
    that are not registered in any group (original flow unchanged).
    """
    group = group_for_tendon(l, tendon['id'])
    if group is None:
        return None, None, None
    permit_id = p.get('permit')
    if not permit_id:
        return None, None, 'tension_group_permit_required'
    permit = l.get(PERMIT_TABLE, permit_id)
    if permit is None:
        return None, None, 'unknown_tension_permit'
    if permit.get('group') != group['id'] or permit.get('tendon') != tendon['id']:
        return permit, None, 'permit_target_mismatch'
    if permit.get('round') != tendon['round']:
        return permit, None, 'permit_round_mismatch'
    if permit.get('status') not in ('issued', 'active'):
        return permit, None, 'permit_not_active'
    if permit['status'] == 'issued':
        stage = l.need('construction_stage', group['stage'])
        if not stamp_equal(permit.get('stamp'), build_stamp(l, stage, group)):
            return permit, None, 'permit_stale'
    method = find_method(group, permit['method'])
    if method is None:
        return permit, None, 'unknown_group_method'
    target = q(method['levels'][level - 1][side])
    if force is None or force != target:
        return permit, method, 'method_target_mismatch'
    return permit, method, None


def mark_started(l, permit, step_row):
    if permit is None or permit.get('status') != 'issued':
        return
    permit['status'] = 'active'
    permit['started'] = {'step': step_row['id'], 'minute': step_row['sample'],
                         'sample_seq': step_row['sample_seq']}
    l.put(PERMIT_TABLE, permit['id'], permit)


def note_lock(l, tendon, lock_row):
    """Book the actual lock result onto the live permit (actual T always wins)."""
    group = group_for_tendon(l, tendon['id'])
    if group is None:
        return
    for permit in linked(l, PERMIT_TABLE, 'group', group['id']):
        if permit.get('tendon') != tendon['id'] or permit.get('round') != lock_row['round']:
            continue
        if permit.get('status') not in ('issued', 'active'):
            continue
        method = find_method(group, permit['method'])
        actual_slips = {side: q(value) for side, value in lock_row['slip'].items()}
        match_index = None
        if method:
            for index, branch in enumerate(method['slips']):
                if all(q(branch[side]) == actual_slips[side] for side in ('L', 'R')):
                    match_index = index
                    break
        permit['status'] = 'locked'
        permit['actual_branch_index'] = match_index
        permit['lock_evidence'] = {
            'id': lock_row['id'], 'receipt': lock_row['receipt'],
            'T': str(q(lock_row['T'])),
            'forces': {side: str(q(value)) for side, value in lock_row['forces'].items()},
            'slips': {side: str(value) for side, value in lock_row['slip'].items()},
            'sample': [lock_row['sample'], lock_row['sample_seq']],
        }
        l.put(PERMIT_TABLE, permit['id'], permit)
