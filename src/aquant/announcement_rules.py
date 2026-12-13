"""#25 已登记的公告叠加。市场回调只交付最近收盘 A 的历史，不读取下次开盘行情。"""

from bisect import bisect_left, bisect_right
from collections import defaultdict
from dataclasses import replace
from datetime import date
from decimal import Decimal

from aquant.models import OrderIntent, Side
from aquant.strategies import Strategy
from aquant.strategies.behavior import AnchorBreak

CATEGORIES = {
    "news_earn": "业绩明示向好",
    "news_reduce": "减持计划",
    "news_repurchase": "首次回购",
}
CHANGES = ("消息买入", "消息卖出", "拦截买入")
EVIDENCE = ("notice_date", "category", "title", "em_id", "cn_id")
RATIOS = ("r20", "range20", "to_high", "profit_share")


def position(view, notice_date: date):
    """D 严格早于 T。仅使用 D 时已知的因子和原始量价，不借公告当天的收盘或除权信息。"""
    n = bisect_left(view.dates, notice_date)
    row = dict(position_date=str(view.dates[n - 1]) if n else "", zone="不足", valid_window=0,
               close_d=None, close_prev20=None, high20=None, low20=None,
               below_amount=None, total_amount=None, **dict.fromkeys(RATIOS))
    if n < 21:
        return row
    bars = view.raw_bars[n - 21:n]
    factors = view.cum_factors[n - 21:n]
    if any(b.is_suspended or b.is_st or min(b.close, b.amount, b.volume, f) <= 0
           for b, f in zip(bars, factors, strict=True)):
        return row
    prices = [b.close * f / factors[-1] for b, f in zip(bars, factors, strict=True)]
    last = bars[-1].close
    high, low = max(prices[-20:]), min(prices[-20:])
    row.update(close_d=last, close_prev20=prices[0], high20=high, low20=low)
    if high == low:
        return row
    total = sum(b.amount for b in bars[-20:])
    # 原始日均成交价对齐至 D，使用未舍入乘积，等于现价的历史成交不纳入。
    below = sum((b.amount for b, f in zip(bars[-20:], factors[-20:], strict=True)
                 if b.amount * f < last * b.volume * factors[-1]), Decimal(0))
    zone = "中间"
    if last > prices[0] and 3 * (last - low) >= 2 * (high - low):
        zone = "高位"
    elif last < prices[0] and 3 * (last - low) <= high - low:
        zone = "低位"
    row.update(valid_window=1, zone=zone, r20=last / prices[0] - 1, range20=(last - low) / (high - low),
               to_high=last / high - 1, below_amount=below, total_amount=total, profit_share=below / total)
    return row


class NewsOverlay(Strategy):
    """以原引擎的一次回调模拟收盘后至下一开盘前的决策区间。

    母策略只读 A 的视图。其后才处理区间内公告。公告单写入自然日 T，
    周末不会留下周五已经获得周六消息的订单。交易日历不含价格或个股交易状态。
    """

    def __init__(self, name, calendar, notices):
        self.name = name
        self.anchor = AnchorBreak()
        self.events = []
        self.current = None
        self.blocked = None
        self.windows = defaultdict(list)
        days = sorted(set(calendar))
        if not days or name not in CATEGORIES:
            raise ValueError("缺少交易日历或未知公告策略。")
        for item in sorted(notices, key=lambda r: (r["notice_date"], r["em_id"])):
            if item["category"] != CATEGORIES[name]:
                raise ValueError("公告与策略类别不符。")
            t = date.fromisoformat(item["notice_date"])
            i = bisect_right(days, t)
            trade_day = str(days[i]) if i < len(days) else ""
            entry = {k: item[k] for k in EVIDENCE}
            entry["trade_date"] = trade_day
            if not i:
                # 期初开盘以前没有本期收盘历史，不能取得登记的 21 日窗口。
                self.events.append(dict(entry, anchor_date="", position_date="", action="位置不足", zone="不足",
                                        valid_window=0, **dict.fromkeys(RATIOS)))
            else:
                self.windows[days[i - 1]].append(entry)

    def params(self):
        return {**self.anchor.params(), "registration": 7658947216, "news_rule": self.name}

    def on_close(self, view, portfolio):
        original = self.anchor.on_close(view, portfolio)
        self.current = self.blocked = None
        for notice in self.windows.get(view.as_of, ()):
            day = date.fromisoformat(notice["notice_date"])
            info = position(view, day)
            event = dict(notice, **info, anchor_date=str(view.as_of), action="同窗合并")
            self.events.append(event)
            if self.current is None:
                self.current = event
        if self.current is None:
            return original
        event = self.current
        stamp = date.fromisoformat(event["notice_date"])
        zone = event["zone"]
        risk = zone == "高位" and self.name in ("news_earn", "news_reduce")
        opportunity = zone == "低位" and self.name in ("news_earn", "news_repurchase")
        explanation = f"{stamp} {event['category']} · {zone} · {event['em_id']}"

        if portfolio.has_pending_exit:
            event["action"] = "等待清仓"
        elif original and original[0].side == Side.SELL:
            event["action"] = "沿用原退出"
        elif risk and portfolio.has_position:
            event["action"] = "消息卖出"
            return [OrderIntent(symbol=view.symbol, side=Side.SELL, signal_date=stamp,
                                sell_all=True, reason=f"高位风险退出，{explanation}")]
        elif risk and original:
            event["action"] = "拦截买入"
            self.blocked = f"{explanation}，取消原买点 · {original[0].reason}"
            return []
        elif original:
            event["action"] = "沿用原买点"
        elif opportunity and not portfolio.has_position:
            event["action"] = "消息买入"
            return [OrderIntent(symbol=view.symbol, side=Side.BUY, signal_date=stamp,
                                target_weight=Decimal("0.50"), reason=f"低位新增买点，{explanation}")]
        elif opportunity:
            event["action"] = "已有持仓"
        else:
            event["action"] = "位置不足" if zone == "不足" else "未触发"
        return [replace(o, signal_date=stamp) for o in original]
