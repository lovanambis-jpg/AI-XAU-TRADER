import logging
import time
from datetime import datetime
import pandas as pd
import MetaTrader5 as mt5

from config import SYMBOL, JOURNAL_FILE, TRADE_JOURNAL_PATH, LOOP_INTERVAL_SECONDS
from market_data import get_m15, get_h1
from indicators import calculate_indicators
from strategy import generate_signal
from risk import calculate_sl_tp, calculate_lot
from execution import send_order
from journal import log_row, get_loss_streak
from equity_guard import can_trade
from position_manager import has_open_position, recover_positions
import journal_sync  # <-- ADDED: Import modul journal_sync

# Inisialisasi Logger Resmi sesuai Standar SDS Proyek
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.FileHandler("logs/live_trader.log", encoding="utf-8"),
        logging.StreamHandler()
    ]
)
logger = logging.getLogger("main")


def log_journal(row: dict):
    """Mencatat hasil analisis/eksekusi ke file CSV via delegasi journal.log_row()."""
    log_row(JOURNAL_FILE, row)


def run_trading_cycle():
    """
    Satu siklus keputusan trading (Equity Guard -> Position Check -> Signal ->
    Risk -> Execution -> Journal).

    Isi fungsi ini IDENTIK dengan tubuh main() versi single-shot sebelum
    refactor daemon -- hanya dipindah/diekstrak ke fungsi terpisah, TIDAK ADA
    baris logika trading yang diubah, supaya bisa dipanggil berulang oleh
    daemon loop tanpa mengubah satu pun perilaku trading yang sudah ada.

    Fungsi ini SENGAJA tidak menangani exception sendiri (dibiarkan naik ke
    pemanggil). Isolasi kegagalan per-siklus adalah tanggung jawab daemon loop
    di main(), bukan fungsi ini, supaya satu siklus gagal tidak menghentikan
    seluruh daemon.
    """
    # ==========================================
    # EQUITY PROTECTION & CIRCUIT BREAKER
    # ==========================================
    loss_streak = get_loss_streak(TRADE_JOURNAL_PATH)

    if not can_trade(loss_streak):
        logger.warning("Trading diblokir oleh Equity Guard.")
        return

    # ==========================================
    # POSITION PROTECTION
    # ==========================================
    if has_open_position(SYMBOL):
        logger.info(f"Ada posisi terbuka untuk {SYMBOL}. Melewatkan pemindaian order baru.")
        return

    # ==========================================
    # AMBIL DATA MARKET
    # ==========================================
    m15 = get_m15()
    h1 = get_h1()

    if m15 is None or m15.empty or h1 is None or h1.empty:
        logger.error("Data market gagal diambil atau menghasilkan DataFrame kosong.")
        return

    # ==========================================
    # HITUNG INDIKATOR
    # ==========================================
    m15 = calculate_indicators(m15)
    h1 = calculate_indicators(h1)

    # ==========================================
    # GENERATE SIGNAL
    # ==========================================
    result = generate_signal(m15, h1)
    signal = result["signal"]
    confidence = result["confidence"]

    logger.info(f"Analisis Sinyal Selesai -> Sinyal: {signal} | Keyakinan: {confidence}%")

    # ==========================================
    # JIKA HOLD
    # ==========================================
    if signal == "HOLD":
        logger.info("Keputusan Strategi: HOLD. Tidak ada instruksi entri pasang posisi.")

        log_journal({
            "time": datetime.now().isoformat(timespec="seconds"),
            "signal": signal,
            "confidence": confidence,
            "entry": None,
            "sl": None,
            "tp": None,
            "lot": None,
            "executed": False,
        })
        return

    # ==========================================
    # HITUNG ENTRY & MENGAMBIL DATA ATR
    # ==========================================
    last = m15.iloc[-1]
    entry = last["close"]
    atr = last["ATR"]

    safe_entry = float(entry) if pd.notna(entry) else None

    # ==========================================
    # HITUNG SL & TP
    # ==========================================
    sl, tp = calculate_sl_tp(signal, entry, atr, symbol=SYMBOL)

    if sl is None or tp is None:
        logger.warning("SL/TP tidak valid akibat indikator ATR tidak tersedia. Eksekusi order dibatalakan.")

        log_journal({
            "time": datetime.now().isoformat(timespec="seconds"),
            "signal": signal,
            "confidence": confidence,
            "entry": round(safe_entry, 2) if safe_entry is not None else None,
            "sl": None,
            "tp": None,
            "lot": None,
            "executed": False,
        })
        return

    # ==========================================
    # HITUNG LOT
    # ==========================================
    lot = calculate_lot(SYMBOL, entry, sl)

    # ==========================================
    # EKSEKUSI ORDER PASAR
    # ==========================================
    exec_result = send_order(signal, lot, sl, tp, symbol=SYMBOL)
    ticket = exec_result.get("ticket")

    # ==========================================
    # RECORD JURNAL
    # ==========================================
    log_journal({
        "ticket": ticket,
        "time": datetime.now().isoformat(timespec="seconds"),
        "signal": signal,
        "confidence": confidence,
        "entry": round(safe_entry, 2) if safe_entry is not None else None,
        "sl": sl,
        "tp": tp,
        "lot": lot,
        "executed": exec_result.get("success", False),
    })


def main():
    # ==========================================
    # KONEK KE MT5
    # ==========================================
    if not mt5.initialize():
        logger.error("Gagal terhubung ke MT5 terminal.")
        return

    logger.info("Berhasil terhubung ke MT5")

    try:
        # ==========================================
        # CEK SYMBOL
        # ==========================================
        info = mt5.symbol_info(SYMBOL)
        if info is None:
            logger.error(f"Symbol {SYMBOL} tidak ditemukan di Market Watch.")
            return

        logger.info(f"SYMBOL AKTIF: {info.name} | Mode: {info.trade_mode} | Filling: {info.filling_mode}")

        # ==========================================
        # RECOVERY POSISI (sekali, saat startup)
        # ==========================================
        recover_positions(SYMBOL)

        # ==========================================
        # SINKRONISASI JOURNAL AWAL (sekali, saat startup)
        # ==========================================
        # Rekonsiliasi state MT5 dengan trade_journal.csv dilakukan di sini
        # agar posisi manual/recovery langsung tercatat meskipun Equity Guard aktif.
        journal_sync.sync_all(TRADE_JOURNAL_PATH, SYMBOL)

        # ==========================================
        # MAIN LOOP (DAEMON)
        # ==========================================
        logger.info(f"Memulai daemon loop. Interval: {LOOP_INTERVAL_SECONDS} detik.")

        while True:
            try:
                # Sync SEBELUM siklus trading: menangkap trade manual/perubahan
                # posisi yang terjadi di luar bot sejak siklus sebelumnya, SEBELUM
                # Equity Guard & Position Check mengevaluasi state.
                journal_sync.sync_all(TRADE_JOURNAL_PATH, SYMBOL)

                run_trading_cycle()

                # Sync SESUDAH siklus trading: memastikan order yang baru saja
                # dieksekusi (jika ada) langsung terekonsiliasi tanpa menunggu
                # iterasi loop berikutnya.
                journal_sync.sync_all(TRADE_JOURNAL_PATH, SYMBOL)

            except Exception as e:
                # Kegagalan pada satu siklus TIDAK BOLEH menghentikan daemon --
                # log dan lanjut ke iterasi berikutnya.
                logger.exception(f"Terjadi kegagalan pada satu siklus loop: {str(e)}")

            time.sleep(LOOP_INTERVAL_SECONDS)

    except KeyboardInterrupt:
        logger.info("Daemon dihentikan secara manual (KeyboardInterrupt).")

    except Exception as e:
        logger.exception(f"Terjadi kegagalan fatal di luar main loop: {str(e)}")

    finally:
        # ==========================================
        # SHUTDOWN TERMINAL MT5 BERSIH
        # ==========================================
        mt5.shutdown()
        logger.info("Koneksi terminal MetaTrader 5 berhasil diputus dengan bersih.")


if __name__ == "__main__":
    main()