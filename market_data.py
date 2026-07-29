import MetaTrader5 as mt5
import pandas as pd
import logging  # PERBAIKAN SDS: Menggunakan logging resmi

from config import SYMBOL, BARS

# Setup logger internal proyek
logger = logging.getLogger(__name__)


def get_market_data(timeframe, bars=None, start=None, end=None, drop_last=True):
    """
    Mengambil data OHLC dari MT5.
    (Dokumentasi parameter tetap dipertahankan sesuai spesifikasi awal...)
    """
    
    # PERBAIKAN: Validasi edge case parameter start/end agar tidak terjadi silent bug
    if (start is not None and end is None) or (start is None and end is not None):
        logger.error("Parameter 'start' dan 'end' harus diisi keduanya secara bersamaan.")
        return None

    if start is not None and end is not None:
        rates = mt5.copy_rates_range(SYMBOL, timeframe, start, end)
    else:
        count = bars if bars is not None else BARS
        rates = mt5.copy_rates_from_pos(
            SYMBOL,
            timeframe,
            0,
            count
        )

    if rates is None or len(rates) == 0:
        # PERBAIKAN SDS: Mengganti print() dengan logger.error() untuk ketahanan live trading
        logger.error(f"Gagal mengambil data market untuk {SYMBOL}. Error MT5: {mt5.last_error()}")
        return None

    df = pd.DataFrame(rates)

    df["time"] = pd.to_datetime(df["time"], unit="s")

    if drop_last:
        # Buang candle terakhir (masih berjalan, belum close)
        df = df.iloc[:-1].reset_index(drop=True)

    if df.empty:
        logger.warning(f"DataFrame hasil filter kosong untuk pasangan {SYMBOL}.")
        return None

    # PERBAIKAN AUDIT: Jaga integritas timestamp (urutan kronologis & anti-duplikat),
    # tanpa mengubah nilai OHLC/kolom apa pun.
    df = (
        df.sort_values("time")
          .drop_duplicates(subset=["time"])
          .reset_index(drop=True)
    )

    return df


def get_m15(*args, **kwargs):
    """
    Mengambil data M15. Menggunakan *args dan **kwargs agar otomatis 
    backward compatible dan merujuk penuh pada parameter get_market_data.
    """
    return get_market_data(mt5.TIMEFRAME_M15, *args, **kwargs)


def get_h1(*args, **kwargs):
    """
    Mengambil data H1. Menggunakan *args dan **kwargs agar otomatis 
    backward compatible dan merujuk penuh pada parameter get_market_data.
    """
    return get_market_data(mt5.TIMEFRAME_H1, *args, **kwargs)