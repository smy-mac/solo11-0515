"""Public command dispatcher used by CLI, fixtures, and integration tests."""
from . import anchorage, batches, filling, reactions, release, tension
from .storage import conflict, q, transact

HANDLERS = {
    'tendon step': tension.step, 'tendon assess': anchorage.assess, 'tendon unload': tension.unload,
    'tendon lock': anchorage.lock,
    'grout mix': batches.mix, 'grout specimen': batches.specimen, 'grout inject': filling.inject,
    'grout interrupt': filling.interrupt, 'grout finish': filling.finish,
    'support load': reactions.load, 'support observe': reactions.observe,
    'support check open': reactions.check_open, 'support check weigh': reactions.check_weigh,
    'support check-open': reactions.check_open, 'support check-weigh': reactions.check_weigh,
    'support transfer plan': release.plan, 'support transfer confirm': release.confirm,
    'support reinstall': release.reinstall, 'support reconcile': release.reconcile, 'support close': release.close,
}


QUANTITIES = {
    'tendon step': ('pressure',), 'tendon assess': ('elongation.*',), 'tendon lock': ('slip.*',),
    'grout mix': ('water', 'powder'), 'grout specimen': ('value',),
    'grout inject': ('input', 'pressure', 'outlets.*.volume', 'outlets.*.flow'),
    'support load': ('value',), 'support observe': ('reactions.*', 'displacements.*'),
    'support check weigh': ('weight',), 'support check-weigh': ('weight',),
    'support reconcile': ('reactions.*', 'displacements.*'),
    'support transfer confirm': ('reactions.*', 'displacements.*'),
}


def normalize(data, keys):
    if not isinstance(data, dict):
        raise ValueError('json_object_required')
    keys = keys.split('.')
    matching = data if keys[0] == '*' else {key: data[key] for key in keys[:1] if key in data}
    return {**data, **{key: (normalize(value, '.'.join(keys[1:])) if len(keys) > 1
                             else str(q(value)) if value is not None else None)
                      for key, value in matching.items()}}


def execute(path, command, payload, *, fault=None):
    try:
        for field in QUANTITIES.get(command, ()):
            payload = normalize(payload, field)
    except (ValueError, ZeroDivisionError, TypeError) as exc:
        return conflict('invalid_input', detail=str(exc))
    return transact(path, command, payload, HANDLERS[command], fault=fault)
