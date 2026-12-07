"""Shift-handover batch review for grout-age evidence and shared originals.

The handover check expands every requested stage's ducts exactly like
:func:`bridge.release.gates`, but walks the actual retained shares
(:func:`bridge.filling.shares`) and asks :mod:`bridge.batches` for qualified
expansion specimens once per distinct batch at one ledger cutoff.  A batch left
in several ducts (or several stages) is therefore filtered a single time and
its qualification verdict is reused; every share keeps its own ``mature_at``
and its source injection id.

A stage is packable only when every duct is filled, every retained share has
reached its maturity minute and every required batch has at least one
currently qualified expansion specimen that the selected sheet carries.  The
packing solver is an exact exhaustive search over batch subsets of size at most
the original-copy quota: one qualified original per batch is enough and one
original covers every share of that batch.  The default recommendation
maximises complete sets and then minimises originals; an optional urgent stage
gets its own optimum constrained to cover it, and the two arrangements are
reported side by side with the stages that change.

A ``handover submit`` command records a grout-age sign-off for the sheet's
stages only when the referenced originals are complete and still qualified at
submission time.  Later checks re-validate the referenced specimens at the
current cutoff: an invalidated original leaves the original sign-off on record
but marks the stage ``needs_review``; a fresh sheet with a reviewed replacement
original restores the current result.  These sign-offs serve handover only;
:func:`bridge.release.close` keeps checking all of its own gates.
"""
from contextlib import closing
from itertools import combinations

from . import batches, filling
from .storage import Ledger, connect, linked, minute, name, receipt, require

SIGNOFF_TABLE = 'grout_signoff'

READY = 'ready'                    # filled, all shares mature, evidence available
NOT_FILLED = 'duct_not_filled'     # at least one duct has not completed filling
PENDING = 'shares_too_young'       # every duct filled but a retained share is not at age
MISSING = 'missing_original'       # a required batch has no qualified expansion specimen
NO_DUCTS = 'stage_without_ducts'

POLICY = (
    '班组未规定取舍时默认采用“本班办齐套数最多、同等覆盖下原件最少”的合批推荐；'
    '急交阶段的约束最优方案并列给出。两种安排使用同一原件份数限额与同一合格采信规则，'
    'comparison 列出另一种安排会改变的阶段，交班员可按现场指令改选并按原送审单报送签认。'
)


# ---------------------------------------------------------------------------
# Input handling
# ---------------------------------------------------------------------------

def stage_ids(value):
    if not isinstance(value, list) or not value:
        raise ValueError('stages_required')
    ids = [name(v) for v in value]
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate_stage')
    return ids


def specimen_ids(value):
    if not isinstance(value, list) or not value:
        raise ValueError('specimens_required')
    ids = [name(v) for v in value]
    if len(set(ids)) != len(ids):
        raise ValueError('duplicate_specimen')
    return ids


def quota(value):
    if type(value) is not int or value < 0:
        raise ValueError('invalid_original_limit')
    return value


def _first(data, keys, default=None):
    for key in keys:
        if key in data and data[key] is not None:
            return data[key]
    return default


def read_plan_payload(data):
    """Normalise the ``handover check --file`` JSON payload."""
    if not isinstance(data, dict):
        raise ValueError('json_object_required')
    stages = stage_ids(_first(data, ('stages', 'stage_ids')))
    limit = quota(_first(data, ('limit', 'quota', 'original_limit', 'max_originals')))
    urgent = _first(data, ('urgent', 'urgent_stage'))
    if urgent is not None:
        urgent = name(urgent)
        if urgent not in stages:
            raise ValueError('urgent_stage_not_in_stages')
    at = _first(data, ('at', 'minute'))
    if at is not None:
        at = minute(at)
    scenario = name(_first(data, ('scenario',), 'training'))
    return stages, limit, urgent, at, scenario


def read_sheet_payload(p):
    """Normalise a ``handover submit`` command payload (already canonicalised)."""
    stages = stage_ids(_first(p, ('stages', 'stage_ids')))
    specimens = specimen_ids(_first(p, ('specimens', 'specimen_ids', 'originals')))
    return stages, specimens


# ---------------------------------------------------------------------------
# One-cutoff, per-batch cached qualification
# ---------------------------------------------------------------------------

class QualificationCache:
    """Memoises the full expansion-specimen filter once per batch per check."""

    def __init__(self, l, at):
        self.l = l
        self.at = at
        self._memo = {}
        self.runs = {}

    def expansion(self, batch_id):
        if batch_id not in self._memo:
            self.runs[batch_id] = 0
            b = self.l.get('grout_batch', batch_id)
            if b is None:
                self._memo[batch_id] = []
                return self._memo[batch_id]
            self.runs[batch_id] = 1
            self._memo[batch_id] = batches.qualified(self.l, b, 'expansion', self.at)
        return self._memo[batch_id]


def _ordered(specimens):
    return sorted(specimens, key=lambda s: (s['minute'], s['seq'], s['id']))


def review_stage(l, stage_id, at, cache):
    """Evaluate one stage's grout-age side at cutoff ``at``.

    The verdict is the primary blocker class; ``blockers`` keeps every distinct
    problem so that "missing original" and "not mature yet" are never merged.
    """
    stage = l.need('construction_stage', stage_id)
    ducts, shares = [], []
    not_filled = []
    for d_id in stage.get('ducts', []):
        d = l.need('duct', d_id)
        ducts.append(dict(id=d_id, state=d['state'],
                          finish=(d.get('finish') or {}).get('id')))
        if d['state'] != 'filled':
            not_filled.append(d_id)
        # Actual retained shares carry their own maturity clock and source.
        for s in filling.shares(l, d):
            shares.append(dict(
                share=s['id'], source=s['id'], injection=s['id'], duct=d_id,
                batch=s['batch'], end=s['end'], volume=s['volume'],
                mature_at=s['mature_at'], arrived=s['mature_at'] <= at))

    required = sorted({s['batch'] for s in shares})
    batch_evidence, missing_batches = {}, []
    for b in required:
        qualified = _ordered(cache.expansion(b))
        ids = [s['id'] for s in qualified]
        batch_evidence[b] = dict(qualified_specimens=ids,
                                representative=ids[0] if ids else None,
                                qualification_runs=cache.runs[b])
        if not ids:
            missing_batches.append(b)

    immature = [s for s in shares if not s['arrived']]
    blockers = []
    if not stage.get('ducts'):
        blockers.append('stage_has_no_grout_ducts')
    if not_filled:
        blockers.append('duct_not_filled:' + ','.join(not_filled))
    if not shares and stage.get('ducts') and not not_filled:
        blockers.append('no_retained_shares')
    if immature:
        blockers.append('share_too_young:' + ','.join(s['share'] for s in immature))
    if missing_batches:
        blockers.append('expansion_evidence_missing:' + ','.join(missing_batches))

    if not stage.get('ducts'):
        verdict = NO_DUCTS
    elif not_filled:
        verdict = NOT_FILLED
    elif immature:
        verdict = PENDING
    elif missing_batches or not shares:
        verdict = MISSING
    else:
        verdict = READY

    return dict(stage=stage_id, version=stage.get('version'), verdict=verdict,
                blockers=blockers, ducts=ducts, shares=shares,
                required_batches=required, missing_batches=missing_batches,
                immature_shares=[s['share'] for s in immature],
                latest_mature_at=max((s['mature_at'] for s in shares), default=None),
                batch_evidence=batch_evidence)


def specimen_check(l, specimen_id, at, cache):
    row = l.get('grout_specimen', specimen_id)
    if row is None:
        return dict(id=specimen_id, ok=False, reasons=['specimen_missing'])
    if any(s['id'] == specimen_id for s in cache.expansion(row['batch'])):
        return dict(id=specimen_id, batch=row['batch'], ok=True, reasons=[])
    reasons = ['referenced_specimen_not_qualified']
    visible = [s for s in linked(l, 'grout_specimen', 'batch', row['batch'])
               if s['kind'] == 'expansion' and s.get('sample', s['minute']) <= at
               and s['minute'] <= at]
    if any(s.get('replaces') == specimen_id for s in visible):
        reasons.append('specimen_replaced')
    elif not row.get('acceptable'):
        reasons.append('specimen_outside_window')
    return dict(id=specimen_id, batch=row['batch'], ok=False, reasons=reasons)


def signoff_view(l, sheet, at, cache, reviews_by_id):
    """Re-check one recorded sheet's referenced originals at the cutoff."""
    checks = [specimen_check(l, s['id'], at, cache) for s in sheet.get('specimens', [])]
    reasons = []
    if any(not c['ok'] for c in checks):
        reasons.append('referenced_original_no_longer_qualified')
    stage_checks = {}
    for sid in sheet.get('stages', []):
        rv = reviews_by_id.get(sid)
        ready = bool(rv and rv['verdict'] == READY)
        stage_checks[sid] = dict(ready_now=ready,
                                verdict=rv['verdict'] if rv else 'not_in_check')
        if rv is not None and rv['verdict'] != READY:
            reasons.append('stage_not_ready:' + sid + ':' + rv['verdict'])
    return dict(id=sheet['id'], receipt=sheet.get('receipt'),
                scenario=sheet.get('scenario', 'training'),
                minute=sheet['minute'], seq=sheet['seq'],
                stages=list(sheet.get('stages', [])),
                specimens=[dict(id=s['id'], batch=s.get('batch'))
                           for s in sheet.get('specimens', [])],
                state='valid' if not reasons else 'needs_review',
                reasons=reasons, specimen_checks=checks, stage_checks=stage_checks)


# ---------------------------------------------------------------------------
# Exact quota packing
# ---------------------------------------------------------------------------

def solve_packing(reviews, limit, must_include=None):
    """Return ``(chosen_batches, covered_stage_ids_in_input_order)`` optimum.

    Objective lexicographic: maximise covered complete stages, then minimise
    the number of carried originals (one representative per chosen batch),
    then the lexicographically smallest batch tuple for reproducibility.
    Returns ``None`` when ``must_include`` cannot fit the quota.
    """
    requirements = [(r['stage'], frozenset(r['required_batches']))
                    for r in reviews if r['verdict'] == READY]
    all_batches = sorted({b for _, req in requirements for b in req})
    k = max(0, min(limit, len(all_batches)))
    must = frozenset(must_include or ())
    if must and not must <= set(all_batches):
        return None

    best = None  # (covered_count, -size, combo, chosen_frozenset, covered_list)
    for size in range(0, k + 1):
        for combo in combinations(all_batches, size):
            chosen = frozenset(combo)
            if must and not must <= chosen:
                continue
            covered = [sid for sid, req in requirements if req <= chosen]
            score = (len(covered), -size)
            if (best is None or score > best[:2]
                    or (score == best[:2] and combo < best[2])):
                best = (score[0], score[1], combo, chosen, covered)
    if best is None:
        return None
    return best[3], best[4]


def build_arrangement(reviews, chosen, label):
    chosen = set(chosen)
    specimens = []
    for b in sorted(chosen):
        representative = next((r['batch_evidence'][b]['representative']
                               for r in reviews if b in r['batch_evidence']), None)
        specimens.append(dict(id=representative, batch=b))
    covered, coverage = [], {}
    for r in reviews:  # preserve the caller's stage order
        if r['verdict'] == READY and set(r['required_batches']) <= chosen:
            covered.append(r['stage'])
            coverage[r['stage']] = [r['batch_evidence'][b]['representative']
                                     for b in r['required_batches']]
    return dict(kind=label, sets=len(covered), originals=len(specimens),
                batches=sorted(chosen), specimens=specimens,
                stages=covered, coverage=coverage)


def _comparison(stage_ids, default, urgent_arr, urgent):
    d, u = set(default['stages']), set(urgent_arr['stages'])
    ordered = lambda xs: [s for s in stage_ids if s in xs]
    changed = [dict(stage=s, in_default=s in d, in_urgent=s in u)
               for s in stage_ids if s in d ^ u]
    return dict(default_arrangement=default['kind'], urgent_stage=urgent,
                stages_in_default_only=ordered(d - u),
                stages_in_urgent_only=ordered(u - d),
                stages_in_both=ordered(d & u), changed_stages=changed)


# ---------------------------------------------------------------------------
# Public check
# ---------------------------------------------------------------------------

def evaluate(l, stage_ids, limit, urgent=None, at=None, scenario='training'):
    if at is None:
        at = l.at
    if at is None:
        at = l.db.execute('SELECT COALESCE(MAX(minute),0) FROM event WHERE scenario=?',
                          (scenario,)).fetchone()[0]
    at = minute(at)
    if urgent is not None and urgent not in stage_ids:
        raise ValueError('urgent_stage_not_in_stages')

    cache = QualificationCache(l, at)
    reviews = [review_stage(l, sid, at, cache) for sid in stage_ids]
    by_id = {r['stage']: r for r in reviews}

    sheets = [signoff_view(l, row, at, cache, by_id)
             for row in l.all(SIGNOFF_TABLE)]
    sheets.sort(key=lambda s: (s['minute'], s['seq'], s['id']))
    for r in reviews:
        mine = [s for s in sheets if r['stage'] in s['stages']]
        r['signoffs'] = mine
        latest = mine[-1] if mine else None
        r['signoff'] = ({'state': latest['state'], 'sheet': latest['id'],
                         'receipt': latest['receipt'], 'reasons': latest['reasons']}
                        if latest else {'state': 'none'})

    overall = solve_packing(reviews, limit)
    recommended = build_arrangement(reviews, overall[0], 'throughput')

    urgent_info = None
    urgent_arr = None
    if urgent is not None:
        ur = by_id[urgent]
        if ur['verdict'] != READY:
            urgent_info = dict(feasible=False, maximum_sets=0, plan=None,
                               reason=ur['verdict'], blockers=ur['blockers'])
        else:
            solved = solve_packing(reviews, limit, must_include=ur['required_batches'])
            if solved is None:
                urgent_info = dict(feasible=False, maximum_sets=0, plan=None,
                                   reason='quota_cannot_cover_urgent_batches',
                                   required_batches=ur['required_batches'])
            else:
                urgent_arr = build_arrangement(reviews, solved[0], 'urgent')
                urgent_info = dict(feasible=True, maximum_sets=urgent_arr['sets'],
                                   plan=urgent_arr)

    comparison = _comparison(stage_ids, recommended, urgent_arr, urgent) if urgent_arr else None
    summary = dict(
        requested=len(stage_ids),
        ready=[r['stage'] for r in reviews if r['verdict'] == READY],
        not_filled=[r['stage'] for r in reviews if r['verdict'] == NOT_FILLED],
        pending_maturity=[r['stage'] for r in reviews if r['verdict'] == PENDING],
        missing_original=[r['stage'] for r in reviews if r['verdict'] == MISSING],
        without_ducts=[r['stage'] for r in reviews if r['verdict'] == NO_DUCTS],
        selected_by_recommended=list(recommended['stages']),
        ready_but_not_selected=[r['stage'] for r in reviews
                                if r['verdict'] == READY and r['stage'] not in recommended['stages']],
        signoff_valid=[r['stage'] for r in reviews if r['signoff']['state'] == 'valid'],
        signoff_needs_review=[r['stage'] for r in reviews
                              if r['signoff']['state'] == 'needs_review'])

    return dict(category='ok', command='handover check', minute=at, scenario=scenario,
                limit=limit, urgent=urgent, stages=list(stage_ids), policy=POLICY,
                stage_reviews=reviews, sheets=sheets, signoff_sheets=sheets,
                summary=summary,
                maximum_sets=recommended['sets'], recommended=recommended, plan=recommended,
                selected_specimen_ids=[s['id'] for s in recommended['specimens']],
                urgent_feasible=(urgent_info['feasible'] if urgent_info else None),
                urgent_maximum_sets=(urgent_info['maximum_sets'] if urgent_info else None),
                urgent_plan=urgent_arr, urgent_detail=urgent_info,
                alternatives=([recommended] + ([urgent_arr] if urgent_arr else [])),
                comparison=comparison)


def check_path(path, data):
    stages, limit, urgent, at, scenario = read_plan_payload(data)
    with closing(connect(path)) as db:
        db.execute('BEGIN')
        if at is None:
            at = db.execute('SELECT COALESCE(MAX(minute),0) FROM event WHERE scenario=?',
                            (scenario,)).fetchone()[0]
        l = Ledger(db, at=at)
        l.need('scenario', scenario)
        return evaluate(l, stages, limit, urgent=urgent, at=at, scenario=scenario)


def check(db, stages, limit, urgent=None, at=None, scenario='training'):
    """Convenience entry used by tests and local callers (opens its own connection)."""
    return check_path(db, dict(stages=stages, limit=limit, urgent=urgent,
                               at=at, scenario=scenario))


def check_command(l, p):
    """Dispatcher adapter so ``commands.execute(db, 'handover check', payload)`` works."""
    stages, limit, urgent, _at, scenario = read_plan_payload(p)
    return evaluate(l, stages, limit, urgent=urgent, at=p['minute'], scenario=scenario)


# ---------------------------------------------------------------------------
# Review submission / grout-age sign-off
# ---------------------------------------------------------------------------

def submit(l, p):
    receipt(p)
    stages, specimens = read_sheet_payload(p)
    at = p['minute']
    cache = QualificationCache(l, at)

    reviews = [review_stage(l, sid, at, cache) for sid in stages]
    for r in reviews:
        require(r['verdict'] == READY, 'handover_stage_not_ready',
                stage=r['stage'], verdict=r['verdict'], blockers=r['blockers'])

    rows = []
    for sid in specimens:
        row = l.get('grout_specimen', sid)
        require(row is not None, 'unknown_grout_specimen', specimen=sid)
        require(row.get('kind') == 'expansion', 'specimen_kind_not_expansion',
                specimen=sid, kind=row.get('kind'))
        check = specimen_check(l, sid, at, cache)
        require(check['ok'], 'referenced_specimen_not_qualified', specimen=sid,
                batch=row.get('batch'), reasons=check['reasons'])
        rows.append(row)

    submitted_batches = {r['batch'] for r in rows}
    for r in reviews:
        absent = [b for b in r['required_batches'] if b not in submitted_batches]
        require(not absent, 'sheet_batch_evidence_incomplete', stage=r['stage'],
                missing_batches=absent)

    coverage = {r['stage']: [sid for sid, row in zip(specimens, rows)
                             if row['batch'] in r['required_batches']]
               for r in reviews}
    record = dict(id=l.request, receipt=p['receipt'],
                  scenario=p.get('scenario', 'training'),
                  minute=p['minute'], seq=p['seq'], stages=stages,
                  specimens=[dict(id=r['id'], batch=r['batch'], sample=r.get('sample'),
                                 value=r.get('value')) for r in rows],
                  coverage=coverage, state='recorded')
    l.put(SIGNOFF_TABLE, l.request, record, new=True)
    return dict(sheet=record, signoffs=[dict(stage=sid, state='signed', sheet=l.request,
                                             receipt=p['receipt'],
                                             specimens=coverage[sid]) for sid in stages])


def signoff_by_receipt(l, receipt_id):
    """Look up a recorded review sheet by its physical receipt identity."""
    return next((row for row in l.all(SIGNOFF_TABLE) if row.get('receipt') == receipt_id),
                None)
