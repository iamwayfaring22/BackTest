# simulator.py - ядро симуляции сделок

import math
from datetime import datetime, timezone

# Константы (должны совпадать с теми, что были в quick_walk)
TRADE_CASH = 1000.0
INIT_CAPITAL = 2000.0
SIGNAL_DEBOUNCE_SEC = 1500
COST_RATE_ROUNDTRIP = 2.0 * (0.0005 + 0.0)  # fee 0.05%, slippage 0

def ms_to_utc(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

def simulate_combo_fast(
    symbol: str,
    run_key: str,
    c15, r15, r30, atr, d5, d10, b15, c1m,
    delta_th, min_score, conf_l, conf_s, sl_mult, tp_mult, exit_mode,
    use_b15, b15_l, b15_s,
    use_persist, persist_th,
    eff_dc_bars,
    i_from: int = 0,
    max_dd_stop_pct: float = None,
    collect_trade_log: bool = False,
    write_trade_log_csv: bool = False,
):
    # TradingView-like:
    equity = INIT_CAPITAL
    peak = INIT_CAPITAL
    max_dd = 0.0

    pos = 0
    entry = 0.0
    entry_time_ms = None

    sl_active = None
    tp_active = None

    trades = 0
    both_hit_bars = 0

    goready_streak = 0
    goready_side = 0

    last_go_time_ms = None

    trade_log = [] if collect_trade_log else None

    n = len(c15)
    if i_from < 0:
        i_from = 0
    if i_from >= n:
        profit_usdt = equity - INIT_CAPITAL
        pnl_pct = (profit_usdt / INIT_CAPITAL) * 100.0
        return (0, pnl_pct, 0.0, 0, profit_usdt, None) if collect_trade_log else (0, pnl_pct, 0.0, 0, profit_usdt)

    for i in range(i_from, n):
        t_bar_ms = c15[i]["t"]
        o_ = c15[i]["o"]
        cl = c15[i]["c"]
        hi = c15[i]["h"]
        lo = c15[i]["l"]

        rm = r15[i]
        rc = r30[i]
        a = atr[i]
        d = d5[i]
        dp = d10[i]
        bm = b15[i]

        # side
        long_main = (rm > 65.0) and (d > delta_th)
        short_main = (rm < 35.0) and (d < -delta_th)
        side = 1 if long_main else (-1 if short_main else 0)

        # confirm (R30)
        confirm_ok = (rc >= conf_l) if side == 1 else ((rc <= conf_s) if side == -1 else False)

        # score
        if side == 1:
            trend_main = (rm - 50.0) / 50.0
            trend_conf = (rc - 50.0) / 50.0
        elif side == -1:
            trend_main = (50.0 - rm) / 50.0
            trend_conf = (50.0 - rc) / 50.0
        else:
            trend_main = trend_conf = 0.0

        delta_strength = min(abs(d) / max(delta_th, 1e-9), 2.0) / 2.0
        score = 100.0 * (
            0.45 * max(0.0, min(trend_main, 1.0)) +
            0.25 * max(0.0, min(trend_conf, 1.0)) +
            0.30 * max(0.0, min(delta_strength, 1.0))
        )

        # exits: SL/TP in-bar
        if pos != 0 and (sl_active is not None) and (tp_active is not None):
            if pos == 1:  # LONG
                hit_sl = lo <= float(sl_active)
                hit_tp = hi >= float(tp_active)
                if hit_sl or hit_tp:
                    if hit_sl and hit_tp:
                        both_hit_bars += 1
                        resolved_reason = None
                        for m1 in c1m:
                            if m1["t"] < t_bar_ms: continue
                            if m1["t"] >= t_bar_ms + 15 * 60000: break
                            m1_hit_sl = m1["l"] <= float(sl_active)
                            m1_hit_tp = m1["h"] >= float(tp_active)
                            if m1_hit_tp and not m1_hit_sl:
                                resolved_reason = "BOTH_TP"
                                exit_px = float(tp_active)
                                break
                            elif m1_hit_sl and not m1_hit_tp:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                            elif m1_hit_tp and m1_hit_sl:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                        if not resolved_reason:
                            exit_px = float(tp_active) if (cl >= o_) else float(sl_active)
                            exit_reason = "BOTH_TP" if (cl >= o_) else "BOTH_SL"
                        else:
                            exit_reason = resolved_reason
                    else:
                        exit_px = float(sl_active) if hit_sl else float(tp_active)
                        exit_reason = "SL" if hit_sl else "TP"

                    ret = (exit_px - entry) / entry - COST_RATE_ROUNDTRIP
                    equity += TRADE_CASH * ret
                    trades += 1

                    if trade_log is not None:
                        trade_log.append({
                            "symbol": symbol,
                            "side": "LONG",
                            "entry_time_utc": ms_to_utc(entry_time_ms) if entry_time_ms else "",
                            "exit_bar_open_utc": ms_to_utc(t_bar_ms),
                            "entry_px": entry,
                            "exit_px": exit_px,
                            "exit_reason": exit_reason,
                            "ret_pct": ret * 100.0,
                            "equity": equity,
                        })

                    pos = 0
                    entry = 0.0
                    entry_time_ms = None
                    sl_active = None
                    tp_active = None

            else:  # SHORT
                hit_sl = hi >= float(sl_active)
                hit_tp = lo <= float(tp_active)
                if hit_sl or hit_tp:
                    if hit_sl and hit_tp:
                        both_hit_bars += 1
                        resolved_reason = None
                        for m1 in c1m:
                            if m1["t"] < t_bar_ms: continue
                            if m1["t"] >= t_bar_ms + 15 * 60000: break
                            m1_hit_sl = m1["h"] >= float(sl_active)
                            m1_hit_tp = m1["l"] <= float(tp_active)
                            if m1_hit_tp and not m1_hit_sl:
                                resolved_reason = "BOTH_TP"
                                exit_px = float(tp_active)
                                break
                            elif m1_hit_sl and not m1_hit_tp:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                            elif m1_hit_tp and m1_hit_sl:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                        if not resolved_reason:
                            exit_px = float(sl_active) if (cl >= o_) else float(tp_active)
                            exit_reason = "BOTH_SL" if (cl >= o_) else "BOTH_TP"
                        else:
                            exit_reason = resolved_reason
                    else:
                        exit_px = float(sl_active) if hit_sl else float(tp_active)
                        exit_reason = "SL" if hit_sl else "TP"

                    ret = (entry - exit_px) / entry - COST_RATE_ROUNDTRIP
                    equity += TRADE_CASH * ret
                    trades += 1

                    if trade_log is not None:
                        trade_log.append({
                            "symbol": symbol,
                            "side": "SHORT",
                            "entry_time_utc": ms_to_utc(entry_time_ms) if entry_time_ms else "",
                            "exit_bar_open_utc": ms_to_utc(t_bar_ms),
                            "entry_px": entry,
                            "exit_px": exit_px,
                            "exit_reason": exit_reason,
                            "ret_pct": ret * 100.0,
                            "equity": equity,
                        })

                    pos = 0
                    entry = 0.0
                    entry_time_ms = None
                    sl_active = None
                    tp_active = None

        # filters b15 / persist
        if side == 1:
            b15_ok = (bm >= float(b15_l)) if use_b15 else True
            persist_ok = (dp >= float(persist_th)) if use_persist else True
        elif side == -1:
            b15_ok = (bm <= float(b15_s)) if use_b15 else True
            persist_ok = (dp <= -float(persist_th)) if use_persist else True
        else:
            b15_ok = persist_ok = False

        debounce_ok = (last_go_time_ms is None) or ((t_bar_ms - last_go_time_ms) > (SIGNAL_DEBOUNCE_SEC * 1000))
        goready_now = (side != 0) and confirm_ok and (score >= min_score) and (a > 0) and b15_ok and persist_ok and debounce_ok

        # double-confirm streak
        if goready_now:
            if goready_side == side:
                goready_streak += 1
            else:
                goready_side = side
                goready_streak = 1
        else:
            goready_side = 0
            goready_streak = 0

        # entry on close
        if pos == 0 and goready_now and goready_streak >= int(eff_dc_bars):
            entry = cl
            pos = side
            entry_time_ms = t_bar_ms + 15 * 60_000
            last_go_time_ms = t_bar_ms

            if a > 0:
                if pos == 1:
                    sl_active = entry - sl_mult * a
                    tp_active = entry + tp_mult * a
                else:
                    sl_active = entry + sl_mult * a
                    tp_active = entry - tp_mult * a
            else:
                sl_active = None
                tp_active = None

        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        max_dd = max(max_dd, dd)

        if (max_dd_stop_pct is not None) and (max_dd * 100.0 >= float(max_dd_stop_pct)):
            break

    # write trade log csv (только если явно попросили)
    if write_trade_log_csv and trade_log:
        import os
        ensure_dir = lambda p: os.makedirs(p, exist_ok=True)  # простая заглушка
        RUNS_DIR = os.path.join(os.path.dirname(__file__), "runs", "2025-11-01_to_now")  # примерно, но лучше передавать
        p = os.path.join(RUNS_DIR, f"trades_{symbol}_{run_key}.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("symbol,side,entry_time_utc,exit_bar_open_utc,entry_px,exit_px,exit_reason,ret_pct,equity\n")
            for r in trade_log:
                f.write(
                    f'{r["symbol"]},{r["side"]},{r["entry_time_utc"]},{r["exit_bar_open_utc"]},'
                    f'{r["entry_px"]:.8f},{r["exit_px"]:.8f},{r["exit_reason"]},{r["ret_pct"]:.6f},{r["equity"]:.4f}\n'
                )

    profit_usdt = equity - INIT_CAPITAL
    pnl_pct = (profit_usdt / INIT_CAPITAL) * 100.0

    if collect_trade_log:
        return trades, pnl_pct, max_dd * 100.0, both_hit_bars, profit_usdt, trade_log
    else:
        return trades, pnl_pct, max_dd * 100.0, both_hit_bars, profit_usdt