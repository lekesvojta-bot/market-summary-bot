from datetime import datetime, timezone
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
            }
        )
    return stocks


def is_weekly_recap_time(now):
    """Přehled po pátečním zavření burzy (od 20:00 UTC) přidává týdenní rekapitulaci.

    Záložní běh z GitHubu může přijít až po půlnoci, proto platí i sobota do 12:00 UTC.
    """
    friday_evening = now.weekday() == 4 and now.hour >= 20
    delayed_to_saturday = now.weekday() == 5 and now.hour < 12
    return friday_evening or delayed_to_saturday


def main():
    now = datetime.now(timezone.utc)
    timestamp = now.isoformat()
    print(f"=== Spouštím tržní shrnutí: {timestamp} ===")

    history = storage.load_history()
    since_last = storage.hours_since_last_run(history, now) or config.NEWS_MAX_HOURS
    news_hours = min(max(since_last + 1, config.NEWS_MIN_HOURS), config.NEWS_MAX_HOURS)
    stocks = collect_stock_data(history, news_hours)
    prices_note = describe_prices(stocks, now)
    print(f"Novinky za {news_hours:.0f} hodin, ceny: {prices_note}")

    print("Stahuji makro novinky...")
    macro_news = finnhub_client.get_general_market_news(news_hours)

    weekly_recap = is_weekly_recap_time(now)
    print(f"Generuji shrnutí přes Claude API... (týdenní recap: {weekly_recap})")
    ai_output = claude_summary.generate_summary(stocks, macro_news, weekly_recap, prices_note)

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
    storage.save_run(stocks, macro_news, ai_output, timestamp, prices_note)
    storage.append_history(stocks, timestamp)

    print("Hotovo.")


if __name__ == "__main__":
    main()
