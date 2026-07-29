"""
Smoke test manual (bukan bagian dari deliverable) untuk memverifikasi kelima
perbaikan di journal.py sebelum diserahkan. journal.py tidak punya dependensi
eksternal (murni stdlib) sehingga bisa benar-benar dieksekusi di sandbox ini,
tidak seperti journal_sync.py/config.py yang butuh package MetaTrader5.
"""
import os
import sys
import csv
import threading
import tempfile
import shutil

sys.path.insert(0, os.path.dirname(__file__))
import journal


def fresh_path():
    d = tempfile.mkdtemp()
    return os.path.join(d, "trade_journal.csv")


def test_finding5_new_fields_persisted():
    path = fresh_path()
    journal.log_row(path, {
        "ticket": 123456,
        "position_id": 999888,
        "last_deal_id": 111,
        "source": "RECOVERED",
        "comment": "Recovery: RECOVERED Trade",
        "symbol": "XAUUSD",
        "signal": "BUY",
        "executed": True,
    })
    history = journal.load_trade_history(path)
    assert len(history) == 1
    row = history[0]
    assert row["position_id"] == 999888, row
    assert row["last_deal_id"] == 111, row
    assert row["source"] == "RECOVERED", row
    assert row["comment"] == "Recovery: RECOVERED Trade", row
    print("PASS: Temuan 5 - field position_id/last_deal_id/source/comment tersimpan & terbaca kembali")


def test_finding5_old_schema_auto_migrates():
    path = fresh_path()
    # Simulasikan file CSV lama SEBELUM ada 4 field baru (skema 23 kolom lama).
    old_fields = [f for f in journal.TRADE_FIELDS if f not in ("position_id", "last_deal_id", "source", "comment")]
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=old_fields)
        w.writeheader()
        w.writerow({k: "" for k in old_fields} | {"ticket": "555", "symbol": "XAUUSD", "executed": "True"})

    history = journal.load_trade_history(path)
    assert len(history) == 1
    assert history[0]["ticket"] == 555
    assert history[0]["position_id"] is None  # kolom baru terisi None pada baris lama, tidak error

    # Migrasi on-disk dipicu oleh operasi tulis (log_row/update_trade), bukan oleh
    # load_trade_history() semata -- ini perilaku asli _schema_checker_and_migration()
    # yang tidak diubah oleh perbaikan ini. Trigger lewat update_trade():
    ok = journal.update_trade(path, 555, {"comment": "test migrasi"})
    assert ok is True

    with open(path, "r", encoding="utf-8") as f:
        header = next(csv.reader(f))
    assert "position_id" in header and "last_deal_id" in header and "source" in header and "comment" in header
    print("PASS: Temuan 5 - CSV skema lama otomatis termigrasi tanpa error, baris lama tetap terbaca")


def test_finding4_large_ticket_precision():
    path = fresh_path()
    huge_ticket = 9223372036854775807  # dekat batas int64, JAUH di atas 2**53
    journal.log_row(path, {
        "ticket": huge_ticket,
        "symbol": "XAUUSD",
        "executed": True,
    })
    history = journal.load_trade_history(path)
    assert history[0]["ticket"] == huge_ticket, f"presisi hilang: {history[0]['ticket']} != {huge_ticket}"

    found = journal.find_trade(path, huge_ticket)
    assert found is not None and found["ticket"] == huge_ticket

    ok = journal.update_trade(path, huge_ticket, {"profit": 12.5})
    assert ok is True
    found2 = journal.find_trade(path, huge_ticket)
    assert found2["ticket"] == huge_ticket and found2["profit"] == 12.5
    print(f"PASS: Temuan 4 - ticket {huge_ticket} (>2**53) presisi terjaga penuh di log_row/find_trade/update_trade")


def test_finding2_cache_not_mutable_leak():
    path = fresh_path()
    journal.log_row(path, {"ticket": 1, "symbol": "XAUUSD", "executed": True, "profit": 10.0})

    h1 = journal.load_trade_history(path)
    h1[0]["profit"] = 99999.0  # caller memutasi hasil yang dikembalikan
    h1[0]["injected_key"] = "corrupt"

    h2 = journal.load_trade_history(path)  # harus HIT cache (mtime/size sama, belum ada write baru)
    assert h2[0]["profit"] == 10.0, f"cache bocor/tercemar: {h2[0]['profit']}"
    assert "injected_key" not in h2[0]
    print("PASS: Temuan 2 - mutasi pada hasil load_trade_history() TIDAK mencemari cache internal")


def test_finding1_3_concurrent_log_and_update_no_lost_writes():
    path = fresh_path()
    # Seed 1 trade yang akan terus di-update_trade() oleh satu thread,
    # sementara thread lain terus log_row() trade baru -- skenario persis
    # yang sebelumnya rawan lost-update (Temuan 3) & duplicate header (Temuan 1).
    journal.log_row(path, {"ticket": 1, "symbol": "XAUUSD", "executed": True, "profit": 0.0})

    N = 40
    errors = []

    def writer_thread():
        try:
            for i in range(2, N + 2):
                journal.log_row(path, {"ticket": i, "symbol": "XAUUSD", "executed": True, "profit": 0.0})
        except Exception as e:
            errors.append(e)

    def updater_thread():
        try:
            for _ in range(N):
                journal.update_trade(path, 1, {"profit": 1.0})
        except Exception as e:
            errors.append(e)

    t1 = threading.Thread(target=writer_thread)
    t2 = threading.Thread(target=updater_thread)
    t1.start(); t2.start()
    t1.join(); t2.join()

    assert not errors, errors
    history = journal.load_trade_history(path)
    tickets = sorted(t["ticket"] for t in history)
    expected = list(range(1, N + 2))
    assert tickets == expected, f"ADA BARIS HILANG! dapat {len(tickets)} dari {len(expected)} -- {set(expected) - set(tickets)}"

    with open(path, "r", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header_rows = [r for r in rows if r and r[0] == "ticket"]
    assert len(header_rows) == 1, f"ADA HEADER DUPLIKAT: {len(header_rows)}x -- file CSV rusak"

    print(f"PASS: Temuan 1&3 - {N*2} operasi log_row+update_trade konkuren, "
          f"0 baris hilang ({len(tickets)}/{len(expected)}), 0 header duplikat")


if __name__ == "__main__":
    test_finding5_new_fields_persisted()
    test_finding5_old_schema_auto_migrates()
    test_finding4_large_ticket_precision()
    test_finding2_cache_not_mutable_leak()
    test_finding1_3_concurrent_log_and_update_no_lost_writes()
    print("\nSEMUA TEST LULUS.")
