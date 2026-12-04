"""Public command dispatcher used by CLI, fixtures, and integration tests."""
from . import anchorage, batches, filling, hose, reactions, release, tension
from .storage import conflict, q, transact

HANDLERS = {
    'tendon step': tension.step, 'tendon assess': anchorage.assess, 'tendon unload': tension.unload,
    'tendon lock': anchorage.lock,
    'grout mix': batches.mix, 'grout specimen': batches.specimen, 'grout inject': filling.inject,
    'grout interrupt': filling.interrupt, 'grout finish': filling.finish,
    'grout hose': hose.register, 'grout stroke': hose.stroke,
    'support load': reactions.load, 'support observe': reactions.observe,
    'support transfer plan': release.plan, 'support transfer confirm': release.confirm,
    'support reinstall': release.reinstall, 'support reconcile': release.reconcile, 'support close': release.close,
}


QUANTITIES = {
    'tendon step': ('pressure',), 'tendon assess': ('elongation.*',), 'tendon lock': ('slip.*',),
    'grout mix': ('water', 'powder'), 'grout specimen': ('value',),
    'grout inject': ('input', 'pressure', 'outlets.*.volume', 'outlets.*.flow'),
    'grout hose': ('capacity', 'arrangements.*.*.volume'),
    'grout stroke': ('input', 'pressure', 'outlets.*.volume', 'outlets.*.flow'),
    'support load': ('value',), 'support observe': ('reactions.*', 'displacements.*'),
    'support reconcile': ('reactions.*', 'displacements.*'),
    'support transfer confirm': ('reactions.*', 'displacements.*'),
}


def normalize(data, keys):
    keys = keys.split('.')
    if isinstance(data, list):
        if keys[0] != '*':
            raise ValueError('invalid_quantity_path')
        return [normalize(item, '.'.join(keys[1:])) for item in data]
    if not isinstance(data, dict):
        raise ValueError('json_object_required')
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
