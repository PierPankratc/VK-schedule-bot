"""Сервис расписания: чтение локальной SQLite и форматирование текста.

Бот не обращается к ЭИОС: расписание семестра заранее скачивается
CLI-утилитой ``python -m src.tools.sync_schedule`` в локальную базу
(``data/bot.db``). Текстовые «экраны» рассчитаны на навигацию кнопками
(«На сегодня», «На завтра», «На эту неделю», «На следующую неделю»,
«Сменить профиль»).
"""

from __future__ import annotations

from datetime import date, datetime, time, timedelta
from enum import Enum
from typing import Any, Iterable
from zoneinfo import ZoneInfo

from src.api.schemas import (
    Lesson,
    Schedule,
    ScheduleGroupInfo,
    ScheduleInfo,
    ScheduleTeacherInfo,
)

DEFAULT_TIMEZONE = "Europe/Moscow"


MAX_MESSAGE_LEN = 4000

WEEKDAYS = (
    "Понедельник",
    "Вторник",
    "Среда",
    "Четверг",
    "Пятница",
    "Суббота",
    "Воскресенье",
)

MONTHS = (
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
)

# Расписание звонков КГУ: (номер пары, начало, окончание).
PAIR_SLOTS = (
    (1, time(8, 30), time(10, 0)),
    (2, time(10, 10), time(11, 40)),
    (3, time(11, 50), time(13, 20)),
    (4, time(14, 0), time(15, 30)),
    (5, time(15, 40), time(17, 10)),
    (6, time(17, 20), time(18, 50)),
    (7, time(19, 0), time(20, 30)),
)
PAIR_NUMBERS = {number for number, _, _ in PAIR_SLOTS}

# Перерыв короче часа не показываем.
MIN_BREAK_MINUTES = 60


class Role(str, Enum):
    """Роль владельца расписания."""

    STUDENT = "student"
    TEACHER = "teacher"


def week_monday(day: date) -> date:
    """Понедельник недели, содержащей указанную дату."""
    return day - timedelta(days=day.weekday())


def lessons_on(lessons: Iterable[Lesson], day: date) -> list[Lesson]:
    """Пары на конкретную дату, упорядоченные по времени и подгруппе."""
    selected = [lesson for lesson in lessons if lesson.lesson_date.date() == day]
    return sorted(
        selected,
        key=lambda lesson: (lesson.starts_at, lesson.subgroup, lesson.subject),
    )


def format_date(day: date) -> str:
    """Человекочитаемая дата, например «11 ноября 2026»."""
    return f"{day.day} {MONTHS[day.month - 1]} {day.year}"


def _lesson_block(number: int, lesson: Lesson, role: Role) -> str:
    kind = lesson.lesson_kind
    title = lesson.subject_title
    subgroup = f" (п/г {lesson.subgroup})" if lesson.subgroup else ""
    replacement = " 🔁 замена" if lesson.is_replacement else ""
    room = f"ауд. {lesson.room}" if lesson.room else "ауд. не указана"

    lines = [
        f"🕘 {number} пара · "
        f"{lesson.start_time}–{lesson.end_time}{replacement}"
    ]
    prefix = f"{kind} · " if kind else ""
    lines.append(f"📚 {prefix}{title}{subgroup}")
    lines.append(f"📍 {room}")

    if role is Role.STUDENT:
        teacher = (
            lesson.teacher_full or lesson.teacher_short or "преподаватель не указан"
        )
        lines.append(f"👨‍🏫 {teacher}")
    else:
        group = lesson.group_name or "группа не указана"
        lines.append(f"👥 гр. {group}")

    if lesson.link:
        lines.append(f"🔗 {lesson.link}")
    return "\n".join(lines)


def _pair_number(lesson: Lesson, fallback: int) -> int:
    """Номер пары по времени начала; резерв — номер из ЭИОС/порядок."""
    start = lesson.starts_at.time().replace(second=0, microsecond=0)
    for number, slot_start, slot_end in PAIR_SLOTS:
        if slot_start <= start <= slot_end:
            return number
    number = lesson.lesson_number
    if number is not None and number in PAIR_NUMBERS:
        return number
    return fallback


def _pair_groups(lessons: list[Lesson]) -> list[tuple[int, list[Lesson]]]:
    """Группирует занятия по номеру пары, сохраняя порядок по времени."""
    items = [
        (_pair_number(lesson, index), lesson)
        for index, lesson in enumerate(lessons, 1)
    ]
    items.sort(
        key=lambda item: (
            item[0],
            item[1].starts_at,
            item[1].subgroup,
            item[1].subject,
        )
    )

    groups: list[tuple[int, list[Lesson]]] = []
    for number, lesson in items:
        if groups and groups[-1][0] == number:
            groups[-1][1].append(lesson)
        else:
            groups.append((number, [lesson]))
    return groups


def _pair_word(number: int) -> str:
    if 11 <= number % 100 <= 14:
        return "пар"
    last = number % 10
    if last == 1:
        return "пара"
    if 2 <= last <= 4:
        return "пары"
    return "пар"


def _missing_pairs_text(numbers: list[int]) -> str:
    if len(numbers) == 1:
        return f"{numbers[0]} пара отсутствует"
    return (
        f"{numbers[0]}–{numbers[-1]} {_pair_word(numbers[-1])} отсутствуют"
    )


def _break_block(
    previous_end: datetime,
    current_start: datetime,
    missing: list[int],
) -> str:
    """Строка перерыва между парами."""
    if missing:
        text = f"⏸ Перерыв · {_missing_pairs_text(missing)}"
    else:
        text = "⏸ Перерыв"
    if current_start > previous_end:
        text += f" · {previous_end:%H:%M}–{current_start:%H:%M}"
    return text


def _format_lesson_blocks(lessons: list[Lesson], role: Role) -> str:
    """Блоки занятий с номерами пар и отметками перерывов."""
    groups = _pair_groups(lessons)
    parts: list[str] = []
    previous_number: int | None = None
    previous_end: datetime | None = None

    for number, group in groups:
        group_start = min(lesson.starts_at for lesson in group)
        if previous_number is not None and previous_end is not None:
            missing = list(range(previous_number + 1, number))
            gap_minutes = (
                group_start - previous_end
            ).total_seconds() / 60
            if gap_minutes >= MIN_BREAK_MINUTES:
                parts.append(
                    _break_block(previous_end, group_start, missing)
                )

        parts.extend(
            _lesson_block(number, lesson, role) for lesson in group
        )
        previous_number = number
        previous_end = max(lesson.ends_at for lesson in group)

    return "\n\n".join(parts)


def format_day(
    lessons: list[Lesson],
    day: date,
    role: Role,
    title: str | None = None,
) -> str:
    """Текст расписания на один день (экран под кнопку)."""
    header = f"📅 {WEEKDAYS[day.weekday()]}, {format_date(day)}"
    if title:
        header = f"{title}\n{header}"
    if not lessons:
        return f"{header}\n\n😴 Занятий нет"

    return f"{header}\n\n" + _format_lesson_blocks(lessons, role)


def format_week(schedule: Schedule, role: Role, title: str | None = None) -> str:
    """Текст расписания на всю неделю, сгруппированный по дням."""
    header = "🗓 Расписание на неделю"
    if title and title != "Расписание":
        header = f"{header}\n{title}"
    if not schedule.lessons:
        return f"{header}\n\n😴 Занятий нет"

    by_day: dict[date, list[Lesson]] = {}
    for lesson in schedule.lessons:
        by_day.setdefault(lesson.lesson_date.date(), []).append(lesson)

    sections: list[str] = [header]
    for day in sorted(by_day):
        day_lessons = lessons_on(by_day[day], day)
        sections.append(
            f"📅 {WEEKDAYS[day.weekday()]}, {format_date(day)}\n\n"
            + _format_lesson_blocks(day_lessons, role)
        )
    return "\n\n".join(sections)


def default_title(role: Role, schedule: Schedule) -> str:
    """Заголовок по блоку ``info`` (если профиль недоступен)."""
    info = schedule.info
    if info is not None:
        if role is Role.STUDENT and info.group and info.group.name:
            return f"👨‍🎓 Группа {info.group.name}"
        if role is Role.TEACHER and info.teacher and info.teacher.name:
            return f"👨‍🏫 {info.teacher.name}"
    return "Расписание"


def split_message(text: str, limit: int = MAX_MESSAGE_LEN) -> list[str]:
    """Делит длинный текст на части по границам строк (лимит сообщения ВК)."""
    if len(text) <= limit:
        return [text]

    chunks: list[str] = []
    current: list[str] = []
    length = 0
    for line in text.split("\n"):
        if current and length + len(line) + 1 > limit:
            chunks.append("\n".join(current))
            current = []
            length = 0
        current.append(line)
        length += len(line) + 1
    if current:
        chunks.append("\n".join(current))
    return chunks


class ScheduleService:
    """Расписание дня/недели из локальной SQLite (бот работает офлайн)."""

    def __init__(
        self,
        repository: Any,
        timezone: str = DEFAULT_TIMEZONE,
    ) -> None:
        self._repository = repository
        self._tz = ZoneInfo(timezone)

    def today(self) -> date:
        """Текущая дата в часовом поясе университета."""
        return datetime.now(self._tz).date()

    def tomorrow(self) -> date:
        return self.today() + timedelta(days=1)

    def next_week(self) -> date:
        """Дата на следующей неделе (через 7 дней от сегодня)."""
        return self.today() + timedelta(days=7)

    async def get_week(self, role: Role, target_id: int, day: date) -> Schedule:
        """Расписание на неделю, содержащую ``day`` (только из SQLite)."""
        monday = week_monday(day)
        sunday = monday + timedelta(days=6)
        lessons = await self._repository.get_lessons(
            role.value, target_id, monday, sunday
        )
        return await self._build_schedule(role, target_id, lessons)

    async def get_day(
        self,
        role: Role,
        target_id: int,
        day: date,
    ) -> list[Lesson]:
        """Пары на конкретный день."""
        schedule = await self.get_week(role, target_id, day)
        return lessons_on(schedule.lessons, day)

    async def day_text(
        self,
        role: Role,
        target_id: int,
        day: date,
        title: str | None = None,
    ) -> str:
        """Готовый текст расписания на день (экран под кнопку)."""
        schedule = await self.get_week(role, target_id, day)
        resolved_title = title or default_title(role, schedule)
        return format_day(
            lessons_on(schedule.lessons, day), day, role, resolved_title
        )

    async def week_text(
        self,
        role: Role,
        target_id: int,
        day: date,
        title: str | None = None,
    ) -> str:
        """Готовый текст расписания на неделю (экран под кнопку)."""
        schedule = await self.get_week(role, target_id, day)
        resolved_title = title or default_title(role, schedule)
        return format_week(schedule, role, resolved_title)

    # --- внутренняя реализация ---

    async def _build_schedule(
        self, role: Role, target_id: int, lessons: list[Lesson]
    ) -> Schedule:
        name = await self._repository.get_target_name(role.value, target_id)
        info: ScheduleInfo | None = None
        if name:
            if role is Role.STUDENT:
                info = ScheduleInfo(group=ScheduleGroupInfo(name=name))
            else:
                info = ScheduleInfo(teacher=ScheduleTeacherInfo(name=name))
        return Schedule(lessons=lessons, info=info)


