import os
import sys
import json
import traceback
from datetime import datetime, timezone, timedelta

import pandas as pd
import requests
from openai import OpenAI
from tvDatafeed import TvDatafeed, Interval

# BRE SMC GPT - XAUUSD OANDA
# SMC calculations are performed in Python; GPT evaluates the structured evidence.
# Educational scanner only. No orders are placed.

SYMBOL = "XAUUSD"
EXCHANGE = "OANDA"
MODEL = os.getenv("OPENAI_MODEL", "gpt-6.2-sol")

SWING = 5
LIQUIDITY_LOOKBACK = 12
EMA_FAST = 50
EMA_SLOW = 200
ENTRY_EMA = 20
ATR_PERIOD = 14


def env_required(name):
    value = os.getenv(name, "").strip()
    if not value:
        raise RuntimeError(f"GitHub Secret belum diisi: {name}")
    return value


def send_telegram(message):
    token = env_required("TELEGRAM_BOT_TOKEN")
    chat_id = env_required("TELEGRAM_CHAT_ID")
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    r = requests.post(url, data={"chat_id": chat_id, "text": message}, timeout=30)
    r.raise_for_status()
    payload = r.json()
    if not payload.get("ok"):
        raise RuntimeError(f"Telegram API error: {payload}")


def get_tv():
    username = os.getenv("TV_USERNAME", "").strip()
    password = os.getenv("TV_PASSWORD", "").strip()
    if username and password:
        return TvDatafeed(username, password)
    return TvDatafeed()


def get_candles(tv, interval, count=500):
    df = tv.get_hist(
        symbol=SYMBOL,
        exchange=EXCHANGE,
        interval=interval,
        n_bars=count
    )
    if df is None or not isinstance(df, pd.DataFrame) or df.empty:
        raise RuntimeError(f"Data {EXCHANGE}:{SYMBOL} {interval} tidak tersedia.")
    df = df.copy()
    df.columns = [str(c).lower() for c in df.columns]
    needed = ["open", "high", "low", "close", "volume"]
    missing = [c for c in needed if c not in df.columns]
    if missing:
        raise RuntimeError(f"Kolom candle hilang: {missing}")
    df = df[needed].sort_index()
    df = df[~df.index.duplicated(keep="last")].dropna()
    # get_hist can include the still-forming last candle; exclude it conservatively.
    if len(df) > 2:
        df = df.iloc[:-1]
    if len(df) < 220:
        raise RuntimeError(f"Candle {interval} kurang: {len(df)} (butuh minimal 220).")
    return df


def ema(series, period):
    return series.ewm(span=period, adjust=False).mean()


def trend(df):
    fast = ema(df["close"], EMA_FAST).iloc[-1]
    slow = ema(df["close"], EMA_SLOW).iloc[-1]
    if fast > slow:
        return "BULLISH"
    if fast < slow:
        return "BEARISH"
    return "NEUTRAL"


def atr_value(df):
    prev = df["close"].shift(1)
    tr = pd.concat([
        df["high"] - df["low"],
        (df["high"] - prev).abs(),
        (df["low"] - prev).abs()
    ], axis=1).max(axis=1)
    value = tr.rolling(ATR_PERIOD).mean().iloc[-1]
    if pd.isna(value) or value <= 0:
        raise RuntimeError("ATR tidak valid.")
    return float(value)


def latest_confirmed_pivot(series, is_high=True):
    # Pivot is confirmed only after SWING bars have formed to its right.
    if len(series) < SWING * 2 + 3:
        return None
    values = series.to_numpy(dtype=float)
    end = len(values) - SWING
    for i in range(end - 1, SWING - 1, -1):
        window = values[i-SWING:i+SWING+1]
        if is_high and values[i] == max(window):
            return float(values[i])
        if not is_high and values[i] == min(window):
            return float(values[i])
    return None


def structure(df):
    ph = latest_confirmed_pivot(df["high"], True)
    pl = latest_confirmed_pivot(df["low"], False)
    close = float(df["close"].iloc[-1])
    prev = float(df["close"].iloc[-2])
    bos_up = ph is not None and close > ph and prev <= ph
    bos_down = pl is not None and close < pl and prev >= pl
    if bos_up:
        bias = "BULLISH_BREAK"
    elif bos_down:
        bias = "BEARISH_BREAK"
    elif ph is not None and pl is not None and close > (ph + pl) / 2:
        bias = "UPPER_RANGE"
    elif ph is not None and pl is not None:
        bias = "LOWER_RANGE"
    else:
        bias = "UNDEFINED"
    return {
        "bias": bias,
        "bos_up": bool(bos_up),
        "bos_down": bool(bos_down),
        "last_confirmed_swing_high": ph,
        "last_confirmed_swing_low": pl
    }


def liquidity(df):
    prev = df.iloc[-LIQUIDITY_LOOKBACK-1:-1]
    cur = df.iloc[-1]
    prev_low = float(prev["low"].min())
    prev_high = float(prev["high"].max())
    return {
        "sweep_low": bool(cur["low"] < prev_low and cur["close"] > prev_low),
        "sweep_high": bool(cur["high"] > prev_high and cur["close"] < prev_high),
        "reference_low": prev_low,
        "reference_high": prev_high
    }


def candle_confirmation(df):
    c, p = df.iloc[-1], df.iloc[-2]
    bull = (c.close > c.open and p.close < p.open and
            c.close > p.open and c.open <= p.close)
    bear = (c.close < c.open and p.close > p.open and
            c.close < p.open and c.open >= p.close)
    return {"bullish_engulfing": bool(bull), "bearish_engulfing": bool(bear)}


def detect_fvg(df):
    # Three-candle imbalance, based on the latest closed candle.
    a, c = df.iloc[-3], df.iloc[-1]
    if c.low > a.high:
        return {"type": "BULLISH FVG", "low": float(a.high), "high": float(c.low)}
    if c.high < a.low:
        return {"type": "BEARISH FVG", "low": float(c.high), "high": float(a.low)}
    return None


def detect_order_block(df, direction, lookback=20):
    # Heuristic OB: latest opposite-colour candle before a confirmed structure break.
    st = structure(df)
    if direction == "BUY" and not st["bos_up"]:
        return None
    if direction == "SELL" and not st["bos_down"]:
        return None
    recent = df.iloc[-lookback-1:-1]
    for _, row in recent.iloc[::-1].iterrows():
        if direction == "BUY" and row.close < row.open:
            return {"type": "BULLISH OB", "low": float(row.low), "high": float(row.high)}
        if direction == "SELL" and row.close > row.open:
            return {"type": "BEARISH OB", "low": float(row.low), "high": float(row.high)}
    return None


def premium_discount(df):
    recent = df.iloc[-50:]
    hi, lo = float(recent.high.max()), float(recent.low.min())
    eq = (hi + lo) / 2
    price = float(df.close.iloc[-1])
    return {
        "range_high": hi, "range_low": lo, "equilibrium": eq,
        "zone": "DISCOUNT" if price < eq else "PREMIUM"
    }


def safe_float(value):
    if value is None:
        return None
    try:
        value = float(value)
        return value if pd.notna(value) else None
    except (TypeError, ValueError):
        return None


def python_smc(h4, h1, m15, m5):
    t4, t1 = trend(h4), trend(h1)
    s15, s5 = structure(m15), structure(m5)
    l15, l5 = liquidity(m15), liquidity(m5)
    c15, c5 = candle_confirmation(m15), candle_confirmation(m5)
    pd_zone = premium_discount(h4)
    price = float(m5.close.iloc[-1])
    ema20 = float(ema(m5.close, ENTRY_EMA).iloc[-1])
    atr = atr_value(m5)

    bullish_htf = t4 == "BULLISH" and t1 == "BULLISH"
    bearish_htf = t4 == "BEARISH" and t1 == "BEARISH"

    m15_buy = bullish_htf and pd_zone["zone"] == "DISCOUNT" and (
        l15["sweep_low"] or s15["bos_up"]
    ) and (c15["bullish_engulfing"] or s15["bos_up"])

    m15_sell = bearish_htf and pd_zone["zone"] == "PREMIUM" and (
        l15["sweep_high"] or s15["bos_down"]
    ) and (c15["bearish_engulfing"] or s15["bos_down"])

    m5_buy = (l5["sweep_low"] or c5["bullish_engulfing"] or s5["bos_up"]) and price > ema20
    m5_sell = (l5["sweep_high"] or c5["bearish_engulfing"] or s5["bos_down"]) and price < ema20

    signal = "WAIT"
    reasons = ["Konfirmasi lengkap belum tersedia; tidak memaksakan entry."]
    sl = tp1 = tp2 = None

    if m15_buy and m5_buy:
        signal = "BUY"
        reasons = ["H4/H1 bullish", "Harga di Discount", "Setup M15 valid", "Konfirmasi M5 valid"]
        sl = min(float(m5.low.iloc[-12:].min()), price - 1.2 * atr)
        risk = price - sl
        if risk > 0:
            tp1, tp2 = price + 1.5 * risk, price + 2.0 * risk
    elif m15_sell and m5_sell:
        signal = "SELL"
        reasons = ["H4/H1 bearish", "Harga di Premium", "Setup M15 valid", "Konfirmasi M5 valid"]
        sl = max(float(m5.high.iloc[-12:].max()), price + 1.2 * atr)
        risk = sl - price
        if risk > 0:
            tp1, tp2 = price - 1.5 * risk, price - 2.0 * risk

    ob = detect_order_block(m5, signal) if signal in ("BUY", "SELL") else None
    fvg = detect_fvg(m5)

    return {
        "signal": signal, "price": price, "trend_h4": t4, "trend_h1": t1,
        "structure_m15": s15, "structure_m5": s5,
        "liquidity_m15": l15, "liquidity_m5": l5,
        "candle_m15": c15, "candle_m5": c5,
        "premium_discount": pd_zone, "order_block_m5": ob, "fvg_m5": fvg,
        "reasons": reasons, "sl": safe_float(sl),
        "tp1": safe_float(tp1), "tp2": safe_float(tp2),
        "m15_setup_buy": bool(m15_buy), "m15_setup_sell": bool(m15_sell),
        "m5_confirm_buy": bool(m5_buy), "m5_confirm_sell": bool(m5_sell)
    }


def candle_payload(df, limit):
    out = []
    for idx, row in df.tail(limit).iterrows():
        out.append({
            "time": str(idx),
            "open": round(float(row.open), 3),
            "high": round(float(row.high), 3),
            "low": round(float(row.low), 3),
            "close": round(float(row.close), 3),
            "volume": safe_float(row.volume)
        })
    return out


def gpt_review(result, m15, m5):
    api_key = env_required("OPENAI_API_KEY")
    client = OpenAI(api_key=api_key, timeout=60, max_retries=2)

    evidence = {
        "python_smc": result,
        "last_12_closed_m15_candles": candle_payload(m15, 12),
        "last_15_closed_m5_candles": candle_payload(m5, 15)
    }

    instructions = """
Kamu adalah evaluator analisis XAUUSD yang memahami Smart Money Concepts.
Evaluasi hanya data yang diberikan. Jangan mengarang harga, candle, level, berita,
atau kondisi yang tidak ada dalam data. Python adalah mesin deteksi; tugasmu
memeriksa konsistensi dan menjelaskan kualitas bukti, bukan mengarang sinyal.

Aturan keputusan:
- Jika python_smc.signal adalah WAIT, keputusan akhir WAJIB WAIT.
- Jika data H4/H1 tidak searah, keputusan akhir WAIT.
- Jika sinyal BUY/SELL tetapi bukti candle/struktur bertentangan atau tidak cukup,
  turunkan keputusan menjadi WAIT.
- Jangan mengubah WAIT menjadi BUY/SELL.
- Jangan menyebut setup "tinggi" hanya karena ada banyak indikator.
- Level entry/SL/TP hanya boleh mengutip angka yang disediakan Python.
- Ini analisis edukasi, bukan jaminan profit atau instruksi auto-trading.

Balas ringkas dalam Bahasa Indonesia dengan format:
🤖 GPT MARKET REVIEW
Bias H4/H1:
Struktur M15/M5:
Liquidity:
Order Block/FVG:
Premium/Discount:
Evaluasi:
KEPUTUSAN AKHIR: BUY / SELL / WAIT
Kualitas bukti: RENDAH / SEDANG / TINGGI
Alasan:
"""
    response = client.responses.create(
        model=MODEL,
        instructions=instructions,
        input=json.dumps(evidence, ensure_ascii=False, default=str)
    )
    text_out = getattr(response, "output_text", None)
    if not text_out:
        raise RuntimeError("GPT API tidak mengembalikan teks.")
    return text_out.strip()


def build_report(result, review):
    now = datetime.now(timezone(timedelta(hours=7))).strftime("%d-%m-%Y %H:%M WIB")
    lines = [
        "━━━━━━━━━━━━━━━━━━",
        "BRE SMC GPT | XAUUSD",
        "━━━━━━━━━━━━━━━━━━",
        now,
        f"Source: {EXCHANGE}:{SYMBOL} via TradingView",
        f"Price (M5 last closed): {result['price']:.2f}",
        "",
        f"PYTHON SMC SIGNAL: {result['signal']}",
        f"H4: {result['trend_h4']} | H1: {result['trend_h1']}",
        f"M15 structure: {result['structure_m15']['bias']}",
        f"M5 structure: {result['structure_m5']['bias']}",
        f"Premium/Discount: {result['premium_discount']['zone']}",
        f"Equilibrium H4 range: {result['premium_discount']['equilibrium']:.2f}",
        f"M15 sweep low/high: {result['liquidity_m15']['sweep_low']} / {result['liquidity_m15']['sweep_high']}",
        f"M5 sweep low/high: {result['liquidity_m5']['sweep_low']} / {result['liquidity_m5']['sweep_high']}",
    ]
    ob = result["order_block_m5"]
    fvg = result["fvg_m5"]
    if ob:
        lines.append(f"{ob['type']}: {ob['low']:.2f} - {ob['high']:.2f}")
    if fvg:
        lines.append(f"{fvg['type']}: {fvg['low']:.2f} - {fvg['high']:.2f}")
    if result["signal"] in ("BUY", "SELL") and result["sl"] is not None:
        lines += [
            "",
            "PYTHON TRADE PLAN (reference only)",
            f"Entry reference: {result['price']:.2f}",
            f"SL: {result['sl']:.2f}",
            f"TP1: {result['tp1']:.2f}",
            f"TP2: {result['tp2']:.2f}"
        ]
    lines += ["", review, "", "Catatan: scanner edukasi; verifikasi manual. Bukan auto-trading."]
    return "\n".join(lines)


def main():
    print("Starting BRE SMC GPT...")
    tv = get_tv()
    print("Downloading OANDA:XAUUSD candles...")
    h4 = get_candles(tv, Interval.in_4_hour, 350)
    h1 = get_candles(tv, Interval.in_1_hour, 350)
    m15 = get_candles(tv, Interval.in_15_minute, 350)
    m5 = get_candles(tv, Interval.in_5_minute, 350)

    print("Calculating Python SMC...")
    result = python_smc(h4, h1, m15, m5)
    print("Requesting GPT review...")
    review = gpt_review(result, m15, m5)
    report = build_report(result, review)
    print(report)
    print("Sending Telegram...")
    send_telegram(report)
    print("SUCCESS")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print("BOT ERROR:", repr(exc))
        traceback.print_exc()
        # Best-effort error notification; don't expose secrets.
        try:
            send_telegram(
                "⚠️ BRE SMC GPT ERROR\n"
                f"{type(exc).__name__}: {str(exc)[:700]}\n"
                "Periksa GitHub Actions > workflow run > logs."
            )
        except Exception as notify_exc:
            print("Telegram error notification failed:", repr(notify_exc))
        sys.exit(1)
