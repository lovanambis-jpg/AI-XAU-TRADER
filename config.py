import MetaTrader5 as mt5

# ==========================================
# SYMBOL & TIMEFRAME
# ==========================================

SYMBOL: str = "XAUUSD"

TIMEFRAME: int = mt5.TIMEFRAME_M15
# CATATAN AUDIT: variabel ini sebelumnya tidak dipakai di manapun
# (market_data.py memanggil mt5.TIMEFRAME_M15 / mt5.TIMEFRAME_H1 langsung).
# Tetap dipertahankan (tidak dihapus, sesuai instruksi), sebagai reserved
# config untuk mode single-timeframe di pengembangan berikutnya.

BARS: int = 500

# ==========================================
# RISK MANAGEMENT
# ==========================================

MAX_DRAWDOWN_PCT = 5.0      # Maksimal floating drawdown 5% dari Balance
MAX_DAILY_LOSS_PCT = 3.0    # Maksimal kerugian harian 3% dari Saldo Awal Hari Itu
MAX_CONSECUTIVE_LOSS = 3    # Maksimal loss beruntun (streak) sebelum berhenti
MIN_MARGIN_LEVEL = 150.0    # Batas aman Margin Level (%)
RISK_PERCENT: float = 1.0  # Ditulis dengan float untuk kejelasan kalkulasi persentase
RR: float = 2.0
ATR_SL_MULTIPLIER: float = 2.0  # jarak SL = ATR * ATR_SL_MULTIPLIER

# ==========================================
# EXECUTION
# ==========================================

MAGIC: int = 777
DEVIATION: int = 20  # dulu hardcode di execution.py, sekarang satu sumber kebenaran

# Alias agar kompatibel dengan journal_sync.py (yang mengimpor MAGIC_NUMBER, bukan MAGIC).
# PERBAIKAN AUDIT (Kritis): tanpa alias ini, `from config import MAGIC_NUMBER` di
# journal_sync.py gagal dengan ImportError saat main.py melakukan `import journal_sync`
# di level modul -- bot tidak bisa start sama sekali. Mengikuti pola alias yang sudah
# ada di bawah (TRADE_JOURNAL_PATH = JOURNAL_FILE) demi konsistensi & minimum blast
# radius: satu sumber kebenaran (MAGIC), journal_sync.py tidak perlu diubah.
MAGIC_NUMBER: int = MAGIC

# Urutan prioritas mode pengisian order saat eksekusi live
FILLING_MODES: list = [
    mt5.ORDER_FILLING_IOC,
    mt5.ORDER_FILLING_RETURN,
    mt5.ORDER_FILLING_FOK,
]

# Kalau True: order TIDAK dikirim ke MT5 (hanya disimulasikan & tetap dicatat
# ke journal). Set False saat sudah siap live/paper trading sungguhan.
# Default True demi keamanan (project masih tahap audit/backtesting).
DRY_RUN: bool = False

# ==========================================
# JOURNAL
# ==========================================

JOURNAL_FILE: str = "trade_journal.csv"

# Alias agar kompatibel dengan modul baru
TRADE_JOURNAL_PATH: str = JOURNAL_FILE

# ==========================================
# DAEMON / MAIN LOOP
# ==========================================

# Jeda (detik) antar siklus while True di main.py. Menentukan seberapa sering
# journal_sync.sync_all() dijalankan ulang DAN seberapa sering seluruh pipeline
# trading (fetch data -> indikator -> signal -> eksekusi) dievaluasi ulang.
LOOP_INTERVAL_SECONDS: int = 15