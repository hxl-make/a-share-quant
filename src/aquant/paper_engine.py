"""#47 逐日复算 E。先恢复各日全池名次，再由冻结引擎还原同一个连续账户。"""

from datetime import date

from aquant.current import CURRENT_STRATEGY, verify_current
from aquant.engine.portfolio import Instrument, PortfolioResult, _execute, _rank
from aquant.models import BacktestConfig
from aquant.rolling import CAPITAL, _Member, replay
from aquant.rolling_inputs import panel
from aquant.strength_study import allocation


def _validate(spans, eligible, days):
    if not days or days != sorted(set(days)) or any(not eligible.get(d.year) for d in days):
        raise ValueError("账户日期或年度合格池缺失、重复或无序。")
    starts = set()
    for i, day in enumerate(days):
        if not i or day.year != days[i-1].year:
            previous = eligible[days[i-1].year] if i else set()
            starts.update((symbol, day) for symbol in eligible[day.year] - previous)
    for x in spans:
        cfg, calendar = x.config, list(x.trading_calendar or ())
        reference = BacktestConfig(cfg.symbol, cfg.start_date, cfg.end_date)
        if (cfg.slippage_ticks, cfg.commission_rate, cfg.min_commission) != (
                reference.slippage_ticks, reference.commission_rate, reference.min_commission):
            raise ValueError(f"{cfg.symbol} 滑点或佣金与冻结规则不符。")
        if (not calendar or calendar != sorted(set(calendar))
                or (calendar[0], calendar[-1]) != (cfg.start_date, cfg.end_date)
                or [b.trade_date for b in x.bars] != calendar or calendar[-1] > days[-1]
                or any(a.symbol != cfg.symbol or not calendar[0] <= a.ex_date <= calendar[-1]
                       for a in x.corp_actions)):
            raise ValueError(f"{cfg.symbol} 行情、公司行为或交易日历不符。")
        if len(calendar) < 21 or (cfg.symbol, calendar[20]) not in starts:
            raise ValueError(f"{cfg.symbol} 首次入池前须有 20 个开市日预热。")
        starts.remove((cfg.symbol, calendar[20]))
    if starts:
        raise ValueError(f"缺少在池证券的行情 {min(starts)}。")


def run(spans: list[Instrument], eligible: dict[int, set[str]], days: list[date]):
    """days 仅含正式信号日。年末最后收盘即传入下一年名单，绝不传下一年行情。"""
    verify_current()
    days = list(days)
    _validate(spans, eligible, days)
    _, leaders = panel(spans, eligible, days)
    selected = {(r["date"], r["symbol"]): r for r in leaders if r["qualified"]}
    limit, weight = allocation(CURRENT_STRATEGY)
    next_pool = eligible.get(days[-1].year + 1)

    def policy(first, last, outgoing):
        return _Member(CURRENT_STRATEGY, weight, selected, first, last, outgoing)

    def execute(today, streams, openings, strategies, cash, slots):
        # #41 依靠次年首日行情识别最后一个在池日。模拟盘在年末收盘就需给出
        # 次日清仓单，提前把已冻结的调出标记交给原策略，仍由其判断退出优先级。
        if today == days[-1] and next_pool is not None:
            for symbol, strategy in strategies.items():
                if strategy.last_day == today:
                    strategy.outgoing = symbol not in next_pool
        return _execute(today, streams, openings, strategies, cash, slots)

    result = replay(spans, eligible, CAPITAL, limit, policy, execute, _rank)
    # 年中开账时 #41 会遍历同年的预热日。这些日期不向 panel 取榜，不能发单。
    if any(r["signal_date"] < days[0] for r in result.orders):
        raise ValueError("预热期间不应产生委托。")
    result.daily = [r for r in result.daily if r["date"] >= days[0]]
    if [r["date"] for r in result.daily] != days:
        raise ValueError("组合账本与账户交易日历不一致。")
    return result, leaders


def pending_orders(result: PortfolioResult) -> list[dict]:
    """提取收盘队列。只延续未清仓的卖单，不重试受阻买单，也不改写原订单。"""
    last = result.daily[-1]["date"]
    held = {h["symbol"] for h in result.holdings if h["date"] == last}
    queue = []
    for row in result.orders:
        retry = row["trade_date"] == last and row["side"] == "SELL" and row["symbol"] in held
        if row["status"] != "end" and not retry:
            continue
        # 部分成交的卖单保留原始信号依据，不把本次成交金额、费用带进次日订单。
        evidence = {k: v for k, v in row.items() if k not in (
            "raw_open", "slippage", "quantity", "fill_price", "amount", "commission", "transfer_fee",
            "stamp_tax", "total_fee", "cash_after", "position_after", "net_pnl", "net_return",
            "entry_cost_total", "dividend_income", "exit_proceeds_net")}
        queue.append(dict(evidence, trade_date=None, status="pending", retry=retry,
                          detail="延续原卖单，下一开盘重试" if retry else "下一开盘尝试执行"))
    return sorted(queue, key=lambda r: (r["side"] != "SELL", r["rank"] or 0, r["symbol"]))
