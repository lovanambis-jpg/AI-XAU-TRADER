#journal_sync.py hanya memiliki satu tanggung jawab, yaitu menyelaraskan state MT5 ↔ journal.
# Ia tidak boleh mengambil keputusan trading, menghitung indikator, atau membuka/menutup order.
#ARSITEKTUR
        #main.py
        #   │
        #   ├── initialize_mt5()
        #   ├── recover_positions()
        #   ├── journal_sync.sync_all()          ← startup (WAJIB, bukan cuma sync_open_positions)
        #   │
        #   └── loop
        #       ├── signal
        #       ├── execution
        #       ├── journal_sync.sync_all()       ← setiap iterasi
        #       └── risk
        #
        # Catatan migrasi dari V3: dulu startup hanya memanggil sync_open_positions() dan loop
        # hanya memanggil sync_position_updates(). Itu punya celah: kalau bot mati saat sebuah
        # posisi tertutup di broker (SL/TP kena, atau ditutup manual), tidak ada pemanggilan
        # sync_closed_positions() sampai entah kapan -> trade "nyangkut" open di journal.
        # sync_all() aman dipanggil kapan saja (idempotent, ada mutex) sehingga dijadikan satu
        # pintu masuk tunggal. Fungsi granular (sync_open_positions/sync_position_updates/
        # sync_closed_positions) tetap dipertahankan apa adanya (nama & signature tidak berubah)
        # supaya main.py lama tidak patah, dan supaya masing-masing tetap mudah di-unit-test.

"""
journal_sync.py — Bridge Layer Sinkronisasi State MT5 & Journal.
Versi: 4.0 (Idempotent Reconciliation, Broker-Safe, Fault-Isolated)

Perubahan filosofi utama dibanding V3:
  1. Tidak lagi memakai mt5.history_select() — fungsi itu TIDAK ADA di package Python
     MetaTrader5 (itu API MQL5). Python API tidak butuh "select" manual; history_deals_get()
     langsung query ke terminal.
  2. Profit/commission/swap tidak lagi dihitung "incremental" (tambah dari state lama).
     Sekarang selalu dihitung ULANG dari total seluruh deal milik position_id tersebut.
     Ini membuat operasi benar-benar idempotent: dipanggil 1x atau 100x, hasilnya identik,
     tidak peduli apakah write sebelumnya sukses atau gagal di tengah jalan.
  3. Setiap item (per posisi, per baris journal) diisolasi dengan try/except sendiri,
     supaya satu posisi/baris yang datanya aneh tidak menggagalkan seluruh siklus sync.
  4. Semua pemanggilan API eksternal (MT5 & position_manager) lewat satu titik `_safe_call`
     yang membungkus exception + retry ringan, supaya mudah di-mock di unit test dan
     tidak pernah membocorkan exception mentah ke pemanggil.
"""

import logging
import math
import time
import threading
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime
import MetaTrader5 as mt5

import journal
import position_manager
from config import MAGIC_NUMBER

logger = logging.getLogger(__name__)

# Mutex Lock untuk mencegah Race Condition antara Execution & Sinkronisasi.
# blocking=False di sync_all() -> kalau siklus sebelumnya masih jalan, siklus baru di-skip
# (bukan menunggu), supaya thread pemanggil (biasanya main loop) tidak pernah tertahan lama.
sync_lock = threading.Lock()

# Toleransi floating-point untuk mendeteksi perubahan SL/TP/lot dari broker.
PRICE_TOLERANCE = 0.00001

# Retry ringan untuk panggilan yang transient-fail (mis. baru reconnect ke terminal).
_DEFAULT_RETRIES = 1
_RETRY_DELAY_SEC = 0.25

# Broker tertentu tidak selalu mengembalikan hasil dari history_deals_get(position=...),
# terutama kalau history belum "diminta" terminal sebelumnya. Fallback: query berdasarkan
# rentang waktu lalu filter manual by position_id.
_HISTORY_FALLBACK_WINDOW_DAYS = 30


# ============================================================================
# Helper dasar
# ============================================================================

def _safe_float(value: Any) -> float:
    try:
        if value is None or math.isnan(float(value)):
            return 0.0
        return float(value)
    except (ValueError, TypeError):
        return 0.0


def _safe_int(value: Any) -> int:
    """
    PERBAIKAN AUDIT (perluasan Temuan 4, konsisten dengan journal.py): pola lama
    `int(float(value))` berisiko presisi hilang untuk identifier 64-bit MT5
    (ticket/position_id/last_deal_id) yang bisa datang sebagai native int
    (pos.magic, d.ticket, pos.identifier) langsung dari MT5 API. Native int dan
    string integer murni sekarang tidak pernah menyentuh float(); float() hanya
    dipakai sebagai fallback terakhir untuk string non-integer (mis. "123.0" dari
    baris CSV lama). Kontrak fungsi tidak berubah: selalu mengembalikan int,
    default 0 bila benar-benar tidak bisa diparse.
    """
    if value is None:
        return 0
    if isinstance(value, bool):
        return int(value)
    try:
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            return int(value)
        s = str(value).strip()
        try:
            return int(s)
        except ValueError:
            return int(float(s))
    except (ValueError, TypeError):
        return 0


def _is_changed(old_val: float, new_val: float, tolerance: float = PRICE_TOLERANCE) -> bool:
    """Helper Debounce: Mengevaluasi perubahan melebihi floating precision broker."""
    return abs(old_val - new_val) > tolerance


def _is_true(value: Any) -> bool:
    """Parsing 'executed' yang lebih toleran daripada V3 (V3 gagal mendeteksi True bila
    value disimpan sebagai int 1, atau string lain seperti '1'/'yes')."""
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes")


def _build_deal_reason_map() -> Dict[int, str]:
    # getattr dengan default None: sebagian build MT5 di sebagian broker mungkin tidak
    # punya semua konstanta DEAL_REASON_* (mis. MOBILE/WEB di versi lama). Ini mencegah
    # AttributeError saat modul di-import di lingkungan broker yang berbeda.
    pairs = [
        ("DEAL_REASON_CLIENT", "Manual"),
        ("DEAL_REASON_EXPERT", "Expert"),
        ("DEAL_REASON_SL", "SL"),
        ("DEAL_REASON_TP", "TP"),
        ("DEAL_REASON_SO", "Stop Out"),
        ("DEAL_REASON_ROLLOVER", "Rollover"),
        ("DEAL_REASON_MOBILE", "Mobile"),
        ("DEAL_REASON_WEB", "Web"),
    ]
    mapping: Dict[int, str] = {}
    for const_name, label in pairs:
        val = getattr(mt5, const_name, None)
        if val is not None:
            mapping[val] = label
    return mapping


_DEAL_REASON_MAP = _build_deal_reason_map()


def _map_deal_reason(reason_int: int) -> str:
    return _DEAL_REASON_MAP.get(reason_int, f"Unknown ({reason_int})")


# ============================================================================
# Lapisan akses eksternal (MT5 & position_manager) — satu titik aman + mudah di-mock
# ============================================================================

def _safe_call(fn, *args, retries: int = 0, retry_delay: float = _RETRY_DELAY_SEC,
                context: str = "", **kwargs) -> Any:
    """
    Pembungkus universal untuk memanggil fungsi eksternal (MT5 API atau modul lain)
    tanpa membiarkan exception apa pun merambat ke pemanggil (syarat #8: tidak boleh ada
    exception MT5 yang menghentikan bot). Titik ini juga jadi satu-satunya tempat yang
    perlu di-patch/mock di unit test.
    """
    attempts = max(1, retries + 1)
    last_err: Optional[Exception] = None
    for attempt in range(attempts):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # noqa: BLE001 - sengaja menangkap semua, ini boundary I/O eksternal
            last_err = e
            if attempt < attempts - 1:
                time.sleep(retry_delay)
    if last_err is not None:
        label = context or getattr(fn, "__name__", str(fn))
        try:
            mt5_err = mt5.last_error()
        except Exception:
            mt5_err = "n/a"
        logger.warning("[SYNC] Panggilan '%s' gagal: %s | mt5.last_error()=%s", label, last_err, mt5_err)
    return None


def _get_mt5_positions_dict(symbol: str) -> Optional[Dict[int, Any]]:
    """
    None -> MT5 gagal mengembalikan data posisi (get_open_positions_or_none()
    mengembalikan None). TIDAK valid dipakai untuk keputusan sinkronisasi apa
    pun; sync_all() WAJIB skip siklus saat menerima ini.
    {}   -> MT5 sukses, memang tidak ada posisi terbuka untuk symbol ini.

    PERBAIKAN AUDIT (Magic Number): hasil sudah difilter hanya untuk posisi
    milik EA ini (magic == MAGIC_NUMBER dari config.py). Posisi manual atau
    milik EA lain pada symbol yang sama TIDAK akan muncul di sini.
    """
    positions = _safe_call(
        position_manager.get_open_positions_or_none, symbol,
        magic_number=MAGIC_NUMBER, context="get_open_positions_or_none"
    )
    if positions is None:
        return None
    return {pos.ticket: pos for pos in positions}


def _history_deals_for_position(position_id: int) -> Tuple[Any, ...]:
    """Ambil seluruh deal milik sebuah position_id, dengan fallback broker-compat."""
    deals = _safe_call(
        mt5.history_deals_get, position=position_id,
        retries=_DEFAULT_RETRIES, context=f"history_deals_get(position={position_id})",
    )
    if not deals:
        # Fallback: sebagian broker tidak konsisten menjawab query by-position kalau
        # history range belum pernah di-touch. Coba query by rentang waktu, lalu filter manual.
        now_ts = int(time.time())
        window_start = now_ts - _HISTORY_FALLBACK_WINDOW_DAYS * 86400
        ranged = _safe_call(
            mt5.history_deals_get, window_start, now_ts + 86400,
            retries=_DEFAULT_RETRIES, context="history_deals_get(range fallback)",
        )
        if ranged:
            deals = tuple(d for d in ranged if getattr(d, "position_id", None) == position_id)
    return deals or ()


def _account_snapshot() -> Optional[Dict[str, float]]:
    acc = _safe_call(mt5.account_info, context="account_info")
    if not acc:
        return None
    return {"balance": _safe_float(acc.balance), "equity": _safe_float(acc.equity)}


def _aggregate_position_deals(position_id: int) -> Tuple[Dict[str, float], int, Optional[Any]]:
    """
    Menghitung ULANG total realized profit/commission/swap dari SELURUH riwayat deal
    milik position_id — bukan menambah incremental dari nilai lama.

    Ini kunci dari perbaikan idempotency (masalah #4): berapa kali pun fungsi ini dipanggil
    untuk position_id yang sama, hasilnya selalu identik. Tidak ada skenario "history dibaca
    ulang -> profit ke-hitung dua kali", karena tidak pernah ada penjumlahan ke nilai lama.
    """
    deals = _history_deals_for_position(position_id)
    if not deals:
        return {"profit": 0.0, "commission": 0.0, "swap": 0.0}, 0, None

    realized_profit = sum(
        _safe_float(d.profit) for d in deals if d.entry in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_OUT_BY)
    )
    total_commission = sum(_safe_float(d.commission) for d in deals)
    total_swap = sum(_safe_float(d.swap) for d in deals)
    max_deal_id = max((d.ticket for d in deals), default=0)
    out_deal = next(
        (d for d in reversed(deals) if d.entry in (mt5.DEAL_ENTRY_OUT, mt5.DEAL_ENTRY_OUT_BY)), None
    )
    return {"profit": realized_profit, "commission": total_commission, "swap": total_swap}, max_deal_id, out_deal


# ============================================================================
# Baca state journal
# ============================================================================

def _get_journal_open_trades(journal_path: str) -> Dict[int, Dict[str, Any]]:
    history = journal.load_trade_history(journal_path)
    open_trades: Dict[int, Dict[str, Any]] = {}
    for row in history:
        try:
            executed = _is_true(row.get("executed"))
            close_time = row.get("close_time")
            ticket = _safe_int(row.get("ticket"))
            if executed and not str(close_time or "").strip() and ticket > 0:
                open_trades[ticket] = row
        except Exception:
            # Satu baris journal yang korup/aneh tidak boleh menggagalkan pembacaan baris lain.
            logger.exception("[SYNC] Baris journal tidak bisa diparse, dilewati: %s", row)
    return open_trades


# ============================================================================
# Tiga fase rekonsiliasi (signature dipertahankan identik dengan V3)
# ============================================================================

def sync_open_positions(
    mt5_positions: Dict[int, Any], journal_open_trades: Dict[int, Dict[str, Any]], batch_inserts: List[Dict[str, Any]]
) -> None:
    """Posisi ada di MT5 tapi belum tercatat di journal -> trade manual atau hasil recovery."""
    for ticket, pos in mt5_positions.items():
        if ticket in journal_open_trades:
            continue
        try:
            signal_str = "BUY" if pos.type == mt5.POSITION_TYPE_BUY else "SELL"
            magic = _safe_int(pos.magic)
            trade_source = "MANUAL" if magic == 0 else "RECOVERED"

            new_row = {
                "ticket": ticket,
                "position_id": getattr(pos, "identifier", ticket),  # broker compatibility
                "symbol": pos.symbol,
                "magic": magic,
                "source": trade_source,
                "comment": f"Recovery: {trade_source} Trade",
                "time": datetime.fromtimestamp(pos.time).isoformat(timespec="seconds"),
                "signal": signal_str,
                "confidence": 0.0,
                "entry": _safe_float(pos.price_open),
                "sl": _safe_float(pos.sl),
                "tp": _safe_float(pos.tp),
                "lot": _safe_float(pos.volume),
                "profit": 0.0,
                "last_deal_id": 0,
                "executed": True,
                "close_time": None,
            }
            batch_inserts.append(new_row)
            logger.info("[SYNC] Mendeteksi trade %s: tiket %s", trade_source, ticket)
        except Exception:
            logger.exception("[SYNC] Gagal memproses posisi baru (tiket %s)", ticket)


def sync_position_updates(
    mt5_positions: Dict[int, Any], journal_open_trades: Dict[int, Dict[str, Any]], batch_updates: Dict[int, Dict[str, Any]]
) -> None:
    """Posisi ada di kedua sisi -> cek perubahan SL/TP dan partial close."""
    for ticket, pos in mt5_positions.items():
        j_trade = journal_open_trades.get(ticket)
        if j_trade is None:
            continue
        try:
            updates: Dict[str, Any] = {}

            j_sl, j_tp, j_lot = _safe_float(j_trade.get("sl")), _safe_float(j_trade.get("tp")), _safe_float(j_trade.get("lot"))
            p_sl, p_tp, p_lot = _safe_float(pos.sl), _safe_float(pos.tp), _safe_float(pos.volume)

            if _is_changed(j_sl, p_sl):
                updates["sl"] = p_sl
            if _is_changed(j_tp, p_tp):
                updates["tp"] = p_tp

            # Partial Close: lot mengecil -> ada deal OUT baru yang perlu direkonsiliasi.
            if _is_changed(j_lot, p_lot) and p_lot < j_lot:
                updates["lot"] = p_lot

                position_id = _safe_int(j_trade.get("position_id") or getattr(pos, "identifier", ticket))
                last_deal_id = _safe_int(j_trade.get("last_deal_id", 0))

                aggregated, max_deal_id, _out_deal = _aggregate_position_deals(position_id)

                if max_deal_id > last_deal_id:
                    updates["profit"] = aggregated["profit"]
                    updates["commission"] = aggregated["commission"]
                    updates["swap"] = aggregated["swap"]
                    updates["last_deal_id"] = max_deal_id
                    logger.info("[SYNC] Partial close tiket %s. Profit realized terkini: %.2f", ticket, aggregated["profit"])

            if updates:
                batch_updates[ticket] = updates
        except Exception:
            logger.exception("[SYNC] Gagal memproses update posisi (tiket %s)", ticket)


def sync_closed_positions(
    mt5_positions: Dict[int, Any], journal_open_trades: Dict[int, Dict[str, Any]], batch_updates: Dict[int, Dict[str, Any]]
) -> None:
    """Tercatat open di journal tapi sudah tidak ada di MT5 -> full close, finalisasi."""
    for ticket, j_trade in journal_open_trades.items():
        if ticket in mt5_positions:
            continue
        try:
            position_id = _safe_int(j_trade.get("position_id") or ticket)
            last_deal_id = _safe_int(j_trade.get("last_deal_id", 0))

            aggregated, max_deal_id, out_deal = _aggregate_position_deals(position_id)

            final_update: Dict[str, Any] = {
                "profit": aggregated["profit"],
                "commission": aggregated["commission"],
                "swap": aggregated["swap"],
                "last_deal_id": max(max_deal_id, last_deal_id),
            }

            if out_deal is not None:
                final_update["close_time"] = datetime.fromtimestamp(out_deal.time).isoformat(timespec="seconds")
                final_update["exit"] = _safe_float(out_deal.price)
                final_update["exit_reason"] = _map_deal_reason(getattr(out_deal, "reason", -1))
            else:
                # Posisi sudah hilang dari MT5 tapi deal OUT belum kelihatan di history
                # (broker lambat mengindeks / delay). Tetap finalisasi memakai timestamp
                # deteksi supaya trade tidak nyangkut "open" selamanya, tapi diberi flag
                # eksplisit supaya jelas kalau catatan ini kandidat rekonsiliasi ulang manual.
                final_update["close_time"] = datetime.now().isoformat(timespec="seconds")
                final_update["exit_reason"] = "Unknown (pending history)"
                logger.warning(
                    "[SYNC] Tiket %s hilang dari posisi terbuka MT5 tapi deal OUT belum ditemukan di history.",
                    ticket,
                )

            snapshot = _account_snapshot()
            if snapshot:
                final_update.update(snapshot)

            batch_updates[ticket] = final_update
            logger.info("[SYNC] Trade tertutup: %s. Profit final: %.2f", ticket, aggregated["profit"])
        except Exception:
            logger.exception("[SYNC] Gagal memproses closed position (tiket %s)", ticket)


# ============================================================================
# Orkestrator
# ============================================================================

def _flush_updates(journal_path: str, batch_updates: Dict[int, Dict[str, Any]]) -> None:
    if hasattr(journal, "update_many"):
        try:
            journal.update_many(journal_path, batch_updates)
            return
        except Exception:
            logger.exception("[SYNC] update_many gagal, fallback ke update_trade satu per satu")
    for ticket, updates in batch_updates.items():
        try:
            journal.update_trade(journal_path, ticket, updates)
        except Exception:
            logger.exception("[SYNC] Gagal update_trade untuk tiket %s", ticket)


def sync_all(journal_path: str, symbol: str) -> None:
    """Orkestrator utama, dilindungi mutex non-blocking. Aman dipanggil berulang kali
    (idempotent) — cocok dipakai baik saat startup maupun tiap iterasi loop."""
    if not sync_lock.acquire(blocking=False):
        logger.debug("[SYNC] Siklus sebelumnya masih berjalan. Skip.")
        return

    try:
        mt5_positions = _get_mt5_positions_dict(symbol)

        if mt5_positions is None:
            logger.warning(
                "[SYNC] MT5 gagal mengembalikan data posisi untuk %s. "
                "Siklus sinkronisasi dilewati untuk mencegah false-close. Journal TIDAK diubah.",
                symbol,
            )
            return

        journal_open_trades = _get_journal_open_trades(journal_path)

        batch_inserts: List[Dict[str, Any]] = []
        batch_updates: Dict[int, Dict[str, Any]] = {}

        sync_open_positions(mt5_positions, journal_open_trades, batch_inserts)
        sync_position_updates(mt5_positions, journal_open_trades, batch_updates)
        sync_closed_positions(mt5_positions, journal_open_trades, batch_updates)

        for new_row in batch_inserts:
            try:
                journal.log_row(journal_path, new_row)
            except Exception:
                logger.exception("[SYNC] Gagal menulis entry baru untuk tiket %s", new_row.get("ticket"))

        if batch_updates:
            _flush_updates(journal_path, batch_updates)

    except Exception:
        logger.exception("[SYNC] Fatal error pada siklus sync")
    finally:
        sync_lock.release()