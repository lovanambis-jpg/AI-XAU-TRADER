import pandas as pd


def generate_signal(df, higher_tf_df):
    """
    Menganalisis indikator dari timeframe saat ini (df) dan higher timeframe (higher_tf_df).
    Mengembalikan dictionary berisi signal, confidence, dan reason.
    """
    # PERBAIKAN AUDIT: Guard untuk data None/kosong/kurang dari 2 baris.
    if (
        df is None
        or higher_tf_df is None
        or len(df) < 2
        or len(higher_tf_df) < 1
    ):
        return {"signal": "HOLD", "confidence": 0, "reason": "Data kosong atau tidak mencukupi"}

    last = df.iloc[-1]
    prev = df.iloc[-2]
    htf = higher_tf_df.iloc[-1]

    # ==========================
    # TREND FILTERS
    # ==========================
    buy_trend = last["EMA20"] > last["EMA50"] > last["EMA200"]
    sell_trend = last["EMA20"] < last["EMA50"] < last["EMA200"]

    htf_buy = htf["EMA20"] > htf["EMA50"] > htf["EMA200"]
    htf_sell = htf["EMA20"] < htf["EMA50"] < htf["EMA200"]

    atr_mean = df["ATR"].tail(30).mean()

    # ==========================
    # EVALUASI SKOR BUY
    # ==========================
    buy_conf = 0
    buy_reasons = []

    if buy_trend:
        buy_conf += 25
        buy_reasons.append("M15_Bullish_Trend")
    if htf_buy:
        buy_conf += 20
        buy_reasons.append("H1_Bullish_Trend")
    if last["MACD"] > last["MACD_SIGNAL"]:
        buy_conf += 20
        buy_reasons.append("MACD_Golden_Cross")
    if 55.0 <= last["RSI"] <= 68.0:
        buy_conf += 15
        buy_reasons.append("RSI_Bullish_Momentum")
    if last["ATR"] > atr_mean:
        buy_conf += 10
        buy_reasons.append("High_Volatility")
    if last["close"] > prev["high"]:
        buy_conf += 10
        buy_reasons.append("Price_Breakout_High")

    # ==========================
    # EVALUASI SKOR SELL
    # ==========================
    sell_conf = 0
    sell_reasons = []

    if sell_trend:
        sell_conf += 25
        sell_reasons.append("M15_Bearish_Trend")
    if htf_sell:
        sell_conf += 20
        sell_reasons.append("H1_Bearish_Trend")
    if last["MACD"] < last["MACD_SIGNAL"]:
        sell_conf += 20
        sell_reasons.append("MACD_Death_Cross")
    if 32.0 <= last["RSI"] <= 45.0:
        sell_conf += 15
        sell_reasons.append("RSI_Bearish_Momentum")
    if last["ATR"] > atr_mean:
        sell_conf += 10
        sell_reasons.append("High_Volatility")
    if last["close"] < prev["low"]:
        sell_conf += 10
        sell_reasons.append("Price_Breakout_Low")

    # ==========================
    # PENENTUAN SINYAL AKHIR
    # ==========================
    # PERBAIKAN DESAIN: Membandingkan mana yang lebih kuat jika keduanya valid (mencegah bias sekuensial)
    if buy_conf >= 80 and buy_conf >= sell_conf:
        return {
            "signal": "BUY",
            "confidence": buy_conf,
            "reason": ", ".join(buy_reasons)
        }
    elif sell_conf >= 80 and sell_conf > buy_conf:
        return {
            "signal": "SELL",
            "confidence": sell_conf,
            "reason": ", ".join(sell_reasons)
        }

    # Jika tidak ada yang menembus threshold 80
    active_reasons = buy_reasons if buy_conf > sell_conf else sell_reasons
    reason_msg = ", ".join(active_reasons) if active_reasons else "No setup"
    
    return {
        "signal": "HOLD",
        "confidence": max(buy_conf, sell_conf),
        "reason": f"Weak setup ({reason_msg})"
    }