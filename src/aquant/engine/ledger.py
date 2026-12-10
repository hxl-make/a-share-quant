"""纯 Python 确定性日线撮合与现金/T+1 持仓账本引擎（v0.1 定稿实现）。

核心保证：
1. 收盘生成信号 -> 下一交易日开盘撮合，绝不使用信号日收盘价成交。
2. 原始价撮合与持仓估值；策略只读截至信号日 T 的 Point-in-Time 连续/对齐窗口，零前视偏差。
3. 先判断停牌与开盘涨跌停封板，通过后再施加不利滑点并截断在法定 [limit_down, limit_up] 内。
4. 按成交日查表计费（双向佣金+最低5元、按日过户费、2023-08-28 切换的卖方印花税），Decimal 分厘对账。
5. 原生支持 T+1 可卖批次、部分可卖、主板 100 股买/零股全卖、登记/除息/派息分离与分红单次入账。
"""

from __future__ import annotations

from datetime import date, timedelta
from decimal import Decimal, ROUND_FLOOR
from typing import Optional, Sequence

from aquant import ENGINE_VERSION
from aquant.config import (
    DataIntegrityError,
    MAINBOARD_LOT_SIZE,
    UnsupportedScopeError,
    calculate_fees,
    normalize_symbol,
    round_money,
    validate_v01_security_scope,
)
from aquant.engine.base import BacktestEngine
from aquant.engine.rules import (
    compute_price_limits,
    evaluate_open_execution,
    resolve_sell_quantity,
    size_buy_quantity,
    validate_bar_scope,
    validate_corporate_action,
)
from aquant.factors.adjust import align_price_to_signal_day, compute_step_factor
from aquant.models import (
    BacktestConfig,
    BacktestResult,
    ClosedTradeRecord,
    CorporateAction,
    DailyBar,
    DailyEquityRecord,
    DividendEventRecord,
    OrderIntent,
    PortfolioView,
    PositionLot,
    RejectRecord,
    SecurityInfo,
    Side,
    StrategyMarketView,
    TradeRecord,
)
from aquant.report.metrics import compute_metrics
from aquant.strategies.base import Strategy

ONE = Decimal("1")
ZERO = Decimal("0.00")


class DailyLedgerEngine(BacktestEngine):
    """单标的沪深主板确定性日线撮合账本。"""

    def run(
        self,
        config: BacktestConfig,
        strategy: Strategy,
        bars: Sequence[DailyBar],
        corp_actions: Sequence[CorporateAction] = (),
        security_info: Optional[SecurityInfo] = None,
        trading_calendar: Optional[Sequence[date]] = None,
    ) -> BacktestResult:
        symbol = normalize_symbol(config.symbol)
        validate_v01_security_scope(symbol, security_info=security_info)
        exchange = symbol.split(".")[1]

        timeline = self._build_timeline(symbol, bars, trading_calendar)
        if not timeline:
            raise DataIntegrityError(symbol, None, "回测区间内无有效日线行情数据。")

        # 仅保留本标的且去重/按 ex_date 升序排列的公司行为（按日逐日可见，绝不提前读取）
        actions_sorted = sorted(
            (a for a in corp_actions if normalize_symbol(a.symbol) == symbol),
            key=lambda a: a.ex_date,
        )

        # 构建交易日索引以计算新股上市后交易日数
        cal_dates = sorted(set(trading_calendar)) if trading_calendar else [b.trade_date for b in timeline]

        # 账本状态
        cash = round_money(config.initial_cash)
        receivable_dividend = ZERO
        lots: list[PositionLot] = []
        trades: list[TradeRecord] = []
        closed_trades: list[ClosedTradeRecord] = []
        rejections: list[RejectRecord] = []
        dividends: list[DividendEventRecord] = []
        daily_equity: list[DailyEquityRecord] = []

        # 连续入场价格（用于跨除权/拆股保持止损尺度一致）与持仓起始日
        entry_cont_price: Optional[Decimal] = None
        entry_trade_date: Optional[date] = None
        holding_trading_days = 0

        # 待执行订单队列（买单当日有效；退出意图跨日重试至持仓清零）
        pending_day_intents: list[OrderIntent] = []
        pending_exit_intent: Optional[OrderIntent] = None
        last_signal_equity = cash

        # 逐日累积的 Point-in-Time 序列（严格只包含 <= T 的数据与已生效事件）
        seen_bars: list[DailyBar] = []
        seen_dates: list[date] = []
        continuous_closes: list[Decimal] = []
        cum_factors: list[Decimal] = []
        current_cum_factor = ONE
        action_ptr = 0

        # 每日收盘总股数记录（用于确定股权登记日分红/送转股权益，不向策略暴露未来事件）
        close_shares_by_date: dict[date, int] = {}
        first_date = timeline[0].trade_date
        while action_ptr < len(actions_sorted) and actions_sorted[action_ptr].ex_date < first_date:
            action_ptr += 1

        trade_id_seq = 0
        last_valid_close: Optional[Decimal] = None

        for idx, bar in enumerate(timeline):
            today = bar.trade_date
            prev_bar = timeline[idx - 1] if idx > 0 else None
            next_trading_date = (
                timeline[idx + 1].trade_date if idx + 1 < len(timeline) else today + timedelta(days=1)
            )

            # 1) 标的当日规则覆盖范围与基础数据校验
            days_since_ipo: Optional[int] = None
            if (
                security_info is not None
                and security_info.ipo_date is not None
                and cal_dates
                and cal_dates[0] <= security_info.ipo_date
            ):
                days_since_ipo = sum(1 for d in cal_dates if security_info.ipo_date <= d < today)
            validate_bar_scope(bar, security_info=security_info, trading_days_since_ipo=days_since_ipo)

            # 确定前收盘价（用于涨跌停与除权参考价）
            prev_close = prev_bar.close if prev_bar is not None else bar.preclose

            # 2) 收集在今日（或上次交易日之后至今日之间）生效的公司行为（严格 <= today）
            today_actions: list[CorporateAction] = []
            while action_ptr < len(actions_sorted) and actions_sorted[action_ptr].ex_date <= today:
                act = actions_sorted[action_ptr]
                action_ptr += 1
                validate_corporate_action(act, prev_close)
                today_actions.append(act)

            # 更新 Point-in-Time 累积连续乘数 F(today)
            if idx > 0 and prev_bar is not None:
                for act in today_actions:
                    if act.ex_date > prev_bar.trade_date:
                        current_cum_factor = current_cum_factor * compute_step_factor(prev_bar.close, act)

            # 3) 开盘前处理今日除权除息权益（登记日确权 -> 除息日记应收/送转股；不提前入现金）
            for act in today_actions:
                entitled_shares = self._resolve_entitled_shares(act, close_shares_by_date, prev_bar)
                if entitled_shares > 0:
                    gross_cash = round_money(Decimal(entitled_shares) * act.cash_div_per_share)
                    bonus_ratio_total = act.bonus_ratio + act.transfer_ratio
                    bonus_shares = int(
                        (Decimal(entitled_shares) * bonus_ratio_total).to_integral_value(rounding=ROUND_FLOOR)
                    )
                    eff_record_date = act.record_date or (prev_bar.trade_date if prev_bar else today)
                    eff_pay_date = act.pay_date or act.ex_date
                    eff_listing_date = act.share_listing_date or act.ex_date

                    if gross_cash > 0 or bonus_shares > 0:
                        receivable_dividend = round_money(receivable_dividend + gross_cash)
                        dividends.append(
                            DividendEventRecord(
                                symbol=symbol,
                                record_date=eff_record_date,
                                ex_date=act.ex_date,
                                pay_date=eff_pay_date,
                                shares_entitled=entitled_shares,
                                cash_div_per_share=act.cash_div_per_share,
                                gross_cash_amount=gross_cash,
                                bonus_shares=bonus_shares,
                                settled=False,
                            )
                        )

                    if bonus_shares > 0:
                        # 按送转比例分摊原持仓成本至新送转批次（总成本守恒，且在上市流通日前不可卖）
                        scale_denom = ONE + bonus_ratio_total
                        allocated_bonus_cost = ZERO
                        for lot in lots:
                            new_lot_cost = round_money(lot.cost_basis_total / scale_denom)
                            allocated_bonus_cost = round_money(
                                allocated_bonus_cost + (lot.cost_basis_total - new_lot_cost)
                            )
                            lot.cost_basis_total = new_lot_cost
                        lots.append(
                            PositionLot(
                                symbol=symbol,
                                shares=bonus_shares,
                                acquired_date=act.ex_date,
                                unlock_date=eff_listing_date,
                                raw_entry_price=ZERO,
                                entry_cum_factor=current_cum_factor,
                                cost_basis_total=allocated_bonus_cost,
                            )
                        )

            # 4) 开盘前检查已到派息日（pay_date <= today）的现金分红入账（单次结转）
            for ev in dividends:
                if not ev.settled and ev.pay_date <= today:
                    cash = round_money(cash + ev.gross_cash_amount)
                    receivable_dividend = round_money(receivable_dividend - ev.gross_cash_amount)
                    ev.settled = True
                    ev.settled_date = today

            # 5) 合并今日开盘待执行订单（先卖后买）
            ex_action_today = next((a for a in today_actions if a.ex_date == today), None)
            orders_to_run: list[OrderIntent] = []
            if pending_exit_intent is not None:
                orders_to_run.append(pending_exit_intent)
            for intent in pending_day_intents:
                if intent.side == Side.SELL and intent.sell_all and pending_exit_intent is not None:
                    continue
                orders_to_run.append(intent)
            orders_to_run.sort(key=lambda o: 0 if o.side == Side.SELL else 1)
            pending_day_intents = []

            if orders_to_run:
                limit_down, limit_up = compute_price_limits(
                    symbol=symbol,
                    trade_date=today,
                    prev_close=prev_close,
                    ex_action=ex_action_today,
                )

                for intent in orders_to_run:
                    if intent.side == Side.SELL:
                        total_sh = sum(lot.shares for lot in lots)
                        if total_sh <= 0:
                            pending_exit_intent = None
                            continue
                        sellable_sh = sum(lot.shares for lot in lots if lot.unlock_date <= today)
                        exec_qty, qty_err = resolve_sell_quantity(
                            requested_qty=intent.quantity,
                            sell_all=intent.sell_all,
                            sellable_shares=sellable_sh,
                        )
                        if qty_err is not None:
                            rejections.append(
                                RejectRecord(
                                    symbol=symbol,
                                    signal_date=intent.signal_date,
                                    trade_date=today,
                                    side=Side.SELL,
                                    requested_qty=intent.quantity or total_sh,
                                    reason_code=qty_err[0],
                                    reason_detail=qty_err[1],
                                )
                            )
                            continue

                        fill_price, exec_err = evaluate_open_execution(
                            bar=bar,
                            side=Side.SELL,
                            limit_down=limit_down,
                            limit_up=limit_up,
                            slippage_ticks=config.slippage_ticks,
                        )
                        if exec_err is not None or fill_price is None:
                            rejections.append(
                                RejectRecord(
                                    symbol=symbol,
                                    signal_date=intent.signal_date,
                                    trade_date=today,
                                    side=Side.SELL,
                                    requested_qty=exec_qty,
                                    reason_code=exec_err[0] if exec_err else "REJECTED",
                                    reason_detail=exec_err[1] if exec_err else "开盘不可成交",
                                )
                            )
                            continue

                        amount = round_money(Decimal(exec_qty) * fill_price)
                        fee = calculate_fees(
                            amount=amount,
                            side=Side.SELL,
                            trade_date=today,
                            exchange=exchange,
                            commission_rate=config.commission_rate,
                            min_commission=config.min_commission,
                        )
                        cash = round_money(cash + amount - fee.total_fee)

                        # FIFO 扣减已解锁批次并记录已平仓净盈亏
                        closed_cost, first_entry_date = self._consume_unlocked_lots_fifo(lots, exec_qty, today)
                        exit_net = round_money(amount - fee.total_fee)
                        net_pnl = round_money(exit_net - closed_cost)
                        net_ret = (net_pnl / closed_cost) if closed_cost > 0 else Decimal("0")
                        closed_trades.append(
                            ClosedTradeRecord(
                                symbol=symbol,
                                entry_date=first_entry_date or today,
                                exit_date=today,
                                quantity=exec_qty,
                                entry_cost_total=closed_cost,
                                exit_proceeds_net=exit_net,
                                net_pnl=net_pnl,
                                net_return=net_ret,
                            )
                        )

                        trade_id_seq += 1
                        remaining_total = sum(lot.shares for lot in lots)
                        trades.append(
                            TradeRecord(
                                trade_id=trade_id_seq,
                                symbol=symbol,
                                signal_date=intent.signal_date,
                                trade_date=today,
                                side=Side.SELL,
                                quantity=exec_qty,
                                raw_open_price=bar.open,
                                fill_price=fill_price,
                                amount=amount,
                                commission=fee.commission,
                                transfer_fee=fee.transfer_fee,
                                stamp_tax=fee.stamp_tax,
                                total_fee=fee.total_fee,
                                cash_after=cash,
                                position_after=remaining_total,
                                reason=intent.reason,
                            )
                        )
                        if remaining_total == 0:
                            pending_exit_intent = None
                            entry_cont_price = None
                            entry_trade_date = None
                            holding_trading_days = 0

                    else:  # Side.BUY（当日有效，不跨日延续）
                        fill_price, exec_err = evaluate_open_execution(
                            bar=bar,
                            side=Side.BUY,
                            limit_down=limit_down,
                            limit_up=limit_up,
                            slippage_ticks=config.slippage_ticks,
                        )
                        if exec_err is not None or fill_price is None:
                            rejections.append(
                                RejectRecord(
                                    symbol=symbol,
                                    signal_date=intent.signal_date,
                                    trade_date=today,
                                    side=Side.BUY,
                                    requested_qty=intent.quantity,
                                    reason_code=exec_err[0] if exec_err else "REJECTED",
                                    reason_detail=exec_err[1] if exec_err else "开盘不可成交",
                                )
                            )
                            continue

                        exec_qty, buy_err = self._resolve_buy_quantity(
                            intent=intent,
                            fill_price=fill_price,
                            available_cash=cash,
                            signal_equity=last_signal_equity,
                            trade_date=today,
                            exchange=exchange,
                            config=config,
                        )
                        if buy_err is not None or exec_qty < MAINBOARD_LOT_SIZE:
                            rejections.append(
                                RejectRecord(
                                    symbol=symbol,
                                    signal_date=intent.signal_date,
                                    trade_date=today,
                                    side=Side.BUY,
                                    requested_qty=intent.quantity,
                                    reason_code=buy_err[0] if buy_err else "INSUFFICIENT_CASH",
                                    reason_detail=buy_err[1] if buy_err else "可用现金不足买入 100 股一手及交易费用。",
                                )
                            )
                            continue

                        amount = round_money(Decimal(exec_qty) * fill_price)
                        fee = calculate_fees(
                            amount=amount,
                            side=Side.BUY,
                            trade_date=today,
                            exchange=exchange,
                            commission_rate=config.commission_rate,
                            min_commission=config.min_commission,
                        )
                        cash = round_money(cash - amount - fee.total_fee)

                        # 更新连续尺度加权入场价
                        new_entry_cont = fill_price * current_cum_factor
                        old_total = sum(lot.shares for lot in lots)
                        if entry_cont_price is None or old_total == 0:
                            entry_cont_price = new_entry_cont
                            entry_trade_date = today
                            holding_trading_days = 0
                        else:
                            entry_cont_price = (
                                entry_cont_price * Decimal(old_total) + new_entry_cont * Decimal(exec_qty)
                            ) / Decimal(old_total + exec_qty)

                        lots.append(
                            PositionLot(
                                symbol=symbol,
                                shares=exec_qty,
                                acquired_date=today,
                                unlock_date=next_trading_date,
                                raw_entry_price=fill_price,
                                entry_cum_factor=current_cum_factor,
                                cost_basis_total=round_money(amount + fee.total_fee),
                            )
                        )
                        trade_id_seq += 1
                        new_total = sum(lot.shares for lot in lots)
                        trades.append(
                            TradeRecord(
                                trade_id=trade_id_seq,
                                symbol=symbol,
                                signal_date=intent.signal_date,
                                trade_date=today,
                                side=Side.BUY,
                                quantity=exec_qty,
                                raw_open_price=bar.open,
                                fill_price=fill_price,
                                amount=amount,
                                commission=fee.commission,
                                transfer_fee=fee.transfer_fee,
                                stamp_tax=fee.stamp_tax,
                                total_fee=fee.total_fee,
                                cash_after=cash,
                                position_after=new_total,
                                reason=intent.reason,
                            )
                        )

            # 6) 收盘原始价估值与日账记录
            mark_close = bar.close if (not bar.is_suspended and bar.close > 0) else (last_valid_close or bar.close)
            if not bar.is_suspended and bar.close > 0:
                last_valid_close = bar.close

            total_shares = sum(lot.shares for lot in lots)
            sellable_shares = sum(lot.shares for lot in lots if lot.unlock_date <= today)
            market_value = round_money(Decimal(total_shares) * mark_close)
            equity = round_money(cash + receivable_dividend + market_value)

            daily_equity.append(
                DailyEquityRecord(
                    trade_date=today,
                    cash=cash,
                    receivable_dividend=receivable_dividend,
                    market_value=market_value,
                    equity=equity,
                    shares_total=total_shares,
                    shares_sellable=sellable_shares,
                    close_price=mark_close,
                    is_suspended=bar.is_suspended,
                )
            )
            close_shares_by_date[today] = total_shares
            if total_shares > 0:
                holding_trading_days += 1

            # 7) 构造截至 today 的 Point-in-Time 市场视图并调用策略（绝不含未来行情或未来事件）
            seen_bars.append(bar)
            seen_dates.append(today)
            cum_factors.append(current_cum_factor)
            continuous_closes.append(mark_close * current_cum_factor)

            anchor = current_cum_factor
            aligned_window = tuple(
                (mark_close if i == len(continuous_closes) - 1 else c / anchor)
                for i, c in enumerate(continuous_closes)
            )

            market_view = StrategyMarketView(
                symbol=symbol,
                as_of=today,
                dates=tuple(seen_dates),
                raw_bars=tuple(seen_bars),
                continuous_closes=tuple(continuous_closes),
                aligned_closes=aligned_window,
                cum_factors=tuple(cum_factors),
                current_bar=bar,
                current_aligned_close=aligned_window[-1],
                current_continuous_close=continuous_closes[-1],
            )
            entry_aligned = (
                align_price_to_signal_day(entry_cont_price, anchor)
                if (entry_cont_price is not None and total_shares > 0)
                else None
            )
            portfolio_view = PortfolioView(
                trade_date=today,
                cash=cash,
                receivable_dividend=receivable_dividend,
                equity=equity,
                shares_total=total_shares,
                shares_sellable=sellable_shares,
                has_position=total_shares > 0,
                has_pending_exit=pending_exit_intent is not None,
                entry_price_aligned=entry_aligned,
                entry_price_continuous=entry_cont_price if total_shares > 0 else None,
                holding_trading_days=holding_trading_days if total_shares > 0 else 0,
            )

            new_intents = strategy.on_close(market_view, portfolio_view) or []
            last_signal_equity = equity
            for intent in new_intents:
                if intent.side == Side.SELL and intent.sell_all:
                    pending_exit_intent = intent
                else:
                    pending_day_intents.append(intent)

        final_shares = sum(lot.shares for lot in lots)
        final_equity = daily_equity[-1].equity if daily_equity else cash

        result = BacktestResult(
            config=config,
            strategy_name=strategy.name,
            strategy_params=strategy.params(),
            engine_version=ENGINE_VERSION,
            daily_equity=daily_equity,
            trades=trades,
            closed_trades=closed_trades,
            rejections=rejections,
            dividends=dividends,
            final_cash=cash,
            final_receivable_dividend=receivable_dividend,
            final_shares=final_shares,
            final_equity=final_equity,
        )
        result.metrics = compute_metrics(result)
        return result

    @staticmethod
    def _build_timeline(
        symbol: str,
        bars: Sequence[DailyBar],
        trading_calendar: Optional[Sequence[date]],
    ) -> list[DailyBar]:
        """按日期升序构建交易所日历对齐的日线时间轴；缺失交易日按停牌沿用前收补位。"""
        sorted_bars = sorted(bars, key=lambda b: b.trade_date)
        if not sorted_bars:
            return []

        bar_map: dict[date, DailyBar] = {}
        for b in sorted_bars:
            if b.trade_date in bar_map:
                raise DataIntegrityError(symbol, b.trade_date, "同一交易日存在重复日线记录。")
            bar_map[b.trade_date] = b

        if not trading_calendar:
            return sorted_bars

        first_d = sorted_bars[0].trade_date
        last_d = sorted_bars[-1].trade_date
        cal_in_range = sorted(d for d in set(trading_calendar) if first_d <= d <= last_d)
        if not cal_in_range:
            return sorted_bars

        timeline: list[DailyBar] = []
        last_close: Optional[Decimal] = None
        for d in cal_in_range:
            if d in bar_map:
                b = bar_map[d]
                timeline.append(b)
                if not b.is_suspended and b.close > 0:
                    last_close = b.close
            elif last_close is not None:
                timeline.append(
                    DailyBar(
                        symbol=symbol,
                        trade_date=d,
                        open=last_close,
                        high=last_close,
                        low=last_close,
                        close=last_close,
                        preclose=last_close,
                        volume=0,
                        amount=ZERO,
                        is_suspended=True,
                        is_st=False,
                        source="calendar_halt_fill",
                    )
                )
        return timeline

    @staticmethod
    def _resolve_entitled_shares(
        action: CorporateAction,
        close_shares_by_date: dict[date, int],
        prev_bar: Optional[DailyBar],
    ) -> int:
        if not close_shares_by_date:
            return 0
        target_record = action.record_date or (prev_bar.trade_date if prev_bar else None)
        if target_record is None:
            return 0
        if target_record in close_shares_by_date:
            return close_shares_by_date[target_record]
        eligible_dates = [d for d in close_shares_by_date if d <= target_record]
        if not eligible_dates:
            return 0
        return close_shares_by_date[max(eligible_dates)]

    @staticmethod
    def _resolve_buy_quantity(
        intent: OrderIntent,
        fill_price: Decimal,
        available_cash: Decimal,
        signal_equity: Decimal,
        trade_date: date,
        exchange: str,
        config: BacktestConfig,
    ) -> tuple[int, Optional[tuple[str, str]]]:
        if intent.quantity is not None:
            qty = (intent.quantity // MAINBOARD_LOT_SIZE) * MAINBOARD_LOT_SIZE
            if qty < MAINBOARD_LOT_SIZE:
                return 0, ("LOT_SIZE_TOO_SMALL", f"买入股数 {intent.quantity} 不足主板一手（100 股）。")
            amt = round_money(Decimal(qty) * fill_price)
            fee = calculate_fees(
                amount=amt,
                side=Side.BUY,
                trade_date=trade_date,
                exchange=exchange,
                commission_rate=config.commission_rate,
                min_commission=config.min_commission,
            )
            if amt + fee.total_fee <= available_cash:
                return qty, None
            if not intent.allow_shrink_to_cash:
                return 0, (
                    "INSUFFICIENT_CASH",
                    f"可用现金 {available_cash:.2f} 不足以支付 {qty} 股成交额 {amt:.2f} 及费用 {fee.total_fee:.2f}。",
                )
            shrunk = size_buy_quantity(
                budget=amt,
                available_cash=available_cash,
                fill_price=fill_price,
                trade_date=trade_date,
                exchange=exchange,
                commission_rate=config.commission_rate,
                min_commission=config.min_commission,
            )
            if shrunk < MAINBOARD_LOT_SIZE:
                return 0, ("INSUFFICIENT_CASH", f"可用现金 {available_cash:.2f} 不足买入 100 股一手及费用。")
            return shrunk, None

        if intent.target_value is not None:
            budget = intent.target_value
        elif intent.target_weight is not None:
            budget = round_money(signal_equity * intent.target_weight)
        else:
            budget = available_cash

        qty = size_buy_quantity(
            budget=budget,
            available_cash=available_cash,
            fill_price=fill_price,
            trade_date=trade_date,
            exchange=exchange,
            commission_rate=config.commission_rate,
            min_commission=config.min_commission,
        )
        if qty < MAINBOARD_LOT_SIZE:
            return 0, (
                "INSUFFICIENT_CASH",
                f"目标预算 {budget:.2f} / 可用现金 {available_cash:.2f} 不足以按 {fill_price:.2f} 买入一手及费用。",
            )
        return qty, None

    @staticmethod
    def _consume_unlocked_lots_fifo(
        lots: list[PositionLot],
        qty_to_sell: int,
        today: date,
    ) -> tuple[Decimal, Optional[date]]:
        remaining = qty_to_sell
        allocated_cost = ZERO
        first_entry: Optional[date] = None
        new_lots: list[PositionLot] = []

        for lot in lots:
            if remaining <= 0 or lot.unlock_date > today:
                new_lots.append(lot)
                continue
            if first_entry is None:
                first_entry = lot.acquired_date
            if lot.shares <= remaining:
                allocated_cost = round_money(allocated_cost + lot.cost_basis_total)
                remaining -= lot.shares
            else:
                ratio = Decimal(remaining) / Decimal(lot.shares)
                part_cost = round_money(lot.cost_basis_total * ratio)
                allocated_cost = round_money(allocated_cost + part_cost)
                lot.shares -= remaining
                lot.cost_basis_total = round_money(lot.cost_basis_total - part_cost)
                remaining = 0
                new_lots.append(lot)

        lots[:] = new_lots
        return allocated_cost, first_entry
