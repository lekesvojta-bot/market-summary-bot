import time
from datetime import datetime, timedelta

import requests

from config import FINNHUB_API_KEY

BASE_URL = "https://finnhub.io/api/v1"

# Kolik novinek nejvýš použít. Více novinek = delší prompt a dražší volání Claude.
STOCK_NEWS_LIMIT = 20
MACRO_NEWS_LIMIT = 8


def _get(endpoint, params):
    params = {**params, "token": FINNHUB_API_KEY}
    # Finnhub občas neodpoví včas (timeout) - zkusíme až 3x, mezi pokusy
    # krátká pauza. Až když selžou všechny pokusy, pustíme chybu dál.
    last_error = None
    for attempt in range(3):
        try:
            response = requests.get(f"{BASE_URL}{endpoint}", params=params, timeout=15)
            response.raise_for_status()
            return response.json()
        except Exception as error:
            last_error = error
            print(f"[finnhub] Pokus {attempt + 1}/3 pro {endpoint} selhal: {error}")
            time.sleep(3)
    raise last_error


def get_quote(symbol):
    """Vrátí aktuální cenu, % změnu a denní rozpětí (high/low/open)."""
    try:
        data = _get("/quote", {"symbol": symbol})
        price = data["c"]
        previous_close = data["pc"]
        change_pct = 0.0
        if previous_close:
            change_pct = (price - previous_close) / previous_close * 100
        return {
            "symbol": symbol,
            "price": price,
            "change_pct": change_pct,
            "day_high": data.get("h"),
            "day_low": data.get("l"),
            "day_open": data.get("o"),
            "time": data.get("t"),  # čas posledního obchodu (unix)
        }
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout cenu pro {symbol}: {error}")
        return None


def _filter_recent(news_items, cutoff_timestamp):
    """Vrátí novinky novější než cutoff, seřazené od nejnovější."""
    recent = [item for item in news_items if item.get("datetime", 0) >= cutoff_timestamp]
    recent.sort(key=lambda item: item["datetime"], reverse=True)
    return recent


def _spread_over_time(recent, cutoff_timestamp, limit):
    """Vybere až `limit` novinek rovnoměrně z celého období (vstup od nejnovější).

    Období se rozdělí na `limit` stejně dlouhých úseků a z každého se vezme
    nejnovější novinka. Místa po prázdných úsecích doplní nejnovější zbylé.
    """
    if len(recent) <= limit:
        return recent
    slot_length = (time.time() - cutoff_timestamp) / limit
    used_slots = set()
    picked = []
    rest = []
    for item in recent:
        slot = min(int((item["datetime"] - cutoff_timestamp) / slot_length), limit - 1)
        if slot in used_slots:
            rest.append(item)
        else:
            used_slots.add(slot)
            picked.append(item)
    picked += rest[: limit - len(picked)]
    picked.sort(key=lambda item: item["datetime"], reverse=True)
    return picked


def _simplify(news_items):
    """Nechá z novinek jen pole, která bot a web používají."""
    return [
        {
            "headline": item.get("headline", ""),
            "summary": item.get("summary", ""),
            "source": item.get("source", ""),
            "url": item.get("url", ""),
            "datetime": item.get("datetime"),
        }
        for item in news_items
    ]


def get_company_news(symbol, hours):
    """Vrátí až STOCK_NEWS_LIMIT novinek rovnoměrně z posledních `hours` hodin."""
    cutoff_timestamp = time.time() - hours * 3600
    # from/to bere Finnhub jen jako datum (ne čas), takže bereme o den víc
    # dozadu, aby se do výběru vešly i novinky těsně po půlnoci.
    date_from = (datetime.utcnow() - timedelta(hours=hours + 24)).strftime("%Y-%m-%d")
    date_to = datetime.utcnow().strftime("%Y-%m-%d")
    try:
        news = _get("/company-news", {"symbol": symbol, "from": date_from, "to": date_to})
        recent = _filter_recent(news, cutoff_timestamp)
        return _simplify(_spread_over_time(recent, cutoff_timestamp, STOCK_NEWS_LIMIT))
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout novinky pro {symbol}: {error}")
        return []


def get_next_earnings(symbol):
    """Vrátí nejbližší kvartální výsledky do 90 dnů jako {"date", "hour"}, jinak None.

    "hour" od Finnhubu: amc = po zavření trhu, bmo = před otevřením, dmh = během dne.
    """
    date_from = datetime.utcnow().strftime("%Y-%m-%d")
    date_to = (datetime.utcnow() + timedelta(days=90)).strftime("%Y-%m-%d")
    try:
        data = _get(
            "/calendar/earnings", {"symbol": symbol, "from": date_from, "to": date_to}
        )
        events = data.get("earningsCalendar", [])
        if not events:
            return None
        nearest = min(events, key=lambda event: event["date"])
        return {"date": nearest["date"], "hour": nearest.get("hour")}
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout earnings pro {symbol}: {error}")
        return None


def get_last_earnings(symbol):
    """Vrátí poslední zveřejněné kvartální výsledky, nebo None (např. u ETF).

    Formát: {"date", "quarter", "year", "actual", "estimate", "beat"} - beat=True
    znamená zisk na akcii (EPS) nad odhadem analytiků. "quarter" a "year" jsou
    fiskální. "date" NENÍ den zveřejnění, ale konec čtvrtletí zaokrouhlený
    Finnhubem na kalendářní - může být i v budoucnosti, proto ho nezobrazujeme.
    """
    try:
        data = _get("/stock/earnings", {"symbol": symbol})
        if not data:
            return None
        latest = max(data, key=lambda event: event.get("period", ""))
        actual = latest.get("actual")
        estimate = latest.get("estimate")
        if actual is None or estimate is None:
            return None
        return {
            "date": latest["period"],
            "quarter": latest.get("quarter"),
            "year": latest.get("year"),
            "actual": round(actual, 2),
            "estimate": round(estimate, 2),
            "beat": actual >= estimate,
        }
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout minulé earnings pro {symbol}: {error}")
        return None


def get_price_metrics(symbol):
    """Vrátí {"period_returns", "year_high", "year_low"}, při chybě všechno None.

    period_returns: % změna ceny za {"week", "3m", "6m", "1y", "ytd"}. Web ji
    použije, když bot nemá vlastní cenu ze začátku období (kratší historie nebo
    výpadek). Finnhub ji počítá ze závěrečných cen a může být o den či dva pozadu.
    year_high: nejvyšší cena za 52 týdnů jako {"price", "date"}, year_low: nejnižší.
    """
    try:
        metric = _get("/stock/metric", {"symbol": symbol, "metric": "all"})["metric"]
        fields = {
            "week": "5DayPriceReturnDaily",
            "3m": "13WeekPriceReturnDaily",
            "6m": "26WeekPriceReturnDaily",
            "1y": "52WeekPriceReturnDaily",
            "ytd": "yearToDatePriceReturnDaily",
        }
        returns = {
            period: round(metric[field], 2)
            for period, field in fields.items()
            if metric.get(field) is not None
        }
        year_high = None
        if metric.get("52WeekHigh") and metric.get("52WeekHighDate"):
            year_high = {"price": metric["52WeekHigh"], "date": metric["52WeekHighDate"]}
        return {
            "period_returns": returns,
            "year_high": year_high,
            "year_low": metric.get("52WeekLow"),
        }
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout dlouhodobé údaje pro {symbol}: {error}")
        return {"period_returns": None, "year_high": None, "year_low": None}


def get_closed_days():
    """Dny, kdy má americká burza celý den zavřeno, jako množina "YYYY-MM-DD".

    Při chybě vrátí prázdnou množinu: radši přehled navíc než žádný.
    """
    try:
        holidays = _get("/stock/market-holiday", {"exchange": "US"})["data"]
        # Zkrácené dny mají vyplněné "tradingHour".
        return {day["atDate"] for day in holidays if not day.get("tradingHour")}
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout svátky: {error}")
        return set()


def get_general_market_news(hours):
    """Vrátí MACRO_NEWS_LIMIT nejnovějších makro novinek za posledních `hours` hodin."""
    cutoff_timestamp = time.time() - hours * 3600
    try:
        news = _get("/news", {"category": "general"})
        return _simplify(_filter_recent(news, cutoff_timestamp)[:MACRO_NEWS_LIMIT])
    except Exception as error:
        print(f"[finnhub] Nepodařilo se stáhnout makro novinky: {error}")
        return []
