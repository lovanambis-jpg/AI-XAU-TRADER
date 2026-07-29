"""
trade_manager.py — Trade Manager Engine (Phase 2) untuk AI XAU Trader.

Modul ini bertanggung jawab murni untuk fungsi analitik dan observasi (read-only)
terhadap posisi trading yang sedang berjalan. Modul ini tidak mengeksekusi, memodifikasi,
atau menutup order. Seluruh fungsi dirancang fail-safe, stateless, dan kompatibel 
dengan Python 3.14.6.
"""

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

import MetaTrader5 as mt5

import config
from position_manager import get_open_positions

# Inisialisasi Logger Resmi
logger = logging.getLogger(__name__)

# ==========================================
# PHASE 1: OBSERVASI & KALKULASI DASAR
# ==========================================

def get_active_trade(symbol: str) -> Optional[Dict[str, Any]]:
    """
    Mengambil posisi aktif pertama yang ditemukan untuk simbol tertentu.
    Fail-safe: Mengembalikan None jika tidak ada posisi atau koneksi terputus.
    """
    try:
        positions = get_open_positions(symbol)
        if not positions:
            return None
            
        pos = positions[0]  # Mengambil posisi pertama
        
        return {
            "ticket": pos.ticket,
            "symbol": pos.symbol,
            "type": pos.type,  # 0 untuk BUY, 1 untuk SELL
            "volume": float(pos.volume),
            "price_open": float(pos.price_open),
            "sl": float(pos.sl) if pos.sl else 0.0,
            "tp": float(pos.tp) if pos.tp else 0.0,
            "profit": float(pos.profit),
            "swap": float(pos.swap),
            "commission": float(pos.commission),
            "time": pos.time,
            "magic": pos.magic,
            "comment": pos.comment
        }
    except Exception as e:
        logger.error(f"[Trade Manager] Gagal mengambil trade aktif untuk {symbol}: {str(e)}")
        return None

def get_trade_by_ticket(ticket: int) -> Optional[Dict[str, Any]]:
    """Mengembalikan data trade terstruktur berdasarkan nomor tiket."""
    try:
        positions = mt5.positions_get(ticket=ticket)
        if positions is None or len(positions) == 0:
            return None
            
        pos = positions[0]
        return {
            "ticket": pos.ticket,
            "symbol": pos.symbol,
            "type": pos.type,
            "volume": float(pos.volume),
            "price_open": float(pos.price_open),
            "sl": float(pos.sl) if pos.sl else 0.0,
            "tp": float(pos.tp) if pos.tp else 0.0,
            "profit": float(pos.profit),
            "swap": float(pos.swap),
            "commission": float(pos.commission),
            "time": pos.time,
            "magic": pos.magic,
            "comment": pos.comment
        }
    except Exception as e:
        logger.error(f"[Trade Manager] Gagal memuat trade dengan tiket {ticket}: {str(e)}")
        return None

def get_trade_age(ticket: int) -> Tuple[Optional[timedelta], int]:
    """
    Menghitung umur trade sejak dibuka.
    Return: (timedelta, umur_dalam_menit)
    """
    try:
        trade = get_trade_by_ticket(ticket)
        if not trade:
            return None, 0
            
        open_time = datetime.fromtimestamp(trade["time"])
        age_td = datetime.now() - open_time
        age_minutes = int(age_td.total_seconds() // 60)
        
        return age_td, age_minutes
    except Exception as e:
        logger.error(f"[Trade Manager] Error menghitung umur trade {ticket}: {str(e)}")
        return None, 0

def get_floating_profit(ticket: int) -> float:
    """Mengembalikan nilai floating profit bersih (termasuk swap & komisi)."""
    try:
        trade = get_trade_by_ticket(ticket)
        if not trade:
            return 0.0
        # Total profit = pure profit + commission + swap
        return round(trade["profit"] + trade["commission"] + trade["swap"], 2)
    except Exception as e:
        logger.error(f"[Trade Manager] Error menghitung floating profit {ticket}: {str(e)}")
        return 0.0

def get_current_rr(ticket: int) -> Optional[float]:
    """
    Menghitung Risk:Reward (RR) berjalan berdasarkan harga saat ini.
    Menggunakan formula matematis absolut agar sesuai spesifikasi (tanpa class/OOP).
    """
    try:
        trade = get_trade_by_ticket(ticket)
        if not trade:
            return None
            
        entry = trade["price_open"]
        sl = trade["sl"]
        symbol = trade["symbol"]
        
        if sl == 0.0 or sl is None:
            return None
            
        tick = mt5.symbol_info_tick(symbol)
        if tick is None:
            return None
            
        # 0 = BUY, 1 = SELL (Berdasarkan enum MT5)
        if trade["type"] == 0:  # BUY
            current_price = tick.bid # Harga tutup posisi BUY
            divisor = entry - sl
            if divisor == 0:
                return None
            rr = (current_price - entry) / divisor
            
        elif trade["type"] == 1:  # SELL
            current_price = tick.ask # Harga tutup posisi SELL
            divisor = sl - entry
            if divisor == 0:
                return None
            rr = (entry - current_price) / divisor
            
        else:
            return None
            
        return round(rr, 2)
        
    except ZeroDivisionError:
        logger.warning(f"[Trade Manager] Division by zero saat kalkulasi RR untuk tiket {ticket}")
        return None
    except Exception as e:
        logger.error(f"[Trade Manager] Error kalkulasi RR tiket {ticket}: {str(e)}")
        return None

def summarize_trade(ticket: int) -> Dict[str, Any]:
    """Menghasilkan ringkasan komprehensif metrik posisi saat ini."""
    default_summary = {
        "ticket": ticket,
        "profit": 0.0,
        "floating": 0.0,
        "volume": 0.0,
        "age_minutes": 0,
        "rr": 0.0,
        "direction": "UNKNOWN",
        "status": "NOT_FOUND"
    }
    
    try:
        trade = get_trade_by_ticket(ticket)
        if not trade:
            return default_summary
            
        _, age_minutes = get_trade_age(ticket)
        rr = get_current_rr(ticket)
        floating = get_floating_profit(ticket)
        
        direction = "BUY" if trade["type"] == 0 else ("SELL" if trade["type"] == 1 else "UNKNOWN")
        
        return {
            "ticket": trade["ticket"],
            "profit": round(trade["profit"], 2),
            "floating": floating,
            "volume": trade["volume"],
            "age_minutes": age_minutes,
            "rr": rr if rr is not None else 0.0,
            "direction": direction,
            "status": "ALIVE"
        }
    except Exception as e:
        logger.error(f"[Trade Manager] Gagal summarize trade {ticket}: {str(e)}")
        return default_summary

def is_trade_alive(ticket: int) -> bool:
    """Mengecek apakah tiket tertentu masih aktif di market."""
    try:
        positions = mt5.positions_get(ticket=ticket)
        return positions is not None and len(positions) > 0
    except Exception:
        return False

# ==========================================
# PHASE 2: EVALUASI KELAYAKAN
# ==========================================

def evaluate_trade(ticket: int) -> Dict[str, Any]:
    """
    Mengevaluasi kelayakan posisi untuk tindakan manajemen risiko tingkat lanjut.
    Mengembalikan dict read-only berisi rekomendasi (tanpa melakukan action).
    """
    default_eval = {
        "can_move_be": False, 
        "can_trailing": False, 
        "can_partial": False, 
        "rr": 0.0, 
        "profit": 0.0, 
        "age": 0, 
        "reason": "Trade Not Found or API Error"
    }
    
    try:
        summary = summarize_trade(ticket)
        if summary["status"] == "NOT_FOUND":
            return default_eval
            
        rr = summary["rr"]
        profit = summary["floating"]
        age = summary["age_minutes"]
        
        can_move_be = False
        can_trailing = False
        can_partial = False
        reason = "Monitoring"
        
        # Logika Evaluasi Statis (Bisa disesuaikan dengan threshold spesifik proyek)
        if rr >= 1.0:
            can_move_be = True
            reason = "RR >= 1.0, Break Even direkomendasikan"
            
        if rr >= 1.5:
            can_trailing = True
            can_partial = True
            reason = "RR >= 1.5, Trailing & Partial Close diaktifkan"
            
        if rr < 0 and age > 240: # Umur lebih dari 4 jam dan minus
            reason = "Trade menua dalam kondisi loss, perhatikan price action"
            
        return {
            "can_move_be": can_move_be,
            "can_trailing": can_trailing,
            "can_partial": can_partial,
            "rr": rr,
            "profit": profit,
            "age": age,
            "reason": reason
        }
    except Exception as e:
        logger.error(f"[Trade Manager] Evaluasi gagal tiket {ticket}: {str(e)}")
        return default_eval

def should_manage_trade(ticket: int) -> bool:
    """Mengembalikan True jika trade sudah memenuhi syarat untuk dikelola."""
    try:
        eval_data = evaluate_trade(ticket)
        # Layak dikelola jika minimal salah satu flag evaluasi bernilai True
        return eval_data["can_move_be"] or eval_data["can_trailing"] or eval_data["can_partial"]
    except Exception:
        return False

def trade_health(ticket: int) -> float:
    """
    Mengukur kesehatan posisi dari skala 0 - 100.
    100 = Profit tinggi, RR luar biasa, eksekusi aman.
    0 = Hampir menyentuh Stop Loss atau anomali posisi.
    """
    try:
        summary = summarize_trade(ticket)
        if summary["status"] == "NOT_FOUND":
            return 0.0
            
        rr = summary["rr"]
        profit = summary["floating"]
        
        score = 50.0  # Base score
        
        # Modifikasi skor berdasarkan RR
        if rr >= 2.0: score += 40.0
        elif rr >= 1.0: score += 20.0
        elif rr >= 0.0: score += 5.0
        elif rr < -0.8: score -= 40.0 # Mendekati SL
        elif rr < -0.5: score -= 20.0
        
        # Modifikasi skor berdasarkan profit nominal (Filter kecil)
        if profit > 0: score += 10.0
        else: score -= 10.0
        
        # Cap range to 0 - 100
        return float(max(0.0, min(100.0, round(score, 2))))
        
    except Exception as e:
        logger.error(f"[Trade Manager] Error menghitung health tiket {ticket}: {str(e)}")
        return 0.0