import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import claude_summary
import config
import finnhub_client
import storage
import telegram_sender

WEB_URL = "https://lekesvojta-bot.github.io/market-summary-bot/"


NEW_YORK = ZoneInfo("America/New_York")
# Když se tak dlouho neobchodovalo, burza má zavřeno.
MARKET_IDLE_SECONDS = 20 * 60


def describe_prices(stocks, now):
    """Popíše, z kdy jsou ceny, např. "závěr burzy v pondělí 28. 12."."""
    times = [s["quote"]["time"] for s in stocks if s["quote"] and s["quote"].get("time")]
    if not times:
        return ""
    if now.timestamp() - max(times) < MARKET_IDLE_SECONDS:
        return "burza právě obchoduje"
    day = datetime.fromtimestamp(max(times), NEW_YORK)
    weekday = ("v pondělí", "v úterý", "ve středu", "ve čtvrtek", "v pátek", "v sobotu", "v neděli")
    return f"závěr burzy {weekday[day.weekday()]} {day.day}. {day.month}."


def collect_stock_data(history, news_hours):
    stocks = []
    for ticker in config.TICKERS:
        symbol = ticker["symbol"]
        # finnhub_symbol umožňuje stahovat data pod jiným symbolem, než se
        # zobrazuje (např. VUAA se sleduje přes americké SPY, viz config.py).
        finnhub_symbol = ticker.get("finnhub_symbol", symbol)
        print(f"Stahuji data pro {symbol} ({finnhub_symbol})...")
        quote = finnhub_client.get_quote(finnhub_symbol)
        news = finnhub_client.get_company_news(finnhub_symbol, news_hours)
        next_earnings = finnhub_client.get_next_earnings(finnhub_symbol)
        last_earnings = finnhub_client.get_last_earnings(finnhub_symbol)
        metrics = finnhub_client.get_price_metrics(finnhub_symbol)
        ath = storage.get_all_time_high(
            symbol, metrics["year_high"], quote, ticker.get("ath")
        )
        week_change = storage.get_week_change(
            history, symbol, quote["price"] if quote else None
        )
        stocks.append(
            {
                "symbol": symbol,
                "name": ticker.get("name"),
                "quote": quote,
                "news": news,
                "note": ticker.get("note"),
                # earnings_date (jen datum) čte prompt, next_earnings (i s časem) web.
                "earnings_date": next_earnings["date"] if next_earnings else None,
                "next_earnings": next_earnings,
                "last_earnings": last_earnings,
                "week_change_pct": week_change,
                "period_returns": metrics["period_returns"],
                "ath": ath,
                "year_range": storage.get_year_range(metrics, quote),
            }
        )
    return stocks


def collect_market():
    """Denní změna celého trhu: [{"name", "change_pct"}]."""
    market = []
    for item in config.MARKET:
        quote = finnhub_client.get_quote(item["symbol"])
        if quote:
            market.append({"name": item["name"], "change_pct": quote["change_pct"]})
    return market


def is_weekly_recap_time(now, closed_days):
    """Týdenní rekapitulaci má první přehled po zavření burzy v posledním
    obchodním dni týdne (obvykle v pátek, před svátkem dřív)."""
    new_york = now.astimezone(NEW_YORK)
    # Den, jehož obchodování už skončilo. Ranní přehled patří k předchozímu dni.
    session = new_york.date()
    if new_york.hour < 16:
        session -= timedelta(days=1)

    def is_trading(day):
        return day.weekday() < 5 and day.isoformat() not in closed_days

    rest_of_week = [session + timedelta(days=n) for n in range(1, 5 - session.weekday())]
    return is_trading(session) and not any(is_trading(day) for day in rest_of_week)


def main():
    now = datetime.now(timezone.utc)
    timestamp = now.isoformat()
    print(f"=== Spouštím tržní shrnutí: {timestamp} ===")

    closed_days = finnhub_client.get_closed_days()
    if now.astimezone(NEW_YORK).date().isoformat() in closed_days and "--force" not in sys.argv:
        print("Americká burza má dnes svátek, přehled se nedělá.")
        return

    history = storage.load_history()
    since_last = storage.hours_since_last_run(history, now) or config.NEWS_MAX_HOURS
    news_hours = min(max(since_last + 1, config.NEWS_MIN_HOURS), config.NEWS_MAX_HOURS)
    stocks = collect_stock_data(history, news_hours)
    prices_note = describe_prices(stocks, now)
    print(f"Novinky za {news_hours:.0f} hodin, ceny: {prices_note}")

    print("Stahuji makro novinky...")
    macro_news = finnhub_client.get_general_market_news(news_hours)
    market = collect_market()

    weekly_recap = is_weekly_recap_time(now, closed_days)
    print(f"Generuji shrnutí přes Claude API... (týdenní recap: {weekly_recap})")
    ai_output = claude_summary.generate_summary(
        stocks, macro_news, weekly_recap, prices_note, market
    )

    # Servery GitHubu běží v UTC, zpráva má ukazovat český čas.
    local_time = now.astimezone(claude_summary.PRAGUE).strftime("%d.%m.%Y %H:%M")
    header = (
        f"📊 <b>Přehled trhu — {local_time}</b>\n"
        f'📎 <a href="{WEB_URL}">Podrobnosti a grafy na webu</a>\n'
        + (f"🕒 Ceny: {prices_note}\n" if prices_note else "")
        + "<i>Zprávy o firmě vyznívají: 📈 pozitivně, 📉 negativně, ⏸️ neutrálně</i>\n\n"
    )
    message = header + ai_output["telegram_message"]
    if ai_output.get("weekly_recap"):
        message += "\n\n🗓 <b>Týdenní rekapitulace</b>\n" + ai_output["weekly_recap"]

    print("Posílám na Telegram...")
    telegram_sender.send_message(message)

    print("Ukládám data pro web...")
    storage.save_run(stocks, macro_news, ai_output, timestamp, prices_note, market)
    storage.append_history(stocks, timestamp)

    print("Hotovo.")


if __name__ == "__main__":
    main()
