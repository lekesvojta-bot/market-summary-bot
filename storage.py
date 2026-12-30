"""Ukládání dat z každého běhu do docs/data/ - odtud je čte webový dashboard.

Soubory:
- history.json          malý záznam cen z každého běhu (pro grafy a týdenní trendy)
- latest.json           kompletní data posledního běhu
- archive/<ts>.json     kopie latest.json pro každý běh (max ARCHIVE_LIMIT kusů)
- archive/index.json    seznam dostupných archivních souborů (aby je web našel)
"""

import json
import os
from datetime import datetime, timedelta, timezone

DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "docs", "data")
ARCHIVE_DIR = os.path.join(DATA_DIR, "archive")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
ARCHIVE_LIMIT = 200  # asi 4 měsíce při dvou přehledech za pracovní den


def _read_json(path, default):
    if not os.path.exists(path):
        return default
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def _write_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=1)


def load_history():
    return _read_json(HISTORY_FILE, [])


def append_history(stocks, timestamp):
    """Přidá do historie jeden záznam: čas + cena a % změna každé akcie."""
    history = load_history()
    prices = {}
    for stock in stocks:
        quote = stock["quote"]
        if quote:
            prices[stock["symbol"]] = {
                "price": quote["price"],
                "change_pct": round(quote["change_pct"], 2),
            }
    history.append({"timestamp": timestamp, "prices": prices})
    _write_json(HISTORY_FILE, history)
    return history


def hours_since_last_run(history, now):
    """Kolik hodin uplynulo od posledního přehledu, None u úplně prvního."""
    if not history:
        return None
    return (now - datetime.fromisoformat(history[-1]["timestamp"])).total_seconds() / 3600


def get_week_change(history, symbol, current_price):
    """% změna ceny oproti záznamu starému ~7 dní (nejbližšímu 7 dnům v okně
    6-8 dní). Vrátí None, když v okně žádný záznam není, např. po výpadku bota -
    kratší období by se jinak na webu tvářilo jako týdenní změna."""
    if not history or not current_price:
        return None
    now = datetime.now(timezone.utc)
    best = None
    for record in history:
        entry = record["prices"].get(symbol)
        if not entry:
            continue
        recorded_at = datetime.fromisoformat(record["timestamp"])
        age_days = (now - recorded_at).total_seconds() / 86400
        if not 6 <= age_days <= 8:
            continue
        distance = abs(age_days - 7)
        if best is None or distance < best[0]:
            best = (distance, entry["price"])
    if best is None:
        return None
    old_price = best[1]
    return (current_price - old_price) / old_price * 100


def get_all_time_high(symbol, year_high, quote, baseline=None):
    """Historické maximum jako {"price", "date"}, nebo None.

    Finnhub zná jen 52 týdnů, starší rekord si proto bot přenáší z minulého běhu
    (poprvé z config.py). Rekordy z posledního roku bere vždy znovu z Finnhubu,
    ten je po rozdělení akcií (splitu) přepočítá. Starší by se musel opravit ručně.
    """
    now = datetime.now(timezone.utc)
    previous = None
    for stock in _read_json(os.path.join(DATA_DIR, "latest.json"), {}).get("stocks", []):
        if stock["symbol"] == symbol:
            previous = stock.get("ath")

    def is_needed(record):
        # Týden rezerva: včerejší rekord ještě ve Finnhubu být nemusí.
        age = now - datetime.fromisoformat(record["date"]).replace(tzinfo=timezone.utc)
        return not year_high or age > timedelta(days=360) or age < timedelta(days=7)

    candidates = [record for record in (baseline, previous) if record and is_needed(record)]
    if year_high:
        candidates.append(year_high)
    if quote and quote.get("day_high"):
        candidates.append({"price": quote["day_high"], "date": now.strftime("%Y-%m-%d")})
    return max(candidates, key=lambda record: record["price"], default=None)


def get_year_range(metrics, quote):
    """Nejnižší a nejvyšší cena za 52 týdnů včetně dneška, nebo None."""
    if not metrics["year_low"] or not metrics["year_high"] or not quote:
        return None
    today = [quote[key] for key in ("price", "day_low", "day_high") if quote.get(key)]
    return {
        "low": min(metrics["year_low"], *today),
        "high": max(metrics["year_high"]["price"], *today),
    }


MAX_SOURCES = 5


def _source_positions(numbers, news):
    """Převede čísla novinek od Claude (od 1) na pozice v seznamu `news` (od 0).

    Vynechá opakovaná a neexistující čísla. None znamená, že je Claude nedodal,
    web pak ukáže nejnovější novinky.
    """
    if numbers is None:
        return None
    valid = [number - 1 for number in dict.fromkeys(numbers) if 1 <= number <= len(news)]
    return valid[:MAX_SOURCES]


def _stock_entry(stock, ai_output):
    # Claude vrací pro akcii objekt {"analysis", "outlook"}; starší verze
    # promptu vracela jen string - obojí umíme zpracovat.
    ai_stock = ai_output["stocks"].get(stock["symbol"], "")
    if isinstance(ai_stock, dict):
        analysis = ai_stock.get("analysis", "")
        outlook = ai_stock.get("outlook")
        sources = _source_positions(ai_stock.get("sources"), stock["news"])
        pros, cons = ai_stock.get("pros"), ai_stock.get("cons")
    else:
        analysis = ai_stock
        outlook = None
        sources = pros = cons = None
    return {
        "symbol": stock["symbol"],
        "name": stock.get("name"),
        "quote": stock["quote"],
        "news": stock["news"],
        "note": stock.get("note"),
        "earnings_date": stock.get("earnings_date"),
        "next_earnings": stock.get("next_earnings"),
        "last_earnings": stock.get("last_earnings"),
        "week_change_pct": stock.get("week_change_pct"),
        "period_returns": stock.get("period_returns"),
        "ath": stock.get("ath"),
        "year_range": stock.get("year_range"),
        "pros": pros,
        "cons": cons,
        "analysis": analysis,
        "outlook": outlook,
        "sources": sources,
    }


def save_run(stocks, macro_news, ai_output, timestamp, prices_note=None, market=None):
    """Uloží kompletní data běhu pro web: latest.json + kopii do archivu."""
    # "macro" je nově pole položek pro feed; kdyby přišel string (stará
    # verze), uloží se do macro_analysis, se kterým web také umí pracovat.
    macro_value = ai_output.get("macro", "")
    run_data = {
        "timestamp": timestamp,
        "prices_note": prices_note,
        "market": market,
        "stocks": [_stock_entry(stock, ai_output) for stock in stocks],
        "macro_news": macro_news,
        "macro": macro_value if isinstance(macro_value, list) else None,
        "macro_analysis": macro_value if isinstance(macro_value, str) else "",
        "tips": ai_output.get("tips", []),
        "glossary": ai_output.get("glossary"),
        "weekly_recap": ai_output.get("weekly_recap"),
    }

    _write_json(os.path.join(DATA_DIR, "latest.json"), run_data)

    # Archiv: soubor pojmenovaný podle času běhu + aktualizace indexu.
    archive_name = datetime.fromisoformat(timestamp).strftime("%Y-%m-%d-%H%M") + ".json"
    _write_json(os.path.join(ARCHIVE_DIR, archive_name), run_data)

    index_path = os.path.join(ARCHIVE_DIR, "index.json")
    index = _read_json(index_path, [])
    if archive_name not in index:
        index.append(archive_name)
    index.sort(reverse=True)

    # Přeteklé archivy smažeme, ať repozitář neroste donekonečna.
    for old_name in index[ARCHIVE_LIMIT:]:
        old_path = os.path.join(ARCHIVE_DIR, old_name)
        if os.path.exists(old_path):
            os.remove(old_path)
    index = index[:ARCHIVE_LIMIT]

    _write_json(index_path, index)
