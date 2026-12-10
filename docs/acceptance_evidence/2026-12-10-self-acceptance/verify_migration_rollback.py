"""运营一期旧账本迁移与回退演练（脱敏副本，隔离账本）。

在 HEAD 基线账本副本上连续启动新版本两次，核对存量订单与余额；
新增一笔订单后，用 HEAD 基线代码在另一副本上演练回退，记录新增订单是否保留。
"""
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[3]
BACKEND = ROOT / 'backend'
EVIDENCE = ROOT / 'docs' / 'acceptance_evidence' / '2026-12-10-self-acceptance'
sys.path.insert(0, str(BACKEND))
os.environ.pop('BINANCE_EVENT_DB', None)

from event_contracts import EventContracts as NewContracts  # noqa: E402


def load_old(work):
    source = subprocess.check_output(
        ['git', 'show', 'HEAD:backend/event_contracts.py'], cwd=str(ROOT), text=True)
    path = work / 'old_event_contracts.py'
    path.write_text(source, encoding='utf-8')
    spec = importlib.util.spec_from_file_location('old_event_contracts', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.EventContracts.settle_due = lambda self, *args, **kwargs: []
    return module.OldContracts if hasattr(module, 'OldContracts') else module.EventContracts


def rows(path):
    import sqlite3
    con = sqlite3.connect(path)
    con.row_factory = sqlite3.Row
    out = [dict(r) for r in con.execute('''SELECT id,status,price_source,expires_at,
        settlement_at,profit FROM contracts ORDER BY id''')]
    con.close()
    return out


def tables(path):
    import sqlite3
    con = sqlite3.connect(path)
    out = [r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
    con.close()
    return out


def main():
    now = 1_800_000_000_000
    result = {'checked_at_beijing': time.strftime('%Y-%m-%d %H:%M:%S', time.localtime()),
              'source': 'git HEAD 基线 + 2026-12-10 候选版本', 'environment': '临时目录脱敏副本'}
    with tempfile.TemporaryDirectory(prefix='event_migration_') as td:
        work = Path(td)
        old_root = work / 'old_root'
        old_root.mkdir()
        OldContracts = load_old(work)
        old = OldContracts(old_root)
        legacy_db = old_root / 'runtime' / 'binance_event_paper.sqlite3'
        with old._db() as db:
            db.execute('''INSERT INTO contracts(symbol,direction,amount,payout_rate,entry_price,
                opened_at,expires_at,status,price_source,settlement_price,settlement_at,profit,
                settled_recorded_at,strategy_id)
                VALUES ('BTCUSDT','UP','10','0.8','100',?,?,'win','usdm_futures','110',?,'8.00',?,NULL)''',
                       (now - 1200000, now - 600000, now - 599000, now - 598000))
        before_rows = rows(legacy_db)
        before_account = {k: str(v) for k, v in old.account().items()}
        result['before_upgrade'] = {'orders': before_rows, 'account': before_account,
                                    'tables': tables(legacy_db)}

        new_db = work / 'new_root' / 'runtime' / 'binance_event_paper.sqlite3'
        new_db.parent.mkdir(parents=True)
        shutil.copy2(legacy_db, new_db)
        os.environ['BINANCE_EVENT_DB'] = str(new_db)
        first = NewContracts(work / 'new_root')
        second = NewContracts(work / 'new_root')
        after_rows = rows(new_db)
        after_account = {k: str(v) for k, v in second.account().items()}
        new_tables = ['event_market_quotes', 'event_settlement_attempts']
        result['after_two_starts'] = {
            'orders': after_rows, 'account': after_account,
            'new_tables_present': {name: name in tables(new_db) for name in new_tables},
            'startup_count': 2,
        }
        result['data_preserved'] = (after_rows == before_rows and after_account == before_account
                                    and all(result['after_two_starts']['new_tables_present'].values()))

        with patch.object(second, 'quote', return_value={'price': '100', 'time': now}), \
             patch('event_contracts.time.time', return_value=now / 1000):
            added = second.open('BTCUSDT', 'UP', 10)
        result['added_order'] = {k: added[k] for k in ('id', 'status', 'price_source',
                                                       'opened_at', 'expires_at')}

        rollback_root = work / 'rollback_root'
        rollback_db = rollback_root / 'runtime' / 'binance_event_paper.sqlite3'
        rollback_db.parent.mkdir(parents=True)
        shutil.copy2(new_db, rollback_db)
        rollback = OldContracts(rollback_root)
        rollback_rows = rollback.list()['contracts']
        ids = [r['id'] for r in rollback_rows]
        result['rollback'] = {
            'visible_order_ids': ids,
            'legacy_order_retained': before_rows[0]['id'] in ids,
            'new_order_retained': added['id'] in ids,
            'account': {k: str(v) for k, v in rollback.account().items()},
            'extra_tables_ignored': all(name in tables(rollback_db) for name in new_tables),
        }
    os.environ.pop('BINANCE_EVENT_DB', None)
    path = EVIDENCE / 'migration_rollback.json'
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding='utf-8')
    ok = (result['data_preserved'] and result['rollback']['legacy_order_retained']
          and result['rollback']['new_order_retained'] and result['rollback']['extra_tables_ignored'])
    print(('PASS' if ok else 'FAIL') + ' 旧账本迁移与回退演练')
    print(json.dumps(result, ensure_ascii=False, indent=2))
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
