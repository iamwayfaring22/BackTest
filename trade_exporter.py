
# Функции для расчёта индикаторов скопируем из quick_walk (или вынесем в отдельный модуль)
# Для простоты скопируем необходимые функции здесь, но лучше вынести в общий модуль.
# Однако, чтобы избежать дублирования, импортируем их из quick_walk, если они там доступны.
# Но quick_walk может быть большим, поэтому лучше вынести в indicators.py.
# Пока сделаем допущение, что нужные функции уже есть в simulator или quick_walk.
# На самом деле simulate_combo_fast требует уже готовые массивы r15, r30, atr и т.д.
# Значит, нам нужно самим их рассчитать. Для этого скопируем функции из quick_walk.
# Так как quick_walk содержит много кода, проще создать отдельный модуль indicators.py.
# Я предлагаю создать файл indicators.py и вынести туда:
# - bayes_red_series, tanh_like, atr_rma_series, build_updn_prefix_1m, delta_window_series,
#   b15_series, r30_on_15m, precompute_for_symbol
# И импортировать их оттуда.
# Но чтобы не усложнять, пока вставим копии этих функций прямо в этот скрипт.
# Это не очень красиво, но для демонстрации сойдёт.

# Однако объём кода велик. Лучше создать отдельный модуль, а здесь импортировать.
# Поскольку у нас уже есть quick_walk, можно импортировать оттуда, но тогда при запуске
# trade_exporter.py из той же папки это будет работать. Но quick_walk содержит много лишнего.
# Риск конфликтов минимален. Поэтому просто импортируем нужные функции из quick_walk.

# Добавим путь к папке BackTest, где лежит quick_walk (если скрипт запускается из корня)
# Но trade_exporter.py лежит в BackTest, значит quick_walk в той же папке.

#!/usr/bin/env python3
# trade_exporter.py - генерация отчётов по сделкам из bestparams.json

import os
import sys
import json
import logging
from datetime import datetime
from pathlib import Path

import openpyxl
from openpyxl.styles import numbers, PatternFill
from openpyxl.utils import get_column_letter

# Добавляем путь к модулям (предполагаем, что скрипт лежит в BackTest)
sys.path.insert(0, os.path.dirname(__file__))

try:
    from simulator import simulate_combo_fast, TRADE_CASH
except ImportError:
    print("Ошибка: не найден модуль simulator.py. Убедитесь, что он находится в той же папке.")
    sys.exit(1)

try:
    from quick_walk_2026_01_01 import (
        precompute_for_symbol,
        kline_to_ohlcv
    )
except ImportError:
    print("Ошибка: не удалось импортировать функции из quick_walk_2026_01_01.py.")
    sys.exit(1)

# Настройка логирования
logging.basicConfig(level=logging.INFO, format='[%(asctime)s] %(levelname)s - %(message)s')
log = logging.getLogger("TradeExporter")

# Папки
CACHE_DIR_BASE = "./cache_klines"
REPORTS_DIR = "./trade_reports"
os.makedirs(REPORTS_DIR, exist_ok=True)

# Цвет для столбца profit_usdt (бледно-оранжевый)
PROFIT_FILL = PatternFill(start_color="FFE0B2", end_color="FFE0B2", fill_type="solid")

def load_best_params(bestparams_path="bestparams.json"):
    """Загружает bestparams.json и возвращает dict."""
    if not os.path.exists(bestparams_path):
        log.error(f"Файл {bestparams_path} не найден.")
        return None
    with open(bestparams_path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data

def get_symbols_from_user(symbols_list):
    """Интерактивный выбор символов из списка."""
    print("\nДоступные символы:")
    for i, sym in enumerate(symbols_list, 1):
        print(f"{i}. {sym}")
    print("0. Все символы")
    choice = input("Введите номера символов через запятую (например, 1,3) или 0 для всех: ").strip()
    if choice == "0":
        return symbols_list
    try:
        indices = [int(x.strip()) for x in choice.split(",") if x.strip()]
        selected = [symbols_list[i-1] for i in indices if 1 <= i <= len(symbols_list)]
        if not selected:
            print("Ничего не выбрано. Выход.")
            return None
        return selected
    except ValueError:
        print("Неверный ввод. Выход.")
        return None

def edit_params(params):
    """Интерактивное редактирование параметров."""
    print("\nТекущие параметры (можно изменить):")
    editable = [
        ("delta_th", "Порог Δ", "float"),
        ("min_score", "Min Score", "float"),
        ("conf_l", "Confirm LONG min", "float"),
        ("conf_s", "Confirm SHORT max", "float"),
        ("sl_mult", "SL множитель", "float"),
        ("tp_mult", "TP множитель", "float"),
        ("b15_l", "b15 LONG min", "float"),
        ("b15_s", "b15 SHORT max", "float"),
        ("persist_th", "Persist порог", "float"),
        ("eff_dc_bars", "Double confirm бары", "int"),
        ("use_b15", "Использовать b15", "bool"),
        ("use_persist", "Использовать persist", "bool"),
    ]
    new_params = params.copy()
    for key, desc, typ in editable:
        if key not in new_params:
            continue
        current = new_params[key]
        prompt = f"  {desc} ({key}) [{current}]: "
        val = input(prompt).strip()
        if val:
            if typ == "float":
                try:
                    new_params[key] = float(val)
                except ValueError:
                    print("    Неверное число, оставлено прежнее.")
            elif typ == "int":
                try:
                    new_params[key] = int(val)
                except ValueError:
                    print("    Неверное целое, оставлено прежнее.")
            elif typ == "bool":
                lower = val.lower()
                if lower in ('y', 'yes', 'true', '1'):
                    new_params[key] = True
                elif lower in ('n', 'no', 'false', '0'):
                    new_params[key] = False
                else:
                    print("    Неверное значение, оставлено прежнее.")
    print("\nИтоговые параметры:")
    for key, value in new_params.items():
        print(f"  {key}: {value}")
    confirm = input("Применить эти параметры? (Y/n): ").strip().lower()
    if confirm in ('', 'y', 'yes'):
        return new_params
    else:
        print("Параметры не изменены.")
        return params

def load_candles_from_cache(symbol, range_key, interval):
    """Загружает свечи из файла кэша."""
    cache_dir = os.path.join(CACHE_DIR_BASE, range_key)
    filename = f"{symbol}_{interval}_{range_key}.json"
    filepath = os.path.join(cache_dir, filename)
    if not os.path.exists(filepath):
        log.error(f"Файл кэша не найден: {filepath}")
        return None
    with open(filepath, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [kline_to_ohlcv(k) for k in data]

def generate_report(symbol, params, range_key, timestamp):
    """
    Генерирует XLSX-отчёт для одного символа.
    params должен содержать все ключи, необходимые для simulate_combo_fast.
    """
    log.info(f"Обработка символа {symbol}...")

    # Загружаем свечи
    c15 = load_candles_from_cache(symbol, range_key, "15m")
    c30 = load_candles_from_cache(symbol, range_key, "30m")
    c1m = load_candles_from_cache(symbol, range_key, "1m")
    if c15 is None or c30 is None or c1m is None:
        log.error(f"Не удалось загрузить свечи для {symbol}. Пропускаем.")
        return

    # Вычисляем индикаторы
    try:
        r15, r30, atr, d5, d10, b15 = precompute_for_symbol(c15, c30, c1m)
    except Exception as e:
        log.error(f"Ошибка при предвычислении индикаторов для {symbol}: {e}")
        return

    # Извлекаем параметры
    delta_th = params.get("delta_th")
    min_score = params.get("min_score")
    conf_l = params.get("conf_l")
    conf_s = params.get("conf_s")
    sl_mult = params.get("sl_mult")
    tp_mult = params.get("tp_mult")
    use_b15 = params.get("use_b15", True)
    b15_l = params.get("b15_l")
    b15_s = params.get("b15_s")
    use_persist = params.get("use_persist", True)
    persist_th = params.get("persist_th")
    eff_dc_bars = params.get("eff_dc_bars", 1)

    # Запускаем симуляцию
    log.info("Запуск симуляции...")
    try:
        result = simulate_combo_fast(
            symbol, "export",
            c15, r15, r30, atr, d5, d10, b15, c1m,
            delta_th, min_score, conf_l, conf_s, sl_mult, tp_mult, "SLTP_ONLY",
            use_b15, b15_l, b15_s,
            use_persist, persist_th,
            eff_dc_bars,
            i_from=0,
            max_dd_stop_pct=None,
            collect_trade_log=True,
            write_trade_log_csv=False
        )
    except Exception as e:
        log.error(f"Ошибка при симуляции для {symbol}: {e}")
        return

    trades_count, pnl, dd, both_hit, profit_total, trade_log = result
    if not trade_log:
        log.warning(f"Для {symbol} нет сделок.")
        return

    # Создаём XLSX
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Trades"

    # --- Горизонтальное размещение параметров ---
    # Строка 1: заголовки параметров
    param_headers = [
        "symbol", "rangeKey", "delta_th", "min_score", "conf_l", "conf_s",
        "sl_mult", "tp_mult", "use_b15", "b15_l", "b15_s", "use_persist",
        "persist_th", "eff_dc_bars", "timestamp"
    ]
    param_values = [
        symbol, range_key, delta_th, min_score, conf_l, conf_s,
        sl_mult, tp_mult, use_b15, b15_l, b15_s, use_persist,
        persist_th, eff_dc_bars, timestamp
    ]
    ws.append(param_headers)          # строка 1
    ws.append(param_values)            # строка 2

    # Пустая строка-разделитель
    ws.append([])

    # Вычисляем кумулятивную прибыль и просадку
    cumulative = 0.0
    peak = 0.0
    for tr in trade_log:
        # Вычисляем profit_usdt для сделки, если его ещё нет
        if "profit_usdt" not in tr:
            tr["profit_usdt"] = TRADE_CASH * (tr["ret_pct"] / 100.0)
        cumulative += tr["profit_usdt"]
        peak = max(peak, cumulative)
        tr["cumulative_profit"] = cumulative
        tr["drawdown"] = peak - cumulative

    # Заголовки сделок
    trade_headers = [
        "symbol", "side", "entry_time_utc", "exit_bar_open_utc", "entry_px",
        "exit_px", "exit_reason", "profit_usdt", "PnL %", "equity",
        "cumulative_profit", "drawdown", "anomaly"
    ]
    ws.append(trade_headers)

    # Данные сделок
    for tr in trade_log:
        entry_time = tr["entry_time_utc"]
        exit_time = tr["exit_bar_open_utc"]
        exit_reason = tr["exit_reason"]

        anomaly = ""
        if entry_time == exit_time:
            anomaly = "enter|exit time error"
        elif exit_reason.startswith("BOTH_"):
            anomaly = "sl|tp error"

        row = [
            tr["symbol"],
            tr["side"],
            entry_time,
            exit_time,
            tr["entry_px"],
            tr["exit_px"],
            exit_reason,
            tr["profit_usdt"],
            tr["ret_pct"],
            tr["equity"],
            tr["cumulative_profit"],
            tr["drawdown"],
            anomaly
        ]
        ws.append(row)

    # --- Форматирование чисел ---
    # Столбцы: entry_px (E), exit_px (F) – числа с двумя знаками
    # profit_usdt (H) – числа с двумя знаками
    # PnL % (I) – проценты
    # equity (J) – числа с двумя знаками
    for col_letter in ['E', 'F', 'H', 'J', 'K', 'L']:
        for cell in ws[col_letter][4:]:  # начиная со строки 5 (данные)
            if cell.value is not None:
                cell.number_format = numbers.FORMAT_NUMBER_00
    for cell in ws['I'][4:]:
        if cell.value is not None:
            cell.number_format = numbers.FORMAT_PERCENTAGE_00

    # --- Закрепление заголовков сделок ---
    # Заголовки сделок в строке 4, закрепляем на ячейке A5
    ws.freeze_panes = "A5"

    # --- Цвет для столбца profit_usdt (бледно-оранжевый) ---
    for cell in ws['H'][4:]:
        cell.fill = PROFIT_FILL

    # Автоширина колонок
    for col in ws.columns:
        max_len = 0
        col_letter = col[0].column_letter
        for cell in col:
            if cell.value:
                max_len = max(max_len, len(str(cell.value)))
        ws.column_dimensions[col_letter].width = max_len + 2

    # Сохраняем файл
    filename = f"trades_{symbol}_{range_key}_{timestamp}.xlsx"
    filepath = os.path.join(REPORTS_DIR, filename)
    wb.save(filepath)
    log.info(f"Отчёт сохранён: {filepath} (сделок: {trades_count}, итоговый PnL: {profit_total:.2f} USDT)")

def main():
    # Парсинг аргументов командной строки
    bestparams_path = "bestparams.json"
    if len(sys.argv) > 1:
        bestparams_path = sys.argv[1]

    data = load_best_params(bestparams_path)
    if data is None:
        return

    range_key = data.get("rangeKey")
    if not range_key:
        log.error("В bestparams.json отсутствует rangeKey")
        return

    symbols_data = data.get("symbols", {})
    if not symbols_data:
        log.error("В bestparams.json нет символов")
        return

    symbol_list = list(symbols_data.keys())
    selected_symbols = get_symbols_from_user(symbol_list)
    if not selected_symbols:
        return

    timestamp = datetime.now().strftime("%y%m%d_%H%M%S")

    for sym in selected_symbols:
        p = symbols_data[sym]
        params = {
            "delta_th": p.get("DELTA_THRESHOLD"),
            "min_score": p.get("MIN_SCORE"),
            "conf_l": p.get("CONFIRM_LONG_MIN"),
            "conf_s": p.get("CONFIRM_SHORT_MAX"),
            "sl_mult": p.get("sl_mult"),
            "tp_mult": p.get("tp_mult"),
            "use_b15": p.get("USE_BAYES_MOMENTUM_FILTER", True),
            "b15_l": p.get("BAYES_MOMENTUM_LONG_MIN"),
            "b15_s": p.get("BAYES_MOMENTUM_SHORT_MAX"),
            "use_persist": p.get("USE_DELTA_PERSIST_FILTER", True),
            "persist_th": p.get("DELTA_PERSIST_THRESHOLD"),
            "eff_dc_bars": 2 if p.get("DOUBLE_CONFIRM_GO") else 1,
        }

        print(f"\n--- Настройки для {sym} ---")
        edited_params = edit_params(params)
        if edited_params is None:
            continue

        generate_report(sym, edited_params, range_key, timestamp)

if __name__ == "__main__":
    main()