# quick_walk.py - детектор параметров / тестер

import os, time, math, json, logging, hashlib, shutil, copy
from dataclasses import dataclass
from datetime import datetime, timezone, timedelta
from bisect import bisect_left

import requests
from openpyxl import Workbook, load_workbook
from openpyxl.utils import get_column_letter

# -----------------------
# НАСТРОЙКИ
# -----------------------

# ДИАПАЗОН (ЕСЛИ END_DATE ПУСТАЯ, БЕРЁМ "СЕЙЧАС")
FETCH_START_DATE = "2026-01-01" # Дата для скачивания истории (прогрев индикаторов)
START_DATE = "2026-02-01"             # Дата начала реальной торговли и подсчета профита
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
APPEND_SNAPSHOT_SHEETS = False   #  было True
SAVE_PROGRESS_EACH_SYMBOL = True

# Как часто печатать прогресс (сек)
PROGRESS_EVERY_SEC = 60

# Как часто сохранять checkpoint по комбо
CHECKPOINT_EVERY_COMBOS = 10

# СПИСОК МОНЕТ (ПОКА ВРУЧНУЮ)
# BLACK_LIST = ["BNBUSDT", "SOLUSDT"", "TONUSDT"]    <----- убыток в тестах
# SYMBOLS = ["AAVEUSDT", "ETHUSDT"]    
# SYMBOLS = ["FETUSDT",  "SUIUSDT", "FETUSDT", "TONUSDT", "PAXGUSDT",]
# SYMBOLS = ["BTCUSDT","APTUSDT", "ARBUSDT"]
#SYMBOLS = ["ETHUSDT","NEARUSDT", "DOTUSDT", "ONDOUSDT", "ZECUSDT", "UNIUSDT"]
SYMBOLS = ["NEARUSDT"]

# УВЕЛИЧИВАЙ ПРИ ЛЮБЫХ ИЗМЕНЕНИЯХ ПРОФИЛЕЙ / ITER_COMBOS / SIMULATE / EXCEL
COMBO_GEN_VERSION = 26

# Комиссия 0.05% вход + 0.05% выход
FEE_RATE = 0.0005
# Slippage: в bps (basis points). 1 bps = 0.01% = 0.0001
SLIPPAGE_BPS = 0     # Для сверки с TradingView ставим 0.
SLIPPAGE_RATE = SLIPPAGE_BPS * 0.0001

# Итого издержки на round-trip (вход+выход): fees + slippage
COST_RATE_ROUNDTRIP = 2.0 * (FEE_RATE + SLIPPAGE_RATE)

# ==================  BEGIN НАСТРОЙКИ ПРОГОНА  =====================
OPT_PROFILE = "ENTRY_CORE"   # Какой профиль запускать (можно переключить вручную)
AUTO_PIPELINE = True               # Автозапуск всех трёх профилей по цепочке
PIPELINE_PROFILES = ["ENTRY_CORE", "RISK_BRACKET", "FINE_TUNE"]

REBUILD_SYMBOLS_RAW = ""
    # Какие символы перегонять с нуля точечно.
    # Примеры:
    # ""                         -> никого не чистить
    # "FETUSDT"                  -> только FETUSDT
    # "FETUSDT,SUIUSDT"          -> FETUSDT и SUIUSDT
    # Что включать в REBUILD_SYMBOLS
    # В REBUILD_SYMBOLS кладёте проблемные тикеры, у которых надо стереть только их stage-состояние: checkpoint, строки в RESULTS_JSONL, ветку symbols[тикер] в BESTPARAMS_FILE и их trades...csv.

    # Если тикер уже прошёл ENTRY_CORE, RISK_BRACKET или FINETUNE, но вы поменяли логику, профиль, фильтры или хотите пересчитать именно его без сноса всего range, тогда он должен быть в этом списке
    
    # Не включайте тикер в REBUILD_SYMBOLS, если вы хотите сохранить его текущий прогресс и просто продолжить с checkpoint.
    # Иначе вы сами при старте символа сотрёте его stage-хвост, и он пойдёт заново от ENTRY_CORE

# ===================    РЕЖИМ ПОДБОРА   ===================
# ENTRY_CORE   - ищем ядро входа, SL/TP почти фиксированы
# RISK_BRACKET - подбираем в основном SL/TP вокруг уже найденного ядра
# FINE_TUNE    - узкая доводка вокруг победителя

PROFILE_PRESETS = {
    "ENTRY_CORE": {
        "SEARCH_MODE": "WIDE",

        "DELTA_THRESHOLDS": [0.08, 0.10, 0.12, 0.14],
        "MIN_SCORES": [68.0, 72.0, 76.0],

        # "ENTRY_SCORE_GAP_FAST_LIST": [2.0, 3.0, 4.0],
        # "ENTRY_SCORE_GAP_CONFIRMED_LIST": [8.0, 9.0,  10.0],
        # "REENTRY_SCORE_PENALTY_LIST": [4.0, 6.0, 8.0],
        
        "ENTRY_SCORE_GAP_FAST_LIST": [1.0, 3.0],
        "ENTRY_SCORE_GAP_CONFIRMED_LIST": [3.0, 5.0],
        "REENTRY_SCORE_PENALTY_LIST": [4.0, 6.0],

        # В ENTRY_CORE выход не должен доминировать над поиском входа
        "SL_MULTS": [1.0, 1.10, 1.20],
        "TP_MULTS": [2.60, 3.00, 3.4],

        "CONF_LONG_MINS": [52.0],     # LITE , было  [55.0]
        "CONF_SHORT_MAXS": [48.0],     # LITE , было  [45.0]
        "EXIT_MODES": ["SLTP_ONLY"],

        "USE_B15_FILTERS": [True],
        "B15_LONG_MINS": [52.0, 53.0, 54.0],
        "B15_SHORT_MAXS": [46.0, 47.0, 48.0],

        "USE_DELTA_PERSIST_FILTERS": [True],
        "DELTA_PERSIST_THRESHOLDS": [0.06, 0.08, 0.10, 0.12],

        "USE_DOUBLE_CONFIRM_FILTERS": [True],
        "DOUBLE_CONFIRM_BARS_LIST": [1, 2],
    },

    "RISK_BRACKET": {
        "SEARCH_MODE": "SEEDED",

        "DELTA_THRESHOLDS": [0.15],
        "MIN_SCORES": [76.0],

        "ENTRY_SCORE_GAP_FAST_LIST": [4.0],
        "ENTRY_SCORE_GAP_CONFIRMED_LIST": [10.0],
        "REENTRY_SCORE_PENALTY_LIST": [8.0],

        "SL_MULTS": [1.05, 1.15, 1.20, 1.25, 1.35],   # сетка в режиме OPT_PROFILE = "RISK_BRACKET"
        "TP_MULTS": [2.70, 2.90, 3.10, 3.30, 3.50],  # сетка в режиме OPT_PROFILE = "RISK_BRACKET"

        "CONF_LONG_MINS": [55.0],
        "CONF_SHORT_MAXS": [45.0],
        "EXIT_MODES": ["SLTP_ONLY"],

        "USE_B15_FILTERS": [True],
        "B15_LONG_MINS": [53.0],
        "B15_SHORT_MAXS": [47.0],

        "USE_DELTA_PERSIST_FILTERS": [True],
        "DELTA_PERSIST_THRESHOLDS": [0.12],

        "USE_DOUBLE_CONFIRM_FILTERS": [True],
        "DOUBLE_CONFIRM_BARS_LIST": [2],
    },

    "FINE_TUNE": {
        "SEARCH_MODE": "LOCAL",

        "DELTA_THRESHOLDS": [0.14, 0.15, 0.16],
        "MIN_SCORES": [75.0, 76.0, 77.0],

        "ENTRY_SCORE_GAP_FAST_LIST": [3.0, 4.0],
        "ENTRY_SCORE_GAP_CONFIRMED_LIST": [9.0, 10.0, 11.0],
        "REENTRY_SCORE_PENALTY_LIST": [6.0, 8.0, 10.0],

        "SL_MULTS": [1.10, 1.15, 1.20],
        "TP_MULTS": [3.55, 3.60, 3.65],

        "CONF_LONG_MINS": [55.0],
        "CONF_SHORT_MAXS": [45.0],
        "EXIT_MODES": ["SLTP_ONLY"],

        "USE_B15_FILTERS": [True],
        "B15_LONG_MINS": [52.0, 53.0, 54.0],
        "B15_SHORT_MAXS": [46.0, 47.0, 48.0],

        "USE_DELTA_PERSIST_FILTERS": [True],
        "DELTA_PERSIST_THRESHOLDS": [0.12],

        "USE_DOUBLE_CONFIRM_FILTERS": [True],
        "DOUBLE_CONFIRM_BARS_LIST": [2],
    },
}

if OPT_PROFILE not in PROFILE_PRESETS:
    raise ValueError(f"Unknown OPT_PROFILE: {OPT_PROFILE}")

_cfg = PROFILE_PRESETS[OPT_PROFILE]

DELTA_THRESHOLDS = _cfg["DELTA_THRESHOLDS"]
MIN_SCORES = _cfg["MIN_SCORES"]

ENTRY_SCORE_GAP_FAST_LIST = _cfg["ENTRY_SCORE_GAP_FAST_LIST"]
ENTRY_SCORE_GAP_CONFIRMED_LIST = _cfg["ENTRY_SCORE_GAP_CONFIRMED_LIST"]
REENTRY_SCORE_PENALTY_LIST = _cfg["REENTRY_SCORE_PENALTY_LIST"]

SL_MULTS = _cfg["SL_MULTS"]
TP_MULTS = _cfg["TP_MULTS"]

USE_B15_FILTERS = _cfg["USE_B15_FILTERS"]
B15_LONG_MINS = _cfg["B15_LONG_MINS"]
B15_SHORT_MAXS = _cfg["B15_SHORT_MAXS"]

CONF_LONG_MINS = _cfg["CONF_LONG_MINS"]
CONF_SHORT_MAXS = _cfg["CONF_SHORT_MAXS"]
EXIT_MODES = _cfg["EXIT_MODES"]

USE_DELTA_PERSIST_FILTERS = _cfg["USE_DELTA_PERSIST_FILTERS"]
DELTA_PERSIST_THRESHOLDS = _cfg["DELTA_PERSIST_THRESHOLDS"]

USE_DOUBLE_CONFIRM_FILTERS = _cfg["USE_DOUBLE_CONFIRM_FILTERS"]
DOUBLE_CONFIRM_BARS_LIST = _cfg["DOUBLE_CONFIRM_BARS_LIST"]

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
# Дельта-окно persist-фильтра
DELTA_PERSIST_WIN_MIN = 10

# Минимальное количество сделок
#MIN_TRADES_FOR_TOP = 1
MIN_TRADES_FOR_PIPELINE = 1   # Минимум сделок для передачи победителя следующему этапу
MIN_TRADES_FOR_TOP = 20         # Минимум сделок для попадания в "зал лучших"

STAGE_PRESETS = {
    "ENTRY_CORE": [
        {"name": "coarse_7d", "bars": 7 * 24 * 4,  "keep_ratio": 0.08, "max_keep": 2500, "max_dd_stop_pct": 22.0},
        {"name": "mid_30d",   "bars": 30 * 24 * 4, "keep_ratio": 0.25, "max_keep": 500,  "max_dd_stop_pct": 27.0},
        {"name": "full",      "bars": None,        "keep_ratio": 1.00, "max_keep": None, "max_dd_stop_pct": None},
    ],
    "RISK_BRACKET": [
        {"name": "coarse_7d", "bars": 7 * 24 * 4,  "keep_ratio": 0.12, "max_keep": 1500, "max_dd_stop_pct": 24.0},
        {"name": "mid_30d",   "bars": 30 * 24 * 4, "keep_ratio": 0.35, "max_keep": 300,  "max_dd_stop_pct": 28.0},
        {"name": "full",      "bars": None,        "keep_ratio": 1.00, "max_keep": None, "max_dd_stop_pct": None},
    ],
    "FINE_TUNE": [
        {"name": "coarse_7d", "bars": 7 * 24 * 4,  "keep_ratio": 0.20, "max_keep": 800, "max_dd_stop_pct": 25.0},
        {"name": "mid_30d",   "bars": 30 * 24 * 4, "keep_ratio": 0.50, "max_keep": 200, "max_dd_stop_pct": 30.0},
        {"name": "full",      "bars": None,        "keep_ratio": 1.00, "max_keep": None, "max_dd_stop_pct": None},
    ],
}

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
        "OPT_PROFILE": OPT_PROFILE,
        "STAGES": STAGE_PRESETS[OPT_PROFILE],
        "START_DATE": START_DATE,

        # costs (чтобы RUN_KEY менялся при fee/slippage)
        "FEE_RATE": FEE_RATE,
        "SLIPPAGE_BPS": SLIPPAGE_BPS,

        "DELTA_THRESHOLDS": DELTA_THRESHOLDS,
        "MIN_SCORES": MIN_SCORES,
        "ENTRY_SCORE_GAP_FAST_LIST": ENTRY_SCORE_GAP_FAST_LIST,
        "ENTRY_SCORE_GAP_CONFIRMED_LIST": ENTRY_SCORE_GAP_CONFIRMED_LIST,
        "REENTRY_SCORE_PENALTY_LIST": REENTRY_SCORE_PENALTY_LIST,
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


RUN_KEY = f"{OPT_PROFILE}_{RANGE_KEY}_{params_signature()}"
RESULTS_JSONL = os.path.join(RUNS_DIR, f"results_{RUN_KEY}.jsonl")
OUT_XLSM_FILE = f"results_{RUN_KEY}.xlsm"
BESTPARAMS_FILE = f"bestparams_{'_'.join(SYMBOLS)}_CGVer{COMBO_GEN_VERSION}_{RUN_KEY}.json"

def _round_list(values, digits=2):
    out = []
    seen = set()
    for v in values:
        x = round(float(v), digits)
        if x not in seen:
            seen.add(x)
            out.append(x)
    out.sort()
    return out

def _centered_grid(center, offsets, min_value=None, digits=2):
    vals = []
    c = float(center)
    for off in offsets:
        x = round(c + float(off), digits)
        if min_value is not None and x < min_value:
            continue
        vals.append(x)
    vals = _round_list(vals, digits=digits)
    if not vals:
        vals = [round(c, digits)]
    return vals

def _clone_profile_cfg(profile_name: str) -> dict:
    return copy.deepcopy(PROFILE_PRESETS[profile_name])

def _winner_get(w: dict, *keys, default=None):
    for k in keys:
        if k in w and w[k] is not None:
            return w[k]
    return default

def _winner_get_required(w: dict, *keys):
    v = _winner_get(w, *keys, default=None)
    if v is None:
        raise KeyError(
            f"winner missing required key from {keys}; available={sorted(w.keys())}"
        )
    return v

def _ensure_value_in_list(cfg: dict, list_key: str, value, digits=2):
    if value is None:
        return

    vals = list(cfg.get(list_key, []))

    if isinstance(value, bool):
        norm = bool(value)
    elif isinstance(value, (int, float)):
        norm = round(float(value), digits)
    else:
        norm = value

    found = False
    for x in vals:
        if isinstance(norm, bool):
            if bool(x) == norm:
                found = True
                break
        elif isinstance(norm, float) and isinstance(x, (int, float)):
            if round(float(x), digits) == norm:
                found = True
                break
        else:
            if x == norm:
                found = True
                break

    if not found:
        vals.append(norm)

    if vals and all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        vals = _round_list(vals, digits=digits)

    cfg[list_key] = vals

def _enforce_seed_winner(cfg: dict, w: dict, profile_name: str) -> dict:
    if profile_name == "ENTRY_CORE":
        return cfg

    _ensure_value_in_list(cfg, "DELTA_THRESHOLDS",
                          _winner_get(w, "DELTA_THRESHOLD", "DELTATHRESHOLD"))
    _ensure_value_in_list(cfg, "MIN_SCORES",
                          _winner_get(w, "MIN_SCORE", "MINSCORE"))
    _ensure_value_in_list(cfg, "CONF_LONG_MINS",
                          _winner_get(w, "CONFIRM_LONG_MIN", "CONFIRMLONGMIN"))
    _ensure_value_in_list(cfg, "CONF_SHORT_MAXS",
                          _winner_get(w, "CONFIRM_SHORT_MAX", "CONFIRMSHORTMAX"))

    _ensure_value_in_list(cfg, "ENTRY_SCORE_GAP_FAST_LIST",
                          _winner_get(w, "ENTRY_SCORE_GAP_FAST", "ENTRYSCOREGAPFAST"))
    _ensure_value_in_list(cfg, "ENTRY_SCORE_GAP_CONFIRMED_LIST",
                          _winner_get(w, "ENTRY_SCORE_GAP_CONFIRMED", "ENTRYSCOREGAPCONFIRMED"))
    _ensure_value_in_list(cfg, "REENTRY_SCORE_PENALTY_LIST",
                          _winner_get(w, "REENTRY_SCORE_PENALTY", "REENTRYSCOREPENALTY"))

    _ensure_value_in_list(cfg, "SL_MULTS",
                          _winner_get(w, "SL_MULT", "sl_mult", "SLMULT"))
    _ensure_value_in_list(cfg, "TP_MULTS",
                          _winner_get(w, "TP_MULT", "tp_mult", "TPMULT"))

    if _winner_get(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN") is not None:
        _ensure_value_in_list(
            cfg,
            "B15_LONG_MINS",
            _winner_get(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN")
        )

    if _winner_get(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX") is not None:
        _ensure_value_in_list(
            cfg,
            "B15_SHORT_MAXS",
            _winner_get(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX")
        )

    if _winner_get(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD") is not None:
        _ensure_value_in_list(
            cfg,
            "DELTA_PERSIST_THRESHOLDS",
            _winner_get(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD")
        )

    if _winner_get(w, "DC_BARS", "DCBARS") is not None:
        _ensure_value_in_list(
            cfg,
            "DOUBLE_CONFIRM_BARS_LIST",
            _winner_get(w, "DC_BARS", "DCBARS"),
            digits=0
        )

    cfg["USE_B15_FILTERS"] = [bool(_winner_get(
        w, "USE_BAYES_MOMENTUM_FILTER", "USEBAYESMOMENTUMFILTER", default=False
    ))]
    cfg["USE_DELTA_PERSIST_FILTERS"] = [bool(_winner_get(
        w, "USE_DELTA_PERSIST_FILTER", "USEDELTAPERSISTFILTER", default=False
    ))]
    cfg["USE_DOUBLE_CONFIRM_FILTERS"] = [bool(_winner_get(
        w, "DOUBLE_CONFIRM_GO", "DOUBLECONFIRMGO", default=False
    ))]

    return cfg

def _log_profile_grid(profile_name: str, cfg: dict):
    log.info(
        f"[SEED CHECK] {profile_name} | "
        f"delta={cfg.get('DELTA_THRESHOLDS')} | "
        f"min_score={cfg.get('MIN_SCORES')} | "
        f"gap_fast={cfg.get('ENTRY_SCORE_GAP_FAST_LIST')} | "
        f"gap_conf={cfg.get('ENTRY_SCORE_GAP_CONFIRMED_LIST')} | "
        f"reentry={cfg.get('REENTRY_SCORE_PENALTY_LIST')} | "
        f"sl={cfg.get('SL_MULTS')} | tp={cfg.get('TP_MULTS')} | "
        f"b15_long={cfg.get('B15_LONG_MINS')} | b15_short={cfg.get('B15_SHORT_MAXS')} | "
        f"persist={cfg.get('DELTA_PERSIST_THRESHOLDS')} | dc_bars={cfg.get('DOUBLE_CONFIRM_BARS_LIST')}"
    )


def _apply_runtime_profile(profile_name: str, profile_cfg: dict, symbols=None):
    global OPT_PROFILE, _cfg, SYMBOLS
    global DELTA_THRESHOLDS, MIN_SCORES
    global ENTRY_SCORE_GAP_FAST_LIST, ENTRY_SCORE_GAP_CONFIRMED_LIST, REENTRY_SCORE_PENALTY_LIST
    global SL_MULTS, TP_MULTS
    global USE_B15_FILTERS, B15_LONG_MINS, B15_SHORT_MAXS
    global CONF_LONG_MINS, CONF_SHORT_MAXS, EXIT_MODES
    global USE_DELTA_PERSIST_FILTERS, DELTA_PERSIST_THRESHOLDS
    global USE_DOUBLE_CONFIRM_FILTERS, DOUBLE_CONFIRM_BARS_LIST
    global RUN_KEY, RESULTS_JSONL, OUT_XLSM_FILE, BESTPARAMS_FILE

    OPT_PROFILE = profile_name
    _cfg = copy.deepcopy(profile_cfg)

    if symbols is not None:
        SYMBOLS = list(symbols)

    DELTA_THRESHOLDS = _cfg["DELTA_THRESHOLDS"]
    MIN_SCORES = _cfg["MIN_SCORES"]

    ENTRY_SCORE_GAP_FAST_LIST = _cfg["ENTRY_SCORE_GAP_FAST_LIST"]
    ENTRY_SCORE_GAP_CONFIRMED_LIST = _cfg["ENTRY_SCORE_GAP_CONFIRMED_LIST"]
    REENTRY_SCORE_PENALTY_LIST = _cfg["REENTRY_SCORE_PENALTY_LIST"]

    SL_MULTS = _cfg["SL_MULTS"]
    TP_MULTS = _cfg["TP_MULTS"]

    USE_B15_FILTERS = _cfg["USE_B15_FILTERS"]
    B15_LONG_MINS = _cfg["B15_LONG_MINS"]
    B15_SHORT_MAXS = _cfg["B15_SHORT_MAXS"]

    CONF_LONG_MINS = _cfg["CONF_LONG_MINS"]
    CONF_SHORT_MAXS = _cfg["CONF_SHORT_MAXS"]
    EXIT_MODES = _cfg["EXIT_MODES"]

    USE_DELTA_PERSIST_FILTERS = _cfg["USE_DELTA_PERSIST_FILTERS"]
    DELTA_PERSIST_THRESHOLDS = _cfg["DELTA_PERSIST_THRESHOLDS"]

    USE_DOUBLE_CONFIRM_FILTERS = _cfg["USE_DOUBLE_CONFIRM_FILTERS"]
    DOUBLE_CONFIRM_BARS_LIST = _cfg["DOUBLE_CONFIRM_BARS_LIST"]

    RUN_KEY = f"{OPT_PROFILE}_{RANGE_KEY}_{params_signature()}"
    RESULTS_JSONL = os.path.join(RUNS_DIR, f"results_{RUN_KEY}.jsonl")
    OUT_XLSM_FILE = f"results_{RUN_KEY}.xlsm"

    BESTPARAMS_FILE = f"bestparams_{'_'.join(SYMBOLS)}_CGVer{COMBO_GEN_VERSION}_{RUN_KEY}.json"
    
def _load_stage_winner_for_symbol(sym: str):
    best_path = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
    if not os.path.exists(best_path):
        log.warning(f"[PIPELINE] {sym}: не найден bestparams.json для профиля {OPT_PROFILE}: {best_path}")
        return None

    with open(best_path, "r", encoding="utf-8") as f:
        bp = json.load(f)

    if not isinstance(bp, dict):
        log.warning(
            f"[PIPELINE] {sym}: корень bestparams.json для профиля {OPT_PROFILE} имеет неверный формат: "
            f"{type(bp).__name__}"
        )
        return None

    symbols_map = bp.get("symbols")
    if not isinstance(symbols_map, dict):
        log.warning(
            f"[PIPELINE] {sym}: ключ 'symbols' в bestparams.json для профиля {OPT_PROFILE} отсутствует "
            f"или имеет неверный формат"
        )
        return None

    sym_params = symbols_map.get(sym)

    if sym_params is None:
        log.warning(
            f"[PIPELINE] {sym}: в bestparams.json нет записи для символа на этапе {OPT_PROFILE}. "
            f"Переход к следующему этапу невозможен."
        )
        return None

    if not isinstance(sym_params, dict):
        log.warning(
            f"[PIPELINE] {sym}: запись в bestparams.json для этапа {OPT_PROFILE} имеет неверный формат: "
            f"{type(sym_params).__name__}"
        )
        return None

    if not sym_params:
        log.warning(
            f"[PIPELINE] {sym}: запись в bestparams.json для этапа {OPT_PROFILE} пустая. "
            f"Переход к следующему этапу невозможен."
        )
        return None

    return sym_params

def _build_risk_bracket_cfg_from_winner(w: dict) -> dict:
    cfg = _clone_profile_cfg("RISK_BRACKET")

    cfg["DELTA_THRESHOLDS"] = [round(float(_winner_get(w, "DELTA_THRESHOLD", "DELTATHRESHOLD")), 2)]
    cfg["MIN_SCORES"] = [round(float(_winner_get(w, "MIN_SCORE", "MINSCORE")), 2)]

    cfg["ENTRY_SCORE_GAP_FAST_LIST"] = [round(float(_winner_get(w, "ENTRY_SCORE_GAP_FAST", "ENTRYSCOREGAPFAST")), 2)]
    cfg["ENTRY_SCORE_GAP_CONFIRMED_LIST"] = [round(float(_winner_get(w, "ENTRY_SCORE_GAP_CONFIRMED", "ENTRYSCOREGAPCONFIRMED")), 2)]
    cfg["REENTRY_SCORE_PENALTY_LIST"] = [round(float(_winner_get(w, "REENTRY_SCORE_PENALTY", "REENTRYSCOREPENALTY")), 2)]

    sl0 = float(_winner_get_required(w, "SL_MULT", "sl_mult", "SLMULT", "slmult"))
    tp0 = float(_winner_get_required(w, "TP_MULT", "tp_mult", "TPMULT", "tpmult"))

    cfg["SL_MULTS"] = _centered_grid(sl0, [-0.30, -0.20, -0.10, 0.00, 0.10, 0.20, 0.30], min_value=0.10)   # +/- от значений, полученных в  ENTRY_CORE при AUTO_PIPELINE = True
    cfg["TP_MULTS"] = _centered_grid(tp0, [-0.30, -0.20, -0.10, 0.00, 0.10, 0.20, 0.30], min_value=0.10)  # +/- от значений, полученных в  ENTRY_CORE при AUTO_PIPELINE = True

    cfg["CONF_LONG_MINS"] = [round(float(_winner_get(w, "CONFIRM_LONG_MIN", "CONFIRMLONGMIN")), 2)]
    cfg["CONF_SHORT_MAXS"] = [round(float(_winner_get(w, "CONFIRM_SHORT_MAX", "CONFIRMSHORTMAX")), 2)]
    cfg["EXIT_MODES"] = [str(_winner_get(w, "exitmode", "exit_mode", "EXIT_MODE", default="SLTPONLY"))]

    use_b15 = bool(_winner_get(w, "USE_BAYES_MOMENTUM_FILTER", "USEBAYESMOMENTUMFILTER", default=False))
    cfg["USE_B15_FILTERS"] = [use_b15]
    cfg["B15_LONG_MINS"] = (
        [round(float(_winner_get(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN")), 2)]
        if _winner_get(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN") is not None else [53.0]
    )
    cfg["B15_SHORT_MAXS"] = (
        [round(float(_winner_get(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX")), 2)]
        if _winner_get(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX") is not None else [47.0]
    )

    use_persist = bool(_winner_get(w, "USE_DELTA_PERSIST_FILTER", "USEDELTAPERSISTFILTER", default=False))
    cfg["USE_DELTA_PERSIST_FILTERS"] = [use_persist]
    cfg["DELTA_PERSIST_THRESHOLDS"] = (
        [round(float(_winner_get(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD")), 2)]
        if _winner_get(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD") is not None else [0.12]
    )

    use_dc = bool(_winner_get(w, "DOUBLE_CONFIRM_GO", "DOUBLECONFIRMGO", default=False))
    cfg["USE_DOUBLE_CONFIRM_FILTERS"] = [use_dc]
    cfg["DOUBLE_CONFIRM_BARS_LIST"] = [int(_winner_get(w, "DC_BARS", "DCBARS", default=2))]

    cfg = _enforce_seed_winner(cfg, w, "RISK_BRACKET")
    return cfg

def _build_fine_tune_cfg_from_winner(w: dict) -> dict:
    cfg = _clone_profile_cfg("FINE_TUNE")

    cfg["DELTA_THRESHOLDS"] = _centered_grid(
        float(_winner_get(w, "DELTA_THRESHOLD", "DELTATHRESHOLD")),
        [-0.01, 0.00, 0.01],
        min_value=0.01
    )
    cfg["MIN_SCORES"] = _centered_grid(
        float(_winner_get(w, "MIN_SCORE", "MINSCORE")),
        [-1.0, 0.0, 1.0],
        min_value=1.0
    )

    cfg["ENTRY_SCORE_GAP_FAST_LIST"] = _centered_grid(
        float(_winner_get(w, "ENTRY_SCORE_GAP_FAST", "ENTRYSCOREGAPFAST")),
        [-1.0, 0.0],
        min_value=0.0
    )
    cfg["ENTRY_SCORE_GAP_CONFIRMED_LIST"] = _centered_grid(
        float(_winner_get(w, "ENTRY_SCORE_GAP_CONFIRMED", "ENTRYSCOREGAPCONFIRMED")),
        [-1.0, 0.0, 1.0],
        min_value=0.0
    )
    cfg["REENTRY_SCORE_PENALTY_LIST"] = _centered_grid(
        float(_winner_get(w, "REENTRY_SCORE_PENALTY", "REENTRYSCOREPENALTY")),
        [-2.0, 0.0, 2.0],
        min_value=0.0
    )

    cfg["SL_MULTS"] = _centered_grid(
        float(_winner_get_required(w, "SL_MULT", "sl_mult", "SLMULT", "slmult")),
        [-0.05, 0.00, 0.05],
        min_value=0.10
    )
    cfg["TP_MULTS"] = _centered_grid(
        float(_winner_get_required(w, "TP_MULT", "tp_mult", "TPMULT", "tpmult")),
        [-0.05, 0.00, 0.05],
        min_value=0.10
    )

    cfg["CONF_LONG_MINS"] = [round(float(_winner_get(w, "CONFIRM_LONG_MIN", "CONFIRMLONGMIN")), 2)]
    cfg["CONF_SHORT_MAXS"] = [round(float(_winner_get(w, "CONFIRM_SHORT_MAX", "CONFIRMSHORTMAX")), 2)]
    cfg["EXIT_MODES"] = [str(_winner_get(w, "exitmode", "exit_mode", "EXIT_MODE", default="SLTPONLY"))]


    use_b15 = bool(_winner_get(w, "USE_BAYES_MOMENTUM_FILTER", "USEBAYESMOMENTUMFILTER", default=False))
    cfg["USE_B15_FILTERS"] = [use_b15]

    b15_long = _winner_get(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN")
    b15_short = _winner_get(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX")

    if b15_long is not None:
        cfg["B15_LONG_MINS"] = _centered_grid(float(b15_long), [-1.0, 0.0, 1.0], min_value=0.0)
    else:
        cfg["B15_LONG_MINS"] = [53.0]

    if b15_short is not None:
        cfg["B15_SHORT_MAXS"] = _centered_grid(float(b15_short), [-1.0, 0.0, 1.0], min_value=0.0)
    else:
        cfg["B15_SHORT_MAXS"] = [47.0]

    use_persist = bool(_winner_get(w, "USE_DELTA_PERSIST_FILTER", "USEDELTAPERSISTFILTER", default=False))
    cfg["USE_DELTA_PERSIST_FILTERS"] = [use_persist]
    cfg["DELTA_PERSIST_THRESHOLDS"] = (
        [round(float(_winner_get(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD")), 2)]
        if _winner_get(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD") is not None else [0.12]
    )

    use_dc = bool(_winner_get(w, "DOUBLE_CONFIRM_GO", "DOUBLECONFIRMGO", default=False))
    cfg["USE_DOUBLE_CONFIRM_FILTERS"] = [use_dc]
    cfg["DOUBLE_CONFIRM_BARS_LIST"] = [int(_winner_get(w, "DC_BARS", "DCBARS", default=2))]

    cfg = _enforce_seed_winner(cfg, w, "FINE_TUNE")
    return cfg

def extract_scanner_params(winner_data):
    """Извлекает полный набор параметров победителя для передачи между этапами пайплайна."""
    sym_params = winner_data

    use_b15 = bool(sym_params.get("USEBAYESMOMENTUMFILTER", False))
    use_persist = bool(sym_params.get("USEDELTAPERSISTFILTER", False))
    use_dc = bool(sym_params.get("DOUBLECONFIRMGO", False))

    sl = float(sym_params.get("SLMULT", sym_params.get("slmult", 1.15)))
    tp = float(sym_params.get("TPMULT", sym_params.get("tpmult", 3.0)))

    return {
        "DELTATHRESHOLD": float(sym_params.get("DELTATHRESHOLD", 0.15)),
        "MINSCORE": float(sym_params.get("MINSCORE", 76.0)),
        "CONFIRMLONGMIN": float(sym_params.get("CONFIRMLONGMIN", 55.0)),
        "CONFIRMSHORTMAX": float(sym_params.get("CONFIRMSHORTMAX", 45.0)),

        "ENTRYSCOREGAPFAST": float(sym_params.get("ENTRYSCOREGAPFAST", 4.0)),
        "ENTRYSCOREGAPCONFIRMED": float(sym_params.get("ENTRYSCOREGAPCONFIRMED", 10.0)),
        "REENTRYSCOREPENALTY": float(sym_params.get("REENTRYSCOREPENALTY", 8.0)),

        "USEBAYESMOMENTUMFILTER": use_b15,
        "BAYESMOMENTUMLONGMIN": (
            float(sym_params["BAYESMOMENTUMLONGMIN"])
            if sym_params.get("BAYESMOMENTUMLONGMIN") is not None else None
        ),
        "BAYESMOMENTUMSHORTMAX": (
            float(sym_params["BAYESMOMENTUMSHORTMAX"])
            if sym_params.get("BAYESMOMENTUMSHORTMAX") is not None else None
        ),

        "USEDELTAPERSISTFILTER": use_persist,
        "DELTAPERSISTTHRESHOLD": (
            float(sym_params["DELTAPERSISTTHRESHOLD"])
            if sym_params.get("DELTAPERSISTTHRESHOLD") is not None else None
        ),

        "DOUBLECONFIRMGO": use_dc,
        "DCBARS": int(sym_params.get("DCBARS", 2)),

        "exitmode": str(sym_params.get("exitmode", "SLTPONLY")),

        "slmult": sl,
        "tpmult": tp,
        "SLMULT": sl,
        "TPMULT": tp,

        "meta": {
            "rank": float(sym_params.get("meta", {}).get("rank", 0)),
            "trades": int(sym_params.get("meta", {}).get("trades", 0)),
            "profitUsdt": float(sym_params.get("meta", {}).get("profitUsdt", 0))
        }
    }


def run_pipeline():
    def _pick(dct, *keys, default=None):
        for key in keys:
            if key in dct and dct[key] is not None:
                return dct[key]
        return default

    def _winner_to_scanner_params(w):
        meta = w.get("meta", {}) or {}

        use_dc = bool(_pick(w, "DOUBLE_CONFIRM_GO", "DOUBLECONFIRMGO", default=False))
        dc_bars = int(_pick(w, "DC_BARS", "DCBARS", default=2 if use_dc else 1))

        return {
            "DELTA_THRESHOLD": float(_pick(w, "DELTA_THRESHOLD", "DELTATHRESHOLD")),
            "DELTATHRESHOLD": float(_pick(w, "DELTA_THRESHOLD", "DELTATHRESHOLD")),

            "MIN_SCORE": float(_pick(w, "MIN_SCORE", "MINSCORE")),
            "MINSCORE": float(_pick(w, "MIN_SCORE", "MINSCORE")),

            "CONFIRM_LONG_MIN": float(_pick(w, "CONFIRM_LONG_MIN", "CONFIRMLONGMIN")),
            "CONFIRMLONGMIN": float(_pick(w, "CONFIRM_LONG_MIN", "CONFIRMLONGMIN")),

            "CONFIRM_SHORT_MAX": float(_pick(w, "CONFIRM_SHORT_MAX", "CONFIRMSHORTMAX")),
            "CONFIRMSHORTMAX": float(_pick(w, "CONFIRM_SHORT_MAX", "CONFIRMSHORTMAX")),

            "USE_BAYES_MOMENTUM_FILTER": bool(_pick(w, "USE_BAYES_MOMENTUM_FILTER", "USEBAYESMOMENTUMFILTER", default=False)),
            "USEBAYESMOMENTUMFILTER": bool(_pick(w, "USE_BAYES_MOMENTUM_FILTER", "USEBAYESMOMENTUMFILTER", default=False)),

            "BAYES_MOMENTUM_LONG_MIN": _pick(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN"),
            "BAYESMOMENTUMLONGMIN": _pick(w, "BAYES_MOMENTUM_LONG_MIN", "BAYESMOMENTUMLONGMIN"),

            "BAYES_MOMENTUM_SHORT_MAX": _pick(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX"),
            "BAYESMOMENTUMSHORTMAX": _pick(w, "BAYES_MOMENTUM_SHORT_MAX", "BAYESMOMENTUMSHORTMAX"),

            "USE_DELTA_PERSIST_FILTER": bool(_pick(w, "USE_DELTA_PERSIST_FILTER", "USEDELTAPERSISTFILTER", default=False)),
            "USEDELTAPERSISTFILTER": bool(_pick(w, "USE_DELTA_PERSIST_FILTER", "USEDELTAPERSISTFILTER", default=False)),

            "DELTA_PERSIST_WINDOW_SEC": int(DELTA_PERSIST_WIN_MIN * 60),
            "DELTAPERSISTWINDOWSEC": int(DELTA_PERSIST_WIN_MIN * 60),

            "DELTA_PERSIST_THRESHOLD": _pick(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD"),
            "DELTAPERSISTTHRESHOLD": _pick(w, "DELTA_PERSIST_THRESHOLD", "DELTAPERSISTTHRESHOLD"),

            "DOUBLE_CONFIRM_GO": use_dc,
            "DOUBLECONFIRMGO": use_dc,

            "DC_BARS": dc_bars,
            "DCBARS": dc_bars,

            "ENTRY_SCORE_GAP_FAST": float(_pick(w, "ENTRY_SCORE_GAP_FAST", "ENTRYSCOREGAPFAST", default=0.0)),
            "ENTRYSCOREGAPFAST": float(_pick(w, "ENTRY_SCORE_GAP_FAST", "ENTRYSCOREGAPFAST", default=0.0)),

            "ENTRY_SCORE_GAP_CONFIRMED": float(_pick(w, "ENTRY_SCORE_GAP_CONFIRMED", "ENTRYSCOREGAPCONFIRMED", default=8.0)),
            "ENTRYSCOREGAPCONFIRMED": float(_pick(w, "ENTRY_SCORE_GAP_CONFIRMED", "ENTRYSCOREGAPCONFIRMED", default=8.0)),

            "REENTRY_SCORE_PENALTY": float(_pick(w, "REENTRY_SCORE_PENALTY", "REENTRYSCOREPENALTY", default=0.0)),
            "REENTRYSCOREPENALTY": float(_pick(w, "REENTRY_SCORE_PENALTY", "REENTRYSCOREPENALTY", default=0.0)),

            "exit_mode": str(_pick(w, "exit_mode", "EXIT_MODE", "exitmode", "EXITMODE", default="SLTP_ONLY")),
            "exitmode": str(_pick(w, "exit_mode", "EXIT_MODE", "exitmode", "EXITMODE", default="SLTP_ONLY")),
            "EXIT_MODE": str(_pick(w, "exit_mode", "EXIT_MODE", "exitmode", "EXITMODE", default="SLTP_ONLY")),

            "SL_MULT": float(_pick(w, "SL_MULT", "sl_mult", "slmult", "SLMULT")),
            "sl_mult": float(_pick(w, "SL_MULT", "sl_mult", "slmult", "SLMULT")),
            "SLMULT": float(_pick(w, "SL_MULT", "sl_mult", "slmult", "SLMULT")),
            "slmult": float(_pick(w, "SL_MULT", "sl_mult", "slmult", "SLMULT")),

            "TP_MULT": float(_pick(w, "TP_MULT", "tp_mult", "tpmult", "TPMULT")),
            "tp_mult": float(_pick(w, "TP_MULT", "tp_mult", "tpmult", "TPMULT")),
            "TPMULT": float(_pick(w, "TP_MULT", "tp_mult", "tpmult", "TPMULT")),
            "tpmult": float(_pick(w, "TP_MULT", "tp_mult", "tpmult", "TPMULT")),

            "ATR_PERIOD": int(ATR_PERIOD),
            "ATRPERIOD": int(ATR_PERIOD),

            "SIGNAL_DEBOUNCE": int(_pick(w, "SIGNALDEBOUNCE", "SIGNAL_DEBOUNCE", default=SIGNAL_DEBOUNCE_DEFAULT_SEC)),
            "SIGNALDEBOUNCE": int(_pick(w, "SIGNALDEBOUNCE", "SIGNAL_DEBOUNCE", default=SIGNAL_DEBOUNCE_DEFAULT_SEC)),

            "useAdx": bool(useAdx),
            "adxLen": int(adxLen),
            "adxSmoothing": int(adxSmoothing),
            "adxThreshold": float(adxThreshold),

            "meta": {
                "exitMode": str(_pick(w, "exit_mode", "EXIT_MODE", "exitmode", "EXITMODE", default="SLTP_ONLY")),
                "slMult": float(_pick(w, "SL_MULT", "sl_mult", "slmult", "SLMULT")),
                "tpMult": float(_pick(w, "TP_MULT", "tp_mult", "tpmult", "TPMULT")),
                "useDc": use_dc,
                "dcBars": dc_bars,
                "entryScoreGapFast": float(
                    _pick(w, "ENTRY_SCORE_GAP_FAST", "ENTRYSCOREGAPFAST", default=0.0)
                ),
                "entryScoreGapConfirmed": float(
                    _pick(w, "ENTRY_SCORE_GAP_CONFIRMED", "ENTRYSCOREGAPCONFIRMED", default=8.0)
                ),
                "reentryScorePenalty": float(
                    _pick(w, "REENTRY_SCORE_PENALTY", "REENTRYSCOREPENALTY", default=0.0)
                ),
                "trades": int(meta.get("trades", 0)),
                "bothHitBars": int(meta.get("bothHitBars", 0)),
                "profitUsdt": float(meta.get("profitUsdt", 0.0)),
                "pnlPct": float(meta.get("pnlPct", 0.0)),
                "maxDdPct": float(meta.get("maxDdPct", 0.0)),
                "rank": float(meta.get("rank", 0.0)),
                "comboIndex": int(meta.get("comboIndex", 0)),
            },
        }

    base_symbols = list(SYMBOLS)
    final_symbols = {}

    rebuild_symbols = _get_rebuild_symbols()

    log.info("=" * 60)
    log.info(f"[PIPELINE] AUTO_PIPELINE={AUTO_PIPELINE} | symbols={base_symbols} | profiles={PIPELINE_PROFILES}")
    log.info("=" * 60)

    for sym in base_symbols:
        log.info("")
        log.info("=" * 60)
        log.info(f"[PIPELINE] START SYMBOL: {sym}")
        log.info("=" * 60)

        if sym in rebuild_symbols:
            log.warning(f"[PIPELINE] forced rebuild for symbol: {sym}")
            _cleanup_symbol_pipeline_artifacts(sym)

        entry_cfg = _clone_profile_cfg("ENTRY_CORE")
        if entry_cfg.get("SEARCH_MODE") not in (None, "WIDE"):
            raise ValueError("ENTRY_CORE SEARCH_MODE must be WIDE")
        if "_log_profile_grid" in globals():
            _log_profile_grid("ENTRY_CORE", entry_cfg)
        _apply_runtime_profile("ENTRY_CORE", entry_cfg, [sym])
        run(generate_winner_csv=False)

        winner_entry = _load_stage_winner_for_symbol(sym)
        if not winner_entry:
            log.warning(
                f"[PIPELINE] {sym}: stop after ENTRY_CORE. "
                f"No eligible winner for pipeline trades >= {MIN_TRADES_FOR_PIPELINE}."
            )
            continue

        risk_cfg = _build_risk_bracket_cfg_from_winner(winner_entry)
        if risk_cfg.get("SEARCH_MODE") not in (None, "SEEDED"):
            raise ValueError("RISK_BRACKET SEARCH_MODE must be SEEDED")
        if "_log_profile_grid" in globals():
            _log_profile_grid("RISK_BRACKET", risk_cfg)
        _apply_runtime_profile("RISK_BRACKET", risk_cfg, [sym])
        run(generate_winner_csv=False)

        winner_risk = _load_stage_winner_for_symbol(sym)
        if not winner_risk:
            log.warning(
                f"[PIPELINE] {sym}: stop after RISK_BRACKET. "
                f"No eligible winner for pipeline trades >= {MIN_TRADES_FOR_PIPELINE}."
            )
            continue

        fine_cfg = _build_fine_tune_cfg_from_winner(winner_risk)
        if fine_cfg.get("SEARCH_MODE") not in (None, "LOCAL"):
            raise ValueError("FINE_TUNE SEARCH_MODE must be LOCAL")
        if "_log_profile_grid" in globals():
            _log_profile_grid("FINE_TUNE", fine_cfg)
        _apply_runtime_profile("FINE_TUNE", fine_cfg, [sym])
        run(generate_winner_csv=True)

        winner_fine = _load_stage_winner_for_symbol(sym)
        if not winner_fine:
            log.warning(f"[PIPELINE] {sym}: FINE_TUNE finished, but final winner not found.")
            continue

        final_symbols[sym] = _winner_to_scanner_params(winner_fine)

        meta = winner_fine.get("meta", {}) or {}
        log.info(
            f"[PIPELINE] DONE {sym} | "
            f"final_rank={meta.get('rank')} | "
            f"trades={meta.get('trades')} | "
            f"profit_usdt={meta.get('profitUsdt')}"
        )

    if not final_symbols:
        log.warning("[PIPELINE] No final symbols eligible for MULTI-JSON")
        return

    tickers_part = "_".join(sorted(final_symbols.keys()))
    multi_filename = f"bestparams_{tickers_part}_CGVer{COMBO_GEN_VERSION}_{RANGE_KEY}.json"
    multi_path = os.path.join(RUNS_DIR, multi_filename)

    export_multi = {
        "RUN_KEY": RUN_KEY,
        "rangeKey": RANGE_KEY,
        "pick": "MAXRANKPIPELINE",
        "optProfile": "PIPELINE_FINALS",
        "comboGenVersion": COMBO_GEN_VERSION,
        "generatedUtc": datetime.now(timezone.utc).isoformat(),
        "symbols": final_symbols,
    }

    tmp_path = f"{multi_path}.tmp"
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(export_multi, f, ensure_ascii=False, indent=2)
    os.replace(tmp_path, multi_path)

    log.info(f"[PIPELINE] MULTI-JSON saved: {multi_path} (symbols={len(final_symbols)})")

def _get_rebuild_symbols():
    out = set()
    for part in str(REBUILD_SYMBOLS_RAW).split(","):
        sym = part.strip().upper()
        if sym:
            out.add(sym)
    return out

def _cleanup_symbol_pipeline_artifacts(symbol: str):
    removed = []

    # 1) checkpoint только этого символа
    chk_path = checkpoint_path(symbol)
    if os.path.exists(chk_path):
        os.remove(chk_path)
        removed.append(chk_path)

    # 2) results jsonl: убрать только строки этого символа
    if os.path.exists(RESULTS_JSONL):
        kept_lines = []
        removed_rows = 0

        with open(RESULTS_JSONL, "r", encoding="utf-8") as f:
            for line in f:
                s = line.strip()
                if not s:
                    continue

                try:
                    obj = json.loads(s)
                except Exception:
                    kept_lines.append(line)
                    continue

                if obj.get("symbol") == symbol:
                    removed_rows += 1
                    continue

                kept_lines.append(line)

        tmp_path = RESULTS_JSONL + ".tmp"
        with open(tmp_path, "w", encoding="utf-8") as f:
            f.writelines(kept_lines)
        os.replace(tmp_path, RESULTS_JSONL)

        log.warning(
            f"[PIPELINE] results cleanup | symbol={symbol} | removed_rows={removed_rows}"
        )

    # 3) stage bestparams.json: убрать только ветку symbols[symbol]
    best_path = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
    if os.path.exists(best_path):
        try:
            with open(best_path, "r", encoding="utf-8") as f:
                bp = json.load(f)

            sym_map = bp.get("symbols", {})
            if symbol in sym_map:
                del sym_map[symbol]
                bp["symbols"] = sym_map

                tmp_path = best_path + ".tmp"
                with open(tmp_path, "w", encoding="utf-8") as f:
                    json.dump(bp, f, ensure_ascii=False, indent=2)
                os.replace(tmp_path, best_path)

                removed.append(f"{best_path}::symbols[{symbol}]")

        except Exception as e:
            log.warning(
                f"[PIPELINE] bestparams cleanup failed | symbol={symbol} | err={e}"
            )

    # 4) trades csv только этого символа текущего RUN_KEY
    trade_csv = os.path.join(RUNS_DIR, f"trades{symbol}{RUN_KEY}.csv")
    if os.path.exists(trade_csv):
        os.remove(trade_csv)
        removed.append(trade_csv)

    log.warning(f"[PIPELINE] symbol cleanup done | symbol={symbol} | removed={removed}")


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

import io, zipfile, csv
from urllib.error import HTTPError

def build_updn_prefix_aggtrades(symbol: str, start_date_str: str, end_date_str: str):
    """
    Скачивает исторические тики (aggTrades) с Binance Vision, 
    считает чистую дельту (Taker Buy vs Taker Sell) и строит префиксные суммы.
    Сжимает тики в 1-минутные корзины для экономии памяти и скорости O(1).
    """
    log.info(f"  [AggTrades] Начинаю загрузку тиковой истории {symbol} с Binance Vision...")
    
    # Парсим даты
    start_dt = datetime.strptime(start_date_str, "%Y-%m-%d")
    if not end_date_str:
        # Если END_DATE пустая, качаем до вчерашнего дня (сегодняшних архивов еще нет)
        end_dt = datetime.now(timezone.utc).replace(tzinfo=None) - timedelta(days=1)
    else:
        end_dt = datetime.strptime(end_date_str, "%Y-%m-%d")

    # Корзины для агрегации (ключ: timestamp начала минуты)
    minute_buckets = {}
    
    current_dt = start_dt
    while current_dt <= end_dt:
        date_str = current_dt.strftime("%Y-%m-%d")
        url = f"https://data.binance.vision/data/futures/um/daily/aggTrades/{symbol}/{symbol}-aggTrades-{date_str}.zip"
        
        try:
            # Скачиваем ZIP в память (без сохранения на диск, чтобы не мусорить)
            r = requests.get(url, timeout=30)
            r.raise_for_status()
            
            with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                # Внутри обычно один CSV файл с тем же именем
                csv_filename = z.namelist()[0]
                with z.open(csv_filename) as f:
                    # Читаем CSV построчно, чтобы не перегружать RAM
                    reader = csv.reader(io.TextIOWrapper(f, encoding='utf-8'))
                    for row in reader:
                        # Структура: agg_trade_id, price, quantity, first_trade_id, last_trade_id, transact_time, is_buyer_maker
                        # Иногда есть заголовок, пропускаем его
                        if not row[0].isdigit():
                            continue
                            
                        qty = float(row[2])
                        ts_ms = int(row[5])
                        is_buyer_maker = row[6].lower() == 'true'
                        
                        # Округляем до начала минуты (корзина)
                        bucket_ts = (ts_ms // 60000) * 60000
                        
                        if bucket_ts not in minute_buckets:
                            minute_buckets[bucket_ts] = {"up": 0.0, "dn": 0.0}
                        
                        # Логика как в сканере: is_buyer_maker == False -> рыночная покупка (up)
                        if not is_buyer_maker:
                            minute_buckets[bucket_ts]["up"] += qty
                        else:
                            minute_buckets[bucket_ts]["dn"] += qty
                            
            log.info(f"    [+] Загружен и обработан {date_str}")
        except requests.exceptions.HTTPError as e:
            if e.response.status_code == 404:
                log.warning(f"    [-] Нет данных за {date_str} (404 Not Found).")
            else:
                log.warning(f"    [!] Ошибка HTTP при загрузке {date_str}: {e}")
        except Exception as e:
            log.warning(f"    [!] Ошибка обработки {date_str}: {e}")
            
        current_dt += timedelta(days=1)

    # Строим массивы префиксных сумм (аналог старого build_updn_prefix_1m)
    sorted_times = sorted(minute_buckets.keys())
    
    times = []
    up_pref = [0.0]
    dn_pref = [0.0]
    
    cum_up = 0.0
    cum_dn = 0.0
    
    for t in sorted_times:
        cum_up += minute_buckets[t]["up"]
        cum_dn += minute_buckets[t]["dn"]
        
        times.append(t)
        up_pref.append(cum_up)
        dn_pref.append(cum_dn)

    log.info(f"  [AggTrades] Готово. Сформировано {len(times)} минутных корзин тиковой дельты.")
    return times, up_pref, dn_pref
    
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

def taker_ratio_window_series(c15, times, up_pref, dn_pref, win_min: int = 30):
    """
    Рассчитывает аналог takerlongshortRatio (Binance API) за win_min минут.
    Формула: Taker Buy Volume / Taker Sell Volume.
    """
    out = [1.0] * len(c15)
    win_ms = int(win_min) * 60_000

    for i in range(len(c15)):
        end_bar = c15[i]["t"] + 15 * 60_000  # конец 15m бара
        start = end_bar - win_ms

        ie = bisect_left(times, end_bar)
        is_ = bisect_left(times, start)

        # Вычисляем объемы за окно
        if ie < len(up_pref) and is_ < len(up_pref):
            u = up_pref[ie] - up_pref[is_]
            d = dn_pref[ie] - dn_pref[is_]
            
            # Если продаж нет, ratio искусственно высок. Иначе делим покупки на продажи.
            out[i] = (u / d) if d > 0 else 999.0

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

def precompute_for_symbol(sym, c15, c30, c1m):
    log.info("  Предвычисляю r15/r30/atr/delta5/delta10/b15 (один раз на монету)...")

    closes15 = [c["c"] for c in c15]
    r15 = bayes_red_series(closes15, ALPHA_MAIN)
    r30 = r30_on_15m(c15, c30)
    atr = atr_rma_series(c15)             #было     atr = atr_sma_series(c15)

    # Заменяем фейковую дельту из свечей на чистую дельту из тиков (aggTrades)
    # times, up_pref, dn_pref = build_updn_prefix_1m(c1m)
    times, up_pref, dn_pref = build_updn_prefix_aggtrades(sym, FETCH_START_DATE, END_DATE)
    
    d5  = delta_window_series(c15, times, up_pref, dn_pref, DELTA_WIN_MIN)
    d10 = delta_window_series(c15, times, up_pref, dn_pref, DELTA_PERSIST_WIN_MIN)
    b15 = b15_series(r15)
    tr30 = taker_ratio_window_series(c15, times, up_pref, dn_pref, win_min=30) # Внедряем Ratio
    
    log.info("  Предвычисления готовы.")
    return r15, r30, atr, d5, d10, b15, tr30 # Возвращаем на один массив больше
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

                                                            for entry_gap_fast in ENTRY_SCORE_GAP_FAST_LIST:
                                                                for entry_gap_confirmed in ENTRY_SCORE_GAP_CONFIRMED_LIST:
                                                                    if entry_gap_confirmed < entry_gap_fast:
                                                                        continue

                                                                    for reentry_penalty in REENTRY_SCORE_PENALTY_LIST:
                                                                        yield (
                                                                            exit_mode, delta_th, min_score, conf_l, conf_s, slm, tpm,
                                                                            use_b15, b15_l, b15_s,
                                                                            use_persist, persist_th,
                                                                            use_dc, eff_dc_bars,
                                                                            entry_gap_fast, entry_gap_confirmed,
                                                                            reentry_penalty
                                                                        )



def total_combos():
    return sum(1 for _ in iter_combos())

SIGNAL_DEBOUNCE_DEFAULT_SEC = 1500
def simulate_combo_fast(
    symbol: str,
    run_key: str,
    c15, r15, r30, atr, d5, d10, b15, tr30, c1m,
    delta_th, min_score, conf_l, conf_s, sl_mult, tp_mult, exit_mode,
    use_b15, b15_l, b15_s,
    use_persist, persist_th,
    use_dc, eff_dc_bars,
    signal_debounce_sec=SIGNAL_DEBOUNCE_DEFAULT_SEC,
    entry_gap_fast=0.0,          # добавка к MIN_SCORE для fast-входа
    entry_gap_confirmed=8.0,     # добавка к MIN_SCORE для confirmed-входа
    reentry_penalty=0.0,         # штраф к порогу после SL в ту же сторону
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
    
    # Память о последней закрытой сделке:
    # нужна для повышения entry-порога после SL в ту же сторону
    last_trade_result = None   # "TP" / "SL" / None
    last_trade_side = 0        # 1=LONG, -1=SHORT, 0=нет истории

    trades = 0
    both_hit_bars = 0

    goready_streak = 0
    goready_side = 0

    SIGNAL_DEBOUNCE_SEC = int(signal_debounce_sec)   # уже вынесено в параметры simulate_combo_fast(...) и нужно прокинуть из bestparams/cfg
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
                            "exit_bar_close_utc": ms_to_utc(t_bar_ms + 15 * 60_000),
                            "entry_px": entry,
                            "exit_px": exit_px,
                            "exit_reason": exit_reason,
                            "ret_pct": ret * 100.0,
                            "equity": equity,
                        })

                    # Запоминаем исход последней сделки для логики re-entry
                    last_trade_result = "SL" if ("SL" in str(exit_reason)) else "TP"
                    last_trade_side = 1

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
                            "exit_bar_close_utc": ms_to_utc(t_bar_ms + 15 * 60_000),
                            "entry_px": entry,
                            "exit_px": exit_px,
                            "exit_reason": exit_reason,
                            "ret_pct": ret * 100.0,
                            "equity": equity,
                        })

                    # Запоминаем исход последней сделки для логики re-entry
                    last_trade_result = "SL" if ("SL" in str(exit_reason)) else "TP"
                    last_trade_side = -1

                    pos = 0
                    entry = 0.0
                    entry_time_ms = None
                    sl_active = None
                    tp_active = None

        # Логический выход по check_logic:
        # работает только в режиме SLTP_PLUS_LOGIC
        # классификация last_trade_result — по "грязному" PnL без комиссии, как в live
        if exit_mode == "SLTP_PLUS_LOGIC" and pos != 0:
            logic_exit = False

            if pos == 1:
                if (rm < EXIT_R_LONG) or (d < EXIT_DELTA_LONG):
                    logic_exit = True
                    exit_px = cl
                    exit_reason = "LOGIC_EXIT"

            elif pos == -1:
                if (rm > EXIT_R_SHORT) or (d > EXIT_DELTA_SHORT):
                    logic_exit = True
                    exit_px = cl
                    exit_reason = "LOGIC_EXIT"

            if logic_exit:
                if pos == 1:
                    gross_pnl = (exit_px - entry) / entry
                    ret = gross_pnl - COST_RATE_ROUNDTRIP
                    trade_side_name = "LONG"
                    last_trade_side = 1
                else:
                    gross_pnl = (entry - exit_px) / entry
                    ret = gross_pnl - COST_RATE_ROUNDTRIP
                    trade_side_name = "SHORT"
                    last_trade_side = -1

                equity += TRADE_CASH * ret
                trades += 1

                if trade_log is not None:
                    trade_log.append({
                        "symbol": symbol,
                        "side": trade_side_name,
                        "entry_time_utc": ms_to_utc(entry_time_ms) if entry_time_ms else "",
                        "exit_bar_open_utc": ms_to_utc(t_bar_ms),
                        "exit_bar_close_utc": ms_to_utc(t_bar_ms + 15 * 60_000),
                        "entry_px": entry,
                        "exit_px": exit_px,
                        "exit_reason": exit_reason,
                        "ret_pct": ret * 100.0,
                        "equity": equity,
                    })

                last_trade_result = "TP" if gross_pnl > 0 else "SL"

                pos = 0
                entry = 0.0
                entry_time_ms = None
                sl_active = None
                tp_active = None

        # main-фильтр в стиле check_logic:
        # R15 + Delta + Bayes + persist
        if side == 1:
            bayes_ok = (bm >= float(b15_l)) if use_b15 else True
            persist_ok = (dp >= float(persist_th)) if use_persist else True
            main_ok = (rm > 65.0) and (d > delta_th) and bayes_ok and persist_ok
        elif side == -1:
            bayes_ok = (bm <= float(b15_s)) if use_b15 else True
            persist_ok = (dp <= -float(persist_th)) if use_persist else True
            main_ok = (rm < 35.0) and (d < -delta_th) and bayes_ok and persist_ok
        else:
            bayes_ok = False
            persist_ok = False
            main_ok = False

        debounce_ok = (
            (last_go_time_ms is None)
            or ((t_bar_ms - last_go_time_ms) > (SIGNAL_DEBOUNCE_SEC * 1000))
        )

        # Базовый порог score оставляем как "опорный"
        score_ok = (score >= float(min_score))

        # Если предыдущая сделка по той же стороне закрылась в SL,
        # ужесточаем следующий вход
        reentry_add = float(reentry_penalty) if (
            last_trade_result == "SL" and last_trade_side == side
        ) else 0.0

        # Пороги для fast и confirmed входа
        entry_score_fast = float(min_score) + float(entry_gap_fast) + reentry_add
        entry_score_confirmed = float(min_score) + float(entry_gap_confirmed) + reentry_add

        score_fast_ok = (side != 0) and (score >= entry_score_fast)
        score_confirmed_ok = (side != 0) and (score >= entry_score_confirmed)

        # Жесткий фильтр Taker Ratio (синхронизировано со сканером)
        taker_ratio = tr30[i]
        TAKER_RATIO_LONG_MIN = 1.02    # LITE , было 1.05
        TAKER_RATIO_SHORT_MAX = 0.98 # LITE , было 0.95
        
        if side == 1:
            flow_ok = (taker_ratio >= TAKER_RATIO_LONG_MIN)
        elif side == -1:
            flow_ok = (taker_ratio <= TAKER_RATIO_SHORT_MAX)
        else:
            flow_ok = False
        room_ok_hard = True
        final_spread_ok = True

        # ВАЖНО:
        # debounce НЕ должен входить внутрь ready-условий,
        # иначе во время дебаунса confirmed-streak будет сбрасываться,
        # чего в live не происходит.
        go_fast_ready_now = (
            (side != 0)
            and main_ok
            and confirm_ok
            and flow_ok
            and room_ok_hard
            and final_spread_ok
            and score_fast_ok
        )

        go_confirm_ready_now = (
            (side != 0)
            and main_ok
            and confirm_ok
            and flow_ok
            and room_ok_hard
            and final_spread_ok
            and score_confirmed_ok
        )

        go_allowed = False

        # Полный аналог live:
        # если debounce не прошёл, входной блок просто не исполняется
        # и streak не меняется.
        if debounce_ok:
            if use_dc:
                if go_confirm_ready_now:
                    if goready_side == side:
                        goready_streak += 1
                    else:
                        goready_side = side
                        goready_streak = 1
                else:
                    goready_side = 0
                    goready_streak = 0

                go_allowed = bool(go_fast_ready_now) or (
                    bool(go_confirm_ready_now) and goready_streak >= int(eff_dc_bars)
                )
            else:
                goready_side = 0
                goready_streak = 0
                go_allowed = bool(go_fast_ready_now) or bool(go_confirm_ready_now)


        # entry on close
        if pos == 0 and go_allowed:
            # Блокируем открытие сделок в период "прогрева" (до 1 января 2026)
            if t_bar_ms >= START_TS_MS:
                entry = cl
                pos = side
                entry_time_ms = t_bar_ms + 15 * 60_000  # вход на close 15m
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
            f.write("symbol,side,entry_time_utc,exit_bar_open_utc,exit_bar_close_utc,entry_px,exit_px,exit_reason,ret_pct,equity\n")
            for r in trade_log:
                f.write(
                    f'{r["symbol"]},{r["side"]},{r["entry_time_utc"]},{r["exit_bar_open_utc"]},{r["exit_bar_close_utc"]},'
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

        "use_dc","dc_bars",
        "entry_gap_fast","entry_gap_confirmed","reentry_penalty",

        "trades","both_hit_bars","profit_usdt","pnl_pct","max_dd_pct","rank",
        "eligible_pipeline","eligible_top","combo_index"
    ]

    headers_top = ["symbol","best_exit_mode","best_params","trades","profit_usdt","pnl_pct","max_dd_pct","rank","both_hit_bars"]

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

        "entry_gap_fast": "0.00",
        "entry_gap_confirmed": "0.00",
        "reentry_penalty": "0.00",

        "profit_usdt": "0.00",
        "pnl_pct": "0.00",
        "max_dd_pct": "0.00",
        "rank": "0.00",

        "use_b15": "0",
        "use_persist": "0",
        "use_dc": "0",
        "dc_bars": "0",
        "trades": "0",
        "both_hit_bars": "0",
        "eligible_pipeline": "0",
        "eligible_top": "0",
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
        trades = int(r["trades"])
        
        rank = pnl - 0.7 * dd
        # ЖЕСТКИЙ ФИЛЬТР: Убиваем ранг, если сделок меньше минимально допустимого (20)
        if trades < MIN_TRADES_FOR_TOP:
            rank = -9999.0

        eligible_pipeline = 1 if trades >= MIN_TRADES_FOR_PIPELINE else 0
        eligible_top = 1 if trades >= MIN_TRADES_FOR_TOP else 0

        use_b15 = int(r.get("use_b15", 0))
        b15_l = r.get("b15_l", None)
        b15_s = r.get("b15_s", None)

        use_persist = int(r.get("use_persist", 0))
        persist_th = r.get("persist_th", None)

        use_dc = int(r.get("use_dc", 0))
        entry_gap_fast = float(r.get("entry_gap_fast", 0.0))
        entry_gap_confirmed = float(r.get("entry_gap_confirmed", 8.0))
        reentry_penalty = float(r.get("reentry_penalty", 0.0))

        dc_bars = int(r.get("dc_bars", 1))
        profit_usdt = float(r.get("profit_usdt", 0.0))

        rows_all.append([
            r["symbol"],
            r["exit_mode"],
            float(r["delta_th"]),
            float(r["min_score"]),
            float(r["conf_l"]),
            float(r["conf_s"]),
            float(r["sl_mult"]),
            float(r["tp_mult"]),
            use_b15,
            None if b15_l is None else float(b15_l),
            None if b15_s is None else float(b15_s),
            use_persist,
            None if persist_th is None else float(persist_th),
            use_dc,
            dc_bars,
            float(entry_gap_fast),
            float(entry_gap_confirmed),
            float(reentry_penalty),
            trades,
            int(r.get("both_hit_bars", 0)),
            float(profit_usdt),
            float(pnl),
            float(dd),
            float(rank),
            eligible_pipeline,
            eligible_top,
            int(r["combo_index"])
        ])

    rows_all.sort(key=lambda x: x[23], reverse=True)

    best_rank_any = {}
    best_rank_pipeline = {}
    best_rank_top = {}
    best_profit = {}
    best_min_dd = {}

    for row in rows_all:
        sym = row[0]

        # 0  symbol
        # 1  exit_mode
        # 2  delta_th
        # 3  min_score
        # 4  conf_l
        # 5  conf_s
        # 6  sl_mult
        # 7  tp_mult
        # 8  use_b15
        # 9  b15_l
        # 10 b15_s
        # 11 use_persist
        # 12 persist_th
        # 13 use_dc
        # 14 dc_bars
        # 15 entry_gap_fast
        # 16 entry_gap_confirmed
        # 17 reentry_penalty
        # 18 trades
        # 19 both_hit_bars
        # 20 profit_usdt
        # 21 pnl_pct
        # 22 max_dd_pct
        # 23 rank
        # 24 eligible_pipeline
        # 25 eligible_top
        # 26 combo_index

        if sym not in best_rank_any:
            best_rank_any[sym] = row

        if (row[24] == 1) and (sym not in best_rank_pipeline):
            best_rank_pipeline[sym] = row

        if (row[25] == 1) and (sym not in best_rank_top):
            best_rank_top[sym] = row

        if sym not in best_profit:
            best_profit[sym] = row
        else:
            if row[20] > best_profit[sym][20]:
                best_profit[sym] = row
                
        # Ищем минимальную просадку (только среди тех, у кого достаточно сделок и профит > 0)
        if (row[25] == 1) and (row[20] > 0):
            if sym not in best_min_dd:
                best_min_dd[sym] = row
            else:
                if row[22] < best_min_dd[sym][22]:
                    best_min_dd[sym] = row

    missing_top = []

    for sym in sorted({row[0] for row in rows_all}):
        if sym not in best_rank_top:
            missing_top.append(sym)

    if missing_top:
        log.warning(
            f"Нет TOP-победителя (trades >= {MIN_TRADES_FOR_TOP}) для: {', '.join(missing_top)}"
        )

    def _params_txt(row, pick_tag: str) -> str:
        base = (
            f"delta={row[2]}, minScore={row[3]}, confL={row[4]}, confS={row[5]}, SLx={row[6]}, TPx={row[7]}, "
            f"b15={'ON' if row[8] else 'OFF'}(L={row[9]},S={row[10]}), "
            f"persist={'ON' if row[11] else 'OFF'}(th={row[12]}), "
            f"dc={'ON' if row[13] else 'OFF'}(bars={row[14]}), "
            f"gapFast={row[15]}, gapConf={row[16]}, reentryPen={row[17]}"
        )
        return base + f" | PICK={pick_tag}"

    top_rows = []

    for sym, row in sorted(best_rank_any.items(), key=lambda kv: kv[1][23], reverse=True)[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MAX_RANK_ANY"), row[18], row[20], row[21], row[22], row[23], row[19]])

    for sym, row in sorted(best_rank_top.items(), key=lambda kv: kv[1][23], reverse=True)[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MAX_RANK_TOP"), row[18], row[20], row[21], row[22], row[23], row[19]])

    for sym, row in sorted(best_profit.items(), key=lambda kv: kv[1][20], reverse=True)[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MAX_PROFIT"), row[18], row[20], row[21], row[22], row[23], row[19]])

    for sym, row in sorted(best_min_dd.items(), key=lambda kv: kv[1][22])[:5]:
        top_rows.append([sym, row[1], _params_txt(row, "MIN_DRAWDOWN"), row[18], row[20], row[21], row[22], row[23], row[19]])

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

    # Progress sheets
    wsP = replace_sheet("Progress_All")
    write_table(wsP, headers_all, rows_all, col_width=14, freeze_header=True, num_formats=num_formats_all)

    wsT = replace_sheet("Progress_Top")
    write_table(wsT, headers_top, top_rows, col_width=22, freeze_header=True, num_formats=num_formats_top)

    # Snapshots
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

    try:
        export = {
            "RUN_KEY": RUN_KEY,
            "rangeKey": RANGE_KEY,
            "pick": "MAX_RANK_PIPELINE",
            "optProfile": OPT_PROFILE,
            "comboGenVersion": COMBO_GEN_VERSION,
            "generatedUtc": datetime.now(timezone.utc).isoformat(),
            "stagePreset": STAGE_PRESETS[OPT_PROFILE],
            "profileConfig": _cfg,
            "symbols": {}
        }

        for sym, row in best_rank_pipeline.items():
            # Создаём fake_winner_data как dict из row (имитация load_stage_winner_for_symbol)
            fake_winner = {
                "DELTATHRESHOLD": float(row[2]),
                "MINSCORE": float(row[3]),
                "CONFIRMLONGMIN": float(row[4]),
                "CONFIRMSHORTMAX": float(row[5]),
                "SLMULT": float(row[6]),
                "TPMULT": float(row[7]),
                "USEBAYESMOMENTUMFILTER": bool(int(row[8])),
                "BAYESMOMENTUMLONGMIN": None if row[9] is None else float(row[9]),
                "BAYESMOMENTUMSHORTMAX": None if row[10] is None else float(row[10]),
                "USEDELTAPERSISTFILTER": bool(int(row[11])),
                "DELTAPERSISTTHRESHOLD": None if row[12] is None else float(row[12]),
                "DOUBLECONFIRMGO": bool(int(row[13])),
                "DCBARS": int(row[14]),
                "ENTRYSCOREGAPFAST": float(row[15]),
                "ENTRYSCOREGAPCONFIRMED": float(row[16]),
                "REENTRYSCOREPENALTY": float(row[17]),
                "exitmode": row[1],
                "meta": {
                    "rank": float(row[23]),
                    "trades": int(row[18]),
                    "profitUsdt": float(row[20]),
                    "pnlPct": float(row[21]),
                    "maxDdPct": float(row[22])
                }
            }
            #
            export["symbols"][sym] = {
                "DELTA_THRESHOLD": float(row[2]),
                "DELTATHRESHOLD": float(row[2]),

                "MIN_SCORE": float(row[3]),
                "MINSCORE": float(row[3]),

                "CONFIRM_LONG_MIN": float(row[4]),
                "CONFIRMLONGMIN": float(row[4]),

                "CONFIRM_SHORT_MAX": float(row[5]),
                "CONFIRMSHORTMAX": float(row[5]),

                "SL_MULT": float(row[6]),
                "sl_mult": float(row[6]),
                "SLMULT": float(row[6]),
                "slmult": float(row[6]),

                "TP_MULT": float(row[7]),
                "tp_mult": float(row[7]),
                "TPMULT": float(row[7]),
                "tpmult": float(row[7]),

                "USE_BAYES_MOMENTUM_FILTER": bool(int(row[8])),
                "USEBAYESMOMENTUMFILTER": bool(int(row[8])),

                "BAYES_MOMENTUM_LONG_MIN": None if row[9] is None else float(row[9]),
                "BAYESMOMENTUMLONGMIN": None if row[9] is None else float(row[9]),

                "BAYES_MOMENTUM_SHORT_MAX": None if row[10] is None else float(row[10]),
                "BAYESMOMENTUMSHORTMAX": None if row[10] is None else float(row[10]),

                "USE_DELTA_PERSIST_FILTER": bool(int(row[11])),
                "USEDELTAPERSISTFILTER": bool(int(row[11])),

                "DELTAPERSISTWINDOWSEC": int(DELTA_PERSIST_WIN_MIN * 60),
                "DELTA_PERSIST_THRESHOLD": None if row[12] is None else float(row[12]),
                "DELTAPERSISTTHRESHOLD": None if row[12] is None else float(row[12]),

                "DOUBLE_CONFIRM_GO": bool(int(row[13])),
                "DOUBLECONFIRMGO": bool(int(row[13])),

                "DC_BARS": int(row[14]),
                "DCBARS": int(row[14]),

                "ENTRY_SCORE_GAP_FAST": float(row[15]),
                "ENTRYSCOREGAPFAST": float(row[15]),

                "ENTRY_SCORE_GAP_CONFIRMED": float(row[16]),
                "ENTRYSCOREGAPCONFIRMED": float(row[16]),

                "REENTRY_SCORE_PENALTY": float(row[17]),
                "REENTRYSCOREPENALTY": float(row[17]),

                "exitmode": row[1],
                "exit_mode": row[1],
                "EXIT_MODE": row[1],

                "ATRPERIOD": int(ATR_PERIOD),
                "SIGNALDEBOUNCE": SIGNAL_DEBOUNCE_DEFAULT_SEC,
                "useAdx": bool(useAdx),
                "useAdx": bool(useAdx),
                "adxLen": int(adxLen),
                "adxSmoothing": int(adxSmoothing),
                "adxThreshold": float(adxThreshold),

                "meta": {
                    "rank": float(row[23]),
                    "trades": int(row[18]),
                    "profitUsdt": float(row[20]),
                    "pnlPct": float(row[21]),
                    "maxDdPct": float(row[22]),
                    "comboIndex": int(row[26]),
                }
            }


        p = os.path.join(RUNS_DIR, BESTPARAMS_FILE)

        tmp_p = p + ".tmp"
        with open(tmp_p, "w", encoding="utf-8") as f:
            json.dump(export, f, ensure_ascii=False, indent=2)
        os.replace(tmp_p, p)

        log.info(f"Best params JSON saved: {p} (symbols={len(export['symbols'])})")

    except Exception as e:
        log.warning(f"Best params JSON export failed: {e}")


# -----------------------
# MAIN
# -----------------------
def run(generate_winner_csv=True):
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
    log.info(f"OPT_PROFILE: {OPT_PROFILE}")
    log.info(f"RUN_KEY: {RUN_KEY}")
    log.info(f"Монет: {len(SYMBOLS)}")

    # ВАЖНО: total_combos() — это только генерация комбинаций (без симуляции),
    # нужно один раз для расчёта keep_k и прогресса.
    total_n_all = total_combos()
    log.info(f"Комбинаций на монету (полная сетка): {total_n_all}")
    log.info("="*60)

    stages = STAGE_PRESETS[OPT_PROFILE]
    log.info(f"STAGES: {json.dumps(stages, ensure_ascii=False)}")

    log.info(
        f"ACTIVE GRID 1 | delta={DELTA_THRESHOLDS} | min_score={MIN_SCORES} | "
        f"gap_fast={ENTRY_SCORE_GAP_FAST_LIST} | "
        f"gap_confirmed={ENTRY_SCORE_GAP_CONFIRMED_LIST} | "
        f"reentry_penalty={REENTRY_SCORE_PENALTY_LIST}"
    )

    log.info(
        f"ACTIVE GRID 2 | sl={SL_MULTS} | tp={TP_MULTS} | "
        f"conf_long={CONF_LONG_MINS} | conf_short={CONF_SHORT_MAXS} | "
        f"b15_long={B15_LONG_MINS} | b15_short={B15_SHORT_MAXS}"
    )

    log.info(
        f"ACTIVE GRID 3 | use_b15={USE_B15_FILTERS} | "
        f"use_persist={USE_DELTA_PERSIST_FILTERS} | persist={DELTA_PERSIST_THRESHOLDS} | "
        f"use_dc={USE_DOUBLE_CONFIRM_FILTERS} | dc_bars={DOUBLE_CONFIRM_BARS_LIST}"
    )

    for idx, sym in enumerate(SYMBOLS, 1):
        chk = load_checkpoint(sym)
        if chk.get("done"):
            if not generate_winner_csv:
                log.info(
                    f"[{idx}/{len(SYMBOLS)}] {sym}: расчеты готовы. "
                    f"CSV победителя отключен для профиля {OPT_PROFILE}, пропускаю."
                )
                continue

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

            r15, r30, atr, d5, d10, b15, tr30 = precompute_for_symbol(sym, c15, c30, c1m)

            exit_mode = str(_winner_get(
                sym_params,
                "exitmode",
                "exit_mode",
                "EXIT_MODE",
                default="SLTPONLY"
            ))

            delta_th = float(_winner_get_required(
                sym_params,
                "DELTATHRESHOLD",
                "DELTA_THRESHOLD"
            ))
            min_score = float(_winner_get_required(
                sym_params,
                "MINSCORE",
                "MIN_SCORE"
            ))
            conf_l = float(_winner_get_required(
                sym_params,
                "CONFIRMLONGMIN",
                "CONFIRM_LONG_MIN"
            ))
            conf_s = float(_winner_get_required(
                sym_params,
                "CONFIRMSHORTMAX",
                "CONFIRM_SHORT_MAX"
            ))

            slm = float(_winner_get_required(
                sym_params,
                "SL_MULT",
                "sl_mult",
                "SLMULT",
                "slmult"
            ))
            tpm = float(_winner_get_required(
                sym_params,
                "TP_MULT",
                "tp_mult",
                "TPMULT",
                "tpmult"
            ))

            use_b15 = int(bool(_winner_get(
                sym_params,
                "USE_BAYES_MOMENTUM_FILTER",
                "USEBAYESMOMENTUMFILTER",
                default=0
            )))
            b15_l_val = _winner_get(
                sym_params,
                "BAYES_MOMENTUM_LONG_MIN",
                "BAYESMOMENTUMLONGMIN"
            )
            b15_s_val = _winner_get(
                sym_params,
                "BAYES_MOMENTUM_SHORT_MAX",
                "BAYESMOMENTUMSHORTMAX"
            )
            b15_l = float(b15_l_val) if b15_l_val is not None else None
            b15_s = float(b15_s_val) if b15_s_val is not None else None

            use_persist = int(bool(_winner_get(
                sym_params,
                "USE_DELTA_PERSIST_FILTER",
                "USEDELTAPERSISTFILTER",
                default=0
            )))
            persist_val = _winner_get(
                sym_params,
                "DELTA_PERSIST_THRESHOLD",
                "DELTAPERSISTTHRESHOLD"
            )
            persist_th = float(persist_val) if persist_val is not None else None

            use_dc = bool(_winner_get(
                sym_params,
                "DOUBLE_CONFIRM_GO",
                "DOUBLECONFIRMGO",
                default=False
            ))
            eff_dc_bars = int(_winner_get(
                sym_params,
                "DC_BARS",
                "DCBARS",
                default=2
            )) if use_dc else 1

            entry_gap_fast = float(_winner_get(
                sym_params,
                "ENTRY_SCORE_GAP_FAST",
                "ENTRYSCOREGAPFAST",
                default=0.0
            ))
            entry_gap_confirmed = float(_winner_get(
                sym_params,
                "ENTRY_SCORE_GAP_CONFIRMED",
                "ENTRYSCOREGAPCONFIRMED",
                default=8.0
            ))
            reentry_penalty = float(_winner_get(
                sym_params,
                "REENTRY_SCORE_PENALTY",
                "REENTRYSCOREPENALTY",
                default=0.0
            ))
            signal_debounce_sec = int(_winner_get(
                sym_params,
                "SIGNALDEBOUNCE",
                "SIGNAL_DEBOUNCE",
                default=SIGNAL_DEBOUNCE_DEFAULT_SEC
            ))



            trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                sym, RUN_KEY,
                c15, r15, r30, atr, d5, d10, b15, tr30, c1m,
                delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                use_b15, b15_l, b15_s,
                use_persist, persist_th,
                use_dc, eff_dc_bars,
                signal_debounce_sec,
                entry_gap_fast, entry_gap_confirmed,
                reentry_penalty,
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

        r15, r30, atr, d5, d10, b15, tr30 = precompute_for_symbol(sym, c15, c30, c1m)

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
                     use_dc, eff_dc_bars,
                     entry_gap_fast, entry_gap_confirmed,
                     reentry_penalty) = combo

                    signal_debounce_sec = SIGNAL_DEBOUNCE_DEFAULT_SEC

                    trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                        sym,
                        RUN_KEY,
                        c15, r15, r30, atr, d5, d10, b15, tr30, c1m,
                        delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                        use_b15, b15_l, b15_s,
                        use_persist, persist_th,
                        use_dc, eff_dc_bars,
                        signal_debounce_sec,
                        entry_gap_fast, entry_gap_confirmed,
                        reentry_penalty,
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
                 use_dc, eff_dc_bars,
                 entry_gap_fast, entry_gap_confirmed,
                 reentry_penalty) = combo

                signal_debounce_sec = SIGNAL_DEBOUNCE_DEFAULT_SEC
                # Обычный прогон для Экселя (без записи CSV)
                trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                    sym,
                    RUN_KEY,
                    c15, r15, r30, atr, d5, d10, b15, tr30, c1m,
                    delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                    use_b15, b15_l, b15_s,
                    use_persist, persist_th,
                    use_dc, eff_dc_bars,
                    signal_debounce_sec,
                    entry_gap_fast, entry_gap_confirmed,
                    reentry_penalty,
                    i_from=0,
                    max_dd_stop_pct=stages[-1]["max_dd_stop_pct"],
                    collect_trade_log=False,
                    write_trade_log_csv=False,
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

                    "use_b15": bool(use_b15),
                    "b15_l": None if b15_l is None else float(b15_l),
                    "b15_s": None if b15_s is None else float(b15_s),

                    "use_persist": bool(use_persist),
                    "persist_th": None if persist_th is None else float(persist_th),

                    "use_dc": bool(use_dc),
                    "dc_bars": int(eff_dc_bars),
                    "entry_gap_fast": float(entry_gap_fast),
                    "entry_gap_confirmed": float(entry_gap_confirmed),
                    "reentry_penalty": float(reentry_penalty),

                    "trades": int(trades),
                    "both_hit_bars": int(both_hit_bars),
                    "profit_usdt": float(profit_usdt),
                    "pnl_pct": float(pnl),
                    "max_dd_pct": float(dd),
                    "ts_utc": datetime.now(timezone.utc).isoformat()
                })
                # Эти поля обязаны попасть в RESULTS_JSONL,
                # иначе build_excel() и будущий bestparams.json не узнают о новой логике входа.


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

            if generate_winner_csv:
                best_path = os.path.join(RUNS_DIR, BESTPARAMS_FILE)
                if os.path.exists(best_path):
                    with open(best_path, "r", encoding="utf-8") as f:
                        bp = json.load(f)

                    sym_params = bp.get("symbols", {}).get(sym)

                    if sym_params:
                        log.info(f"  Создаю CSV-лог сделок для {sym} на основе параметров-победителей...")
                        exit_mode = str(_winner_get(
                            sym_params,
                            "exitmode",
                            "exit_mode",
                            "EXIT_MODE",
                            default="SLTPONLY"
                        ))

                        delta_th = float(_winner_get_required(
                            sym_params,
                            "DELTATHRESHOLD",
                            "DELTA_THRESHOLD"
                        ))
                        min_score = float(_winner_get_required(
                            sym_params,
                            "MINSCORE",
                            "MIN_SCORE"
                        ))
                        conf_l = float(_winner_get_required(
                            sym_params,
                            "CONFIRMLONGMIN",
                            "CONFIRM_LONG_MIN"
                        ))
                        conf_s = float(_winner_get_required(
                            sym_params,
                            "CONFIRMSHORTMAX",
                            "CONFIRM_SHORT_MAX"
                        ))

                        slm = float(_winner_get_required(
                            sym_params,
                            "SL_MULT",
                            "sl_mult",
                            "SLMULT",
                            "slmult"
                        ))
                        tpm = float(_winner_get_required(
                            sym_params,
                            "TP_MULT",
                            "tp_mult",
                            "TPMULT",
                            "tpmult"
                        ))

                        use_b15 = int(bool(_winner_get(
                            sym_params,
                            "USE_BAYES_MOMENTUM_FILTER",
                            "USEBAYESMOMENTUMFILTER",
                            default=0
                        )))
                        b15_l_val = _winner_get(
                            sym_params,
                            "BAYES_MOMENTUM_LONG_MIN",
                            "BAYESMOMENTUMLONGMIN"
                        )
                        b15_s_val = _winner_get(
                            sym_params,
                            "BAYES_MOMENTUM_SHORT_MAX",
                            "BAYESMOMENTUMSHORTMAX"
                        )
                        b15_l = float(b15_l_val) if b15_l_val is not None else None
                        b15_s = float(b15_s_val) if b15_s_val is not None else None

                        use_persist = int(bool(_winner_get(
                            sym_params,
                            "USE_DELTA_PERSIST_FILTER",
                            "USEDELTAPERSISTFILTER",
                            default=0
                        )))
                        persist_val = _winner_get(
                            sym_params,
                            "DELTA_PERSIST_THRESHOLD",
                            "DELTAPERSISTTHRESHOLD"
                        )
                        persist_th = float(persist_val) if persist_val is not None else None

                        use_dc = bool(_winner_get(
                            sym_params,
                            "DOUBLE_CONFIRM_GO",
                            "DOUBLECONFIRMGO",
                            default=False
                        ))
                        eff_dc_bars = int(_winner_get(
                            sym_params,
                            "DC_BARS",
                            "DCBARS",
                            default=2
                        )) if use_dc else 1

                        entry_gap_fast = float(_winner_get(
                            sym_params,
                            "ENTRY_SCORE_GAP_FAST",
                            "ENTRYSCOREGAPFAST",
                            default=0.0
                        ))
                        entry_gap_confirmed = float(_winner_get(
                            sym_params,
                            "ENTRY_SCORE_GAP_CONFIRMED",
                            "ENTRYSCOREGAPCONFIRMED",
                            default=8.0
                        ))
                        reentry_penalty = float(_winner_get(
                            sym_params,
                            "REENTRY_SCORE_PENALTY",
                            "REENTRYSCOREPENALTY",
                            default=0.0
                        ))
                        signal_debounce_sec = int(_winner_get(
                            sym_params,
                            "SIGNALDEBOUNCE",
                            "SIGNAL_DEBOUNCE",
                            default=SIGNAL_DEBOUNCE_DEFAULT_SEC
                        ))



                        trades, pnl, dd, both_hit_bars, profit_usdt = simulate_combo_fast(
                            sym, RUN_KEY,
                            c15, r15, r30, atr, d5, d10, b15, tr30 ,c1m,
                            delta_th, min_score, conf_l, conf_s, slm, tpm, exit_mode,
                            use_b15, b15_l, b15_s,
                            use_persist, persist_th,
                            use_dc, eff_dc_bars,
                            signal_debounce_sec,
                            entry_gap_fast, entry_gap_confirmed,
                            reentry_penalty,
                            i_from=0,
                            max_dd_stop_pct=None,
                            collect_trade_log=True,
                            write_trade_log_csv=True,
                        )

                        log.info(f"  CSV успешно записан: trades_{sym}_{RUN_KEY}.csv | Trades: {trades} | Profit: {profit_usdt:.2f}")
                    else:
                        log.warning(
                            f"  Для {sym} нет pipeline-победителя в bestparams.json "
                            f"(нужно trades >= {MIN_TRADES_FOR_PIPELINE}). CSV не создаю."
                        )
                else:
                    log.warning(f"  Файл {best_path} не найден. CSV победителя не создан.")
            else:
                log.info(f"  CSV победителя отключен для профиля {OPT_PROFILE} (промежуточный этап pipeline).")

    log.info("\nВсе монеты обработаны. Пишу финальный snapshot...")
    build_excel(progress_only=False)
    log.info(f"ГОТОВО! Файл: {OUT_XLSM_FILE}")

    
if __name__ == "__main__":
    try:
        if AUTO_PIPELINE:
            log.info(f"[MAIN] AUTO_PIPELINE=True | rebuild_symbols={sorted(_get_rebuild_symbols())}")
            run_pipeline()
        else:
            log.info("[MAIN] AUTO_PIPELINE=False | run()")
            run()
    except KeyboardInterrupt:
        log.info("Остановлено пользователем (Ctrl+C). Запусти снова — продолжит с чекпоинта.")
        raise SystemExit(0)

