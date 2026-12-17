"""Игровая логика: украшения, серии, снежки, достижения, рейтинги."""

import datetime

import asyncpg

from config import Config, now_local
from database import pool


# ---------------------------------------------------------------- украшение

BALLS_PER_DECOR = 1  # за одно действие вешается 1 шар
BASE_GROWTH = 1       # базовое число шаров за украшение (без бонуса серии)


def next_decor_at(last: datetime.datetime) -> datetime.datetime:
    minutes = Config.DECOR_COOLDOWN_MINUTES
    delta = datetime.timedelta(minutes=minutes) if minutes > 0 else datetime.timedelta(hours=Config.DECOR_COOLDOWN_HOURS)
    return last + delta


def fmt_delta(seconds: int) -> str:
    """Относительное время: «3 ч 5 мин», «7 мин». Для коротких уведомлений."""
    m = seconds // 60
    h, m = divmod(m, 60)
    if h:
        return f"{h} ч {m} мин"
    return f"{m} мин"


def fmt_next_time(dt) -> str:
    """Абсолютное время МСК: «15:42 (МСК)» — для меню и кнопок (честно до секунды)."""
    tzname = "МСК" if Config.TZ.key == "Europe/Moscow" else Config.TZ.key
    return dt.astimezone(Config.TZ).strftime("%H:%M") + f" ({tzname})"


def _streak_update(u, now, day_active: bool):
    """Возвращает (new_streak, new_streak_last_day) по правилам календарной серии."""
    today = now.date()
    if not day_active:
        return u["streak"], u["streak_last_day"]
    if u["streak_last_day"] == today:
        return u["streak"], today
    if u["streak_last_day"] == today - datetime.timedelta(days=1):
        return u["streak"] + 1, today
    return 1, today


async def decorate(uid: int) -> dict:
    """Вешает шар на ёлку. Возвращает dict с результатом или ошибкой.
    Любое время суток засчитывается: шары + бонус серии (без дневного окна)."""
    now = now_local()
    async with pool().acquire() as conn:
        u = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1 FOR UPDATE", uid)
        if not u:
            return {"ok": False, "error": "no_user"}
        if u["blocked"]:
            return {"ok": False, "error": "blocked"}
        if u["last_decor"] and now < next_decor_at(u["last_decor"]):
            wait = int((next_decor_at(u["last_decor"]) - now).total_seconds())
            return {"ok": False, "error": "cooldown", "wait": wait}

        new_streak, new_last_day = _streak_update(u, now, True)
        bonus = Config.streak_bonus(new_streak)
        balls = BASE_GROWTH + bonus

        await conn.execute(
            """UPDATE users SET
                 ornaments = ornaments + $2,
                 last_decor = $3,
                 streak = $4,
                 best_streak = GREATEST(best_streak, $4),
                 streak_last_day = $5,
                 decor_total = decor_total + 1
               WHERE tg_id = $1""",
            uid, balls, now, new_streak, new_last_day,
        )
        await _record_milestone(conn, uid, 'ornaments', u['ornaments'] + balls)
        await _record_milestone(conn, uid, 'decorators', max(u['best_streak'], new_streak))
        return {
            "ok": True, "balls": balls, "bonus": bonus,
            "streak": new_streak, "best": max(u["best_streak"], new_streak),
            "ornaments": u["ornaments"] + balls,
            "total": u["decor_total"] + 1,
        }


# ---------------------------------------------------------------- снежки

async def refill_snowballs_if_new_day(conn: asyncpg.Connection, u) -> None:
    today = now_local().date()
    if u["snowballs_day"] != today:
        await conn.execute(
            "UPDATE users SET snowballs_left = $2, snowballs_day = $3 WHERE tg_id = $1",
            u["tg_id"], Config.SNOWBALLS_PER_DAY, today,
        )
        u = dict(u) | {"snowballs_left": Config.SNOWBALLS_PER_DAY}


async def snowball_left(uid: int) -> int:
    async with pool().acquire() as conn:
        u = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", uid)
        if not u:
            return 0
        await refill_snowballs_if_new_day(conn, u)
        if u["snowballs_day"] != now_local().date():
            return Config.SNOWBALLS_PER_DAY
        return u["snowballs_left"]


async def snowball_from_pool(uid: int) -> int:
    """С учётом ленивой ежедневной выдачи."""
    left = await snowball_left(uid)
    if left > 0:
        return left
    async with pool().acquire() as conn:
        u = await conn.fetchrow(
            "SELECT snowballs_left FROM users WHERE tg_id = $1", uid)
        return u["snowballs_left"] if u else 0


async def throw_snowball(from_id: int, to_id: int) -> dict:
    async with pool().acquire() as conn:
        a = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1 FOR UPDATE", from_id)
        b = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1 FOR UPDATE", to_id)
        if not a:
            return {"ok": False, "error": "no_user"}
        if not b:
            return {"ok": False, "error": "no_target"}
        if b["blocked"]:
            return {"ok": False, "error": "target_blocked"}
        today = now_local().date()
        sa = dict(a)
        if a["snowballs_day"] != today:
            sa["snowballs_left"] = Config.SNOWBALLS_PER_DAY
        if sa["snowballs_left"] <= 0:
            return {"ok": False, "error": "no_snowballs"}
        await conn.execute(
            """UPDATE users SET snowballs_left = $2 - 1, snowballs_day = $3,
                   snowballs_sent = snowballs_sent + 1
               WHERE tg_id = $1""",
            from_id, sa["snowballs_left"], today)
        await conn.execute(
            "UPDATE users SET snowballs_recv = snowballs_recv + 1 WHERE tg_id = $1",
            to_id)
        await _record_milestone(conn, from_id, 'snipers', a['snowballs_sent'] + 1)
        await _record_milestone(conn, to_id, 'snowmen', b['snowballs_recv'] + 1)
        return {"ok": True,
                "target_login": b["username"] or f"id{to_id}",
                "target_display": b["display_name"] or b["username"] or f"id{to_id}"}


# ---------------------------------------------------------------- подарки

async def gift_target_eligible(conn, to_id: int, from_id: int = None) -> bool:
    """Можно ли дарить: не сам, не заблокирован, ниже топ-5 по украшениям
    (ранг считается ровно как в рейтинге: ornaments DESC, milestones, reg, tg_id)."""
    if from_id is not None and to_id == from_id:
        return False
    t = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", to_id)
    if not t or t["blocked"]:
        return False
    # eligible: все, кроме тех, кто входит в топ-5 по украшениям.
    # Топ-5 — это 5 игроков с наибольшим числом шаров
    # (при равенстве — тот, кто раньше достиг, при равенстве — тот, кто раньше зарегистрировался).
    top5 = await conn.fetch(
        """SELECT u.tg_id FROM users u
           LEFT JOIN milestones m
               ON m.tg_id = u.tg_id AND m.kind = 'ornaments' AND m.value = u.ornaments
           WHERE u.blocked = FALSE
           ORDER BY u.ornaments DESC,
                    m.achieved_at ASC NULLS LAST,
                    u.registered_at ASC
           LIMIT 5""")
    top5_ids = {r["tg_id"] for r in top5}
    return to_id not in top5_ids


async def share_gift(from_id: int, to_id: int) -> dict:
    """Раз в сутки — шары с бонусом серии отправителя пользователю вне топ-5."""
    now = now_local()
    async with pool().acquire() as conn:
        a = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1 FOR UPDATE", from_id)
        if not a:
            return {"ok": False, "error": "no_user"}
        if a["blocked"]:
            return {"ok": False, "error": "blocked"}
        if a["last_gift_day"] == now.date():
            return {"ok": False, "error": "already_today"}
        if not await gift_target_eligible(conn, to_id, from_id):
            return {"ok": False, "error": "target_top5"}
        balls = BASE_GROWTH + Config.streak_bonus(a["streak"])
        # Отправителю: только метки «подарок отправлен сегодня» и счётчики.
        # Шары НЕ начисляются отправителю — они идут получателю.
        await conn.execute(
            """UPDATE users SET last_gift_day = $2,
                   gifts_sent = gifts_sent + 1,
                   gifts_total = gifts_total + $3
               WHERE tg_id = $1""",
            from_id, now.date(), balls)
        # Получателю: шары на ёлку + счётчик полученных.
        await conn.execute(
            """UPDATE users SET ornaments = ornaments + $2, decor_total = decor_total + 1,
                   gifts_received = gifts_received + $2
               WHERE tg_id = $1""",
            to_id, balls)
        await conn.execute(
            "INSERT INTO gift_shares (from_tg_id, to_tg_id, balls) VALUES ($1, $2, $3)",
            from_id, to_id, balls)
        b = await conn.fetchrow(
            "SELECT ornaments, display_name, username FROM users WHERE tg_id = $1", to_id)
        await _record_milestone(conn, to_id, 'ornaments', b["ornaments"])
        return {"ok": True, "balls": balls,
                "target_display": b["display_name"] or b["username"] or f"id{to_id}",
                "target_ornaments": b["ornaments"]}


# ---------------------------------------------------------------- достижения

# ---------------------------------------------------------------- звания ёлки
# Шкала «званий ёлки» по числу шаров: порог = сколько шаров нужно для звания,
# картинка — файл в статике (имена = коды ачивок).
TREE_TIERS = [
    # (code: (порог, название, картинка)); картинки лежат в static/
    ("b_first", (1, "🌱 «Три иголки»", "static/b_first.png")),
    ("b50", (50, "✨ «Ёлочка-красавица»", "static/b50.png")),
    ("b100", (100, "💫 «Почти как у бабушки»", "static/b100.png")),
    ("b150", (150, "⭐ «Звезда вечеринки»", "static/b150.png")),
    ("b250", (250, "🏙 «Гордость города»", "static/b250.png")),
    ("b400", (400, "📰 «Местные в шоке»", "static/b400.png")),
    ("b500", (500, "👑 «Царица леса»", "static/b500.png")),
    ("b600", (600, "🛰 «Видно из космоса»", "static/b600.png")),
    ("b750", (750, "☢️ «Хвойная угроза»", "static/b750.png")),
    ("b1000", (1000, "🌌 «Галактическая ёлка»", "static/b1000.png")),
]
TIER_ORDER = [c for c, _ in TREE_TIERS]
TIER_THRESHOLDS = {c: t[0] for c, t in TREE_TIERS}
TIER_TITLES = {c: t[1] for c, t in TREE_TIERS}
TIER_IMAGES = {c: t[2] for c, t in TREE_TIERS}

# стартовое звание — у тех, кто ещё не повесил ни одного шара
START_TIER = ("🌱 «Три иголки»", "static/b_first.png")


def current_tree_tier(ornaments: int) -> str:
    """Код текущего звания (высший достигнутый порог; пока нет шаров -> первое)."""
    cur = None
    for code in TIER_ORDER:
        if ornaments >= TIER_THRESHOLDS[code]:
            cur = code
    return cur or TIER_ORDER[0]


def tree_title(ornaments: int) -> str:
    return TIER_TITLES[current_tree_tier(ornaments)]


def next_tree_tier(ornaments: int):
    """(код следующего звания, его порог) или None, если звание уже высшее."""
    for code in TIER_ORDER:
        if ornaments < TIER_THRESHOLDS[code]:
            return code, TIER_THRESHOLDS[code]
    return None


def tree_progress_line(ornaments: int) -> str:
    """«Текущее звание — сколько шаров до следующего»."""
    if ornaments <= 0:
        return "Стартовая ёлочка — повесь первый шар, чтобы начать наряжать!"
    nxt = next_tree_tier(ornaments)
    if nxt is None:
        return f"{tree_title(ornaments)} — высшее звание достигнуто! 🏆"
    nxt_code, nxt_thr = nxt
    return (f"{tree_title(ornaments)} — до {TIER_TITLES[nxt_code]} "
            f"нужно шаров — {nxt_thr - ornaments}")


ACH_DEFS = {
    # code: (заголовок, предикат от row users)
    "take_part": ("🎄 «Я в деле!» — участник ивента", lambda u: True),
    "decor_10": ("✨ Первая гирлянда", lambda u: u["decor_total"] >= 10),
    "decor_50": ("✨ Новогодний блеск", lambda u: u["decor_total"] >= 50),
    "streak_3": ("🔥 Серия 3 дня", lambda u: u["best_streak"] >= 3),
    "streak_7": ("🔥 Серия 7 дней", lambda u: u["best_streak"] >= 7),
    "streak_14": ("🔥 Серия 14 дней", lambda u: u["best_streak"] >= 14),
    "streak_21": ("🔥 Серия 21 день", lambda u: u["best_streak"] >= 21),
    "streak_28": ("🏆 Серия 28 дней", lambda u: u["best_streak"] >= 28),
    "first_snow": ("❄️ Первый снежок", lambda u: u["snowballs_sent"] >= 1),
    "snow_25": ("❄️ Снежный шторм", lambda u: u["snowballs_sent"] >= 25),
    "recv_25": ("☃️ Снежная крепость", lambda u: u["snowballs_recv"] >= 25),
    "gift_1": ("🎁 «Щедрая рука» — первый подарок", lambda u: u["gifts_sent"] >= 1),
    "gift_5": ("🎁 «Щедрый садовник» — 5 подарков", lambda u: u["gifts_sent"] >= 5),
    # звания ёлки — пороги/названия/картинки описаны в TREE_TIERS выше
    **{c: (f"{t[1]} — {t[0]} шаров",
           (lambda n: (lambda u: u["ornaments"] >= n))(t[0]))
       for c, t in TREE_TIERS},
}
# коды ачивок с прозрачным порогом, для которых нельзя «нагнать» lp
DISCRETION = {"take_part": "registration"}


async def check_achievements(uid: int, on_award=None) -> list[str]:
    """Выдаёт достижения, возвращает список названий НОВых. on_award(uid, code, title) — опционально."""
    async with pool().acquire() as conn:
        u = await conn.fetchrow("SELECT * FROM users WHERE tg_id = $1", uid)
        if not u:
            return []
        have = {r["code"] for r in await conn.fetch(
            "SELECT code FROM achievements WHERE tg_id = $1", uid)}
        new = []
        for code, (title, pred) in ACH_DEFS.items():
            if code not in have and pred(u):
                await conn.execute(
                    "INSERT INTO achievements (tg_id, code) VALUES ($1, $2) ON CONFLICT DO NOTHING",
                    uid, code)
                if on_award:
                    await on_award(uid, code, title)
                new.append(title)
        return new


async def user_achievements(uid: int) -> list[str]:
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            "SELECT code FROM achievements WHERE tg_id = $1 ORDER BY created_at", uid)
        return [ACH_DEFS[r["code"]][0] for r in rows if r["code"] in ACH_DEFS]



async def _record_milestone(conn, uid: int, kind: str, value: int) -> None:
    """Записать, что пользователь достиг значения `value` в категории `kind`.
    Пишется только при новом максимуме — ON CONFLICT DO NOTHING."""
    if value <= 0:
        return
    await conn.execute(
        """INSERT INTO milestones (tg_id, kind, value, achieved_at)
           VALUES ($1, $2, $3, now())
           ON CONFLICT (tg_id, kind, value) DO NOTHING""",
        uid, kind, value)


async def backfill_milestones() -> None:
    """Однократный бэктрил: для текущих максимумов записать achieved_at = registered_at.
    Вызывается при старте бота; безопасен к повторному запуску (ON CONFLICT DO NOTHING)."""
    async with pool().acquire() as conn:
        rows = await conn.fetch(
            """SELECT tg_id, registered_at, ornaments, snowballs_sent,
                      snowballs_recv, best_streak
               FROM users WHERE blocked = FALSE""")
        for r in rows:
            for kind, val in [("ornaments", r["ornaments"]),
                              ("snipers", r["snowballs_sent"]),
                              ("snowmen", r["snowballs_recv"]),
                              ("decorators", r["best_streak"])]:
                if val > 0:
                    await conn.execute(
                        """INSERT INTO milestones (tg_id, kind, value, achieved_at)
                           VALUES ($1, $2, $3, $4)
                           ON CONFLICT (tg_id, kind, value) DO NOTHING""",
                        r["tg_id"], kind, val, r["registered_at"])


# ---------------------------------------------------------------- рейтинги

RATING_KINDS = {
    # При равенстве значений — выигрывает тот, кто раньше достиг этого значения
    # (milestones.achieved_at), а не тот, кто раньше зарегистрировался.
    "ornaments": ("SELECT u.tg_id, u.display_name, u.username, u.ornaments AS value "
                  "FROM users u "
                  "LEFT JOIN milestones m ON m.tg_id = u.tg_id AND m.kind = 'ornaments' AND m.value = u.ornaments "
                  "WHERE u.blocked = FALSE "
                  "ORDER BY u.ornaments DESC, m.achieved_at ASC NULLS LAST, u.registered_at ASC LIMIT $1"),
    "snipers": ("SELECT u.tg_id, u.display_name, u.username, u.snowballs_sent AS value "
                "FROM users u "
                "LEFT JOIN milestones m ON m.tg_id = u.tg_id AND m.kind = 'snipers' AND m.value = u.snowballs_sent "
                "WHERE u.blocked = FALSE "
                "ORDER BY u.snowballs_sent DESC, m.achieved_at ASC NULLS LAST, u.registered_at ASC LIMIT $1"),
    "snowmen": ("SELECT u.tg_id, u.display_name, u.username, u.snowballs_recv AS value "
                "FROM users u "
                "LEFT JOIN milestones m ON m.tg_id = u.tg_id AND m.kind = 'snowmen' AND m.value = u.snowballs_recv "
                "WHERE u.blocked = FALSE "
                "ORDER BY u.snowballs_recv DESC, m.achieved_at ASC NULLS LAST, u.registered_at ASC LIMIT $1"),
    "decorators": ("SELECT u.tg_id, u.display_name, u.username, u.best_streak AS value "
                   "FROM users u "
                   "LEFT JOIN milestones m ON m.tg_id = u.tg_id AND m.kind = 'decorators' AND m.value = u.best_streak "
                   "WHERE u.blocked = FALSE "
                   "ORDER BY u.best_streak DESC, m.achieved_at ASC NULLS LAST, u.registered_at ASC LIMIT $1"),
}


async def leaderboard(kind: str, limit: int = 5) -> list:
    async with pool().acquire() as conn:
        return await conn.fetch(RATING_KINDS[kind], limit)


async def rank_of(uid: int, kind: str) -> tuple[int, int, int]:
    """(место, всего участников, разница до лидера) — для анонимной обратной связи."""
    col = {"ornaments": "ornaments", "snipers": "snowballs_sent",
           "snowmen": "snowballs_recv", "decorators": "best_streak"}[kind]
    async with pool().acquire() as conn:
        total = await conn.fetchval(
            "SELECT COUNT(*) FROM users WHERE blocked = FALSE")
        me = await conn.fetchval(f"SELECT {col} FROM users WHERE tg_id = $1 AND blocked = FALSE", uid)
        if me is None:
            return 0, total or 0, 0
        me_ts = await conn.fetchval(
            "SELECT achieved_at FROM milestones WHERE tg_id = $1 AND kind = $2 AND value = $3",
            uid, kind, me)
        rank = await conn.fetchval(
            f"""SELECT COUNT(*) + 1 FROM users u
                LEFT JOIN milestones m ON m.tg_id = u.tg_id AND m.kind = $2 AND m.value = u.{col}
                WHERE u.blocked = FALSE AND (
                    u.{col} > $1
                    OR (u.{col} = $1 AND (
                        (m.achieved_at IS NOT NULL AND ($3::timestamptz IS NULL OR m.achieved_at < $3::timestamptz))
                        OR (m.achieved_at IS NULL AND $3::timestamptz IS NULL AND u.tg_id < $4)
                    ))
                )""",
            me, kind, me_ts, uid)
        lead = await conn.fetchval(
            f"SELECT {col} FROM users WHERE blocked = FALSE ORDER BY {col} DESC LIMIT 1")
        diff = (lead or 0) - me
        return rank, total or 0, max(diff, 0)
