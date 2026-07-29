"""
test_position_manager.py
========================================================================
Test langsung untuk position_manager.get_open_positions_or_none()
(ditambahkan pada sesi perbaikan P0 -- false close massal saat
positions_get() gagal total).

Cakupan sengaja dibatasi HANYA pada fungsi baru ini -- get_open_positions()
lama tidak diubah pada sesi ini sehingga tidak butuh test tambahan.

Konvensi mengikuti test_journal_sync.py: mock mt5.positions_get langsung
di level position_manager, tidak menyentuh terminal MT5 asli.
"""

import unittest
from unittest.mock import patch
from types import SimpleNamespace

import position_manager


class TestGetOpenPositionsOrNone(unittest.TestCase):
    def test_positions_get_returns_data_yields_list(self):
        """positions_get() sukses & berisi data -> list posisi apa adanya."""
        fake_position = SimpleNamespace(ticket=12345, symbol="XAUUSD")
        with patch.object(position_manager.mt5, "positions_get", return_value=(fake_position,)):
            result = position_manager.get_open_positions_or_none("XAUUSD")

        self.assertEqual(result, [fake_position])

    def test_positions_get_returns_empty_tuple_yields_empty_list_not_none(self):
        """positions_get() sukses tapi kosong (tuple KOSONG, bukan None) ->
        [] -- HARUS bisa dibedakan dari kegagalan (None). Ini titik krusial
        yang jadi alasan fungsi ini dibuat."""
        with patch.object(position_manager.mt5, "positions_get", return_value=()):
            result = position_manager.get_open_positions_or_none("XAUUSD")

        self.assertEqual(result, [])
        self.assertIsNotNone(result)

    def test_positions_get_fails_yields_none(self):
        """Dua mode kegagalan -- positions_get() mengembalikan None, dan
        positions_get() melempar exception -- keduanya SENGAJA menghasilkan
        None yang sama (lihat docstring get_open_positions_or_none: fungsi
        ini tidak mencoba membedakan lebih jauh lewat mt5.last_error())."""
        with self.subTest("positions_get() mengembalikan None"):
            with patch.object(position_manager.mt5, "positions_get", return_value=None):
                result = position_manager.get_open_positions_or_none("XAUUSD")
            self.assertIsNone(result)

        with self.subTest("positions_get() melempar exception"):
            with patch.object(position_manager.mt5, "positions_get",
                               side_effect=Exception("IPC error")):
                result = position_manager.get_open_positions_or_none("XAUUSD")
            self.assertIsNone(result)


if __name__ == "__main__":
    unittest.main()
