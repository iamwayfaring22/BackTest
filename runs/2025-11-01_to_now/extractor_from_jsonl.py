import json
from collections import defaultdict

# Загружаем все записи из jsonl
data = []
with open('results_2025-11-01_to_now_5bfa934da4.jsonl', 'r') as f:
    for line in f:
        data.append(json.loads(line))

# Фильтруем только ETHUSDT
eth_data = [d for d in data if d['symbol'] == 'ETHUSDT']

# Вычисляем rank для каждой комбинации и выбираем лучшую
best = None
best_rank = -float('inf')
for d in eth_data:
    rank = d['pnl_pct'] - 0.7 * d['max_dd_pct']
    if rank > best_rank and d['trades'] >= 20:  # учитываем min trades
        best_rank = rank
        best = d

if best:
    # Формируем структуру bestparams.json
    best_params = {
        "runKey": best['run_key'],
        "rangeKey": "2025-11-01_to_now",
        "pick": "MAX_RANK_ELIGIBLE",
        "generatedUtc": best['ts_utc'],
        "symbols": {
            "ETHUSDT": {
                "DELTA_THRESHOLD": best['delta_th'],
                "MIN_SCORE": best['min_score'],
                "CONFIRM_LONG_MIN": best['conf_l'],
                "CONFIRM_SHORT_MAX": best['conf_s'],
                "USE_BAYES_MOMENTUM_FILTER": best['use_b15'],
                "BAYES_MOMENTUM_LONG_MIN": best['b15_l'],
                "BAYES_MOMENTUM_SHORT_MAX": best['b15_s'],
                "USE_DELTA_PERSIST_FILTER": best['use_persist'],
                "DELTA_PERSIST_WINDOW_SEC": 600,  # берётся из конфига
                "DELTA_PERSIST_THRESHOLD": best['persist_th'],
                "DOUBLE_CONFIRM_GO": best['dc_bars'] >= 2,
                "exit_mode": best['exit_mode'],
                "sl_mult": best['sl_mult'],
                "tp_mult": best['tp_mult'],
                "SL_MULT": best['sl_mult'],
                "TP_MULT": best['tp_mult'],
                "ATR_PERIOD": 10,  # из настроек
                "useAdx": False,    # если не используется
                "adxLen": 14,
                "adxSmoothing": 14,
                "adxThreshold": 20.0,
                "meta": {
                    "trades": best['trades'],
                    "bothHitBars": best['both_hit_bars'],
                    "profitUsdt": best['profit_usdt'],
                    "pnlPct": best['pnl_pct'],
                    "maxDdPct": best['max_dd_pct'],
                    "rank": best_rank,
                    "comboIndex": best['combo_index']
                }
            }
        }
    }

    with open('bestparams.json', 'w') as f:
        json.dump(best_params, f, indent=2)
    print("bestparams.json создан")
else:
    print("Не найдено подходящих комбинаций")