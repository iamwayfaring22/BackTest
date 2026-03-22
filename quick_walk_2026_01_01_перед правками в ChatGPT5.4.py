# quick_walk_2026_01_01.py - детектор параметров

import os, time, math, json, logging, hashlib, shutil
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from bisect import bisect_left

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

# -----------------------
# НАСТРОЙКИ
# -----------------------

# Диапазон (если END_DATE пустая, берём "сейчас")
FETCH_START_DATE = "2025-12-01" # Дата для скачивания истории (прогрев индикаторов)
START_DATE = "2026-01-01"             # Дата начала реальной торговли и подсчета профита
END_DATE =  ""                                  # например "2026-02-25" или "" = по сегодня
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

# OUT_XLSM_FILE = f"results_{RUN_KEY}.xlsm"
APPEND_SNAPSHOT_SHEETS = True
SAVE_PROGRESS_EACH_SYMBOL = True

# Как часто печатать прогресс (сек)
PROGRESS_EVERY_SEC = 60

# Как часто сохранять checkpoint по комбо
CHECKPOINT_EVERY_COMBOS = 10

# Список монет (пока вручную)
# BLACK_LIST = ["BNBUSDT", "SOLUSDT"", "TONUSDT"]    <----- убыток в тестах
# SYMBOLS = ["AAVEUSDT", "ETHUSDT"]    # SYMBOLS = ["FETUSDT",  "SUIUSDT", "FETUSDT", "TONUSDT", "PAXGUSDT",]
# SYMBOLS = ["BTCUSDT","APTUSDT", "ARBUSDT"]
# SYMBOLS = ["ETHUSDT","NEARUSDT", "DOTUSDT"]   результат получен
# SYMBOLS = ["ONDOUSDT","ZECUSDT", "UNIUSDT"]
SYMBOLS = ["USDT"]

# Комиссия 0.05% вход + 0.05% выход
FEE_RATE = 0.0005
# Slippage: в bps (basis points). 1 bps = 0.01% = 0.0001
SLIPPAGE_BPS = 0     # Для сверки с TradingView ставим 0.
SLIPPAGE_RATE = SLIPPAGE_BPS * 0.0001

# Итого издержки на round-trip (вход+выход): fees + slippage
COST_RATE_ROUNDTRIP = 2.0 * (FEE_RATE + SLIPPAGE_RATE)

# ---------------------------------------------------------------------
# ПРОХОД A (закомментирован — чтобы можно было быстро вернуть как было)
# ---------------------------------------------------------------------

# ==================  BEGIN НАСТРОЙКИ ПРОГОНА  =====================
# # --- ПРОХОД A: широкий поиск (ядро + B15, но грубо) ---
DELTA_THRESHOLDS = [0.09, 0.12, 0.15, 0.18]
#DELTA_THRESHOLDS = [0.12]
MIN_SCORES = [56.0, 60.0, 64.0, 68.0, 72.0, 76.0, 80.0]
#MIN_SCORES = [64.0]

SL_MULTS = [0.9, 1.1, 1.3, 1.5]
TP_MULTS = [2.0, 2.2, 2.4, 2.6, 2.8, 3.0, 3.2, 3.4, 3.6]
#SL_MULTS = [1.0, 1.1, 1.2]
#TP_MULTS =[2.8, 2.9, 3.0, 3.1, 3.2]
#SL_MULTS = [1.5]
#TP_MULTS = [3.4]
# # --- /ПРОХОД A ---
#
USE_B15_FILTERS = [True]
B15_LONG_MINS = [50.0, 53.0, 56.0, 59.0]
B15_SHORT_MAXS = [41.0, 44.0, 47.0, 50.0]
#B15_LONG_MINS = [56.0]
#B15_SHORT_MAXS = [44.0]
# ---------------------------------------------------------------------
# ПРОХОД B (активный): fine-поиск вокруг найденного ETH топа (rank)
# (в твоём All лучший rank/pnl был вокруг delta=0.18, minScore=76, SL=1.1,
#  TP=2.8..3.0, B15 L=53 S=44) — поэтому сужаем сетку туда.
# ---------------------------------------------------------------------
# DELTA_THRESHOLDS = [0.16, 0.17, 0.18, 0.19, 0.20]
#DELTA_THRESHOLDS = [0.14, 0.15, 0.16, 0.17, 0.18]
# MIN_SCORES = [74.0, 75.0, 76.0, 77.0, 78.0]
#MIN_SCORES = [72.0, 73.0, 74.0, 75.0, 76.0]
# R30 (confirm) фиксируем (ты сам видел, что почти не влияет, и это экономит комбо)
# CONF_LONG_MINS = [52.0, 55.0, 58,0]
# CONF_SHORT_MAXS = [42.0, 45.0, 48.0]
CONF_LONG_MINS = [55.0]
CONF_SHORT_MAXS = [45.0]
EXIT_MODES = ["SLTP_ONLY", "SLTP_PLUS_LOGIC"]
# EXIT_MODES = ["SLTP_ONLY"]

# !!!!!!!!!!!!!!!!!!!   УВЕЛИЧИВАЙ ПРИ ЛЮБЫХ ИЗМЕНЕНИЯХ ITER_COMBOS/SIMULATE/EXCEL ПОЛЕЙ   !!!!!!!!!!!!!!!!!!!
COMBO_GEN_VERSION = 17
# !!!!!!!!!!!!!!!!!!!-------------------------------------------------------------------------------------------------   !!!!!!!!!!!!!!!!!!!

# -----------------------
# ФИЛЬТРЫ
# -----------------------

# B15: оставляем включенным (B15 сильно влияет), но делаем тонкий перебор порогов
#USE_B15_FILTERS = [True]
# B15_LONG_MINS = [52.0, 53.0, 54.0, 55.0]
#B15_LONG_MINS = [49.0, 50.0, 51.0, 52.0, 53.0]
# B15_SHORT_MAXS = [43.0, 44.0, 45.0]
#B15_SHORT_MAXS = [44.0, 45.0, 46.0, 47.0]

# persist/dc: сначала фиксируем как в ТВ (экономит время), потом при желании расширим
USE_DELTA_PERSIST_FILTERS = [True]
DELTA_PERSIST_WIN_MIN = 10
DELTA_PERSIST_THRESHOLDS = [0.09, 0.12, 0.15]

USE_DOUBLE_CONFIRM_FILTERS = [True]
# DOUBLE_CONFIRM_BARS_LIST = [2]
DOUBLE_CONFIRM_BARS_LIST = [1, 2]

# ==================  END НАСТРОЙКИ ПРОГОНА  =====================
# Bayes/ATR
BBSMA_PERIOD = 20
ALPHA_MAIN = 0.25
ALPHA_CONF = 0.15
ATR_PERIOD = 10

# ADX (как в Pine стратегии на TradingView) — кладём в JSON для будущей синхронизации
useAdx = True
adxLen = 14
adxSmoothing = 14
adxThreshold = 20.0

# Логический выход (крестик)
EXIT_R_LONG = 45.0
EXIT_R_SHORT = 55.0
EXIT_DELTA_LONG = -0.12
EXIT_DELTA_SHORT = 0.12

# Дельта-окно (5 минут)
DELTA_WIN_MIN = 5

# Минимальное количество сделок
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

FETCH_START_TS_MS = to_ms(FETCH_START_DATE)
START_TS_MS = to_ms(START_DATE)

def interval_to_ms(interval: str) -> int:
    if interval == "1m":  return 60_000
    if interval == "15m": return 15 * 60_000
    if interval == "30m": return 30 * 60_000
    raise ValueError(f"Unsupported interval: {interval}")

def _get_with_retry(url, params, timeout=20, max_tries=8):
    delay = 1.0
    for attempt in range(1, max_tries + 1):
        try:
            r = requests.get(url, params=params, timeout=timeout)

            # OK
            if r.status_code == 200:
                return r

            # Плохой запрос (символ/параметры) — НЕ ретраим
            if 400 <= r.status_code < 500 and r.status_code not in (418, 429):
                # Binance обычно возвращает JSON: {"code": -1121, "msg": "Invalid symbol."}
                raise requests.HTTPError(
                    f"HTTP {r.status_code} Bad Request. body={r.text}",
                    response=r
                )

            # Rate-limit / ban / 5xx — ретраим
            if r.status_code in (418, 429) or 500 <= r.status_code < 600:
                if attempt == max_tries:
                    r.raise_for_status()
                log.warning(f"HTTP {r.status_code}, retry через {delay:.1f}s (try {attempt}/{max_tries})")
                time.sleep(delay)
                delay = min(delay * 2.0, 30.0)
                continue

            r.raise_for_status()

        except requests.RequestException as e:
            if attempt == max_tries:
                raise
            log.warning(f"Request error: {e}, retry через {delay:.1f}s (try {attempt}/{max_tries})")
            time.sleep(delay)
            delay = min(delay * 2.0, 30.0)

def params_signature() -> str:
    sig = {
        "COMBO_GEN_VERSION": COMBO_GEN_VERSION,
        "START_DATE": START_DATE,

        # costs (чтобы RUN_KEY менялся при fee/slippage)
        "FEE_RATE": FEE_RATE,
        "SLIPPAGE_BPS": SLIPPAGE_BPS,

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
        "USE_B15_FILTERS": USE_B15_FILTERS,
        "B15_LONG_MINS": B15_LONG_MINS,
        "B15_SHORT_MAXS": B15_SHORT_MAXS,
        "USE_DELTA_PERSIST_FILTERS": USE_DELTA_PERSIST_FILTERS,
        "DELTA_PERSIST_WIN_MIN": DELTA_PERSIST_WIN_MIN,
        "DELTA_PERSIST_THRESHOLDS": DELTA_PERSIST_THRESHOLDS,
        "USE_DOUBLE_CONFIRM_FILTERS": USE_DOUBLE_CONFIRM_FILTERS,
        "DOUBLE_CONFIRM_BARS_LIST": DOUBLE_CONFIRM_BARS_LIST,
        # ADX (как в Pine) — важно, чтобы RUN_KEY менялся при настройках фильтра
        "useAdx": useAdx,
        "adxLen": adxLen,
        "adxSmoothing": adxSmoothing,
        "adxThreshold": adxThreshold,
    }
    s = json.dumps(sig, sort_keys=True)
    return hashlib.md5(s.encode("utf-8")).hexdigest()[:10]


RUN_KEY = f"{RANGE_KEY}_{params_signature()}"
RESULTS_JSONL = os.path.join(RUNS_DIR, f"results_{RUN_KEY}.jsonl")
OUT_XLSM_FILE = f"results_{RUN_KEY}.xlsm"
BESTPARAMS_FILE = f"bestparams_{'_'.join(SYMBOLS)}_CGVer{COMBO_GEN_VERSION}_{RUN_KEY}.json"

def checkpoint_path(symbol: str) -> str:
    ensure_dir(CHECKPOINT_DIR)
    return os.path.join(CHECKPOINT_DIR, f"chk_{RUN_KEY}_{symbol}.json")

def safe_write_json(path: str, obj: dict):
    ensure_dir(os.path.dirname(path) or ".")

    tmp = f"{path}.tmp.{os.getpid()}.{int(time.time() * 1000)}"

    try:
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False)
            f.flush()
            try:
                os.fsync(f.fileno())
            except Exception:
                pass
    except PermissionError as e:
        log.error(f"safe_write_json: не могу записать tmp={tmp}: {e}")
        return

    delay = 0.05
    for attempt in range(1, 11):
        try:
            if os.path.exists(path):
                try:
                    os.chmod(path, 0o666)
                except Exception:
                    pass

            os.replace(tmp, path)
            return

        except PermissionError as e:
            if attempt == 10:
                log.error(f"safe_write_json: os.replace не удался после {attempt} попыток: {tmp} -> {path}: {e}")
                break
            time.sleep(delay)
            delay = min(delay * 2.0, 1.0)

        except Exception as e:
            log.error(f"safe_write_json: os.replace неожиданная ошибка: {tmp} -> {path}: {e}")
            break

    try:
        if os.path.exists(tmp):
            os.remove(tmp)
    except Exception:
        pass

def load_checkpoint(symbol: str) -> dict:
    p = checkpoint_path(symbol)
    if not os.path.exists(p):
        return {"run_key": RUN_KEY, "symbol": symbol, "last_combo_done": 0, "done": False, "updated_utc": None}
    with open(p, "r", encoding="utf-8") as f:
        obj = json.load(f)
    if obj.get("run_key") != RUN_KEY:
        return {"run_key": RUN_KEY, "symbol": symbol, "last_combo_done": 0, "done": False, "updated_utc": None}
    return obj

def save_checkpoint(symbol: str, last_combo_done: int, done: bool, extra=None):
    """
    extra: dict с любыми доп. полями (например состояние multi-stage).
    """
    p = checkpoint_path(symbol)

    # База — то, что уже лежит в чекпоинте (если RUN_KEY совпадает),
    # чтобы не терять поля multi-stage.
    obj = load_checkpoint(symbol)

    obj.update({
        "run_key": RUN_KEY,
        "symbol": symbol,
        "last_combo_done": int(last_combo_done),
        "done": bool(done),
        "updated_utc": datetime.now(timezone.utc).isoformat()
    })

    if extra:
        obj.update(extra)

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
    step_ms = interval_to_ms(interval)

    t = start_ms
    log.info(f"  Качаю {symbol} {interval} (UTC ms: {start_ms}..{end_ms})...")

    while t <= end_ms:
        params = {"symbol": symbol, "interval": interval, "startTime": t, "endTime": end_ms, "limit": limit}
        r = _get_with_retry(BASE_URL + "/fapi/v1/klines", params=params, timeout=20, max_tries=8)
        data = r.json()

        if not data:
            break

        out.extend(data)

        last_open = int(data[-1][0])
        next_t = last_open + step_ms
        if next_t <= t:
            next_t = t + step_ms
        t = next_t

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

    try:
        data = fetch_klines(symbol, interval, FETCH_START_TS_MS, END_TS_MS)
    except requests.HTTPError as e:
        log.warning(f"  {symbol} {interval}: пропускаю (HTTPError) -> {e}")
        return []
    except Exception as e:
        log.warning(f"  {symbol} {interval}: пропускаю (ошибка) -> {e}")
        return []

    with open(p, "w", encoding="utf-8") as f:
        json.dump(data, f)
    return data


def kline_to_ohlcv(k):
    return {"t": int(k[0]), "o": float(k[1]), "h": float(k[2]), "l": float(k[3]), "c": float(k[4]), "v": float(k[5])}

# -----------------------
# МАТЕМАТИКА / ПРЕДВЫЧИСЛЕНИЯ
# -----------------------

def b15_series(r15):
    """
    b15 (blue/momentum) из r15: (r15[i] - r15[i-1]) * 5 + 50
    """
    out = [50.0] * len(r15)
    for i in range(1, len(r15)):
        out[i] = (r15[i] - r15[i-1]) * 5.0 + 50.0
    return out

def tanh_like(x: float) -> float:
    xc = max(-20.0, min(x, 20.0))
    e2x = math.exp(2.0 * xc)
    return (e2x - 1.0) / (e2x + 1.0)

def bayes_red_series(closes, alpha):
    """
    Возвращает массив red (0..100) той же длины, что closes.
    Прогрев сделан ближе к Pine: старт обновления с i >= BBSMA_PERIOD-1.
    """
    red = 50.0
    out = []
    for i in range(len(closes)):
        if i < (BBSMA_PERIOD - 1):
            out.append(red)
            continue

        arr = closes[i - BBSMA_PERIOD + 1 : i + 1]  # ровно BBSMA_PERIOD значений
        sma = sum(arr) / len(arr)
        mean = sma
        var = sum((x - mean) ** 2 for x in arr) / len(arr)  # biased=true как в Pine ta.stdev(..., true)
        std = math.sqrt(var) + 1e-9

        z = (arr[-1] - sma) / std
        likelihood = 50.0 + 50.0 * tanh_like(z * 0.8)

        red = red * (1.0 - alpha) + likelihood * alpha
        out.append(red)

    return out

# def atr_sma_series(c15):
    # """
    # TR -> SMA(ATR_PERIOD). Возвращает atr[i] для каждого 15m бара.
    # Совмещено по старту с Pine ta.sma(tr, atrPeriod): первое значение на i == ATR_PERIOD-1.
    # """
    # n = len(c15)
    # tr = [0.0] * n
    # for i in range(1, n):
        # h, l = c15[i]["h"], c15[i]["l"]
        # prev_c = c15[i-1]["c"]
        # tr[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))

    # atr = [0.0] * n
    # s = 0.0
    # for i in range(n):
        # s += tr[i]
        # if i >= ATR_PERIOD:
            # s -= tr[i - ATR_PERIOD]

        # if i >= (ATR_PERIOD - 1):
            # atr[i] = s / ATR_PERIOD
        # else:
            # atr[i] = 0.0

    # return atr
    
def atr_rma_series(c15):
    """
    Точный аналог ta.atr(ATR_PERIOD) из Pine Script.
    Использует RMA (Wilder's Moving Average) вместо SMA.
    """
    n = len(c15)
    if n == 0: return []
    
    tr = [0.0] * n
    for i in range(1, n):
        h, l = c15[i]["h"], c15[i]["l"]
        prev_c = c15[i-1]["c"]
        tr[i] = max(h - l, abs(h - prev_c), abs(l - prev_c))

    atr = [0.0] * n
    
    # В Pine Script RMA инициализируется как SMA за первые length баров
    if n < ATR_PERIOD:
        return atr
        
    sma_sum = sum(tr[1:ATR_PERIOD+1])
    atr[ATR_PERIOD] = sma_sum / ATR_PERIOD
    
    # Дальше идет формула RMA: RMA_i = alpha * TR_i + (1 - alpha) * RMA_{i-1}
    alpha = 1.0 / ATR_PERIOD
    for i in range(ATR_PERIOD + 1, n):
        atr[i] = alpha * tr[i] + (1.0 - alpha) * atr[i-1]

    return atr

def build_updn_prefix_1m(c1m):
    """
    Готовим prefix sums по 1m: up(v) и dn(v) + массив времен.
    """
    times = [c["t"] for c in c1m]

    up_pref = [0.0]
    dn_pref = [0.0]
    up = 0.0
    dn = 0.0

    prev_close = None
    for c in c1m:
        v = c["v"]
        if c["c"] > c["o"]:
            up += v
        elif c["c"] < c["o"]:
            dn += v
        else:
            if prev_close is not None:
                if c["c"] > prev_close:
                    up += v
                elif c["c"] < prev_close:
                    dn += v
        prev_close = c["c"]

        up_pref.append(up)
        dn_pref.append(dn)

    return times, up_pref, dn_pref

def delta_window_series(c15, times, up_pref, dn_pref, win_min: int):
    """
    Универсальная дельта-отношение по окну win_min минут для каждого 15m бара.
    """
    out = [0.0] * len(c15)
    win_ms = int(win_min) * 60_000

    for i in range(len(c15)):
        end_bar = c15[i]["t"] + 15 * 60_000  # конец 15m бара (openTime + 15m)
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
    Делает r30 для каждого 15m бара так, как в Pine request.security(..., "30", ..., lookahead_off):
    значение 30m становится доступным только ПОСЛЕ закрытия 30m бара.
    """
    closes30 = [c["c"] for c in c30]
    red30 = bayes_red_series(closes30, ALPHA_CONF)

    out = [50.0] * len(c15)
    j = 0
    last = 50.0
    bar30_ms = 30 * 60_000

    for i in range(len(c15)):
        t15_close = c15[i]["t"] + 15 * 60_000  # мы торгуем на закрытии 15m

        # 30m бар считается "подтверждённым", когда его close_time <= t15_close
        while j < len(c30) and (c30[j]["t"] + bar30_ms) <= t15_close:
            last = red30[j]
            j += 1

        out[i] = last

    return out

def precompute_for_symbol(c15, c30, c1m):
    log.info("  Предвычисляю r15/r30/atr/delta5/delta10/b15 (один раз на монету)...")

    closes15 = [c["c"] for c in c15]
    r15 = bayes_red_series(closes15, ALPHA_MAIN)
    r30 = r30_on_15m(c15, c30)
    atr = atr_rma_series(c15)             #было     atr = atr_sma_series(c15)

    times, up_pref, dn_pref = build_updn_prefix_1m(c1m)
    d5  = delta_window_series(c15, times, up_pref, dn_pref, DELTA_WIN_MIN)
    d10 = delta_window_series(c15, times, up_pref, dn_pref, DELTA_PERSIST_WIN_MIN)

    b15 = b15_series(r15)

    log.info("  Предвычисления готовы.")
    return r15, r30, atr, d5, d10, b15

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

                                for use_b15 in USE_B15_FILTERS:
                                    b15_l_list = B15_LONG_MINS if use_b15 else [None]
                                    b15_s_list = B15_SHORT_MAXS if use_b15 else [None]

                                    for b15_l in b15_l_list:
                                        for b15_s in b15_s_list:

                                            for use_persist in USE_DELTA_PERSIST_FILTERS:
                                                persist_list = DELTA_PERSIST_THRESHOLDS if use_persist else [None]

                                                for persist_th in persist_list:

                                                    for use_dc in USE_DOUBLE_CONFIRM_FILTERS:
                                                        dc_list = DOUBLE_CONFIRM_BARS_LIST if use_dc else [1]

                                                        for dc_bars in dc_list:
                                                            eff_dc_bars = int(dc_bars) if use_dc else 1

                                                            yield (
                                                                exit_mode, delta_th, min_score, conf_l, conf_s, slm, tpm,
                                                                use_b15, b15_l, b15_s,
                                                                use_persist, persist_th,
                                                                eff_dc_bars
                                                            )



def total_combos():
    return sum(1 for _ in iter_combos())

def simulate_combo_fast(
    symbol: str,
    run_key: str,
    c15, r15, r30, atr, d5, d10, b15, c1m,
    delta_th, min_score, conf_l, conf_s, sl_mult, tp_mult, exit_mode,
    use_b15, b15_l, b15_s,
    use_persist, persist_th,
    eff_dc_bars,
    i_from: int = 0,
    max_dd_stop_pct: float = None,
    collect_trade_log: bool = False,
    write_trade_log_csv: bool = False,
):

    # TradingView-like:
    TRADE_CASH = 1000.0
    INIT_CAPITAL = 2000.0

    equity = INIT_CAPITAL
    peak = INIT_CAPITAL
    max_dd = 0.0

    pos = 0
    entry = 0.0
    entry_time_ms = None

    # Активные уровни SL/TP, которые действуют "внутри" текущего 15m бара.
    sl_active = None
    tp_active = None

    trades = 0
    both_hit_bars = 0

    goready_streak = 0
    goready_side = 0

    SIGNAL_DEBOUNCE_SEC = 1500
    last_go_time_ms = None

    trade_log = [] if collect_trade_log else None  # rows for csv

    def ms_to_utc(ms: int) -> str:
        return datetime.fromtimestamp(ms / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")

    n = len(c15)
    if i_from < 0:
        i_from = 0
    if i_from >= n:
        profit_usdt = equity - INIT_CAPITAL
        pnl_pct = (profit_usdt / INIT_CAPITAL) * 100.0
        return 0, pnl_pct, 0.0, 0, profit_usdt

    for i in range(i_from, n):
        t_bar_ms = c15[i]["t"]
        o_ = c15[i]["o"]
        cl = c15[i]["c"]
        hi = c15[i]["h"]
        lo = c15[i]["l"]

        rm = r15[i]
        rc = r30[i]
        a = atr[i]
        d = d5[i]
        dp = d10[i]
        bm = b15[i]

        # side
        long_main = (rm > 65.0) and (d > delta_th)
        short_main = (rm < 35.0) and (d < -delta_th)
        side = 1 if long_main else (-1 if short_main else 0)

        # confirm (R30)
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

        # exits: SL/TP in-bar по "активным" уровням, рассчитанным на прошлом баре
        if pos != 0 and (sl_active is not None) and (tp_active is not None):
            if pos == 1: # === LONG ===
                hit_sl = lo <= float(sl_active)
                hit_tp = hi >= float(tp_active)
                if hit_sl or hit_tp:
                    if hit_sl and hit_tp:
                        both_hit_bars += 1
                        # --- НАЧАЛО: РЕАЛИСТИЧНАЯ ПРОВЕРКА ПО 1m ---
                        resolved_reason = None
                        for m1 in c1m:
                            # Ищем минутки только внутри текущей 15m свечи
                            if m1["t"] < t_bar_ms: continue
                            if m1["t"] >= t_bar_ms + 15 * 60000: break
                            
                            m1_hit_sl = m1["l"] <= float(sl_active)
                            m1_hit_tp = m1["h"] >= float(tp_active)
                            
                            if m1_hit_tp and not m1_hit_sl:
                                resolved_reason = "BOTH_TP"
                                exit_px = float(tp_active)
                                break
                            elif m1_hit_sl and not m1_hit_tp:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                            elif m1_hit_tp and m1_hit_sl:
                                resolved_reason = "BOTH_SL" # Экстремальная волатильность за 1 минуту (пессимизм)
                                exit_px = float(sl_active)
                                break
                                
                        if not resolved_reason:
                            # Фолбэк, если биржа не отдала 1m данные за этот промежуток
                            exit_px = float(tp_active) if (cl >= o_) else float(sl_active)
                            exit_reason = "BOTH_TP" if (cl >= o_) else "BOTH_SL"
                        else:
                            exit_reason = resolved_reason
                        # --- КОНЕЦ: РЕАЛИСТИЧНАЯ ПРОВЕРКА ПО 1m ---
                    else:
                        exit_px = float(sl_active) if hit_sl else float(tp_active)
                        exit_reason = "SL" if hit_sl else "TP"

                    ret = (exit_px - entry) / entry - COST_RATE_ROUNDTRIP
                    equity += TRADE_CASH * ret
                    trades += 1

                    if trade_log is not None:
                        trade_log.append({
                            "symbol": symbol,
                            "side": "LONG",
                            "entry_time_utc": ms_to_utc(entry_time_ms) if entry_time_ms else "",
                            "exit_bar_open_utc": ms_to_utc(t_bar_ms),
                            "entry_px": entry,
                            "exit_px": exit_px,
                            "exit_reason": exit_reason,
                            "ret_pct": ret * 100.0,
                            "equity": equity,
                        })

                    pos = 0
                    entry = 0.0
                    entry_time_ms = None
                    sl_active = None
                    tp_active = None

            else: # === SHORT ===
                hit_sl = hi >= float(sl_active)
                hit_tp = lo <= float(tp_active)
                if hit_sl or hit_tp:
                    if hit_sl and hit_tp:
                        both_hit_bars += 1
                        # --- НАЧАЛО: РЕАЛИСТИЧНАЯ ПРОВЕРКА ПО 1m (SHORT) ---
                        resolved_reason = None
                        for m1 in c1m:
                            if m1["t"] < t_bar_ms: continue
                            if m1["t"] >= t_bar_ms + 15 * 60000: break
                            
                            m1_hit_sl = m1["h"] >= float(sl_active)
                            m1_hit_tp = m1["l"] <= float(tp_active)
                            
                            if m1_hit_tp and not m1_hit_sl:
                                resolved_reason = "BOTH_TP"
                                exit_px = float(tp_active)
                                break
                            elif m1_hit_sl and not m1_hit_tp:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                            elif m1_hit_tp and m1_hit_sl:
                                resolved_reason = "BOTH_SL"
                                exit_px = float(sl_active)
                                break
                                
                        if not resolved_reason:
                            exit_px = float(sl_active) if (cl >= o_) else float(tp_active)
                            exit_reason = "BOTH_SL" if (cl >= o_) else "BOTH_TP"
                        else:
                            exit_reason = resolved_reason
                        # --- КОНЕЦ: РЕАЛИСТИЧНАЯ ПРОВЕРКА ПО 1m ---
                    else:
                        exit_px = float(sl_active) if hit_sl else float(tp_active)
                        exit_reason = "SL" if hit_sl else "TP"

                    ret = (entry - exit_px) / entry - COST_RATE_ROUNDTRIP
                    equity += TRADE_CASH * ret
                    trades += 1

                    if trade_log is not None:
                        trade_log.append({
                            "symbol": symbol,
                            "side": "SHORT",
                            "entry_time_utc": ms_to_utc(entry_time_ms) if entry_time_ms else "",
                            "exit_bar_open_utc": ms_to_utc(t_bar_ms),
                            "entry_px": entry,
                            "exit_px": exit_px,
                            "exit_reason": exit_reason,
                            "ret_pct": ret * 100.0,
                            "equity": equity,
                        })

                    pos = 0
                    entry = 0.0
                    entry_time_ms = None
                    sl_active = None
                    tp_active = None
        #отключаем сдвиг уровней стопа и тейка на каждой свече, т.к. 
        #TradingView (через strategy.exit) фиксирует их намертво в момент входа.
        
        # # На закрытии бара пересчитываем уровни SL/TP "на следующий бар" (если позиция ещё открыта)
        # if pos != 0 and a > 0:
            # if pos == 1:
                # sl_active = entry - sl_mult * a
                # tp_active = entry + tp_mult * a
            # else:
                # sl_active = entry + sl_mult * a
                # tp_active = entry - tp_mult * a
        # filters b15 / persist
        if side == 1:
            b15_ok = (bm >= float(b15_l)) if use_b15 else True
            persist_ok = (dp >= float(persist_th)) if use_persist else True
        elif side == -1:
            b15_ok = (bm <= float(b15_s)) if use_b15 else True
            persist_ok = (dp <= -float(persist_th)) if use_persist else True
        else:
            b15_ok = persist_ok = False

        debounce_ok = (last_go_time_ms is None) or ((t_bar_ms - last_go_time_ms) > (SIGNAL_DEBOUNCE_SEC * 1000))
        goready_now = (side != 0) and confirm_ok and (score >= min_score) and (a > 0) and b15_ok and persist_ok and debounce_ok

        # double-confirm streak
        if goready_now:
            if goready_side == side:
                goready_streak += 1
            else:
                goready_side = side
                goready_streak = 1
        else:
            goready_side = 0
            goready_streak = 0

        # entry on close
        if pos == 0 and goready_now and goready_streak >= int(eff_dc_bars):
            # Блокируем открытие сделок в период "прогрева" (до 1 января 2026)
            if t_bar_ms >= START_TS_MS:
                entry = cl
                pos = side
                entry_time_ms = t_bar_ms + 15 * 60_000 # вход на close 15m
                last_go_time_ms = t_bar_ms

                # Уровни SL/TP, рассчитанные на закрытии бара входа, активны со следующего бара
                if a > 0:
                    if pos == 1:
                        sl_active = entry - sl_mult * a
                        tp_active = entry + tp_mult * a
                    else:
                        sl_active = entry + sl_mult * a
                        tp_active = entry - tp_mult * a
                else:
                    sl_active = None
                    tp_active = None

        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        max_dd = max(max_dd, dd)

        # EARLY STOP по максимальной просадке (в %)
        if (max_dd_stop_pct is not None) and (max_dd * 100.0 >= float(max_dd_stop_pct)):
            break

    # write trade log csv (только если явно попросили)
    if write_trade_log_csv and trade_log:
        ensure_dir(RUNS_DIR)
        p = os.path.join(RUNS_DIR, f"trades_{symbol}_{run_key}.csv")
        with open(p, "w", encoding="utf-8") as f:
            f.write("symbol,side,entry_time_utc,exit_bar_open_utc,entry_px,exit_px,exit_reason,ret_pct,equity\n")
            for r in trade_log:
                f.write(
                    f'{r["symbol"]},{r["side"]},{r["entry_time_utc"]},{r["exit_bar_open_utc"]},'
                    f'{r["entry_px"]:.8f},{r["exit_px"]:.8f},{r["exit_reason"]},{r["ret_pct"]:.6f},{r["equity"]:.4f}\n'
                )

    profit_usdt = equity - INIT_CAPITAL
    pnl_pct = (profit_usdt / INIT_CAPITAL) * 100.0
    return trades, pnl_pct, max_dd * 100.0, both_hit_bars, profit_usdt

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

def write_table(ws, headers, rows, col_width=14, freeze_header=True, num_formats=None):
    ws.append(headers)
    for r in rows:
        ws.append(r)

    # ширины колонок
    for col in range(1, len(headers) + 1):
        ws.column_dimensions[get_column_letter(col)].width = col_width

    # закрепляем верхнюю строку
    if freeze_header:
        ws.freeze_panes = "A2"

    # форматы чисел по заголовкам
    if num_formats:
        h2col = {h: i + 1 for i, h in enumerate(headers)}
        for h, fmt in num_formats.items():
            col = h2col.get(h)
            if not col:
                continue
            for col_cells in ws.iter_cols(min_col=col, max_col=col, min_row=2, values_only=False):
                for cell in col_cells:
                    if cell.value is None:
                        continue
                    cell.number_format = fmt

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

    headers_all = [
        "symbol","exit_mode","delta_th","min_score","conf_l","conf_s","sl_mult","tp_mult",
        "use_b15","b15_l","b15_s",
        "use_persist","persist_th",
        "dc_bars",
        "trades","both_hit_bars","profit_usdt","pnl_pct","max_dd_pct","rank","eligible","combo_index"
    ]


    headers_top = ["symbol","best_exit_mode","best_params","trades","profit_usdt","pnl_pct","max_dd_pct","rank","both_hit_bars"]

    # Excel number formats (красивое отображение)
    num_formats_all = {
        "delta_th": "0.00",
        "min_score": "0.00",
        "conf_l": "0.00",
        "conf_s": "0.00",
        "sl_mult": "0.00",
        "tp_mult": "0.00",
        "b15_l": "0.00",
        "b15_s": "0.00",
        "persist_th": "0.00",
        "profit_usdt": "0.00",
        "pnl_pct": "0.00",
        "max_dd_pct": "0.00",
        "rank": "0.00",
        "use_b15": "0",
        "use_persist": "0",
        "dc_bars": "0",
        "trades": "0",
        "both_hit_bars": "0",
        "eligible": "0",
        "combo_index": "0",
    }

    num_formats_top = {
        "trades": "0",
        "profit_usdt": "0.00",
        "pnl_pct": "0.00",
        "max_dd_pct": "0.00",
        "rank": "0.00",
        "both_hit_bars": "0",
    }

    rows_all = []
    for r in allr:
        pnl = float(r["pnl_pct"])
        dd = float(r["max_dd_pct"])
        rank = pnl - 0.7 * dd

        trades = int(r["trades"])
        eligible = 1 if trades >= MIN_TRADES_FOR_TOP else 0

        use_b15 = int(r.get("use_b15", 0))
        b15_l = r.get("b15_l", None)
        b15_s = r.get("b15_s", None)

        use_persist = int(r.get("use_persist", 0))
        persist_th = r.get("persist_th", None)

        dc_bars = int(r.get("dc_bars", 1))

        profit_usdt = float(r.get("profit_usdt", 0.0))

        rows_all.append([
            r["symbol"],
            r["exit_mode"],
            round(float(r["delta_th"]), 2),
            round(float(r["min_score"]), 2),
            round(float(r["conf_l"]), 2),
            round(float(r["conf_s"]), 2),
            round(float(r["sl_mult"]), 2),
            round(float(r["tp_mult"]), 2),

            use_b15,
            None if b15_l is None else round(float(b15_l), 2),
            None if b15_s is None else round(float(b15_s), 2),

            use_persist,
            None if persist_th is None else round(float(persist_th), 2),

            dc_bars,

            trades,
            int(r.get("both_hit_bars", 0)),
            round(profit_usdt, 2),
            round(pnl, 2),
            round(dd, 2),
            round(rank, 2),
            eligible,
            int(r["combo_index"])
        ])

    # сортируем по rank (индекс 19)
    rows_all.sort(key=lambda x: x[19], reverse=True)

    # Top: показываем 3 “пика” на монету:
    # 1) MAX_RANK_ANY       (лучший rank без ограничения по trades)
    # 2) MAX_RANK_ELIGIBLE  (лучший rank при trades >= MIN_TRADES_FOR_TOP)
    # 3) MAX_PROFIT         (лучший profit_usdt без ограничения по trades)

    best_rank_any = {}
    best_rank_eligible = {}
    best_profit = {}

    for row in rows_all:
        sym = row[0]

        # MAX_RANK_ANY: rows_all уже отсортирован по rank desc, значит первый раз = максимум rank
        if sym not in best_rank_any:
            best_rank_any[sym] = row

        # MAX_RANK_ELIGIBLE: только eligible
        if (row[20] == 1) and (sym not in best_rank_eligible):
            best_rank_eligible[sym] = row

        # MAX_PROFIT: выбираем по profit_usdt (индекс 16)
        if sym not in best_profit:
            best_profit[sym] = row
        else:
            if row[16] > best_profit[sym][16]:
                best_profit[sym] = row

    def _params_txt(row, pick_tag: str) -> str:
        base = (
            f"delta={row[2]}, minScore={row[3]}, confL={row[4]}, confS={row[5]}, SLx={row[6]}, TPx={row[7]}, "
            f"b15={'ON' if row[8] else 'OFF'}(L={row[9]},S={row[10]}), "
            f"persist={'ON' if row[11] else 'OFF'}(th={row[12]}), "
            f"dc={row[13]}"
        )
        return base + f" | PICK={pick_tag}"

    top_rows = []

    # 1) MAX_RANK_ANY (top-5 монет по rank)
    for sym, row in sorted(best_rank_any.items(), key=lambda kv: kv[1][19], reverse=True)[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MAX_RANK_ANY"), row[14], row[16], row[17], row[18], row[19], row[15]])

    # 2) MAX_RANK_ELIGIBLE (top-5 монет по rank среди eligible)
    for sym, row in sorted(best_rank_eligible.items(), key=lambda kv: kv[1][19], reverse=True)[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MAX_RANK_ELIGIBLE"), row[14], row[16], row[17], row[18], row[19], row[15]])

    # 3) MAX_PROFIT (top-5 монет по profit_usdt)
    for sym, row in sorted(best_profit.items(), key=lambda kv: kv[1][16], reverse=True)[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MAX_PROFIT"), row[14], row[16], row[17], row[18], row[19], row[15]])

    # ---- ЖЕСТКОЕ ОТСЕЧЕНИЕ ЛИШНИХ СДЕЛОК ДЛЯ ЭКСЕЛЯ ----
    rows_all = rows_all[:100]
    # workbook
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

    # Progress sheets (с закреплением строки + форматами)
    wsP = replace_sheet("Progress_All")
    write_table(wsP, headers_all, rows_all, col_width=14, freeze_header=True, num_formats=num_formats_all)

    wsT = replace_sheet("Progress_Top")
    write_table(wsT, headers_top, top_rows, col_width=22, freeze_header=True, num_formats=num_formats_top)

    # Snapshots (как раньше, но тоже с закреплением/форматами)
    if (not progress_only) and APPEND_SNAPSHOT_SHEETS:
        tag = datetime.now(timezone(timedelta(hours=2))).strftime("%y%m%d_%H%M")
        safe_range = RANGE_KEY.replace("-", "").replace(":", "").replace("/", "")
        all_name = _unique_sheet_name(wb, f"All_{safe_range}_{tag}")
        top_name = _unique_sheet_name(wb, f"Top_{safe_range}_{tag}")

        wsA = wb.create_sheet(all_name)
        write_table(wsA, headers_all, rows_all, col_width=14, freeze_header=True, num_formats=num_formats_all)

        wsB = wb.create_sheet(top_name)
        write_table(wsB, headers_top, top_rows, col_width=22, freeze_header=True, num_formats=num_formats_top)

    wb.save(OUT_XLSM_FILE)

    # -----------------------
    # bestparams.json (по 1 настройке на монету) — берём MAX_RANK_ELIGIBLE
    # + добавляем ADX параметры (Pine-имена) для будущих правок/сведения с ТВ
    # -----------------------
    try:
        export = {
            "runKey": RUN_KEY,
            "rangeKey": RANGE_KEY,
            "pick": "MAX_RANK_ELIGIBLE",
            "generatedUtc": datetime.now(timezone.utc).isoformat(),
            "symbols": {}
        }

        for sym, row in best_rank_eligible.items():
            dc_bars = int(row[13])

            export["symbols"][sym] = {
                # GO-условия — ИМЕНА СТРОГО как в твоём Scanner.__init__ (с "_")
                "DELTA_THRESHOLD": float(row[2]),
                "MIN_SCORE": float(row[3]),
                "CONFIRM_LONG_MIN": float(row[4]),
                "CONFIRM_SHORT_MAX": float(row[5]),

                "USE_BAYES_MOMENTUM_FILTER": bool(int(row[8])),
                "BAYES_MOMENTUM_LONG_MIN": None if row[9] is None else float(row[9]),
                "BAYES_MOMENTUM_SHORT_MAX": None if row[10] is None else float(row[10]),

                "USE_DELTA_PERSIST_FILTER": bool(int(row[11])),
                "DELTA_PERSIST_WINDOW_SEC": int(DELTA_PERSIST_WIN_MIN) * 60,
                "DELTA_PERSIST_THRESHOLD": None if row[12] is None else float(row[12]),

                "DOUBLE_CONFIRM_GO": bool(dc_bars >= 2),

                # SL/TP правило (для будущего автоторга): берём из quick_walk таблицы
                # В build_excel это колонки exit_mode/sl_mult/tp_mult. [row[1], row[6], row[7]]
                "exit_mode": row[1],

                # SL/TP множители (правило автоторга)
                "sl_mult": float(row[6]),
                "tp_mult": float(row[7]),

                # Канонические имена в стиле сканера (на будущее, чтобы не было каши ключей)
                "SL_MULT": float(row[6]),
                "TP_MULT": float(row[7]),

                "ATR_PERIOD": int(ATR_PERIOD),

                # ADX: строго как в Pine стратегии (имена без "_", как ты просил)
                "useAdx": bool(useAdx),
                "adxLen": int(adxLen),
                "adxSmoothing": int(adxSmoothing),
                "adxThreshold": float(adxThreshold),

                # Мета (чтобы руками сверять качество выбора)
                "meta": {
                    "exitMode": row[1],
                    "slMult": float(row[6]),
                    "tpMult": float(row[7]),
                    "trades": int(row[14]),
                    "bothHitBars": int(row[15]),
                    "profitUsdt": float(row[16]),
                    "pnlPct": float(row[17]),
                    "maxDdPct": float(row[18]),
                    "rank": float(row[19]),
                    "comboIndex": int(row[21]),
                }
            }

        p = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
        safe_write_json(p, export)
        log.info(f"Best params JSON saved: {p} (symbols={len(export['symbols'])})")

    except Exception as e:
        log.warning(f"Best params JSON export failed: {e}")


# -----------------------
# MAIN
# -----------------------
def run():
    import heapq

    def rank_score(pnl_pct: float, max_dd_pct: float) -> float:
        return float(pnl_pct) - 0.7 * float(max_dd_pct)

    def keep_k_from(total_n: int, keep_ratio: float, max_keep: int):
        k = int(max(1, math.floor(total_n * float(keep_ratio))))
        if max_keep is not None:
            k = min(k, int(max_keep))
        return max(1, k)

    log.info("="*60)
    log.info("СТАРТ backtest + checkpoint/resume (FAST)")
    log.info(f"COMBO_GEN_VERSION: {COMBO_GEN_VERSION}")
    log.info(f"RUN_KEY: {RUN_KEY}")
    log.info(f"Монет: {len(SYMBOLS)}")

    # ВАЖНО: total_combos() — это только генерация комбинаций (без симуляции),
    # нужно один раз для расчёта keep_k и прогресса.
    total_n_all = total_combos()
    log.info(f"Комбинаций на монету (полная сетка): {total_n_all}")
    log.info("="*60)

    # Multi-stage successive halving:
    #  - stage1: все комбо на коротком хвосте истории 
    #    Скрипт сначала берет последние 7 дней истории и тестирует на них все сотни ваших комбинаций
    #  - stage2: выжившие на более длинном хвосте
    #  - stage3(full): только выжившие на всей истории, и ТОЛЬКО тут пишем RESULTS_JSONL
    stages = [
        {"name": "coarse_7d", "bars": 7 * 24 * 4,  "keep_ratio": 0.05, "max_keep": 2000, "max_dd_stop_pct": 20.0},   # 7 дней
        {"name": "mid_30d",   "bars": 30 * 24 * 4, "keep_ratio": 0.20, "max_keep": 400,  "max_dd_stop_pct": 25.0},
        {"name": "full",      "bars": None,        "keep_ratio": 1.00, "max_keep": None, "max_dd_stop_pct": None},
    ]

    for idx, sym in enumerate(SYMBOLS, 1):
        chk = load_checkpoint(sym)
        if chk.get("done"):
            log.info(f"[{idx}/{len(SYMBOLS)}] {sym}: расчеты готовы. Генерирую CSV лучших сделок из bestparams.json...")

            best_path = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
            if not os.path.exists(best_path):
                log.warning(f"  Файл {best_path} не найден. Не могу сгенерировать CSV.")
                continue

            with open(best_path, "r", encoding="utf-8") as f:
                bp = json.load(f)

            sym_params = bp.get("symbols", {}).get(sym)
            if not sym_params:
                log.warning(f"  Нет параметров для {sym} в bestparams.json. Пропускаю.")
                continue

            c15 = [kline_to_ohlcv(k) for k in load_klines(sym, "15m")]
            c30 = [kline_to_ohlcv(k) for k in load_klines(sym, "30m")]
            c1m = [kline_to_ohlcv(k) for k in load_klines(sym, "1m")]

            if not c15 or not c30 or not c1m:
                log.warning(f"  {sym}: нет свечей. Пропускаю CSV.")
                continue

            r15, r30, atr, d5, d10, b15 = precompute_for_symbol(c15, c30, c1m)

            # Маппинг параметров из JSON напрямую в переменные симулятора
            exit_mode = sym_params.get("exit_mode", "SLTP_ONLY")
            delta_th = float(sym_params.get("DELTA_THRESHOLD"))
            min_score = float(sym_params.get("MIN_SCORE"))
            conf_l = float(sym_params.get("CONFIRM_LONG_MIN"))
            conf_s = float(sym_params.get("CONFIRM_SHORT_MAX"))
            slm = float(sym_params.get("sl_mult"))
            tpm = float(sym_params.get("tp_mult"))
            
            use_b15 = int(sym_params.get("USE_BAYES_MOMENTUM_FILTER", 0))
            b15_l_val = sym_params.get("BAYES_MOMENTUM_LONG_MIN")
            b15_s_val = sym_params.get("BAYES_MOMENTUM_SHORT_MAX")
            b15_l = float(b15_l_val) if b15_l_val is not None else None
            b15_s = float(b15_s_val) if b15_s_val is not None else None

            use_persist = int(sym_params.get("USE_DELTA_PERSIST_FILTER", 0))
            persist_val = sym_params.get("DELTA_PERSIST_THRESHOLD")
            persist_th = float(persist_val) if persist_val is not None else None

            eff_dc_bars = 2 if sym_params.get("DOUBLE_CONFIRM_GO") else 1

            trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                sym, RUN_KEY,
                c15, r15, r30, atr, d5, d10, b15, c1m,
                delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                use_b15, b15_l, b15_s,
                use_persist, persist_th,
                eff_dc_bars,
                i_from=0,
                max_dd_stop_pct=None,
                collect_trade_log=True,
                write_trade_log_csv=True,
            )
            log.info(f"  CSV записан: trades_{sym}_{RUN_KEY}.csv | Trades: {trades} | Profit: {profit_usdt:.2f}")
            continue

        log.info(f"\n[{idx}/{len(SYMBOLS)}] === {sym} ===")

        c15 = [kline_to_ohlcv(k) for k in load_klines(sym, "15m")]
        c30 = [kline_to_ohlcv(k) for k in load_klines(sym, "30m")]
        c1m = [kline_to_ohlcv(k) for k in load_klines(sym, "1m")]

        if not c15 or not c30 or not c1m:
            log.warning(f"  {sym}: нет свечей (15m={len(c15)}, 30m={len(c30)}, 1m={len(c1m)}), пропускаю.")
            save_checkpoint(sym, int(chk.get("last_combo_done", 0)), done=False)
            continue

        r15, r30, atr, d5, d10, b15 = precompute_for_symbol(c15, c30, c1m)

        # -----------------------
        # STAGE 1+2: отбор лучших
        # -----------------------
        survivors = None
        # Считаем, сколько баров попадает в реальный тест (исключая прогрев)
        trade_bars = sum(1 for k in c15 if k["t"] >= START_TS_MS)

        for si, st in enumerate(stages):
            st_name = st["name"]
            st_bars = st["bars"]
            st_dd_stop = st["max_dd_stop_pct"]

            if st_bars is None:
                # full stage обрабатываем отдельным блоком ниже
                break

            # АВТО-ОТКЛЮЧЕНИЕ СТАДИИ ДЛЯ КОРОТКИХ ТЕСТОВ
            if st_bars >= trade_bars:
                log.info(f"  Пропускаю {st_name}: тест ({trade_bars} бар.) короче окна стадии ({st_bars} бар.)")
                continue

            i_from = max(0, len(c15) - int(st_bars))
            in_total = total_n_all if survivors is None else len(survivors)

            keep_k = keep_k_from(in_total, st["keep_ratio"], st["max_keep"])

            log.info(f"  STAGE {si+1}/{len(stages)}: {st_name} | bars={st_bars} | i_from={i_from} | in={in_total} | keep_k={keep_k} | dd_stop={st_dd_stop}")

            # --- resume для stage1 (полная сетка) ---
            stage_last_done = 0
            heap = []

            if survivors is None:
                # stage1: читаем состояние из чекпоинта
                if chk.get("opt_stage") == st_name:
                    stage_last_done = int(chk.get("opt_stage_last_done", 0))
                    heap_raw = chk.get("opt_stage_heap", []) or []
                    try:
                        # Преобразуем каждый элемент heap_raw: внешний кортеж, внутренний список комбинации — тоже в кортеж
                        heap = []
                        for h in heap_raw:
                            combo_tuple = tuple(h[4])  # h[4] - список параметров комбинации
                            item_tuple = (float(h[0]), float(h[1]), float(h[2]), int(h[3]), combo_tuple)
                            heap.append(item_tuple)
                        heapq.heapify(heap)
                        log.info(f"  RESUME STAGE1: {stage_last_done}/{in_total}, heap={len(heap)}/{keep_k}")
                    except Exception as e:
                        log.warning(f"  Failed to load heap: {e}")
                        heap = []
                        stage_last_done = 0

            t0 = time.time()
            last_progress_ts = time.time()

            # источник комбо
            if survivors is None:
                combo_iter = iter_combos()
            else:
                combo_iter = iter(survivors)

            combo_index = 0
            try:
                for combo in combo_iter:
                    combo_index += 1

                    # resume только для stage1
                    if survivors is None and combo_index <= stage_last_done:
                        continue

                    (exit_mode, delta_th, min_score, conf_l, conf_s, slm, tpm,
                     use_b15, b15_l, b15_s,
                     use_persist, persist_th,
                     eff_dc_bars) = combo

                    trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                        sym,
                        RUN_KEY,
                        c15, r15, r30, atr, d5, d10, b15, c1m,
                        delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                        use_b15, b15_l, b15_s,
                        use_persist, persist_th,
                        eff_dc_bars,
                        i_from=i_from,
                        max_dd_stop_pct=st_dd_stop,
                        collect_trade_log=False,
                        write_trade_log_csv=False,
                    )

                    rnk = rank_score(pnl, dd)

                    item = (rnk, pnl, dd, trades, combo)

                    if len(heap) < keep_k:
                        heapq.heappush(heap, item)
                    else:
                        if rnk > heap[0][0]:
                            heapq.heapreplace(heap, item)

                    # checkpoint stage1: каждые CHECKPOINT_EVERY_COMBOS
                    if survivors is None and (combo_index % CHECKPOINT_EVERY_COMBOS == 0):
                        # сохраняем heap в JSON-совместимом виде
                        heap_dump = []
                        for h in heap:
                            heap_dump.append([float(h[0]), float(h[1]), float(h[2]), int(h[3]), list(h[4])])

                        save_checkpoint(
                            sym,
                            int(chk.get("last_combo_done", 0)),
                            done=False,
                            extra={
                                "opt_stage": st_name,
                                "opt_stage_last_done": int(combo_index),
                                "opt_stage_heap": heap_dump,
                                "opt_stage_keep_k": int(keep_k),
                                "opt_stage_in_total": int(in_total),
                                "opt_stage_bars": int(st_bars),
                            }
                        )

                    # progress by time
                    now = time.time()
                    if now - last_progress_ts >= PROGRESS_EVERY_SEC:
                        done_cnt = combo_index
                        elapsed = now - t0
                        prog = (done_cnt / in_total) * 100.0 if in_total > 0 else 0.0
                        eta = (elapsed / done_cnt) * (in_total - done_cnt) if done_cnt > 0 else 0.0
                        log.info(f"  {st_name}: {prog:.1f}% ({done_cnt}/{in_total}), прошло {elapsed/60:.1f} мин, ETA {eta/60:.1f} мин, heap={len(heap)}/{keep_k}")
                        last_progress_ts = now

            except KeyboardInterrupt:
                # stage1 сохраняем как есть (heap + last_done)
                if survivors is None:
                    heap_dump = []
                    for h in heap:
                        heap_dump.append([float(h[0]), float(h[1]), float(h[2]), int(h[3]), list(h[4])])
                    save_checkpoint(
                        sym,
                        int(chk.get("last_combo_done", 0)),
                        done=False,
                        extra={
                            "opt_stage": st_name,
                            "opt_stage_last_done": int(combo_index),
                            "opt_stage_heap": heap_dump,
                            "opt_stage_keep_k": int(keep_k),
                            "opt_stage_in_total": int(in_total),
                            "opt_stage_bars": int(st_bars),
                        }
                    )
                log.info(f"  Остановлено пользователем во время stage={st_name}.")
                return

            # survivors = отсортированный топ по rank
            heap.sort(key=lambda x: x[0], reverse=True)
            survivors = [h[4] for h in heap]

            log.info(f"  {st_name}: отобрано {len(survivors)} комбо (keep_k={keep_k}).")

            # после stage1 сбрасываем его resume-состояние, чтобы не мешало при следующем запуске,
            # но оставляем last_combo_done как есть (он будет использоваться на full stage)
            if st_name == stages[0]["name"]:
                save_checkpoint(
                    sym,
                    int(chk.get("last_combo_done", 0)),
                    done=False,
                    extra={
                        "opt_stage": "stage1_done",
                        "opt_stage_last_done": 0,
                        "opt_stage_heap": [],
                        "opt_stage_keep_k": int(keep_k),
                        "opt_stage_in_total": int(in_total),
                        "opt_stage_bars": int(st_bars),
                    }
                )

        # -----------------------
        # STAGE 3 (FULL): пишем RESULTS_JSONL + обычный checkpoint/resume по индексу survivors
        # -----------------------
        if survivors is None:
            log.info("  Предварительные стадии пропущены. Беру полную сетку комбинаций (100%).")
            survivors = list(iter_combos())
        elif len(survivors) == 0:
            log.warning("  После отбора survivors пустой — нечего прогонять на full.")
            save_checkpoint(sym, int(chk.get("last_combo_done", 0)), done=True)
            continue

        full_total = len(survivors)
        chk = load_checkpoint(sym)  # перечитать (мог обновиться)
        last_done = int(chk.get("last_combo_done", 0))
        log.info(f"  FULL: комбо={full_total}, RESUME last_done={last_done}")

        combo_index = 0
        last_success_combo = last_done
        t0 = time.time()
        last_progress_ts = time.time()

        # !!!!!!!!!!!!!!!!!!! ПИШЕМ ТРЕЙД-ЛОГ ВИДА trades_FETUSDT_2026-01-01_to_now_.csv  !!!!!!!!!!!!!!!!!
        # !!!!!!!!!!!!!!!!!!! ТОЛЬКО ОДИН РАЗ: ДЛЯ FETUSDT И ТОЛЬКО ДЛЯ НУЖНОГО КОМБО (КАК В ТВ)  !!!!!!!!!!!!!!!!!
        trade_log_written = False
        # TARGET_SYMBOL = "FETUSDT"

        # TARGET_exit_mode = "SLTP_ONLY"
        # TARGET_delta_th = 0.18
        # TARGET_min_score = 76.0
        # TARGET_conf_l = 55.0
        # TARGET_conf_s = 45.0
        # TARGET_slm = 1.5
        # TARGET_tpm = 3.6
        # TARGET_use_b15 = 1
        # TARGET_b15_l = 53.0
        # TARGET_b15_s = 47.0
        # TARGET_use_persist = 1
        # TARGET_persist_th = 0.12
        # TARGET_eff_dc_bars = 2

        try:
            for combo in survivors:
                combo_index += 1
                if combo_index <= last_done:
                    continue

                (exit_mode, delta_th, min_score, conf_l, conf_s, slm, tpm,
                 use_b15, b15_l, b15_s,
                 use_persist, persist_th,
                 eff_dc_bars) = combo

                # want_trade_log = (
                    # (sym == TARGET_SYMBOL) and
                    # (not trade_log_written) and
                    # (exit_mode == TARGET_exit_mode) and
                    # (float(delta_th) == float(TARGET_delta_th)) and
                    # (float(min_score) == float(TARGET_min_score)) and
                    # (float(conf_l) == float(TARGET_conf_l)) and
                    # (float(conf_s) == float(TARGET_conf_s)) and
                    # (float(slm) == float(TARGET_slm)) and
                    # (float(tpm) == float(TARGET_tpm)) and
                    # (int(use_b15) == int(TARGET_use_b15)) and
                    # ((b15_l is None and TARGET_b15_l is None) or (b15_l is not None and float(b15_l) == float(TARGET_b15_l))) and
                    # ((b15_s is None and TARGET_b15_s is None) or (b15_s is not None and float(b15_s) == float(TARGET_b15_s))) and
                    # (int(use_persist) == int(TARGET_use_persist)) and
                    # ((persist_th is None and TARGET_persist_th is None) or (persist_th is not None and float(persist_th) == float(TARGET_persist_th))) and
                    # (int(eff_dc_bars) == int(TARGET_eff_dc_bars))
                # )
                
                # Обычный прогон для Экселя (без записи CSV)
                trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                    sym,
                    RUN_KEY,
                    c15, r15, r30, atr, d5, d10, b15, c1m,
                    delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                    use_b15, b15_l, b15_s,
                    use_persist, persist_th,
                    eff_dc_bars,
                    i_from=0,
                    max_dd_stop_pct=stages[-1]["max_dd_stop_pct"],
                    collect_trade_log=False,
                    write_trade_log_csv=False,
                )

                # if want_trade_log:
                    # trade_log_written = True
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
                    "use_b15": bool(use_b15),
                    "b15_l": None if b15_l is None else float(b15_l),
                    "b15_s": None if b15_s is None else float(b15_s),
                    "use_persist": bool(use_persist),
                    "persist_th": None if persist_th is None else float(persist_th),
                    "dc_bars": int(eff_dc_bars),
                    "trades": int(trades),
                    "both_hit_bars": int(both_hit_bars),
                    "profit_usdt": float(profit_usdt),
                    "pnl_pct": float(pnl),
                    "max_dd_pct": float(dd),
                    "ts_utc": datetime.now(timezone.utc).isoformat()
                })

                last_success_combo = combo_index

                if combo_index % CHECKPOINT_EVERY_COMBOS == 0:
                    save_checkpoint(sym, combo_index, done=False)

                now = time.time()
                if now - last_progress_ts >= PROGRESS_EVERY_SEC:
                    done_cnt = combo_index
                    elapsed = now - t0
                    prog = (done_cnt / full_total) * 100.0 if full_total > 0 else 0.0
                    eta = (elapsed / done_cnt) * (full_total - done_cnt) if done_cnt > 0 else 0.0
                    log.info(f"  FULL прогресс: {prog:.1f}% ({done_cnt}/{full_total}), прошло {elapsed/60:.1f} мин, ETA {eta/60:.1f} мин")
                    last_progress_ts = now

            save_checkpoint(sym, combo_index, done=True)
            elapsed = time.time() - t0
            log.info(f"  ГОТОВО {sym} (FULL): {combo_index}/{full_total} за {elapsed/60:.1f} мин")

        except KeyboardInterrupt:
            save_checkpoint(sym, last_success_combo, done=False)
            log.info(f"  Остановлено пользователем. Сохранил прогресс: {sym} combo={last_success_combo}")
            return

        if SAVE_PROGRESS_EACH_SYMBOL:
            log.info("  Обновляю Excel Progress_* и генерирую bestparams.json ...")
            build_excel(progress_only=True)
            log.info(f"  Excel обновлён: {OUT_XLSM_FILE}")
            
            # --- АВТОМАТИЧЕСКАЯ ГЕНЕРАЦИЯ CSV С ЛУЧШИМИ СДЕЛКАМИ ---
            best_path = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
            if os.path.exists(best_path):
                with open(best_path, "r", encoding="utf-8") as f:
                    bp = json.load(f)
                sym_params = bp.get("symbols", {}).get(sym)
                
                if sym_params:
                    log.info(f"  Создаю CSV-лог сделок для {sym} на основе параметров-победителей...")
                    exit_mode = sym_params.get("exit_mode", "SLTP_ONLY")
                    delta_th = float(sym_params.get("DELTA_THRESHOLD"))
                    min_score = float(sym_params.get("MIN_SCORE"))
                    conf_l = float(sym_params.get("CONFIRM_LONG_MIN"))
                    conf_s = float(sym_params.get("CONFIRM_SHORT_MAX"))
                    slm = float(sym_params.get("sl_mult"))
                    tpm = float(sym_params.get("tp_mult"))
                    
                    use_b15 = int(sym_params.get("USE_BAYES_MOMENTUM_FILTER", 0))
                    b15_l_val = sym_params.get("BAYES_MOMENTUM_LONG_MIN")
                    b15_s_val = sym_params.get("BAYES_MOMENTUM_SHORT_MAX")
                    b15_l = float(b15_l_val) if b15_l_val is not None else None
                    b15_s = float(b15_s_val) if b15_s_val is not None else None

                    use_persist = int(sym_params.get("USE_DELTA_PERSIST_FILTER", 0))
                    persist_val = sym_params.get("DELTA_PERSIST_THRESHOLD")
                    persist_th = float(persist_val) if persist_val is not None else None

                    eff_dc_bars = 2 if sym_params.get("DOUBLE_CONFIRM_GO") else 1

                    # Финальный прогон только для победителя со сбором лога
                    trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                        sym, RUN_KEY,
                        c15, r15, r30, atr, d5, d10, b15, c1m,
                        delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                        use_b15, b15_l, b15_s,
                        use_persist, persist_th,
                        eff_dc_bars,
                        i_from=0,
                        max_dd_stop_pct=None,
                        collect_trade_log=True,      # ВКЛЮЧАЕМ СБОР СДЕЛОК
                        write_trade_log_csv=True,    # ПИШЕМ ФАЙЛ CSV
                    )
                    log.info(f"  CSV успешно записан: trades_{sym}_{RUN_KEY}.csv | Trades: {trades} | Profit: {profit_usdt:.2f}")

    log.info("\nВсе монеты обработаны. Пишу финальный snapshot...")
    build_excel(progress_only=False)
    log.info(f"ГОТОВО! Файл: {OUT_XLSM_FILE}")
    
    # Копирование bestparams.json в корневую папку сканера (D:\BotMinScreener)
    # try:
        # source_best = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
        # # Поднимаемся на один уровень вверх от директории скрипта (BackTest) -> D:\BotMinScreener
        # scanner_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
        # target_best = os.path.join(scanner_root, BESTPARAMS_FILE)
        # if os.path.exists(source_best):
            # shutil.copy2(source_best, target_best)
            # log.info(f"✅ bestparams.json скопирован в {target_best}")
        # else:
            # log.warning(f"⚠️ Файл {source_best} не найден, копирование не выполнено")
    # except Exception as e:
        # log.error(f"Ошибка при копировании bestparams.json: {e}")

if __name__ == "__main__":
    try:
        run()
    except KeyboardInterrupt:
        log.info("Остановлено пользователем (Ctrl+C). Запусти снова — продолжит с чекпоинта.")
        raise SystemExit(0)