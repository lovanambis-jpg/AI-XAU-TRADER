"""
test_journal_sync_v2.py
========================================================================
Contract Test Suite ("Gold Standard") untuk journal_sync.py v4.0

Dibangun dari NOL berdasarkan pembacaan langsung journal_sync.py,
position_manager.py, dan config.py -- BUKAN dari test_journal_sync.py lama
(test lama hanya dipakai sebagai referensi konteks, beberapa asumsinya
sudah tidak berlaku untuk V4 -- lihat laporan audit).

FILOSOFI
--------
Test ini menguji BEHAVIOUR (data journal berubah benar, profit tidak
dobel, ticket baru tercatat, dst), bukan implementasi internal
(TIDAK ada assert_called_once() generik tanpa memeriksa isi argumennya).

Semua panggilan MT5 & journal di-mock. Tidak pernah menyentuh terminal
MT5 asli atau file CSV asli. Objek posisi/deal MT5 dibuat memakai
types.SimpleNamespace (BUKAN MagicMock) -- alasannya: MagicMock
otomatis membuat atribut apa pun yang diakses (termasuk atribut yang
sengaja TIDAK ada), sehingga getattr(obj, "x", default) tidak pernah
benar-benar jatuh ke default saat diuji dengan MagicMock. Ini adalah
"mock yang terlalu kuat" -- lihat laporan audit, item #3.

Konstanta MT5 (POSITION_TYPE_BUY, DEAL_ENTRY_OUT, DEAL_REASON_TP, dst)
SELALU dirujuk lewat journal_sync.mt5.<KONSTANTA> secara dinamis, bukan
angka hardcoded -- supaya suite ini otomatis benar terhadap package
MetaTrader5 ASLI yang terpasang di environment Anda, apa pun nilai
integer sesungguhnya.

STATUS "@unittest.expectedFailure"
-----------------------------------
Beberapa test ditandai @unittest.expectedFailure. Ini BUKAN test yang
salah tulis -- ini adalah kontrak perilaku yang SEHARUSNYA dipenuhi
modul untuk layak production, tapi terbukti SAAT INI belum dipenuhi
oleh journal_sync.py. Menjalankan seluruh suite akan menghasilkan
"OK (expected failures=N)" -- itu tandanya semua jaminan yang SUDAH
terpenuhi memang teruji hijau, dan N gap yang diketahui terlacak
eksplisit (bukan tersembunyi). Detail tiap temuan ada di laporan audit
terpisah (audit_journal_sync_v2.md), dan di docstring test terkait.
Jika suatu saat test @expectedFailure ini malah SUKSES, unittest akan
melaporkan "unexpected success" -- pertanda gap tsb sudah diperbaiki
dan decorator-nya boleh dicabut.

CATATAN PERBAIKAN P0 (sesi ini): TEMUAN AUDIT #2 (mass false-close saat
positions_get() gagal total) sudah diperbaiki di position_manager.py
(get_open_positions_or_none) & journal_sync.py (_get_mt5_positions_dict,
sync_all). Decorator @unittest.expectedFailure pada
test_extra_total_positions_fetch_failure_should_not_mass_close_open_trades
sudah dicabut -- test tsb sekarang PASS sungguhan. Dua expectedFailure
lain (TEMUAN #1 di TestBrokerHistoryEdgeCases, dan TEMUAN #3/P2 di
TestDealOrderingAssumption) TIDAK termasuk cakupan perbaikan sesi ini
dan tetap terbuka.

PETA KETERLACAKAN (requirement surat A-Z dari brief -> test)
--------------------------------------------------------------
 A  trade baru masuk journal            -> TestNewTradeDetection
 B  manual (magic=0) -> source=MANUAL   -> TestNewTradeDetection
 C  EA -> source=RECOVERED              -> TestNewTradeDetection
 D  restart, no duplicate               -> TestNewTradeDetection
 E  SL berubah -> update                -> TestPositionUpdates
 F  TP berubah -> update                -> TestPositionUpdates
 G  floating noise -> no update         -> TestPositionUpdates
 H  partial close, no double count      -> TestPartialClose
 I  partial close idempotent            -> TestPartialClose
 J  full close: close_time/exit/reason  -> TestFullClose
 K  history telat -> tidak corrupt      -> TestBrokerHistoryEdgeCases
    + recovery saat history muncul      -> TestBrokerHistoryEdgeCases (expectedFailure, TEMUAN #1)
 L  fallback history_deals_get(position=)-> TestBrokerHistoryEdgeCases
 M  history_deals_get() None -> no crash-> TestBrokerHistoryEdgeCases
 N  positions_get() None -> no crash    -> TestExternalCallResilience
 O  MT5 disconnect -> graceful          -> TestExternalCallResilience
 P  update_many dipakai jika tersedia   -> TestFlushFallbackMechanisms
 Q  fallback ke update_trade jika absen -> TestFlushFallbackMechanisms
 R  fallback ke update_trade jika gagal -> TestFlushFallbackMechanisms
 S  mutex mencegah race                 -> TestConcurrency
 T  100 posisi, tidak O(n^2)            -> TestPerformanceAndScale
 U  100 partial close, profit benar     -> TestPerformanceAndScale
 V  1000 deal history, tidak timeout    -> TestPerformanceAndScale
 W  1 baris journal corrupt, sisanya ok -> TestCorruptJournalData
 X  ticket hilang, belum ada history,
    tidak langsung dianggap rugi        -> TestBrokerHistoryEdgeCases
 Y  source awal dipertahankan           -> TestPositionUpdates
 Z  recovery offline 3 hari             -> TestEndToEndIntegration

Temuan tambahan (di luar A-Z, ditemukan saat audit) juga diberi test
eksplisit -- lihat TestExternalCallResilience (mass false-close) dan
TestDealOrderingAssumption (urutan deal non-kronologis).

CARA MENJALANKAN
-----------------
    python -m unittest test_journal_sync_v2 -v

Jalankan dari direktori project (tempat journal_sync.py, journal.py,
dan package MetaTrader5 asli bisa di-import).
========================================================================
"""

import time
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import journal_sync
from journal_sync import mt5  # HANYA dipakai untuk konstanta, tidak pernah di-hardcode


# ============================================================================
# Factories fixture -- SimpleNamespace, BUKAN MagicMock (lihat docstring modul)
# ============================================================================

def make_position(ticket=1001, identifier=None, symbol="XAUUSD", magic=777,
                   side="BUY", time_=None, price_open=2000.0, sl=1990.0,
                   tp=2020.0, volume=1.0, profit=0.0):
    """Merepresentasikan namedtuple posisi MT5 (TradePosition)."""
    return SimpleNamespace(
        ticket=ticket,
        identifier=identifier if identifier is not None else ticket,
        symbol=symbol,
        magic=magic,
        type=(mt5.POSITION_TYPE_BUY if side == "BUY" else mt5.POSITION_TYPE_SELL),
        time=time_ if time_ is not None else int(time.time()),
        price_open=price_open,
        sl=sl,
        tp=tp,
        volume=volume,
        profit=profit,
    )


def make_deal(ticket, position_id, entry, profit=0.0, commission=0.0, swap=0.0,
              reason=None, price=0.0, time_=None):
    """Merepresentasikan namedtuple deal MT5 (TradeDeal)."""
    return SimpleNamespace(
        ticket=ticket,
        position_id=position_id,
        entry=entry,
        profit=profit,
        commission=commission,
        swap=swap,
        reason=reason if reason is not None else mt5.DEAL_REASON_CLIENT,
        price=price,
        time=time_ if time_ is not None else int(time.time()),
    )


def make_journal_row(ticket, position_id=None, sl=1990.0, tp=2020.0, lot=1.0,
                      profit=0.0, commission=0.0, swap=0.0, last_deal_id=0,
                      executed=True, close_time=None, source="RECOVERED"):
    """Merepresentasikan satu baris journal.csv yang sudah di-parse jadi dict."""
    return {
        "ticket": ticket,
        "position_id": position_id if position_id is not None else ticket,
        "sl": sl,
        "tp": tp,
        "lot": lot,
        "profit": profit,
        "commission": commission,
        "swap": swap,
        "last_deal_id": last_deal_id,
        "executed": executed,
        "close_time": close_time,
        "source": source,
    }


class SyncTestCase(unittest.TestCase):
    """Base class bersama. Memastikan sync_lock SELALU dalam kondisi bersih
    sebelum & sesudah tiap test (lihat laporan audit #1: independensi test
    -- sync_lock adalah state module-level global/singleton, sehingga tanpa
    disiplin setUp/tearDown ini, urutan eksekusi test bisa saling
    mempengaruhi)."""

    def setUp(self):
        if journal_sync.sync_lock.locked():
            journal_sync.sync_lock.release()
        self.journal_path = "dummy_journal.csv"
        self.symbol = "XAUUSD"

    def tearDown(self):
        if journal_sync.sync_lock.locked():
            journal_sync.sync_lock.release()


# ============================================================================
# Helper murni: _is_true / _safe_float / _safe_int
# ============================================================================

class TestPureHelpers(SyncTestCase):
    def test_is_true_accepts_various_truthy_representations(self):
        for v in [True, 1, "1", "true", "True", "TRUE", "yes", "Yes"]:
            self.assertTrue(journal_sync._is_true(v), f"{v!r} seharusnya True")
        for v in [False, 0, "0", "false", "no", "", None]:
            self.assertFalse(journal_sync._is_true(v), f"{v!r} seharusnya False")

    def test_safe_float_handles_none_nan_and_invalid_strings(self):
        self.assertEqual(journal_sync._safe_float(None), 0.0)
        self.assertEqual(journal_sync._safe_float("abc"), 0.0)
        self.assertEqual(journal_sync._safe_float(float("nan")), 0.0)
        self.assertEqual(journal_sync._safe_float("12.5"), 12.5)

    def test_safe_int_handles_none_and_invalid_strings(self):
        self.assertEqual(journal_sync._safe_int(None), 0)
        self.assertEqual(journal_sync._safe_int("abc"), 0)
        self.assertEqual(journal_sync._safe_int("42"), 42)
        self.assertEqual(journal_sync._safe_int(42.9), 42)


# ============================================================================
# Pemetaan alasan deal (_build_deal_reason_map / _map_deal_reason)
# ============================================================================

class TestDealReasonMapping(SyncTestCase):
    def test_known_reason_codes_map_to_human_readable_labels(self):
        self.assertEqual(journal_sync._map_deal_reason(mt5.DEAL_REASON_TP), "TP")
        self.assertEqual(journal_sync._map_deal_reason(mt5.DEAL_REASON_SL), "SL")
        self.assertEqual(journal_sync._map_deal_reason(mt5.DEAL_REASON_CLIENT), "Manual")

    def test_unknown_reason_code_does_not_crash_and_is_labeled_explicitly(self):
        result = journal_sync._map_deal_reason(9999)
        self.assertEqual(result, "Unknown (9999)")

    def test_missing_mt5_constant_on_broker_build_does_not_break_map_builder(self):
        """Sebagian build MT5 di sebagian broker mungkin tidak punya semua
        konstanta DEAL_REASON_* (mis. MOBILE/WEB versi lama).
        _build_deal_reason_map() harus tetap aman (pakai getattr default None)."""
        fake_mt5_missing_web_mobile = SimpleNamespace(
            DEAL_REASON_CLIENT=0, DEAL_REASON_EXPERT=3, DEAL_REASON_SL=4,
            DEAL_REASON_TP=5, DEAL_REASON_SO=6, DEAL_REASON_ROLLOVER=7,
        )
        with patch.object(journal_sync, "mt5", fake_mt5_missing_web_mobile):
            mapping = journal_sync._build_deal_reason_map()
        self.assertEqual(mapping[5], "TP")
        self.assertNotIn(1, mapping)  # tidak ada entry utk MOBILE karena atributnya absen


# ============================================================================
# A, B, C, D -- sync_open_positions()
# ============================================================================

class TestNewTradeDetection(SyncTestCase):
    def test_A_new_trade_found_is_inserted_into_journal(self):
        pos = make_position(ticket=555, magic=777)
        batch_inserts = []
        journal_sync.sync_open_positions({555: pos}, {}, batch_inserts)

        self.assertEqual(len(batch_inserts), 1)
        row = batch_inserts[0]
        self.assertEqual(row["ticket"], 555)
        self.assertEqual(row["symbol"], "XAUUSD")
        self.assertTrue(row["executed"])
        self.assertIsNone(row["close_time"])
        self.assertEqual(row["entry"], 2000.0)

    def test_B_manual_trade_magic_zero_gets_source_manual(self):
        pos = make_position(ticket=556, magic=0)
        batch_inserts = []
        journal_sync.sync_open_positions({556: pos}, {}, batch_inserts)

        self.assertEqual(batch_inserts[0]["source"], "MANUAL")
        self.assertEqual(batch_inserts[0]["magic"], 0)
        self.assertEqual(batch_inserts[0]["confidence"], 0.0)

    def test_C_ea_trade_nonzero_magic_gets_source_recovered(self):
        pos = make_position(ticket=557, magic=777)
        batch_inserts = []
        journal_sync.sync_open_positions({557: pos}, {}, batch_inserts)

        self.assertEqual(batch_inserts[0]["source"], "RECOVERED")

    def test_D_restart_with_already_tracked_ticket_creates_no_duplicate(self):
        pos = make_position(ticket=558)
        journal_open = {558: make_journal_row(558)}
        batch_inserts = []
        journal_sync.sync_open_positions({558: pos}, journal_open, batch_inserts)

        self.assertEqual(batch_inserts, [])

    def test_D_restart_across_many_cycles_still_no_duplicate(self):
        pos = make_position(ticket=559)
        journal_open = {559: make_journal_row(559)}
        batch_inserts = []
        for _ in range(5):
            journal_sync.sync_open_positions({559: pos}, journal_open, batch_inserts)

        self.assertEqual(batch_inserts, [])


# ============================================================================
# E, F, G, Y -- sync_position_updates() (SL/TP/debounce/imutabilitas source)
# ============================================================================

class TestPositionUpdates(SyncTestCase):
    def test_E_sl_change_detected_and_updated(self):
        pos = make_position(ticket=100, sl=1985.0, tp=2020.0, volume=1.0)
        j = {100: make_journal_row(100, sl=1990.0, tp=2020.0, lot=1.0)}
        updates = {}
        journal_sync.sync_position_updates({100: pos}, j, updates)
        self.assertEqual(updates[100], {"sl": 1985.0})

    def test_F_tp_change_detected_and_updated(self):
        pos = make_position(ticket=101, sl=1990.0, tp=2050.0, volume=1.0)
        j = {101: make_journal_row(101, sl=1990.0, tp=2020.0, lot=1.0)}
        updates = {}
        journal_sync.sync_position_updates({101: pos}, j, updates)
        self.assertEqual(updates[101], {"tp": 2050.0})

    def test_E_and_F_both_sl_and_tp_change_together(self):
        pos = make_position(ticket=102, sl=1980.0, tp=2060.0, volume=1.0)
        j = {102: make_journal_row(102, sl=1990.0, tp=2020.0, lot=1.0)}
        updates = {}
        journal_sync.sync_position_updates({102: pos}, j, updates)
        self.assertEqual(updates[102], {"sl": 1980.0, "tp": 2060.0})

    def test_G_floating_point_noise_below_tolerance_is_not_an_update(self):
        pos = make_position(ticket=103, sl=1990.0000002, tp=2020.0, volume=1.0)
        j = {103: make_journal_row(103, sl=1990.0000001, tp=2020.0, lot=1.0)}
        updates = {}
        journal_sync.sync_position_updates({103: pos}, j, updates)
        self.assertNotIn(103, updates)

    def test_G_noise_repeated_over_many_cycles_never_triggers_update(self):
        pos = make_position(ticket=104, sl=1990.0000003, tp=2020.0, volume=1.0)
        j = {104: make_journal_row(104, sl=1990.0000001, tp=2020.0, lot=1.0)}
        for _ in range(10):
            updates = {}
            journal_sync.sync_position_updates({104: pos}, j, updates)
            self.assertNotIn(104, updates)

    def test_Y_source_field_is_never_touched_by_position_updates(self):
        """Trade tercatat MANUAL harus mempertahankan source aslinya walau
        SL/TP-nya berubah di MT5 (source hanya ditentukan sekali, saat insert
        di sync_open_positions)."""
        pos = make_position(ticket=105, sl=1970.0, tp=2020.0, volume=1.0, magic=999)
        j = {105: make_journal_row(105, sl=1990.0, tp=2020.0, lot=1.0, source="MANUAL")}
        updates = {}
        journal_sync.sync_position_updates({105: pos}, j, updates)
        self.assertNotIn("source", updates[105])
        self.assertNotIn("magic", updates[105])
        self.assertNotIn("comment", updates[105])


# ============================================================================
# H, I -- Partial close & idempotency (KUNCI perbedaan filosofi V3 -> V4)
# ============================================================================

class TestPartialClose(SyncTestCase):
    def test_H_partial_close_recomputes_total_profit_not_incremental(self):
        """KUNCI V4: profit dihitung ULANG dari total seluruh deal OUT milik
        position_id, BUKAN ditambah dari nilai lama journal (50.0 di journal
        harus diabaikan sepenuhnya, bukan dijumlahkan jadi 75.0 seperti pada
        asumsi test lama/V3)."""
        pos = make_position(ticket=200, volume=0.5)  # dari 1.0 -> 0.5
        j = {200: make_journal_row(200, position_id=9200, lot=1.0, profit=50.0, last_deal_id=10)}
        deal = make_deal(ticket=11, position_id=9200, entry=mt5.DEAL_ENTRY_OUT, profit=25.0)

        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(deal,)):
            journal_sync.sync_position_updates({200: pos}, j, updates)

        self.assertEqual(updates[200]["lot"], 0.5)
        self.assertEqual(updates[200]["profit"], 25.0)  # BUKAN 50 + 25
        self.assertEqual(updates[200]["last_deal_id"], 11)

    def test_H_partial_close_aggregates_multiple_out_deals_and_ignores_in_deals(self):
        pos = make_position(ticket=201, volume=0.3)
        j = {201: make_journal_row(201, position_id=9201, lot=1.0, profit=0.0, last_deal_id=0)}
        deal_in = make_deal(ticket=20, position_id=9201, entry=mt5.DEAL_ENTRY_IN, profit=0.0)
        deal_out1 = make_deal(ticket=21, position_id=9201, entry=mt5.DEAL_ENTRY_OUT,
                               profit=10.0, commission=-1.0, swap=-0.5)
        deal_out2 = make_deal(ticket=22, position_id=9201, entry=mt5.DEAL_ENTRY_OUT,
                               profit=15.0, commission=-1.0, swap=-0.5)

        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get",
                           return_value=(deal_in, deal_out1, deal_out2)):
            journal_sync.sync_position_updates({201: pos}, j, updates)

        self.assertAlmostEqual(updates[201]["profit"], 25.0)
        self.assertAlmostEqual(updates[201]["commission"], -2.0)
        self.assertAlmostEqual(updates[201]["swap"], -1.0)
        self.assertEqual(updates[201]["last_deal_id"], 22)

    def test_I_aggregate_position_deals_is_pure_and_idempotent(self):
        """Idempotency wajib di level fungsi aggregasi itu sendiri: dipanggil
        berkali-kali dengan data deal yang SAMA harus menghasilkan angka
        yang identik persis."""
        position_id = 9202
        deal = make_deal(ticket=31, position_id=position_id, entry=mt5.DEAL_ENTRY_OUT, profit=40.0)

        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(deal,)):
            result1, max_id1, _ = journal_sync._aggregate_position_deals(position_id)
            result2, max_id2, _ = journal_sync._aggregate_position_deals(position_id)
            result3, max_id3, _ = journal_sync._aggregate_position_deals(position_id)

        self.assertEqual(result1, result2)
        self.assertEqual(result2, result3)
        self.assertEqual(result1["profit"], 40.0)
        self.assertEqual(max_id1, max_id2)
        self.assertEqual(max_id2, max_id3)

    def test_I_partial_close_called_repeatedly_with_settled_state_triggers_no_further_update(self):
        """Level lebih tinggi: begitu journal 'sudah menyerap' hasil partial
        close (lot & last_deal_id sudah sinkron dgn MT5), sync_all berikutnya
        TIDAK BOLEH menulis ulang -- tidak ada disk I/O yang tidak perlu."""
        pos = make_position(ticket=202, volume=0.5)
        deal = make_deal(ticket=41, position_id=9203, entry=mt5.DEAL_ENTRY_OUT, profit=25.0)

        j_before = {202: make_journal_row(202, position_id=9203, lot=1.0, profit=0.0, last_deal_id=0)}
        updates1 = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(deal,)):
            journal_sync.sync_position_updates({202: pos}, j_before, updates1)
        self.assertEqual(updates1[202]["profit"], 25.0)

        j_after = {202: make_journal_row(202, position_id=9203, lot=0.5, profit=25.0, last_deal_id=41)}
        updates2 = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(deal,)):
            journal_sync.sync_position_updates({202: pos}, j_after, updates2)
        self.assertNotIn(202, updates2)


# ============================================================================
# J -- Full close (sync_closed_positions, happy path)
# ============================================================================

class TestFullClose(SyncTestCase):
    def test_J_full_close_records_close_time_exit_price_and_reason(self):
        j = {300: make_journal_row(300, position_id=9300, profit=0.0, last_deal_id=0)}
        out_deal = make_deal(ticket=51, position_id=9300, entry=mt5.DEAL_ENTRY_OUT,
                              profit=100.0, commission=-2.0, price=2050.0,
                              reason=mt5.DEAL_REASON_TP)

        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(out_deal,)), \
             patch.object(journal_sync.mt5, "account_info", return_value=None):
            journal_sync.sync_closed_positions({}, j, updates)

        u = updates[300]
        self.assertIn("close_time", u)
        self.assertEqual(u["exit"], 2050.0)
        self.assertEqual(u["exit_reason"], "TP")
        self.assertEqual(u["profit"], 100.0)
        self.assertEqual(u["last_deal_id"], 51)

    def test_J_full_close_merges_account_snapshot_when_available(self):
        j = {301: make_journal_row(301, position_id=9301)}
        out_deal = make_deal(ticket=52, position_id=9301, entry=mt5.DEAL_ENTRY_OUT_BY, profit=10.0)
        acc = SimpleNamespace(balance=10500.0, equity=10480.0)

        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(out_deal,)), \
             patch.object(journal_sync.mt5, "account_info", return_value=acc):
            journal_sync.sync_closed_positions({}, j, updates)

        self.assertEqual(updates[301]["balance"], 10500.0)
        self.assertEqual(updates[301]["equity"], 10480.0)

    def test_J_out_by_entry_type_also_recognized_as_closing_deal(self):
        """DEAL_ENTRY_OUT_BY (posisi ditutup lewat mekanisme 'close by') juga
        harus dianggap deal penutup, bukan hanya DEAL_ENTRY_OUT biasa."""
        j = {302: make_journal_row(302, position_id=9302)}
        out_by_deal = make_deal(ticket=53, position_id=9302, entry=mt5.DEAL_ENTRY_OUT_BY,
                                 profit=5.0, price=1999.0)
        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(out_by_deal,)), \
             patch.object(journal_sync.mt5, "account_info", return_value=None):
            journal_sync.sync_closed_positions({}, j, updates)

        self.assertEqual(updates[302]["exit"], 1999.0)


# ============================================================================
# K, L, M, X -- Edge case history broker
# ============================================================================

class TestBrokerHistoryEdgeCases(SyncTestCase):
    def test_K_broker_delayed_history_does_not_corrupt_trade(self):
        j = {400: make_journal_row(400, position_id=9400, profit=0.0, last_deal_id=0)}
        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=None), \
             patch.object(journal_sync.mt5, "account_info", return_value=None):
            journal_sync.sync_closed_positions({}, j, updates)

        u = updates[400]
        self.assertEqual(u["profit"], 0.0)
        self.assertNotIn("exit", u)
        self.assertEqual(u["exit_reason"], "Unknown (pending history)")
        self.assertIn("close_time", u)  # difinalisasi, bukan exception/crash

    @unittest.expectedFailure
    def test_K_trade_should_auto_recover_once_history_becomes_available(self):
        """
        TEMUAN AUDIT #1 (Prioritas Tinggi / P1): begitu sync_closed_positions
        menetapkan close_time (walau hanya placeholder saat history belum
        ada -- lihat test di atas), tiket tsb akan DIKELUARKAN secara PERMANEN
        dari journal_open_trades pada siklus berikutnya, karena
        _get_journal_open_trades() mensyaratkan close_time kosong sebagai
        syarat "open". Akibatnya sync_closed_positions() tidak pernah
        menyentuh tiket ini lagi, walau history broker akhirnya muncul.

        Test ini menuliskan KONTRAK yang diminta brief ("harus recovery saat
        history muncul") dan sengaja GAGAL terhadap kode saat ini supaya gap
        ini reproducible & terlacak, bukan tersembunyi. Detail & rekomendasi
        di laporan audit.
        """
        journal_path = "dummy.csv"
        position_id = 9401

        # --- Siklus 1: history belum ada, trade difinalisasi sbg 'pending' ---
        j_cycle1 = {401: make_journal_row(401, position_id=position_id, profit=0.0, last_deal_id=0)}
        updates1 = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=None), \
             patch.object(journal_sync.mt5, "account_info", return_value=None):
            journal_sync.sync_closed_positions({}, j_cycle1, updates1)
        persisted_row = {**j_cycle1[401], **updates1[401]}
        self.assertTrue(str(persisted_row["close_time"]).strip())  # sudah "closed" di CSV

        # --- Siklus 2: history AKHIRNYA muncul di broker, bot sync lagi ---
        real_out_deal = make_deal(ticket=61, position_id=position_id,
                                   entry=mt5.DEAL_ENTRY_OUT, profit=88.0, price=2011.0,
                                   reason=mt5.DEAL_REASON_TP)

        with patch.object(journal_sync.journal, "load_trade_history",
                           return_value=[persisted_row], create=True):
            reread_open_trades = journal_sync._get_journal_open_trades(journal_path)

        # Buktikan akar masalahnya secara eksplisit: tiket sudah tidak "open" lagi
        self.assertNotIn(401, reread_open_trades)

        updates2 = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=(real_out_deal,)), \
             patch.object(journal_sync.mt5, "account_info", return_value=None):
            journal_sync.sync_closed_positions({}, reread_open_trades, updates2)

        # KONTRAK YANG DIHARAPKAN (saat ini gagal): profit final harus
        # terkoreksi ke nilai riil begitu history tersedia.
        self.assertIn(401, updates2)
        self.assertEqual(updates2[401]["profit"], 88.0)
        self.assertEqual(updates2[401]["exit_reason"], "TP")

    def test_L_history_get_by_position_kwarg_unsupported_falls_back_to_range_query(self):
        position_id = 9500
        target_deal = make_deal(ticket=70, position_id=position_id, entry=mt5.DEAL_ENTRY_OUT, profit=33.0)
        other_position_deal = make_deal(ticket=71, position_id=9999, entry=mt5.DEAL_ENTRY_OUT, profit=999.0)

        def fake_history(*args, **kwargs):
            if "position" in kwargs:
                return None  # broker ini tidak mendukung query by-position
            return (target_deal, other_position_deal)  # fallback: query rentang waktu

        with patch.object(journal_sync.mt5, "history_deals_get", side_effect=fake_history):
            deals = journal_sync._history_deals_for_position(position_id)

        self.assertEqual(len(deals), 1)
        self.assertEqual(deals[0].ticket, 70)  # deal posisi lain (9999) harus tersaring manual

    def test_M_history_deals_get_returns_none_does_not_crash(self):
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=None):
            deals = journal_sync._history_deals_for_position(9600)
            aggregated, max_id, out_deal = journal_sync._aggregate_position_deals(9600)

        self.assertEqual(deals, ())
        self.assertEqual(aggregated, {"profit": 0.0, "commission": 0.0, "swap": 0.0})
        self.assertEqual(max_id, 0)
        self.assertIsNone(out_deal)

    def test_X_missing_ticket_without_history_is_not_immediately_treated_as_loss(self):
        """profit HARUS 0.0 (placeholder eksplisit menandakan 'belum diketahui'),
        BUKAN angka negatif yang difabrikasi seolah trade tsb pasti rugi."""
        j = {700: make_journal_row(700, position_id=9700, profit=0.0, last_deal_id=0)}
        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=None), \
             patch.object(journal_sync.mt5, "account_info", return_value=None):
            journal_sync.sync_closed_positions({}, j, updates)

        self.assertEqual(updates[700]["profit"], 0.0)
        self.assertGreaterEqual(updates[700]["profit"], 0.0)


# ============================================================================
# Temuan tambahan: asumsi urutan deal dari broker (out_deal selection)
# ============================================================================

class TestDealOrderingAssumption(SyncTestCase):
    def test_out_deal_selection_works_when_deals_are_chronologically_ordered(self):
        """Happy path -- ini yang bekerja benar HARI INI, selama broker
        mengembalikan deal terurut kronologis (asumsi umum & wajar)."""
        older_out = make_deal(ticket=1, position_id=6001, entry=mt5.DEAL_ENTRY_OUT,
                               profit=5.0, price=2000.0, time_=1000)
        newer_out = make_deal(ticket=2, position_id=6001, entry=mt5.DEAL_ENTRY_OUT,
                               profit=8.0, price=2010.0, time_=2000)
        with patch.object(journal_sync.mt5, "history_deals_get",
                           return_value=(older_out, newer_out)):
            _, _, out_deal = journal_sync._aggregate_position_deals(6001)

        self.assertEqual(out_deal.price, 2010.0)

    @unittest.expectedFailure
    def test_extra_out_deal_selection_should_be_based_on_deal_time_not_api_return_order(self):
        """
        TEMUAN AUDIT #3 (Menengah / P2): _aggregate_position_deals memilih
        out_deal final dengan next(reversed(deals)) -- yaitu elemen TERAKHIR
        pada urutan tuple hasil history_deals_get(), bukan berdasarkan field
        `time` pada datanya sendiri. Kode mengasumsikan broker SELALU
        mengembalikan deal terurut kronologis ascending. Asumsi ini tidak
        divalidasi eksplisit di kode maupun didokumentasikan sbg requirement
        dari broker.

        Test ini membuktikan: jika deal OUT yang lebih baru muncul lebih
        dulu pada tuple (urutan tidak kronologis), fungsi salah memilih deal
        yang lebih lama sebagai exit price/reason final -- padahal profit
        AGGREGATE (total) tetap benar karena itu dijumlah, bukan dipilih.
        Risikonya spesifik pada `exit` price & `exit_reason` yang tercatat
        di journal untuk full close.
        """
        older_out = make_deal(ticket=1, position_id=6000, entry=mt5.DEAL_ENTRY_OUT,
                               profit=5.0, price=2000.0, time_=1000, reason=mt5.DEAL_REASON_SL)
        newer_out = make_deal(ticket=2, position_id=6000, entry=mt5.DEAL_ENTRY_OUT,
                               profit=8.0, price=2010.0, time_=2000, reason=mt5.DEAL_REASON_TP)
        deals_out_of_order = (newer_out, older_out)  # sengaja dibalik dari kronologis

        with patch.object(journal_sync.mt5, "history_deals_get", return_value=deals_out_of_order):
            _, _, out_deal = journal_sync._aggregate_position_deals(6000)

        self.assertEqual(out_deal.price, 2010.0)  # harus deal PALING BARU (time=2000)


# ============================================================================
# N, O -- Ketahanan terhadap kegagalan API eksternal
# ============================================================================

class TestExternalCallResilience(SyncTestCase):
    def test_N_positions_get_failure_returns_none_not_crash(self):
        """PASCA-FIX: kegagalan (exception) pada get_open_positions_or_none()
        harus menghasilkan None (sinyal 'gagal, skip siklus'), BUKAN {} seperti
        kontrak lama yang menyamakan 'gagal' dengan 'memang kosong'."""
        with patch.object(journal_sync.position_manager, "get_open_positions_or_none",
                           side_effect=Exception("IPC error")):
            result = journal_sync._get_mt5_positions_dict("XAUUSD")
        self.assertIsNone(result)

    def test_O_full_mt5_disconnect_is_graceful_at_sync_all_level(self):
        with patch.object(journal_sync, "_get_mt5_positions_dict",
                           side_effect=Exception("MT5 IPC Disconnected")):
            try:
                journal_sync.sync_all(self.journal_path, self.symbol)
            except Exception:
                self.fail("sync_all() membocorkan exception saat MT5 disconnect total")
        self.assertFalse(journal_sync.sync_lock.locked())

    def test_O_lock_is_released_even_when_an_unexpected_error_occurs_mid_cycle(self):
        with patch.object(journal_sync, "_get_journal_open_trades",
                           side_effect=RuntimeError("boom")), \
             patch.object(journal_sync, "_get_mt5_positions_dict", return_value={}):
            journal_sync.sync_all(self.journal_path, self.symbol)
        self.assertFalse(journal_sync.sync_lock.locked())

        # Siklus berikutnya harus tetap berjalan normal (tidak deadlock/nyangkut)
        with patch.object(journal_sync, "_get_mt5_positions_dict", return_value={}) as m, \
             patch.object(journal_sync, "_get_journal_open_trades", return_value={}):
            journal_sync.sync_all(self.journal_path, self.symbol)
            m.assert_called_once()

    def test_extra_total_positions_fetch_failure_should_not_mass_close_open_trades(self):
        """
        TEMUAN AUDIT #2 (KRITIS / P0, di luar daftar A-Z asli -- ditemukan
        saat audit): SEBELUM PERBAIKAN, _get_mt5_positions_dict() TIDAK BISA
        membedakan "benar-benar tidak ada posisi terbuka" dari "positions_get()
        gagal total / MT5 disconnect" -- keduanya sama-sama menghasilkan {}.

        Akibatnya: kalau MT5 API gagal total di satu siklus, sync_closed_
        positions() akan menganggap SEMUA trade yang sedang open di journal
        sebagai "sudah ditutup broker", lalu memfinalisasi SEMUANYA dengan
        profit=0.0 & exit_reason='Unknown (pending history)' -- padahal
        posisi-posisi itu MASIH BENAR-BENAR TERBUKA di akun live. Ini BUKAN
        crash, tapi silent data corruption yang jauh lebih berbahaya (tidak
        ada exception/alarm apa pun yang keluar).

        SETELAH PERBAIKAN: _get_mt5_positions_dict() mengembalikan None
        (BUKAN {}) saat MT5 gagal total, dan sync_all() wajib skip SELURUH
        siklus begitu menerima None -- journal tidak boleh disentuh sama
        sekali, bahkan tidak boleh dibaca (_get_journal_open_trades tidak
        boleh terpanggil), sebelum sempat mencapai logika mass-close.
        """
        mock_journal = MagicMock(spec=["log_row", "update_many", "update_trade", "load_trade_history"])

        with patch.object(journal_sync, "_get_mt5_positions_dict", return_value=None) as mock_fetch, \
             patch.object(journal_sync, "_get_journal_open_trades") as mock_journal_read, \
             patch.object(journal_sync, "journal", mock_journal):
            journal_sync.sync_all(self.journal_path, self.symbol)

        mock_fetch.assert_called_once()
        mock_journal_read.assert_not_called()  # journal tidak boleh dibaca sama sekali
        mock_journal.update_many.assert_not_called()
        mock_journal.update_trade.assert_not_called()
        mock_journal.log_row.assert_not_called()
        self.assertFalse(journal_sync.sync_lock.locked())  # lock tetap terlepas normal


# ============================================================================
# Kebijakan retry pada _safe_call (temuan tambahan, audit item #9)
# ============================================================================

class TestRetryPolicy(SyncTestCase):
    def test_history_deals_get_retries_once_on_transient_failure(self):
        attempts = {"count": 0}

        def flaky(*args, **kwargs):
            attempts["count"] += 1
            if attempts["count"] == 1:
                raise Exception("transient network blip")
            return (make_deal(ticket=1, position_id=7000, entry=mt5.DEAL_ENTRY_OUT, profit=1.0),)

        with patch.object(journal_sync.mt5, "history_deals_get", side_effect=flaky), \
             patch.object(journal_sync.time, "sleep", return_value=None):  # jangan benar2 nunggu
            deals = journal_sync._history_deals_for_position(7000)

        self.assertEqual(attempts["count"], 2)  # 1 percobaan awal + 1 retry
        self.assertEqual(len(deals), 1)

    def test_positions_fetch_has_no_retry_by_default(self):
        """KEPUTUSAN DESAIN (sesi perbaikan P0, lihat Decision Log): berbeda
        dengan history_deals_get (retry=1 via _DEFAULT_RETRIES),
        get_open_positions_or_none() dipanggil lewat _safe_call dengan
        retries=0 (default) -- SENGAJA tidak diberi retry pada patch P0 ini.
        Satu kegagalan transient langsung menghasilkan None -> sync_all()
        skip siklus, tanpa percobaan ulang. Ini BUKAN lagi gap yang perlu
        diperbaiki (dulu: audit item #9) -- ini kebijakan yang dipilih sadar
        demi kesederhanaan & dependency minimal untuk P0 ini."""
        attempts = {"count": 0}

        def flaky(*args, **kwargs):
            attempts["count"] += 1
            raise Exception("transient network blip")

        with patch.object(journal_sync.position_manager, "get_open_positions_or_none", side_effect=flaky):
            result = journal_sync._get_mt5_positions_dict("XAUUSD")

        self.assertEqual(attempts["count"], 1)  # TIDAK ada retry (disengaja)
        self.assertIsNone(result)


# ============================================================================
# P, Q, R -- _flush_updates() fallback update_many -> update_trade
# ============================================================================

class TestFlushFallbackMechanisms(SyncTestCase):
    def test_P_update_many_is_used_when_available(self):
        mock_journal = MagicMock(spec=["update_many", "update_trade", "log_row", "load_trade_history"])
        batch = {900: {"sl": 1980.0}, 901: {"tp": 2040.0}}
        with patch.object(journal_sync, "journal", mock_journal):
            journal_sync._flush_updates(self.journal_path, batch)

        mock_journal.update_many.assert_called_once_with(self.journal_path, batch)
        mock_journal.update_trade.assert_not_called()

    def test_Q_falls_back_to_update_trade_when_update_many_not_available(self):
        mock_journal = MagicMock(spec=["update_trade", "log_row", "load_trade_history"])
        batch = {902: {"sl": 1980.0}, 903: {"tp": 2040.0}}
        with patch.object(journal_sync, "journal", mock_journal):
            journal_sync._flush_updates(self.journal_path, batch)

        self.assertEqual(mock_journal.update_trade.call_count, 2)
        mock_journal.update_trade.assert_any_call(self.journal_path, 902, {"sl": 1980.0})
        mock_journal.update_trade.assert_any_call(self.journal_path, 903, {"tp": 2040.0})

    def test_R_falls_back_to_update_trade_when_update_many_raises(self):
        mock_journal = MagicMock(spec=["update_many", "update_trade", "log_row", "load_trade_history"])
        mock_journal.update_many.side_effect = Exception("disk full")
        batch = {904: {"sl": 1975.0}}
        with patch.object(journal_sync, "journal", mock_journal):
            journal_sync._flush_updates(self.journal_path, batch)

        mock_journal.update_many.assert_called_once()
        mock_journal.update_trade.assert_called_once_with(self.journal_path, 904, {"sl": 1975.0})

    def test_R_one_ticket_failing_in_fallback_loop_does_not_block_others(self):
        mock_journal = MagicMock(spec=["update_trade", "log_row", "load_trade_history"])

        def flaky_update(path, ticket, updates):
            if ticket == 905:
                raise Exception("row locked")

        mock_journal.update_trade.side_effect = flaky_update
        batch = {905: {"sl": 1.0}, 906: {"sl": 2.0}}
        with patch.object(journal_sync, "journal", mock_journal):
            journal_sync._flush_updates(self.journal_path, batch)  # tidak boleh raise

        mock_journal.update_trade.assert_any_call(self.journal_path, 906, {"sl": 2.0})


# ============================================================================
# W -- Baris journal corrupt
# ============================================================================

class TestCorruptJournalData(SyncTestCase):
    def test_W_one_corrupt_row_does_not_break_parsing_of_other_rows(self):
        healthy_row_1 = make_journal_row(1000, close_time=None)
        corrupt_row_bad_ticket_type = {"ticket": "not-a-number", "executed": True, "close_time": None}
        corrupt_row_none = None
        healthy_row_2 = make_journal_row(1001, close_time=None)

        rows = [healthy_row_1, corrupt_row_bad_ticket_type, corrupt_row_none, healthy_row_2]
        with patch.object(journal_sync.journal, "load_trade_history", return_value=rows, create=True):
            open_trades = journal_sync._get_journal_open_trades(self.journal_path)

        self.assertEqual(set(open_trades.keys()), {1000, 1001})

    def test_W_corrupt_row_does_not_prevent_sync_open_positions_from_processing_healthy_tickets(self):
        pos_new = make_position(ticket=1002)
        pos_existing = make_position(ticket=1003)
        journal_open = {1003: make_journal_row(1003)}  # baris sehat, sudah tercatat
        batch_inserts = []
        journal_sync.sync_open_positions({1002: pos_new, 1003: pos_existing}, journal_open, batch_inserts)

        self.assertEqual(len(batch_inserts), 1)
        self.assertEqual(batch_inserts[0]["ticket"], 1002)


# ============================================================================
# T, U, V -- Performa & skala
# ============================================================================

class TestPerformanceAndScale(SyncTestCase):
    def test_T_100_new_positions_all_inserted_quickly(self):
        n = 100
        positions = {i: make_position(ticket=i, sl=1990.0 + i, tp=2020.0) for i in range(1, n + 1)}
        batch_inserts = []

        start = time.perf_counter()
        journal_sync.sync_open_positions(positions, {}, batch_inserts)
        elapsed = time.perf_counter() - start

        self.assertEqual(len(batch_inserts), n)
        # Bound generous -- sanity guard, BUKAN benchmark presisi (lihat
        # laporan audit item T: pembuktian utama linearitas ada di test
        # call-count di bawah, bukan wall-clock semata).
        self.assertLess(elapsed, 2.0)

    def test_T_100_partial_closes_call_history_lookup_exactly_once_each_not_quadratic(self):
        """Bukti O(n): jumlah pemanggilan history_deals_get harus PERSIS
        sama dengan jumlah posisi yang partial-close (linear), bukan n^2."""
        n = 100
        positions, journal_open = {}, {}
        for i in range(1, n + 1):
            positions[i] = make_position(ticket=i, volume=0.5)  # semua partial close
            journal_open[i] = make_journal_row(i, position_id=90000 + i, lot=1.0, last_deal_id=0)

        def fake_history(*args, position=None, **kwargs):
            deal = make_deal(ticket=position, position_id=position, entry=mt5.DEAL_ENTRY_OUT, profit=1.0)
            return (deal,)

        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", side_effect=fake_history) as mock_hist:
            journal_sync.sync_position_updates(positions, journal_open, updates)

        self.assertEqual(mock_hist.call_count, n)
        self.assertEqual(len(updates), n)

    def test_U_100_partial_closes_each_computes_correct_isolated_profit(self):
        """Profit unik per posisi supaya kebocoran data antar-tiket ketahuan."""
        n = 100
        positions, journal_open = {}, {}
        for i in range(1, n + 1):
            positions[i] = make_position(ticket=i, volume=0.4)
            journal_open[i] = make_journal_row(i, position_id=90000 + i, lot=1.0, last_deal_id=0)

        def fake_history(*args, position=None, **kwargs):
            deal = make_deal(ticket=position, position_id=position,
                              entry=mt5.DEAL_ENTRY_OUT, profit=float(position))
            return (deal,)

        updates = {}
        with patch.object(journal_sync.mt5, "history_deals_get", side_effect=fake_history):
            journal_sync.sync_position_updates(positions, journal_open, updates)

        for i in range(1, n + 1):
            self.assertEqual(updates[i]["profit"], float(90000 + i))

    def test_V_1000_deal_history_aggregates_correctly_without_timeout(self):
        deals = tuple(
            make_deal(ticket=i, position_id=5000, entry=mt5.DEAL_ENTRY_OUT, profit=1.0)
            for i in range(1, 1001)
        )
        with patch.object(journal_sync.mt5, "history_deals_get", return_value=deals):
            start = time.perf_counter()
            aggregated, max_id, _ = journal_sync._aggregate_position_deals(5000)
            elapsed = time.perf_counter() - start

        self.assertEqual(aggregated["profit"], 1000.0)
        self.assertEqual(max_id, 1000)
        self.assertLess(elapsed, 2.0)


# ============================================================================
# S -- Mutex / concurrency (thread SUNGGUHAN, bukan cuma manual acquire)
# ============================================================================

class TestConcurrency(SyncTestCase):
    def test_S_mutex_blocks_concurrent_sync_all_calls(self):
        entered = threading.Event()
        release_first = threading.Event()
        call_log = []

        def slow_positions(symbol):
            call_log.append("thread1-inside-lock")
            entered.set()
            release_first.wait(timeout=5)
            return {}

        with patch.object(journal_sync, "_get_mt5_positions_dict", side_effect=slow_positions), \
             patch.object(journal_sync, "_get_journal_open_trades", return_value={}):
            t1 = threading.Thread(target=journal_sync.sync_all, args=(self.journal_path, self.symbol))
            t1.start()
            self.assertTrue(entered.wait(timeout=5), "Thread pertama tidak kunjung masuk critical section")

            with patch.object(journal_sync, "_get_mt5_positions_dict") as mock_second:
                journal_sync.sync_all(self.journal_path, self.symbol)  # dipanggil dari main thread
                mock_second.assert_not_called()  # siklus kedua HARUS di-skip, bukan menunggu

            release_first.set()
            t1.join(timeout=5)

        self.assertEqual(call_log, ["thread1-inside-lock"])
        self.assertFalse(journal_sync.sync_lock.locked())

    def test_S_lock_available_again_for_next_cycle_after_previous_cycle_finishes(self):
        with patch.object(journal_sync, "_get_mt5_positions_dict", return_value={}) as m, \
             patch.object(journal_sync, "_get_journal_open_trades", return_value={}):
            journal_sync.sync_all(self.journal_path, self.symbol)
            journal_sync.sync_all(self.journal_path, self.symbol)
        self.assertEqual(m.call_count, 2)


# ============================================================================
# Z -- Integrasi end-to-end: recovery setelah offline lama + fault isolation
# ============================================================================

class TestEndToEndIntegration(SyncTestCase):
    def test_Z_recovery_after_extended_offline_reconciles_all_states_in_one_cycle(self):
        """Bot offline 3 hari -> satu panggilan sync_all() saat restart harus
        merekonsiliasi SEMUA jenis perubahan sekaligus dalam satu siklus,
        tanpa ada kebocoran data antar-tiket."""
        pos_unchanged = make_position(ticket=1, sl=1990.0, tp=2020.0, volume=1.0)
        pos_sltp_changed = make_position(ticket=2, sl=1975.0, tp=2035.0, volume=1.0)
        pos_partial = make_position(ticket=3, volume=0.3)
        pos_new_manual = make_position(ticket=4, magic=0)
        # tiket 5 sengaja TIDAK ada di MT5 -> akan terdeteksi full-close

        mt5_positions = {1: pos_unchanged, 2: pos_sltp_changed, 3: pos_partial, 4: pos_new_manual}
        journal_open = {
            1: make_journal_row(1, position_id=91, sl=1990.0, tp=2020.0, lot=1.0),
            2: make_journal_row(2, position_id=92, sl=1990.0, tp=2020.0, lot=1.0),
            3: make_journal_row(3, position_id=93, lot=1.0, profit=0.0, last_deal_id=0),
            5: make_journal_row(5, position_id=95, profit=0.0, last_deal_id=0),
        }

        deal_partial = make_deal(ticket=301, position_id=93, entry=mt5.DEAL_ENTRY_OUT, profit=12.5)
        deal_close = make_deal(ticket=501, position_id=95, entry=mt5.DEAL_ENTRY_OUT,
                                profit=88.0, price=2015.0, reason=mt5.DEAL_REASON_TP)

        def fake_history(*args, position=None, **kwargs):
            if position == 93:
                return (deal_partial,)
            if position == 95:
                return (deal_close,)
            return ()

        mock_journal = MagicMock(spec=["log_row", "update_many", "update_trade", "load_trade_history"])

        with patch.object(journal_sync, "_get_mt5_positions_dict", return_value=mt5_positions), \
             patch.object(journal_sync, "_get_journal_open_trades", return_value=journal_open), \
             patch.object(journal_sync.mt5, "history_deals_get", side_effect=fake_history), \
             patch.object(journal_sync.mt5, "account_info", return_value=None), \
             patch.object(journal_sync, "journal", mock_journal):
            journal_sync.sync_all(self.journal_path, self.symbol)

        # Tiket 4: trade manual baru -> harus di-insert
        mock_journal.log_row.assert_called_once()
        inserted = mock_journal.log_row.call_args[0][1]
        self.assertEqual(inserted["ticket"], 4)
        self.assertEqual(inserted["source"], "MANUAL")

        mock_journal.update_many.assert_called_once()
        batch = mock_journal.update_many.call_args[0][1]

        self.assertNotIn(1, batch)  # tiket 1 tidak berubah -> tidak boleh ada di batch

        self.assertEqual(batch[2]["sl"], 1975.0)  # tiket 2: sl/tp berubah
        self.assertEqual(batch[2]["tp"], 2035.0)

        self.assertEqual(batch[3]["profit"], 12.5)  # tiket 3: partial close
        self.assertEqual(batch[3]["lot"], 0.3)

        self.assertEqual(batch[5]["profit"], 88.0)  # tiket 5: full close
        self.assertEqual(batch[5]["exit"], 2015.0)
        self.assertEqual(batch[5]["exit_reason"], "TP")

    def test_extra_insert_failure_for_one_ticket_does_not_block_updates_for_others(self):
        """Membuktikan klaim fault isolation di docstring modul (poin #3):
        satu insert yang gagal tidak boleh menggagalkan flush update lainnya
        pada siklus yang sama."""
        pos_new = make_position(ticket=10)
        pos_existing = make_position(ticket=11, sl=1965.0, tp=2020.0, volume=1.0)
        mt5_positions = {10: pos_new, 11: pos_existing}
        journal_open = {11: make_journal_row(11, sl=1970.0, tp=2020.0, lot=1.0)}

        mock_journal = MagicMock(spec=["log_row", "update_many", "update_trade", "load_trade_history"])
        mock_journal.log_row.side_effect = Exception("disk full saat insert tiket 10")

        with patch.object(journal_sync, "_get_mt5_positions_dict", return_value=mt5_positions), \
             patch.object(journal_sync, "_get_journal_open_trades", return_value=journal_open), \
             patch.object(journal_sync, "journal", mock_journal):
            journal_sync.sync_all(self.journal_path, self.symbol)  # tidak boleh raise

        mock_journal.update_many.assert_called_once()
        batch = mock_journal.update_many.call_args[0][1]
        self.assertEqual(batch[11]["sl"], 1965.0)


if __name__ == "__main__":
    unittest.main(verbosity=2)