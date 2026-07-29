import pandas as pd


def calculate_indicators(df):
    # PERBAIKAN AUDIT: guard eksplisit untuk df None/kosong
    if df is None or df.empty:
        return df

    # PERBAIKAN DESAIN: Gunakan .copy() untuk menghindari efek samping (side-effects) pada df asli
    df = df.copy()

    # ===================
    # EMA
    # ===================
    df["EMA20"] = df["close"].ewm(span=20, adjust=False).mean()
    df["EMA50"] = df["close"].ewm(span=50, adjust=False).mean()
    df["EMA200"] = df["close"].ewm(span=200, adjust=False).mean()

    # ===================
    # RSI (Diselaraskan dengan standar Wilder's / MT5)
    # ===================
    delta = df["close"].diff()

    gain = delta.where(delta > 0, 0.0)
    loss = (-delta.where(delta < 0, 0.0))

    # Menggunakan ewm dengan alpha=1/period (Standard Wilder's RMA yang dipakai MT5)
    avg_gain = gain.ewm(alpha=1/14, min_periods=14, adjust=False).mean()
    avg_loss = loss.ewm(alpha=1/14, min_periods=14, adjust=False).mean()

    # PERBAIKAN BUG: Menghindari division by zero jika avg_loss nilainya 0
    rs = avg_gain / avg_loss
    df["RSI"] = 100 - (100 / (1 + rs))
    df["RSI"] = df["RSI"].fillna(50.0)  # Netralisasi jika terjadi NaN/Inf

    # ===================
    # MACD
    # ===================
    ema12 = df["close"].ewm(span=12, adjust=False).mean()
    ema26 = df["close"].ewm(span=26, adjust=False).mean()

    df["MACD"] = ema12 - ema26
    df["MACD_SIGNAL"] = df["MACD"].ewm(span=9, adjust=False).mean()

    # ===================
    # ATR
    # ===================
    high_low = df["high"] - df["low"]
    high_close = (df["high"] - df["close"].shift()).abs()
    low_close = (df["low"] - df["close"].shift()).abs()

    tr = pd.concat([high_low, high_close, low_close], axis=1).max(axis=1)

    # Standar ATR MT5 umumnya menggunakan Wilder's Smoothing (alpha=1/14)
    df["ATR"] = tr.ewm(alpha=1/14, min_periods=14, adjust=False).mean()

    return df