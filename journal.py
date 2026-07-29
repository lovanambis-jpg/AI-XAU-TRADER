"""
journal.py — Trading Journal Engine untuk AI XAU Trader.

Modul ini bertindak sebagai Single Source of Truth untuk seluruh riwayat transaksi.
Memiliki kemampuan untuk menulis (logging) dan membaca, menganalisis, serta
memfilter data transaksi historis dari file CSV. 

Dirancang secara fungsional, fail-safe, dan backward-compatible.
Sesuai Spesifikasi Audit Tingkat Institusional Python 3.14+.
"""

import os
import csv
import copy
import logging
import threading
from typing import Any, Dict, List, Optional, Tuple
from datetime import datetime

# Konfigurasi logger untuk modul ini
logger = logging.getLogger(__name__)

# Tipe alias untuk keterbacaan kode
TradeRow = Dict[str, Any]
TradeHistory = List[TradeRow]

# ==========================================
# PHASE 4 — STANDAR DATA (FIXED SCHEMA)
# ==========================================
TRADE_FIELDS: List[str] = [
    "ticket",
    "symbol",
    "magic",
    "broker",
    "broker_order_id",
    "deal_id",
    "time",
    "open_time",
    "close_time",
    "signal",
    "confidence",
    "entry",
    "exit",
    "sl",
    "tp",
    "lot",
    "profit",
    "commission",
    "swap",
    "balance",
    "equity",
    "exit_reason",
    "executed",
    # --- PERBAIKAN AUDIT (poin tambahan di luar 4 temuan awal, disetujui user) ---
    # journal_sync.py mengirim keempat field ini ke log_row()/update_trade() sebagai
    # bagian inti dari mekanisme idempotency-nya (deteksi partial-close/full-close),
    # tapi sebelumnya tidak ada di TRADE_FIELDS sehingga create_trade_record() diam-diam
    # membuangnya -- last_deal_id/position_id tidak pernah benar-benar tersimpan ke disk.
    # Ditambahkan di AKHIR list (bukan disisipkan di tengah) supaya kolom 23 field lama
    # tidak berpindah posisi -- baik journal.py maupun journal_sync.py membaca/menulis
    # CSV lewat csv.DictReader/DictWriter (berbasis nama header, bukan posisi kolom),
    # jadi penambahan ini aman dan akan otomatis memicu _schema_checker_and_migration()
    # yang sudah ada untuk mem-backfill None pada baris lama.
    "position_id",
    "last_deal_id",
    "source",
    "comment",
]

# State internal untuk optimasi I/O (Read Cache) tanpa merusak pure functional paradigm luar
# Struktur: { path: (last_mtime, last_size, cached_history) }
_INTERNAL_IO_CACHE: Dict[str, Tuple[float, int, TradeHistory]] = {}

# PERBAIKAN AUDIT (Temuan 1 & 3): lock in-process reentrant untuk menyerialkan
# seluruh operasi read-modify-write terhadap file journal dalam satu proses.
# Root cause yang diverifikasi: _lock_file()/_unlock_file() di bawah mengunci
# file descriptor yang SEDANG dibuka, bukan `path` sebagai resource logis --
# log_row() mengunci `path` (mode 'a'), sedangkan write_rows() mengunci `temp_path`
# (file berbeda) lalu os.replace() menimpa `path`. Kedua lock itu tidak pernah
# saling memblokir, sehingga append dari log_row() bisa tertimpa (hilang) oleh
# write_rows()/update_trade() yang membangun snapshot sebelum append itu terjadi,
# atau sebaliknya. Cross-verification ke main.py/execution.py/journal_sync.py
# mengonfirmasi arsitektur SAAT INI sinkron & single-process (tidak ada thread/
# proses lain yang menyentuh file ini secara bersamaan) -- race ini karena itu
# belum pernah ter-trigger di produksi, tapi tetap perlu ditutup karena akan
# langsung aktif begitu ada thread/proses kedua ditambahkan di masa depan.
# RLock (bukan Lock biasa) dipakai karena fungsi-fungsi di bawah saling memanggil
# dalam thread yang sama (mis. update_trade() -> _schema_checker_and_migration()
# & write_rows(); log_row() -> _schema_checker_and_migration()) dan harus tetap
# bisa re-entrant tanpa deadlock.
# CATATAN LIMITASI: ini HANYA melindungi race antar-thread DALAM proses yang sama.
# Tidak melindungi akses lintas proses (dua proses Python terpisah membuka file
# yang sama) -- di luar scope karena arsitektur saat ini terverifikasi single-process.
# _lock_file()/_unlock_file() OS-level tetap dipertahankan sebagai lapisan best-effort
# tambahan untuk skenario itu.
_journal_lock = threading.RLock()

# ==========================================
# FUNGSI INTERNAL (HELPER) & FILE SAFETY
# ==========================================

def _lock_file(f: Any) -> None:
    """Menerapkan penguncian file eksklusif lintas platform (Windows & POSIX)."""
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_EX)
    except (ImportError, AttributeError):
        try:
            import msvcrt
            pos = f.tell()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK, 1)
            f.seek(pos)
        except (ImportError, AttributeError, OSError):
            pass

def _unlock_file(f: Any) -> None:
    """Melepaskan penguncian file eksklusif lintas platform (Windows & POSIX)."""
    try:
        import fcntl
        fcntl.flock(f, fcntl.LOCK_UN)
    except (ImportError, AttributeError):
        try:
            import msvcrt
            pos = f.tell()
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            f.seek(pos)
        except (ImportError, AttributeError, OSError):
            pass

def _safe_int_parse(value: Any) -> Any:
    """
    Mengonversi value ke int TANPA melalui float() ketika bisa dihindari.

    PERBAIKAN AUDIT (Temuan 4): pola lama `int(float(value))` berisiko presisi
    hilang untuk identifier yang bisa melebihi 2**53 (float64 hanya presisi
    eksak sampai batas itu), sedangkan ticket/deal MT5 didefinisikan sebagai
    unsigned 64-bit di level protokol -- nilai aktual hari ini jauh di bawah
    ambang itu, tapi ini ditutup di titik parsing, bukan didiamkan.

    Strategi (tanpa pernah menyentuh float() kalau tidak perlu):
    1. int/bool native -> dikembalikan langsung (bool dinormalisasi ke int).
    2. float native -> int(value) (truncate; presisi yang sudah hilang di
       hulu -- sebelum sampai ke parser ini -- tidak bisa diperbaiki di sini).
    3. String integer murni ("123456789012345678") -> int(s) langsung, presisi
       penuh berapa pun panjang digitnya (Python int presisi arbitrer).
    4. String desimal "bulat" (mis. "12345.0", format umum dari MT5/Excel) ->
       dideteksi lewat pemotongan string (bukan float()) sehingga bagian bulat
       tetap presisi penuh; hanya diterima jika bagian pecahannya nol.
    5. Format numerik lain yang tidak tertangani (notasi ilmiah, dst.) -> baru
       di titik ini fallback ke int(float(s)) sebagai upaya terakhir.
    6. Gagal total -> value dikembalikan apa adanya (kontrak fallback lama
       dipertahankan, tidak pernah raise).
    """
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)

    s = str(value).strip()

    try:
        return int(s)
    except ValueError:
        pass

    if '.' in s:
        int_part, _, frac_part = s.partition('.')
        if frac_part.strip('0') == '':
            try:
                return int(int_part)
            except ValueError:
                pass

    try:
        return int(float(s))
    except (ValueError, TypeError):
        return value

def _parse_value(key: str, value: str) -> Any:
    """Mengonversi nilai string dari CSV ke tipe data Python yang tepat."""
    if value is None or value == "":
        return None
    
    # Kunci validasi Integer untuk ticket dan parameter identifikasi order
    if key in ("ticket", "magic", "broker_order_id", "deal_id", "position_id", "last_deal_id"):
        return _safe_int_parse(value)

    numeric_fields = {
        'confidence', 'entry', 'exit', 'sl', 'tp', 'lot', 
        'profit', 'commission', 'swap', 'balance', 'equity'
    }
    
    if key in numeric_fields:
        try:
            return float(value)
        except ValueError:
            return 0.0
            
    if key.lower() == 'executed':
        return value.lower() == 'true'
        
    return value

def _parse_time(time_str: str) -> Optional[datetime]:
    """Mencoba mem-parsing string waktu ke objek datetime."""
    if not time_str:
        return None
    try:
        return datetime.fromisoformat(str(time_str))
    except ValueError:
        return None

def _is_today(time_str: str) -> bool:
    """
    Mengecek apakah string waktu terjadi pada hari ini.

    PERBAIKAN AUDIT (timezone drift): timestamp ISO dari server broker MT5 bisa
    jadi timezone-naive (tanpa offset) ATAU timezone-aware (mengandung offset,
    mis. "+02:00"/"+03:00"), tergantung bagaimana caller memformatnya. Kode lama
    selalu membandingkan terhadap datetime.now() naive (waktu lokal mesin) --
    kalau timestamp yang diparse aware dan zona waktu mesin berbeda dari zona
    waktu di timestamp itu, batas "hari ini" bisa salah di sekitar tengah malam.
    Sekarang: kalau dt aware, referensi "sekarang" dihitung pada tzinfo yang
    SAMA (bukan waktu lokal mesin) supaya perbandingan tanggal konsisten dalam
    satu kerangka zona waktu. Kalau dt naive, perilaku lama dipertahankan apa
    adanya (modul ini tidak punya informasi offset broker secara eksplisit,
    jadi tidak ada yang bisa diperbaiki tanpa data itu -- daripada menebak).
    """
    dt = _parse_time(time_str)
    if not dt:
        return False
    try:
        now_ref = datetime.now(dt.tzinfo) if dt.tzinfo is not None else datetime.now()
        return dt.date() == now_ref.date()
    except (TypeError, ValueError) as e:
        logger.error(f"Gagal membandingkan tanggal pada _is_today(): {str(e)}")
        return False

# ==========================================
# PHASE 5 — IMPLEMENTASI FUNGSI BARU & HELPER
# ==========================================

def create_trade_record(partial_data: Dict[str, Any]) -> TradeRow:
    """
    Menormalisasi partial_data menjadi record lengkap sesuai dengan TRADE_FIELDS.
    Mengisi field kosong dengan None, membuang field asing, dan memastikan type safety.
    """
    normalized: TradeRow = {}
    for field in TRADE_FIELDS:
        val = partial_data.get(field, None)
        if val is not None and val != "":
            if field in ("ticket", "magic", "broker_order_id", "deal_id", "position_id", "last_deal_id"):
                normalized[field] = _safe_int_parse(val)
            elif field in ('confidence', 'entry', 'exit', 'sl', 'tp', 'lot', 
                           'profit', 'commission', 'swap', 'balance', 'equity'):
                try:
                    normalized[field] = float(val)
                except ValueError:
                    normalized[field] = 0.0
            elif field == 'executed':
                if isinstance(val, bool):
                    normalized[field] = val
                else:
                    normalized[field] = str(val).lower() == 'true'
            else:
                normalized[field] = val
        else:
            normalized[field] = None
    return normalized

def validate_schema(headers: List[str]) -> bool:
    """
    Memeriksa apakah header identik dengan TRADE_FIELDS -- termasuk URUTANNYA.

    PERBAIKAN AUDIT (root cause duplikasi RECOVERED, 29 Juli 2026): versi lama
    fungsi ini ("all(field in headers for field in TRADE_FIELDS)") cuma memvalidasi
    KEANGGOTAAN SET, bukan posisi. Itu membuatnya buta terhadap kasus di mana
    header on-disk berisi field yang SAMA PERSIS dengan TRADE_FIELDS tapi dalam
    URUTAN BERBEDA (mis. saat TRADE_FIELDS direvisi -- 4 field dipindah ke akhir --
    tapi file CSV lama tidak ikut dimigrasi). csv.DictWriter menulis baris baru
    secara POSISIONAL mengikuti urutan TRADE_FIELDS saat ini, sedangkan
    csv.DictReader membaca nilai berdasarkan NAMA di header lama -- kalau
    urutannya beda, setiap baris baru yang ditulis akan terbaca dengan nilai
    nyasar ke kolom yang salah pada pembacaan berikutnya (termasuk field
    'executed', yang jadi akar penyebab journal_sync tidak pernah mengenali
    ticket yang sudah tercatat, dan terus mengulang insert RECOVERED).
    Sekarang: perbandingan LIST langsung (order-sensitive). Ini otomatis membuat
    _schema_checker_and_migration() (yang memanggil fungsi ini) memicu migrasi
    kalau urutan berbeda, sama seperti saat jumlah/isi field berbeda.
    """
    return headers == TRADE_FIELDS

def _schema_checker_and_migration(path: str) -> None:
    """Mendeteksi field asing, melakukan validasi skema, dan migrasi auto-schema."""
    if not os.path.isfile(path) or os.path.getsize(path) == 0:
        return

    # PERBAIKAN AUDIT (Temuan 1 & 3): fungsi ini sendiri adalah siklus
    # read-modify-write (baca header/isi lama -> write_rows()) sehingga perlu
    # dikunci sebagai satu unit atomik, sama seperti update_trade(). RLock aman
    # dipanggil dari dalam log_row()/update_trade() yang sudah memegang lock ini.
    with _journal_lock:
        try:
            need_migration = False
            with open(path, mode='r', encoding='utf-8') as f:
                reader = csv.reader(f)
                headers = next(reader, None)
                if headers:
                    if not validate_schema(headers) or len(headers) != len(TRADE_FIELDS):
                        need_migration = True

                    if any(h not in TRADE_FIELDS for h in headers):
                        logger.warning(
                            f"[JOURNAL] Terdeteksi field asing di {path}. Migrasi otomatis dipicu."
                        )
                        need_migration = True

            if need_migration:
                logger.info(f"[JOURNAL] Memulai auto-migration skema untuk file: {path}")

                raw_history: TradeHistory = []
                with open(path, mode='r', encoding='utf-8') as f:
                    reader = csv.DictReader(f)
                    for row in reader:
                        raw_history.append(
                            {k: _parse_value(k, v) for k, v in row.items()}
                        )

                write_rows(path, raw_history)

        except Exception as e:
            logger.error(
                f"Gagal melakukan inspeksi skema/migrasi di {path}: {str(e)}"
            )

def integrity_checker(row: TradeRow) -> List[str]:
    """Memeriksa konsistensi logika bisnis trading pada suatu record."""
    warnings: List[str] = []
    if row.get('executed') is True and row.get('ticket') is None and not row.get('broker_order_id'):
        warnings.append("INTEGRITY_WARN: Status executed=True tetapi identifier transaksi (ticket/broker_order_id) kosong.")
    # PERBAIKAN AUDIT (root cause duplikasi RECOVERED, 29 Juli 2026): profit=0.0
    # adalah nilai default/placeholder yang SENGAJA diisi sync_open_positions()
    # (journal_sync.py) saat pertama kali mencatat posisi yang MASIH TERBUKA
    # (belum ada realized profit sama sekali) -- itu bukan sinyal "profit sudah
    # terisi dari event closing yang datanya tidak lengkap". Versi lama mengecek
    # `profit is not None`, sehingga 0.0 dianggap "terisi" dan memicu warning
    # palsu di SETIAP insert posisi baru/recovery. Sekarang hanya profit yang
    # BUKAN None dan BUKAN nol yang dianggap sinyal closing event nyata --
    # trade-off: closing dengan profit persis 0.0 (breakeven) tidak lagi
    # terdeteksi lewat jalur ini, tapi itu kasus ekstrem jarang (komisi/swap
    # nyaris selalu membuat net != 0) dan jauh lebih aman daripada false-positive
    # yang muncul berulang di setiap siklus sync.
    if row.get('profit') not in (None, 0.0) and row.get('close_time') is None:
        warnings.append("INTEGRITY_WARN: Nilai profit terisi namun close_time kosong.")
    return warnings

def find_trade(path: str, ticket: int) -> Optional[TradeRow]:
    """Mencari transaksi secara cepat berdasarkan nomor tiket unik MT5."""
    history = load_trade_history(path)

    # PERBAIKAN AUDIT (Temuan 4): _safe_int_parse menghindari round-trip lewat
    # float() untuk ID yang bisa besar. Kontrak lama dipertahankan: kalau ticket
    # argumen tidak bisa diparse jadi int sama sekali, langsung return None
    # (bukan mencoba membandingkan terhadap nilai mentah yang tak bermakna).
    target_ticket = _safe_int_parse(ticket)
    if not isinstance(target_ticket, int):
        return None

    for trade in history:
        t_val = trade.get('ticket')
        if t_val is not None:
            parsed_t_val = _safe_int_parse(t_val)
            if isinstance(parsed_t_val, int) and parsed_t_val == target_ticket:
                return trade
    return None

def update_trade(path: str, ticket: int, updates: Dict[str, Any]) -> bool:
    """Memperbarui parameter internal record transaksi berdasarkan nomor tiket."""
    target_ticket = _safe_int_parse(ticket)
    if not isinstance(target_ticket, int):
        return False

    # PERBAIKAN AUDIT (Temuan 3): seluruh siklus read-modify-write (migration
    # check -> load_trade_history -> write_rows) dikunci sebagai satu unit
    # atomik. Sebelumnya, kalau operasi lain menulis file di antara
    # load_trade_history() dan write_rows() di bawah, tulisan itu bisa tertimpa
    # (lost update) karena new_history dibangun dari snapshot yang sudah basi.
    with _journal_lock:
        _schema_checker_and_migration(path)
        history = load_trade_history(path)
        updated = False
        new_history: TradeHistory = []

        for trade in history:
            t_val = trade.get('ticket')
            match = False
            if t_val is not None:
                parsed_t_val = _safe_int_parse(t_val)
                if isinstance(parsed_t_val, int) and parsed_t_val == target_ticket:
                    match = True

            if match:
                # Gabungkan data lama dengan data pembaruan
                merged = {**trade, **updates}
                normalized = create_trade_record(merged)

                # Jalankan integrity checker untuk debugging forensik
                warns = integrity_checker(normalized)
                for w in warns:
                    logger.warning(w)

                new_history.append(normalized)
                updated = True
            else:
                new_history.append(trade)

        if updated:
            write_rows(path, new_history)
            return True
        return False

# ==========================================
# FUNGSI LAMA (BACKWARD COMPATIBLE & SECURE)
# ==========================================

def log_row(path: str, row: TradeRow) -> None:
    """
    Mencatat satu baris (trade) ke dalam file CSV journal.
    Menggunakan FIXED SCHEMA dan proteksi File Locking lintas platform.
    """
    # PERBAIKAN AUDIT (Temuan 1): dikunci agar append ini tidak bisa tertimpa
    # oleh write_rows()/update_trade() yang membangun snapshot dari sebelum
    # baris ini ditulis (lihat komentar akar penyebab di deklarasi _journal_lock).
    with _journal_lock:
        try:
            _schema_checker_and_migration(path)
            normalized_row = create_trade_record(row)

            # Jalankan pemeriksaan integritas sebelum penyimpanan disk
            warns = integrity_checker(normalized_row)
            for w in warns:
                logger.warning(w)

            file_exists = (
                os.path.isfile(path)
                and os.path.getsize(path) > 0
            )

            with open(path, mode='a', newline='', encoding='utf-8') as f:
                _lock_file(f)
                try:
                    writer = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
                    if not file_exists:
                        writer.writeheader()
                    writer.writerow(normalized_row)
                    # PERBAIKAN AUDIT (Durability): paksa data turun ke disk fisik
                    # (bukan cuma OS page cache) sebelum lock dilepas, supaya baris
                    # yang baru dicatat tidak hilang saat mati listrik/crash.
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    _unlock_file(f)

            # Hapus cache internal agar sinkronisasi data tetap terjaga pada pemanggilan berikutnya
            if path in _INTERNAL_IO_CACHE:
                del _INTERNAL_IO_CACHE[path]

        except Exception as e:
            logger.error(f"Gagal menulis baris ke journal {path}: {str(e)}")

def write_rows(path: str, rows: TradeHistory) -> None:
    """
    Menulis ulang (overwrite) sekumpulan baris (trades) menggunakan metode
    Atomic Write aman untuk mencegah kerusakan berkas historis.
    """
    if not isinstance(rows, list):
        return

    # PERBAIKAN AUDIT (Temuan 1 & 3): dikunci agar overwrite atomik ini tidak
    # bisa bersilangan dengan log_row() (append) atau write_rows() lain pada
    # path yang sama (termasuk temp_path bernama tetap `{path}.tmp` yang kalau
    # dua pemanggil membukanya bersamaan mode 'w', salah satunya bisa menimpa
    # tulisan yang lain sebelum lock diperoleh).
    with _journal_lock:
        temp_path = f"{path}.tmp"
        try:
            normalized_rows = [create_trade_record(r) for r in rows]

            # Langkah 1: Tulis data ke dalam file berkstensi .tmp (Atomic Write Preparation)
            with open(temp_path, mode='w', newline='', encoding='utf-8') as f:
                _lock_file(f)
                try:
                    writer = csv.DictWriter(f, fieldnames=TRADE_FIELDS)
                    writer.writeheader()
                    writer.writerows(normalized_rows)
                    # PERBAIKAN AUDIT (Durability): paksa isi temp file turun ke
                    # disk fisik SEBELUM os.replace() -- kalau tidak, os.replace()
                    # bisa sukses mengganti nama file padahal isinya masih di OS
                    # page cache, dan mati listrik di antara keduanya bisa membuat
                    # `path` menunjuk ke file yang datanya belum benar-benar tertulis.
                    f.flush()
                    os.fsync(f.fileno())
                finally:
                    _unlock_file(f)

            # Langkah 2: Ganti nama file secara atomik di level kernel OS
            os.replace(temp_path, path)

            # PERBAIKAN AUDIT (Durability): pada POSIX, metadata rename itu sendiri
            # perlu di-fsync lewat file descriptor DIREKTORI induknya supaya benar-
            # benar persisten (rename bisa "hilang" saat crash kalau direktori belum
            # di-fsync). Best-effort: di Windows (tidak mendukung open() direktori
            # dengan cara ini) atau filesystem yang tidak mendukungnya, langkah ini
            # gagal senyap -- tidak mengubah hasil fungsi, karena os.replace() di atas
            # tetap merupakan rename atomik yang valid untuk kebutuhan sehari-hari.
            try:
                dir_path = os.path.dirname(os.path.abspath(path)) or "."
                dir_fd = os.open(dir_path, os.O_RDONLY)
                try:
                    os.fsync(dir_fd)
                finally:
                    os.close(dir_fd)
            except OSError:
                pass

            # Invalidasi cache pasca transaksi pembaruan disk massal
            if path in _INTERNAL_IO_CACHE:
                del _INTERNAL_IO_CACHE[path]

        except Exception as e:
            logger.error(f"Gagal menulis ulang baris ke journal {path}: {str(e)}")
            if os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except OSError:
                    pass

# ==========================================
# PHASE 6 — OPTIMASI FILE I/O (READ CACHE ENGINE)
# ==========================================

def load_trade_history(path: str) -> TradeHistory:
    """
    Membaca riwayat transaksi dari berkas journal menggunakan caching pintar teroptimasi.
    Aman dari data basi berkat validasi ukuran berkas dan waktu modifikasi (mtime).
    """
    if not os.path.isfile(path):
        return []

    # PERBAIKAN AUDIT (Temuan 1): dikunci agar pembacaan tidak bersilangan dengan
    # write_rows()/log_row() yang sedang menulis (termasuk langkah invalidasi
    # cache-nya) pada thread lain di saat bersamaan.
    with _journal_lock:
        try:
            stat_info = os.stat(path)
            current_mtime = stat_info.st_mtime
            current_size = stat_info.st_size

            # Pengecekan status validitas memori cache internal
            if path in _INTERNAL_IO_CACHE:
                cached_mtime, cached_size, cached_data = _INTERNAL_IO_CACHE[path]
                if cached_mtime == current_mtime and cached_size == current_size:
                    # PERBAIKAN AUDIT (Temuan 2): kembalikan SALINAN independen
                    # (deepcopy), bukan referensi langsung ke list/dict yang
                    # tersimpan di _INTERNAL_IO_CACHE. Sebelumnya pemanggil
                    # menerima objek cache asli -- kalau pemanggil memutasinya
                    # in-place (mis. `row['x'] = y`), cache akan diam-diam
                    # terkorupsi untuk semua pemanggil berikutnya, tanpa file di
                    # disk berubah sama sekali. Belum ada pemanggil yang terbukti
                    # melakukan ini (sudah diverifikasi ke journal_sync.py), tapi
                    # ini hardening murah untuk mencegahnya jadi bug produksi.
                    return copy.deepcopy(cached_data)

            # Eksekusi I/O piringan cakram jika cache kedaluwarsa / kosong
            history: TradeHistory = []
            with open(path, mode='r', encoding='utf-8') as f:
                _lock_file(f)
                try:
                    reader = csv.DictReader(f)
                    for row in reader:
                        parsed_row = {k: _parse_value(k, v) for k, v in row.items() if k in TRADE_FIELDS}
                        # Isi kolom skema yang absen jika file masih berstatus transisi
                        if len(parsed_row) < len(TRADE_FIELDS):
                            parsed_row = create_trade_record(parsed_row)
                        history.append(parsed_row)
                finally:
                    _unlock_file(f)

            # Daftarkan ke dalam cache internal (cache menyimpan versi ASLI)
            _INTERNAL_IO_CACHE[path] = (current_mtime, current_size, history)
            # Lihat catatan Temuan 2 di atas: pemanggil selalu menerima salinan.
            return copy.deepcopy(history)
        except Exception as e:
            logger.error(f"Gagal memuat histori trade dari {path}: {str(e)}")
            return []

# ==========================================
# FUNGSI METRIK TRADING ANALTIK (100% COMPATIBLE)
# ==========================================

def get_last_trade(path: str) -> Optional[TradeRow]:
    """Mengembalikan baris transaksi paling akhir (terbaru)."""
    history = load_trade_history(path)
    if not history:
        return None
    return history[-1]

def get_loss_streak(path: str) -> int:
    """Menghitung jumlah kerugian beruntun dari transaksi tereksekusi terbaru mundur ke belakang."""
    history = load_trade_history(path)
    streak = 0
    
    for trade in reversed(history):
        if trade.get('executed') is not True:
            continue
        profit = float(trade.get('profit', 0.0) or 0.0)
        commission = float(trade.get('commission', 0.0) or 0.0)
        swap = float(trade.get('swap', 0.0) or 0.0)
        net_profit = profit + commission + swap
        
        if net_profit < 0:
            streak += 1
        elif net_profit > 0:
            break
            
    return streak

def get_today_statistics(path: str) -> Dict[str, Any]:
    """Mengembalikan statistik performa transaksi khusus hari ini."""
    history = load_trade_history(path)
    stats = {
        "profit": 0.0,
        "loss": 0.0,
        "net": 0.0,
        "win_count": 0,
        "loss_count": 0,
        "trade_count": 0
    }

    try:
        for trade in history:
            if trade.get('executed') is not True:
                continue
            time_str = str(trade.get('time', '') or '')
            if _is_today(time_str):
                profit = float(trade.get('profit', 0.0) or 0.0)
                commission = float(trade.get('commission', 0.0) or 0.0)
                swap = float(trade.get('swap', 0.0) or 0.0)
                
                net_trade_profit = profit + commission + swap
                
                if net_trade_profit > 0:
                    stats["profit"] += net_trade_profit
                    stats["win_count"] += 1
                elif net_trade_profit < 0:
                    stats["loss"] += abs(net_trade_profit)
                    stats["loss_count"] += 1
                    
                stats["net"] += net_trade_profit
                stats["trade_count"] += 1
                
        stats["profit"] = round(stats["profit"], 2)
        stats["loss"] = round(stats["loss"], 2)
        stats["net"] = round(stats["net"], 2)
        
        return stats
    except Exception as e:
        logger.error(f"Gagal menghitung statistik harian: {str(e)}")
        return stats

def get_equity_curve(path: str) -> List[float]:
    """Menghasilkan kurva ekuitas berdasarkan akumulasi data transaksi."""
    history = load_trade_history(path)
    curve: List[float] = []
    accumulated_balance = 0.0
    
    try:
        for trade in history:
            if trade.get('executed') is not True:
                continue
            balance = trade.get('balance')
            if balance is not None and balance != "":
                curve.append(float(balance))
            else:
                profit = float(trade.get('profit', 0.0) or 0.0)
                commission = float(trade.get('commission', 0.0) or 0.0)
                swap = float(trade.get('swap', 0.0) or 0.0)
                
                accumulated_balance += (profit + commission + swap)
                curve.append(round(accumulated_balance, 2))
                
        return curve
    except Exception as e:
        logger.error(f"Gagal membuat equity curve: {str(e)}")
        return []

def count_today_trades(path: str) -> int:
    """Mengembalikan jumlah total transaksi yang dicatat pada hari ini."""
    history = load_trade_history(path)
    try:
        return sum(1 for t in history if _is_today(str(t.get('time', '') or '')))
    except Exception as e:
        logger.error(f"Error pada count_today_trades: {str(e)}")
        return 0

def count_opened_today(path: str) -> int:
    """Mengembalikan jumlah transaksi yang berhasil dieksekusi hari ini."""
    history = load_trade_history(path)
    try:
        count = 0
        for t in history:
            if _is_today(str(t.get('time', '') or '')) and t.get('executed') is True:
                count += 1
        return count
    except Exception as e:
        logger.error(f"Error pada count_opened_today: {str(e)}")
        return 0

def filter_by_symbol(path: str, symbol: str) -> TradeHistory:
    """Mengembalikan semua transaksi yang sesuai dengan simbol tertentu."""
    history = load_trade_history(path)
    try:
        return [t for t in history if str(t.get('symbol', '') or '') == symbol]
    except Exception as e:
        logger.error(f"Error pada filter_by_symbol: {str(e)}")
        return []

def filter_by_date(path: str, start_date: datetime, end_date: datetime) -> TradeHistory:
    """Mengembalikan transaksi yang terjadi dalam rentang tanggal tertentu (inklusif)."""
    history = load_trade_history(path)
    filtered: TradeHistory = []
    
    try:
        for t in history:
            dt = _parse_time(str(t.get('time', '') or ''))
            if dt and start_date <= dt <= end_date:
                filtered.append(t)
        return filtered
    except Exception as e:
        logger.error(f"Error pada filter_by_date: {str(e)}")
        return []

def summarize(path: str) -> Dict[str, Any]:
    """Menghasilkan ringkasan laporan komprehensif seluruh analisis trading historis."""
    history = load_trade_history(path)
    
    summary = {
        "trade_count": 0,
        "win_rate": 0.0,
        "gross_profit": 0.0,
        "gross_loss": 0.0,
        "net_profit": 0.0,
        "profit_factor": 0.0,
        "largest_win": 0.0,
        "largest_loss": 0.0,
        "average_win": 0.0,
        "average_loss": 0.0
    }
    
    # Hitung data tereksekusi murni
    executed_history = [t for t in history if t.get('executed') is True]
    summary["trade_count"] = len(executed_history)
    
    if not executed_history:
        return summary
        
    wins = []
    losses = []
    
    try:
        for trade in executed_history:
            profit = float(trade.get('profit', 0.0) or 0.0)
            commission = float(trade.get('commission', 0.0) or 0.0)
            swap = float(trade.get('swap', 0.0) or 0.0)
            
            net = profit + commission + swap
            summary["net_profit"] += net
            
            if net > 0:
                summary["gross_profit"] += net
                wins.append(net)
            elif net < 0:
                summary["gross_loss"] += abs(net)
                losses.append(net)
                
        if wins:
            summary["largest_win"] = max(wins)
            summary["average_win"] = summary["gross_profit"] / len(wins)
            
        if losses:
            summary["largest_loss"] = min(losses)
            summary["average_loss"] = summary["gross_loss"] / len(losses)
            
        if summary["trade_count"] > 0:
            summary["win_rate"] = (len(wins) / summary["trade_count"]) * 100.0
            
        if summary["gross_loss"] > 0:
            summary["profit_factor"] = summary["gross_profit"] / summary["gross_loss"]
        elif summary["gross_profit"] > 0:
            summary["profit_factor"] = 999.99
            
        summary = {k: (round(v, 2) if isinstance(v, float) else v) for k, v in summary.items()}
        return summary
    except Exception as e:
        logger.error(f"Gagal melakukan summarize: {str(e)}")
        return summary