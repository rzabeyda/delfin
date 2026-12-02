"""Билеты Таллин -> Хургада / Шарм-эль-Шейх через Aviasales Data API (Travelpayouts, бесплатный токен в .env: TRAVELPAYOUTS_TOKEN)."""
import asyncio
import json
import logging
import os
import urllib.parse
import urllib.request
from datetime import date

from database import get_conn

log = logging.getLogger(__name__)
API = "https://api.travelpayouts.com/aviasales/v3/prices_for_dates"
SITE = "https://www.aviasales.com"
DESTS = {"HRG": "Хургада", "SSH": "Шарм-эль-Шейх"}
MONTHS = ["", "январь", "февраль", "март", "апрель", "май", "июнь", "июль", "август", "сентябрь", "октябрь", "ноябрь", "декабрь"]
AIRLINES = {"XQ": "SunExpress", "TK": "Turkish", "PC": "Pegasus", "LO": "LOT", "FR": "Ryanair", "W6": "Wizz Air", "SU": "Аэрофлот",
            "AY": "Finnair", "BT": "airBaltic", "LH": "Lufthansa", "OS": "Austrian", "KL": "KLM", "SK": "SAS", "MS": "EgyptAir",
            "QS": "Smartwings", "EW": "Eurowings", "VY": "Vueling", "TB": "TUI fly", "OR": "TUI fly", "SM": "Air Cairo", "ZF": "Azur Air"}


def has_token() -> bool:
    return bool(os.getenv("TRAVELPAYOUTS_TOKEN"))


def months_ahead(n: int = 4) -> list:
    d = date.today()
    out = []
    y, m = d.year, d.month
    for _ in range(n):
        out.append(f"{y}-{m:02d}")
        m += 1
        if m > 12:
            y, m = y + 1, 1
    return out


def month_label(ym: str) -> str:
    y, m = ym.split("-")
    return f"{MONTHS[int(m)]} {y}"


def _fetch_sync(dest: str, month: str, limit: int = 40) -> list:
    token = os.getenv("TRAVELPAYOUTS_TOKEN", "")
    params = {"origin": "TLL", "destination": dest, "departure_at": month, "one_way": "false", "currency": "eur",
              "sorting": "price", "limit": limit, "unique": "false", "token": token}
    req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params), headers={"X-Access-Token": token})
    data = json.loads(urllib.request.urlopen(req, timeout=30).read().decode("utf-8"))
    if not data.get("success"):
        return []
    seen, out = set(), []
    for x in data.get("data", []):
        k = (x.get("departure_at", "")[:10], x.get("return_at", "")[:10])
        if k in seen or not x.get("price"):
            continue
        seen.add(k)
        out.append(x)
    return sorted(out, key=lambda x: x["price"])


async def fetch(dest: str, month: str) -> list:
    try:
        return await asyncio.to_thread(_fetch_sync, dest, month)
    except Exception as e:
        log.warning(f"flights fetch {dest} {month}: {e}")
        return []


def _dm(iso: str) -> str:
    return f"{iso[8:10]}.{iso[5:7]}" if len(iso) >= 10 else "?"


def fmt_offer(x: dict) -> str:
    air = AIRLINES.get(x.get("airline", ""), x.get("airline", ""))
    tr = x.get("transfers")
    stop = "прямой" if tr == 0 else (f"{tr} пересадка" if tr == 1 else f"{tr} пересадки") if tr is not None else ""
    link = SITE + x["link"] if x.get("link", "").startswith("/") else ""
    line = f"<b>{_dm(x.get('departure_at', ''))} → {_dm(x.get('return_at', ''))}</b> · <b>{x['price']:.0f} €</b> · {air}" + (f" · {stop}" if stop else "")
    return f'{line} <a href="{link}">🔗</a>' if link else line


def fmt_list(dest: str, month: str, offers: list, watching: bool) -> str:
    head = f"✈️ <b>Таллин → {DESTS[dest]}</b>, {month_label(month)}\n<i>туда-обратно, цена за 1 человека</i>\n\n"
    if not offers:
        return head + "Билетов на эти даты пока не нашлось."
    body = "\n".join(fmt_offer(x) for x in offers[:8])
    foot = "\n\n🔔 Слежу: напишу, когда цена упадёт." if watching else ""
    return head + body + foot + "\n\n<i>Цены Aviasales могут быть из кэша, перед покупкой проверь по ссылке.</i>"


# ── слежение за ценой ─────────────────────────────────────
def init_table():
    with get_conn() as conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS flight_watch (
            chat_id INTEGER, dest TEXT, month TEXT, last_price REAL,
            PRIMARY KEY (chat_id, dest, month))""")
        conn.commit()


def is_watching(chat_id: int, dest: str, month: str) -> bool:
    init_table()
    with get_conn() as conn:
        return conn.execute("SELECT 1 FROM flight_watch WHERE chat_id=? AND dest=? AND month=?", (chat_id, dest, month)).fetchone() is not None


def set_watch(chat_id: int, dest: str, month: str, price: float):
    init_table()
    with get_conn() as conn:
        conn.execute("INSERT OR REPLACE INTO flight_watch (chat_id, dest, month, last_price) VALUES (?,?,?,?)", (chat_id, dest, month, price))
        conn.commit()


def unset_watch(chat_id: int, dest: str, month: str):
    init_table()
    with get_conn() as conn:
        conn.execute("DELETE FROM flight_watch WHERE chat_id=? AND dest=? AND month=?", (chat_id, dest, month))
        conn.commit()


async def check_watches(bot):
    """Раз в несколько часов: если самая дешёвая цена упала минимум на 10 € - пишем подписчику."""
    init_table()
    with get_conn() as conn:
        rows = conn.execute("SELECT chat_id, dest, month, last_price FROM flight_watch").fetchall()
    cur = months_ahead(6)
    cache = {}
    for chat_id, dest, month, last in rows:
        if month < cur[0]:
            unset_watch(chat_id, dest, month)
            continue
        if (dest, month) not in cache:
            cache[(dest, month)] = await fetch(dest, month)
        offers = cache[(dest, month)]
        if not offers:
            continue
        best = offers[0]
        if last is None or best["price"] <= last - 10:
            if last is not None:
                try:
                    await bot.send_message(chat_id, f"📉 <b>Билеты подешевели</b> (было {last:.0f} €)\n\n" + fmt_list(dest, month, offers, True),
                                           parse_mode="HTML", disable_web_page_preview=True)
                except Exception as e:
                    log.warning(f"flights notify {chat_id}: {e}")
            set_watch(chat_id, dest, month, best["price"])
        elif best["price"] > last:
            set_watch(chat_id, dest, month, best["price"])   # цена выросла - новая точка отсчёта
