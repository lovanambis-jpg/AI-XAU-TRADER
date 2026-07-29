# ======================================================================
# LOGGING (PERBAIKAN DESAIN: Gunakan getLogger tanpa menimpa root basicConfig)
# ======================================================================
import logging
import os
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

import numpy as np
import pandas as pd
import MetaTrader5 as mt5

from config import SYMBOL, RR
from market_data import get_m15, get_h1
from indicators import calculate_indicators
from strategy import generate_signal
from risk import calculate_sl_tp, calculate_lot
from journal import write_rows

logger = logging.getLogger("backtest")


# ======================================================================
# KONSTANTA BACKTEST
# ======================================================================
BACKTEST_M15_BARS = 5000   
BACKTEST_H1_BARS = 1600    
WARMUP_BARS = 210
MAX_HOLD_BARS = 200
FALLBACK_INITIAL_BALANCE = 10000.0  # PERBAIKAN: Diubah ke standar 10k dinamis yang stabil

LOG_DIR = "logs"
BACKTEST_CSV = os.path.join(LOG_DIR, "backtest.csv")
H1_MINUTES = 60  


@dataclass
class Trade:
    """Representasi satu trade hasil simulasi backtest."""
    entry_time: pd.Timestamp
    exit_time: pd.Timestamp
    signal: str
    entry: float
    sl: float
    tp: float
    lot: float
    confidence: int
    result: str            
    exit_price: float
    profit: float           
    balance_after: float
    drawdown_pct: float
    duration_bars: int
    duration_minutes: float
    exit_reason: str        


# ======================================================================
# HELPER — ALIGNMENT WAKTU M15 <-> H1 (PERBAIKAN SINKRONISASI AKURAT)
# ======================================================================
def _align_htf_end_indices(m15_times: pd.Series, htf_times: pd.Series, htf_minutes: int) -> np.ndarray:
    """
    Untuk tiap timestamp M15, hitung index akhir slice H1 secara akurat.
    Candle H1 yang OPEN di jam 08:00 artinya CLOSE di jam 09:00. Jadi pada M15 jam 09:00, 
    candle H1 08:00 sudah close dan bisa dipakai.
    """
    # PERBAIKAN BUG: Cutoff adalah waktu berjalan M15 itu sendiri. Sisi 'right' searchsorted
    # pada htf_times + htf_minutes memastikan kita hanya mengambil H1 yang (open_time + 60m) <= m15_time.
    m15_values = m15_times.values.astype("datetime64[ns]")
    htf_close_values = htf_times.values.astype("datetime64[ns]") + np.timedelta64(htf_minutes, "m")
    return np.searchsorted(htf_close_values, m15_values, side="right")


def _price_distance_to_money(symbol: str, signal: str, entry: float, exit_price: float, lot: float) -> float:
    info = mt5.symbol_info(symbol)
    direction = 1 if signal == "BUY" else -1

    if info is None or getattr(info, "trade_tick_size", 0) == 0:
        return (exit_price - entry) * direction * lot

    value_per_price = info.trade_tick_value / info.trade_tick_size
    return (exit_price - entry) * direction * lot * value_per_price


def _simulate_trade(
    m15: pd.DataFrame,
    entry_idx: int,
    signal: str,
    sl: float,
    tp: float,
    max_hold_bars: int = MAX_HOLD_BARS,
) -> Tuple[int, float, str]:
    n = len(m15)
    last_idx = min(entry_idx + max_hold_bars, n - 1)

    for i in range(entry_idx + 1, last_idx + 1):
        bar = m15.iloc[i]

        if signal == "BUY":
            hit_tp = bar["high"] >= tp
            hit_sl = bar["low"] <= sl
        else:  
            hit_tp = bar["low"] <= tp
            hit_sl = bar["high"] >= sl

        if hit_sl:
            return i, sl, "SL"
        if hit_tp:
            return i, tp, "TP"

    exit_price = float(m15.iloc[last_idx]["close"])
    return last_idx, exit_price, "TIMEOUT"


def _longest_streak(trades: List[Trade], result: str) -> int:
    longest = current = 0
    for t in trades:
        if t.result == result:
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return longest


def _compute_statistics(trades: List[Trade]) -> Dict[str, Any]:
    total = len(trades)
    if total == 0:
        return {"total": 0}

    buys = [t for t in trades if t.signal == "BUY"]
    sells = [t for t in trades if t.signal == "SELL"]
    wins = [t for t in trades if t.result == "WIN"]
    losses = [t for t in trades if t.result == "LOSS"]

    gross_profit = sum(t.profit for t in wins)
    gross_loss = abs(sum(t.profit for t in losses))

    win_rate = len(wins) / total * 100
    loss_rate = len(losses) / total * 100

    avg_profit = gross_profit / len(wins) if wins else 0.0
    avg_loss = gross_loss / len(losses) if losses else 0.0

    largest_win = max((t.profit for t in wins), default=0.0)
    largest_loss = abs(min((t.profit for t in losses), default=0.0))

    net_profit = gross_profit - gross_loss
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else float("inf")
    average_rr = (avg_profit / avg_loss) if avg_loss > 0 else float("inf")
    expectancy = (win_rate / 100 * avg_profit) - (loss_rate / 100 * avg_loss)
    max_drawdown = max((t.drawdown_pct for t in trades), default=0.0)
    avg_duration_min = sum(t.duration_minutes for t in trades) / total
    timeouts = sum(1 for t in trades if t.exit_reason == "TIMEOUT")

    return {
        "total": total,
        "buy": len(buys),
        "sell": len(sells),
        "win": len(wins),
        "loss": len(losses),
        "win_rate": win_rate,
        "gross_profit": gross_profit,
        "gross_loss": gross_loss,
        "net_profit": net_profit,
        "avg_profit": avg_profit,
        "avg_loss": avg_loss,
        "largest_win": largest_win,
        "largest_loss": largest_loss,
        "profit_factor": profit_factor,
        "average_rr": average_rr,
        "expectancy": expectancy,
        "max_drawdown": max_drawdown,
        "longest_win_streak": _longest_streak(trades, "WIN"),
        "longest_loss_streak": _longest_streak(trades, "LOSS"),
        "avg_duration_min": avg_duration_min,
        "timeouts": timeouts,
    }


def run_backtest(
    m15_bars: int = BACKTEST_M15_BARS,
    h1_bars: int = BACKTEST_H1_BARS,
    warmup_bars: int = WARMUP_BARS,
    initial_balance: Optional[float] = None,  # PARAMETER BARU: Fleksibilitas modal awal statis
) -> List[Trade]:
    if not mt5.initialize():
        raise RuntimeError("Gagal terhubung ke MT5. Pastikan terminal MT5 aktif.")

    logger.info("Terhubung ke MT5.")

    try:
        m15 = get_m15(bars=m15_bars)
        h1 = get_h1(bars=h1_bars)

        if m15 is None or m15.empty or h1 is None or h1.empty:
            raise RuntimeError("Data historis M15/H1 gagal diambil dari MT5.")

        logger.info("Data diambil: %d candle M15, %d candle H1.", len(m15), len(h1))

        m15 = calculate_indicators(m15)
        h1 = calculate_indicators(h1)

        if len(m15) < warmup_bars + 2:
            logger.warning("Data M15 terlalu pendek dari warmup_bars.")
            return []

        htf_end_idx = _align_htf_end_indices(m15["time"], h1["time"], H1_MINUTES)

        # OPTIMASI DESAIN: Prioritaskan initial_balance konstan untuk stabilitas pengujian
        if initial_balance is not None:
            balance = initial_balance
        else:
            account = mt5.account_info()
            balance = account.balance if account is not None else FALLBACK_INITIAL_BALANCE
            
        peak_balance = balance
        logger.info("Starting balance (equity simulasi): %.2f", balance)

        trades: List[Trade] = []
        i = warmup_bars

        while i < len(m15) - 1:
            m15_slice = m15.iloc[: i + 1]
            
            # Pengamanan batas index H1 hasil alignment
            h1_limit = min(htf_end_idx[i], len(h1))
            h1_slice = h1.iloc[:h1_limit]

            signal_result = generate_signal(m15_slice, h1_slice)
            signal = signal_result["signal"]
            confidence = signal_result["confidence"]

            if signal == "HOLD":
                i += 1
                continue

            last = m15.iloc[i]
            entry = float(last["close"])
            atr = float(last["ATR"]) if pd.notna(last["ATR"]) else None

            sl, tp = calculate_sl_tp(signal, entry, atr, symbol=SYMBOL)
            if sl is None or tp is None:
                i += 1
                continue

            lot = calculate_lot(SYMBOL, entry, sl, balance=balance)
            exit_idx, exit_price, exit_reason = _simulate_trade(m15, i, signal, sl, tp)

            profit = _price_distance_to_money(SYMBOL, signal, entry, exit_price, lot)
            result = "WIN" if profit > 0 else "LOSS"

            balance += profit
            peak_balance = max(peak_balance, balance)
            drawdown_pct = ((peak_balance - balance) / peak_balance * 100) if peak_balance > 0 else 0.0

            entry_time = last["time"]
            exit_time = m15.iloc[exit_idx]["time"]
            duration_bars = exit_idx - i
            duration_minutes = (exit_time - entry_time).total_seconds() / 60.0

            trade = Trade(
                entry_time=entry_time, exit_time=exit_time, signal=signal, entry=entry,
                sl=sl, tp=tp, lot=lot, confidence=confidence, result=result,
                exit_price=exit_price, profit=profit, balance_after=balance,
                drawdown_pct=drawdown_pct, duration_bars=duration_bars,
                duration_minutes=duration_minutes, exit_reason=exit_reason
            )
            trades.append(trade)

            if exit_reason == "TIMEOUT":
                logger.warning("Trade #%d mencapai batas hold bar.", len(trades))

            i = exit_idx + 1

        return trades
    finally:
        mt5.shutdown()
        logger.info("Koneksi MT5 ditutup.")


def _fmt(value: float) -> str:
    return "∞" if value == float("inf") else f"{value:.2f}"


def print_report(stats: Dict[str, Any], symbol: str, trades: List[Trade]) -> None:
    print("\n" + "=" * 40)
    print("AI XAU TRADER BACKTEST")
    print("=" * 40)

    if stats.get("total", 0) == 0:
        print("Tidak ada trade yang tersimulasi pada periode ini.")
        print("=" * 40)
        return

    period_start = trades[0].entry_time
    period_end = trades[-1].exit_time

    print(f"Symbol         : {symbol}")
    print("Timeframe      : M15 (entry) / H1 (filter tren)")
    print(f"Period         : {period_start} s/d {period_end}")
    print("-" * 40)
    print(f"Trade          : {stats['total']}")
    print(f"BUY            : {stats['buy']}")
    print(f"SELL           : {stats['sell']}")
    print(f"Win            : {stats['win']}")
    print(f"Loss           : {stats['loss']}")
    print(f"Win Rate       : {stats['win_rate']:.2f}%")
    print(f"Profit Factor  : {_fmt(stats['profit_factor'])}")
    print(f"Gross Profit   : {stats['gross_profit']:.2f}")
    print(f"Gross Loss     : {stats['gross_loss']:.2f}")
    print(f"Net Profit     : {stats['net_profit']:.2f}")
    print(f"Max Drawdown   : {stats['max_drawdown']:.2f}%")
    print(f"Average RR     : {_fmt(stats['average_rr'])}")
    print(f"Largest Win    : {stats['largest_win']:.2f}")
    print(f"Largest Loss   : {stats['largest_loss']:.2f}")
    print(f"Expectancy     : {stats['expectancy']:.2f}")
    print("=" * 40)
    print(f"Average Profit          : {stats['avg_profit']:.2f}")
    print(f"Average Loss            : {stats['avg_loss']:.2f}")
    print(f"Longest Winning Streak  : {stats['longest_win_streak']}")
    print(f"Longest Losing Streak   : {stats['longest_loss_streak']}")
    print(f"Average Trade Duration  : {stats['avg_duration_min']:.1f} menit")
    if stats["timeouts"]:
        print(f"(Catatan: {stats['timeouts']} trade ditutup TIMEOUT)")
    print("=" * 40)


def export_csv(trades: List[Trade], path: str = BACKTEST_CSV) -> None:
    rows = [
        {
            "Date": t.entry_time.isoformat(),
            "Signal": t.signal,
            "Entry": t.entry,
            "SL": t.sl,
            "TP": t.tp,
            "Lot": t.lot,
            "Result": t.result,
            "Profit": round(t.profit, 2),
            "Balance": round(t.balance_after, 2),
            "Drawdown": round(t.drawdown_pct, 2),
        }
        for t in trades
    ]
    fieldnames = ["Date", "Signal", "Entry", "SL", "TP", "Lot", "Result", "Profit", "Balance", "Drawdown"]
    write_rows(path, rows, fieldnames=fieldnames)
    logger.info("Journal backtest tersimpan ke %s.", path)


def main() -> None:
    # Setup logging lokal hanya saat file dijalankan sebagai main script
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    try:
        trades = run_backtest()
    except Exception as exc:
        logger.exception("Backtest gagal dijalankan: %s", exc)
        return

    stats = _compute_statistics(trades)
    print_report(stats, SYMBOL, trades)

    if trades:
        export_csv(trades)


if __name__ == "__main__":
    main()