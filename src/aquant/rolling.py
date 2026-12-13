"""#41 连续组合。仅增减当日活跃的证券账本，始终使用原日线撮合器及排队函数。"""

from collections import defaultdict
from dataclasses import replace
from decimal import Decimal

from aquant.engine.ledger import DailyLedgerEngine, Mark, Opening, ZERO
from aquant.engine.portfolio import PortfolioResult, Signal, _Allocation, _execute, _order, _rank
from aquant.models import OrderIntent, Side
from aquant.strength_study import allocation

CAPITAL = Decimal("100000.00")
NAMES = ("ma_cross", "ma_anchor_break", "c_weight")


class _Member(_Allocation):
    def __init__(self, name, weight, selected, first, last, outgoing):
        super().__init__(name, weight, selected)
        self.first_day, self.last_day, self.outgoing = first, last, outgoing

    def on_close(self, view, portfolio):
        if not self.first_day <= view.as_of <= self.last_day:
            return []
        leaving = self.outgoing and view.as_of == self.last_day
        if leaving and not portfolio.has_position:
            return []
        original = super().on_close(view, portfolio)
        if not leaving or original or portfolio.has_pending_exit:
            return original
        intent = OrderIntent(symbol=view.symbol, side=Side.SELL, signal_date=view.as_of,
                             sell_all=True, reason="次年调出合格池，下一开盘清仓")
        self.last = Signal(intent, view.current_bar.amount, "exit", {"exit_type": "rebalance"})
        return [intent]


def _start(x, strategy, principal):
    stream = DailyLedgerEngine().sessions(replace(x.config, initial_cash=principal), strategy, x.bars,
                                          x.corp_actions, x.security_info, x.trading_calendar)
    opening = next(stream)
    while opening.day < strategy.first_day:
        if opening.has_position or opening.orders or opening.paid or opening.new_dividends:
            raise ValueError("预热产生订单、持仓或现金流。")
        mark = stream.send((principal, True))
        if not isinstance(mark, Mark) or mark.cash != principal or mark.shares or mark.receivable:
            raise ValueError("预热触动资金。")
        opening = stream.send((principal, ZERO, principal))
    if opening.day != strategy.first_day:
        raise ValueError("缺少证券首个有效交易日。")
    return stream, opening


def rolling_portfolio(spans, eligible, name, leaders=None, *, initial_cash=CAPITAL):
    if name not in NAMES or (name == "c_weight" and leaders is None):
        raise ValueError("只接受三组冻结策略，E 须传入全池榜单。")
    limit, weight = allocation(name)
    selected = {(r["date"], r["symbol"]): r for r in leaders or ()
                if r["strategy"] == "strong_reclaim" and r["qualified"] and 1 <= r["pool_rank"] <= 5}
    def member(first, last, outgoing):
        return _Member(name, weight, selected, first, last, outgoing)

    return replay(spans, eligible, initial_cash, limit, member, _execute, _rank)


def replay(spans, eligible, initial_cash, limit, policy_for, execute, rank_signals):
    """共享 #41 的会话、资金、跨年与日结逻辑，仅由调用者指定信号与开盘排队。"""
    if initial_cash <= 0:
        raise ValueError("本金必须大于零。")
    starts, actions, calendar = defaultdict(list), {}, set()
    for x in spans:
        symbol = x.config.symbol
        dates = [d for d in x.trading_calendar if symbol in eligible.get(d.year, ())]
        if not dates or x.bars[0].symbol != symbol:
            raise ValueError(f"{symbol} 无合格时段。")
        calendar.update(dates)
        starts[dates[0]].append((symbol, x, dates[-1]))
        for a in x.corp_actions:
            actions[symbol, a.ex_date] = a
    if not calendar:
        raise ValueError("没有交易日。")
    final_day = max(calendar)
    cash = peak = initial_cash
    streams, strategies, openings = {}, {}, {}
    result, previous_reserved, events = PortfolioResult(), ZERO, []
    for today in sorted(calendar):
        for symbol, x, last in sorted(starts[today], key=lambda item: item[0]):
            if symbol in streams:
                raise ValueError(f"{symbol} 证券账本在同一天重复启动。")
            policy = policy_for(today, last, last != final_day)
            strategies[symbol] = policy
            streams[symbol], openings[symbol] = _start(x, policy, initial_cash)
        symbols = sorted(streams)
        if {s for s in symbols if strategies[s].last_day >= today} != eligible[today.year]:
            raise ValueError(f"{today} 正在交易的股票与本年冻结名单不符。")
        if any(not isinstance(o, Opening) or o.day != today for o in openings.values()):
            raise ValueError("组合各股的交易日历必须一致。")
        paid = sum((o.paid for o in openings.values()), ZERO)
        new_events = [e for o in openings.values() for e in o.new_dividends]
        events.extend(new_events)
        entitled = sum((e.gross_cash_amount for e in new_events), ZERO)
        cash, marks, orders = execute(today, streams, openings, strategies, cash + paid, limit)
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
        # 只让仍在池中的标的开新仓。调出持仓保留到账本实际归零。
        openings = {}
        for s in symbols:
            try:
                opening = streams[s].send((cash, reserved, equity))
            except StopIteration:
                if today != final_day and (strategies[s].last_day >= today
                                           or marks[s].shares or marks[s].receivable):
                    raise ValueError(f"{today} {s} 后续行情不足，不能丢弃留池股、调出持仓或应收。")
                del streams[s]
            else:
                if today == final_day:
                    raise ValueError("存在超出全期截止日的后续行情。")
                openings[s] = opening
        for row in result.holdings[first_holding:]:
            row.update(strategies[row["symbol"]].exit_basis)

    final = {s: p.last for s, p in strategies.items() if p.last and p.last.intent.signal_date == today}
    result.orders.extend(_order(final[s], rank) for s, rank in rank_signals(final))
    for e in events:
        a = actions[e.symbol, e.ex_date]
        result.dividends.append(dict(
            symbol=e.symbol, record_date=e.record_date, ex_date=e.ex_date, pay_date=e.pay_date,
            shares_entitled=e.shares_entitled, cash_div_per_share=e.cash_div_per_share,
            gross_cash_amount=e.gross_cash_amount, bonus_shares=e.bonus_shares, settled_date=e.settled_date,
            bonus_ratio=a.bonus_ratio + a.transfer_ratio, share_listing_date=a.share_listing_date,
        ))
    return result
