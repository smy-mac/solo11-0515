"""Local JSON CLI for the synthetic bridge ledger."""
import argparse
import json
import sqlite3
from pathlib import Path
from . import commands, demo, query, seed, storage

EXIT = {'ok':0, 'refused':3, 'conflict':4, 'retry':5}


def parser():
    main = argparse.ArgumentParser(description='离线合成桥梁训练台账')
    main.add_argument('--db', help='SQLite 路径')
    groups = main.add_subparsers(dest='group', required=True)
    groups.add_parser('init')
    groups.add_parser('seed').add_argument('--file', required=True)
    groups.add_parser('demo').add_argument('--case', required=True, choices=demo.CASES)
    history = groups.add_parser('history')
    history.add_argument('--at', type=int)
    history.add_argument('--scenario', default='training')
    for group in ('tendon','grout','support'):
        actions = groups.add_parser(group).add_subparsers(dest='action',required=True)
        for command in commands.HANDLERS:
            parts = command.split()
            if parts[0] == group and len(parts) == 2:
                actions.add_parser(parts[1]).add_argument('--file',required=True)
        status = actions.add_parser('status')
        status.add_argument('--id', required=True)
        status.add_argument('--at', type=int)
        status.add_argument('--scenario', default='training')
        if group == 'grout':
            batch = actions.add_parser('batch-status')
            batch.add_argument('--id',required=True)
            batch.add_argument('--at',type=int)
            batch.add_argument('--scenario',default='training')
        if group == 'support':
            transfer = actions.add_parser('transfer').add_subparsers(dest='transfer',required=True)
            for verb in ('plan','confirm'):
                transfer.add_parser(verb).add_argument('--file',required=True)
            check = actions.add_parser('check')
            check_actions = check.add_subparsers(dest='check_action', required=True)
            check_open = check_actions.add_parser('open')
            check_open.add_argument('--file', required=True)
            check_weigh = check_actions.add_parser('weigh')
            check_weigh.add_argument('--file', required=True)
            check_status = check_actions.add_parser('status')
            check_status.add_argument('--id', required=True)
            check_status.add_argument('--at', type=int)
            check_status.add_argument('--scenario', default='training')
    return main


def main():
    cli = parser()
    p = cli.parse_args()
    if p.group != 'demo' and not p.db:
        cli.error('--db is required')
    try:
        if p.group == 'init':
            result = storage.init(p.db)
        elif p.group == 'demo':
            result = demo.run(p.case)
        elif p.group == 'history':
            result = query.query(p.db,'history',at=p.at,scenario=p.scenario)
        elif p.group == 'support' and getattr(p, 'action', None) == 'check':
            if p.check_action == 'status':
                result = query.query(p.db, 'check', p.id, p.at, p.scenario)
            else:
                data = json.loads(Path(p.file).read_text(encoding='utf-8'))
                if not isinstance(data,dict):
                    raise ValueError('json_object_required')
                result = commands.execute(p.db, f'support check {p.check_action}', data)
        elif getattr(p,'action',None) in ('status','batch-status'):
            result = query.query(p.db, 'batch' if p.action=='batch-status' else p.group, p.id,p.at,p.scenario)
        else:
            data = json.loads(Path(p.file).read_text(encoding='utf-8'))
            if not isinstance(data,dict):
                raise ValueError('json_object_required')
            if p.group == 'seed':
                result = seed.seed(p.db,data)
            else:
                command = ' '.join(filter(None, (p.group,p.action,getattr(p,'transfer',None))))
                result = commands.execute(p.db,command,data)
    except storage.Refused as exc:
        result = exc.result
    except sqlite3.OperationalError:
        result = {'category':'retry','reason':'storage_failure'}
    except (OSError,ValueError,TypeError,IndexError,KeyError,ZeroDivisionError,sqlite3.IntegrityError) as exc:
        result = storage.conflict('invalid_input',detail=str(exc))
    print(storage.dump(result))
    return EXIT[result['category']]


if __name__ == '__main__':
    raise SystemExit(main())
