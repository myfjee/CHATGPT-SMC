# BRE SMC GPT — XAUUSD OANDA

Bot edukasi untuk mengambil candle TradingView `OANDA:XAUUSD`, menghitung kondisi SMC dengan Python, meminta GPT mengevaluasi bukti, lalu mengirim laporan ke Telegram setiap 15 menit.

**Tidak melakukan transaksi otomatis. Tidak menjamin akurasi atau profit.**

## Isi paket

- `bot_xau.py` — data, perhitungan SMC, GPT review, Telegram.
- `requirements.txt` — dependensi Python.
- `.github/workflows/smc_bot.yml` — jadwal GitHub Actions.

## GitHub Secrets

Buka repository → Settings → Secrets and variables → Actions → New repository secret.

Tambahkan:

| Secret | Isi |
|---|---|
| `OPENAI_API_KEY` | API key OpenAI |
| `TELEGRAM_BOT_TOKEN` | Token bot Telegram |
| `TELEGRAM_CHAT_ID` | Chat ID tujuan |
| `TV_USERNAME` | (Opsional) username TradingView |
| `TV_PASSWORD` | (Opsional) password TradingView |

Jangan pernah memasukkan token/API key ke dalam file Python atau mengirimkannya lewat chat.

Opsional: di Settings → Secrets and variables → Variables, buat variable `OPENAI_MODEL` jika ingin memilih model API yang tersedia di akun. Default paket adalah `gpt-6.2-sol`; jika model tersebut tidak tersedia untuk project API Anda, ganti dengan model yang memang tercantum di dashboard/API account Anda.

## Cara pasang dari iPhone

1. Download ZIP dan ekstrak di aplikasi Files.
2. Buat repository GitHub baru atau gunakan repository khusus bot ini.
3. Upload seluruh isi folder hasil ekstrak ke root repository. Pastikan folder `.github/workflows/` ikut terunggah.
4. Tambahkan GitHub Secrets seperti tabel di atas.
5. Buka tab Actions dan aktifkan workflow jika GitHub meminta.
6. Pilih `BRE SMC GPT XAUUSD` → `Run workflow` untuk tes manual.
7. Buka hasil run. Jika gagal, buka job `scan` dan lihat log error.

## Jadwal

`*/15 * * * *` = menit 00, 15, 30, dan 45 setiap jam (UTC). GitHub Actions berjalan terjadwal dengan kemungkinan keterlambatan; ini bukan layanan real-time/tick-by-tick.

## Data TradingView / tvDatafeed

tvDatafeed adalah library komunitas yang mengambil data candle TradingView. Akses tanpa login dapat dibatasi, dan OANDA:XAUUSD harus tersedia pada sesi TradingView yang digunakan. Jika data tidak tersedia, periksa simbol/exchange dan kredensial TradingView. Jangan menganggap data berhasil hanya karena workflow berjalan.

## Metode dan batasan

- Trend H4/H1 menggunakan EMA 50/200.
- Swing/BOS menggunakan pivot yang telah terkonfirmasi.
- Liquidity sweep menggunakan high/low lookback.
- Candle confirmation menggunakan engulfing.
- FVG memakai pola tiga candle.
- Order Block adalah heuristik candle lawan sebelum break struktur, bukan deteksi institusional sempurna.
- Premium/Discount memakai midpoint range 50 candle H4.
- SL/TP adalah estimasi berbasis range/ATR, perlu verifikasi manual.
- GPT mengevaluasi hasil Python; GPT tidak diberi izin mengubah WAIT menjadi sinyal entry.

Uji dahulu di demo dan catat hasil minimal puluhan sinyal sebelum mempertimbangkan penggunaan real.
