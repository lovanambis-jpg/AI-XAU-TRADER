"""
position_manager.py — Modul manajer posisi untuk AI XAU Trader.

Modul ini bertanggung jawab HANYA untuk membaca, memonitor, dan merekapitulasi
status posisi yang sedang terbuka di terminal MetaTrader5. Sesuai arsitektur,
modul ini bersifat murni fungsional (read-only), tidak menghitung indikator, 
tidak mengambil keputusan trading, dan tidak mengirim order.

Disiapkan sebagai fondasi untuk pengembangan manajemen posisi tingkat lanjut
di masa depan (Trailing Stop, Partial Close, Breakeven).
"""

import logging
from typing import Any, Dict, List, Optional
import MetaTrader5 as mt5

# Inisialisasi logger tingkat modul
logger = logging.getLogger(__name__)


def get_open_positions(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> List[Any]:
    """
    Mengambil daftar seluruh posisi yang sedang terbuka di terminal MT5.
    
    Args:
        symbol (Optional[str]): Simbol spesifik (mis. 'XAUUSD'). Jika None, ambil semua.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Jika diisi, hanya posisi dengan
            p.magic == magic_number yang dikembalikan (filter posisi milik EA ini).
            Default None -> tidak ada filtering, behaviour lama dipertahankan persis.
        
    Returns:
        List[Any]: Daftar objek posisi MT5 (namedtuple). List kosong jika tidak ada/gagal.
    """
    try:
        if symbol:
            positions = mt5.positions_get(symbol=symbol)
        else:
            positions = mt5.positions_get()

        # MT5 mengembalikan None jika ada error jaringan ATAU jika tidak ada posisi sama sekali.
        if positions is None:
            error_code = mt5.last_error()
            # Error (1, 'Success') berarti sukses tereksekusi tapi memang posisi kosong.
            if error_code[0] != 1 and error_code[0] != 0:
                logger.error(f"Gagal mengambil data posisi dari MT5. Error: {error_code}")
            return []

        positions = list(positions)
        # PERBAIKAN AUDIT: Filter magic number, hanya aktif jika eksplisit diminta.
        if magic_number is not None:
            positions = [p for p in positions if p.magic == magic_number]
        return positions
    except Exception as e:
        logger.error(f"Exception tidak terduga pada get_open_positions: {str(e)}")
        return []


def get_open_positions_or_none(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> Optional[List[Any]]:
    """
    Varian aman dari get_open_positions() dengan kontrak data tegas.
    HANYA dipakai oleh journal_sync.py untuk keputusan sinkronisasi.
    Pemanggil lain sebaiknya tetap memakai get_open_positions() kecuali
    mereka juga butuh membedakan "kosong" vs "gagal" secara eksplisit.

    Args:
        symbol (Optional[str]): Simbol spesifik (mis. 'XAUUSD'). Jika None, ambil semua.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Jika diisi, hanya posisi dengan
            p.magic == magic_number yang dikembalikan. Default None -> tidak ada
            filtering, behaviour lama dipertahankan persis.

    Returns:
        List[Any] : posisi ditemukan (mt5.positions_get() mengembalikan tuple berisi data).
        []        : mt5.positions_get() mengembalikan tuple KOSONG (bukan None) --
                     MT5 secara eksplisit mengonfirmasi tidak ada posisi terbuka.
        None      : mt5.positions_get() mengembalikan None, ATAU terjadi exception
                     saat memanggilnya. Kedua kasus SENGAJA diperlakukan sama (gagal).
                     Data TIDAK valid, JANGAN dipakai untuk keputusan sinkronisasi
                     apa pun -- pemanggil wajib skip siklus saat menerima None.

                     Fungsi ini SENGAJA tidak memakai mt5.last_error() untuk mencoba
                     membedakan "None karena error" dari "None karena memang tidak
                     ada posisi" (keputusan eksplisit, lihat Decision Log sesi ini).
                     Konsekuensi: jika broker/build MT5 tertentu mengembalikan None
                     untuk kondisi "memang tidak ada posisi" (bukan hanya saat error),
                     siklus sinkronisasi akan ikut ter-skip pada kondisi itu juga --
                     ini BUKAN data corruption, hanya staleness (posisi yang sudah
                     closed di journal tertunda direkonsiliasi sampai MT5 mengembalikan
                     hasil non-None). Trade-off yang disengaja, sesuai filosofi Master
                     Context: melewatkan satu siklus lebih baik daripada berisiko data salah.

    CATATAN THREAD-SAFETY: fungsi ini TIDAK membaca mt5.last_error() sama sekali,
    sehingga tidak mewarisi risiko race pada state global tersebut. Aman dipanggil
    dari banyak thread selama panggilan mt5.positions_get() itu sendiri thread-safe
    (sesuai jaminan package MetaTrader5).
    """
    try:
        if symbol:
            positions = mt5.positions_get(symbol=symbol)
        else:
            positions = mt5.positions_get()

        if positions is None:
            logger.warning(
                f"positions_get() mengembalikan None untuk {symbol if symbol else 'SEMUA SYMBOL'}. "
                f"Diperlakukan sebagai kegagalan fetch (lihat docstring get_open_positions_or_none)."
            )
            return None

        positions = list(positions)
        # PERBAIKAN AUDIT: Filter magic number, hanya aktif jika eksplisit diminta.
        if magic_number is not None:
            positions = [p for p in positions if p.magic == magic_number]
        return positions
    except Exception as e:
        logger.error(f"Exception tidak terduga pada get_open_positions_or_none: {str(e)}")
        return None


def recover_positions(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> List[Any]:
    """
    Rutinitas yang dipanggil saat startup bot untuk membaca dan mencetak 
    keadaan posisi terbuka (recovery state).
    
    Args:
        symbol (Optional[str]): Simbol spesifik yang ingin di-recover.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Jika diisi, hanya posisi milik
            EA ini yang dihitung. Default None -> tidak ada filtering (behaviour lama).
        
    Returns:
        List[Any]: Daftar posisi terbuka yang ditemukan.
    """
    logger.info(f"Memulai recovery posisi terbuka untuk {symbol if symbol else 'SEMUA SYMBOL'}...")
    
    try:
        positions = get_open_positions(symbol, magic_number)
        # PERBAIKAN AUDIT: Hilangkan double fetch -- positions yang sudah diambil
        # diteruskan langsung, get_position_summary tidak query MT5 lagi.
        summary = get_position_summary(symbol, magic_number, positions=positions)
        
        if summary["total"] > 0:
            logger.info(
                f"[RECOVERY BERHASIL] Ditemukan {summary['total']} posisi aktif. "
                f"BUY: {summary['buy']}, SELL: {summary['sell']} | "
                f"Total Volume: {summary['volume']:.2f} | "
                f"Floating Profit: {summary['profit']:.2f}"
            )
        else:
            logger.info("[RECOVERY SELESAI] Tidak ada posisi aktif yang ditemukan.")
            
        return positions
    except Exception as e:
        logger.error(f"Gagal melakukan recovery posisi: {str(e)}")
        return []


def has_open_position(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> bool:
    """
    Mengecek apakah ada posisi trading apa pun yang sedang terbuka.
    
    Args:
        symbol (Optional[str]): Simbol spesifik untuk dicek.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Filter posisi milik EA ini.
            Default None -> tidak ada filtering (behaviour lama).
        
    Returns:
        bool: True jika ada >= 1 posisi terbuka, False jika kosong/gagal.
    """
    try:
        return len(get_open_positions(symbol, magic_number)) > 0
    except Exception as e:
        logger.error(f"Error pada has_open_position: {str(e)}")
        return False


def has_buy_position(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> bool:
    """
    Mengecek apakah ada posisi BUY yang sedang terbuka.
    
    Args:
        symbol (Optional[str]): Simbol spesifik untuk dicek.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Filter posisi milik EA ini.
            Default None -> tidak ada filtering (behaviour lama).
        
    Returns:
        bool: True jika ada posisi BUY, False jika tidak/gagal.
    """
    try:
        positions = get_open_positions(symbol, magic_number)
        for pos in positions:
            if pos.type == mt5.POSITION_TYPE_BUY:
                return True
        return False
    except Exception as e:
        logger.error(f"Error pada has_buy_position: {str(e)}")
        return False


def has_sell_position(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> bool:
    """
    Mengecek apakah ada posisi SELL yang sedang terbuka.
    
    Args:
        symbol (Optional[str]): Simbol spesifik untuk dicek.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Filter posisi milik EA ini.
            Default None -> tidak ada filtering (behaviour lama).
        
    Returns:
        bool: True jika ada posisi SELL, False jika tidak/gagal.
    """
    try:
        positions = get_open_positions(symbol, magic_number)
        for pos in positions:
            if pos.type == mt5.POSITION_TYPE_SELL:
                return True
        return False
    except Exception as e:
        logger.error(f"Error pada has_sell_position: {str(e)}")
        return False


def count_positions(symbol: Optional[str] = None, magic_number: Optional[int] = None) -> int:
    """
    Menghitung total jumlah posisi yang sedang terbuka.
    
    Args:
        symbol (Optional[str]): Simbol spesifik untuk dihitung.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Filter posisi milik EA ini.
            Default None -> tidak ada filtering (behaviour lama).
        
    Returns:
        int: Jumlah posisi. Mengembalikan 0 jika gagal.
    """
    try:
        return len(get_open_positions(symbol, magic_number))
    except Exception as e:
        logger.error(f"Error pada count_positions: {str(e)}")
        return 0


def get_position_summary(
    symbol: Optional[str] = None,
    magic_number: Optional[int] = None,
    positions: Optional[List[Any]] = None,
) -> Dict[str, Any]:
    """
    Menghasilkan ringkasan statistik (rekapitulasi) posisi terbuka.
    
    Args:
        symbol (Optional[str]): Simbol spesifik untuk direkapitulasi.
        magic_number (Optional[int]): PERBAIKAN AUDIT. Filter posisi milik EA ini.
            Hanya dipakai jika `positions` tidak diisi (lihat di bawah). Default None
            -> tidak ada filtering (behaviour lama).
        positions (Optional[List[Any]]): PERBAIKAN AUDIT. Jika diisi, dipakai
            langsung tanpa query MT5 lagi (mencegah double fetch, mis. dari
            recover_positions() yang sudah memanggil get_open_positions()
            sebelumnya). Jika None (default), fungsi fetch sendiri seperti semula.
        
    Returns:
        Dict[str, Any]: Dictionary berisi total, buy, sell, profit, dan volume
        (nilai profit/volume adalah nilai mentah, TIDAK dibulatkan -- pembulatan
        untuk tampilan dilakukan oleh caller/logging, bukan di data layer ini).
    """
    summary = {
        "total": 0,
        "buy": 0,
        "sell": 0,
        "profit": 0.0,
        "volume": 0.0
    }
    
    try:
        if positions is None:
            positions = get_open_positions(symbol, magic_number)
        if not positions:
            return summary
            
        summary["total"] = len(positions)
        
        for pos in positions:
            if pos.type == mt5.POSITION_TYPE_BUY:
                summary["buy"] += 1
            elif pos.type == mt5.POSITION_TYPE_SELL:
                summary["sell"] += 1
                
            summary["profit"] += float(pos.profit)
            summary["volume"] += float(pos.volume)
        
        # PERBAIKAN AUDIT: round() dihapus dari data layer -- nilai mentah
        # dikembalikan apa adanya; pembulatan untuk tampilan sudah dilakukan
        # terpisah di titik logging (lihat recover_positions, f"{...:.2f}").
        
        return summary
    except Exception as e:
        logger.error(f"Error pada get_position_summary: {str(e)}")
        # Return default aman jika terjadi kegagalan parsial
        return {"total": 0, "buy": 0, "sell": 0, "profit": 0.0, "volume": 0.0}