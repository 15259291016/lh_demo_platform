"""BN-PERP-03-EXEC D01: official USD-M aggTrades parsing and gap accounting.

Stage 1 scope: verify parsing, maker/taker direction and event ordering on a
real Binance futures/um daily aggTrades package. Real perpetual REST/WebSocket
collection is BLOCKED in this environment (502 / timeout); A01 reconnect and
snapshot-recovery logic is accepted via an isolated synthetic sample.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import zipfile
from collections import Counter
from pathlib import Path

FIELDS = ['agg_trade_id', 'price', 'quantity', 'first_trade_id', 'last_trade_id',
          'transact_time', 'is_buyer_maker']
ROOT = Path(__file__).resolve().parents[1]


def sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def parse_aggtrades(zip_path: Path) -> dict:
    """Parse a futures/um daily aggTrades zip; validate order, direction and ids."""
    zip_path = Path(zip_path)
    with zipfile.ZipFile(zip_path) as zf:
        names = [n for n in zf.namelist() if n.lower().endswith('.csv')]
        if len(names) != 1:
            raise ValueError(f'expected exactly one CSV in aggTrades zip, got {names}')
        with zf.open(names[0]) as fh:
            reader = csv.DictReader(io.TextIOWrapper(fh, encoding='utf-8'))
            if reader.fieldnames != FIELDS:
                raise ValueError(f'aggTrades header mismatch: {reader.fieldnames}')
            rows = []
            for r in reader:
                rows.append({
                    'agg_trade_id': int(r['agg_trade_id']),
                    'price': float(r['price']),
                    'quantity': float(r['quantity']),
                    'first_trade_id': int(r['first_trade_id']),
                    'last_trade_id': int(r['last_trade_id']),
                    'transact_time': int(r['transact_time']),
                    'is_buyer_maker': r['is_buyer_maker'].strip().lower() == 'true',
                })
    return {'rows': rows, 'csv_entry': names[0]}


def gap_report(rows: list[dict]) -> dict:
    """Event-time and id continuity accounting for one UTC day of aggTrades."""
    if not rows:
        return {'count': 0}
    ids = [r['agg_trade_id'] for r in rows]
    ts = [r['transact_time'] for r in rows]
    id_reversals = sum(1 for a, b in zip(ids, ids[1:]) if b <= a)
    time_reversals = sum(1 for a, b in zip(ts, ts[1:]) if b < a)
    duplicate_ids = len(ids) - len(set(ids))
    # gaps between consecutive agg ids (aggTrades ids are usually contiguous)
    id_gaps = [(a, b) for a, b in zip(ids, ids[1:]) if b > a + 1]
    span = ids[-1] - ids[0] + 1 if ids[-1] >= ids[0] else 0
    missing = span - len(set(ids))
    direction = Counter('MAKER_SELL' if r['is_buyer_maker'] else 'TAKER_BUY' for r in rows)
    same_ms = sum(1 for a, b in zip(ts, ts[1:]) if b == a)
    return {
        'count': len(rows),
        'first_transact_ms': ts[0], 'last_transact_ms': ts[-1],
        'first_agg_id': ids[0], 'last_agg_id': ids[-1],
        'id_span': span, 'id_reversals': id_reversals,
        'time_reversals': time_reversals, 'duplicate_ids': duplicate_ids,
        'contiguous_id_gaps': len(id_gaps), 'id_gap_samples': id_gaps[:10],
        'missing_ids_in_span': missing,
        'direction_counts': dict(direction),
        'same_millisecond_pairs': same_ms,
        'note': ('is_buyer_maker=true means the buyer was the maker, i.e. the '
                 'aggressive side was a SELL; false means aggressive BUY. '
                 'Same-millisecond events keep their file (receipt) order.'),
    }


def write_input_manifest(zip_path: Path, url: str, parsed: dict, gaps: dict, out_dir: Path) -> Path:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    digest = sha256(zip_path)
    payload = {
        'kind': 'official_futures_um_aggTrades',
        'file': str(zip_path).replace('\\', '/'),
        'csv_entry': parsed['csv_entry'],
        'source_url': url,
        'sha256': digest,
        'size_bytes': Path(zip_path).stat().st_size,
        'row_count': len(parsed['rows']),
        'gap_report': gaps,
        'spot_stream_included': False,
    }
    path = out_dir / 'input_manifest.json'
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return path


# ---------- A01 isolated synthetic sample: reconnect + snapshot recovery ----------

def reconnect_sample() -> dict:
    """Deterministic synthetic depth-diff stream exercising A01 edge cases.

    Official Binance diff-stream rules after a gap: (1) take a fresh snapshot
    with lastUpdateId S; (2) drop buffered diffs with u <= S; (3) the first
    applied diff must satisfy U <= S+1 <= u; (4) thereafter apply only
    continuous diffs (U <= prev_u+1 <= u); (5) drop repeated update ids.
    """
    # (conn, seq, kind, u, U, bids, asks)
    events = [
        (1, 1, 'diff', 100, 100, {'5000': '1.0'}, {'5001': '2.0'}),
        (1, 2, 'diff', 101, 101, {'5000': '0.5'}, {}),
        (1, 3, 'diff', 103, 103, {}, {'5001': '1.5'}),      # gap: 102 missing -> disconnect
        (1, 4, 'diff', 104, 104, {'4999': '3.0'}, {}),      # buffered after gap
        (2, 1, 'snapshot', 104, None, {'5000': '0.5', '4999': '3.0'}, {'5001': '1.5'}),
        (2, 2, 'diff', 104, 104, {'5000': '9.9'}, {}),      # u <= S -> dropped
        (2, 3, 'diff', 105, 106, {'5000': '0.8'}, {}),      # U=106 > S+1=105 -> skipped
        (2, 4, 'diff', 106, 105, {'5000': '0.7'}, {}),      # 105<=105<=106 -> applied
        (2, 5, 'diff', 106, 106, {}, {'5001': '4.0'}),      # repeated u -> dedup
        (2, 6, 'diff', 107, 107, {}, {'5002': '5.0'}),      # continuous -> applied
    ]
    ledger = []
    book = {'bids': {}, 'asks': {}}
    gap_seen = False
    snapshot_id = None
    last_u = None
    applied_ids = set()
    for conn, seq, kind, u, U, bids, asks in events:
        action = 'applied'
        if kind == 'snapshot':
            book = {'bids': dict(bids), 'asks': dict(asks)}
            snapshot_id = u
            last_u = u
            gap_seen = True
            action = 'snapshot_replaced'
        elif snapshot_id is None:
            if last_u is None or u == last_u + 1:
                for p, q in bids.items():
                    book['bids'][p] = q
                for p, q in asks.items():
                    book['asks'][p] = q
                last_u = u
                applied_ids.add(u)
            else:
                gap_seen = True
                action = 'gap_detected'
        else:
            if u <= snapshot_id or u in applied_ids:
                action = 'dropped_before_snapshot' if u <= snapshot_id else 'duplicate_dropped'
            elif not (U <= last_u + 1 <= u):
                action = 'skipped_discontinuous'
            else:
                for p, q in bids.items():
                    book['bids'][p] = q
                for p, q in asks.items():
                    book['asks'][p] = q
                last_u = u
                applied_ids.add(u)
        ledger.append({'conn': conn, 'seq': seq, 'kind': kind, 'update_id': u,
                       'first_update_id': U, 'action': action})
    counts = Counter(e['action'] for e in ledger)
    return {
        'events': events, 'ledger': ledger, 'final_book': book,
        'gaps_detected': gap_seen,
        'dropped_before_snapshot': counts['dropped_before_snapshot'],
        'skipped_discontinuous': counts['skipped_discontinuous'],
        'duplicate_dropped': counts['duplicate_dropped'],
        'gap_detected_count': counts['gap_detected'],
        'applied_diff_count': counts['applied'],
        'pass': (gap_seen and book['bids'].get('5000') == '0.7'
                 and counts['dropped_before_snapshot'] >= 1
                 and counts['skipped_discontinuous'] >= 1
                 and counts['duplicate_dropped'] >= 1
                 and counts['gap_detected'] >= 1),
        'note': 'Isolated synthetic sample for A01; no real perpetual socket involved.',
    }
