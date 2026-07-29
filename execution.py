import logging
import MetaTrader5 as mt5

from config import SYMBOL, MAGIC, DEVIATION, FILLING_MODES, DRY_RUN

# Inisialisasi Logger sesuai spesifikasi SDS
logger = logging.getLogger(__name__)


def send_order(signal, lot, sl=None, tp=None, symbol=SYMBOL):
    """
    Mengirim order ke MT5 dengan penanganan filling mode dinamis.
    (Dokumentasi perbaikan audit dipertahankan penuh...)
    """
    if signal not in ("BUY", "SELL"):
        logger.warning("Eksekusi dibatalkan: Tidak ada sinyal valid (Harus BUY/SELL).")
        return {"success": False, "reason": "NO_SIGNAL"}

    # Ambil tick awal untuk validasi awal dan mode DRY_RUN
    tick = mt5.symbol_info_tick(symbol)
    if tick is None:
        logger.error(f"Eksekusi gagal: Harga tick terbaru untuk {symbol} tidak ditemukan.")
        return {"success": False, "reason": "NO_TICK"}

    if signal == "BUY":
        order_type = mt5.ORDER_TYPE_BUY
        price = tick.ask
    else:  # SELL
        order_type = mt5.ORDER_TYPE_SELL
        price = tick.bid

    # Penanganan Safe Mode DRY_RUN
    if DRY_RUN:
        logger.info(f"[DRY_RUN ACTIVE] Sinyal: {signal} | Volume: {lot} lot @ {price} | SL: {sl} | TP: {tp}")
        return {
            "success": True,
            "dry_run": True,
            "signal": signal,
            "price": price,
            "lot": lot,
            "sl": sl,
            "tp": tp,
        }

    for filling in FILLING_MODES:
        # OPTIMASI LIVE: Ambil tick harga paling baru di setiap siklus loop untuk mencegah Stale Price / Requote
        live_tick = mt5.symbol_info_tick(symbol)
        if live_tick is not None:
            price = live_tick.ask if signal == "BUY" else live_tick.bid

        request = {
            "action": mt5.TRADE_ACTION_DEAL,
            "symbol": symbol,
            "volume": float(lot),  # Memastikan tipe data float murni
            "type": order_type,
            "price": float(price),
            "sl": float(sl) if sl is not None else 0.0,
            "tp": float(tp) if tp is not None else 0.0,
            "deviation": int(DEVIATION),
            "magic": int(MAGIC),
            "comment": "AI XAU Trader",
            "type_time": mt5.ORDER_TIME_GTC,
            "type_filling": filling,
        }

        logger.info(f"Mencoba eksekusi order dengan tipe pengisian (filling): {filling}")
        result = mt5.order_send(request)

        if result is None:
            logger.error(f"order_send mengembalikan None pada tipe pengisian {filling}. Error MT5: {mt5.last_error()}")
            continue

        # Memastikan status eksekusi benar-benar selesai (DONE) atau diterima pasar (PLACED)
        if result.retcode in (mt5.TRADE_RETCODE_DONE, mt5.TRADE_RETCODE_PLACED):
            logger.info(f"Order sukses dieksekusi via filling {filling}! Retcode: {result.retcode}")
            return {
                "success": True,
                "ticket": result.order,#TIKET
                "dry_run": False,
                "signal": signal,
                "price": price,
                "lot": lot,
                "sl": sl,
                "tp": tp,
                "retcode": result.retcode,
                "order": getattr(result, "order", None),
            }
        else:
            logger.warning(f"Tipe pengisian {filling} ditolak oleh broker. Retcode: {result.retcode} | Keterangan: {getattr(result, 'comment', 'No comment')}")

    logger.critical(f"Gagal mengeksekusi order {signal} untuk {symbol}. Seluruh filling mode ditolak broker.")
    return {"success": False, "reason": "Seluruh filling mode ditolak broker"}