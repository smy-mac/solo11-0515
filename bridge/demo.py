"""Run recorded synthetic scenarios against the public command dispatcher."""
import json
import tempfile
from pathlib import Path
from . import commands, query, seed, storage

CASES = ('tendon-pass','tendon-hold','grout-pass','grout-hold','support-pass','support-hold',
         'forming','remeasure','partial-release','transfer-pass','transfer-noz')
FIXTURES = Path(__file__).resolve().parent.parent / 'fixtures'


def read(path):
    return json.loads(path.read_text(encoding='utf-8'))


def run(case):
    branches = {}
    for path in sorted(FIXTURES.glob(case+'-*.json')):
        recipe = read(path)
        if 'actions' not in recipe:
            continue
        with tempfile.TemporaryDirectory(prefix='bridge-') as tmp:
            db = Path(tmp)/'ledger.sqlite'
            storage.init(db)
            definitions = read(FIXTURES/recipe['seed'])
            seed.seed(db,definitions)
            trace = []
            for action in recipe['actions']:
                result = commands.execute(db,action['command'],action['payload'])
                trace.append({'command':action['command'],'request':action['payload']['request'],'result':result})
                if result['category'] != action['expect'] or ('reason' in action and result.get('reason') != action['reason']):
                    return {'category':'conflict','reason':'fixture_expectation_failed','case':case,'branch':path.stem,
                            'expected':action,'actual':result,'trace':trace}
            views = {}
            for group, definitions_key in [('tendon','tendons'),('grout','ducts'),('support','stages')]:
                for item in definitions.get(definitions_key,[]):
                    views[item['id']] = query.query(db,group,item['id'])
            branches[path.stem.removeprefix(case+'-')] = {'trace':trace,'ledgers':views}
    return {'category':'ok','case':case,'branches':branches}
