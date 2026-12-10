"""事件合约诊断的 AI 解读：只读快照，绝不接触下单/启停/风控接口。

与 ai_advisor.py 共用 Agent 骨架，但工具集只有本轮快照，且是内存里的 JSON 文本；
模型拿到的是一个封闭证据世界，引用只能来自 evidence_id 列表。
"""
import json
import os
import re
import sys
import time
from decimal import Decimal, InvalidOperation
from threading import Lock

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AGENT_ROOT = os.environ.get('AI_AGENT_DEMO_ROOT', r'E:\code\python\AI_agent_demo')
if AGENT_ROOT not in sys.path:
    sys.path.insert(0, AGENT_ROOT)

from src.tools import ToolRegistry, ToolSpec          # noqa: E402
from src.llm import OllamaLLM                          # noqa: E402
from src.memory import Memory                          # noqa: E402
from src.agent import ReActAgent                       # noqa: E402
from src.observability import EventLog                 # noqa: E402

EXPLAIN_LOCK = Lock()
DOMAIN_PROMPT = """你是事件合约策略诊断助手。用户已经看到系统诊断快照，你只负责基于同一份证据解释它。

## 硬约束
- 你只能解释，不能下单、不能启停策略、不能改风控、不能恢复。可用工具只有本轮快照的只读查询。
- 只能引用 get_snapshot 返回的 evidence_id；不得编造订单号、金额、比率、次数或时间。
- 快照里没有的数据就说"快照未提供"，不要推测。数字和时间以系统证据区为准，你只复述并解释因果。
- 当前暂停原因按 current_status.reasons 的具体原因码解释。连续亏损、每日止损、每日止盈是不同原因。
- HOLD 表示本轮观望，不产生订单，也不代表持有任何仓位；只能说观望/未开仓，不得说持有、持仓或保持仓位。

## 流程
1. 调用 get_snapshot 拿到本轮快照；需要核对某条证据时调用 get_evidence。
2. 结合 current_status、latest_decisions、window 说明发生了什么、依据是什么、下一步去哪里核对。
3. action=finish，final_answer 必须是下面三段中文：

【发生了什么】一到两句，说清当前状态和最近一次拦截/决策。
【依据是什么】列出引用的 evidence_id，每个配一句证据内容说明。
【去哪里核对】指出要看的订单 ID 或风控项；不需要核对写"无"。

## 引用格式
在【依据是什么】段落里用 `evidence_id: 说明` 逐条列出，必须是快照中真实存在的 ID。"""


class ExplainBusy(RuntimeError):
    pass


class SnapshotExpired(RuntimeError):
    pass


class IncompleteExplain(RuntimeError):
    """输出校验失败（三段不全或引用越界）→ 502「解读结果校验失败」。"""


class ModelUnavailable(RuntimeError):
    """Ollama 离线/超时/调用异常 → 502「模型暂不可用」。"""


def build_registry(snapshot):
    """工具集只有两个只读查询，数据源是传入的快照对象。"""
    reg = ToolRegistry(os.path.join(ROOT_DIR, 'workspace'), default_timeout=15.0)
    for name in ('read_file', 'write_file'):
        reg._tools.pop(name, None)

    def get_snapshot():
        # 裁剪掉没有诊断价值的内部字段，只给模型证据与结论所需内容。
        return {'snapshot_id': snapshot['snapshot_id'], 'as_of_beijing': snapshot['as_of_beijing'],
                'process': snapshot['process'], 'current_status': snapshot['current_status'],
                'latest_decisions': snapshot['latest_decisions'], 'last_block': snapshot['last_block'],
                'window': snapshot['window'], 'coverage': snapshot['coverage'],
                'evidence_ids': [e['evidence_id'] for e in snapshot['evidence']]}

    def get_evidence(evidence_id):
        for e in snapshot['evidence']:
            if e['evidence_id'] == evidence_id:
                return e
        return {'error': '本轮快照不存在该证据 ID', 'evidence_id': evidence_id}

    reg.register(ToolSpec('get_snapshot', get_snapshot, '返回本轮诊断快照的只读摘要',
                          {'type': 'object', 'properties': {}}))
    reg.register(ToolSpec('get_evidence', get_evidence, '按证据 ID 查看本轮快照内的单条证据',
                          {'type': 'object', 'properties': {
                              'evidence_id': {'type': 'string', 'description': '本轮快照中的 evidence_id'}},
                           'required': ['evidence_id']}))
    # 红线自检：任何写工具或下单语义的名字都让装配失败。
    writable = [s.name for s in reg._tools.values() if s.side_effect]
    trade_like = [n for n in reg.names()
                  if any(k in n.lower() for k in ('order', 'trade', 'buy', 'sell', 'file', 'resume', 'config'))]
    if writable or trade_like:
        raise RuntimeError(f'AI 解读出现越权工具: 有副作用={writable} 疑似写操作={trade_like}')
    return reg


def _validate_hold_claim(answer, snapshot):
    """HOLD 是观望：没有对应未平仓订单时，不得解读成持有/持仓。

    证据里有 direction=HOLD 的决策且无该标的 open 订单，两者共同构成"未持有"；
    只按标的短名邻近匹配持有断言，避免"ETH 未持仓、BTC 持仓"这类正确表述被误伤。
    """
    hold_symbols = set()
    open_symbols = set()
    for e in snapshot.get('evidence') or []:
        fields = e.get('fields') or {}
        symbol = fields.get('symbol')
        if not symbol:
            continue
        if (e.get('kind') == 'decision'
                and str(fields.get('direction', '')).upper() == 'HOLD'
                and str(fields.get('result', '')).lower() != 'opened'):
            hold_symbols.add(symbol)
        if e.get('kind') == 'order' and str(fields.get('status', '')).lower() == 'open':
            open_symbols.add(symbol)
    # latest_decisions 是给模型的主要视图，证据被裁剪时仍从这里取 HOLD。
    for symbol, d in (snapshot.get('latest_decisions') or {}).items():
        if (isinstance(d, dict) and str(d.get('direction', '')).upper() == 'HOLD'
                and not d.get('contract')):
            hold_symbols.add(symbol)
    aliases = {'BTCUSDT': ('BTC', '比特币'), 'ETHUSDT': ('ETH', '以太坊')}
    holding = r'(?:保持持有|继续持有|持有仓位|持仓|持有)'
    position = r'(?:未平仓订单|未平仓仓位|持仓订单|持仓仓位)'
    # 只看断言词紧邻的否定：中间隔了转折（「没有开新仓但继续持有」）时，
    # 前面的否定不作用于后面的持有断言，仍须拦截。
    negation = r'(?:不|没|未|无|非|无需|不需|不必|不建议|不宜|并非|并未|没有)\s*$'
    for symbol in hold_symbols - open_symbols:
        for name in aliases.get(symbol, (symbol,)):
            claims = (
                rf'{re.escape(name)}[^，。；\n]{{0,24}}?(?P<claim>{holding})',
                rf'(?P<claim>{holding})[^，。；\n]{{0,12}}?{re.escape(name)}',
                rf'{re.escape(name)}[^，。；\n]{{0,24}}?(?:(?:仍有|还有|存在|有)\s*)?(?P<claim>{position})',
                rf'(?P<claim>{position})[^，。；\n]{{0,12}}?{re.escape(name)}',
            )
            for pattern in claims:
                for m in re.finditer(pattern, answer):
                    nearby = answer[max(0, m.start('claim') - 6):m.start('claim')]
                    if re.search(negation, nearby):
                        continue
                    raise IncompleteExplain('AI 解读把观望(HOLD)说成持有持仓，与系统证据矛盾')


_CN_DIGITS = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5,
              '六': 6, '七': 7, '八': 8, '九': 9}


def _cn_number(text):
    """把阿拉伯数字或中文数字（含十/十几/几十）转为整数，无法解析返回 None。"""
    if text is None:
        return None
    text = str(text).strip()
    if text.isdigit():
        return int(text)
    if text == '十':
        return 10
    if '十' in text:
        left, _, right = text.partition('十')
        tens = _CN_DIGITS.get(left, 1) if left else 1
        ones = _CN_DIGITS.get(right, 0) if right else 0
        return tens * 10 + ones
    if len(text) == 1 and text in _CN_DIGITS:
        return _CN_DIGITS[text]
    return None


def _validate_numbers(answer, snapshot):
    """金额与连亏笔数以系统证据为准，不得在解读里改写。"""
    status = snapshot.get('current_status') or {}
    raw = status.get('daily_pnl')
    if raw not in (None, ''):
        try:
            actual_loss = abs(Decimal(str(raw)))
        except (InvalidOperation, ValueError):
            actual_loss = None
        if actual_loss is not None:
            amount_claim = (r'(?P<prefix>累计|净|总|日|当日)?\s*(?:亏损|损失)\s*'
                            r'(?P<amount>[\d.]+)\s*(?P<unit>USDT|U)?')
            for m in re.finditer(amount_claim, answer):
                # 必须由金额语境限定：否则「连续亏损 3 笔」里的 3 会被当成金额。
                if not m.group('unit') and not m.group('prefix'):
                    continue
                # 单笔语境必须紧邻金额断言：「三笔各亏损 10 U」是逐笔复述；
                # 「连亏 3 笔、亏损 80 U」里的 3 是笔数，80 仍是累计金额。
                before = answer[max(0, m.start() - 6):m.start()]
                if re.search(r'(?:每笔|单笔|一笔|各|[二三四五六七八九十\d]+\s*笔)\s*$', before):
                    continue
                # 限额语境由日限额校验处理，不在这里比对累计口径。
                if re.search(r'限额|上限|止损|止盈|预算|未达|未触及|未到', answer[m.end():m.end() + 8]):
                    continue
                try:
                    claimed = Decimal(m.group('amount'))
                except InvalidOperation:
                    continue
                if claimed != actual_loss:
                    raise IncompleteExplain('AI 解读的亏损金额与系统快照不一致')
    # 当前连亏笔数以 current_status.reasons 里当前暂停引用的证据为准。
    # 历史暂停（可能笔数更大）不能参与，否则错误的 5 笔放行、正确的 3 笔被拒。
    # 仅当快照未给出 reason.evidence_ids（简化快照）时才回退到全部 risk 证据。
    status_reasons = status.get('reasons') or []
    pause_reason = next((r for r in status_reasons
                         if isinstance(r, dict) and r.get('code') == 'consecutive_losses'), None)
    all_risks = [e for e in (snapshot.get('evidence') or [])
                 if e.get('kind') == 'risk'
                 and (e.get('fields') or {}).get('reason_code') == 'consecutive_losses']
    cited_risks = None
    if pause_reason is not None and pause_reason.get('evidence_ids'):
        cited_eids = [x for x in pause_reason['evidence_ids'] if x.startswith('risk:')]
        if cited_eids:
            cited_risks = [e for e in all_risks if e.get('evidence_id') in cited_eids]
    source_risks = cited_risks if cited_risks is not None else all_risks
    streak = max((len((e.get('fields') or {}).get('contract_ids') or []) for e in source_risks),
                 default=0)
    if streak:
        for m in re.finditer(r'(?:连亏|连续亏损)\s*(?:次数)?\s*(\d+|[一二三四五六七八九十]+)\s*(?:笔|次)', answer):
            claimed = _cn_number(m.group(1))
            if claimed is not None and claimed != streak:
                raise IncompleteExplain('AI 解读的连亏笔数与系统快照不一致')


def _validate_facts(answer, snapshot):
    """逐项核对解读声称触发的日级风控原因，以及 HOLD 是否被说成持有。"""
    status = snapshot.get('current_status') or {}
    codes = {r.get('code') for r in (status.get('reasons') or []) if isinstance(r, dict)}
    day = r'(?:每日|当天|当日|日)\s*'
    threshold = r'(?:限额|上限|阈值|线)'
    budget = r'(?:风险|亏损)?\s*预算'
    named_limit = rf'{day}(?:止损|止盈)(?:\s*{threshold})?'
    other_limit = rf'(?:{day})?(?:(?:亏损|盈利|利润)\s*)?{threshold}'
    limit = rf'(?:{named_limit}|(?:{day})?{budget}|{other_limit})'
    trigger = r'(?:达到|已达|触及|超过|触发|撞上|启动)'
    limit_claim = (rf'{trigger}\s*了?\s*(?:[\d.]+\s*(?:USDT|U)?\s*)?{limit}'
                   rf'|{limit}\s*(?:已|被)?\s*(?:{trigger}|导致|造成)')
    # 「连续亏损次数达到上限」说的是策略连亏计数阈值，不是日级金额限额；
    # 先把这类区间标出来，命中其中的匹配不参与日限额核对，避免正确解读被拒。
    streak_claim = (r'(?:连续|连亏|连败|亏损)[^，。；\n]{0,10}?(?:次数|笔数|笔)\s*'
                    r'(?:达到|已达|触及|超过|触发)?\s*了?\s*(?:上限|阈值|线|限额)')
    streaks = [m.span() for m in re.finditer(streak_claim, answer)]
    for m in re.finditer(limit_claim, answer):
        if any(a <= m.start() and m.end() <= b for a, b in streaks):
            continue
        prefix = answer[max(0, m.start() - 8):m.start()]
        if re.search(r'(?:未|没|尚未|并未|没有|并非|不是)(?:由|因|被)?\s*$', prefix):
            continue
        claim = m.group()
        if '预算' in claim:
            required = {'daily_risk_budget'}
        elif re.search(r'止损|亏损', claim):
            required = {'daily_loss_limit'}
        elif re.search(r'止盈|盈利|利润', claim):
            required = {'daily_profit_limit'}
        else:
            required = {'daily_loss_limit', 'daily_profit_limit', 'daily_risk_budget'}
        if codes.isdisjoint(required):
            raise IncompleteExplain('AI 解读声称触发的日级风控原因与系统证据矛盾')
    _validate_hold_claim(answer, snapshot)
    _validate_numbers(answer, snapshot)


def _sections(answer):
    """按段标题切分，保留段内所有行；只取首行的旧写法会丢多行引用。"""
    text = answer or ''
    heads = list(re.finditer(r'^\s*【(发生了什么|依据是什么|去哪里核对)】[ \t]*', text, re.MULTILINE))
    return [(m.group(1), text[m.end():heads[i + 1].start() if i + 1 < len(heads) else len(text)].strip())
            for i, m in enumerate(heads)]


def _validate(answer, snapshot):
    """解析三段与引用；引用必须是本轮快照里的 ID。

    v1.1 §3.2：空证据快照允许空引用，只说明已有结构化状态及数据缺口。
    """
    sections = _sections(answer)
    if [name for name, _ in sections] != ['发生了什么', '依据是什么', '去哪里核对']:
        raise IncompleteExplain('AI 解读未生成完整三段结构')
    valid = {e['evidence_id'] for e in snapshot['evidence']}
    if not valid:
        return  # 空证据快照：允许零引用。
    # 整个对外解读都算对外承诺：三段里任何一行出现越界引用都要拦，按序去重。
    cited = list(dict.fromkeys(re.findall(r'\b((?:dec|risk|err|order):\d+)\b', answer)))
    if not cited or not set(cited).issubset(valid):
        raise IncompleteExplain('AI 解读引用了本轮快照之外的证据')
    _validate_facts(answer, snapshot)


def fallback(snapshot):
    """空证据快照的系统说明（v1.1 §3.2）：不调用模型，回传同一 snapshot_id。"""
    status = snapshot['current_status']
    last = snapshot['last_block']
    summary = f"当前状态：{status['label']}。"
    if status['reasons']:
        summary += '原因：' + '、'.join(r['label'] for r in status['reasons']) + '。'
    if last:
        summary += f"最近一次拦截：{last['symbol']} {last['reason']}（{last['decided_beijing']}）。"
    else:
        summary += '本轮快照没有拦截记录。'
    summary += '本轮快照没有可引用证据，以上仅为结构化状态说明。'
    return {'snapshot_id': snapshot['snapshot_id'], 'summary': summary,
            'evidence_ids': [], 'next_step': '请查看下方系统诊断与订单列表。',
            'answer': '', 'elapsed': 0, 'degraded': True}


def explain(snapshot, model='qwen3.5:4b'):
    """v1.1：输出回传 snapshot_id；模型不可用/校验失败抛专用异常由路由映射 502。"""
    if not EXPLAIN_LOCK.acquire(blocking=False):
        raise ExplainBusy('已有 AI 解读正在执行，请稍后重试')
    started = time.monotonic()
    try:
        if not snapshot.get('evidence'):
            return fallback(snapshot)
        cfg = {'llm': {'base_url': os.environ.get('OLLAMA_BASE_URL', 'http://localhost:11434'),
                       'model': model, 'think': False, 'num_ctx': 8192, 'temperature': 0}}
        try:
            tools = build_registry(snapshot)
            agent = ReActAgent(OllamaLLM(cfg), tools, Memory(keep_recent=8),
                               work_dir=ROOT_DIR, verbose=False, max_steps=8,
                               domain_prompt=DOMAIN_PROMPT)
            answer = agent.run(
                f'请解读快照 {snapshot["snapshot_id"]}（查询时间 {snapshot["as_of_beijing"]}）。'
                '只能用本轮快照的证据，按三段契约输出。')
        except Exception as exc:
            raise ModelUnavailable(f'模型暂不可用：{type(exc).__name__}') from exc
        _validate(answer, snapshot)
        summary, reason, next_step = '', '', ''
        for name, text in _sections(answer):
            if name == '发生了什么':
                summary = text
            elif name == '依据是什么':
                reason = text
            else:
                next_step = text
        # 引用按全文出现顺序去重；多行引用在整段里都已校验过合法性。
        ids = list(dict.fromkeys(re.findall(r'\b((?:dec|risk|err|order):\d+)\b', answer)))
        return {'snapshot_id': snapshot['snapshot_id'], 'summary': summary,
                'evidence_ids': ids, 'next_step': next_step,
                'answer': answer, 'elapsed': round(time.monotonic() - started, 2)}
    finally:
        EXPLAIN_LOCK.release()


def explain_safe(snapshot, model='qwen3.5:4b'):
    """路由入口：只透传专用异常（Busy/Expired/Incomplete/ModelUnavailable）。"""
    return explain(snapshot, model)
