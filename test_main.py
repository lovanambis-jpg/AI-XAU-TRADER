"""
test_main.py
========================================================================
Test Suite untuk main.py -- entry point daemon bot trading XAUUSD
(MetaTrader5). Mencakup main() (startup, daemon loop, shutdown,
KeyboardInterrupt, isolasi kegagalan per-siklus) dan run_trading_cycle()
(Equity Guard, Position Guard, Market Data, Signal, SL/TP, Lot, Order,
Journal).

FILOSOFI
--------
Mengikuti konvensi test_journal_sync.py & test_position_manager.py:
    - unittest sebagai satu-satunya framework.
    - Semua boundary eksternal di-mock (MT5, journal, journal_sync,
      position_manager, market_data, indicators, strategy, execution,
      risk, equity_guard, sleep). TIDAK PERNAH menyentuh terminal MT5
      asli maupun network.
    - main() dan run_trading_cycle() SENDIRI tidak pernah di-mock --
      keduanya adalah unit yang diuji (alurnya), selalu dipanggil apa
      adanya. Satu pengecualian terkontrol: TestDaemonLoopOrder memakai
      unittest.mock.patch(..., wraps=main.run_trading_cycle) HANYA untuk
      merekam kapan fungsi itu dipanggil di dalam urutan -- implementasi
      aslinya tetap dieksekusi sepenuhnya, tidak diganti.
    - Karena sebagian besar dependency main.py diimpor dengan pola
      `from module import function`, patch WAJIB lewat namespace main.X
      (mis. main.calculate_lot, main.generate_signal, main.can_trade),
      BUKAN lewat modul asalnya (risk.calculate_lot, dst) -- objeknya
      sudah ter-bind ke main saat impor.
    - Loop `while True` di main() dikontrol murni lewat mocking
      main.time.sleep (side_effect berisi None untuk lanjut, lalu
      KeyboardInterrupt() untuk berhenti) -- TIDAK ADA perubahan pada
      production code (tanpa max_iterations, tanpa stop_event, tanpa
      dependency injection).
    - Fixture data MT5 (mis. hasil mt5.symbol_info) memakai
      types.SimpleNamespace, bukan MagicMock -- supaya atribut yang
      sengaja tidak ada tidak "otomatis ada" akibat sifat MagicMock.
    - Test menguji BEHAVIOUR, bukan implementasi internal. Tidak ada
      assertion terhadap nilai timestamp persis (field "time" pada
      journal hanya dicek keberadaannya, bukan nilainya).
    - Temuan arsitektur (gap production code yang ditemukan selama
      penulisan test ini) TIDAK dijadikan test yang mengunci/mengabadikan
      bug tsb sebagai perilaku benar. Ditulis sebagai test yang menuntut
      perilaku yang SEHARUSNYA benar, ditandai @unittest.expectedFailure,
      dan didokumentasikan di bagian "ARCHITECTURE FINDINGS" paling
      bawah file ini.

PRASYARAT LINGKUNGAN
---------------------
main.py memanggil logging.basicConfig(..., FileHandler("logs/live_trader.log"))
pada saat modul DIIMPOR (bukan saat main() dipanggil). Ini BUKAN sesuatu
yang diubah oleh test suite ini -- pastikan direktori "logs/" sudah ada
di working directory sebelum menjalankan test ini (persis seperti
prasyarat menjalankan main.py aslinya). Sebagai efek samping yang sama
sekali tidak berbahaya, menjalankan suite ini akan menambah baris log
sungguhan ke file tsb (logger tidak di-mock karena bukan bagian dari
daftar boundary yang wajib di-mock).

PETA KETERLACAKAN (Test Matrix dari brief -> TestCase)
--------------------------------------------------------
 Startup: initialize sukses/gagal, symbol tidak
   ditemukan, recover_positions gagal,
   initial sync gagal                        -> TestStartupSequence
 Sync: startup recover_positions -> sync_all
   (urutan & argumen)                         -> TestStartupSyncSequencing
 Daemon: urutan sync -> cycle -> sync -> sleep -> TestDaemonLoopOrder
 Shutdown: tepat sekali di semua jalur exit    -> TestShutdownGuarantee
 KeyboardInterrupt: daemon berhenti bersih     -> TestKeyboardInterruptHandling
 Exception isolation: satu siklus gagal,
   daemon tetap hidup                         -> TestExceptionIsolationPerSiklus
 run_trading_cycle - Equity Guard              -> TestEquityGuard
 run_trading_cycle - Open Position              -> TestOpenPositionGuard
 run_trading_cycle - Market Data (None/kosong)  -> TestMarketDataGuard
 run_trading_cycle - Signal HOLD                -> TestSignalHold
 run_trading_cycle - Signal BUY/SELL            -> TestSignalBuySell
 run_trading_cycle - SL/TP None                 -> TestSlTpGuard
 run_trading_cycle - Lot valid/None/0           -> TestLotCalculation
 run_trading_cycle - Order sukses/gagal/exception -> TestOrderExecution
 Journal - field lengkap & benar                -> TestJournalFieldsIntegrity

Lihat "ARCHITECTURE FINDINGS" di paling bawah file untuk gap yang
ditemukan (lot None/0 tidak dijaga sebelum send_order()).

CARA MENJALANKAN
-----------------
    python -m unittest test_main -v

Dijalankan dari direktori project (tempat main.py, config.py, dan
seluruh modul dependency-nya bisa di-import).
========================================================================
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch, MagicMock

import pandas as pd

import main


# ============================================================================
# Fixture helper
# ============================================================================

def _make_market_df(close=2000.0, atr=5.0, rows=3):
    """DataFrame market data minimal yang valid (kolom yang dibaca
    run_trading_cycle(): 'close' dan 'ATR' pada baris terakhir)."""
    return pd.DataFrame({
        "close": [close] * rows,
        "ATR": [atr] * rows,
    })


# ============================================================================
# Mixin patch boundary bersama -- dipakai oleh CycleTestCase (unit test
# run_trading_cycle()) maupun MainTestCase (unit test main()) supaya
# daftar boundary tidak didefinisikan dobel di dua tempat.
# ============================================================================

class _BoundaryPatchMixin:
    _BOUNDARY_NAMES = [
        "get_loss_streak", "can_trade", "has_open_position",
        "get_m15", "get_h1", "calculate_indicators", "generate_signal",
        "calculate_sl_tp", "calculate_lot", "send_order", "log_row",
    ]

    def _start_boundary_patches(self):
        self.mocks = {}
        for name in self._BOUNDARY_NAMES:
            patcher = patch.object(main, name)
            self.mocks[name] = patcher.start()
            self.addCleanup(patcher.stop)

        # Default jalur "aman": can_trade menutup gerbang paling awal,
        # supaya run_trading_cycle() (yang TIDAK di-mock, selalu jalan
        # asli) berhenti cepat tanpa efek samping. CycleTestCase
        # meng-override ini ke jalur sukses penuh di setUp-nya sendiri.
        self.mocks["get_loss_streak"].return_value = 0
        self.mocks["can_trade"].return_value = False


# ============================================================================
# Base class untuk seluruh skenario run_trading_cycle()
# ============================================================================

class CycleTestCase(_BoundaryPatchMixin, unittest.TestCase):
    """Default setUp: seluruh gerbang proteksi terbuka, data market valid,
    signal BUY, SL/TP/lot valid, order sukses -- alur PENUH sampai
    journal tertulis. Tiap test cukup meng-override titik yang relevan
    dengan skenario yang diuji."""

    def setUp(self):
        self._start_boundary_patches()

        self.mocks["can_trade"].return_value = True
        self.mocks["has_open_position"].return_value = False
        self.mocks["get_m15"].return_value = _make_market_df()
        self.mocks["get_h1"].return_value = _make_market_df()
        self.mocks["calculate_indicators"].side_effect = lambda df: df
        self.mocks["generate_signal"].return_value = {"signal": "BUY", "confidence": 80}
        self.mocks["calculate_sl_tp"].return_value = (1950.0, 2050.0)
        self.mocks["calculate_lot"].return_value = 0.1
        self.mocks["send_order"].return_value = {"success": True, "ticket": 123456}

    def _journal_row(self):
        """Ambil dict row yang dikirim ke log_row(JOURNAL_FILE, row) --
        mewajibkan log_row() tepat dipanggil sekali pada siklus ini."""
        self.mocks["log_row"].assert_called_once()
        args, _ = self.mocks["log_row"].call_args
        return args[1]


# ----------------------------------------------------------------------
# Equity Guard
# ----------------------------------------------------------------------

class TestEquityGuard(CycleTestCase):
    def test_trading_diblokir_equity_guard_menghentikan_siklus_lebih_awal(self):
        self.mocks["can_trade"].return_value = False

        main.run_trading_cycle()

        self.mocks["has_open_position"].assert_not_called()
        self.mocks["get_m15"].assert_not_called()
        self.mocks["log_row"].assert_not_called()

    def test_can_trade_menerima_loss_streak_dari_get_loss_streak(self):
        self.mocks["get_loss_streak"].return_value = 3
        self.mocks["can_trade"].return_value = False

        main.run_trading_cycle()

        self.mocks["get_loss_streak"].assert_called_once_with(main.TRADE_JOURNAL_PATH)
        self.mocks["can_trade"].assert_called_once_with(3)


# ----------------------------------------------------------------------
# Open Position
# ----------------------------------------------------------------------

class TestOpenPositionGuard(CycleTestCase):
    def test_posisi_sudah_terbuka_melewatkan_pemindaian_order_baru(self):
        self.mocks["has_open_position"].return_value = True

        main.run_trading_cycle()

        self.mocks["has_open_position"].assert_called_once_with(main.SYMBOL)
        self.mocks["get_m15"].assert_not_called()
        self.mocks["log_row"].assert_not_called()


# ----------------------------------------------------------------------
# Market Data
# ----------------------------------------------------------------------

class TestMarketDataGuard(CycleTestCase):
    def test_m15_none_menghentikan_siklus(self):
        self.mocks["get_m15"].return_value = None

        main.run_trading_cycle()

        self.mocks["calculate_indicators"].assert_not_called()
        self.mocks["log_row"].assert_not_called()

    def test_m15_dataframe_kosong_menghentikan_siklus(self):
        self.mocks["get_m15"].return_value = pd.DataFrame()

        main.run_trading_cycle()

        self.mocks["calculate_indicators"].assert_not_called()
        self.mocks["log_row"].assert_not_called()

    def test_h1_none_menghentikan_siklus(self):
        self.mocks["get_h1"].return_value = None

        main.run_trading_cycle()

        self.mocks["calculate_indicators"].assert_not_called()
        self.mocks["log_row"].assert_not_called()

    def test_h1_dataframe_kosong_menghentikan_siklus(self):
        self.mocks["get_h1"].return_value = pd.DataFrame()

        main.run_trading_cycle()

        self.mocks["calculate_indicators"].assert_not_called()
        self.mocks["log_row"].assert_not_called()


# ----------------------------------------------------------------------
# Signal: HOLD
# ----------------------------------------------------------------------

class TestSignalHold(CycleTestCase):
    def test_signal_hold_mencatat_journal_tanpa_eksekusi(self):
        self.mocks["generate_signal"].return_value = {"signal": "HOLD", "confidence": 42}

        main.run_trading_cycle()

        self.mocks["calculate_sl_tp"].assert_not_called()
        self.mocks["calculate_lot"].assert_not_called()
        self.mocks["send_order"].assert_not_called()

        row = self._journal_row()
        self.assertEqual(row["signal"], "HOLD")
        self.assertEqual(row["confidence"], 42)
        self.assertIsNone(row["entry"])
        self.assertIsNone(row["sl"])
        self.assertIsNone(row["tp"])
        self.assertIsNone(row["lot"])
        self.assertFalse(row["executed"])


# ----------------------------------------------------------------------
# Signal: BUY / SELL
# ----------------------------------------------------------------------

class TestSignalBuySell(CycleTestCase):
    def test_signal_buy_diteruskan_apa_adanya_ke_sl_tp_dan_order(self):
        self.mocks["generate_signal"].return_value = {"signal": "BUY", "confidence": 77}

        main.run_trading_cycle()

        self.assertEqual(self.mocks["calculate_sl_tp"].call_args[0][0], "BUY")
        self.assertEqual(self.mocks["send_order"].call_args[0][0], "BUY")

    def test_signal_sell_diteruskan_apa_adanya_ke_sl_tp_dan_order(self):
        self.mocks["generate_signal"].return_value = {"signal": "SELL", "confidence": 65}

        main.run_trading_cycle()

        self.assertEqual(self.mocks["calculate_sl_tp"].call_args[0][0], "SELL")
        self.assertEqual(self.mocks["send_order"].call_args[0][0], "SELL")


# ----------------------------------------------------------------------
# SL / TP
# ----------------------------------------------------------------------

class TestSlTpGuard(CycleTestCase):
    def test_sl_dan_tp_none_membatalkan_eksekusi_dan_mencatat_journal(self):
        self.mocks["calculate_sl_tp"].return_value = (None, None)

        main.run_trading_cycle()

        self.mocks["calculate_lot"].assert_not_called()
        self.mocks["send_order"].assert_not_called()

        row = self._journal_row()
        self.assertIsNone(row["sl"])
        self.assertIsNone(row["tp"])
        self.assertIsNone(row["lot"])
        self.assertFalse(row["executed"])
        self.assertIsNotNone(row["entry"])  # entry tetap tercatat meski SL/TP gagal
        self.assertNotIn("ticket", row)

    def test_salah_satu_sl_atau_tp_none_tetap_membatalkan_eksekusi(self):
        """Guard di production code memakai `or` (sl is None or tp is None),
        jadi salah satu None saja sudah cukup membatalkan -- bukan hanya
        saat keduanya None sekaligus."""
        self.mocks["calculate_sl_tp"].return_value = (None, 2050.0)

        main.run_trading_cycle()

        self.mocks["send_order"].assert_not_called()


# ----------------------------------------------------------------------
# Lot
# ----------------------------------------------------------------------

class TestLotCalculation(CycleTestCase):
    def test_lot_valid_diteruskan_apa_adanya_ke_send_order_dan_journal(self):
        self.mocks["calculate_lot"].return_value = 0.35

        main.run_trading_cycle()

        self.assertEqual(self.mocks["send_order"].call_args[0][1], 0.35)
        row = self._journal_row()
        self.assertEqual(row["lot"], 0.35)

    @unittest.expectedFailure
    def test_lot_none_seharusnya_membatalkan_eksekusi_order(self):
        """TEMUAN ARSITEKTUR (lihat ARCHITECTURE FINDINGS di bawah):
        production code SAAT INI tetap memanggil send_order() walau
        calculate_lot() mengembalikan None -- tidak ada guard seperti pada
        SL/TP. Test ini menuliskan perilaku yang SEHARUSNYA benar (order
        TIDAK dieksekusi dengan lot None), sengaja ditandai
        @unittest.expectedFailure karena production code belum
        memenuhinya. Test ini SENGAJA tidak dijadikan test yang
        mengunci/mengabadikan perilaku saat ini sebagai kontrak yang
        benar."""
        self.mocks["calculate_lot"].return_value = None

        main.run_trading_cycle()

        self.mocks["send_order"].assert_not_called()

    @unittest.expectedFailure
    def test_lot_nol_seharusnya_membatalkan_eksekusi_order(self):
        """Sama seperti lot None di atas -- lot 0 lolos tanpa guard ke
        send_order(). Lihat ARCHITECTURE FINDINGS."""
        self.mocks["calculate_lot"].return_value = 0

        main.run_trading_cycle()

        self.mocks["send_order"].assert_not_called()


# ----------------------------------------------------------------------
# Order
# ----------------------------------------------------------------------

class TestOrderExecution(CycleTestCase):
    def test_order_sukses_journal_executed_true_dengan_ticket(self):
        self.mocks["send_order"].return_value = {"success": True, "ticket": 999888}

        main.run_trading_cycle()

        row = self._journal_row()
        self.assertTrue(row["executed"])
        self.assertEqual(row["ticket"], 999888)

    def test_order_gagal_journal_executed_false(self):
        self.mocks["send_order"].return_value = {"success": False, "ticket": None}

        main.run_trading_cycle()

        row = self._journal_row()
        self.assertFalse(row["executed"])
        self.assertIsNone(row["ticket"])

    def test_order_melempar_exception_tidak_ditangkap_oleh_run_trading_cycle(self):
        """run_trading_cycle() SENGAJA tidak menangani exception sendiri
        (lihat docstring production code) -- isolasi kegagalan per-siklus
        adalah tanggung jawab daemon loop di main(), bukan fungsi ini."""
        self.mocks["send_order"].side_effect = ConnectionError("Koneksi ke broker terputus")

        with self.assertRaises(ConnectionError):
            main.run_trading_cycle()

        # Karena exception, journal TIDAK sempat ditulis untuk siklus ini.
        self.mocks["log_row"].assert_not_called()


# ----------------------------------------------------------------------
# Journal -- kelengkapan & kebenaran field
# ----------------------------------------------------------------------

class TestJournalFieldsIntegrity(CycleTestCase):
    def test_field_journal_lengkap_untuk_order_sukses(self):
        self.mocks["get_m15"].return_value = _make_market_df(close=2003.456, atr=6.0)
        self.mocks["generate_signal"].return_value = {"signal": "BUY", "confidence": 88}
        self.mocks["calculate_sl_tp"].return_value = (1990.0, 2040.0)
        self.mocks["calculate_lot"].return_value = 0.2
        self.mocks["send_order"].return_value = {"success": True, "ticket": 55555}

        main.run_trading_cycle()

        row = self._journal_row()
        self.assertEqual(
            set(row.keys()),
            {"ticket", "time", "signal", "confidence", "entry", "sl", "tp", "lot", "executed"},
        )
        self.assertEqual(row["entry"], round(2003.456, 2))
        self.assertEqual(row["sl"], 1990.0)
        self.assertEqual(row["tp"], 2040.0)
        self.assertEqual(row["lot"], 0.2)
        self.assertTrue(row["executed"])
        self.assertEqual(row["ticket"], 55555)

    def test_field_journal_untuk_hold_tidak_memiliki_ticket(self):
        self.mocks["generate_signal"].return_value = {"signal": "HOLD", "confidence": 10}

        main.run_trading_cycle()

        row = self._journal_row()
        self.assertEqual(
            set(row.keys()),
            {"time", "signal", "confidence", "entry", "sl", "tp", "lot", "executed"},
        )
        self.assertNotIn("ticket", row)

    def test_field_journal_untuk_sl_tp_invalid_tidak_memiliki_ticket(self):
        self.mocks["calculate_sl_tp"].return_value = (None, None)

        main.run_trading_cycle()

        row = self._journal_row()
        self.assertEqual(
            set(row.keys()),
            {"time", "signal", "confidence", "entry", "sl", "tp", "lot", "executed"},
        )
        self.assertNotIn("ticket", row)


# ============================================================================
# Base class untuk seluruh skenario main() (startup, shutdown, daemon loop,
# KeyboardInterrupt, isolasi kegagalan). run_trading_cycle() TIDAK di-mock
# di sini -- default can_trade=False dari mixin membuatnya berhenti cepat &
# aman di setiap iterasi, kecuali test tertentu sengaja mengubahnya untuk
# menguji isolasi kegagalan siklus.
# ============================================================================

class MainTestCase(_BoundaryPatchMixin, unittest.TestCase):
    def setUp(self):
        self._start_boundary_patches()

        mt5_patcher = patch.object(main, "mt5")
        self.mocks["mt5"] = mt5_patcher.start()
        self.addCleanup(mt5_patcher.stop)
        self.mocks["mt5"].initialize.return_value = True
        self.mocks["mt5"].symbol_info.return_value = SimpleNamespace(
            name=main.SYMBOL, trade_mode=0, filling_mode=1
        )

        sleep_patcher = patch("main.time.sleep")
        self.mocks["sleep"] = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)
        # Default: hentikan loop persis di iterasi pertama supaya test yang
        # tidak peduli detail loop tidak berjalan tanpa henti -- di-override
        # per test yang memang ingin menguji beberapa iterasi.
        self.mocks["sleep"].side_effect = [KeyboardInterrupt()]

        recover_patcher = patch.object(main, "recover_positions")
        self.mocks["recover_positions"] = recover_patcher.start()
        self.addCleanup(recover_patcher.stop)

        sync_patcher = patch.object(main.journal_sync, "sync_all")
        self.mocks["sync_all"] = sync_patcher.start()
        self.addCleanup(sync_patcher.stop)


# ----------------------------------------------------------------------
# Startup
# ----------------------------------------------------------------------

class TestStartupSequence(MainTestCase):
    def test_initialize_gagal_daemon_berhenti_tanpa_lanjut_ke_symbol_check(self):
        self.mocks["mt5"].initialize.return_value = False

        main.main()

        self.mocks["mt5"].symbol_info.assert_not_called()
        self.mocks["recover_positions"].assert_not_called()
        self.mocks["sync_all"].assert_not_called()

    def test_initialize_sukses_melanjutkan_ke_pengecekan_symbol(self):
        main.main()  # default: initialize=True, symbol_info valid, sleep->KeyboardInterrupt

        self.mocks["mt5"].symbol_info.assert_called_once_with(main.SYMBOL)

    def test_symbol_tidak_ditemukan_menghentikan_daemon_sebelum_recovery(self):
        self.mocks["mt5"].symbol_info.return_value = None

        main.main()

        self.mocks["recover_positions"].assert_not_called()
        self.mocks["sync_all"].assert_not_called()
        self.mocks["sleep"].assert_not_called()

    def test_recover_positions_gagal_daemon_berhenti_sebelum_initial_sync(self):
        self.mocks["recover_positions"].side_effect = ConnectionError(
            "Gagal membaca posisi saat startup"
        )

        main.main()

        self.mocks["sync_all"].assert_not_called()
        self.mocks["sleep"].assert_not_called()

    def test_initial_sync_gagal_daemon_berhenti_sebelum_loop_dimulai(self):
        self.mocks["sync_all"].side_effect = ConnectionError(
            "Gagal sinkronisasi journal saat startup"
        )

        main.main()

        self.mocks["sleep"].assert_not_called()


# ----------------------------------------------------------------------
# Sync -- urutan & argumen recover_positions() -> sync_all() saat startup
# ----------------------------------------------------------------------

class TestStartupSyncSequencing(MainTestCase):
    def test_recover_positions_dipanggil_sebelum_sync_all_saat_startup(self):
        manager = MagicMock()
        manager.attach_mock(self.mocks["recover_positions"], "recover_positions")
        manager.attach_mock(self.mocks["sync_all"], "sync_all")

        main.main()

        call_names = [c[0] for c in manager.mock_calls]
        self.assertEqual(call_names[0], "recover_positions")
        self.assertEqual(call_names[1], "sync_all")

    def test_recover_positions_dan_sync_all_dipanggil_dengan_argumen_benar(self):
        main.main()

        self.mocks["recover_positions"].assert_any_call(main.SYMBOL)
        self.mocks["sync_all"].assert_any_call(main.TRADE_JOURNAL_PATH, main.SYMBOL)


# ----------------------------------------------------------------------
# Daemon loop -- urutan sync -> cycle -> sync -> sleep
# ----------------------------------------------------------------------

class TestDaemonLoopOrder(MainTestCase):
    def test_urutan_sync_cycle_sync_sleep_dalam_satu_iterasi(self):
        manager = MagicMock()
        manager.attach_mock(self.mocks["sync_all"], "sync_all")
        manager.attach_mock(self.mocks["sleep"], "sleep")

        # run_trading_cycle() TIDAK di-mock -- dibungkus dengan `wraps` hanya
        # untuk merekam URUTAN pemanggilannya; implementasi asli tetap jalan
        # penuh (can_trade=False dari mixin membuatnya berhenti cepat & aman).
        with patch.object(main, "run_trading_cycle", wraps=main.run_trading_cycle) as cycle_spy:
            manager.attach_mock(cycle_spy, "run_trading_cycle")
            main.main()

        call_names = [c[0] for c in manager.mock_calls]
        self.assertEqual(
            call_names,
            ["sync_all", "sync_all", "run_trading_cycle", "sync_all", "sleep"],
        )
        # sync_all ke-1 = sinkronisasi startup (di luar loop), sync_all ke-2
        # & ke-3 = pre-cycle & post-cycle di dalam satu iterasi loop.
        self.mocks["sleep"].assert_called_with(main.LOOP_INTERVAL_SECONDS)


# ----------------------------------------------------------------------
# Shutdown -- tepat sekali di semua jalur exit
# ----------------------------------------------------------------------

class TestShutdownGuarantee(MainTestCase):
    def test_shutdown_tidak_dipanggil_saat_initialize_gagal(self):
        self.mocks["mt5"].initialize.return_value = False

        main.main()

        self.mocks["mt5"].shutdown.assert_not_called()

    def test_shutdown_tepat_sekali_saat_symbol_tidak_ditemukan(self):
        self.mocks["mt5"].symbol_info.return_value = None

        main.main()

        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)

    def test_shutdown_tepat_sekali_saat_recover_positions_gagal(self):
        self.mocks["recover_positions"].side_effect = RuntimeError("fatal saat recovery")

        main.main()

        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)

    def test_shutdown_tepat_sekali_saat_initial_sync_gagal(self):
        self.mocks["sync_all"].side_effect = RuntimeError("fatal saat initial sync")

        main.main()

        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)

    def test_shutdown_tepat_sekali_setelah_beberapa_iterasi_normal_lalu_keyboardinterrupt(self):
        self.mocks["sleep"].side_effect = [None, None, KeyboardInterrupt()]

        main.main()

        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)


# ----------------------------------------------------------------------
# KeyboardInterrupt -- daemon berhenti bersih
# ----------------------------------------------------------------------

class TestKeyboardInterruptHandling(MainTestCase):
    def test_keyboardinterrupt_saat_sleep_tidak_bocor_ke_pemanggil(self):
        try:
            main.main()
        except KeyboardInterrupt:
            self.fail("KeyboardInterrupt seharusnya ditangani main(), bukan bocor ke pemanggil")

    def test_keyboardinterrupt_setelah_beberapa_iterasi_daemon_berhenti_bersih(self):
        self.mocks["sleep"].side_effect = [None, None, KeyboardInterrupt()]

        main.main()

        self.assertEqual(self.mocks["sleep"].call_count, 3)
        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)


# ----------------------------------------------------------------------
# Exception isolation -- satu siklus gagal, daemon tetap hidup
# ----------------------------------------------------------------------

class TestExceptionIsolationPerSiklus(MainTestCase):
    def test_kegagalan_satu_siklus_run_trading_cycle_tidak_menghentikan_daemon(self):
        self.mocks["get_loss_streak"].side_effect = [RuntimeError("boom pada siklus pertama"), 0]
        self.mocks["sleep"].side_effect = [None, KeyboardInterrupt()]

        try:
            main.main()
        except RuntimeError:
            self.fail("Kegagalan satu siklus tidak boleh menghentikan daemon")

        self.assertEqual(self.mocks["get_loss_streak"].call_count, 2)
        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)

    def test_sync_all_gagal_di_tengah_loop_tidak_menghentikan_daemon(self):
        self.mocks["sync_all"].side_effect = [None, RuntimeError("sync gagal di tengah siklus")]
        self.mocks["sleep"].side_effect = [KeyboardInterrupt()]

        try:
            main.main()
        except RuntimeError:
            self.fail("Kegagalan sync_all di tengah siklus tidak boleh menghentikan daemon")

        self.assertEqual(self.mocks["mt5"].shutdown.call_count, 1)


if __name__ == "__main__":
    unittest.main()


# ============================================================================
# ARCHITECTURE FINDINGS
# ============================================================================
#
# Temuan #1 -- calculate_lot() tidak dijaga sebelum send_order() dipanggil
# --------------------------------------------------------------------------
# Lokasi   : main.py, fungsi run_trading_cycle(), blok "EKSEKUSI ORDER PASAR"
# Status   : TERKONFIRMASI lewat TestLotCalculation
#            (test_lot_none_seharusnya_membatalkan_eksekusi_order,
#             test_lot_nol_seharusnya_membatalkan_eksekusi_order --
#             keduanya ditandai @unittest.expectedFailure).
#
# Sebelum eksekusi, kode sudah menjaga SL/TP secara eksplisit:
#
#     if sl is None or tp is None:
#         ... return
#
# Tapi setelah itu:
#
#     lot = calculate_lot(SYMBOL, entry, sl)
#     exec_result = send_order(signal, lot, sl, tp, symbol=SYMBOL)
#
# TIDAK ADA guard setara untuk `lot`. Jika calculate_lot() mengembalikan
# None atau 0 (mis. akibat balance/margin tidak valid, atau kegagalan
# perhitungan risk sizing di risk.py), send_order() tetap dipanggil apa
# adanya dengan lot tsb. Tergantung implementasi execution.send_order(),
# ini berpotensi mengirim order dengan volume 0/None ke broker, atau
# melempar exception yang tidak jelas asalnya.
#
# Rekomendasi: tambahkan guard eksplisit setelah calculate_lot(), sejalan
# dengan pola guard SL/TP yang sudah ada, misalnya:
#
#     if not lot:
#         logger.warning("Lot tidak valid, eksekusi order dibatalkan.")
#         log_journal({... "lot": lot, "executed": False, ...})
#         return
#
# Sesuai instruksi eksplisit dari pemilik proyek, temuan ini SENGAJA TIDAK
# diperbaiki di production code oleh test suite ini (test hanya boleh
# mengikuti production code, bukan sebaliknya), dan SENGAJA TIDAK ditulis
# sebagai test yang mengunci perilaku saat ini sebagai kontrak yang benar.
# ============================================================================
