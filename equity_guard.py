"""
equity_guard.py — Modul Pelindung Ekuitas untuk AI XAU Trader.

Modul ini bertanggung jawab HANYA untuk memeriksa metrik kesehatan akun di MetaTrader 5
(Drawdown, Margin Level, Daily Loss, dan Consecutive Loss).
Berjalan secara fungsional (tanpa class) dan tidak memiliki otorisasi untuk
mengirim atau memodifikasi order. Bertindak sebagai "Circuit Breaker" sebelum
strategy diizinkan untuk membuka posisi baru.
"""

import logging
from datetime import datetime, time
from typing import Any, Dict, Tuple
import MetaTrader5 as mt5

# Mengambil konfigurasi limit dari single source of truth (config.py)
from config import (
    MAX_DRAWDOWN_PCT,
    MAX_DAILY_LOSS_PCT,
    MAX_CONSECUTIVE_LOSS,
    MIN_MARGIN_LEVEL
)

logger = logging.getLogger(__name__)


def check_drawdown() -> Tuple[bool, str]:
    """
    Memeriksa apakah floating drawdown saat ini melebihi batas maksimal.
    
    Returns:
        Tuple[bool, str]: (Status Lolos Cek, Pesan Keterangan)
                          True jika aman, False jika drawdown melanggar batas.
    """
    try:
        account = mt5.account_info()
        if account is None:
            logger.warning("Cek Drawdown gagal: account_info() mengembalikan None.")
            return False, "SYSTEM_ERROR: Gagal membaca data akun MT5."

        if account.balance <= 0:
            return False, "ERROR: Balance akun adalah 0 atau negatif."

        # Kalkulasi Drawdown = ((Balance - Equity) / Balance) * 100
        # Jika Equity > Balance, nilai dd akan negatif (Floating Profit), yang berarti aman.
        dd_pct = ((account.balance - account.equity) / account.balance) * 100.0

        if dd_pct > MAX_DRAWDOWN_PCT:
            return False, f"BLOCKED: Drawdown aktif ({dd_pct:.2f}%) melebihi batas ({MAX_DRAWDOWN_PCT}%)."

        return True, f"Aman: Drawdown ({dd_pct:.2f}%)."
    except Exception as e:
        logger.error(f"Exception pada check_drawdown: {str(e)}")
        return False, "CRASH_SAFE: Terjadi error sistem saat kalkulasi drawdown."


def check_daily_loss() -> Tuple[bool, str]:
    """
    Memeriksa apakah akumulasi kerugian hari ini (closed loss + floating loss)
    melebihi batas maksimal harian (MAX_DAILY_LOSS_PCT).
    
    Returns:
        Tuple[bool, str]: (Status Lolos Cek, Pesan Keterangan)
    """
    try:
        account = mt5.account_info()
        if account is None:
            return False, "SYSTEM_ERROR: Gagal membaca data akun MT5."

        # Menentukan rentang waktu hari ini (mulai pukul 00:00:00 hingga sekarang)
        now = datetime.now()
        start_of_day = datetime.combine(now.date(), time.min)

        deals = mt5.history_deals_get(start_of_day, now)
        today_closed_profit = 0.0

        if deals is not None and len(deals) > 0:
            # Mengakumulasi profit bersih dari deal historis (termasuk komisi & swap)
            today_closed_profit = sum(d.profit + d.commission + d.swap for d in deals)
        elif deals is None:
            # Jika fail fetch history, kita log sebagai warning tapi tidak langsung block,
            # bergantung pada floating loss saja agar bot tidak mati total saat API lag.
            logger.warning("history_deals_get() gagal, kalkulasi harian hanya berdasar floating loss.")

        # Saldo awal hari = Balance saat ini dikurangi Profit yang sudah ditutup hari ini
        start_balance = account.balance - today_closed_profit
        
        if start_balance <= 0:
            return False, "ERROR: Saldo awal hari terhitung tidak valid (<= 0)."

        # Net Profit Harian = Equity saat ini - Saldo awal hari
        daily_net_profit = account.equity - start_balance

        # Jika rugi (net_profit negatif), hitung persentasenya
        if daily_net_profit < 0:
            daily_loss_pct = (abs(daily_net_profit) / start_balance) * 100.0
            if daily_loss_pct > MAX_DAILY_LOSS_PCT:
                return False, f"BLOCKED: Daily Loss ({daily_loss_pct:.2f}%) melebihi batas ({MAX_DAILY_LOSS_PCT}%)."
            return True, f"Aman: Daily Loss ({daily_loss_pct:.2f}%)."
            
        return True, f"Aman: Daily Net Profit (+{daily_net_profit:.2f})."

    except Exception as e:
        logger.error(f"Exception pada check_daily_loss: {str(e)}")
        return False, "CRASH_SAFE: Terjadi error sistem saat kalkulasi daily loss."


def check_consecutive_loss(loss_streak: int) -> Tuple[bool, str]:
    """
    Memeriksa apakah jumlah kerugian beruntun telah mencapai batas maksimal.
    (Nilai loss_streak dikirim dari luar, misalnya dari hasil parsing jurnal).
    
    Args:
        loss_streak (int): Jumlah posisi loss berturut-turut saat ini.
        
    Returns:
        Tuple[bool, str]: (Status Lolos Cek, Pesan Keterangan)
    """
    try:
        if loss_streak >= MAX_CONSECUTIVE_LOSS:
            return False, f"BLOCKED: Loss Streak ({loss_streak}) mencapai batas maksimal ({MAX_CONSECUTIVE_LOSS})."
        
        return True, f"Aman: Loss Streak ({loss_streak})."
    except Exception as e:
        logger.error(f"Exception pada check_consecutive_loss: {str(e)}")
        return False, "CRASH_SAFE: Terjadi error saat cek consecutive loss."


def check_margin_level() -> Tuple[bool, str]:
    """
    Memeriksa tingkat kesehatan margin (Margin Level) agar terhindar dari Margin Call.
    
    Returns:
        Tuple[bool, str]: (Status Lolos Cek, Pesan Keterangan)
    """
    try:
        account = mt5.account_info()
        if account is None:
            return False, "SYSTEM_ERROR: Gagal membaca data akun MT5."

        # Margin level 0.0 biasanya berarti tidak ada posisi yang sedang terbuka (bebas margin).
        if account.margin_level > 0.0 and account.margin_level < MIN_MARGIN_LEVEL:
            return False, f"BLOCKED: Margin Level Kritis ({account.margin_level:.2f}%) di bawah batas ({MIN_MARGIN_LEVEL}%)."
            
        return True, f"Aman: Margin Level ({account.margin_level:.2f}%)."
    except Exception as e:
        logger.error(f"Exception pada check_margin_level: {str(e)}")
        return False, "CRASH_SAFE: Terjadi error saat cek margin level."


def get_guard_status(loss_streak: int = 0) -> Dict[str, Any]:
    """
    Menjalankan seluruh pilar pengamanan (Drawdown, Daily Loss, Streak, Margin).
    Merekapitulasi hasil uji kelayakan menjadi satu dictionary transparan.
    
    Args:
        loss_streak (int): Data streak kekalahan terakhir untuk evaluasi.
        
    Returns:
        Dict[str, Any]: Ringkasan hasil cek pelindung ekuitas.
    """
    status = {
        "can_trade": True,
        "details": {},
        "block_reason": None
    }

    # Menjalankan seluruh fungsi pilar
    checks = {
        "drawdown": check_drawdown(),
        "daily_loss": check_daily_loss(),
        "consecutive_loss": check_consecutive_loss(loss_streak),
        "margin_level": check_margin_level()
    }

    for key, (passed, message) in checks.items():
        status["details"][key] = message
        # Jika salah satu pilar gagal/False, maka can_trade langsung berubah False
        if not passed:
            status["can_trade"] = False
            # Mencatat alasan utama pemblokiran (prioritas yang dicek pertama kali gagal)
            if status["block_reason"] is None:
                status["block_reason"] = message

    # Melakukan log peringatan jika status berubah menjadi terblokir
    if not status["can_trade"]:
        logger.warning(f"[EQUITY GUARD] Trading diblokir. Alasan: {status['block_reason']}")
    else:
        logger.info("[EQUITY GUARD] Seluruh pilar pengaman berstatus AMAN.")

    return status


def can_trade(loss_streak: int = 0) -> bool:
    """
    Fungsi wrapper Boolean sederhana (Single Source of Truth) untuk diakses langsung oleh main.py.
    
    Args:
        loss_streak (int): Data streak kekalahan terakhir.
        
    Returns:
        bool: True jika diizinkan membuka posisi, False jika diblokir oleh pelindung.
    """
    try:
        status = get_guard_status(loss_streak)
        return status.get("can_trade", False)
    except Exception as e:
        logger.critical(f"Kegagalan fatal pada fungsi can_trade: {str(e)}")
        # Fail-Secure: Jika terjadi crash tak terduga, blokir seluruh operasi trading
        return False