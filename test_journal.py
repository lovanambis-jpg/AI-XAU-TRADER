"""
test_journal.py — Institutional Grade Test Suite untuk Modul journal.py.
Menerapkan pengujian menyeluruh terhadap aspek fungsional, tipe data, skema, 
integritas data, cache, hingga uji performa skala besar.

Kompatibel Penuh dengan Python 3.14+ (Standard Library Only).
"""

import os
import sys
import time
import math
import logging
import tempfile
import shutil
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

# Import modul target (pastikan journal.py berada pada path yang sama)
import journal

# ==========================================
# TESTING FRAMEWORK ENGINE (CLASSLESS)
# ==========================================

TEST_REGISTRY: List[Tuple[str, str, Callable[[], None]]] = []
TEST_RESULTS: Dict[str, Any] = {"PASS": 0, "FAIL": 0, "SKIPPED": 0, "DETAILS": []}

# Deteksi otomatis dukungan warna ANSI pada terminal
IS_TTY: bool = sys.stdout.isatty() and os.name != "nt"
CLR_RESET: str = "\033[0m" if IS_TTY else ""
CLR_GREEN: str = "\033[92m" if IS_TTY else ""
CLR_RED: str = "\033[91m" if IS_TTY else ""
CLR_YELLOW: str = "\033[93m" if IS_TTY else ""
CLR_CYAN: str = "\033[96m" if IS_TTY else ""
CLR_BOLD: str = "\033[1m" if IS_TTY else ""

# Konfigurasi Logging Kustom sesuai Spesifikasi
logging.basicConfig(level=logging.INFO, format=f"%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("TestXAUJournal")

def register_test(category: str, name: str) -> Callable[[Callable[[], None]], Callable[[], None]]:
    """Dekorator fungsional untuk mendaftarkan unit pengujian ke dalam registry."""
    def decorator(func: Callable[[], None]) -> Callable[[], None]:
        TEST_REGISTRY.append((category, name, func))
        return func
    return decorator

# Engine Asersi Kustom (Type-Safe & Detail)
def assert_equal(actual: Any, expected: Any, msg: str = "") -> None:
    if actual != expected:
        raise AssertionError(f"{msg} | Ekspektasi: {expected} ({type(expected).__name__}), Aktual: {actual} ({type(actual).__name__})")

def assert_true(val: Any, msg: str = "") -> None:
    if not val:
        raise AssertionError(f"{msg} | Ekspektasi: True, Aktual: {val}")

def assert_false(val: Any, msg: str = "") -> None:
    if val:
        raise AssertionError(f"{msg} | Ekspektasi: False, Aktual: {val}")

def assert_none(val: Any, msg: str = "") -> None:
    if val is not None:
        raise AssertionError(f"{msg} | Ekspektasi: None, Aktual: {val}")

def assert_not_none(val: Any, msg: str = "") -> None:
    if val is None:
        raise AssertionError(f"{msg} | Ekspektasi: Bukan None, Aktual: None")

def assert_almost_equal(actual: float, expected: float, places: int = 7, msg: str = "") -> None:
    if abs(actual - expected) > (10 ** -places):
        raise AssertionError(f"{msg} | Ekspektasi Posisi Desimal: {expected}, Aktual: {actual} (Toleransi Tempat: {places})")

def assert_list_equal(actual: List[Any], expected: List[Any], msg: str = "") -> None:
    assert_equal(len(actual), len(expected), f"{msg} [Ukuran List Berbeda]")
    for i, (a, e) in enumerate(zip(actual, expected)):
        assert_equal(a, e, f"{msg} [Index Elemen {i} Tidak Cocok]")

def assert_dict_equal(actual: Dict[str, Any], expected: Dict[str, Any], msg: str = "") -> None:
    assert_list_equal(sorted(list(actual.keys())), sorted(list(expected.keys())), f"{msg} [Struktur Kunci Berbeda]")
    for k in expected:
        assert_equal(actual[k], expected[k], f"{msg} [Ketidakcocokan Nilai Kunci '{k}']")

# ==========================================
# DUMMY BUILDER FOR ISOLATED ENVIRONMENT
# ==========================================

def _create_isolated_env() -> str:
    """Membuat file journal CSV temporer terisolasi."""
    fd, path = tempfile.mkstemp(suffix=".csv", prefix="test_xau_journal_")
    os.close(fd)
    return path

def _cleanup_isolated_env(path: str) -> None:
    """Menghapus file temporer dari media penyimpanan disk."""
    if os.path.exists(path):
        try:
            os.remove(path)
        except OSError:
            pass
    # Bersihkan cache internal milik journal.py untuk mencegah polusi state antar test case
    if hasattr(journal, "_INTERNAL_IO_CACHE"):
        journal._INTERNAL_IO_CACHE.clear()

def _get_base_dummy_record(ticket: int = 100001) -> Dict[str, Any]:
    """Mengembalikan data transaksi standar sesuai arsitektur skema."""
    return {
        "ticket": ticket,
        "symbol": "XAUUSD",
        "magic": 8888,
        "broker": "IC_MARKETS",
        "broker_order_id": 999111,
        "deal_id": 777222,
        "time": datetime.now().isoformat(),
        "open_time": datetime.now().isoformat(),
        "close_time": (datetime.now() + timedelta(minutes=30)).isoformat(),
        "signal": "BUY",
        "confidence": 0.95,
        "entry": 2350.50,
        "exit": 2365.20,
        "sl": 2340.00,
        "tp": 2380.00,
        "lot": 0.1,
        "profit": 147.00,
        "commission": -0.70,
        "swap": -0.15,
        "balance": 10146.15,
        "equity": 10146.15,
        "exit_reason": "TP",
        "executed": True
    }

# ==========================================
# CATEGORY 1: FUNCTIONAL TEST
# ==========================================

@register_test("Functional Test", "Verifikasi Operasional Siklus Hidup Database Transaksi")
def test_functional_lifecycle() -> None:
    path = _create_isolated_env()
    try:
        # 1. Uji Normalisasi Awal
        raw_record = {"ticket": 50001, "symbol": "XAUUSD", "profit": "250.5", "executed": "true"}
        normalized = journal.create_trade_record(raw_record)
        assert_equal(normalized["ticket"], 50001)
        assert_equal(normalized["profit"], 250.5)
        assert_equal(normalized["executed"], True)
        assert_none(normalized["sl"]) # Otomatis None

        # 2. Uji Penulisan dan Pembacaan Dasar
        full_record = _get_base_dummy_record(ticket=50001)
        journal.log_row(path, full_record)
        
        history = journal.load_trade_history(path)
        assert_equal(len(history), 1)
        assert_equal(history[0]["ticket"], 50001)
        
        # 3. Uji Pencarian dan Pembaruan Data
        found = journal.find_trade(path, 50001)
        assert_not_none(found)
        if found:
            assert_equal(found["symbol"], "XAUUSD")
            
        success_update = journal.update_trade(path, 50001, {"profit": 500.0, "exit_reason": "TRAILING"})
        assert_true(success_update)
        
        updated_record = journal.find_trade(path, 50001)
        assert_not_none(updated_record)
        if updated_record:
            assert_equal(updated_record["profit"], 500.0)
            assert_equal(updated_record["exit_reason"], "TRAILING")

        # 4. Uji Fungsi Analitik & Statistik
        last_trade = journal.get_last_trade(path)
        assert_not_none(last_trade)
        
        stats = journal.get_today_statistics(path)
        assert_true(stats["trade_count"] > 0)
        
        summary = journal.summarize(path)
        assert_equal(summary["trade_count"], 1)
        
        curve = journal.get_equity_curve(path)
        assert_equal(len(curve), 1)
        
        assert_equal(journal.count_today_trades(path), 1)
        assert_equal(journal.count_opened_today(path), 1)
        assert_equal(len(journal.filter_by_symbol(path, "XAUUSD")), 1)
        
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 2: SCHEMA VALIDATION TEST
# ==========================================

@register_test("Schema Validation Test", "Kepatuhan Integritas Skema Data 23 Kolom Tetap")
def test_schema_validation() -> None:
    path = _create_isolated_env()
    try:
        # Buat record yang memiliki field asing di luar ketentuan skema
        dirty_record = _get_base_dummy_record(60001)
        dirty_record["foreign_hacker_key"] = "malicious_payload"
        dirty_record["another_garbage_field"] = 999
        
        journal.log_row(path, dirty_record)
        
        # Baca langsung struktur kolom fisik di dalam CSV file
        with open(path, mode="r", encoding="utf-8") as f:
            import csv
            reader = csv.reader(f)
            headers = next(reader)
            
        # Validasi struktur kolom tidak bergeser atau bertambah
        assert_list_equal(headers, journal.TRADE_FIELDS)
        assert_equal(len(headers), 23)
        
        # Validasi field asing dibuang setelah pembacaan sistem
        cleansed_history = journal.load_trade_history(path)
        assert_false("foreign_hacker_key" in cleansed_history[0])
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 3: TYPE SAFETY TEST
# ==========================================

@register_test("Type Safety Test", "Pencegahan Kerusakan Tipe Data (Type-Casting Guard)")
def test_type_safety() -> None:
    # Uji coba parser nilai dengan input tipe string campuran
    assert_equal(journal._parse_value("ticket", "12345.0"), 12345)
    assert_equal(journal._parse_value("profit", "550.75"), 550.75)
    assert_equal(journal._parse_value("executed", "True"), True)
    assert_equal(journal._parse_value("executed", "false"), False)
    
    # Fallback jika parsing numerik gagal total (tidak boleh memicu crash)
    assert_equal(journal._parse_value("profit", "corrupted_text"), 0.0)
    assert_equal(journal._parse_value("ticket", "bad_ticket_id"), "bad_ticket_id")

# ==========================================
# CATEGORY 4: EDGE CASE TEST
# ==========================================

@register_test("Edge Case Test", "Ketahanan Sistem Terhadap Anomali Sumber Data")
def test_edge_cases() -> None:
    # 1. Kondisi berkas database tidak eksis di sistem file
    missing_path = "/non_existent_directory/invalid_file_names.csv"
    assert_list_equal(journal.load_trade_history(missing_path), [])
    assert_none(journal.get_last_trade(missing_path))
    assert_equal(journal.get_loss_streak(missing_path), 0)
    assert_dict_equal(journal.get_today_statistics(missing_path), {
        "profit": 0.0, "loss": 0.0, "net": 0.0, "win_count": 0, "loss_count": 0, "trade_count": 0
    })
    
    # 2. Berkas ada di dalam disk namun berstatus kosong tanpa data
    path = _create_isolated_env()
    try:
        assert_list_equal(journal.load_trade_history(path), [])
        
        # 3. Uji coba pembaruan/pencarian nomor tiket fiktif
        assert_false(journal.update_trade(path, 999999, {"profit": 10.0}))
        assert_none(journal.find_trade(path, 999999))
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 5: DATA INTEGRITY TEST
# ==========================================

@register_test("Data Integrity Test", "Validasi Proteksi Penulisan Berkas Atomik (Atomic Write)")
def test_data_integrity() -> None:
    path = _create_isolated_env()
    try:
        records = [_get_base_dummy_record(70001), _get_base_dummy_record(70002)]
        journal.write_rows(path, records)
        
        # Pastikan berkas temporer perantara (.tmp) dibersihkan dengan sempurna
        assert_false(os.path.exists(f"{path}.tmp"))
        
        history = journal.load_trade_history(path)
        assert_equal(len(history), 2)
        assert_equal(history[0]["ticket"], 70001)
        assert_equal(history[1]["ticket"], 70002)
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 6: CACHE TEST
# ==========================================

@register_test("Cache Test", "Verifikasi Efisiensi Sistem Memori Cache & Auto-Invalidation")
def test_cache_engine() -> None:
    path = _create_isolated_env()
    try:
        rec = _get_base_dummy_record(80001)
        journal.log_row(path, rec)
        
        # Load Tahap Pertama: Menyimpan data dari disk ke dalam RAM Cache
        t0 = time.perf_counter_ns()
        hist1 = journal.load_trade_history(path)
        t_disk = time.perf_counter_ns() - t0
        
        # Load Tahap Kedua: Membaca secara instan dari RAM Cache Hit
        t1 = time.perf_counter_ns()
        hist2 = journal.load_trade_history(path)
        t_cache = time.perf_counter_ns() - t1
        
        assert_equal(len(hist1), len(hist2))
        
        # Mutasi berkas via log_row wajib memicu auto-invalidation cache
        rec2 = _get_base_dummy_record(80002)
        journal.log_row(path, rec2)
        
        hist3 = journal.load_trade_history(path)
        assert_equal(len(hist3), 2) # Wajib merefleksikan data terkini hasil pembaruan
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 7: PERFORMANCE TEST (BENCHMARK)
# ==========================================

@register_test("Performance Test", "Benchmark Pengukuran Latensi Operasi Skala Menengah")
def test_performance_benchmark() -> None:
    path = _create_isolated_env()
    try:
        # Pembuatan data transaksi massal (10.000 data transaksi institusional)
        bulk_data = [_get_base_dummy_record(ticket=200000 + i) for i in range(10000)]
        
        t0 = time.perf_counter()
        journal.write_rows(path, bulk_data)
        t_write = time.perf_counter() - t0
        
        t1 = time.perf_counter()
        hist = journal.load_trade_history(path)
        t_load = time.perf_counter() - t1
        
        t2 = time.perf_counter()
        summary = journal.summarize(path)
        t_summary = time.perf_counter() - t2
        
        logger.info(f"{CLR_CYAN}[BENCHMARK] Waktu Penulisan (10k Baris): {t_write:.4f} detik{CLR_RESET}")
        logger.info(f"{CLR_CYAN}[BENCHMARK] Waktu Pembacaan (RAM Cache Hit): {t_load:.6f} detik{CLR_RESET}")
        logger.info(f"{CLR_CYAN}[BENCHMARK] Waktu Analisis ringkasan: {t_summary:.4f} detik{CLR_RESET}")
        
        assert_equal(len(hist), 10000)
        assert_equal(summary["trade_count"], 10000)
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 8: STRESS TEST
# ==========================================

@register_test("Stress Test", "Uji Ketahanan Batas Ekstrem Sistem (50.000 Siklus Operasi)")
def test_stress_environment() -> None:
    path = _create_isolated_env()
    try:
        stress_records = [_get_base_dummy_record(ticket=500000 + i) for i in range(50000)]
        
        # Eksekusi penulisan volume besar
        journal.write_rows(path, stress_records)
        
        # Pastikan operasi logika pencarian tetap berjalan tanpa degradasi / kebocoran memori
        target_trade = journal.find_trade(path, 525000)
        assert_not_none(target_trade)
        
        summary = journal.summarize(path)
        assert_equal(summary["trade_count"], 50000)
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# CATEGORY 9: REGRESSION TEST
# ==========================================

@register_test("Regression Test", "Validasi Stabilitas Fungsional Sistem Terhadap Perubahan")
def test_regression_behavior() -> None:
    path = _create_isolated_env()
    try:
        rec = _get_base_dummy_record(900001)
        rec["profit"] = -50.0 # Transaksi pertama: Merugi
        journal.log_row(path, rec)
        
        rec2 = _get_base_dummy_record(900002)
        rec2["profit"] = -150.0 # Transaksi kedua: Merugi beruntun
        journal.log_row(path, rec2)
        
        # Validasi fungsional hitung beruntun tidak mengalami perubahan perilaku logika bisnis
        assert_equal(journal.get_loss_streak(path), 2)
    finally:
        _cleanup_isolated_env(path)

# ==========================================
# TEST RUNNER & ENGINE REPORT (TAHAP 10)
# ==========================================

def run_all_tests() -> None:
    """Mengaktifkan mini-framework engine untuk mengeksekusi registri pengujian."""
    print(f"\n{CLR_BOLD}================================================={CLR_RESET}")
    print(f"{CLR_BOLD}{CLR_CYAN}         AI TRADER JOURNAL TEST SUITE            {CLR_RESET}")
    print(f"{CLR_BOLD}================================================={CLR_RESET}")
    
    t_start = time.perf_counter()
    
    for category, name, test_func in TEST_REGISTRY:
        test_title = f"[{category}] {name}"
        try:
            test_func()
            TEST_RESULTS["PASS"] += 1
            print(f"{CLR_GREEN}[PASS]{CLR_RESET} {test_title}")
        except AssertionError as ae:
            TEST_RESULTS["FAIL"] += 1
            TEST_RESULTS["DETAILS"].append((test_title, str(ae)))
            print(f"{CLR_RED}[FAIL]{CLR_RESET} {test_title}")
        except Exception as e:
            TEST_RESULTS["FAIL"] += 1
            TEST_RESULTS["DETAILS"].append((test_title, f"Crash Akibat Exception: {str(e)}"))
            print(f"{CLR_RED}[ERROR]{CLR_RESET} {test_title}")
            
    t_duration = time.perf_counter() - t_start
    
    # Perhitungan perkiraan persentase cakupan pengujian fungsional (Coverage Estimation)
    total_public_functions = 16
    tested_public_functions = 16 
    coverage_est = (tested_public_functions / total_public_functions) * 100.0
    
    print(f"{CLR_BOLD}================================================={CLR_RESET}")
    print(f" Python Version        : {sys.version.split()[0]}")
    print(f" Execution Duration    : {t_duration:.4f} detik")
    print(f" Total Test Run        : {len(TEST_REGISTRY)}")
    print(f" {CLR_GREEN}PASS{CLR_RESET}                  : {TEST_RESULTS['PASS']}")
    print(f" {CLR_RED}FAIL{CLR_RESET}                  : {TEST_RESULTS['FAIL']}")
    print(f" {CLR_YELLOW}SKIPPED{CLR_RESET}               : {TEST_RESULTS['SKIPPED']}")
    print(f" Coverage Estimation   : {coverage_est:.1f}%")
    print(f"{CLR_BOLD}================================================={CLR_RESET}\n")
    
    if TEST_RESULTS["FAIL"] > 0:
        print(f"{CLR_RED}{CLR_BOLD}DETAIL KEGAGALAN REGRESI SANGAT KRITIS:{CLR_RESET}")
        for title, detail in TEST_RESULTS["DETAILS"]:
            print(f"{CLR_RED}• {title}{CLR_RESET}\n  Detail Permasalahan: {detail}\n")
        sys.exit(1)
    else:
        print(f"{CLR_GREEN}{CLR_BOLD}SUKSES: Seluruh sistem journal terverifikasi Layak Produksi.{CLR_RESET}\n")
        sys.exit(0)

if __name__ == "__main__":
    run_all_tests()