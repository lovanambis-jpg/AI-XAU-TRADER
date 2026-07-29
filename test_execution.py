"""
test_execution.py
========================================================================
Test Suite untuk execution.py -- satu-satunya titik pengiriman order ke
MetaTrader 5 pada AI XAU Trader (fungsi send_order()).

FILOSOFI
--------
Mengikuti konvensi test_journal_sync.py & test_main.py tanpa pengecualian:
    - unittest sebagai satu-satunya framework.
    - Boundary eksternal WAJIB di-mock: execution.mt5.symbol_info_tick,
      execution.mt5.order_send, execution.mt5.last_error. TIDAK PERNAH
      menyentuh terminal MT5 asli.
    - Config yang sudah ter-bind ke namespace execution (execution.DRY_RUN,
      execution.MAGIC, execution.DEVIATION, execution.FILLING_MODES)
      dipatch LANGSUNG di execution, per skenario yang diuji -- config.py
      TIDAK PERNAH disentuh/dipatch.
    - send_order() SENDIRI tidak pernah di-mock -- ia adalah unit yang
      diuji, selalu dipanggil apa adanya.
    - Konstanta MT5 (ORDER_TYPE_BUY/SELL, TRADE_ACTION_DEAL,
      ORDER_TIME_GTC, seluruh TRADE_RETCODE_*, ORDER_FILLING_*) SELALU
      dirujuk dinamis lewat execution.mt5.<KONSTANTA>, tidak pernah
      di-hardcode angka.
    - Fixture data MT5 (tick, hasil order_send) memakai
      types.SimpleNamespace, bukan MagicMock -- supaya atribut yang
      sengaja tidak ada tidak "otomatis ada" akibat sifat MagicMock.
    - Parameter `symbol` SELALU dikirim eksplisit di setiap pemanggilan
      send_order() dalam suite ini, TIDAK PERNAH mengandalkan nilai
      default `symbol=SYMBOL`. Alasan: `symbol=SYMBOL` di-bind SEKALI
      sebagai nilai default parameter saat execution.py diimpor --
      mem-patch execution.SYMBOL setelahnya TIDAK mengubah default
      tersebut untuk pemanggilan tanpa argumen symbol eksplisit. Karena
      itu execution.SYMBOL juga TIDAK PERNAH dipatch di suite ini.
    - Test menguji BEHAVIOUR & KONTRAK (isi dict request, isi dict
      return per varian, urutan filling mode), bukan detail implementasi
      yang tidak relevan.
    - TIDAK ADA @unittest.expectedFailure di file ini. Seluruh test
      mengarakterisasi PERILAKU PRODUCTION SAAT INI apa adanya (termasuk
      TypeError mentah pada lot=None, dan exception mentah pada
      order_send()/symbol_info_tick() yang me-raise) -- ini adalah
      keputusan desain berlapis yang disengaja (lihat CATATAN ARSITEKTUR
      di bagian bawah file), bukan bug yang dituntut untuk diperbaiki
      lewat test ini. Validasi parameter `lot` adalah tanggung jawab
      main.py/risk.py, bukan execution.py.
    - Logging TIDAK diuji sama sekali -- konsisten dengan konvensi
      test_main.py, test_position_manager.py, dan test_journal_sync.py.

PETA KETERLACAKAN (item wajib dari instruksi approval -> TestCase)
--------------------------------------------------------------------
  1  Signal invalid -> NO_SIGNAL, nol panggilan MT5        -> TestSignalValidation
  2  Tick None -> NO_TICK, order_send tak dipanggil         -> TestTickValidation
  3  BUY -> ORDER_TYPE_BUY, price = ask                      -> TestOrderTypeAndPrice
  4  SELL -> ORDER_TYPE_SELL, price = bid                    -> TestOrderTypeAndPrice
  5  DRY_RUN -> order_send tak pernah, return terkunci       -> TestDryRun
  6  Request Contract -> seluruh field request benar         -> TestRequestContract
  7  SL/TP numerik apa adanya & None -> 0.0                  -> TestSlTp
  8  Lot int/float/nol/negatif/None                          -> TestLot
  9  Retcode DONE/PLACED sukses; sisanya -> ALL_FAILED        -> TestRetcodeHandling
 10  order_send None -> lanjut ke mode berikutnya             -> TestOrderSendNoneHandling
 11  order_send raise -> keluar mentah (assertRaises)         -> TestOrderSendException
 12  symbol_info_tick raise (awal & refetch)                  -> TestSymbolInfoTickException
 13  Return Contract per varian (key-set dikunci)             -> TestReturnContract
 14  ticket == order selalu identik saat sukses               -> TestTicketOrderIdentity
 15  Refetch tick gagal di tengah, harga lama dipakai         -> TestRefetchTick
 16  Urutan order_send persis mengikuti FILLING_MODES         -> TestFillingModeSequence
 17  Request Immutability -> FILLING_MODES tak berubah        -> TestRequestImmutability

Lihat "CATATAN ARSITEKTUR" di paling bawah file untuk ringkasan temuan
audit (bukan bug yang dikunci sebagai kontrak, hanya didokumentasikan).

CARA MENJALANKAN
-----------------
    python -m unittest test_execution -v

Dijalankan dari direktori project (tempat execution.py, config.py, dan
package MetaTrader5 bisa di-import).
========================================================================
"""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

import execution
from execution import mt5  # HANYA dipakai untuk merujuk konstanta asli secara dinamis


# Simbol dikirim eksplisit di SETIAP pemanggilan send_order() pada suite ini
# (lihat FILOSOFI) -- tidak pernah mengandalkan default parameter `symbol=SYMBOL`.
TEST_SYMBOL = "XAUUSD"


# ============================================================================
# Fixture factories -- SimpleNamespace, BUKAN MagicMock (lihat FILOSOFI)
# ============================================================================

def make_tick(bid=2000.00, ask=2000.50):
    """Objek tick MT5 minimal -- hanya field yang benar-benar dibaca
    send_order(): bid dan ask."""
    return SimpleNamespace(bid=bid, ask=ask)


def make_result(retcode, order=555000, comment="Request executed"):
    """Objek hasil order_send() MT5 minimal -- hanya field yang benar-benar
    dibaca send_order(): retcode, order, comment."""
    return SimpleNamespace(retcode=retcode, order=order, comment=comment)


# ============================================================================
# Base TestCase -- mem-patch seluruh boundary WAJIB (lihat instruksi approval)
# ============================================================================

class ExecutionTestCase(unittest.TestCase):
    """Default setUp: DRY_RUN=False (jalur live), FILLING_MODES tiga mode
    standar (IOC -> RETURN -> FOK), tick awal valid, order_send sukses
    (DONE) pada percobaan pertama -- alur SUKSES PENUH secara default.
    Tiap test cukup meng-override titik yang relevan dengan skenario yang
    diuji."""

    def _patch(self, patcher):
        """Helper start/cleanup satu patcher; dipakai baik di setUp maupun
        di test individual yang perlu meng-override patch config."""
        obj = patcher.start()
        self.addCleanup(patcher.stop)
        return obj

    def setUp(self):
        self.mocks = {}

        # --- Boundary MT5 (WAJIB di-mock, patch lewat execution.mt5.*) ---
        self.mocks["symbol_info_tick"] = self._patch(
            patch.object(execution.mt5, "symbol_info_tick")
        )
        self.mocks["order_send"] = self._patch(
            patch.object(execution.mt5, "order_send")
        )
        self.mocks["last_error"] = self._patch(
            patch.object(execution.mt5, "last_error")
        )
        self.mocks["last_error"].return_value = (-1, "Mock MT5 error")

        # --- Config yang sudah ter-bind ke namespace execution (WAJIB
        # dipatch di sini, config.py TIDAK PERNAH disentuh) ---
        self._patch(patch.object(execution, "DRY_RUN", False))
        self._patch(patch.object(execution, "MAGIC", 777))
        self._patch(patch.object(execution, "DEVIATION", 20))
        self._patch(patch.object(
            execution, "FILLING_MODES",
            [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_FOK],
        ))

        # --- Default jalur sukses penuh pada percobaan pertama ---
        self.mocks["symbol_info_tick"].return_value = make_tick()
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_DONE)


# ----------------------------------------------------------------------
# 1. Signal invalid
# ----------------------------------------------------------------------

class TestSignalValidation(ExecutionTestCase):
    def test_signal_hold_menghasilkan_no_signal_tanpa_panggilan_mt5(self):
        result = execution.send_order("HOLD", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "NO_SIGNAL"})
        self.mocks["symbol_info_tick"].assert_not_called()
        self.mocks["order_send"].assert_not_called()

    def test_signal_none_menghasilkan_no_signal_tanpa_panggilan_mt5(self):
        result = execution.send_order(None, 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "NO_SIGNAL"})
        self.mocks["symbol_info_tick"].assert_not_called()
        self.mocks["order_send"].assert_not_called()

    def test_signal_string_kosong_menghasilkan_no_signal_tanpa_panggilan_mt5(self):
        result = execution.send_order("", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "NO_SIGNAL"})
        self.mocks["symbol_info_tick"].assert_not_called()
        self.mocks["order_send"].assert_not_called()


# ----------------------------------------------------------------------
# 2. Tick gagal
# ----------------------------------------------------------------------

class TestTickValidation(ExecutionTestCase):
    def test_tick_none_menghasilkan_no_tick_order_send_tidak_dipanggil(self):
        self.mocks["symbol_info_tick"].return_value = None

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "NO_TICK"})
        self.mocks["order_send"].assert_not_called()

    def test_tick_none_pada_sell_juga_menghasilkan_no_tick(self):
        self.mocks["symbol_info_tick"].return_value = None

        result = execution.send_order("SELL", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "NO_TICK"})
        self.mocks["order_send"].assert_not_called()


# ----------------------------------------------------------------------
# 3 & 4. BUY / SELL -- order_type & price
# ----------------------------------------------------------------------

class TestOrderTypeAndPrice(ExecutionTestCase):
    def test_buy_menggunakan_order_type_buy_dan_harga_ask(self):
        self.mocks["symbol_info_tick"].return_value = make_tick(bid=1999.00, ask=1999.50)

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        sent_request = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(sent_request["type"], mt5.ORDER_TYPE_BUY)
        self.assertEqual(sent_request["price"], 1999.50)

    def test_sell_menggunakan_order_type_sell_dan_harga_bid(self):
        self.mocks["symbol_info_tick"].return_value = make_tick(bid=1999.00, ask=1999.50)

        execution.send_order("SELL", 0.1, symbol=TEST_SYMBOL)

        sent_request = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(sent_request["type"], mt5.ORDER_TYPE_SELL)
        self.assertEqual(sent_request["price"], 1999.00)

    def test_refetch_pada_iterasi_pertama_menggantikan_harga_tick_awal(self):
        """OPTIMASI LIVE (lihat execution.py): harga yang benar-benar
        dipakai di request adalah hasil refetch DI DALAM loop, bukan
        `tick` yang diambil sebelum loop -- berlaku bahkan pada percobaan
        filling mode PERTAMA."""
        initial_tick = make_tick(bid=1000.00, ask=1000.50)
        refetched_tick = make_tick(bid=1111.00, ask=1111.50)
        self.mocks["symbol_info_tick"].side_effect = [initial_tick, refetched_tick]

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        sent_request = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(sent_request["price"], 1111.50)


# ----------------------------------------------------------------------
# 5. DRY_RUN
# ----------------------------------------------------------------------

class TestDryRun(ExecutionTestCase):
    def setUp(self):
        super().setUp()
        self._patch(patch.object(execution, "DRY_RUN", True))
        self.mocks["symbol_info_tick"].return_value = make_tick(bid=2000.00, ask=2000.50)

    def test_dry_run_tidak_pernah_memanggil_order_send(self):
        execution.send_order("BUY", 0.1, sl=1990.0, tp=2050.0, symbol=TEST_SYMBOL)

        self.mocks["order_send"].assert_not_called()

    def test_dry_run_hanya_memanggil_symbol_info_tick_sekali(self):
        """DRY_RUN return SEBELUM masuk loop filling mode -- tidak pernah
        ada refetch tick."""
        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(self.mocks["symbol_info_tick"].call_count, 1)

    def test_dry_run_return_contract_buy_terkunci(self):
        result = execution.send_order("BUY", 0.25, sl=1990.0, tp=2050.0, symbol=TEST_SYMBOL)

        self.assertEqual(
            result,
            {
                "success": True,
                "dry_run": True,
                "signal": "BUY",
                "price": 2000.50,
                "lot": 0.25,
                "sl": 1990.0,
                "tp": 2050.0,
            },
        )

    def test_dry_run_sell_memakai_harga_bid_dari_tick_awal(self):
        result = execution.send_order("SELL", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result["price"], 2000.00)

    def test_dry_run_sl_tp_none_diteruskan_apa_adanya_tanpa_dikonversi(self):
        """Konversi None -> 0.0 hanya terjadi di dalam penyusunan `request`
        (jalur live) -- di jalur DRY_RUN, sl/tp dikembalikan MENTAH."""
        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertIsNone(result["sl"])
        self.assertIsNone(result["tp"])


# ----------------------------------------------------------------------
# 6. Request Contract
# ----------------------------------------------------------------------

class TestRequestContract(ExecutionTestCase):
    _ALL_FIELDS = {
        "action", "symbol", "volume", "type", "price", "sl", "tp",
        "deviation", "magic", "comment", "type_time", "type_filling",
    }

    def test_seluruh_field_request_buy_benar(self):
        self.mocks["symbol_info_tick"].return_value = make_tick(bid=1980.10, ask=1980.60)

        execution.send_order("BUY", 0.3, sl=1970.0, tp=2000.0, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(set(req.keys()), self._ALL_FIELDS)
        self.assertEqual(req["action"], mt5.TRADE_ACTION_DEAL)
        self.assertEqual(req["symbol"], TEST_SYMBOL)
        self.assertEqual(req["volume"], 0.3)
        self.assertIsInstance(req["volume"], float)
        self.assertEqual(req["type"], mt5.ORDER_TYPE_BUY)
        self.assertEqual(req["price"], 1980.60)
        self.assertEqual(req["sl"], 1970.0)
        self.assertEqual(req["tp"], 2000.0)
        self.assertEqual(req["deviation"], 20)
        self.assertEqual(req["magic"], 777)
        self.assertEqual(req["comment"], "AI XAU Trader")
        self.assertEqual(req["type_time"], mt5.ORDER_TIME_GTC)
        self.assertEqual(req["type_filling"], mt5.ORDER_FILLING_IOC)

    def test_seluruh_field_request_sell_benar(self):
        self.mocks["symbol_info_tick"].return_value = make_tick(bid=1980.10, ask=1980.60)

        execution.send_order("SELL", 0.3, sl=1990.0, tp=1960.0, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["type"], mt5.ORDER_TYPE_SELL)
        self.assertEqual(req["price"], 1980.10)
        self.assertEqual(req["sl"], 1990.0)
        self.assertEqual(req["tp"], 1960.0)

    def test_deviation_dan_magic_diambil_dari_config_yang_dipatch(self):
        self._patch(patch.object(execution, "DEVIATION", 55))
        self._patch(patch.object(execution, "MAGIC", 424242))

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["deviation"], 55)
        self.assertEqual(req["magic"], 424242)

    def test_symbol_eksplisit_diteruskan_apa_adanya_bukan_default_config(self):
        """Membuktikan send_order() memakai argumen `symbol` yang dikirim
        eksplisit, bukan default `symbol=SYMBOL` yang ter-bind saat impor."""
        execution.send_order("BUY", 0.1, symbol="EURUSD")

        self.mocks["symbol_info_tick"].assert_any_call("EURUSD")
        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["symbol"], "EURUSD")


# ----------------------------------------------------------------------
# 7. SL / TP
# ----------------------------------------------------------------------

class TestSlTp(ExecutionTestCase):
    def test_sl_tp_numerik_diteruskan_apa_adanya(self):
        execution.send_order("BUY", 0.1, sl=1234.5, tp=2345.6, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["sl"], 1234.5)
        self.assertEqual(req["tp"], 2345.6)

    def test_sl_none_menjadi_nol(self):
        execution.send_order("BUY", 0.1, sl=None, tp=2000.0, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["sl"], 0.0)

    def test_tp_none_menjadi_nol(self):
        execution.send_order("BUY", 0.1, sl=1990.0, tp=None, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["tp"], 0.0)

    def test_sl_dan_tp_keduanya_none_menjadi_nol(self):
        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["sl"], 0.0)
        self.assertEqual(req["tp"], 0.0)


# ----------------------------------------------------------------------
# 8. Lot
# ----------------------------------------------------------------------

class TestLot(ExecutionTestCase):
    def test_lot_int_diteruskan_apa_adanya_sebagai_float(self):
        execution.send_order("BUY", 1, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["volume"], 1.0)
        self.assertIsInstance(req["volume"], float)

    def test_lot_float_diteruskan_apa_adanya(self):
        execution.send_order("BUY", 0.35, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["volume"], 0.35)

    def test_lot_nol_diteruskan_ke_broker_mock_ditolak_invalid_volume(self):
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_INVALID_VOLUME)

        result = execution.send_order("BUY", 0, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["volume"], 0.0)
        self.assertEqual(result, {"success": False, "reason": "ALL_FILLING_MODES_FAILED"})

    def test_lot_negatif_diteruskan_ke_broker_mock_ditolak_invalid_volume(self):
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_INVALID_VOLUME)

        result = execution.send_order("BUY", -0.5, symbol=TEST_SYMBOL)

        req = self.mocks["order_send"].call_args[0][0]
        self.assertEqual(req["volume"], -0.5)
        self.assertEqual(result, {"success": False, "reason": "ALL_FILLING_MODES_FAILED"})

    def test_lot_none_menghasilkan_typeerror_mentah(self):
        """execution.py TIDAK menjaga parameter `lot` -- float(None) melempar
        TypeError mentah, tidak tertangkap oleh send_order(). Dikarakterisasi
        apa adanya (BUKAN @expectedFailure, sesuai instruksi approval):
        validasi lot adalah tanggung jawab main.py/risk.py, bukan
        execution.py."""
        with self.assertRaises(TypeError):
            execution.send_order("BUY", None, symbol=TEST_SYMBOL)

        self.mocks["order_send"].assert_not_called()


# ----------------------------------------------------------------------
# 9. Retcode
# ----------------------------------------------------------------------

class TestRetcodeHandling(ExecutionTestCase):
    def test_retcode_done_dianggap_sukses_pada_percobaan_pertama(self):
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_DONE)

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertTrue(result["success"])
        self.assertEqual(self.mocks["order_send"].call_count, 1)

    def test_retcode_placed_dianggap_sukses_pada_percobaan_pertama(self):
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_PLACED)

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertTrue(result["success"])
        self.assertEqual(self.mocks["order_send"].call_count, 1)

    def _assert_retcode_gagal_di_semua_mode(self, retcode):
        self.mocks["order_send"].return_value = make_result(retcode)

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "ALL_FILLING_MODES_FAILED"})
        self.assertEqual(self.mocks["order_send"].call_count, 3)  # seluruh FILLING_MODES dicoba

    def test_retcode_requote_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_REQUOTE)

    def test_retcode_reject_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_REJECT)

    def test_retcode_invalid_volume_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_INVALID_VOLUME)

    def test_retcode_invalid_price_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_INVALID_PRICE)

    def test_retcode_market_closed_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_MARKET_CLOSED)

    def test_retcode_trade_disabled_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_TRADE_DISABLED)

    def test_retcode_no_money_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_NO_MONEY)

    def test_retcode_timeout_gagal_di_semua_mode(self):
        self._assert_retcode_gagal_di_semua_mode(mt5.TRADE_RETCODE_TIMEOUT)

    def test_gagal_di_mode_pertama_retcode_reject_lalu_sukses_di_mode_kedua(self):
        self.mocks["order_send"].side_effect = [
            make_result(mt5.TRADE_RETCODE_REJECT),
            make_result(mt5.TRADE_RETCODE_DONE),
        ]

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertTrue(result["success"])
        self.assertEqual(self.mocks["order_send"].call_count, 2)
        used_filling = self.mocks["order_send"].call_args[0][0]["type_filling"]
        self.assertEqual(used_filling, mt5.ORDER_FILLING_RETURN)


# ----------------------------------------------------------------------
# 10. order_send() -> None
# ----------------------------------------------------------------------

class TestOrderSendNoneHandling(ExecutionTestCase):
    def test_order_send_none_pada_mode_pertama_lanjut_ke_mode_berikutnya(self):
        self.mocks["order_send"].side_effect = [
            None,
            make_result(mt5.TRADE_RETCODE_DONE),
        ]

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertTrue(result["success"])
        self.assertEqual(self.mocks["order_send"].call_count, 2)
        used_filling = self.mocks["order_send"].call_args[0][0]["type_filling"]
        self.assertEqual(used_filling, mt5.ORDER_FILLING_RETURN)

    def test_order_send_none_pada_seluruh_mode_menghasilkan_all_failed(self):
        self.mocks["order_send"].return_value = None

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result, {"success": False, "reason": "ALL_FILLING_MODES_FAILED"})
        self.assertEqual(self.mocks["order_send"].call_count, 3)

    def test_last_error_dipanggil_saat_order_send_none(self):
        self.mocks["order_send"].return_value = None

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.mocks["last_error"].assert_called()


# ----------------------------------------------------------------------
# 11. order_send() -> raise
# ----------------------------------------------------------------------

class TestOrderSendException(ExecutionTestCase):
    def test_order_send_raise_keluar_mentah_tidak_lanjut_ke_mode_lain(self):
        self.mocks["order_send"].side_effect = ConnectionError("IPC MT5 terputus")

        with self.assertRaises(ConnectionError):
            execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        # Berbeda dari kasus None (item 10): raise TIDAK memicu percobaan
        # mode berikutnya -- exception langsung keluar dari send_order().
        self.assertEqual(self.mocks["order_send"].call_count, 1)


# ----------------------------------------------------------------------
# 12. symbol_info_tick() -> raise
# ----------------------------------------------------------------------

class TestSymbolInfoTickException(ExecutionTestCase):
    def test_symbol_info_tick_raise_saat_fetch_awal_keluar_mentah(self):
        self.mocks["symbol_info_tick"].side_effect = ConnectionError("IPC MT5 terputus")

        with self.assertRaises(ConnectionError):
            execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.mocks["order_send"].assert_not_called()

    def test_symbol_info_tick_raise_saat_refetch_di_dalam_loop_keluar_mentah(self):
        self.mocks["symbol_info_tick"].side_effect = [
            make_tick(),
            ConnectionError("IPC MT5 terputus saat refetch"),
        ]

        with self.assertRaises(ConnectionError):
            execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.mocks["order_send"].assert_not_called()


# ----------------------------------------------------------------------
# 13. Return Contract per varian
# ----------------------------------------------------------------------

class TestReturnContract(ExecutionTestCase):
    def test_keyset_no_signal(self):
        result = execution.send_order("HOLD", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(set(result.keys()), {"success", "reason"})

    def test_keyset_no_tick(self):
        self.mocks["symbol_info_tick"].return_value = None

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(set(result.keys()), {"success", "reason"})

    def test_keyset_dry_run(self):
        self._patch(patch.object(execution, "DRY_RUN", True))

        result = execution.send_order("BUY", 0.1, sl=1990.0, tp=2050.0, symbol=TEST_SYMBOL)

        self.assertEqual(
            set(result.keys()),
            {"success", "dry_run", "signal", "price", "lot", "sl", "tp"},
        )

    def test_keyset_success(self):
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_DONE)

        result = execution.send_order("BUY", 0.1, sl=1990.0, tp=2050.0, symbol=TEST_SYMBOL)

        self.assertEqual(
            set(result.keys()),
            {"success", "ticket", "dry_run", "signal", "price", "lot", "sl", "tp",
             "retcode", "order"},
        )

    def test_keyset_all_filling_modes_failed(self):
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_REJECT)

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(set(result.keys()), {"success", "reason"})


# ----------------------------------------------------------------------
# 14. ticket == order
# ----------------------------------------------------------------------

class TestTicketOrderIdentity(ExecutionTestCase):
    def test_ticket_dan_order_selalu_identik_saat_sukses(self):
        self.mocks["order_send"].return_value = make_result(
            mt5.TRADE_RETCODE_DONE, order=888777
        )

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result["ticket"], 888777)
        self.assertEqual(result["order"], 888777)
        self.assertEqual(result["ticket"], result["order"])

    def test_ticket_dan_order_identik_juga_saat_sukses_di_mode_placed(self):
        self.mocks["order_send"].return_value = make_result(
            mt5.TRADE_RETCODE_PLACED, order=101010
        )

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(result["ticket"], result["order"])
        self.assertEqual(result["ticket"], 101010)


# ----------------------------------------------------------------------
# 15. Refetch tick
# ----------------------------------------------------------------------

class TestRefetchTick(ExecutionTestCase):
    def test_refetch_gagal_pada_iterasi_kedua_tetap_pakai_harga_lama_tidak_crash(self):
        initial_tick = make_tick(bid=2000.00, ask=2000.50)
        live_tick_iter1 = make_tick(bid=2001.00, ask=2001.50)  # refetch mode ke-1 (IOC)

        self.mocks["symbol_info_tick"].side_effect = [initial_tick, live_tick_iter1, None]
        self.mocks["order_send"].side_effect = [
            make_result(mt5.TRADE_RETCODE_REQUOTE),  # mode IOC ditolak -> lanjut
            make_result(mt5.TRADE_RETCODE_DONE),      # mode RETURN sukses, refetch None
        ]

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertTrue(result["success"])
        # Harga yang dipakai adalah refetch TERAKHIR YANG VALID (iterasi 1),
        # BUKAN None dan BUKAN harga tick awal.
        self.assertEqual(result["price"], 2001.50)

        second_request = self.mocks["order_send"].call_args_list[1][0][0]
        self.assertEqual(second_request["price"], 2001.50)


# ----------------------------------------------------------------------
# 16. Urutan filling mode
# ----------------------------------------------------------------------

class TestFillingModeSequence(ExecutionTestCase):
    def test_urutan_order_send_mengikuti_persis_filling_modes(self):
        # Seluruh mode gagal supaya seluruh urutan FILLING_MODES benar-benar dicoba.
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_REJECT)

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        used_fillings = [
            call.args[0]["type_filling"]
            for call in self.mocks["order_send"].call_args_list
        ]
        self.assertEqual(
            used_fillings,
            [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_FOK],
        )

    def test_urutan_mengikuti_filling_modes_custom_satu_elemen(self):
        self._patch(patch.object(execution, "FILLING_MODES", [mt5.ORDER_FILLING_FOK]))
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_REJECT)

        result = execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(self.mocks["order_send"].call_count, 1)
        used_filling = self.mocks["order_send"].call_args[0][0]["type_filling"]
        self.assertEqual(used_filling, mt5.ORDER_FILLING_FOK)
        self.assertEqual(result, {"success": False, "reason": "ALL_FILLING_MODES_FAILED"})

    def test_urutan_mengikuti_filling_modes_custom_urutan_dibalik(self):
        self._patch(patch.object(
            execution, "FILLING_MODES",
            [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC],
        ))
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_REJECT)

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        used_fillings = [
            call.args[0]["type_filling"]
            for call in self.mocks["order_send"].call_args_list
        ]
        self.assertEqual(used_fillings, [mt5.ORDER_FILLING_FOK, mt5.ORDER_FILLING_IOC])


# ----------------------------------------------------------------------
# 17. Request Immutability
# ----------------------------------------------------------------------

class TestRequestImmutability(ExecutionTestCase):
    def test_filling_modes_tidak_berubah_setelah_send_order_sukses(self):
        custom_modes = [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_FOK]
        self._patch(patch.object(execution, "FILLING_MODES", custom_modes))
        snapshot = list(custom_modes)

        execution.send_order("BUY", 0.1, sl=1990.0, tp=2050.0, symbol=TEST_SYMBOL)

        self.assertEqual(execution.FILLING_MODES, snapshot)
        self.assertIs(execution.FILLING_MODES, custom_modes)

    def test_filling_modes_tidak_berubah_walau_seluruh_mode_gagal(self):
        custom_modes = [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_RETURN, mt5.ORDER_FILLING_FOK]
        self._patch(patch.object(execution, "FILLING_MODES", custom_modes))
        snapshot = list(custom_modes)
        self.mocks["order_send"].return_value = make_result(mt5.TRADE_RETCODE_REJECT)

        execution.send_order("BUY", 0.1, symbol=TEST_SYMBOL)

        self.assertEqual(execution.FILLING_MODES, snapshot)
        self.assertIs(execution.FILLING_MODES, custom_modes)


if __name__ == "__main__":
    unittest.main()


# ============================================================================
# CATATAN ARSITEKTUR (ringkasan temuan audit STEP 2 -- BUKAN bug yang
# dikunci/diabadikan sebagai kontrak oleh test suite ini, hanya
# didokumentasikan sesuai instruksi approval)
# ============================================================================
#
# 1. Tidak ada try/except di execution.py. Seluruh boundary MT5
#    (symbol_info_tick, order_send) diasumsikan hanya gagal dengan cara
#    mengembalikan None -- bila benar-benar me-raise (mis. IPC MT5
#    terputus di tengah panggilan), exception keluar mentah dari
#    send_order(). Ini konsisten dengan pola berlapis yang sudah ada di
#    main.py/test_main.py (run_trading_cycle() juga sengaja tidak
#    menangkap exception dari send_order() -- isolasi kegagalan adalah
#    tanggung jawab daemon loop di main()). Dikarakterisasi apa adanya
#    lewat TestOrderSendException & TestSymbolInfoTickException.
#
# 2. Parameter `lot` tidak dijaga sama sekali (berbeda dengan `signal`
#    dan `tick` yang dijaga eksplisit). lot=None -> TypeError mentah dari
#    float(lot) di baris pertama pembuatan `request`. Ini bukti langsung
#    dari Architecture Finding #1 yang sudah didokumentasikan di
#    test_main.py (calculate_lot() bisa mengembalikan None/0 tanpa guard
#    sebelum send_order() dipanggil). Dikarakterisasi lewat
#    TestLot.test_lot_none_menghasilkan_typeerror_mentah.
#
# 3. config.py: komentar di atas DRY_RUN menyatakan "Default True demi
#    keamanan", tapi nilai aktualnya `DRY_RUN: bool = False`. Kontradiksi
#    dokumentasi vs kode ini di luar cakupan execution.py/test_execution.py
#    -- TIDAK diubah oleh suite ini. Sebagai konsekuensi, suite ini TIDAK
#    PERNAH mengasumsikan nilai default DRY_RUN dari config.py; setiap
#    test mem-patch execution.DRY_RUN secara eksplisit sesuai skenario.
# ============================================================================
