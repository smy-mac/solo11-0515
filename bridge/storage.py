"""Exact input, transactional requests, and entity persistence."""
import json
import re
import sqlite3
from contextlib import closing
from fractions import Fraction


class Refused(Exception):
    def __init__(self, reason, **details):
        self.result = {'category': 'refused', 'reason': reason, **details}


def require(ok, reason, **details):
    if not ok:
        raise Refused(reason, **details)


def q(value, minimum=None):
    if not (type(value) is int or isinstance(value, Fraction) or (
        isinstance(value, str) and re.fullmatch(r'[+-]?(?:[0-9]+(?:\.[0-9]+)?|[0-9]+/[0-9]+)', value)
    )):
        raise ValueError('invalid_quantity')
    result = Fraction(value)
    if minimum is not None and result < minimum:
        raise ValueError('quantity_below_minimum')
    return result


def minute(value):
    if type(value) is not int or value < 0:
        raise ValueError('invalid_minute_or_sequence')
    return value


def name(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError('invalid_identity')
    return value


def window(value, bounds):
    return q(bounds[0]) <= value <= q(bounds[1])


def canonical(value):
    if isinstance(value, dict):
        return {name(key): canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [canonical(item) for item in value]
    if isinstance(value, float):
        raise ValueError('floating_json_number')
    return value


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=_exact)


def _exact(value):
    if isinstance(value, Fraction):
        return str(value)
    raise TypeError(type(value).__name__)


ENTITIES = '''scenario rule_version tendon jack_calibration tension_step elongation_observation
anchor_slip tendon_unload grout_batch grout_specimen duct vent injection_event retained_share
outflow support construction_stage beam matrix_version support_presence load_event
reaction_observation release_step transfer_plan support_unit support_dispatch'''.split()


def connect(path):
    db = sqlite3.connect(path, timeout=2, isolation_level=None)
    db.execute('PRAGMA foreign_keys=ON')
    return db


def init(path):
    with closing(connect(path)) as db:
        version = db.execute('PRAGMA user_version').fetchone()[0]
        if version not in (0, 1):
            raise ValueError('unsupported_schema')
        tables = '\n'.join(f'''CREATE TABLE IF NOT EXISTS {table}(
            id TEXT PRIMARY KEY, data TEXT NOT NULL,
            evidence TEXT REFERENCES event(request));''' for table in ENTITIES)
        db.executescript(f'''BEGIN IMMEDIATE;
        CREATE TABLE IF NOT EXISTS event(
            request TEXT PRIMARY KEY, scenario TEXT NOT NULL, minute INTEGER NOT NULL,
            seq INTEGER NOT NULL, command TEXT NOT NULL, payload TEXT NOT NULL,
            result TEXT, UNIQUE(scenario,minute,seq));
        CREATE TABLE IF NOT EXISTS replay(
            request TEXT PRIMARY KEY, command TEXT NOT NULL, payload TEXT NOT NULL, result TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS receipt(
            id TEXT PRIMARY KEY, command TEXT NOT NULL, payload TEXT NOT NULL,
            request TEXT NOT NULL REFERENCES event(request));
        CREATE TABLE IF NOT EXISTS revision(
            ordinal INTEGER PRIMARY KEY, entity TEXT NOT NULL, id TEXT NOT NULL,
            data TEXT, evidence TEXT REFERENCES event(request));
        CREATE INDEX IF NOT EXISTS revision_lookup ON revision(entity,id,ordinal);
        {tables}
        PRAGMA user_version=1;
        COMMIT;''')
    return {'category': 'ok', 'schema': 1}


class Ledger:
    def __init__(self, db, request=None, at=None):
        self.db = db
        self.request = request
        self.at = at

    def get(self, table, key):
        if self.at is None:
            row = self.db.execute(f'SELECT data FROM {table} WHERE id=?', (key,)).fetchone()
        else:
            row = self.db.execute('''SELECT revision.data FROM revision LEFT JOIN event ON evidence=request
                WHERE entity=? AND id=? AND (evidence IS NULL OR minute<=?) ORDER BY ordinal DESC LIMIT 1''',
                                  (table, key, self.at)).fetchone()
        return json.loads(row[0]) if row and row[0] is not None else None

    def need(self, table, key):
        value = self.get(table, key)
        require(value is not None, 'unknown_' + table, object=key)
        return value

    def all(self, table):
        if self.at is None:
            return [json.loads(row[0]) for row in self.db.execute(f'SELECT data FROM {table} ORDER BY rowid')]
        rows = self.db.execute('SELECT DISTINCT id FROM revision WHERE entity=? ORDER BY ordinal', (table,))
        return [item for (key,) in rows if (item := self.get(table, key)) is not None]

    def put(self, table, key, value, *, new=False):
        if new:
            require(self.get(table, key) is None, 'duplicate_' + table, object=key)
        self.db.execute(f'''INSERT INTO {table}(id,data,evidence) VALUES(?,?,?)
            ON CONFLICT(id) DO UPDATE SET data=excluded.data,evidence=excluded.evidence''',
                        (key, dump(value), self.request))
        self.revision(table, key, dump(value))

    def revision(self, table, key, data):
        self.db.execute('INSERT INTO revision(entity,id,data,evidence) VALUES(?,?,?,?)',
                        (table, key, data, self.request))

    def delete(self, table, key):
        self.db.execute(f'DELETE FROM {table} WHERE id=?', (key,))
        self.revision(table, key, None)

    def history(self, scenario, at=None):
        query = 'SELECT command,payload,result FROM event WHERE scenario=?'
        params = [scenario]
        if at is not None:
            query += ' AND minute<=?'
            params.append(at)
        return [dict(command=c, payload=json.loads(p), result=json.loads(r))
                for c, p, r in self.db.execute(query + ' AND result IS NOT NULL ORDER BY minute,seq', params)]


def transact(path, command, payload, handler, *, fault=None):
    try:
        p = canonical(payload)
        if not isinstance(p, dict):
            raise ValueError('json_object_required')
        request = name(p['request'])
        scenario = name(p.get('scenario', 'training'))
        when = minute(p['minute']), minute(p['seq'])
        body = dump(p)
        identity = p.get('receipt')
        physical = dump({k: v for k, v in p.items() if k not in {'request', 'seq'}})
        if identity is not None:
            name(identity)
        with closing(connect(path)) as db:
            db.execute('BEGIN IMMEDIATE')
            prior = db.execute('SELECT command,payload,result FROM event WHERE request=? UNION ALL '
                               'SELECT command,payload,result FROM replay WHERE request=?', (request, request)).fetchone()
            if prior:
                return json.loads(prior[2]) if prior[:2] == (command, body) else conflict('request_conflict')
            if identity is not None:
                prior = db.execute('''SELECT receipt.command,receipt.payload,event.result FROM receipt
                    JOIN event USING(request) WHERE receipt.id=?''', (identity,)).fetchone()
                if prior:
                    result = json.loads(prior[2]) if prior[:2] == (command, physical) else conflict('receipt_conflict')
                    db.execute('INSERT INTO replay VALUES(?,?,?,?)', (request, command, body, dump(result)))
                    db.commit()
                    return result
            latest = db.execute('SELECT minute,seq FROM event WHERE scenario=? ORDER BY minute DESC,seq DESC LIMIT 1',
                                (scenario,)).fetchone()
            if latest and when <= latest:
                return conflict('event_order_conflict')
            db.execute('INSERT INTO event VALUES(?,?,?,?,?,?,NULL)', (request, scenario, *when, command, body))
            db.execute('SAVEPOINT business')
            try:
                ledger = Ledger(db, request)
                ledger.need('scenario', scenario)
                result = {'category': 'ok', **handler(ledger, p)}
            except Refused as exc:
                db.execute('ROLLBACK TO business')
                result = exc.result
            db.execute('RELEASE business')
            result.update(evidence=request, minute=when[0], seq=when[1])
            if identity is not None and (result['category'] == 'ok' or result.get('consume_receipt')):
                db.execute('INSERT INTO receipt VALUES(?,?,?,?)', (identity, command, physical, request))
            db.execute('UPDATE event SET result=? WHERE request=?', (dump(result), request))
            if fault:
                try:
                    fault()
                except Exception as exc:
                    raise sqlite3.OperationalError('injected_storage_failure') from exc
            db.commit()
            return json.loads(dump(result))
    except (sqlite3.OperationalError, OSError):
        return {'category': 'retry', 'reason': 'storage_failure'}
    except (ValueError, KeyError, TypeError, IndexError, ZeroDivisionError, OverflowError, sqlite3.IntegrityError) as exc:
        return conflict('invalid_input', detail=str(exc))


def conflict(reason, **details):
    return {'category': 'conflict', 'reason': reason, **details}


def sample_order(p):
    order = minute(p.get('sample', p['minute'])), minute(p.get('sample_seq', p['seq']))
    if order > (p['minute'], p['seq']):
        raise ValueError('future_sample_order')
    return order


def sample(p):
    return sample_order(p)[0]


def receipt(p):
    name(p['receipt'])
    if 'witness' in p:
        name(p['witness'])


def linked(l, table, field, key):
    return [row for row in l.all(table) if row[field] == key]
