"""#33 的同步账户循环。允许改变候选名次和退出规则，复用统一账本与资金调度。"""

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal

from aquant.config import round_money
from aquant.engine.ledger import DailyLedgerEngine, Opening, ZERO
from aquant.engine.portfolio import Instrument, PortfolioResult, _Allocation, _execute, _order, _rank
from aquant.strategies.rotation import ROTATIONS
from aquant.strength import STRONG

from .strategy import ExitRules, GridRotation


def run_portfolio(instruments: Mapping[str, Instrument], name="ma_cross",
                  initial_cash=Decimal("1000000.00"), limit=None, weight=None, *, leaders=None,
                  top=5, exits=ExitRules()):
    if name not in ("ma_cross", "ma_anchor_break", *ROTATIONS, *STRONG):
        raise ValueError("组合只允许登记的策略。")
    if name in STRONG and leaders is None:
        raise ValueError("强信号组合需要每日全池排名。")
    if limit is None:
        limit = 5 if name in STRONG else 10
    if weight is None:
        weight = Decimal("0.20" if name in STRONG else "0.10")
    selected = {(r["date"], r["symbol"]): r for r in leaders or ()
                if r["strategy"] == name and r["qualified"] and 1 <= r["pool_rank"] <= top}
    if not instruments or limit < 1 or not ZERO < weight <= 1 or initial_cash <= ZERO:
        raise ValueError("组合需要股票、正本金、有效持仓上限及预算。")
    result = PortfolioResult()
    symbols = sorted(instruments)
    # 每个标的使用独立策略实例；仅替换本次模拟的强信号策略，沿用统一的委托和撮合逻辑。
    strategies = {s: _Allocation(name, weight, selected) for s in symbols}
    if name in STRONG:
        for allocation in strategies.values():
            allocation.strategy = GridRotation(name, selected, top, exits)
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
    # #37 的撮合明细新增了预算列。#33 仍按原始字段集输出并校验摘要。
    for order in result.orders:
        order.pop("target_weight", None)
    return result
