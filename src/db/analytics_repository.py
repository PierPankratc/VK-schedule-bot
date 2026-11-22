"""Репозиторий событий использования бота.

Журнал ``usage_events`` хранит только технические события (действие кнопки
или тип текстового запроса). Персональные данные в статистику не попадают.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Sequence

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from src.db.models import UsageEvent

MAX_ACTION_LENGTH = 32


@dataclass(frozen=True)
class ActionCount:
    """Количество событий по действию."""

    action: str
    count: int


def _with_period(stmt, since: datetime | None, until: datetime | None):
    conditions = []
    if since is not None:
        conditions.append(UsageEvent.created_at >= since)
    if until is not None:
        conditions.append(UsageEvent.created_at < until)
    if conditions:
        return stmt.where(*conditions)
    return stmt


class AnalyticsRepository:
    """Запись и агрегация событий использования."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory

    async def record(
        self,
        vk_id: int,
        action: str,
        created_at: datetime | None = None,
    ) -> None:
        """Сохраняет одно событие (время по умолчанию — текущее UTC)."""
        event = UsageEvent(
            vk_id=int(vk_id),
            action=str(action)[:MAX_ACTION_LENGTH],
        )
        if created_at is not None:
            event.created_at = created_at
        async with self._session_factory() as session:
            session.add(event)
            await session.commit()

    async def count_events(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> int:
        stmt = _with_period(
            select(func.count()).select_from(UsageEvent), since, until
        )
        async with self._session_factory() as session:
            return int(await session.scalar(stmt) or 0)

    async def count_unique_users(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> int:
        stmt = _with_period(
            select(func.count(func.distinct(UsageEvent.vk_id))).select_from(
                UsageEvent
            ),
            since,
            until,
        )
        async with self._session_factory() as session:
            return int(await session.scalar(stmt) or 0)

    async def count_by_action(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
        limit: int = 5,
    ) -> list[ActionCount]:
        stmt = _with_period(
            select(UsageEvent.action, func.count().label("count")).select_from(
                UsageEvent
            ),
            since,
            until,
        )
        stmt = (
            stmt.group_by(UsageEvent.action)
            .order_by(func.count().desc(), UsageEvent.action)
            .limit(max(1, limit))
        )
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return [
            ActionCount(action=str(action), count=int(count))
            for action, count in rows
        ]

    async def count_unique_users_by_action(
        self,
        actions: Sequence[str],
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> dict[str, int]:
        if not actions:
            return {}
        stmt = _with_period(
            select(
                UsageEvent.action,
                func.count(func.distinct(UsageEvent.vk_id)),
            )
            .select_from(UsageEvent)
            .where(UsageEvent.action.in_(list(actions))),
            since,
            until,
        )
        stmt = stmt.group_by(UsageEvent.action)
        async with self._session_factory() as session:
            rows = (await session.execute(stmt)).all()
        return {str(action): int(count) for action, count in rows}

    async def event_times(
        self,
        since: datetime | None = None,
        until: datetime | None = None,
    ) -> list[datetime]:
        stmt = _with_period(
            select(UsageEvent.created_at).select_from(UsageEvent),
            since,
            until,
        ).order_by(UsageEvent.created_at)
        async with self._session_factory() as session:
            return list((await session.scalars(stmt)).all())

    async def last_event_at(self) -> datetime | None:
        async with self._session_factory() as session:
            return await session.scalar(select(func.max(UsageEvent.created_at)))
