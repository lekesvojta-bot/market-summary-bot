import json
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from anthropic import Anthropic, APIError

from config import ANTHROPIC_API_KEY, CLAUDE_MODEL

client = Anthropic(api_key=ANTHROPIC_API_KEY)

PRAGUE = ZoneInfo("Europe/Prague")

# Kolikrát nejvýš se Claude zeptat, když vrátí poškozené texty (viz _find_problems).
MAX_ATTEMPTS = 3
# Kratší text je jen výplň typu "placeholder" nebo "x".
MIN_TEXT_LENGTH = 40
MIN_POINT_LENGTH = 15  # body pro a proti jsou krátké věty


def _fmt_news_time(unix_timestamp, time_format="%H:%M"):
    if not unix_timestamp:
        return ""
    prague = datetime.fromtimestamp(unix_timestamp, tz=timezone.utc).astimezone(PRAGUE)
    return prague.strftime(time_format)


def _format_news(news_items, with_meta=False):
    """with_meta=True přidá čas a URL - potřebné pro makro feed, kde má
    Claude čas i odkaz zkopírovat do výstupu. Bez něj (novinky k akciím) se
    přidá číslo, kterým Claude označí použité zdroje, a datum s časem, aby
    poznal starší zprávy od čerstvých."""
    if not news_items:
        return "  (žádné novinky za sledované období)"
    lines = []
    for number, item in enumerate(news_items, start=1):
        if with_meta:
            time_part = _fmt_news_time(item.get("datetime"))
            lines.append(
                f"  - [{time_part}] {item['headline']} — {item['summary'][:200]}"
                f" (zdroj: {item['source']}, url: {item['url']})"
            )
        else:
            published = _fmt_news_time(item.get("datetime"), "%d.%m.%Y %H:%M")
            prefix = f"({published}) " if published else ""
            lines.append(f"  [{number}] {prefix}{item['headline']} — {item['summary'][:200]}")
    return "\n".join(lines)


def _build_stock_section(stock):
    quote = stock["quote"]
    if quote:
        price_line = (
            f"Cena: {quote['price']} USD, změna oproti předchozímu obchodnímu dni: {quote['change_pct']:+.2f} %, "
            f"denní rozpětí: {quote['day_low']}–{quote['day_high']} USD (otevřeno na {quote['day_open']} USD)"
        )
    else:
        price_line = "Cena: nedostupná"

    extra_lines = []
    if stock.get("week_change_pct") is not None:
        extra_lines.append(f"Změna za ~7 dní: {stock['week_change_pct']:+.2f} %")
    if stock.get("earnings_date"):
        extra_lines.append(
            f"POZOR: kvartální výsledky (earnings) už {stock['earnings_date']}"
        )
    last = stock.get("last_earnings")
    if last:
        verdict = "nad odhadem" if last["beat"] else "pod odhadem"
        period = ""
        if last.get("quarter") and last.get("year"):
            period = f" ({last['quarter']}. fiskální čtvrtletí {last['year']})"
        extra_lines.append(
            f"Poslední výsledky{period}: EPS {last['actual']} vs odhad "
            f"{last['estimate']} ({verdict})"
        )
    if stock.get("note"):
        extra_lines.append(f"Poznámka: {stock['note']}")

    extra_block = "\n".join(extra_lines)
    if extra_block:
        extra_block += "\n"
    return f"### {stock['symbol']}\n{price_line}\n{extra_block}Novinky:\n{_format_news(stock['news'])}"


def build_prompt(stocks, macro_news, weekly_recap, prices_note="", market=()):
    """`stocks` je seznam slovníků - viz main.py. `weekly_recap`: True na konci obchodního týdne."""
    stocks_block = "\n\n".join(_build_stock_section(stock) for stock in stocks)
    macro_block = _format_news(macro_news, with_meta=True)
    tickers = ", ".join(stock["symbol"] for stock in stocks)
    market_line = ", ".join(
        f"{item['name']} {item['change_pct']:+.2f} %" for item in market
    )
    current_time = datetime.now(PRAGUE).strftime("%d.%m.%Y %H:%M")

    if weekly_recap:
        recap_instruction = (
            'Je konec obchodního týdne - do klíče "weekly_recap" napiš týdenní rekapitulaci (8-12 vět): '
            "co tento týden hýbalo trhem, kterým sledovaným akciím se dařilo/nedařilo a proč, "
            "s využitím týdenních změn v datech. Piš srozumitelně pro neprofesionála."
        )
    else:
        recap_instruction = 'Do klíče "weekly_recap" dej null.'

    return f"""Jsi finanční analytik píšící pro laika, který chce rozumět dění na trhu. Na základě dat níže vytvoř výstup PŘESNĚ ve formátu JSON popsaném na konci.

AKTUÁLNÍ ČAS: {current_time} (všechny časy jsou pražské)
CENY: {prices_note or "aktuální"} (pokud nejsou z dnešního dne, nepiš o nich jako o dnešním vývoji a uveď, ze kterého dne jsou)
TRH JAKO CELEK, denní změna: {market_line or "není k dispozici"}. Rozlišuj, jestli se akcie hýbe s celým trhem, nebo sama.
U novinek k akciím je v hranaté závorce číslo novinky a v kulaté datum a čas vydání. Čísla novinek piš jen do "sources", nikdy do textů. Starší zprávy nepodávej jako čerstvé, a pokud si zprávy odporují, dej přednost novější.

DATA PRO JEDNOTLIVÉ AKCIE:
{stocks_block}

OBECNÉ MAKRO NOVINKY:
{macro_block}

POŽADOVANÝ VÝSTUP - vrať POUZE validní JSON objekt (žádný text před ním ani za ním, žádné ```značky) s těmito klíči:

1. "telegram_message" (string): Zpráva pro Telegram v češtině, formát:
   - Začni rovnou odstavcem první akcie. Nadpis ani datum na začátek nepiš, doplní je program.
   - Pro každou akcii odstavec: symbol tučně, cena, % změna a denní rozpětí, emoji podle toho, jak pro firmu vyznívají aktuální zprávy (📈 pozitivně / 📉 negativně / ⏸️ neutrálně; ne podle pohybu ceny, stejně jako "outlook" níže) a 2-4 věty proč (na základě novinek, jinak pohybu ceny). Pokud známe změnu za ~7 dní, zmiň ji. Pokud se blíží earnings, upozorni na ně (⚠️ + datum + že kolem výsledků bývá zvýšená volatilita).
   - Pokud je u akcie "Poznámka", stručně ji zmiň, nezabíhej do detailu.
   - Odstavec "🌍 <b>Makro</b>": dopad obecných zpráv na trh, 3-5 vět.
   - Odstavec "💡 <b>Tip na zajímavé akcie</b>": stejné tipy jako v klíči "tips" níže, u každého jedna věta. Jasně uveď, že jde jen o nápad k vlastnímu prozkoumání, NE investiční doporučení.
   - Odstavec "📖 <b>Pojem dne</b>": vyber JEDEN odborný pojem, který jsi v této zprávě skutečně použil, a vysvětli ho jednou-dvěma větami pro úplného laika.
   - Celkově 400-600 slov. Telegram HTML parse mode: pouze tagy <b></b> a <i></i>, žádný Markdown, žádné #.

2. "stocks" (pole objektů): pro každý ze symbolů {tickers} právě jeden objekt:
   {{"symbol": "...", "analysis": "...", "outlook": "gain|loss|neutral", "sources": [čísla novinek], "pros": ["..."], "cons": ["..."]}}
   - "analysis": podrobná analýza pro web, 8-12 vět prostého textu bez HTML. Piš ve stylu: co konkrétně se stalo, proč na tom trhu záleží, jak to zapadá do širšího příběhu firmy, jaká jsou rizika a na co si dát pozor v příštích dnech/týdnech. Zohledni i poslední výsledky (beat/miss) a blížící se earnings, pokud jsou v datech.
   - "outlook": jak pro firmu vyznívají aktuální zprávy - "gain" (pozitivně), "loss" (negativně), nebo "neutral" (nepřevažuje nic nebo si odporují). Hodnoť obsah zpráv, ne dnešní pohyb ceny. Není to předpověď ceny a ani v textech ji tak nepodávej.
   - "sources": čísla 2-5 novinek u této akcie, ze kterých analýza nejvíc vychází, od nejdůležitější. Vynech novinky, které se firmy netýkají. Když žádná nesedí, dej prázdné pole.
   - "pros" a "cons": 2-3 nejdůležitější věci, které akcii teď pomáhají ("pros"), a 2-3, které jí škodí nebo jsou riziko ("cons"). Každá je jedna celá věta do 15 slov s konkrétním faktem z dat výše, ne obecná fráze. Když nic takového není, dej méně bodů.

3. "macro" (pole 2-4 objektů): nejdůležitější makro témata dne jako zpravodajský feed, každé:
   {{"time": "HH:MM", "title": "novinový titulek česky", "body": "3-5 vět česky", "url": "...", "source": "..."}}
   - "time", "url" a "source" ZKOPÍRUJ z odpovídající zdrojové novinky výše (čas je v hranaté závorce). Pokud téma vychází z více novinek, použij tu nejdůležitější. Pokud URL není, dej null.
   - Seřaď od nejnovějšího. Témata se nesmí obsahově překrývat.

4. "tips" (pole 3-4 objektů): tipy na zajímavé akcie MIMO sledovaný seznam:
   {{"ticker": "...", "name": "celé jméno firmy", "tag": "kategorie 2-3 slova", "reason": "2-3 věty proč stojí za pozornost"}}
   - Vycházej z trendů v datech výše. Alespoň jeden tip dej mimo technologický sektor (diverzifikace).
   - "tag" je krátký štítek, např. "AI síťování", "výrobní kapacita", "mimo tech sektor".

5. "glossary" (objekt): stejný pojem dne jako v telegram_message, formát {{"term": "...", "explanation": "..."}}.

6. "weekly_recap" (string nebo null): {recap_instruction}

UVOZOVKY: uvnitř textů NIKDY nepoužívej znak " (ani zpětné lomítko před ním), předčasně by ukončil text. Názvy a citace piš výhradně do českých uvozovek „ a “.

JAZYK: piš běžnou češtinou, které rozumí laik. Anglická slova ze zdrojových zpráv překládej (např. „export curbs“ = omezení vývozu, „sentiment“ = nálada na trhu, „bullish“ = sázka na růst). Anglicky nech jen názvy firem, produktů a zkratky. Zavedený odborný pojem bez českého ekvivalentu (např. capex, ETF) při prvním použití krátce vysvětli v závorce.

Každý text dokonči celou větou. Neopakuj tyto pokyny ve výstupu.
"""


def _output_schema(symbols):
    """JSON schéma pro structured outputs - API pak garantuje validní JSON
    přesně v této struktuře, takže parsování nemůže selhat na rozbitém výstupu.

    Akcie jsou pole se společným popisem položky. Klíč pro každou akcii zvlášť by
    popis zopakoval sedmkrát a API tak velké schéma odmítne ("compiled grammar
    is too large"). Na slovník je převede _stocks_by_symbol.
    """
    stock_schema = {
        "type": "object",
        "properties": {
            "symbol": {"type": "string", "enum": list(symbols)},
            "analysis": {"type": "string"},
            "outlook": {"type": "string", "enum": ["gain", "loss", "neutral"]},
            "sources": {"type": "array", "items": {"type": "integer"}},
            "pros": {"type": "array", "items": {"type": "string"}},
            "cons": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["symbol", "analysis", "outlook", "sources", "pros", "cons"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "telegram_message": {"type": "string"},
            "stocks": {"type": "array", "items": stock_schema},
            "macro": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "time": {"type": ["string", "null"]},
                        "title": {"type": "string"},
                        "body": {"type": "string"},
                        "url": {"type": ["string", "null"]},
                        "source": {"type": ["string", "null"]},
                    },
                    "required": ["time", "title", "body", "url", "source"],
                    "additionalProperties": False,
                },
            },
            "tips": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "ticker": {"type": "string"},
                        "name": {"type": "string"},
                        "tag": {"type": "string"},
                        "reason": {"type": "string"},
                    },
                    "required": ["ticker", "name", "tag", "reason"],
                    "additionalProperties": False,
                },
            },
            "glossary": {
                "type": "object",
                "properties": {
                    "term": {"type": "string"},
                    "explanation": {"type": "string"},
                },
                "required": ["term", "explanation"],
                "additionalProperties": False,
            },
            "weekly_recap": {"type": ["string", "null"]},
        },
        "required": [
            "telegram_message", "stocks", "macro", "tips", "glossary", "weekly_recap"
        ],
        "additionalProperties": False,
    }


def _is_damaged(text, min_length=MIN_TEXT_LENGTH):
    """Pozná výplň, prázdný text a text useknutý uprostřed věty.

    Když Claude uvnitř textu napíše obyčejnou uvozovku, JSON tím text ukončí.
    Odpověď je pak formálně v pořádku a API žádnou chybu nehlásí.
    """
    if not text or len(text.strip()) < min_length:
        return True
    plain = re.sub(r"<[^>]+>", "", text)
    # Mezera na konci = text skončil těsně před slovem v uvozovkách.
    return plain.endswith(" ") or plain.rstrip()[-1] not in '.!?…)“”"'


def _strip_heading(text):
    """Odstraní nadpis "Přehled trhu", kdyby ho Claude přesto přidal (už ho dává main.py)."""
    return re.sub(r"^\s*[^\n]*Přehled trh[^\n]*\n+", "", text)


def _is_telegram_damaged(text, symbols):
    # "Pojem dne" je poslední odstavec - když chybí, zpráva není celá.
    return (
        _is_damaged(text)
        or "Pojem dne" not in text
        or any(symbol not in text for symbol in symbols)
    )


def _good_points(points):
    return [point for point in points or [] if not _is_damaged(point, MIN_POINT_LENGTH)]


def _find_problems(output, symbols, weekly_recap):
    """Vrátí seznam poškozených částí odpovědi (prázdný = vše v pořádku)."""
    problems = []
    if _is_telegram_damaged(output["telegram_message"], symbols):
        problems.append("telegram_message")
    problems += [s for s in symbols if _is_damaged(output["stocks"][s]["analysis"])]
    for symbol in symbols:
        points = output["stocks"][symbol].get("pros", []) + output["stocks"][symbol].get("cons", [])
        if len(_good_points(points)) < len(points):
            problems.append(f"{symbol} pro a proti")
    if not output["macro"] or any(_is_damaged(item["body"]) for item in output["macro"]):
        problems.append("macro")
    if not output["tips"] or any(_is_damaged(tip["reason"]) for tip in output["tips"]):
        problems.append("tips")
    if _is_damaged(output["glossary"]["explanation"]):
        problems.append("glossary")
    if weekly_recap and _is_damaged(output["weekly_recap"]):
        problems.append("weekly_recap")
    return problems


def _prices_message(stocks):
    """Náhradní zpráva pro Telegram, když se shrnutí nepodaří vygenerovat."""
    lines = ["⚠️ Dnešní shrnutí se nepodařilo vygenerovat, posílám aspoň ceny."]
    for stock in stocks:
        quote = stock["quote"]
        price = f"{quote['price']} USD ({quote['change_pct']:+.2f} %)" if quote else "cena nedostupná"
        lines.append(f"<b>{stock['symbol']}</b>: {price}")
    return "\n".join(lines)


def _drop_damaged(output, problems, stocks):
    """Odstraní poškozené texty. Web u prázdné analýzy napíše, že není k dispozici."""
    if "telegram_message" in problems:
        output["telegram_message"] = _prices_message(stocks)
    for symbol, stock in output["stocks"].items():
        if symbol in problems:
            # Bez "outlook" web štítek o vyznění zpráv nezobrazí.
            stock["analysis"] = ""
            stock["outlook"] = None
            stock["sources"] = None
        stock["pros"] = _good_points(stock.get("pros"))
        stock["cons"] = _good_points(stock.get("cons"))
    output["macro"] = [item for item in output["macro"] if not _is_damaged(item["body"])]
    output["tips"] = [tip for tip in output["tips"] if not _is_damaged(tip["reason"])]
    if "glossary" in problems:
        output["glossary"] = None
    if "weekly_recap" in problems:
        output["weekly_recap"] = None
    return output


def _stocks_by_symbol(items, symbols):
    """Převede pole akcií z odpovědi na slovník podle symbolu.

    Vynechaná akcie dostane prázdnou analýzu, takže ji _find_problems označí za
    poškozenou a Claude se zeptá znovu.
    """
    stocks = {
        symbol: {"analysis": "", "outlook": None, "sources": None, "pros": [], "cons": []}
        for symbol in symbols
    }
    for item in items:
        stocks[item["symbol"]] = {key: value for key, value in item.items() if key != "symbol"}
    return stocks


def _ask_claude(prompt, symbols):
    """Jeden dotaz na Claude. Vrátí slovník, nebo None, když odpověď není celá."""
    message = client.messages.create(
        model=CLAUDE_MODEL,
        max_tokens=16384,
        thinking={"type": "disabled"},
        # Structured outputs: API vynutí, že odpověď je validní JSON dle schématu.
        output_config={"format": {"type": "json_schema", "schema": _output_schema(symbols)}},
        messages=[{"role": "user", "content": prompt}],
    )
    usage = message.usage
    print(f"[claude] Tokeny: {usage.input_tokens} vstup, {usage.output_tokens} výstup")
    # Jen "end_turn" znamená dokončenou odpověď (ne limit tokenů nebo odmítnutí).
    if message.stop_reason != "end_turn":
        print(f"[claude] Nedokončená odpověď: {message.stop_reason}")
        return None
    for block in message.content:
        if block.type == "text":
            try:
                output = json.loads(block.text)
                output["stocks"] = _stocks_by_symbol(output["stocks"], symbols)
                output["telegram_message"] = _strip_heading(output["telegram_message"])
                return output
            except json.JSONDecodeError as error:
                print(f"[claude] Odpověď není platný JSON: {error}")
    return None


def generate_summary(stocks, macro_news, weekly_recap=False, prices_note="", market=()):
    """Vrátí slovník s klíči telegram_message, stocks, macro, tips, glossary, weekly_recap.

    Poškozenou odpověď zkusí vygenerovat znovu. Když se to nepovede ani na
    MAX_ATTEMPTS pokusů, vezme nejlepší z nich a poškozené texty vynechá.
    """
    prompt = build_prompt(stocks, macro_news, weekly_recap, prices_note, market)
    symbols = [stock["symbol"] for stock in stocks]
    best = None  # (poškozené části, odpověď)
    for attempt in range(1, MAX_ATTEMPTS + 1):
        try:
            output = _ask_claude(prompt, symbols)
        except APIError as error:
            # Máme-li už použitelnou odpověď, výpadek API ji nesmí zahodit.
            if best is None:
                raise
            print(f"[claude] Pokus {attempt}/{MAX_ATTEMPTS} selhal: {error}")
            break
        if output is None:
            continue
        problems = _find_problems(output, symbols, weekly_recap)
        if not problems:
            return output
        print(f"[claude] Pokus {attempt}/{MAX_ATTEMPTS}, poškozené texty: {', '.join(problems)}")
        if best is None or len(problems) < len(best[0]):
            best = (problems, output)
    if best is None:
        raise ValueError("Claude nevrátil žádnou dokončenou odpověď.")
    problems, output = best
    return _drop_damaged(output, problems, stocks)
