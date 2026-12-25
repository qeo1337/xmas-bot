"""Общие тексты/представления: меню, статистика, анонимная обратная связь, админ-выгрузки.
Одинаковые для TG-версии и версии для Яндекс Мессенджера.

ВАЖНО: TG-версия отправляет тексты с parse_mode=HTML — никаких «сырых» <...> в
текстах быть не должно, а всё от пользователей (имена) проходит через esc()."""

import html

from config import Config, now_local
from database import pool
from game import (next_decor_at, fmt_delta, snowball_left,
                  user_achievements, leaderboard, rank_of, ACH_DEFS,
                  TIER_IMAGES, current_tree_tier, tree_progress_line,
                  BASE_GROWTH)


def esc(value: str | None) -> str:
    """Экранирование HTML — для любых данных от пользователей (имена и пр.)."""
    return html.escape(str(value or ""), quote=False)


def name_of(u) -> str:
    return esc(u["display_name"] or u["username"] or "участник")


def event_phase(now=None) -> str:
    now = now or now_local()
    if now.date() > Config.EVENT_END:
        return "🏁 Ивент завершён"
    if now.date() < Config.EVENT_START:
        return f"⏳ Игра начнётся {Config.EVENT_START.strftime('%d.%m.%Y')}!"
    return ""


def _decor_line(u, now) -> str:
    if u["last_decor"]:
        nxt = next_decor_at(u["last_decor"])
        wait = int((nxt - now).total_seconds())
        tzname = {"Europe/Moscow": "МСК"}.get(Config.TZ.key, Config.TZ.key)
        return (f"✨ Следующий шар — {nxt.astimezone(Config.TZ).strftime('%H:%M')} ({tzname})"
                if wait > 0 else "✨ Можно вешать шар!")
    return "✨ Ёлка пока пустая — повесь первый шар!"


async def menu_text(u, commands: dict[str, str] | None = None) -> str:
    """commands: подсказки команд платформы, ключи decor/snow/rank/me.
    ВАЖНО: значения идут прямо в текст TG (HTML) — без угловых скобок!"""
    now = now_local()
    sb = await snowball_left(u["tg_id"])
    head = event_phase(now)
    c = commands or {}
    gift_balls_today = BASE_GROWTH + Config.streak_bonus(u["streak"])
    async with pool().acquire() as conn:
        gifts_received_total = await conn.fetchval(
            "SELECT COALESCE(SUM(balls), 0) FROM gift_shares WHERE to_tg_id = $1",
            u["tg_id"])
    cmd_lines = []
    if "decor" in c:
        cmd_lines.append(f"✨ Повесить шар: {c['decor']}")
    if "snow" in c:
        cmd_lines.append(f"❄️ Кинуть снежок: {c['snow']}")
    if "rank" in c:
        cmd_lines.append(f"🏆 Твоё место в рейтинге: {c['rank']}")
    if "me" in c:
        cmd_lines.append(f"👤 Моя статистика: {c['me']}")
    return (
        (head + "\n" if head else "") +
        f"🎄 {name_of(u)}, на твоей ёлке — {u['ornaments']} шаров\n"
        f"{tree_progress_line(u['ornaments'])}\n"
        f"{_decor_line(u, now)}\n"
        f"❄️ Снежков сегодня: {sb} | Отправлено всего: {u['snowballs_sent']}\n"
        f"☃️ Получено снежков: {u['snowballs_recv']}\n"
        f"🎁 Шаров в подарок сегодня: {gift_balls_today} | Отправлено всего: {u['gifts_total']}\n"
        f"🔥 Серия: {u['streak']} дн. | 🏆 Лучшая: {u['best_streak']} дн."
        + ("\n\n" + "\n".join(cmd_lines) if cmd_lines else ""))


async def stats_text(u) -> str:
    ach = await user_achievements(u["tg_id"])
    async with pool().acquire() as conn:
        gifts_received_total = await conn.fetchval(
            "SELECT COALESCE(SUM(balls), 0) FROM gift_shares WHERE to_tg_id = $1",
            u["tg_id"])
    head = (
        f"👤 {name_of(u)}\n\n"
        f"🎄 {tree_progress_line(u['ornaments'])}\n"
        f"✨ Украшений всего: {u['decor_total']}\n"
        f"🔥 Текущая серия: {u['streak']} дн.\n"
        f"🏆 Лучшая серия: {u['best_streak']} дн.\n"
        f"❄️ Отправлено снежков: {u['snowballs_sent']}\n"
        f"☃️ Получено снежков: {u['snowballs_recv']}\n"
        f"🎁 Отправлено шаров в подарок: {u['gifts_total']}\n"
        f"🎁 Получено шаров в подарок: {gifts_received_total}\n\n"
        f"🏅 Достижения ({len(ach)}/{len(ACH_DEFS)}):\n")
    tail = "\n".join(
        f"✅ {esc(t)}" if t in ach else "❌ ***"
        for t in [d[0] for d in ACH_DEFS.values()])
    return head + tail


# ------------------------------------------------- анонимная обратная связь
# Рейтинг для пользователей закрыт: видно только своё место, число участников
# и отставание от лидера. Полные списки — только админам.

RATING_TITLES = [
    ("🎄 Самая нарядная ёлка", "У кого больше всего шаров на ёлке", "ornaments", "шаров"),
    ("🎯 Главный снайпер", "Кто бросил больше всего снежков", "snipers", "снежков"),
    ("🌟 Декоратор", "Лучшая серия дней подряд с украшениями", "decorators", "дн."),
    ("☃️ Снеговик", "Кто получил больше всего снежков", "snowmen", "снежков"),
]


async def my_ranking_text(uid: int) -> str:
    text = "🏆 Твои номинации\n"
    for title, desc, kind, unit in RATING_TITLES:
        rank, total, lead = await rank_of(uid, kind)
        if not total:
            text += f"\n{title}\n{desc}: пока нет участников\n"
            continue
        if rank == 0:
            text += f"\n{title}\n{desc}: ты не участвуешь\n"
            continue
        if rank == 1:
            line = f"{desc}: {rank} место из {total} — ты лидер 🥇"
        else:
            line = f"{desc}: {rank} место из {total}"
            if lead > 0:
                line += f" (до лидера осталось {lead} {unit})"
        text += f"\n{title}\n{line}\n"
    text += "\nПолный рейтинг скрыт до финала ивента 🎁"
    return text


# ------------------------------------------------- админ-выгрузки (полная прозрачность)

async def admin_rating_text(limit: int = 10) -> str:
    text = f"📊 Админ-рейтинг (топ-{limit}, полные данные)\n"
    for title, kind, fmt in [
        ("🎄 Ёлки (шары)", "ornaments", None),
        ("🎯 Снайпер", "snipers", "{} ❄️"),
        ("🌟 Декоратор (серия)", "decorators", "серия {}"),
        ("☃️ Снеговик", "snowmen", "{} ❄️"),
    ]:
        text += f"\n{title}\n"
        rows = await leaderboard(kind, limit)
        if not rows:
            text += "— пусто —\n"
        for i, r in enumerate(rows, 1):
            if kind == "ornaments":
                # с breakdown: сколько из шаров подарено
                async with pool().acquire() as conn:
                    gifted = await conn.fetchval(
                        "SELECT COALESCE(SUM(balls), 0) FROM gift_shares WHERE to_tg_id = $1",
                        r["tg_id"])
                text += (f"{i}. {esc(r['display_name'] or '—')} (@{esc(r['username'] or '—')}): "
                         f"{r['value']} шаров ({gifted} подарено)\n")
            else:
                text += (f"{i}. {esc(r['display_name'] or '—')} (@{esc(r['username'] or '—')}): "
                         f"{fmt.format(r['value'])}\n")
    return text


async def admin_participants_text() -> str:
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT tg_id, username, display_name, ornaments, best_streak,
                      snowballs_sent, snowballs_recv, blocked, registered_at
               FROM users ORDER BY registered_at""")
        wl = await conn.fetchval("SELECT COUNT(*) FROM whitelist")
    if not rows:
        return f"Whitelist: {wl}. Пока никто не зарегистрировался"
    lines = [f"Whitelist: {wl} | Зарегистрировано: {len(rows)}\n"]
    for r in rows:
        mark = "⛔" if r["blocked"] else "✅"
        lines.append(
            f"{mark} {esc(r['display_name'] or '—')} (@{esc(r['username'] or '—')}, id{r['tg_id']}) — "
            f"{r['ornaments']} шаров, серия {r['best_streak']}, "
            f"❄️{r['snowballs_sent']}/{r['snowballs_recv']}, "
            f"рег. {r['registered_at'].strftime('%d.%m')}")
    return "\n".join(lines)



async def admin_gifts_text() -> str:
    """Кто получал шары в подарок, сколько и от кого; и кто не получал."""
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT u.tg_id, u.display_name, u.username, "
            "COALESCE(SUM(g.balls), 0) AS total "
            "FROM users u "
            "LEFT JOIN gift_shares g ON g.to_tg_id = u.tg_id "
            "WHERE u.blocked = FALSE "
            "GROUP BY u.tg_id, u.display_name, u.username "
            "ORDER BY total DESC, u.display_name ASC")
        received_ids = {r["tg_id"] for r in rows if r["total"] > 0}
        all_users = await conn.fetch(
            "SELECT tg_id, display_name, username "
            "FROM users WHERE blocked = FALSE "
            "ORDER BY display_name")
        not_received = [u for u in all_users if u["tg_id"] not in received_ids]
        shares = await conn.fetch(
            "SELECT f.display_name AS from_name, f.username AS from_user, "
            "t.display_name AS to_name, t.username AS to_user, "
            "g.balls, g.ts "
            "FROM gift_shares g "
            "JOIN users f ON f.tg_id = g.from_tg_id "
            "JOIN users t ON t.tg_id = g.to_tg_id "
            "ORDER BY g.ts DESC "
            "LIMIT 30")

    lines = []
    lines.append("\U0001F381 Подарки: кто получал, кто нет\n")
    lines.append(f"Получали: {len(received_ids)} | Не получали: {len(not_received)}\n")
    lines.append("\u2705 Получили шары:")
    any_received = False
    for r in rows:
        if r["total"] > 0:
            any_received = True
            name = r["display_name"] or "\u2014"
            uname = f" @{r['username']}" if r["username"] else ""
            lines.append(f"  \u2022 {name}{uname} \u2014 {r['total']}")
    if not any_received:
        lines.append("  (пока никто не получал)")
    lines.append("\n\u274C Не получали:")
    if not_received:
        for u in not_received:
            name = u["display_name"] or "\u2014"
            uname = f" @{u['username']}" if u["username"] else ""
            lines.append(f"  \u2022 {name}{uname}")
    else:
        lines.append("  (все получили)")
    if shares:
        lines.append("\n\U0001F4CB Последние подарки (кто \u2192 кому):")
        for s in shares:
            fn = s["from_name"] or "\u2014"
            tn = s["to_name"] or "\u2014"
            ts = s["ts"].strftime("%d.%m %H:%M") if s["ts"] else ""
            lines.append(f"  {ts}  {fn} \u2192 {tn} (+{s['balls']})")
    return "\n".join(lines)

async def admin_sink_text() -> str:
    """Расширенная сводка: участники, шары, снежки, подарки, среднее,
    самый ранний и самый поздний шар/снежок."""
    async with pool().acquire() as conn:
        reg = await conn.fetchval("SELECT COUNT(*) FROM users WHERE blocked = FALSE")
        decor_total = await conn.fetchval("SELECT COALESCE(SUM(ornaments), 0) FROM users")
        snow_total = await conn.fetchval("SELECT COALESCE(SUM(snowballs_sent), 0) FROM users")
        gift_total = await conn.fetchval("SELECT COALESCE(SUM(gifts_total), 0) FROM users")
        decor_actions = await conn.fetchval("SELECT COALESCE(SUM(decor_total), 0) FROM users")
        # самый ранний шар
        first_decor = await conn.fetchrow(
            "SELECT e.ts, u.display_name, u.username "
            "FROM event_log e "
            "JOIN users u ON u.tg_id = e.tg_id "
            "WHERE e.action = 'decor' "
            "ORDER BY e.ts ASC LIMIT 1")
        # самый поздний шар
        last_decor = await conn.fetchrow(
            "SELECT e.ts, u.display_name, u.username "
            "FROM event_log e "
            "JOIN users u ON u.tg_id = e.tg_id "
            "WHERE e.action = 'decor' "
            "ORDER BY e.ts DESC LIMIT 1")
        # самый ранний снежок
        first_snow = await conn.fetchrow(
            "SELECT e.ts, u.display_name, u.username "
            "FROM event_log e "
            "JOIN users u ON u.tg_id = e.tg_id "
            "WHERE e.action = 'snowball_sent' "
            "ORDER BY e.ts ASC LIMIT 1")
        # самый поздний снежок
        last_snow = await conn.fetchrow(
            "SELECT e.ts, u.display_name, u.username "
            "FROM event_log e "
            "JOIN users u ON u.tg_id = e.tg_id "
            "WHERE e.action = 'snowball_sent' "
            "ORDER BY e.ts DESC LIMIT 1")

    def _fmt(ts_row):
        if not ts_row:
            return "не найдено"
        name = ts_row["display_name"] or ts_row["username"] or "—"
        return f"{name} — {ts_row['ts'].strftime('%d.%m %H:%M')} МСК"

    avg = f"{decor_actions / reg:.1f}" if reg else "—"

    lines = [
        "\U0001F6E0 Админ-сводка (расширенная)\n",
        f"Участники ивента: {reg}",
        f"\U0001F381 Всего шаров (сумма с серией): {decor_total}",
        f"\u2744\uFE0F Всего снежков: {snow_total}",
        f"\U0001F381 Всего подарков (сумма шаров): {gift_total}",
        f"\U0001F527 Среднее нажатий 'Повесить шар' на участника: {avg}",
        f"\u2705 Самый ранний шар: {_fmt(first_decor)}",
        f"\u2705 Самый поздний шар: {_fmt(last_decor)}",
        f"\u2744\uFE0F Самый ранний снежок: {_fmt(first_snow)}",
        f"\u2744\uFE0F Самый поздний снежок: {_fmt(last_snow)}",
    ]
    return "\n".join(lines)

async def admin_stats_text() -> str:
    async with pool().acquire() as conn:
        wl = await conn.fetchval("SELECT COUNT(*) FROM whitelist")
        reg = await conn.fetchval("SELECT COUNT(*) FROM users WHERE blocked = FALSE")
        active_today = await conn.fetchval(
            "SELECT COUNT(*) FROM users WHERE streak_last_day = CURRENT_DATE")
        decor_total = await conn.fetchval("SELECT COALESCE(SUM(ornaments),0) FROM users")
        snow_total = await conn.fetchval("SELECT COALESCE(SUM(snowballs_sent),0) FROM users")
        last_actions = await conn.fetch(
            "SELECT ts, username, action, details FROM event_log ORDER BY ts DESC LIMIT 15")
    text = (
        f"🛠 Сводка ивента\n"
        f"В whitelist: {wl} | Зарегистрировано: {reg} | Активны сегодня: {active_today}\n"
        f"Всего украшений: {decor_total} | Всего снежков: {snow_total}\n\n"
        f"Последние события (лог):\n")
    for r in last_actions:
        text += (f"· {r['ts'].strftime('%d.%m %H:%M')} {esc(r['username'] or '—')}: "
                 f"{esc(r['action'])} {esc(r['details'] or '')}\n")
    return text
