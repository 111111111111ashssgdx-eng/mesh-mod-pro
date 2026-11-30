import asyncio
import datetime as dt
import os
from typing import Any

import flet as ft
import httpx

# Gemini REST API: the endpoint is public and does not contain user-specific data.
GEMINI_MODELS = ("gemini-2.5-flash", "gemini-2.0-flash")
GEMINI_URL = (
    "https://generativelanguage.googleapis.com/v1beta/"
    "models/{model}:generateContent"
)

# IMPORTANT:
# The original snippet did not include actual MЭШ API endpoints. It contained
# only "https://mos.ru" followed by IDs, which is not a valid API URL.
# Set these environment variables to the real endpoints used by your MЭШ
# integration. Each URL may contain the placeholders shown below.
BASE = "https://school." + "mos.ru/api/family/web/v1"

MESH_PROFILE_URL = BASE + "/profile"
MESH_SCHEDULE_URL = BASE + "/schedule?student_id={student_id}&date={date}"
MESH_HOMEWORK_URL = BASE + "/homeworks?student_id={student_id}&from={from_date}&to={to_date}"
MESH_MARKS_URL = BASE + "/subject_marks?student_id={student_id}"

SUB_MAP = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")
MONTHS_RU = [
    "", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
]
DAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]


def to_sub(value: Any) -> str:
    return str(value).translate(SUB_MAP)


def format_date(value: dt.date) -> str:
    return value.isoformat()


class GeminiDirectClient:
    """Async Gemini REST client with timeout, retry and cancellation."""

    def __init__(self, api_key: str, proxy_url: str = ""):
        self.api_key = api_key.strip()
        self.proxy_url = proxy_url.strip()

    async def ask(self, prompt: str) -> str:
        if not self.api_key:
            raise ValueError("Не указан API-ключ Gemini.")

        headers = {
            "Content-Type": "application/json",
            "x-goog-api-key": self.api_key,
        }
        payload = {
            "contents": [{"parts": [{"text": prompt}]}],
            "generationConfig": {"temperature": 0.2},
        }

        # httpx 0.28+ uses proxy= for a single proxy URL.
        async with httpx.AsyncClient(
            proxy=self.proxy_url or None,
            timeout=httpx.Timeout(35.0),
            follow_redirects=True,
        ) as client:
            last_error = "Неизвестная ошибка"
            for model in GEMINI_MODELS:
                url = GEMINI_URL.format(model=model)
                for attempt in range(2):
                    try:
                        response = await client.post(
                            url, headers=headers, json=payload
                        )
                        if response.status_code == 200:
                            data = response.json()
                            candidates = data.get("candidates") or []
                            if not candidates:
                                return "Модель не вернула ответ."
                            parts = (
                                candidates[0]
                                .get("content", {})
                                .get("parts", [])
                            )
                            return (
                                parts[0].get("text", "Пустой ответ от ИИ.")
                                if parts else "Пустой ответ от ИИ."
                            )

                        last_error = (
                            f"Gemini {model}: HTTP {response.status_code}: "
                            f"{response.text[:300]}"
                        )
                        if response.status_code not in (429, 500, 502, 503, 504):
                            break
                        if attempt == 0:
                            await asyncio.sleep(1.2)
                    except httpx.HTTPError as exc:
                        last_error = f"Ошибка сети Gemini: {exc}"
                        if attempt == 0:
                            await asyncio.sleep(0.8)

        raise RuntimeError(last_error)


class MeshClient:
    """MЭШ HTTP client.

    URLs are deliberately configured via environment variables because the
    supplied source did not contain valid endpoint paths.
    """

    def __init__(self, token: str):
        self.token = token.strip().removeprefix("Bearer ").strip()
        self.headers = {
            "Authorization": f"Bearer {self.token}",
            "Auth-Token": self.token,
            "X-Mes-Subsystem": "familyweb",
            "Accept": "application/json",
        }
        self.student_id = None
        self.profile_id = None
        self.class_unit_id = None
        self.student_name = "Ученик"
        self.class_name = ""

    @staticmethod
    def _json(response: httpx.Response) -> dict:
        try:
            result = response.json()
            return result if isinstance(result, dict) else {}
        except ValueError:
            return {}

    @staticmethod
    def _url(template: str, **values: Any) -> str:
        if not template:
            raise RuntimeError(
                "Не настроены URL API МЭШ. Укажите MESH_PROFILE_URL, "
                "MESH_SCHEDULE_URL, MESH_HOMEWORK_URL и MESH_MARKS_URL."
            )
        return template.format(**values)

    async def _get_json(self, url: str) -> dict:
        async with httpx.AsyncClient(
            headers=self.headers,
            follow_redirects=True,
            timeout=20.0,
        ) as client:
            response = await client.get(url)
            if response.status_code in (401, 403):
                raise RuntimeError(
                    "МЭШ отклонил авторизацию. Проверьте токен и срок его действия."
                )
            response.raise_for_status()
            return self._json(response)

    async def login_and_load_profile(self):
        data = await self._get_json(MESH_PROFILE_URL)
        profile = data.get("profile") or {}
        self.profile_id = profile.get("id")

        children = data.get("children") or []
        if children and isinstance(children[0], dict):
            child = children[0]
            self.student_id = child.get("id")
            self.class_unit_id = child.get("class_unit_id")
            self.class_name = child.get("class_name", "")
            self.student_name = (
                f"{child.get('first_name', '')} "
                f"{child.get('last_name', '')}"
            ).strip() or "Ученик"
        else:
            self.student_id = self.profile_id
            self.class_unit_id = profile.get("class_unit_id")
            self.student_name = (
                f"{profile.get('first_name', '')} "
                f"{profile.get('last_name', '')}"
            ).strip() or "Ученик"

        if not self.student_id:
            raise RuntimeError("В ответе МЭШ не найден ID ученика.")

    async def get_schedule_for_date(self, target_date: dt.date) -> list[dict]:
        url = self._url(
            MESH_SCHEDULE_URL,
            student_id=self.student_id,
            date=format_date(target_date),
        )
        data = await self._get_json(url)
        activities = data.get("activities") or []
        lessons = []

        for activity in activities:
            if not isinstance(activity, dict):
                continue
            lesson_info = activity.get("lesson")
            if not (
                activity.get("type") == "LESSON"
                or isinstance(lesson_info, dict)
            ):
                continue
            if not isinstance(lesson_info, dict):
                lesson_info = activity

            if not self.class_unit_id:
                self.class_unit_id = lesson_info.get("class_unit_id")

            subject = (
                lesson_info.get("subject_name")
                or activity.get("title")
                or "Урок"
            )
            lessons.append({
                "begin_time": activity.get("begin_time", ""),
                "end_time": activity.get("end_time", ""),
                "subject_name": subject,
                "room_number": (
                    lesson_info.get("room_number")
                    or activity.get("room_number")
                    or ""
                ),
                "marks": lesson_info.get("marks") or [],
                "homework": lesson_info.get("homework") or "",
                "topic": lesson_info.get("topic") or "",
                "control_forms": lesson_info.get("control_forms") or [],
                "replaced": bool(
                    lesson_info.get("replaced") or activity.get("replaced")
                ),
                "cancelled": bool(
                    lesson_info.get("cancelled")
                    or activity.get("cancelled")
                    or "отмен" in str(subject).lower()
                ),
            })
        return lessons

    async def get_homeworks(self) -> list[dict]:
        today = dt.date.today()
        url = self._url(
            MESH_HOMEWORK_URL,
            student_id=self.student_id,
            from_date=(today - dt.timedelta(days=21)).isoformat(),
            to_date=(today + dt.timedelta(days=14)).isoformat(),
        )
        data = await self._get_json(url)
        payload = data.get("payload")
        return [x for x in payload if isinstance(x, dict)] if isinstance(payload, list) else []

    async def get_subject_marks(self) -> list[dict]:
        url = self._url(MESH_MARKS_URL, student_id=self.student_id)
        data = await self._get_json(url)
        payload = data.get("payload")
        return [x for x in payload if isinstance(x, dict)] if isinstance(payload, list) else []


def is_control_work(lesson: dict) -> bool:
    if lesson.get("control_forms"):
        return True
    text = (
        f"{lesson.get('subject_name', '')} "
        f"{lesson.get('topic', '')} "
        f"{lesson.get('homework', '')}"
    ).lower()
    keywords = [
        "контрольн", "проверочн", "самостоятельн", "диктант",
        "зачёт", "зачет", "тестирован", "впр", "мцко",
    ]
    return any(keyword in text for keyword in keywords)


def grade_chip(value: Any, weight: Any = 1) -> ft.Container:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 0

    if number == 2:
        bg, border, fg = ft.Colors.RED_900, ft.Colors.RED_400, ft.Colors.RED_100
    elif number == 3:
        bg, border, fg = ft.Colors.AMBER_900, ft.Colors.AMBER_400, ft.Colors.AMBER_100
    elif number in (4, 5):
        bg, border, fg = ft.Colors.GREEN_900, ft.Colors.GREEN_400, ft.Colors.GREEN_100
    else:
        bg = ft.Colors.SURFACE_CONTAINER_HIGHEST
        border, fg = ft.Colors.OUTLINE, ft.Colors.ON_SURFACE

    try:
        weight_int = int(weight)
    except (TypeError, ValueError):
        weight_int = 1

    label = f"{value}{to_sub(weight_int)}" if weight_int > 1 else str(value)
    return ft.Container(
        padding=ft.Padding.symmetric(horizontal=8, vertical=3),
        border_radius=8,
        bgcolor=bg,
        border=ft.Border.all(1, border),
        content=ft.Text(label, size=13, weight=ft.FontWeight.BOLD, color=fg),
    )


def main(page: ft.Page):
    page.title = "МЭШ Expressive"
    page.theme_mode = ft.ThemeMode.DARK
    page.theme = ft.Theme(
        color_scheme_seed=ft.Colors.INDIGO,
        use_material3=True,
    )
    page.padding = 0

    prefs = ft.SharedPreferences()
    state = {
        "mesh": None,
        "gemini": None,
        "selected_date": dt.date.today(),
        "week_start": dt.date.today() - dt.timedelta(days=dt.date.today().weekday()),
        "week_schedule": {},
        "control_dates": set(),
        "homeworks": [],
        "subject_marks": [],
        "ai_task": None,
    }

    def show_message(message: str, error: bool = False):
        status_text.value = message
        status_text.color = ft.Colors.ERROR if error else ft.Colors.OUTLINE
        page.update()

    status_text = ft.Text("", size=12, color=ft.Colors.OUTLINE)
    student_name = ft.Text("Гость", size=14, weight=ft.FontWeight.BOLD)
    student_subtitle = ft.Text("МЭШ Дневник", size=11, color=ft.Colors.OUTLINE)

    ai_status = ft.Text("ИИ готов к работе", size=12, color=ft.Colors.OUTLINE)
    ai_output = ft.Markdown(value="", selectable=True, extension_set=ft.MarkdownExtensionSet.GITHUB_WEB)
    ai_cancel = ft.OutlinedButton(
        content="Отменить",
        visible=False,
        on_click=lambda e: cancel_ai(),
    )
    ai_card = ft.Container(
        visible=False,
        padding=12,
        border_radius=14,
        bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
        content=ft.Column(
            spacing=6,
            controls=[
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[ai_status, ai_cancel],
                ),
                ai_output,
            ],
        ),
    )

    def cancel_ai():
        task = state.get("ai_task")
        if task and not task.done():
            task.cancel()
        ai_cancel.visible = False
        ai_status.value = "⏹ Запрос отменён"
        page.update()

    async def ask_ai(prompt: str, title: str):
        if not state["gemini"]:
            show_message("Добавьте API-ключ Gemini во вкладке «Вход».", True)
            return

        old_task = state.get("ai_task")
        if old_task and not old_task.done():
            old_task.cancel()

        ai_card.visible = True
        ai_cancel.visible = True
        ai_status.value = f"⏳ {title}..."
        ai_output.value = ""
        page.update()

        async def run_request():
            try:
                result = await state["gemini"].ask(prompt)
                ai_output.value = result
                ai_status.value = f"✓ {title}"
            except asyncio.CancelledError:
                ai_status.value = "⏹ Запрос отменён"
            except Exception as exc:
                ai_status.value = "Ошибка ИИ"
                ai_output.value = f"`{exc}`"
            finally:
                ai_cancel.visible = False
                page.update()

        state["ai_task"] = asyncio.create_task(run_request())

    week_row = ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, spacing=4)
    month_label = ft.Text("", size=14, weight=ft.FontWeight.BOLD)
    lessons_column = ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO, expand=True)
    homework_column = ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO, expand=True)
    grades_column = ft.Column(spacing=8, scroll=ft.ScrollMode.AUTO, expand=True)

    def render_week():
        selected = state["selected_date"]
        week_start = state["week_start"]
        month_label.value = f"{MONTHS_RU[selected.month]} {selected.year}"
        week_row.controls.clear()

        for index in range(7):
            day = week_start + dt.timedelta(days=index)
            selected_day = day == selected
            has_control = day.isoformat() in state["control_dates"]
            bg = (
                ft.Colors.RED_800 if has_control and selected_day
                else ft.Colors.PRIMARY if selected_day
                else ft.Colors.SURFACE_CONTAINER
            )
            week_row.controls.append(
                ft.Container(
                    expand=True,
                    padding=ft.Padding.symmetric(vertical=8),
                    border_radius=12,
                    bgcolor=bg,
                    ink=True,
                    on_click=lambda e, target=day: select_day(target),
                    content=ft.Column(
                        horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                        spacing=2,
                        controls=[
                            ft.Text(DAYS_SHORT[index], size=11),
                            ft.Text(str(day.day), size=14, weight=ft.FontWeight.BOLD),
                        ],
                    ),
                )
            )

    def render_lessons():
        lessons_column.controls.clear()
        if not state["mesh"]:
            lessons_column.controls.append(
                ft.Text("Войдите во вкладке «Вход».", color=ft.Colors.OUTLINE)
            )
            return

        lessons = state["week_schedule"].get(
            state["selected_date"].isoformat(), []
        )
        if not lessons:
            lessons_column.controls.append(
                ft.Text("Уроков нет или расписание не загружено.", color=ft.Colors.OUTLINE)
            )
            return

        for index, lesson in enumerate(lessons, start=1):
            subject = lesson.get("subject_name", "Урок")
            homework = lesson.get("homework", "")
            marks = lesson.get("marks") or []
            chips = [
                grade_chip(mark.get("value", ""), mark.get("weight", 1))
                if isinstance(mark, dict) else grade_chip(mark)
                for mark in marks
            ]
            controls = [
                ft.Row(
                    alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                    controls=[
                        ft.Text(
                            f"{index}. {subject}",
                            size=14,
                            weight=ft.FontWeight.BOLD,
                            expand=True,
                        ),
                        ft.Row(spacing=4, controls=chips, wrap=True),
                    ],
                ),
                ft.Text(
                    f"{lesson.get('begin_time', '')}–{lesson.get('end_time', '')} "
                    f"каб. {lesson.get('room_number', '')}",
                    size=11,
                    color=ft.Colors.OUTLINE,
                ),
            ]
            if lesson.get("cancelled"):
                controls.append(ft.Text("Урок отменён", color=ft.Colors.ERROR, size=12))
            if lesson.get("replaced"):
                controls.append(ft.Text("Замена", color=ft.Colors.TERTIARY, size=12))
            if homework:
                prompt = (
                    f"Предмет: {subject}\nЗадание: {homework}\n"
                    "Помоги разобраться с заданием: объясни ход решения "
                    "и приведи ответ, если это возможно."
                )
                controls.extend([
                    ft.Text(f"ДЗ: {homework}", size=12),
                    ft.Row(
                        spacing=6,
                        wrap=True,
                        controls=[
                            ft.Button(
                                content="Объяснить с ИИ",
                               on_click=lambda e, p=prompt, s=subject: page.run_task(
                ask_ai, p, s
),

                            ),
                            ft.OutlinedButton(
                                content="Копировать",
                                on_click=lambda e, p=prompt: page.run_task(copy_text, p),
                            ),
                        ],
                    ),
                ])
            lessons_column.controls.append(
                ft.Container(
                    padding=12,
                    border_radius=14,
                    bgcolor=ft.Colors.SURFACE_CONTAINER,
                    content=ft.Column(spacing=6, controls=controls),
                )
            )

    async def copy_text(value: str):
        await ft.Clipboard().set(value)
        show_message("Скопировано.")

    async def select_day(day: dt.date):
        state["selected_date"] = day
        render_week()
        render_lessons()
        page.update()

    async def load_week():
        mesh = state["mesh"]
        if not mesh:
            return
        start = state["week_start"]
        schedule = {}
        control_dates = set()
        for offset in range(7):
            day = start + dt.timedelta(days=offset)
            lessons = await mesh.get_schedule_for_date(day)
            schedule[day.isoformat()] = lessons
            if any(is_control_work(item) for item in lessons):
                control_dates.add(day.isoformat())
        state["week_schedule"] = schedule
        state["control_dates"] = control_dates

    async def shift_week(delta: int):
        state["week_start"] += dt.timedelta(days=delta)
        state["selected_date"] += dt.timedelta(days=delta)
        try:
            await load_week()
            render_week()
            render_lessons()
            page.update()
        except Exception as exc:
            show_message(f"Не удалось загрузить расписание: {exc}", True)

    async def render_homeworks():
        homework_column.controls.clear()
        for item in state["homeworks"]:
            subject = item.get("subject_name", "Предмет")
            description = item.get("description", "")
            prompt = (
                f"Предмет: {subject}\nЗадание: {description}\n"
                "Помоги разобраться: объясни решение по шагам."
            )
            homework_column.controls.append(
                ft.Container(
                    padding=12,
                    border_radius=14,
                    bgcolor=ft.Colors.SURFACE_CONTAINER,
                    content=ft.Column(
                        spacing=6,
                        controls=[
                            ft.Text(
                                f"{subject} ({str(item.get('date', ''))[:10]})",
                                weight=ft.FontWeight.BOLD,
                            ),
                            ft.Text(description, size=12),
                            ft.Button(
                                content="Объяснить с ИИ",
                                on_click=lambda e, p=prompt, s=subject: page.run_task(
                                ask_ai, p, s
                                  ),
                                ),
                        ],
                    ),
                )
            )
        if not homework_column.controls:
            homework_column.controls.append(
                ft.Text("Домашних заданий нет.", color=ft.Colors.OUTLINE)
            )

    def render_grades():
        grades_column.controls.clear()
        for item in state["subject_marks"]:
            subject = item.get("subject_name", "Предмет")
            period_blocks = []
            for period in item.get("periods") or []:
                if not isinstance(period, dict):
                    continue
                marks = period.get("marks") or []
                chips = [
                    grade_chip(mark.get("value", ""), mark.get("weight", 1))
                    for mark in marks if isinstance(mark, dict)
                ]
                period_blocks.append(
                    ft.Column(
                        spacing=4,
                        controls=[
                            ft.Text(
                                f"{period.get('title', '')}: "
                                f"{period.get('avg_five') or period.get('value', '')}",
                                size=12,
                            ),
                            ft.Row(wrap=True, spacing=4, controls=chips),
                        ],
                    )
                )
            if period_blocks:
                grades_column.controls.append(
                    ft.Container(
                        padding=12,
                        border_radius=14,
                        bgcolor=ft.Colors.SURFACE_CONTAINER,
                        content=ft.Column(
                            spacing=6,
                            controls=[
                                ft.Text(subject, weight=ft.FontWeight.BOLD),
                                *period_blocks,
                            ],
                        ),
                    )
                )
        if not grades_column.controls:
            grades_column.controls.append(
                ft.Text("Оценки пока не загружены.", color=ft.Colors.OUTLINE)
            )

    # Credentials are read from Flet SharedPreferences, not from localStorage API.
    token_field = ft.TextField(
        label="Токен МЭШ",
        password=True,
        can_reveal_password=True,
    )
    gemini_field = ft.TextField(
        label="API-ключ Gemini",
        password=True,
        can_reveal_password=True,
    )
    proxy_field = ft.TextField(label="Прокси (необязательно)")
    auth_status = ft.Text("Статус: не авторизован", size=12)

    async def login(e=None):
        token = (token_field.value or "").strip()
        gemini_key = (gemini_field.value or "").strip()
        proxy = (proxy_field.value or "").strip()

        if not token:
            auth_status.value = "Введите токен МЭШ."
            auth_status.color = ft.Colors.ERROR
            page.update()
            return

        auth_status.value = "Загружаем данные…"
        auth_status.color = ft.Colors.OUTLINE
        page.update()

        try:
            await prefs.set("mesh_token", token)
            await prefs.set("gemini_key", gemini_key)
            await prefs.set("proxy_url", proxy)

            state["gemini"] = GeminiDirectClient(gemini_key, proxy) if gemini_key else None
            mesh = MeshClient(token)
            await mesh.login_and_load_profile()
            state["mesh"] = mesh

            student_name.value = mesh.student_name
            student_subtitle.value = f"МЭШ {mesh.class_name}".strip()

            # Fetch the three data groups asynchronously. A failure in one
            # optional section should not discard a successful profile login.
            errors = []
            try:
                await load_week()
            except Exception as exc:
                errors.append(f"расписание: {exc}")
            try:
                state["homeworks"] = await mesh.get_homeworks()
            except Exception as exc:
                errors.append(f"ДЗ: {exc}")
            try:
                state["subject_marks"] = await mesh.get_subject_marks()
            except Exception as exc:
                errors.append(f"оценки: {exc}")

            render_week()
            render_lessons()
            await render_homeworks()
            render_grades()

            auth_status.value = f"Вход выполнен: {mesh.student_name}"
            auth_status.color = ft.Colors.GREEN_400
            if errors:
                auth_status.value += "\nНе все данные загружены: " + "; ".join(errors)
        except Exception as exc:
            auth_status.value = f"Ошибка входа: {exc}"
            auth_status.color = ft.Colors.ERROR
        page.update()

    async def load_saved_settings():
        token_field.value = await prefs.get("mesh_token") or ""
        gemini_field.value = await prefs.get("gemini_key") or ""
        proxy_field.value = await prefs.get("proxy_url") or ""
        page.update()
        if token_field.value:
            await login()

    lessons_view = ft.Column(
        expand=True,
        spacing=10,
        scroll=ft.ScrollMode.AUTO,
        controls=[
            ft.Row(
                alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                controls=[
                    ft.Row(
                        controls=[
                            ft.IconButton(
                                icon=ft.Icons.CHEVRON_LEFT,
                                on_click=lambda e: page.run_task(shift_week, -7),
                            ),
                            month_label,
                            ft.IconButton(
                                icon=ft.Icons.CHEVRON_RIGHT,
                                on_click=lambda e: page.run_task(shift_week, 7),
                            ),
                        ],
                    ),
                ],
            ),
            week_row,
            lessons_column,
        ],
    )
    homework_view = ft.Column(expand=True, scroll=ft.ScrollMode.AUTO, controls=[homework_column])
    grades_view = ft.Column(expand=True, scroll=ft.ScrollMode.AUTO, controls=[grades_column])
    auth_view = ft.Column(
        expand=True,
        scroll=ft.ScrollMode.AUTO,
        spacing=10,
        controls=[
            auth_status,
            token_field,
            gemini_field,
            proxy_field,
            ft.Button(content="Сохранить и войти", on_click=login),
            ft.Text(
                "Не отправляйте токен или API-ключ другим людям. "
                "В этом приложении они сохраняются в локальных настройках клиента.",
                size=11,
                color=ft.Colors.OUTLINE,
            ),
        ],
    )

    tab_content = ft.Container(content=lessons_view, expand=True)

    def on_nav(e):
        index = e.control.selected_index
        tab_content.content = [
            lessons_view, homework_view, grades_view, auth_view
        ][index]
        page.update()

    page.navigation_bar = ft.NavigationBar(
        selected_index=0,
        on_change=on_nav,
        destinations=[
            ft.NavigationBarDestination(icon=ft.Icons.CALENDAR_TODAY, label="Уроки"),
            ft.NavigationBarDestination(icon=ft.Icons.ASSIGNMENT, label="ДЗ"),
            ft.NavigationBarDestination(icon=ft.Icons.GRADE, label="Оценки"),
            ft.NavigationBarDestination(icon=ft.Icons.PERSON, label="Вход"),
        ],
    )

    header = ft.Container(
        padding=ft.Padding.symmetric(horizontal=16, vertical=10),
        bgcolor=ft.Colors.SURFACE_CONTAINER,
        content=ft.Row(
            alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
            controls=[
                ft.Column(spacing=1, controls=[student_name, student_subtitle]),
                ft.IconButton(
                    icon=ft.Icons.REFRESH,
                    tooltip="Обновить данные",
                    on_click=lambda e: page.run_task(login),
                ),
            ],
        ),
    )

    page.add(
        ft.Column(
            expand=True,
            controls=[
                header,
                ft.Container(
                    expand=True,
                    padding=12,
                    content=ft.Column(
                        expand=True,
                        controls=[status_text, ai_card, tab_content],
                    ),
                ),
            ],
        )
    )
    render_week()
    render_lessons()
    page.run_task(load_saved_settings)


if __name__ == "__main__":
    port = int(os.getenv("PORT", "8080"))
    ft.run(main, host="0.0.0.0", port=port)
