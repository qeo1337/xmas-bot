-- Схема БД новогоднего ивента. Применяется автоматически при старте контейнера db.
-- tg_id — числовой идентификатор пользователя платформы (Telegram ID или id из update Мессенджера).

CREATE TABLE IF NOT EXISTS whitelist (
    username      TEXT PRIMARY KEY,    -- telegram username без @
    display_name  TEXT                 -- ФИО (опционально, формат строки: логин|Имя Фамилия)
);
ALTER TABLE whitelist ADD COLUMN IF NOT EXISTS display_name TEXT;  -- миграция существующих БД

CREATE TABLE IF NOT EXISTS users (
    tg_id            BIGINT PRIMARY KEY,
    username         TEXT,             -- username TG / staff login Мессенджера
    display_name     TEXT,
    registered_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    ornaments        INTEGER NOT NULL DEFAULT 0,   -- шаров на ёлке (бывш. height)
    last_decor       TIMESTAMPTZ,
    streak           INTEGER NOT NULL DEFAULT 0,
    best_streak      INTEGER NOT NULL DEFAULT 0,
    streak_last_day  DATE,
    decor_total      INTEGER NOT NULL DEFAULT 0,
    snowballs_left   INTEGER NOT NULL DEFAULT 0,
    snowballs_day    DATE,
    snowballs_sent   INTEGER NOT NULL DEFAULT 0,
    snowballs_recv   INTEGER NOT NULL DEFAULT 0,
    blocked          BOOLEAN NOT NULL DEFAULT FALSE,
    last_seen        TIMESTAMPTZ,
    reminder_mode    INTEGER NOT NULL DEFAULT 0,  -- 0=off, 1/2/3 = раз в день
    reminder_hours   TEXT                         -- JSON: [12, 18] или ""
);
ALTER TABLE users ADD COLUMN IF NOT EXISTS last_seen TIMESTAMPTZ;
ALTER TABLE users ADD COLUMN IF NOT EXISTS reminder_mode INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN IF NOT EXISTS reminder_hours TEXT DEFAULT '';

CREATE TABLE IF NOT EXISTS achievements (
    tg_id       BIGINT NOT NULL REFERENCES users(tg_id) ON DELETE CASCADE,
    code        TEXT NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tg_id, code)
);

-- Полный лог всех действий: для организаторов всё прозрачно (кто, что, когда)
CREATE TABLE IF NOT EXISTS event_log (
    id         BIGSERIAL PRIMARY KEY,
    ts         TIMESTAMPTZ NOT NULL DEFAULT now(),
    tg_id      BIGINT,
    username   TEXT,
    action     TEXT NOT NULL,
    details    TEXT
);

CREATE INDEX IF NOT EXISTS idx_users_ornaments ON users (ornaments DESC);
CREATE INDEX IF NOT EXISTS idx_users_sent ON users (snowballs_sent DESC);
CREATE INDEX IF NOT EXISTS idx_users_recv ON users (snowballs_recv DESC);
CREATE INDEX IF NOT EXISTS idx_users_streak ON users (best_streak DESC);
CREATE INDEX IF NOT EXISTS idx_event_log_ts ON event_log (ts);

-- Моменты достижения рекордов: для честной сортировки при равенстве значений
-- (кто первым достиг N — тот выше, не кто раньше зарегистрировался)
CREATE TABLE IF NOT EXISTS milestones (
    tg_id       BIGINT NOT NULL REFERENCES users(tg_id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,          -- ornaments / snipers / snowmen / decorators
    value       INTEGER NOT NULL,       -- достигнутое значение
    achieved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (tg_id, kind, value)
);
CREATE INDEX IF NOT EXISTS idx_milestones_kind_value ON milestones (kind, value DESC, achieved_at ASC);

-- Подарки шарами: раз в сутки можно повесить шары другому (не топ-5 по украшениям).
-- balls = 1 + бонус серии отправителя (как у своего шаринга).
CREATE TABLE IF NOT EXISTS gift_shares (
    id         BIGSERIAL PRIMARY KEY,
    from_tg_id BIGINT NOT NULL REFERENCES users(tg_id) ON DELETE CASCADE,
    to_tg_id   BIGINT NOT NULL REFERENCES users(tg_id) ON DELETE CASCADE,
    balls      INTEGER NOT NULL,
    ts         TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_gift_shares_from ON gift_shares (from_tg_id, ts DESC);
ALTER TABLE users ADD COLUMN IF NOT EXISTS last_gift_day DATE;
ALTER TABLE users ADD COLUMN IF NOT EXISTS gifts_sent INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN IF NOT EXISTS gifts_total INTEGER NOT NULL DEFAULT 0;
ALTER TABLE users ADD COLUMN IF NOT EXISTS gifts_received INTEGER NOT NULL DEFAULT 0;
