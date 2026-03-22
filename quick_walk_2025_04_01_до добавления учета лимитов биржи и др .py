# quick_walk_2025_04_01.py

import os, time, math, json, logging, hashlib
from dataclasses import dataclass
from datetime import datetime, timezone
from bisect import bisect_left

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

# -----------------------
# НАСТРОЙКИ
# -----------------------

# Диапазон (если END_DATE пустая, берём "сейчас")
START_DATE = "2026-01-01"
END_DATE = ""   # например "2026-02-25" или "" = по сегодня
RANGE_KEY = f"{START_DATE}_to_{(END_DATE or 'now')}"

def to_ms_end(dt_str_yyyy_mm_dd: str) -> int:
    # конец дня 23:59:59.999 UTC
    dt = datetime.strptime(dt_str_yyyy_mm_dd, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int((dt.timestamp() + 24*60*60) * 1000 - 1)

if END_DATE:
    END_TS_MS = to_ms_end(END_DATE)
else:
    END_TS_MS = int(time.time() * 1000)

BASE_URL = "https://fapi.binance.com"

CACHE_DIR_BASE = "./cache_klines"
CHECKPOINT_DIR_BASE = "./checkpoints"
RUNS_DIR_BASE = "./runs"

CACHE_DIR = os.path.join(CACHE_DIR_BASE, RANGE_KEY)
CHECKPOINT_DIR = os.path.join(CHECKPOINT_DIR_BASE, RANGE_KEY)
RUNS_DIR = os.path.join(RUNS_DIR_BASE, RANGE_KEY)

OUT_XLSM_FILE = "results_from_2026_01_01.xlsm"
APPEND_SNAPSHOT_SHEETS = True
SAVE_PROGRESS_EACH_SYMBOL = True

# Как часто печатать прогресс (сек)
PROGRESS_EVERY_SEC = 60

# Как часто сохранять checkpoint по комбо
CHECKPOINT_EVERY_COMBOS = 10

# Список монет (пока вручную)
# SYMBOLS = ["AAVEUSDT", "ETHUSDT"]  # ← у тебя сейчас так
SYMBOLS = ["AAVEUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "LINKUSDT", "AVAXUSDT", "LTCUSDT"]

# Комиссия 0.05% вход + 0.05% выход
FEE_RATE = 0.0005
# Slippage: в bps (basis points). 1 bps = 0.01% = 0.0001
SLIPPAGE_BPS = 2
SLIPPAGE_RATE = SLIPPAGE_BPS * 0.0001

# Итого издержки на round-trip (вход+выход): fees + slippage
COST_RATE_ROUNDTRIP = 2.0 * (FEE_RATE + SLIPPAGE_RATE)

# Перебор параметров
DELTA_THRESHOLDS = [0.12, 0.14, 0.16, 0.18]
MIN_SCORES = [60.0, 66.0, 72.0]
CONF_LONG_MINS = [55.0, 57.5, 60.0]
CONF_SHORT_MAXS = [45.0, 42.5, 40.0]
SL_MULTS = [1.0, 1.2]
TP_MULTS = [2.0, 2.4]
EXIT_MODES = ["SLTP_ONLY", "SLTP_PLUS_LOGIC"]

# Bayes/ATR
BBSMA_PERIOD = 20
ALPHA_MAIN = 0.25
ALPHA_CONF = 0.15
ATR_PERIOD = 20

# Логический выход (крестик)
EXIT_R_LONG = 45.0
EXIT_R_SHORT = 55.0
EXIT_DELTA_LONG = -0.12
EXIT_DELTA_SHORT = 0.12

# Дельта-окно (5 минут)
DELTA_WIN_MIN = 5

MIN_TRADES_FOR_TOP = 20

# -----------------------
# ЛОГИРОВАНИЕ
# -----------------------
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger("BackTest")

# -----------------------
# УТИЛИТЫ
# -----------------------
def ensure_dir(p):
    os.makedirs(p, exist_ok=True)

def to_ms(dt_str_yyyy_mm_dd: str) -> int:
    dt = datetime.strptime(dt_str_yyyy_mm_dd, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)

START_TS_MS = to_ms(START_DATE)

def params_signature() -> str:
    sig = {
        "START_DATE": START_DATE,
        "DELTA_THRESHOLDS": DELTA_THRESHOLDS,
        "MIN_SCORES": MIN_SCORES,
        "CONF_LONG_MINS": CONF_LONG_MINS,
        "CONF_SHORT_MAXS": CONF_SHORT_MAXS,
        "SL_MULTS": SL_MULTS,
        "TP_MULTS": TP_MULTS,
        "EXIT_MODES": EXIT_MODES,
        "BBSMA_PERIOD": BBSMA_PERIOD,
        "ALPHA_MAIN": ALPHA_MAIN,
        "ALPHA_CONF": ALPHA_CONF,
        "ATR_PERIOD": ATR_PERIOD,
        "DELTA_WIN_MIN": DELTA_WIN_MIN,
    }
    s = json.dumps(sig, sort_keys=True)
    return hashlib.md5(s.encode("utf-8")).hexdigest()[:10]

RUN_KEY = f"{RANGE_KEY}_{params_signature()}"
RESULTS_JSONL = os.path.join(RUNS_DIR, f"results_{RUN_KEY}.jsonl")

def checkpoint_path(symbol: str) -> str:
    ensure_dir(CHECKPOINT_DIR)
    return os.path.join(CHECKPOINT_DIR, f"chk_{RUN_KEY}_{symbol}.json")

def safe_write_json(path: str, obj: dict):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
    os.replace(tmp, path)

def load_checkpoint(symbol: str) -> dict:
    p = checkpoint_path(symbol)
    if not os.path.exists(p):
        return {"run_key": RUN_KEY, "symbol": symbol, "last_combo_done": 0, "done": False, "updated_utc": None}
    with open(p, "r", encoding="utf-8") as f:
        obj = json.load(f)
    if obj.get("run_key") != RUN_KEY:
        return {"run_key": RUN_KEY, "symbol": symbol, "last_combo_done": 0, "done": False, "updated_utc": None}
    return obj

def save_checkpoint(symbol: str, last_combo_done: int, done: bool):
    p = checkpoint_path(symbol)
    obj = {
        "run_key": RUN_KEY,
        "symbol": symbol,
        "last_combo_done": int(last_combo_done),
        "done": bool(done),
        "updated_utc": datetime.now(timezone.utc).isoformat()
    }
    safe_write_json(p, obj)

def append_jsonl(path: str, obj: dict):
    ensure_dir(RUNS_DIR)
    with open(path, "a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")

# -----------------------
# ЗАГРУЗКА СВЕЧЕЙ
# -----------------------
def cache_path(symbol, interval):
    ensure_dir(CACHE_DIR)
    return os.path.join(CACHE_DIR, f"{symbol}_{interval}_{RANGE_KEY}.json")

def fetch_klines(symbol: str, interval: str, start_ms: int, end_ms: int):
    out = []
    limit = 1500
    t = start_ms
    log.info(f"  Качаю {symbol} {interval} с {START_DATE} (может занять время)...")
    while True:
        params = {"symbol": symbol, "interval": interval, "startTime": t, "endTime": end_ms, "limit": limit}
        r = requests.get(BASE_URL + "/fapi/v1/klines", params=params, timeout=20)
        r.raise_for_status()
        data = r.json()
        if not data:
            break
        out.extend(data)
        last_open = data[-1][0]
        t = last_open + 1
        if last_open >= end_ms or len(data) < limit:
            break
    log.info(f"  Загружено {len(out)} свечей {interval} для {symbol}")
    return out

def load_klines(symbol: str, interval: str):
    p = cache_path(symbol, interval)
    if os.path.exists(p):
        log.info(f"  {symbol} {interval} из кэша...")
        with open(p, "r", encoding="utf-8") as f:
            data = json.load(f)
        log.info(f"  {symbol} {interval}: {len(data)} свечей")
        return data
    data = fetch_klines(symbol, interval, START_TS_MS, END_TS_MS)
    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data

def kline_to_ohlcv(k):
    return {"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]), "v": float(k[5])}

# -----------------------
# МАТЕМАТИКА / ПРЕДВЫЧИСЛЕНИЯ
# -----------------------
def tanh_like(x: float) -> float:
    xc = max(-20.0, min(x, 20.0))
    e2x = math.exp(2.0 * xc)
    return (e2x - 1.0) / (e2x + 1.0)

def bayes_red_series(closes, alpha):
    """
    Возвращает массив red (0..100) той же длины, что closes.
    """
    red = 50.0
    out = []
    for i in range(len(closes)):
        if i < BBSMA_PERIOD + 1:
            out.append(red)
            continue
        arr = closes[i-BBSMA_PERIOD+1:i+1]  # BBSMA_PERIOD значений
        sma = sum(arr) / len(arr)
        mean = sma
        var = sum((x - mean) ** 2 for x in arr) / len(arr)
        std = math.sqrt(var) + 1e-9
        z = (arr[-1] - sma) / std
        likelihood = 50.0 + 50.0 * tanh_like(z * 0.8)
        new_red = red * (1.0 - alpha) + likelihood * alpha
        red = new_red
        out.append(red)
    return out

def atr_sma_series(c15):
    """
    TR -> SMA(ATR_PERIOD). Возвращает atr[i] для каждого 15m бара.
    """
    n = len(c15)
    tr = [0.0] * n
    for i in range(1, n):
        h, l = c15[i]["h"], c15[i]["l"]
        prev_c = c15[i-1]["c"]
        tr[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))

    atr = [0.0] * n
    s = 0.0
    for i in range(n):
        s += tr[i]
        if i >= ATR_PERIOD:
            s -= tr[i-ATR_PERIOD]
        if i >= ATR_PERIOD:
            atr[i] = s / ATR_PERIOD
        else:
            atr[i] = 0.0
    return atr

def delta5_series(c15, c1m):
    """
    Предвычисляет delta5 для каждого 15m бара через prefix sums 1m (O(n)).
    """
    times = [c["t"] for c in c1m]
    up_pref = [0.0]
    dn_pref = [0.0]
    up = 0.0
    dn = 0.0
    for c in c1m:
        if c["c"] > c["o"]:
            up += c["v"]
        elif c["c"] < c["o"]:
            dn += c["v"]
        up_pref.append(up)
        dn_pref.append(dn)

    out = [0.0] * len(c15)
    win_ms = DELTA_WIN_MIN * 60_000

    for i in range(len(c15)):
        end_bar = c15[i]["t"] + 15 * 60_000  # конец 15m бара по openTime
        start = end_bar - win_ms

        ie = bisect_left(times, end_bar)
        is_ = bisect_left(times, start)

        u = up_pref[ie] - up_pref[is_]
        d = dn_pref[ie] - dn_pref[is_]
        s = u + d
        out[i] = (u - d) / s if s > 0 else 0.0

    return out

def r30_on_15m(c15, c30):
    """
    Делает r30 для каждого 15m бара: берём последнее значение red на 30m,
    которое <= текущему t15.
    """
    closes30 = [c["c"] for c in c30]
    red30 = bayes_red_series(closes30, ALPHA_CONF)

    out = [50.0] * len(c15)
    j = 0
    last = 50.0
    for i in range(len(c15)):
        t15 = c15[i]["t"]
        while j < len(c30) and c30[j]["t"] <= t15:
            last = red30[j]
            j += 1
        out[i] = last
    return out

def precompute_for_symbol(c15, c30, c1m):
    log.info("  Предвычисляю r15/r30/atr/delta5 (один раз на монету)...")
    closes15 = [c["c"] for c in c15]
    r15 = bayes_red_series(closes15, ALPHA_MAIN)
    r30 = r30_on_15m(c15, c30)
    atr = atr_sma_series(c15)
    d5 = delta5_series(c15, c1m)
    log.info("  Предвычисления готовы.")
    return r15, r30, atr, d5

# -----------------------
# ПЕРЕБОР / СИМУЛЯЦИЯ (БЫСТРО)
# -----------------------
def iter_combos():
    for exit_mode in EXIT_MODES:
        for delta_th in DELTA_THRESHOLDS:
            for min_score in MIN_SCORES:
                for conf_l in CONF_LONG_MINS:
                    for conf_s in CONF_SHORT_MAXS:
                        for slm in SL_MULTS:
                            for tpm in TP_MULTS:
                                yield (exit_mode, delta_th, min_score, conf_l, conf_s, slm, tpm)

def total_combos():
    return (len(EXIT_MODES)*len(DELTA_THRESHOLDS)*len(MIN_SCORES)*
            len(CONF_LONG_MINS)*len(CONF_SHORT_MAXS)*len(SL_MULTS)*len(TP_MULTS))

def simulate_combo_fast(c15, r15, r30, atr, d5, delta_th, min_score, conf_l, conf_s, sl_mult, tp_mult, exit_mode):
    equity = 1.0
    peak = 1.0
    max_dd = 0.0
    pos = 0
    entry = 0.0
    trades = 0

    for i in range(len(c15)):
        cl = c15[i]["c"]
        hi = c15[i]["h"]
        lo = c15[i]["l"]

        rm = r15[i]
        rc = r30[i]
        a = atr[i]
        d = d5[i]

        # side
        long_main = (rm >= 65.0) and (d >= delta_th)
        short_main = (rm <= 35.0) and (d <= -delta_th)
        side = 1 if long_main else (-1 if short_main else 0)

        # confirm
        confirm_ok = (rc >= conf_l) if side == 1 else ((rc <= conf_s) if side == -1 else False)

        # score
        if side == 1:
            trend_main = (rm - 50.0) / 50.0
            trend_conf = (rc - 50.0) / 50.0
        elif side == -1:
            trend_main = (50.0 - rm) / 50.0
            trend_conf = (50.0 - rc) / 50.0
        else:
            trend_main = trend_conf = 0.0

        delta_strength = min(abs(d) / max(delta_th, 1e-9), 2.0) / 2.0
        score = 100.0 * (
            0.45 * max(0.0, min(trend_main, 1.0)) +
            0.25 * max(0.0, min(trend_conf, 1.0)) +
            0.30 * max(0.0, min(delta_strength, 1.0))
        )

        # exits: SL/TP in-bar
        if pos != 0 and a > 0:
            if pos == 1:
                sl = entry - sl_mult * a
                tp = entry + tp_mult * a
                hit_sl = lo <= sl
                hit_tp = hi >= tp
                if hit_sl or hit_tp:
                    exit_px = sl if (hit_sl and hit_tp) else (sl if hit_sl else tp)
                    ret = (exit_px - entry) / entry - COST_RATE_ROUNDTRIP
                    equity *= (1.0 + ret)
                    pos = 0
                    trades += 1
            else:
                sl = entry + sl_mult * a
                tp = entry - tp_mult * a
                hit_sl = hi >= sl
                hit_tp = lo <= tp
                if hit_sl or hit_tp:
                    exit_px = sl if (hit_sl and hit_tp) else (sl if hit_sl else tp)
                    ret = (entry - exit_px) / entry - COST_RATE_ROUNDTRIP
                    equity *= (1.0 + ret)
                    pos = 0
                    trades += 1

        # logic exit on close
        if pos != 0 and exit_mode == "SLTP_PLUS_LOGIC":
            if pos == 1 and ((rm <= EXIT_R_LONG) or (d <= EXIT_DELTA_LONG)):
                ret = (cl - entry) / entry - COST_RATE_ROUNDTRIP
                equity *= (1.0 + ret)
                pos = 0
                trades += 1
            elif pos == -1 and ((rm >= EXIT_R_SHORT) or (d >= EXIT_DELTA_SHORT)):
                ret = (entry - cl) / entry - COST_RATE_ROUNDTRIP
                equity *= (1.0 + ret)
                pos = 0
                trades += 1

        # entry
        if pos == 0 and side != 0 and confirm_ok and score >= min_score and a > 0:
            entry = cl
            pos = side

        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        max_dd = max(max_dd, dd)

    return trades, (equity - 1.0) * 100.0, max_dd * 100.0

# -----------------------
# EXCEL (как раньше)
# -----------------------
def _unique_sheet_name(wb, base):
    name = base[:31]
    if name not in wb.sheetnames:
        return name
    i = 2
    while True:
        suffix = f"_{i}"
        cand = (base[:31-len(suffix)] + suffix)
        if cand not in wb.sheetnames:
            return cand
        i += 1

def write_table(ws, headers, rows, col_width=14):
    ws.append(headers)
    for r in rows:
        ws.append(r)
    for col in range(1, len(headers)+1):
        ws.column_dimensions[get_column_letter(col)].width = col_width

def load_results_jsonl(path: str):
    if not os.path.exists(path):
        return []
    out = []
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                out.append(json.loads(line))
    # de-dup by (symbol, combo_index)
    seen = set()
    uniq = []
    for r in out:
        k = (r.get("symbol"), int(r.get("combo_index", 0)))
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    return uniq

def build_excel(progress_only=False):
    ensure_dir(RUNS_DIR)
    allr = load_results_jsonl(RESULTS_JSONL)
    if not allr:
        log.info("Excel: пока нет результатов для записи.")
        return

    rows_all = []
    for r in allr:
        rank = float(r["pnl_pct"]) - 0.7 * float(r["max_dd_pct"])
        eligible = 1 if int(r["trades"]) >= MIN_TRADES_FOR_TOP else 0
        rows_all.append([
            r["symbol"], r["exit_mode"], r["delta_th"], r["min_score"], r["conf_l"], r["conf_s"],
            r["sl_mult"], r["tp_mult"], int(r["trades"]),
            round(float(r["pnl_pct"]), 2), round(float(r["max_dd_pct"]), 2), round(rank, 2),
            eligible, int(r["combo_index"])
        ])
    rows_all.sort(key=lambda x: x[11], reverse=True)

    best = {}
    for row in rows_all:
        sym = row[0]
        if row[12] != 1:
            continue
        if sym not in best:
            best[sym] = row

    top_rows = []
    for sym, row in sorted(best.items(), key=lambda kv: kv[1][11], reverse=True)[:5]:
        params_txt = f"delta={row[2]}, minScore={row[3]}, confL={row[4]}, confS={row[5]}, SLx={row[6]}, TPx={row[7]}"
        top_rows.append([sym, row[1], params_txt, row[8], row[9], row[10], row[11]])

    if os.path.exists(OUT_XLSM_FILE):
        wb = load_workbook(OUT_XLSM_FILE, keep_vba=True)
    else:
        wb = Workbook()
        if wb.active and wb.active.title == "Sheet":
            wb.remove(wb.active)

    def replace_sheet(title):
        if title in wb.sheetnames:
            wb.remove(wb[title])
        return wb.create_sheet(title)

    wsP = replace_sheet("Progress_All")
    headers_all = ["symbol","exit_mode","delta_th","min_score","conf_l","conf_s","sl_mult","tp_mult","trades","pnl_pct","max_dd_pct","rank","eligible","combo_index"]
    write_table(wsP, headers_all, rows_all, col_width=14)

    wsT = replace_sheet("Progress_Top")
    headers_top = ["symbol","best_exit_mode","best_params","trades","pnl_pct","max_dd_pct","rank"]
    write_table(wsT, headers_top, top_rows, col_width=22)

    if (not progress_only) and APPEND_SNAPSHOT_SHEETS:
        tag = datetime.now(timezone.utc).strftime("%y%m%d_%H%M")
        safe_range = RANGE_KEY.replace("-", "").replace(":", "").replace("/", "")
        all_name = _unique_sheet_name(wb, f"All_{safe_range}_{tag}")
        top_name = _unique_sheet_name(wb, f"Top_{safe_range}_{tag}")
        wsA = wb.create_sheet(all_name)
        write_table(wsA, headers_all, rows_all, col_width=14)
        wsB = wb.create_sheet(top_name)
        write_table(wsB, headers_top, top_rows, col_width=22)

    wb.save(OUT_XLSM_FILE)

# -----------------------
# MAIN
# -----------------------
def run():
    log.info("="*60)
    log.info("СТАРТ backtest + checkpoint/resume (FAST)")
    log.info(f"RUN_KEY: {RUN_KEY}")
    log.info(f"Монет: {len(SYMBOLS)}")
    log.info(f"Комбинаций на монету: {total_combos()}")
    log.info("="*60)

    for idx, sym in enumerate(SYMBOLS, 1):
        chk = load_checkpoint(sym)
        if chk.get("done"):
            log.info(f"[{idx}/{len(SYMBOLS)}] {sym}: уже готово, пропускаю.")
            continue

        last_done = int(chk.get("last_combo_done", 0))
        log.info(f"\n[{idx}/{len(SYMBOLS)}] === {sym} ===")
        if last_done > 0:
            log.info(f"  RESUME: уже сделано {last_done}/{total_combos()} комбинаций, продолжаю...")

        c15 = [kline_to_ohlcv(k) for k in load_klines(sym, "15m")]
        c30 = [kline_to_ohlcv(k) for k in load_klines(sym, "30m")]
        c1m = [kline_to_ohlcv(k) for k in load_klines(sym, "1m")]

        r15, r30, atr, d5 = precompute_for_symbol(c15, c30, c1m)

        combo_index = 0
        last_success_combo = last_done
        t0 = time.time()
        last_progress_ts = time.time()

        try:
            for (exit_mode, delta_th, min_score, conf_l, conf_s, slm, tpm) in iter_combos():
                combo_index += 1
                if combo_index <= last_done:
                    continue

                trades, pnl, dd = simulate_combo_fast(
                    c15, r15, r30, atr, d5,
                    delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode
                )

                append_jsonl(RESULTS_JSONL, {
                    "run_key": RUN_KEY,
                    "symbol": sym,
                    "combo_index": combo_index,
                    "exit_mode": exit_mode,
                    "delta_th": delta_th,
                    "min_score": min_score,
                    "conf_l": conf_l,
                    "conf_s": conf_s,
                    "sl_mult": slm,
                    "tp_mult": tpm,
                    "trades": int(trades),
                    "pnl_pct": float(pnl),
                    "max_dd_pct": float(dd),
                    "ts_utc": datetime.now(timezone.utc).isoformat()
                })
                last_success_combo = combo_index

                # checkpoint
                if combo_index % CHECKPOINT_EVERY_COMBOS == 0:
                    save_checkpoint(sym, combo_index, done=False)

                # progress by time
                now = time.time()
                if now - last_progress_ts >= PROGRESS_EVERY_SEC:
                    done_cnt = combo_index
                    elapsed = now - t0
                    prog = done_cnt / total_combos() * 100.0
                    eta = (elapsed / done_cnt) * (total_combos() - done_cnt) if done_cnt > 0 else 0
                    log.info(f"  Прогресс: {prog:.1f}% ({done_cnt}/{total_combos()}), прошло {elapsed/60:.1f} мин, ETA {eta/60:.1f} мин")
                    last_progress_ts = now

            save_checkpoint(sym, combo_index, done=True)
            elapsed = time.time() - t0
            log.info(f"  ГОТОВО {sym}: {combo_index}/{total_combos()} за {elapsed/60:.1f} мин")

        except KeyboardInterrupt:
            save_checkpoint(sym, last_success_combo, done=False)
            log.info(f"  Остановлено пользователем. Сохранил прогресс: {sym} combo={last_success_combo}")
            return

        if SAVE_PROGRESS_EACH_SYMBOL:
            log.info("  Обновляю Excel Progress_* ...")
            build_excel(progress_only=True)
            log.info(f"  Excel обновлён: {OUT_XLSM_FILE}")

    log.info("\nВсе монеты обработаны. Пишу финальный snapshot...")
    build_excel(progress_only=False)
    log.info(f"ГОТОВО! Файл: {OUT_XLSM_FILE}")

if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        log.info("Остановлено пользователем (Ctrl+C). Запусти снова — продолжит с чекпоинта.")
        raise SystemExit(0)

