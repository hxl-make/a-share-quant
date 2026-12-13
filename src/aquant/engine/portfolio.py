"""多证券共享现金。按日同步所有账本，只有调度器能改动组合的可用资金。"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date
from decimal import Decimal

from aquant.config import round_money
from aquant.engine.ledger import DailyLedgerEngine, Mark, Opening, ZERO
from aquant.models import BacktestConfig, CorporateAction, DailyBar, OrderIntent, SecurityInfo, Side
from aquant.payoff import ENTRY, WEIGHTS, exit_signal
from aquant.strategies import Strategy, get_strategy
from aquant.strategies.behavior import golden_at_close, observe, trigger_for
from aquant.strategies.rotation import ROTATIONS
from aquant.strength import STRONG, StrongRotation


@dataclass(frozen=True)
class Instrument:
    config: BacktestConfig
    bars: Sequence[DailyBar]
    corp_actions: Sequence[CorporateAction] = ()
    security_info: SecurityInfo | None = None
    trading_calendar: Sequence[date] | None = None


@dataclass
class PortfolioResult:
    daily: list[dict] = field(default_factory=list)
    holdings: list[dict] = field(default_factory=list)
    orders: list[dict] = field(default_factory=list)
    dividends: list[dict] = field(default_factory=list)


@dataclass(frozen=True)
class Signal:
    intent: OrderIntent
    turnover: Decimal
    trigger: str
    evidence: dict = field(default_factory=dict)


class _Allocation(Strategy):
    """复用原策略入场，保存 T 收盘排序和信号证据。各股独立记住首仓和追加机会。"""

    def __init__(self, name, weight, leaders):
        self.source = ENTRY.get(name, name)
        self.strategy = (StrongRotation(self.source, leaders) if self.source in STRONG
                         else get_strategy(self.source))
        self.name = name
        self.weight = weight
        self.last: Signal | None = None
        self.exit_basis = {}
        self.first_price = None
        self.add_attempted = False

    def params(self):
        return {**self.strategy.params(), "position_weight": str(self.weight)}

    def on_close(self, view, portfolio):
        if self.name in ENTRY and portfolio.has_position:
            prices = view.aligned_closes
            if self.name == "c_add":
                if portfolio.holding_trading_days == 1:
                    self.first_price = portfolio.entry_price_continuous
                    self.add_attempted = False
                # 成本账本照常合并两次成交。只有信号用的首仓锚保持不变。
                portfolio = replace(portfolio, entry_price_continuous=self.first_price,
                                    entry_price_aligned=self.first_price / view.cum_factors[-1])
            self.exit_basis = dict(entry_aligned=portfolio.entry_price_aligned, is_st=int(view.current_bar.is_st),
                                   peak_close=max(prices[-portfolio.holding_trading_days:]),
                                   low5=min(prices[-6:-1]))
            # 买入初期的低点可能来自入场前或排名预热期，持仓序列本身不能还原。
            self.exit_basis.update({f"prior{i}": prices[-1-i] for i in range(1, 6)})
            orders, evidence = exit_signal(self.name, view, portfolio)
            if (not orders and self.name == "c_add" and not self.add_attempted
                    and not portfolio.has_pending_exit and not view.current_bar.is_suspended
                    and not view.current_bar.is_st and prices[-1] >= Decimal("1.05") * portfolio.entry_price_aligned):
                self.add_attempted = True
                evidence = dict(close_t=prices[-1], held_at_signal=portfolio.holding_trading_days,
                                **{k: self.exit_basis[k] for k in ("entry_aligned", "peak_close", "low5")})
                orders = [OrderIntent(symbol=view.symbol, signal_date=view.as_of, side=Side.BUY,
                                      target_weight=Decimal("0.10"), reason="收盘较首仓上涨至少 5%，仅追加一次 10%")]
        else:
            orders = self.strategy.on_close(view, portfolio)
            evidence = getattr(self.strategy, "evidence", {})
        if not orders:
            return []
        order, = orders
        trigger = "exit"
        if order.side == Side.BUY and portfolio.has_position:
            if self.name != "c_add":
                raise ValueError("该组合不支持加仓。")
            trigger = "add"
        elif order.side == Side.BUY:
            trigger = (self.name.removeprefix("rot_") if self.source in (*ROTATIONS, *STRONG)
                       else trigger_for(self.source, observe(view), golden_at_close(view)))
            weight = WEIGHTS[evidence["pool_rank"] - 1] if self.name == "c_weight" else self.weight
            reason = order.reason.split("，首次预算")[0] + f"，组合预算 {weight:.2%}"
            order = replace(order, target_weight=weight, reason=reason)
        # 次日拒卖时仍需追溯原信号，不能用重试日的新行情替换证据。
        self.last = Signal(order, view.current_bar.amount, trigger, dict(evidence))
        return [order]


def _rank(signals):
    sells = sorted(s for s, v in signals.items() if v.intent.side == Side.SELL)
    buys = sorted((s for s, v in signals.items() if v.intent.side == Side.BUY and v.trigger != "add"),
                  key=lambda s: (signals[s].evidence.get("pool_rank", 0), -signals[s].turnover, s))
    buys.extend(sorted(s for s, v in signals.items() if v.trigger == "add"))
    return [(s, None) for s in sells] + [(s, i) for i, s in enumerate(buys, 1)]


def _order(signal, rank, today=None, mark=None):
    intent = signal.intent
    row = dict(signal_date=intent.signal_date, trade_date=today, symbol=intent.symbol,
               side=intent.side.value, rank=rank, signal_amount=signal.turnover,
               trigger=signal.trigger, reason=intent.reason,
               target_weight=intent.target_weight if intent.side == Side.BUY else None, **signal.evidence)
    if today is None:
        return dict(row, status="end", detail="末日新信号，无下一交易日")
    if mark is None:
        return dict(row, status="squeezed", detail="持仓名额已满，放弃本次信号")
    if mark.rejection:
        error = mark.rejection
        return dict(row, status="rejected", detail=f"{error.reason_code} · {error.reason_detail}")
    trade = mark.trade
    if not trade or trade.signal_date != intent.signal_date or trade.side != intent.side:
        raise ValueError(f"{today} 订单与成交不符 {intent.symbol}")
    direction = 1 if trade.side == Side.BUY else -1
    row.update(raw_open=trade.raw_open_price,
               slippage=(trade.fill_price - trade.raw_open_price) * direction * trade.quantity,
               status="filled", detail="开盘成交", quantity=trade.quantity, fill_price=trade.fill_price,
               amount=trade.amount, commission=trade.commission, transfer_fee=trade.transfer_fee,
               stamp_tax=trade.stamp_tax, total_fee=trade.total_fee,
               cash_after=trade.cash_after, position_after=trade.position_after)
    if mark.closed:
        row.update(net_pnl=mark.closed.net_pnl, net_return=mark.closed.net_return,
                   entry_cost_total=mark.closed.entry_cost_total, dividend_income=mark.closed.dividend_income,
                   exit_proceeds_net=mark.closed.exit_proceeds_net)
    return row


def _execute(today, streams, openings, strategies, cash, limit):
    """只有开盘前可用的股息、持仓和待执行意图参与调度。收盘价不参与分配。"""
    active = {s for s, state in openings.items() if state.has_position}
    signals = {}
    for s, state in openings.items():
        if state.orders:
            order, = state.orders
            signal = strategies[s].last
            if signal is None or signal.intent != order or order.signal_date >= today:
                raise ValueError(f"{today} 待执行信号日期或内容不符 {s}")
            signals[s] = signal
    rows, marks = [], {}
    for s, rank in _rank(signals):
        adding = signals[s].trigger == "add"
        if adding and s not in active:
            raise ValueError("加仓前必须持有首仓。")
        execute = rank is None or adding or len(active) < limit
        mark = streams[s].send((cash, execute))
        if not isinstance(mark, Mark) or mark.cash < ZERO:
            raise ValueError(f"{s} 撮合结果异常")
        marks[s] = mark
        rows.append(_order(signals[s], rank, today, mark if execute else None))
        cash = mark.cash
        if mark.shares:
            active.add(s)
        else:
            active.discard(s)
    for s in streams:
        if s not in marks:
            marks[s] = streams[s].send((cash, True))
    return cash, marks, rows


def run_portfolio(instruments: Mapping[str, Instrument], name="ma_cross",
                  initial_cash=Decimal("1000000.00"), limit=None, weight=None, *, leaders=None):
    if name not in ("ma_cross", "ma_anchor_break", *ROTATIONS, *STRONG, *ENTRY):
        raise ValueError("组合只允许登记的策略。")
    source = ENTRY.get(name, name)
    if source in STRONG and leaders is None:
        raise ValueError("强信号组合需要每日全池排名。")
    if limit is None:
        limit = 5 if source in STRONG else 10
    if weight is None:
        weight = Decimal("0.20" if source in STRONG else "0.10")
    selected = {(r["date"], r["symbol"]): r for r in leaders or ()
                if r["strategy"] == source and r["qualified"] and 1 <= r["pool_rank"] <= 5}
    if not instruments or limit < 1 or not ZERO < weight <= 1 or initial_cash <= ZERO:
        raise ValueError("组合需要股票、正本金、有效持仓上限及预算。")
    result = PortfolioResult()
    symbols = sorted(instruments)
    strategies = {s: _Allocation(name, weight, selected) for s in symbols}
    streams, actions = {}, {}
    cash = peak = initial_cash = round_money(initial_cash)
    for s in symbols:
        source = instruments[s]
        if s != source.config.symbol:
            raise ValueError(f"代码与配置不一致 {s}")
        config = replace(source.config, initial_cash=cash)
        streams[s] = DailyLedgerEngine().sessions(config, strategies[s], source.bars, source.corp_actions,
                                                  source.security_info, source.trading_calendar)
        for a in source.corp_actions:
            actions[s, a.ex_date] = a

    openings = {s: next(stream) for s, stream in streams.items()}
    previous_reserved = ZERO
    events = []
    while openings:
        today = openings[symbols[0]].day
        if any(not isinstance(o, Opening) or o.day != today for o in openings.values()):
            raise ValueError("组合各股的交易日历必须一致。")
        paid = sum((o.paid for o in openings.values()), ZERO)
        new_events = [e for o in openings.values() for e in o.new_dividends]
        events.extend(new_events)
        entitled = sum((e.gross_cash_amount for e in new_events), ZERO)
        cash, marks, orders = _execute(today, streams, openings, strategies, cash + paid, limit)
        result.orders.extend(orders)

        reserved = sum((m.receivable for m in marks.values()), ZERO)
        market = sum((m.market_value for m in marks.values()), ZERO)
        equity = cash + market + reserved
        peak = max(peak, equity)
        held = [s for s in symbols if marks[s].shares]
        if (equity <= ZERO or len(held) > limit or reserved != previous_reserved + entitled - paid):
            raise ValueError(f"{today} 组合权益、持仓或股息不平。")
        previous_reserved = reserved
        first_holding = len(result.holdings)
        for s in held:
            m = marks[s]
            result.holdings.append(dict(date=today, symbol=s, shares=m.shares, sellable=m.sellable,
                                        close=m.close, market_value=m.market_value, suspended=m.suspended))
        fills = [r for r in orders if r["status"] == "filled"]
        result.daily.append(dict(
            date=today, cash=cash, receivable=reserved, market_value=market, equity=equity,
            nav=equity / initial_cash, drawdown=equity / peak - 1, positions=len(held), usage=market / equity,
            paid=paid, entitled=entitled, buys=sum(r["side"] == "BUY" for r in fills),
            sells=sum(r["side"] == "SELL" for r in fills),
            squeezed=sum(r["status"] == "squeezed" for r in orders),
        ))
        # 各股在同一份收盘资产快照上决策。已结束的证券不得静默退出样本。
        openings = {}
        for s, stream in streams.items():
            try:
                openings[s] = stream.send((cash, reserved, equity))
            except StopIteration:
                pass
        for row in result.holdings[first_holding:]:
            row.update(strategies[row["symbol"]].exit_basis)
        if openings and len(openings) != len(symbols):
            raise ValueError("组合各股的交易日历结束日期不一致。")

    final = {s: p.last for s, p in strategies.items() if p.last and p.last.intent.signal_date == today}
    result.orders.extend(_order(final[s], rank) for s, rank in _rank(final))
    for e in events:
        a = actions[e.symbol, e.ex_date]
        result.dividends.append(dict(
            symbol=e.symbol, record_date=e.record_date, ex_date=e.ex_date, pay_date=e.pay_date,
            shares_entitled=e.shares_entitled, cash_div_per_share=e.cash_div_per_share,
            gross_cash_amount=e.gross_cash_amount, bonus_shares=e.bonus_shares, settled_date=e.settled_date,
            bonus_ratio=a.bonus_ratio + a.transfer_ratio, share_listing_date=a.share_listing_date,
        ))
    return result
