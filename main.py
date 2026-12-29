from datetime import datetime, timezone

import claude_summary
import config
import finnhub_client
import storage
import telegram_sender

WEB_URL = "https://lekesvojta-bot.github.io/market-summary-bot/"


def collect_stock_data(history):
    stocks = []
    for ticker in config.TICKERS:
        symbol = ticker["symbol"]
        # finnhub_symbol umožňuje stahovat data pod jiným symbolem, než se
        # zobrazuje (např. VUAA se sleduje přes americké SPY, viz config.py).
        finnhub_symbol = ticker.get("finnhub_symbol", symbol)
        print(f"Stahuji data pro {symbol} ({finnhub_symbol})...")
        quote = finnhub_client.get_quote(finnhub_symbol)
        news = finnhub_client.get_company_news(finnhub_symbol, config.NEWS_LOOKBACK_HOURS)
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
    """Páteční večerní běh (po 15:00 UTC) přidává týdenní rekapitulaci.

    GitHub běh často spustí až po půlnoci, proto platí i sobota do 12:00 UTC.
    """
    friday_evening = now.weekday() == 4 and now.hour >= 15
    delayed_to_saturday = now.weekday() == 5 and now.hour < 12
    return friday_evening or delayed_to_saturday


def main():
    now = datetime.now(timezone.utc)
    timestamp = now.isoformat()
    print(f"=== Spouštím tržní shrnutí: {timestamp} ===")

    history = storage.load_history()
    stocks = collect_stock_data(history)

    print("Stahuji makro novinky...")
    macro_news = finnhub_client.get_general_market_news(config.NEWS_LOOKBACK_HOURS)

    weekly_recap = is_weekly_recap_time(now)
    print(f"Generuji shrnutí přes Claude API... (týdenní recap: {weekly_recap})")
    ai_output = claude_summary.generate_summary(stocks, macro_news, weekly_recap)

    # Servery GitHubu běží v UTC, zpráva má ukazovat český čas.
    local_time = now.astimezone(claude_summary.PRAGUE).strftime("%d.%m.%Y %H:%M")
    header = (
        f"📊 <b>Přehled trhu — {local_time}</b>\n"
        f'📎 <a href="{WEB_URL}">Podrobnosti a grafy na webu</a>\n'
        "<i>Zprávy o firmě vyznívají: 📈 pozitivně, 📉 negativně, ⏸️ neutrálně</i>\n\n"
    )
    message = header + ai_output["telegram_message"]
    if ai_output.get("weekly_recap"):
        message += "\n\n🗓 <b>Týdenní rekapitulace</b>\n" + ai_output["weekly_recap"]

    print("Posílám na Telegram...")
    telegram_sender.send_message(message)

    print("Ukládám data pro web...")
    storage.save_run(stocks, macro_news, ai_output, timestamp)
    storage.append_history(stocks, timestamp)

    print("Hotovo.")


if __name__ == "__main__":
    main()
