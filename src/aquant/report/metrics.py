"""绩效指标计算模块（显式披露年化口径、无风险利率，并对无成交/零波动返回 None -> '无可用值'）。"""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any, Optional

from aquant.models import BacktestResult, Side


def compute_metrics(result: BacktestResult) -> dict[str, Any]:
    """根据完整回测账本计算核心绩效指标。"""
    initial_cash = float(result.config.initial_cash)
    final_equity = float(result.final_equity)
    equities = [float(r.equity) for r in result.daily_equity]

    net_return: Optional[float] = None
    if initial_cash > 0:
        net_return = (final_equity - initial_cash) / initial_cash

    # 最大回撤（基于每日收盘净值）
    max_drawdown: Optional[float] = None
    if equities:
        peak = equities[0]
        mdd = 0.0
        for eq in equities:
            if eq > peak:
                peak = eq
            if peak > 0:
                dd = (peak - eq) / peak
                if dd > mdd:
                    mdd = dd
        max_drawdown = mdd

    # 日净值收益率与夏普比率（披露年化系数 252 与无风险利率）
    ann_days = result.config.annualization_days
    rf_annual = float(result.config.risk_free_rate_annual)
    rf_daily = rf_annual / ann_days if ann_days > 0 else 0.0

    daily_returns: list[float] = []
    for i in range(1, len(equities)):
        prev_eq = equities[i - 1]
        if prev_eq > 0:
            daily_returns.append((equities[i] - prev_eq) / prev_eq)

    sharpe_ratio: Optional[float] = None
    annualized_return: Optional[float] = None
    if len(daily_returns) >= 2:
        excess = [r - rf_daily for r in daily_returns]
        mean_ex = sum(excess) / len(excess)
        var_ex = sum((x - mean_ex) ** 2 for x in excess) / (len(excess) - 1)
        std_ex = math.sqrt(var_ex)
        if std_ex > 1e-12:
            sharpe_ratio = (mean_ex / std_ex) * math.sqrt(ann_days)

    if net_return is not None and len(daily_returns) >= 1 and (1.0 + net_return) > 0:
        annualized_return = (1.0 + net_return) ** (ann_days / len(daily_returns)) - 1.0

    # 已平仓交易扣费后胜率（无已平仓交易时为 None -> '无可用值'）
    closed_count = len(result.closed_trades)
    win_rate: Optional[float] = None
    win_count = 0
    if closed_count > 0:
        win_count = sum(1 for ct in result.closed_trades if ct.net_pnl > Decimal("0"))
        win_rate = win_count / closed_count

    total_commission = sum((t.commission for t in result.trades), Decimal("0.00"))
    total_transfer_fee = sum((t.transfer_fee for t in result.trades), Decimal("0.00"))
    total_stamp_tax = sum((t.stamp_tax for t in result.trades), Decimal("0.00"))
    total_fees = sum((t.total_fee for t in result.trades), Decimal("0.00"))
    total_dividends_gross = sum((d.gross_cash_amount for d in result.dividends), Decimal("0.00"))

    buy_count = sum(1 for t in result.trades if t.side == Side.BUY)
    sell_count = sum(1 for t in result.trades if t.side == Side.SELL)

    return {
        "initial_cash": str(result.config.initial_cash),
        "final_equity": str(result.final_equity),
        "final_cash": str(result.final_cash),
        "final_receivable_dividend": str(result.final_receivable_dividend),
        "final_shares": result.final_shares,
        "trading_days": len(result.daily_equity),
        "net_return": net_return,
        "annualized_return": annualized_return,
        "max_drawdown": max_drawdown,
        "sharpe_ratio": sharpe_ratio,
        "sharpe_annualization_days": ann_days,
        "sharpe_risk_free_rate": rf_annual,
        "closed_trade_count": closed_count,
        "closed_trade_wins": win_count,
        "win_rate": win_rate,
        "trade_count": len(result.trades),
        "buy_count": buy_count,
        "sell_count": sell_count,
        "rejection_count": len(result.rejections),
        "total_commission": str(total_commission),
        "total_transfer_fee": str(total_transfer_fee),
        "total_stamp_tax": str(total_stamp_tax),
        "total_fees": str(total_fees),
        "total_dividends_gross": str(total_dividends_gross),
    }
