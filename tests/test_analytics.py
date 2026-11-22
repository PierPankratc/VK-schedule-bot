"""Тесты журнала событий и отчётов админ-панели."""

from datetime import datetime
from zoneinfo import ZoneInfo

import pytest_asyncio

from src.db.analytics_repository import AnalyticsRepository
from src.db.repository import UserProfile, UserRepository
from src.db.schedule_repository import ScheduleRepository
from src.db.sqlite_db import SqliteDatabase
from src.services.analytics_service import AnalyticsService


@pytest_asyncio.fixture
async def database(tmp_path):
    db = SqliteDatabase(tmp_path / "analytics.db")
    await db.create_schema()
    try:
        yield db
    finally:
        await db.dispose()


async def test_repository_aggregates_events(database) -> None:
    repo = AnalyticsRepository(database.session_factory)
    morning = datetime(2026, 11, 22, 9, 0)
    earlier = datetime(2026, 11, 20, 10, 0)

    await repo.record(1, "today", earlier)
    await repo.record(1, "week", morning)
    await repo.record(2, "today", morning)
    await repo.record(2, "role", morning)

    assert await repo.count_events() == 4
    assert await repo.count_unique_users() == 2
    assert await repo.count_events(since=datetime(2026, 11, 22)) == 3
    assert await repo.count_unique_users(since=datetime(2026, 11, 22)) == 2

    actions = await repo.count_by_action()
    assert {item.action: item.count for item in actions} == {
        "today": 2,
        "role": 1,
        "week": 1,
    }

    funnel = await repo.count_unique_users_by_action(
        ("role", "faculty"), since=datetime(2026, 11, 22)
    )
    assert funnel == {"role": 1}
    assert await repo.last_event_at() == morning


async def test_service_overview_and_reports(database) -> None:
    analytics = AnalyticsRepository(database.session_factory)
    users = UserRepository(database.session_factory)
    schedules = ScheduleRepository(database.session_factory)

    await users.save(
        UserProfile(
            vk_id=1,
            role="student",
            faculty_name="ИВИТШ",
            group_name="26-ПМбо-1",
        )
    )
    await users.save(
        UserProfile(
            vk_id=2,
            role="teacher",
            teacher_id=14,
            teacher_name="Адеева Татьяна Николаевна",
        )
    )

    service = AnalyticsService(
        analytics,
        users,
        schedules,
        admin_id=99,
        clock=lambda: datetime(
            2026, 11, 22, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")
        ),
    )

    # 10:00 и 11:00 по Москве — это 07:00 и 08:00 UTC.
    await analytics.record(1, "role", datetime(2026, 11, 22, 7, 0))
    await analytics.record(1, "faculty", datetime(2026, 11, 22, 7, 5))
    await analytics.record(2, "today", datetime(2026, 11, 22, 8, 0))

    overview = await service.overview_text("today")

    assert "Админ-панель · сегодня" in overview
    assert "Обращений: 3" in overview
    assert "Уникальных пользователей: 2" in overview
    assert "«На сегодня» — 1" in overview
    assert "Выбрали роль: 1" in overview
    assert "Завершили регистрацию: 0" in overview
    assert "Всего: 2 (студентов 1, преподавателей 1)" in overview

    week = await service.overview_text("week")
    assert "По дням" in week
    assert "22.11 (Вс)" in week

    users_text = await service.users_text()
    assert "Всего: 2" in users_text
    assert "Студентов: 1" in users_text
    assert "Преподавателей: 1" in users_text
    assert "26-ПМбо-1 — 1" in users_text
    assert "ИВИТШ — 1" in users_text

    schedule_text = await service.schedule_text()
    assert "Пар: 0" in schedule_text
    assert "ещё не синхронизированы" in schedule_text


async def test_service_skips_admin_events(database) -> None:
    analytics = AnalyticsRepository(database.session_factory)
    users = UserRepository(database.session_factory)
    schedules = ScheduleRepository(database.session_factory)
    service = AnalyticsService(
        analytics,
        users,
        schedules,
        admin_id=99,
        clock=lambda: datetime(
            2026, 11, 22, 12, 0, tzinfo=ZoneInfo("Europe/Moscow")
        ),
    )

    await service.record(99, "today")
    await service.record(1, "today")

    assert await analytics.count_events() == 1
    assert await analytics.count_unique_users() == 1
