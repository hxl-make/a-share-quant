"""#43 共用同一证券的真实持仓。唯有建仓策略有权决定退出。"""

from collections import Counter
from dataclasses import replace

from aquant.engine.ledger import Mark, ZERO
from aquant.engine.portfolio import _order
from aquant.models import Side
from aquant.rolling import CAPITAL, _Member, replay
from aquant.strength_study import allocation

E = "c_weight"
ANCHOR = "ma_anchor_break"
OWNERS = (E, ANCHOR)
SHARED = {"shared": 10, "reserve": 5}


class _Duo:
    """在信号日封闭决策，开盘受阻也不得重新选择同股的另一条信号。"""

    def __init__(self, selected, first, last, outgoing, conflicts):
        self.first_day, self.last_day, self.outgoing = first, last, outgoing
        self.parts = {k: _Member(k, allocation(k)[1], selected, first, last, outgoing) for k in OWNERS}
        self.last = self.owner = None
        self.exit_basis = {}
        self.conflicts = conflicts

    def _record(self, view, chosen, blocked, reason):
        self.conflicts.append(dict(date=view.as_of, symbol=view.symbol, reason=reason,
                                   chosen=chosen, blocked=blocked))

    def _select(self, owner, intents):
        if intents:
            signal = self.parts[owner].last
            self.last = replace(signal, evidence=dict(signal.evidence, owner=owner))
        return intents

    def on_close(self, view, portfolio):
        if not self.first_day <= view.as_of <= self.last_day:
            if portfolio.has_position:
                self.exit_basis = {"owner": self.owner}
            return []
        if portfolio.has_position:
            if self.owner is None:
                if self.last is None or self.last.intent.side != Side.BUY:
                    raise ValueError("持仓缺少建仓归属。")
                self.owner = self.last.evidence["owner"]
            owner = self.owner
            other = ANCHOR if owner == E else E
            exits = self.parts[owner].on_close(view, portfolio)
            self.exit_basis = dict(self.parts[owner].exit_basis, owner=owner)
            # 仅为解释冲突，在另一策略的空仓视角检查是否也有买入条件。永不提交该委托。
            flat = replace(portfolio, has_position=False, has_pending_exit=False, shares_total=0,
                           shares_sellable=0, entry_price_aligned=None, entry_price_continuous=None,
                           holding_trading_days=0)
            if self.parts[other].on_close(view, flat):
                self._record(view, owner, other, "exit" if exits or portfolio.has_pending_exit else "held")
            return self._select(owner, exits)

        self.owner = None
        self.exit_basis = {}
        attack = self.parts[E].on_close(view, portfolio)
        trend = self.parts[ANCHOR].on_close(view, portfolio)
        if attack and trend:
            self._record(view, E, ANCHOR, "both")
        return self._select(E, attack) if attack else self._select(ANCHOR, trend)


def _queue(signals):
    sells = sorted(k for k, s in signals.items() if s.intent.side == Side.SELL)

    def priority(k):
        signal = signals[k]
        if signal.evidence["owner"] == E:
            return 0, signal.evidence["pool_rank"], k
        return 1, -signal.turnover, k

    buys = sorted((k for k, s in signals.items() if s.intent.side == Side.BUY), key=priority)
    return [(s, None) for s in sells] + [(s, i) for i, s in enumerate(buys, 1)]


def _execute_joint(today, streams, openings, strategies, cash, limit, anchor_slots):
    limits = {E: 5, ANCHOR: anchor_slots}
    held = {s: strategies[s].owner for s, opening in openings.items() if opening.has_position}
    counts = Counter(held.values())
    signals = {}
    for symbol, state in openings.items():
        if state.orders:
            intent, = state.orders
            signal = strategies[symbol].last
            if signal is None or signal.intent != intent or intent.signal_date >= today:
                raise ValueError(f"{today} {symbol} 信号和待执行订单不符。")
            signals[symbol] = signal
    rows, marks = [], {}
    for symbol, rank in _queue(signals):
        signal = signals[symbol]
        owner = signal.evidence["owner"]
        selling = signal.intent.side == Side.SELL
        if selling != (symbol in held) or (selling and held[symbol] != owner):
            raise ValueError(f"{today} {symbol} 卖出归属错误或重复买入。")
        execute = selling or (len(held) < limit and counts[owner] < limits[owner])
        # 按原账本逐笔撮合，只使用此前实际卖出释放的现金和名额。
        mark = streams[symbol].send((cash, execute))
        if not isinstance(mark, Mark) or mark.cash < ZERO:
            raise ValueError(f"{today} {symbol} 开盘撮合异常。")
        marks[symbol] = mark
        cash = mark.cash
        row = _order(signal, rank, today, mark if execute else None)
        if not execute:
            row["detail"] = "组合名额已满" if len(held) >= limit else "该策略名额已满"
        rows.append(row)
        if selling and not mark.shares:
            del held[symbol]
            counts[owner] -= 1
        elif not selling and mark.shares:
            held[symbol] = owner
            counts[owner] += 1
    for s in streams:
        if s not in marks:
            marks[s] = streams[s].send((cash, True))
    if (set(held) != {s for s, mark in marks.items() if mark.shares}
            or any(counts[k] > limits[k] for k in OWNERS) or len(held) > limit):
        raise ValueError(f"{today} 持仓或归属名额不平。")
    return cash, marks, rows


def shared_portfolio(spans, eligible, name, leaders):
    if name not in SHARED or leaders is None:
        raise ValueError("共享资金仅接受已登记的 B、C 两组，需要完整前五榜单。")
    conflicts = []
    selected = {(r["date"], r["symbol"]): r for r in leaders
                if r["strategy"] == "strong_reclaim" and r["qualified"] and 1 <= r["pool_rank"] <= 5}

    def policy(first, last, outgoing):
        return _Duo(selected, first, last, outgoing, conflicts)

    def execute(*args):
        return _execute_joint(*args, anchor_slots=SHARED[name])

    result = replay(spans, eligible, CAPITAL, 10, policy, execute, _queue)
    by_record = {(h["date"], h["symbol"]): h["owner"] for h in result.holdings}
    for event in result.dividends:
        event["owner"] = by_record[event["record_date"], event["symbol"]]
    return result, conflicts
