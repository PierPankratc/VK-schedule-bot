"""Продуктовая статистика и тексты отчётов админ-панели.

Сервис работает поверх локальной SQLite: агрегирует журнал ``usage_events``,
профили пользователей и состояние базы расписания. Все отчёты содержат только
обезличенные агрегаты.
"""

from __future__ import annotations

import logging
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from typing import Any, Callable
from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

DEFAULT_TIMEZONE = "Europe/Moscow"

PERIODS = ("today", "week", "month", "all")
PERIOD_TITLES = {
    "today": "сегодня",
    "week": "последние 7 дней",
    "month": "последние 30 дней",
    "all": "всё время",
}

FUNNEL_ACTIONS = ("role", "faculty", "level", "course", "registration_done")
FUNNEL_TITLES = {
    "role": "Выбрали роль",
    "faculty": "Выбрали институт",
    "level": "Выбрали ступень",
    "course": "Выбрали курс",
    "registration_done": "Завершили регистрацию",
}

ACTION_TITLES = {
    "today": "«На сегодня»",
    "tomorrow": "«На завтра»",
    "week": "«На эту неделю»",
    "next_week": "«На следующую неделю»",
    "menu": "Главное меню",
    "change": "Смена профиля",
    "back": "Кнопка «Назад»",
    "role": "Выбор роли",
    "faculty": "Выбор института",
    "level": "Выбор ступени",
    "course": "Выбор курса",
    "group": "Выбор группы",
    "teacher": "Выбор преподавателя",
    "page": "Пагинация",
    "text": "Текстовый ввод",
    "start": "Первый запуск",
    "teacher_query": "Поиск преподавателя",
    "registration_done": "Регистрация завершена",
    "profile_reset": "Сброс профиля",
}

WEEKDAY_SHORT = ("Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс")


class AnalyticsService:
    """Подсчёт метрик и формирование отчётов для администратора."""

    def __init__(
        self,
        analytics: Any,
        users: Any,
        schedules: Any,
        *,
        timezone: str = DEFAULT_TIMEZONE,
        admin_id: int = 0,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._analytics = analytics
        self._users = users
        self._schedules = schedules
        self._tz = ZoneInfo(timezone)
        self._admin_id = max(0, admin_id)
        self._clock = clock or (lambda: datetime.now(self._tz))

    async def record(self, vk_id: int, action: str) -> None:
        """Записывает событие, не ломая обработку сообщения при ошибке БД."""
        if not vk_id or (self._admin_id and vk_id == self._admin_id):
            return
        try:
            await self._analytics.record(vk_id, action)
        except Exception:  # noqa: BLE001 - статистика не должна ронять бота
            logger.warning(
                "Не удалось записать событие статистики vk_id=%s action=%s",
                vk_id,
                action,
                exc_info=True,
            )

    # --- отчёты ---

    async def overview_text(self, period: str) -> str:
        """Сводный отчёт по посещениям и активности за период."""
        if period not in PERIODS:
            period = "today"

        now = self._now()
        today = now.date()
        since = self._period_since(period, today)
        users = await self._users.summary(since)
        visits = await self._analytics.count_events(since)
        unique = await self._analytics.count_unique_users(since)
        actions = await self._analytics.count_by_action(since, limit=5)
        funnel = await self._analytics.count_unique_users_by_action(
            FUNNEL_ACTIONS, since
        )

        dau = await self._analytics.count_unique_users(self._day_start(today))
        wau = await self._analytics.count_unique_users(
            self._day_start(today - timedelta(days=6))
        )
        mau = await self._analytics.count_unique_users(
            self._day_start(today - timedelta(days=29))
        )

        last_event = await self._analytics.last_event_at()
        schedule = await self._schedules.stats()

        average = visits / unique if unique else 0.0
        lines = [
            f"🛠 Админ-панель · {PERIOD_TITLES[period]}",
            f"📅 {now:%d.%m.%Y %H:%M}",
            "",
            "👀 Посещения",
            f"• Обращений: {visits}",
            f"• Уникальных пользователей: {unique}",
            f"• Среднее на пользователя: {average:.1f}",
            f"• Новых регистраций: {users.new_users}",
            "",
            "📈 Активность",
            f"• Сегодня (DAU): {dau}",
            f"• 7 дней (WAU): {wau}",
            f"• 30 дней (MAU): {mau}",
            "",
            "🔁 Топ действий",
        ]
        if actions:
            lines.extend(
                f"• {self._action_title(item.action)} — {item.count}"
                for item in actions
            )
        else:
            lines.append("• Пока нет данных")

        lines.extend(["", "🧭 Воронка регистрации"])
        lines.extend(
            f"• {FUNNEL_TITLES[action]}: {funnel.get(action, 0)}"
            for action in FUNNEL_ACTIONS
        )

        lines.extend(
            [
                "",
                "👥 Пользователи",
                f"• Всего: {users.total} "
                f"(студентов {users.students}, преподавателей {users.teachers})",
            ]
        )

        if period in ("week", "month"):
            times = await self._analytics.event_times(since)
            days = 7 if period == "week" else 30
            start_day = today - timedelta(days=days - 1)
            counts = Counter(self._local_date(moment) for moment in times)
            lines.extend(["", "📅 По дням"])
            lines.extend(
                f"• {day:%d.%m} ({WEEKDAY_SHORT[day.weekday()]}): "
                f"{counts.get(day, 0)}"
                for day in (
                    start_day + timedelta(days=offset)
                    for offset in range(days)
                )
            )

        lines.extend(
            [
                "",
                "🗓 База расписания",
                f"• Пар: {schedule.lessons} · групп: {schedule.groups} · "
                f"преподавателей: {schedule.teachers}",
                f"• Целей: {schedule.targets} · семестров: {schedule.semesters}",
                "• Синхронизация расписания: "
                f"{self._format_dt(schedule.last_sync)}",
                f"• Последнее событие: {self._format_dt(last_event)}",
            ]
        )
        return "\n".join(lines)


    async def users_text(self) -> str:
        """Отчёт по зарегистрированным пользователям."""
        today = self._now().date()
        summary = await self._users.summary()
        new_today = await self._users.count_created_since(
            self._day_start(today)
        )
        new_week = await self._users.count_created_since(
            self._day_start(today - timedelta(days=6))
        )
        new_month = await self._users.count_created_since(
            self._day_start(today - timedelta(days=29))
        )

        lines = [
            "👥 Пользователи",
            f"• Всего: {summary.total}",
            f"• Студентов: {summary.students}",
            f"• Преподавателей: {summary.teachers}",
            "",
            "🆕 Новые регистрации",
            f"• Сегодня: {new_today}",
            f"• 7 дней: {new_week}",
            f"• 30 дней: {new_month}",
            "",
            "🏫 Топ институтов",
        ]
        if summary.top_faculties:
            lines.extend(
                f"• {name} — {count}"
                for name, count in summary.top_faculties
            )
        else:
            lines.append("• Пока нет данных")

        lines.extend(["", "🎓 Топ групп"])
        if summary.top_groups:
            lines.extend(
                f"• {name} — {count}" for name, count in summary.top_groups
            )
        else:
            lines.append("• Пока нет данных")
        return "\n".join(lines)

    async def schedule_text(self) -> str:
        """Состояние локальной базы расписания и синхронизации."""
        stats = await self._schedules.stats()
        lines = [
            "🗓 База расписания",
            f"• Пар: {stats.lessons}",
            f"• Групп: {stats.groups}",
            f"• Преподавателей: {stats.teachers}",
            f"• Целей: {stats.targets}",
            f"• Семестров: {stats.semesters}",
            "",
            "🔄 Синхронизация",
            f"• Расписание: {self._format_dt(stats.last_sync)}",
            f"• Справочники: {self._format_dt(stats.last_catalog_sync)}",
        ]

        if stats.last_sync is not None:
            last_sync = self._as_local(stats.last_sync)
            if self._now() - last_sync > timedelta(hours=24):
                lines.extend(
                    [
                        "",
                        "⚠️ Данные расписания старше 24 часов. "
                        "Проверьте синхронизацию.",
                    ]
                )
        else:
            lines.extend(
                ["", "⚠️ Данные расписания ещё не синхронизированы."]
            )
        return "\n".join(lines)

    # --- время и форматирование ---

    def _now(self) -> datetime:
        moment = self._clock()
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=self._tz)
        return moment.astimezone(self._tz)

    def _period_since(self, period: str, today: date) -> datetime | None:
        if period == "today":
            start = today
        elif period == "week":
            start = today - timedelta(days=6)
        elif period == "month":
            start = today - timedelta(days=29)
        else:
            return None
        return self._day_start(start)

    def _day_start(self, day: date) -> datetime:
        """Начало дня в часовом поясе университета (naive UTC)."""
        local = datetime.combine(day, time.min, tzinfo=self._tz)
        return local.astimezone(timezone.utc).replace(tzinfo=None)

    def _local_date(self, moment: datetime) -> date:
        return self._as_local(moment).date()

    def _as_local(self, moment: datetime) -> datetime:
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        return moment.astimezone(self._tz)

    def _format_dt(self, moment: datetime | None) -> str:
        if moment is None:
            return "нет данных"
        return self._as_local(moment).strftime("%d.%m.%Y %H:%M")

    @staticmethod
    def _action_title(action: str) -> str:
        return ACTION_TITLES.get(action, action)

