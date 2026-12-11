"""Generate the second-rework candidate manifest with SHA-256 hashes."""
from __future__ import annotations

import hashlib
import json
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
FILES = [
    'backend/perp_research_data.py',
    'backend/perp_research_engine.py',
    'backend/perp_research_cli.py',
    'backend/tests/test_perp_research.py',
    'docs/perp_research/research_config.json',
    'docs/perp_research/data/manifest.json',
    'docs/perp_research/data/funding.csv',
    'docs/perp_research/data/candles_5m.csv',
    'docs/perp_research/data/candles_15m.csv',
    'docs/perp_research/data/candles_1h.csv',
    'docs/perp_research/data/mark_5m.csv',
    'docs/perp_research/output/summary.json',
    'docs/perp_research/output/variant_selection.json',
    'docs/perp_research/output/trades.csv',
    'docs/perp_research/output/equity.csv',
    'docs/perp_research/output/equity_drawdown.png',
    'docs/perp_research/output/cost_breakdown.png',
    'docs/perp_research/output/report.md',
    'docs/perp_research/SELF_TEST_RESULTS.json',
    'docs/perp_research/F06_F09_REGRESSION.json',
    'docs/perp_research/BN_PERP_01_SECOND_REWORK_DELIVERY.md',
    'docs/perp_research/BN_PERP_01_SECOND_REWORK_SUBMISSION.md',
    'docs/BN_PERP_01_HANDOFF_AND_OUTREACH.md',
    'docs/perp_research/rework_tmp/verify_second_rework.py',
    'docs/perp_research/rework_tmp/diagnose_f06.py',
    'docs/perp_research/rework_tmp/make_candidate_manifest.py',
    'docs/acceptance_evidence/bn_perp_01/official_package_probe_20261210.txt',
]


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1 << 20), b''):
            h.update(block)
    return h.hexdigest()


head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True).strip()
subject = subprocess.check_output(['git', 'log', '-1', '--format=%s'], cwd=ROOT, text=True).strip()
status = subprocess.check_output(['git', 'status', '--short'], cwd=ROOT, text=True).splitlines()
beijing = datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d %H:%M')

payload = {
    'locked_at_beijing': beijing,
    'branch': 'main',
    'head': head,
    'head_subject': subject,
    'scope': 'HEAD + 本地未提交候选；本轮按 F06-F09 整改并从空目录重跑，未提交、未推送。上一候选证据保留在 docs/perp_research/prev_round2/，本轮隔离复跑在 docs/perp_research/second_rework_tmp/。',
    'git_status': status,
    'file_sha256': {name: sha256(ROOT / name) for name in FILES},
    'environment': {'python': 'C:/Users/Administrator/.conda/envs/lh-demo-0.1/python.exe'},
    'commands': {
        'fetch': 'python backend/perp_research_cli.py fetch',
        'all': 'python backend/perp_research_cli.py all',
        'all_clean': 'python backend/perp_research_cli.py all --out-dir docs/perp_research/second_rework_tmp',
        'selftest': 'cd backend && python -m unittest tests.test_perp_research -v',
        'regression': 'cd backend && python -m unittest discover -s tests -p "test_*.py"',
        'evidence': 'python docs/perp_research/rework_tmp/verify_second_rework.py',
    },
    'changes': [
        'F06 closed-H1 trend direction at M15 confirmation',
        'F07 24h actual holding limit (288 M5 bars)',
        'F08 volatility label from most recently closed M15 at entry',
        'F09 filled-price equity, funding posting and single-counted execution attribution',
    ],
    'tests': {'targeted': '21/21 OK', 'backend_full': '140/140 OK', 'py_compile': 'OK',
              'clean_rerun': 'trades/equity/PNG byte-identical; JSON/Markdown differ only by generated_at'},
    'demo_gate': {'lowfreq_trend': False, 'bollinger': False, 'fast_attack': False},
    'r08': 'NOT_RUN',
    'previous_round': {'dir': 'docs/perp_research/prev_round2',
                       'candidate': 'docs/perp_research/prev_round2/candidate_version.json'},
}

out = ROOT / 'docs/perp_research/candidate_version.json'
out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
print(f'wrote {out} with {len(FILES)} hashes, head {head[:7]}')
