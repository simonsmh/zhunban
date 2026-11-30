from __future__ import annotations

from datetime import date, time
from decimal import Decimal
from types import SimpleNamespace

from app.engine.calculator import (
    calc_effective_single_pos_cap,
    calc_emotion_temperature,
    calc_exact_limit_up_pct,
    calc_limit_up_price,
    calc_trade_fees,
    compute_trade_analytics,
    evaluate_auction_snapshot,
)
from app.engine.rules import PositionExitTick, RuleEngine, StockOrderbookTick


def test_exact_limit_up_price_decimal_rounding():
    # 10.05 * 1.10 = 11.055 -> ROUND_HALF_UP -> 11.06 (not 11.05 from banker's rounding!)
    assert calc_limit_up_price("10.05") == Decimal("11.06")
    # Low price stock: 3.15 * 1.10 = 3.465 -> 3.47 (+10.16%, showing why fixed +9.8% is wrong)
    assert calc_limit_up_price("3.15") == Decimal("3.47")
    assert calc_exact_limit_up_pct("3.15") == 10.16


def test_emotion_temperature_never_zero_fills_missing():
    assert calc_emotion_temperature(3000, 1500, None, 4, 10, 2.0, 2, 4) is None
    temp = calc_emotion_temperature(3500, 1400, 75.0, 5, 14, 2.5, 3, 5)
    assert temp is not None
    assert 50.0 < temp < 90.0


def test_p0_veto_and_missing_data_anomaly():
    engine = RuleEngine()
    # PRD 11-30 case: 58.3% broken rate -> P0 veto
    r1 = engine.evaluate_market_p0(broken_rate=58.3, limit_down_count=5, yesterday_lu_big_loss_ratio=12.0, emotion_temp=87.0)
    assert r1.risk_p0_veto is True
    assert r1.risk_data_anomaly is False
    assert r1.total_pos_cap == 0

    # Nuclear ebb: limit_down >= 12 -> P0 veto
    r2 = engine.evaluate_market_p0(broken_rate=20.0, limit_down_count=12, yesterday_lu_big_loss_ratio=10.0, emotion_temp=30.0)
    assert r2.risk_p0_veto is True
    assert r2.cycle_code == "EBB"

    # Missing data -> anomaly, never zero-fill
    r3 = engine.evaluate_market_p0(broken_rate=None, limit_down_count=None, yesterday_lu_big_loss_ratio=None, emotion_temp=None)
    assert r3.risk_p0_veto is True
    assert r3.risk_data_anomaly is True


def test_p2_mode_b_and_p0_short_circuit_suppression():
    engine = RuleEngine()
    tick = StockOrderbookTick(
        stock_code="000603",
        stock_name="盛达资源",
        prev_close=Decimal("14.32"),
        limit_up_price=Decimal("15.75"),
        current_price=Decimal("15.75"),
        pct_change=9.99,
        vwap=Decimal("15.20"),
        turnover_pct=14.0,
        ask1_amount_wan=0.0,
        ask1_decay_3s_pct=100.0,
        ask1_to_5_total_wan=0.0,
        seal_amount_wan=4200.0,
        float_cap_yi=98.5,
        sealed_seconds=45,
        broken_count=0,
        max_pullback_after_break_pct=0.0,
        first_touch_time=time(9, 42),
        trigger_mode="MODE_B_SEAL",
    )

    # Normal launch market -> triggers P2
    ok_risk = engine.evaluate_market_p0(23.8, 3, 8.0, 65.0)
    res_ok = engine.evaluate_watchlist_tick(tick, ok_risk, 23.8, 20, use_debounce=True)
    assert res_ok["status"] == "P2_TRIGGER"
    assert res_ok["signal"] is not None
    assert res_ok["signal"].level == "P2"

    # Debounce within 180s suppresses duplicate P2 push
    res_dup = engine.evaluate_watchlist_tick(tick, ok_risk, 23.8, 20, use_debounce=True)
    assert res_dup["status"] == "P2_TRIGGER"
    assert res_dup["signal"] is None

    # P0 veto blocks P2 completely
    engine.reset_debounce()
    veto_risk = engine.evaluate_market_p0(58.3, 8, 28.0, 87.0)
    res_blocked = engine.evaluate_watchlist_tick(tick, veto_risk, 58.3, 0, use_debounce=False)
    assert res_blocked["status"] == "P0_BLOCKED"
    assert res_blocked["signal"] is None


def test_individual_reverse_vetoes():
    engine = RuleEngine()
    ok_risk = engine.evaluate_market_p0(20.0, 2, 5.0, 62.0)

    # Tail attack after 14:30
    tick = StockOrderbookTick(
        stock_code="600580",
        stock_name="卧龙电驱",
        prev_close=Decimal("16.45"),
        limit_up_price=Decimal("18.10"),
        current_price=Decimal("18.10"),
        pct_change=10.03,
        vwap=Decimal("17.50"),
        turnover_pct=15.0,
        ask1_amount_wan=0.0,
        ask1_decay_3s_pct=100.0,
        ask1_to_5_total_wan=0.0,
        seal_amount_wan=5000.0,
        float_cap_yi=200.0,
        sealed_seconds=60,
        broken_count=0,
        max_pullback_after_break_pct=0.0,
        first_touch_time=time(14, 35),
        trigger_mode="MODE_B_SEAL",
    )
    res = engine.evaluate_watchlist_tick(tick, ok_risk, 20.0, 20, use_debounce=False)
    assert res["status"] == "REVERSE_VETO"
    assert "尾盘偷袭" in (res["reverse_veto_reason"] or "")


def test_next_day_exit_three_tiers():
    engine = RuleEngine()
    # Yesterday broken board + below VWAP after 09:35 -> STOP_LOSS_NOW
    weak = PositionExitTick(
        stock_code="600410",
        stock_name="华胜天成",
        prev_close=Decimal("20.00"),
        open_price=Decimal("19.20"),
        current_price=Decimal("19.10"),
        vwap=Decimal("19.35"),
        limit_up_price=Decimal("22.00"),
        was_sealed_yesterday=False,
        current_time=time(9, 40),
    )
    res = engine.evaluate_next_day_exit(weak, use_debounce=False)
    assert res["action"] == "STOP_LOSS_NOW"
    assert res["signal"] is not None
    assert res["signal"].level == "P1"


def test_auction_rules_fees_and_cooling_off():
    status1, _ = evaluate_auction_snapshot(10.0, is_one_word_limit_up=True, vol_ratio=0.5)
    assert status1 == "EXCLUDED_ONE_WORD"
    status2, _ = evaluate_auction_snapshot(-3.5, is_one_word_limit_up=False, vol_ratio=1.2)
    assert status2 == "EXCLUDED_LOW_OPEN"
    status3, _ = evaluate_auction_snapshot(7.5, is_one_word_limit_up=False, vol_ratio=1.1)
    assert status3 == "WARN_HIGH_OPEN"

    fees = calc_trade_fees("10.00", "11.00", 1000)
    assert fees.commission == Decimal("10.00")  # min 5 buy + min 5 sell
    assert fees.stamp_duty == Decimal("5.50")  # 11000 * 0.0005
    assert fees.net_pnl == Decimal("1000.00") - fees.fee_total

    # 3 consecutive broken board losses trigger cooling-off & halve position cap
    mock_trades = [
        SimpleNamespace(
            trade_date=date(2026, 11, i + 1),
            stock_name=f"股{i}",
            net_pnl=Decimal("-1500.00"),
            pnl_pct=-4.5,
            was_broken_board=True,
            is_disciplined=True,
            board_position="首板",
            trigger_mode="MODE_B_SEAL",
        )
        for i in range(3)
    ]
    analytics = compute_trade_analytics(mock_trades, account_capital=200000.0)
    assert analytics["sample_warning"] is True
    assert analytics["cooling_off_active"] is True
    assert calc_effective_single_pos_cap(20, 40, cooling_off_active=True) == 10
