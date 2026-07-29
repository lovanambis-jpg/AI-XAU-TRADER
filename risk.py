import math
import logging
import MetaTrader5 as mt5

from config import RISK_PERCENT, RR, ATR_SL_MULTIPLIER

# Inisialisasi Logger Proyek
logger = logging.getLogger(__name__)


def calculate_sl_tp(signal, price, atr, symbol=None):
    """
    Menghitung Stop Loss dan Take Profit berdasarkan ATR.
    (Dokumentasi parameter dipertahankan penuh sesuai spesifikasi...)
    """
    # PERBAIKAN BUG: Gunakan math.isnan secara universal tanpa batasan isinstance(float)
    # untuk mengantisipasi tipe data numpy.float64 dari pandas dataframe.
    try:
        if price is None or atr is None or math.isnan(float(price)) or math.isnan(float(atr)):
            return None, None
    except (ValueError, TypeError):
        return None, None

    if signal == "BUY":
        sl = price - (atr * ATR_SL_MULTIPLIER)
        tp = price + (atr * ATR_SL_MULTIPLIER * RR)
    elif signal == "SELL":
        sl = price + (atr * ATR_SL_MULTIPLIER)
        tp = price - (atr * ATR_SL_MULTIPLIER * RR)
    else:
        return None, None

    digits = 2
    if symbol is not None:
        info = mt5.symbol_info(symbol)
        if info is not None:
            digits = info.digits

    return round(sl, digits), round(tp, digits)


def calculate_lot(symbol, entry, sl, balance=None):
    """
    Menghitung lot berdasarkan risk management.
    (Dokumentasi parameter dipertahaman penuh untuk backward compatibility...)
    """
    if entry is None or sl is None:
        return 0.01

    if balance is None:
        account = mt5.account_info()
        if account is None:
            logger.error("Gagal mengambil account_info MT5 untuk perhitungan lot. Memakai lot minimum 0.01.")
            return 0.01
        balance = account.balance

    risk_money = balance * (RISK_PERCENT / 100)
    distance = abs(entry - sl)

    if math.isnan(distance):
        logger.warning(f"Jarak SL untuk {symbol} bernilai NaN. Memakai lot minimum 0.01.")
        return 0.01

    if distance <= 0:
        logger.warning(f"Jarak SL untuk {symbol} bernilai 0 atau negatif. Memakai lot minimum 0.01.")
        return 0.01

    info = mt5.symbol_info(symbol)
    if info is None:
        logger.error(f"Gagal mengambil spesifikasi simbol {symbol} dari MT5. Memakai lot minimum 0.01.")
        return 0.01

    tick_value = info.trade_tick_value
    tick_size = info.trade_tick_size

    if tick_value == 0 or tick_size == 0:
        logger.error(f"Spesifikasi tick untuk {symbol} tidak valid (Tick Value: {tick_value}, Size: {tick_size}).")
        return 0.01

    value_per_price = tick_value / tick_size
    lot = risk_money / (distance * value_per_price)

    # PERBAIKAN AUDIT & OPTIMASI DESAIN:
    # Menggunakan math.floor untuk pendekatan manajemen risiko yang lebih aman (Conservative Rounding)
    step = getattr(info, "volume_step", None)
    if step and step > 0:
        lot = math.floor(lot / step) * step

    # Amankan lot agar berada dalam batas regulasi broker
    lot = max(info.volume_min, lot)
    lot = min(info.volume_max, lot)

    return round(lot, 2)