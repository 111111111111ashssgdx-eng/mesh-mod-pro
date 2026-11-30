import datetime
import json
import os
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog
import flet as ft
import httpx

TOKEN_FILE = "mesh_token.txt"
GEMINI_KEY_FILE = "gemini_key.txt"
PROXY_FILE = "proxy.txt"
AVATAR_FILE = "avatar_path.txt"

SUB_MAP = str.maketrans("0123456789", "₀₁₂₃₄₅₆₇₈₉")


def to_sub(val) -> str:
  return str(val).translate(SUB_MAP)


def load_saved(filename: str) -> str:
  if os.path.exists(filename):
    try:
      with open(filename, "r", encoding="utf-8") as f:
        return f.read().strip()
    except Exception:
      return ""
  return ""


def save_to_file(filename: str, value: str):
  try:
    with open(filename, "w", encoding="utf-8") as f:
      f.write(value.strip())
  except Exception:
    pass


def copy_to_windows_clipboard(text: str) -> bool:
  try:
    subprocess.run(["clip"], input=text.encode("utf-16le"), check=True)
    return True
  except Exception:
    return False


def pick_image_file() -> str:
  try:
    root = tk.Tk()
    root.withdraw()
    root.attributes("-topmost", True)
    path = filedialog.askopenfilename(
        title="Выберите аватарку",
        filetypes=[("Изображения", "*.png;*.jpg;*.jpeg;*.webp;*.bmp")],
    )
    root.destroy()
    return path or ""
  except Exception:
    return ""


class GeminiDirectClient:
  def __init__(self, api_key: str, proxy_url: str = ""):
    self.api_key = api_key.strip()
    self.proxy_url = proxy_url.strip()

  def ask(self, prompt: str, cancel_event: threading.Event | None = None) -> str:
    models = ["gemini-3.8-flash", "gemini-3.0-flash", "gemini-2.5-flash"]
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": self.api_key,
    }
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": 0.2},
    }
    proxy_arg = self.proxy_url if self.proxy_url else None
    last_err = "Неизвестная ошибка"

    with httpx.Client(proxy=proxy_arg, timeout=25.0, follow_redirects=True) as http:
      for model in models:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        for attempt in range(2):
          if cancel_event and cancel_event.is_set():
            return "⏹ Запрос отменён."
          try:
            r = http.post(url, headers=headers, json=payload)
            if r.status_code == 200:
              data = r.json()
              candidates = data.get("candidates", [])
              if candidates:
                parts = candidates[0].get("content", {}).get("parts", [])
                if parts:
                  return parts[0].get("text", "Пустой ответ от ИИ.")
              return "Ответ не получен."
            elif r.status_code in (429, 503):
              last_err = f"Сервер {model} перегружен ({r.status_code})."
              if cancel_event and cancel_event.wait(1.5):
                return "⏹ Запрос отменён."
              continue
            else:
              last_err = f"Код {r.status_code}: {r.text[:250]}"
              break
          except Exception as ex:
            last_err = str(ex)
            if cancel_event and cancel_event.wait(1.0):
              return "⏹ Запрос отменён."
    raise ValueError(last_err)


def find_working_proxy() -> str:
  sources = [
      "https://raw.githubusercontent.com/proxifly/free-proxy-list/main/proxies/protocols/http/data.txt",
      "https://api.proxyscrape.com/v2/?request=displayproxies&protocol=http&timeout=3000&country=US,DE,NL,GB&ssl=all&anonymity=all",
  ]
  candidates = []
  with httpx.Client(timeout=8.0, follow_redirects=True) as http:
    for src in sources:
      try:
        r = http.get(src)
        if r.status_code == 200:
          for line in r.text.splitlines():
            line = line.strip()
            if line and ":" in line:
              if not line.startswith("http"):
                line = f"http://{line}"
              if line not in candidates:
                candidates.append(line)
      except Exception:
        pass

  for proxy in candidates[:25]:
    try:
      with httpx.Client(proxy=proxy, timeout=3.5) as test_http:
        resp = test_http.get("https://generativelanguage.googleapis.com")
        if resp.status_code in (200, 404, 400, 403):
          return proxy
    except Exception:
      continue
  return ""


class MeshClient:
  def __init__(self, token: str):
    self.token = token.strip().replace("Bearer ", "")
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

  def _safe_json(self, resp: httpx.Response):
    try:
      return resp.json()
    except Exception:
      return {}

  def login_and_load_profile(self):
    with httpx.Client(headers=self.headers, follow_redirects=True, timeout=15.0) as http:
      r = http.get("https://school.mos.ru/api/family/web/v1/profile")
      if r.status_code != 200:
        raise ValueError(f"Ошибка входа в МЭШ (код {r.status_code}). Обновите токен.")
      data = self._safe_json(r)
      if not isinstance(data, dict):
        raise ValueError("Некорректный ответ профиля МЭШ.")

      profile = data.get("profile") or {}
      self.profile_id = profile.get("id")
      children = data.get("children") or []
      if children and isinstance(children[0], dict):
        child = children[0]
        self.student_id = child.get("id")
        self.class_unit_id = child.get("class_unit_id")
        self.class_name = child.get("class_name", "")
        self.student_name = f"{child.get('first_name', '')} {child.get('last_name', '')}".strip()
      else:
        self.student_id = self.profile_id
        self.class_unit_id = profile.get("class_unit_id")
        self.student_name = f"{profile.get('first_name', '')} {profile.get('last_name', '')}".strip()

  def get_schedule_for_date(self, target_date: datetime.date):
    date_str = target_date.isoformat()
    url = f"https://school.mos.ru/api/family/web/v1/schedule?student_id={self.student_id}&date={date_str}"
    with httpx.Client(headers=self.headers, follow_redirects=True, timeout=15.0) as http:
      r = http.get(url)
      if r.status_code != 200:
        return []
      data = self._safe_json(r)
      if not isinstance(data, dict):
        return []
      activities = data.get("activities") or []
      lessons = []
      for act in activities:
        if not isinstance(act, dict):
          continue
        if act.get("type") == "LESSON" or "lesson" in act:
          lesson_info = act.get("lesson") if isinstance(act.get("lesson"), dict) else act
          if not self.class_unit_id and isinstance(lesson_info, dict):
            self.class_unit_id = lesson_info.get("class_unit_id")
          lessons.append({
              "begin_time": act.get("begin_time", ""),
              "end_time": act.get("end_time", ""),
              "subject_name": lesson_info.get("subject_name") or act.get("title") or "Урок",
              "room_number": lesson_info.get("room_number") or act.get("room_number") or "",
              "teacher": lesson_info.get("teacher_name", ""),
              "marks": lesson_info.get("marks") or [],
              "homework": lesson_info.get("homework") or "",
              "topic": lesson_info.get("topic") or "",
              "control_forms": lesson_info.get("control_forms") or [],
              "replaced": bool(lesson_info.get("replaced") or act.get("replaced")),
              "cancelled": bool(
                  lesson_info.get("cancelled")
                  or act.get("cancelled")
                  or "отмен" in str(lesson_info.get("subject_name", "")).lower()
                  or "нет урока" in str(lesson_info.get("subject_name", "")).lower()
              ),
          })
      return lessons

  def get_homeworks(self):
    today = datetime.date.today()
    from_date = (today - datetime.timedelta(days=21)).isoformat()
    to_date = (today + datetime.timedelta(days=14)).isoformat()
    url = f"https://school.mos.ru/api/family/web/v1/homeworks?student_id={self.student_id}&from={from_date}&to={to_date}"
    with httpx.Client(headers=self.headers, follow_redirects=True, timeout=15.0) as http:
      r = http.get(url)
      if r.status_code != 200:
        return []
      data = self._safe_json(r)
      if isinstance(data, dict):
        payload = data.get("payload")
        if isinstance(payload, list):
          return [item for item in payload if isinstance(item, dict)]
      return []

  def get_subject_marks(self):
    url = f"https://school.mos.ru/api/family/web/v1/subject_marks?student_id={self.student_id}"
    with httpx.Client(headers=self.headers, follow_redirects=True, timeout=15.0) as http:
      r = http.get(url)
      if r.status_code != 200:
        return []
      data = self._safe_json(r)
      if isinstance(data, dict):
        payload = data.get("payload")
        if isinstance(payload, list):
          return [item for item in payload if isinstance(item, dict)]
      return []

  def get_classmates_birthdays(self):
    urls = [
        f"https://school.mos.ru/api/family/web/v1/class_members?student_id={self.student_id}",
        f"https://school.mos.ru/api/family/web/v1/students?student_id={self.student_id}",
    ]
    if self.class_unit_id:
      urls.insert(0, f"https://school.mos.ru/api/family/web/v1/class_units/{self.class_unit_id}/students")
      urls.insert(1, f"https://school.mos.ru/api/family/web/v1/class_members?class_unit_id={self.class_unit_id}&student_id={self.student_id}")

    members = []
    with httpx.Client(headers=self.headers, follow_redirects=True, timeout=12.0) as http:
      for u in urls:
        try:
          r = http.get(u)
          if r.status_code == 200:
            data = self._safe_json(r)
            if isinstance(data, list):
              members = data
            elif isinstance(data, dict):
              members = data.get("payload") or data.get("students") or data.get("members") or []
            if members:
              break
        except Exception:
          continue

    today = datetime.date.today()
    upcoming = []
    for m in members:
      if not isinstance(m, dict):
        continue
      bday_raw = m.get("birth_date") or m.get("birthday") or m.get("dob") or ""
      if not bday_raw or not isinstance(bday_raw, str):
        continue
      try:
        parts = bday_raw[:10].split("-")
        if len(parts) == 3:
          month, day = int(parts[1]), int(parts[2])
        else:
          d_parts = bday_raw[:10].split(".")
          day, month = int(d_parts[0]), int(d_parts[1])
        bday_this_year = datetime.date(today.year, month, day)
        if bday_this_year < today:
          bday_this_year = datetime.date(today.year + 1, month, day)
        diff = (bday_this_year - today).days
        if diff <= 30:
          fname = m.get("first_name", "")
          lname = m.get("last_name", "")
          full_name = f"{fname} {lname}".strip() or m.get("name", "Одноклассник")
          upcoming.append({
              "name": full_name,
              "date_str": f"{day:02d}.{month:02d}",
              "days_left": diff,
          })
      except Exception:
        continue

    upcoming.sort(key=lambda x: x["days_left"])
    return upcoming


def is_control_work(lesson: dict) -> bool:
  if lesson.get("control_forms"):
    return True
  text = f"{lesson.get('subject_name', '')} {lesson.get('topic', '')} {lesson.get('homework', '')}".lower()
  keywords = ["контрольн", "проверочн", "самостоятельн", "диктант", "зачёт", "зачет", "тестирован", "впр", "мцко"]
  return any(kw in text for kw in keywords)


def format_trend_ru(trend_raw: str) -> str:
  t = str(trend_raw or "").upper()
  if t == "UP":
    return "↑ растёт"
  if t == "DOWN":
    return "↓ снижается"
  return "• стабильно"


def build_grade_chip(val, weight=1) -> ft.Container:
  try:
    num = int(val)
  except Exception:
    num = 0

  if num == 2:
    bg = ft.Colors.RED_900
    border_col = ft.Colors.RED_400
    txt_col = ft.Colors.RED_100
  elif num == 3:
    bg = ft.Colors.AMBER_900
    border_col = ft.Colors.AMBER_400
    txt_col = ft.Colors.AMBER_100
  elif num in (4, 5):
    bg = ft.Colors.GREEN_900
    border_col = ft.Colors.GREEN_400
    txt_col = ft.Colors.GREEN_100
  else:
    bg = ft.Colors.SURFACE_CONTAINER_HIGHEST
    border_col = ft.Colors.OUTLINE
    txt_col = ft.Colors.ON_SURFACE

  w_int = int(weight) if str(weight).isdigit() else 1
  label_text = f"{val}{to_sub(w_int)}" if w_int > 1 else f"{val}"

  return ft.Container(
      padding=ft.Padding.symmetric(horizontal=8, vertical=3),
      border_radius=8,
      bgcolor=bg,
      border=ft.Border.all(1, border_col),
      content=ft.Text(label_text, size=13, weight=ft.FontWeight.BOLD, color=txt_col),
  )


def main(page: ft.Page):
  page.title = "МЭШ Expressive"
  page.theme_mode = ft.ThemeMode.DARK
  page.theme = ft.Theme(color_scheme_seed=ft.Colors.INDIGO, use_material3=True)
  page.window.width = 460
  page.window.height = 840
  page.padding = 0

  today = datetime.date.today()
  monday = today - datetime.timedelta(days=today.weekday())

  state = {
      "mesh": None,
      "gemini": None,
      "selected_date": today,
      "week_start": monday,
      "week_schedule": {},
      "control_dates": set(),
      "birthdays": [],
      "homeworks": [],
      "hw_filter": "active",
      "subject_marks": [],
      "avatar_path": load_saved(AVATAR_FILE),
      "ai_cancel_event": None,
      "ai_busy": False,
  }

  def show_snack(text: str, is_error: bool = False):
    page.snack_bar = ft.SnackBar(
        content=ft.Text(text),
        bgcolor=ft.Colors.ERROR_CONTAINER if is_error else ft.Colors.PRIMARY_CONTAINER,
        duration=2500,
    )
    page.snack_bar.open = True
    page.update()

  def do_copy(text: str, msg: str = "Скопировано в буфер обмена!"):
    ok = copy_to_windows_clipboard(text)
    if not ok:
      try:
        page.set_clipboard(text)
      except Exception:
        pass
    show_snack(msg)

  # --- ВИДЖЕТ ОТВЕТА ИИ С КНОПКОЙ СБРОСА ---
  ai_status_label = ft.Text("ИИ готов к работе", size=12, color=ft.Colors.OUTLINE)
  ai_output_md = ft.Markdown(value="", selectable=True)
  ai_cancel_btn = ft.OutlinedButton(
      content=ft.Text("Сбросить", size=12),
      icon=ft.Icons.STOP_CIRCLE_OUTLINED,
      visible=False,
  )
  ai_card = ft.Container(
      visible=False,
      padding=12,
      border_radius=14,
      bgcolor=ft.Colors.SURFACE_CONTAINER_HIGH,
      border=ft.Border.all(1, ft.Colors.OUTLINE_VARIANT),
      content=ft.Column(
          spacing=6,
          controls=[
              ft.Row(
                  alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                  controls=[
                      ft.Row(
                          spacing=6,
                          controls=[
                              ft.Icon(ft.Icons.AUTO_AWESOME, size=16, color=ft.Colors.PRIMARY),
                              ai_status_label,
                          ],
                      ),
                      ai_cancel_btn,
                  ],
              ),
              ai_output_md,
          ],
      ),
  )

  def cancel_ai_request(e=None):
    if state["ai_cancel_event"]:
      state["ai_cancel_event"].set()
    state["ai_busy"] = False
    ai_cancel_btn.visible = False
    ai_status_label.value = "⏹ Запрос сброшен"
    page.update()

  ai_cancel_btn.on_click = cancel_ai_request

  def ask_ai_async(prompt: str, title: str):
    if not state["gemini"]:
      show_snack("Сначала вставьте ключ Gemini во вкладке «Вход»!", is_error=True)
      return

    if state["ai_cancel_event"]:
      state["ai_cancel_event"].set()

    cancel_ev = threading.Event()
    state["ai_cancel_event"] = cancel_ev
    state["ai_busy"] = True

    ai_card.visible = True
    ai_cancel_btn.visible = True
    ai_status_label.value = f"⏳ {title}..."
    ai_output_md.value = ""
    page.update()

    def worker():
      try:
        res = state["gemini"].ask(prompt, cancel_event=cancel_ev)
        if not cancel_ev.is_set():
          ai_status_label.value = f"✅ {title}"
          ai_output_md.value = res
      except Exception as ex:
        if not cancel_ev.is_set():
          ai_status_label.value = "❌ Ошибка ИИ"
          ai_output_md.value = f"`{ex}`"
      finally:
        if not cancel_ev.is_set():
          state["ai_busy"] = False
          ai_cancel_btn.visible = False
          page.update()

    threading.Thread(target=worker, daemon=True).start()

  # --- ШАПКА ПРИЛОЖЕНИЯ ---
  student_name_txt = ft.Text("Гость", size=14, weight=ft.FontWeight.BOLD)
  student_sub_txt = ft.Text("МЭШ Дневник", size=11, color=ft.Colors.OUTLINE)

  def build_avatar_widget():
    av_path = state["avatar_path"]
    if av_path and os.path.exists(av_path):
      return ft.Container(
          width=38,
          height=38,
          border_radius=19,
          clip_behavior=ft.ClipBehavior.ANTI_ALIAS,
          content=ft.Image(src=av_path, fit=ft.BoxFit.COVER),
      )
    return ft.CircleAvatar(
        radius=19,
        bgcolor=ft.Colors.PRIMARY_CONTAINER,
        content=ft.Icon(ft.Icons.PERSON, size=20),
    )

  avatar_holder = ft.Container(
      content=build_avatar_widget(),
      ink=True,
      tooltip="Нажмите, чтобы выбрать аватарку",
  )

  def on_change_avatar(e=None):
    chosen = pick_image_file()
    if chosen:
      state["avatar_path"] = chosen
      save_to_file(AVATAR_FILE, chosen)
      avatar_holder.content = build_avatar_widget()
      page.update()
      show_snack("Аватарка обновлена!")

  avatar_holder.on_click = on_change_avatar

  def toggle_theme(e):
    page.theme_mode = (
        ft.ThemeMode.LIGHT if page.theme_mode == ft.ThemeMode.DARK else ft.ThemeMode.DARK
    )
    page.update()

  header_bar = ft.Container(
      padding=ft.Padding.symmetric(horizontal=16, vertical=10),
      bgcolor=ft.Colors.SURFACE_CONTAINER,
      content=ft.Row(
          alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
          controls=[
              ft.Row(
                  spacing=10,
                  controls=[
                      avatar_holder,
                      ft.Column(spacing=1, controls=[student_name_txt, student_sub_txt]),
                  ],
              ),
              ft.Row(
                  spacing=2,
                  controls=[
                      ft.IconButton(
                          icon=ft.Icons.REFRESH,
                          tooltip="Обновить данные",
                          on_click=lambda e: on_login_click(None),
                      ),
                      ft.IconButton(
                          icon=ft.Icons.DARK_MODE_OUTLINED,
                          tooltip="Сменить тему",
                          on_click=toggle_theme,
                      ),
                  ],
              ),
          ],
      ),
  )

  # --- ВКЛАДКА 1: УРОКИ (РАСПИСАНИЕ + ДР + КОНТРОЛЬНЫЕ) ---
  week_strip_row = ft.Row(alignment=ft.MainAxisAlignment.SPACE_BETWEEN, spacing=4)
  month_label = ft.Text("", size=14, weight=ft.FontWeight.BOLD)
  birthdays_widget = ft.Container(visible=True)
  control_banner = ft.Container(visible=False)
  first_lesson_banner = ft.Container(visible=False)
  lessons_col = ft.Column(spacing=8)

  MONTHS_RU = [
      "", "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
      "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
  ]
  DAYS_SHORT = ["Пн", "Вт", "Ср", "Чт", "Пт", "Сб", "Вс"]

  def render_birthdays():
    bdays = state["birthdays"]
    if not bdays:
      birthdays_widget.content = ft.Container(
          padding=10,
          border_radius=12,
          bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
          content=ft.Row(
              spacing=8,
              controls=[
                  ft.Icon(ft.Icons.CAKE_OUTLINED, size=18, color=ft.Colors.OUTLINE),
                  ft.Text(
                      "Дни рождения одноклассников: в ближайшие 30 дней именинников нет",
                      size=12,
                      color=ft.Colors.OUTLINE,
                  ),
              ],
          ),
      )
      return

    chips = []
    for b in bdays[:5]:
      when = "Сегодня!" if b["days_left"] == 0 else f"через {b['days_left']} дн. ({b['date_str']})"
      chips.append(
          ft.Container(
              padding=ft.Padding.symmetric(horizontal=8, vertical=4),
              border_radius=8,
              bgcolor=ft.Colors.PINK_900 if b["days_left"] == 0 else ft.Colors.SURFACE_CONTAINER_HIGHEST,
              content=ft.Text(f"🎂 {b['name']} — {when}", size=11, weight=ft.FontWeight.W_500),
          )
      )

    birthdays_widget.content = ft.Container(
        padding=10,
        border_radius=12,
        bgcolor=ft.Colors.SURFACE_CONTAINER,
        border=ft.Border.all(1, ft.Colors.PINK_400),
        content=ft.Column(
            spacing=6,
            controls=[
                ft.Text("🎂 Дни рождения одноклассников", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.PINK_200),
                ft.Row(wrap=True, spacing=6, run_spacing=4, controls=chips),
            ],
        ),
    )

  def load_week_data():
    if not state["mesh"]:
      return
    ws = state["week_start"]
    state["week_schedule"].clear()
    state["control_dates"].clear()
    upcoming_controls = []

    for i in range(7):
      d = ws + datetime.timedelta(days=i)
      d_iso = d.isoformat()
      lessons = state["mesh"].get_schedule_for_date(d)
      state["week_schedule"][d_iso] = lessons
      for les in lessons:
        if is_control_work(les):
          state["control_dates"].add(d_iso)
          upcoming_controls.append(f"{DAYS_SHORT[i]} {d.day:02d}.{d.month:02d}: {les['subject_name']}")

    if upcoming_controls:
      control_banner.visible = True
      control_banner.content = ft.Container(
          padding=10,
          border_radius=12,
          bgcolor=ft.Colors.RED_900,
          border=ft.Border.all(1, ft.Colors.RED_400),
          content=ft.Row(
              spacing=8,
              controls=[
                  ft.Icon(ft.Icons.WARNING_AMBER_ROUNDED, color=ft.Colors.RED_200, size=20),
                  ft.Column(
                      spacing=2,
                      expand=True,
                      controls=[
                          ft.Text("Контрольные на этой неделе:", size=12, weight=ft.FontWeight.BOLD, color=ft.Colors.RED_100),
                          ft.Text(" • ".join(upcoming_controls[:4]), size=11, color=ft.Colors.RED_100),
                      ],
                  ),
              ],
          ),
      )
    else:
      control_banner.visible = False

  def render_week_strip():
    ws = state["week_start"]
    sel = state["selected_date"]
    month_label.value = f"{MONTHS_RU[sel.month]} {sel.year}"
    week_strip_row.controls.clear()

    for i in range(7):
      d = ws + datetime.timedelta(days=i)
      d_iso = d.isoformat()
      is_sel = d == sel
      has_ctrl = d_iso in state["control_dates"]

      if has_ctrl:
        bg = ft.Colors.RED_800 if is_sel else ft.Colors.RED_900
        brd = ft.Border.all(2, ft.Colors.RED_300 if is_sel else ft.Colors.RED_500)
        t_col = ft.Colors.WHITE
      elif is_sel:
        bg = ft.Colors.PRIMARY
        brd = None
        t_col = ft.Colors.ON_PRIMARY
      else:
        bg = ft.Colors.SURFACE_CONTAINER
        brd = None
        t_col = ft.Colors.ON_SURFACE

      week_strip_row.controls.append(
          ft.Container(
              expand=True,
              padding=ft.Padding.symmetric(vertical=8),
              border_radius=12,
              bgcolor=bg,
              border=brd,
              ink=True,
              on_click=lambda e, target=d: select_day(target),
              content=ft.Column(
                  horizontal_alignment=ft.CrossAxisAlignment.CENTER,
                  spacing=2,
                  controls=[
                      ft.Text(DAYS_SHORT[i], size=11, color=t_col),
                      ft.Text(str(d.day), size=14, weight=ft.FontWeight.BOLD, color=t_col),
                      ft.Container(
                          width=5,
                          height=5,
                          border_radius=3,
                          bgcolor=ft.Colors.RED_200 if has_ctrl else ft.Colors.TRANSPARENT,
                      ),
                  ],
              ),
          )
      )

  def render_day_lessons():
    lessons_col.controls.clear()
    first_lesson_banner.visible = False

    if not state["mesh"]:
      lessons_col.controls.append(
          ft.Container(
              padding=20,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Text("Войдите в аккаунт МЭШ во вкладке «Вход» внизу.", size=13, color=ft.Colors.OUTLINE),
          )
      )
      return

    d_iso = state["selected_date"].isoformat()
    lessons = state["week_schedule"].get(d_iso)
    if lessons is None:
      lessons = state["mesh"].get_schedule_for_date(state["selected_date"])
      state["week_schedule"][d_iso] = lessons

    if not lessons:
      lessons_col.controls.append(
          ft.Container(
              padding=20,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Text("На этот день уроков нет.", size=13, color=ft.Colors.OUTLINE),
          )
      )
      return

    if len(lessons) >= 2 and lessons[0].get("cancelled") and not lessons[1].get("cancelled"):
      second_time = lessons[1].get("begin_time", "ко 2-му уроку")
      first_lesson_banner.visible = True
      first_lesson_banner.content = ft.Container(
          padding=10,
          border_radius=12,
          bgcolor=ft.Colors.GREEN_900,
          border=ft.Border.all(1, ft.Colors.GREEN_400),
          content=ft.Row(
              spacing=8,
              controls=[
                  ft.Icon(ft.Icons.ALARM_ON, color=ft.Colors.GREEN_200, size=20),
                  ft.Text(
                      f"1-й урок отменён — приходи ко 2-му ({second_time})",
                      size=12,
                      weight=ft.FontWeight.BOLD,
                      color=ft.Colors.GREEN_100,
                  ),
              ],
          ),
      )

    for idx, les in enumerate(lessons, start=1):
      subj = les["subject_name"]
      time_str = f"{les['begin_time']}–{les['end_time']}".strip("–")
      room = f"каб. {les['room_number']}" if les["room_number"] else ""
      hw = les["homework"]
      is_ctrl = is_control_work(les)
      is_canc = les["cancelled"]

      marks_chips = []
      for m in les["marks"]:
        if isinstance(m, dict):
          marks_chips.append(build_grade_chip(m.get("value", ""), m.get("weight", 1)))
        else:
          marks_chips.append(build_grade_chip(m, 1))

      badges = []
      if is_canc:
        badges.append(
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                border_radius=6,
                bgcolor=ft.Colors.GREY_800,
                content=ft.Text("Отменён", size=10, color=ft.Colors.GREY_300),
            )
        )
      elif les["replaced"]:
        badges.append(
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                border_radius=6,
                bgcolor=ft.Colors.AMBER_900,
                content=ft.Text("Замена", size=10, color=ft.Colors.AMBER_200),
            )
        )
      if is_ctrl:
        badges.append(
            ft.Container(
                padding=ft.Padding.symmetric(horizontal=6, vertical=2),
                border_radius=6,
                bgcolor=ft.Colors.RED_900,
                content=ft.Text("🔥 Контрольная", size=10, color=ft.Colors.RED_100),
            )
        )

      card_controls = [
          ft.Row(
              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
              controls=[
                  ft.Row(
                      spacing=6,
                      expand=True,
                      controls=[
                          ft.Text(f"{idx}.", size=13, color=ft.Colors.OUTLINE, weight=ft.FontWeight.BOLD),
                          ft.Text(
                              subj,
                              size=14,
                              weight=ft.FontWeight.BOLD,
                              max_lines=1,
                              overflow=ft.TextOverflow.ELLIPSIS,
                              expand=True,
                          ),
                      ],
                  ),
                  ft.Row(spacing=4, controls=marks_chips),
              ],
          ),
          ft.Row(
              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
              controls=[
                  ft.Text(f"{time_str}  {room}".strip(), size=11, color=ft.Colors.OUTLINE),
                  ft.Row(spacing=4, controls=badges),
              ],
          ),
      ]

      if hw:
        prompt_text = f"Предмет: {subj}\nЗадание из МЭШ: {hw}\n\nДай чёткий готовый ответ и краткое пояснение."
        card_controls.append(
            ft.Container(
                padding=8,
                border_radius=10,
                bgcolor=ft.Colors.SURFACE_CONTAINER_LOW,
                content=ft.Column(
                    spacing=6,
                    controls=[
                        ft.Text(f"ДЗ: {hw}", size=12),
                        ft.Row(
                            spacing=6,
                            controls=[
                                ft.FilledTonalButton(
                                    content=ft.Text("Решить с ИИ", size=11),
                                    icon=ft.Icons.AUTO_AWESOME,
                                    on_click=lambda e, p=prompt_text, s=subj: ask_ai_async(p, f"ДЗ: {s}"),
                                ),
                                ft.OutlinedButton(
                                    content=ft.Text("Копировать", size=11),
                                    icon=ft.Icons.COPY,
                                    on_click=lambda e, p=prompt_text: do_copy(p, "Промт скопирован!"),
                                ),
                            ],
                        ),
                    ],
                ),
            )
        )

      lessons_col.controls.append(
          ft.Container(
              padding=12,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              border=ft.Border.all(1, ft.Colors.RED_400 if is_ctrl else ft.Colors.OUTLINE_VARIANT),
              content=ft.Column(spacing=6, controls=card_controls),
          )
      )

  def select_day(target_date: datetime.date):
    state["selected_date"] = target_date
    render_week_strip()
    render_day_lessons()
    page.update()

  def shift_week(delta_days: int):
    state["week_start"] += datetime.timedelta(days=delta_days)
    state["selected_date"] += datetime.timedelta(days=delta_days)
    load_week_data()
    render_week_strip()
    render_day_lessons()
    page.update()

  def go_today(e):
    t = datetime.date.today()
    state["selected_date"] = t
    state["week_start"] = t - datetime.timedelta(days=t.weekday())
    load_week_data()
    render_week_strip()
    render_day_lessons()
    page.update()

  lessons_view = ft.Column(
      scroll=ft.ScrollMode.AUTO,
      expand=True,
      spacing=10,
      controls=[
          ft.Row(
              alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
              controls=[
                  ft.Row(
                      spacing=4,
                      controls=[
                          ft.IconButton(icon=ft.Icons.CHEVRON_LEFT, on_click=lambda e: shift_week(-7)),
                          month_label,
                          ft.IconButton(icon=ft.Icons.CHEVRON_RIGHT, on_click=lambda e: shift_week(7)),
                      ],
                  ),
                  ft.TextButton(content=ft.Text("Сегодня", size=12), on_click=go_today),
              ],
          ),
          week_strip_row,
          birthdays_widget,
          control_banner,
          first_lesson_banner,
          lessons_col,
      ],
  )

  # --- ВКЛАДКА 2: ЗАДАНИЯ (ПЕРЕКЛЮЧАТЕЛЬ АКТУАЛЬНЫЕ / ПРОШЕДШИЕ) ---
  hw_cards_col = ft.Column(spacing=8)
  btn_hw_active = ft.FilledButton(content=ft.Text("Актуальные", size=12), expand=True)
  btn_hw_past = ft.OutlinedButton(content=ft.Text("Прошедшие", size=12), expand=True)

  def switch_hw_tab(mode: str):
    state["hw_filter"] = mode
    render_homeworks()
    page.update()

  btn_hw_active.on_click = lambda e: switch_hw_tab("active")
  btn_hw_past.on_click = lambda e: switch_hw_tab("past")

  def render_homeworks():
    hw_cards_col.controls.clear()
    today_iso = datetime.date.today().isoformat()
    active_list = []
    past_list = []

    for hw in state["homeworks"]:
      d_str = str(hw.get("date", ""))[:10]
      if d_str and d_str < today_iso:
        past_list.append(hw)
      else:
        active_list.append(hw)

    btn_hw_active.content = ft.Text(f"Актуальные ({len(active_list)})", size=12)
    btn_hw_past.content = ft.Text(f"Прошедшие ({len(past_list)})", size=12)

    if state["hw_filter"] == "active":
      btn_hw_active.style = ft.ButtonStyle(bgcolor=ft.Colors.PRIMARY, color=ft.Colors.ON_PRIMARY)
      btn_hw_past.style = ft.ButtonStyle(bgcolor=ft.Colors.TRANSPARENT)
      target_list = active_list
    else:
      btn_hw_past.style = ft.ButtonStyle(bgcolor=ft.Colors.PRIMARY, color=ft.Colors.ON_PRIMARY)
      btn_hw_active.style = ft.ButtonStyle(bgcolor=ft.Colors.TRANSPARENT)
      target_list = list(reversed(past_list))

    if not target_list:
      hw_cards_col.controls.append(
          ft.Container(
              padding=20,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Text("В этом разделе заданий нет.", size=13, color=ft.Colors.OUTLINE),
          )
      )
      return

    for hw in target_list:
      subj = hw.get("subject_name", "Предмет")
      desc = hw.get("description", "Без описания")
      d_str = str(hw.get("date", ""))[:10]
      prompt_text = f"Предмет: {subj}\nЗадание из МЭШ: {desc}\n\nДай чёткий готовый ответ и краткое пояснение."

      hw_cards_col.controls.append(
          ft.Container(
              padding=12,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Column(
                  spacing=6,
                  controls=[
                      ft.Row(
                          alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                          controls=[
                              ft.Text(subj, size=14, weight=ft.FontWeight.BOLD, expand=True),
                              ft.Text(d_str, size=11, color=ft.Colors.OUTLINE),
                          ],
                      ),
                      ft.Text(desc, size=12),
                      ft.Row(
                          spacing=6,
                          controls=[
                              ft.FilledTonalButton(
                                  content=ft.Text("Решить с ИИ", size=11),
                                  icon=ft.Icons.AUTO_AWESOME,
                                  on_click=lambda e, p=prompt_text, s=subj: ask_ai_async(p, f"ДЗ: {s}"),
                              ),
                              ft.OutlinedButton(
                                  content=ft.Text("Копировать", size=11),
                                  icon=ft.Icons.COPY,
                                  on_click=lambda e, p=prompt_text: do_copy(p, "Промт скопирован!"),
                              ),
                          ],
                      ),
                  ],
              ),
          )
      )

  hw_view = ft.Column(
      scroll=ft.ScrollMode.AUTO,
      expand=True,
      spacing=10,
      controls=[
          ft.Row(spacing=8, controls=[btn_hw_active, btn_hw_past]),
          hw_cards_col,
      ],
  )

  # --- ВКЛАДКА 3: ОЦЕНКИ И ПЛАН ---
  grades_col = ft.Column(spacing=8)
  gpa_label = ft.Text("Средний балл: —", size=16, weight=ft.FontWeight.BOLD)

  def build_marks_summary_text() -> str:
    lines = ["Мои оценки по триместрам:"]
    for item in state["subject_marks"]:
      subj = item.get("subject_name", "Предмет")
      periods = item.get("periods") or []
      if not periods:
        continue
      p_parts = []
      for p in periods:
        if not isinstance(p, dict):
          continue
        p_title = p.get("title", "Период")
        avg_val = p.get("avg_five") or p.get("value") or ""
        trend_ru = format_trend_ru(p.get("dynamic", ""))
        marks = p.get("marks") or []
        m_str = " ".join(
            [f"{m.get('value')}{to_sub(m.get('weight', 1))}" for m in marks if isinstance(m, dict)]
        )
        p_parts.append(f"{p_title}: {avg_val} ({trend_ru}) [{m_str}]")
      if p_parts:
        lines.append(f"- {subj}: " + " | ".join(p_parts))
    return "\n".join(lines)

  def render_grades():
    grades_col.controls.clear()
    if not state["subject_marks"]:
      grades_col.controls.append(
          ft.Container(
              padding=20,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Text("Оценки появятся после входа во вкладке «Вход».", size=13, color=ft.Colors.OUTLINE),
          )
      )
      return

    avgs = []
    for item in state["subject_marks"]:
      subj = item.get("subject_name", "Предмет")
      periods = item.get("periods") or []
      valid_periods = [p for p in periods if isinstance(p, dict) and (p.get("marks") or p.get("value"))]
      if not valid_periods:
        continue

      period_blocks = []
      for p in valid_periods:
        p_title = p.get("title", "Триместр")
        raw_avg = p.get("avg_five") or p.get("value") or ""
        try:
          avgs.append(float(str(raw_avg).replace(",", ".")))
        except Exception:
          pass
        trend_ru = format_trend_ru(p.get("dynamic", ""))
        marks = p.get("marks") or []
        chips = [
            build_grade_chip(m.get("value", ""), m.get("weight", 1))
            for m in marks
            if isinstance(m, dict)
        ]

        period_blocks.append(
            ft.Column(
                spacing=4,
                controls=[
                    ft.Row(
                        alignment=ft.MainAxisAlignment.SPACE_BETWEEN,
                        controls=[
                            ft.Text(p_title, size=11, color=ft.Colors.OUTLINE),
                            ft.Text(f"Ср. балл: {raw_avg} ({trend_ru})", size=11, weight=ft.FontWeight.BOLD),
                        ],
                    ),
                    ft.Row(wrap=True, spacing=5, run_spacing=5, controls=chips),
                ],
            )
        )

      grades_col.controls.append(
          ft.Container(
              padding=12,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Column(
                  spacing=8,
                  controls=[
                      ft.Text(subj, size=14, weight=ft.FontWeight.BOLD),
                      *period_blocks,
                  ],
              ),
          )
      )

    if avgs:
      gpa_label.value = f"Общий ср. балл: {round(sum(avgs) / len(avgs), 2)}"

  def request_study_plan(e):
    summary = build_marks_summary_text()
    prompt = (
        f"{summary}\n\n"
        "Составь краткий и конкретный план по учёбе на ближайшие 2 недели: "
        "какие предметы исправить в первую очередь и сколько четвёрок/пятёрок нужно."
    )
    ask_ai_async(prompt, "Учебный план")

  grades_view = ft.Column(
      scroll=ft.ScrollMode.AUTO,
      expand=True,
      spacing=10,
      controls=[
          ft.Container(
              padding=12,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Column(
                  spacing=8,
                  controls=[
                      gpa_label,
                      ft.Row(
                          spacing=8,
                          controls=[
                              ft.FilledTonalButton(
                                  content=ft.Text("План от ИИ", size=12),
                                  icon=ft.Icons.PSYCHOLOGY,
                                  on_click=request_study_plan,
                              ),
                              ft.OutlinedButton(
                                  content=ft.Text("Копировать сводку", size=12),
                                  icon=ft.Icons.COPY,
                                  on_click=lambda e: do_copy(build_marks_summary_text(), "Сводка оценок скопирована!"),
                              ),
                          ],
                      ),
                  ],
              ),
          ),
          grades_col,
      ],
  )

  # --- ВКЛАДКА 4: ВХОД И НАСТРОЙКИ ---
  token_field = ft.TextField(
      label="Токен МЭШ (aupd_token)",
      value=load_saved(TOKEN_FILE),
      password=True,
      can_reveal_password=True,
      dense=True,
  )
  gemini_field = ft.TextField(
      label="API-ключ Gemini",
      value=load_saved(GEMINI_KEY_FILE),
      password=True,
      can_reveal_password=True,
      dense=True,
  )
  proxy_field = ft.TextField(
      label="Прокси для Gemini (http://ip:port)",
      value=load_saved(PROXY_FILE),
      dense=True,
  )
  auth_status = ft.Text("Статус: не авторизован", size=12, color=ft.Colors.OUTLINE)

  def on_find_proxy(e):
    auth_status.value = "⏳ Ищем живой прокси США/Европы..."
    page.update()

    def worker():
      found = find_working_proxy()
      if found:
        proxy_field.value = found
        save_to_file(PROXY_FILE, found)
        if gemini_field.value.strip():
          state["gemini"] = GeminiDirectClient(gemini_field.value.strip(), found)
        auth_status.value = f"✅ Найден прокси: {found}"
      else:
        auth_status.value = "⚠️ Прокси не ответили, используйте кнопку «Копировать»."
      page.update()

    threading.Thread(target=worker, daemon=True).start()

  def on_clear_proxy(e):
    proxy_field.value = ""
    save_to_file(PROXY_FILE, "")
    if gemini_field.value.strip():
      state["gemini"] = GeminiDirectClient(gemini_field.value.strip(), "")
    auth_status.value = "Прокси очищен."
    page.update()

  def on_login_click(e=None):
    tok = token_field.value.strip()
    gem = gemini_field.value.strip()
    prx = proxy_field.value.strip()

    if not tok:
      show_snack("Вставьте токен МЭШ!", is_error=True)
      return

    save_to_file(TOKEN_FILE, tok)
    save_to_file(GEMINI_KEY_FILE, gem)
    save_to_file(PROXY_FILE, prx)

    if gem:
      state["gemini"] = GeminiDirectClient(gem, prx)

    auth_status.value = "⏳ Загружаем дневник..."
    page.update()

    try:
      mesh = MeshClient(tok)
      mesh.login_and_load_profile()
      state["mesh"] = mesh
      student_name_txt.value = mesh.student_name
      student_sub_txt.value = f"МЭШ Дневник {mesh.class_name}".strip()

      load_week_data()
      state["birthdays"] = mesh.get_classmates_birthdays()
      state["homeworks"] = mesh.get_homeworks()
      state["subject_marks"] = mesh.get_subject_marks()

      render_week_strip()
      render_birthdays()
      render_day_lessons()
      render_homeworks()
      render_grades()

      auth_status.value = f"✅ Вход выполнен: {mesh.student_name}"
      show_snack("Дневник успешно обновлён!")
    except Exception as ex:
      auth_status.value = f"❌ Ошибка: {ex}"
      show_snack(f"Ошибка: {ex}", is_error=True)
    page.update()

  auth_view = ft.Column(
      scroll=ft.ScrollMode.AUTO,
      expand=True,
      spacing=10,
      controls=[
          ft.Container(
              padding=14,
              border_radius=14,
              bgcolor=ft.Colors.SURFACE_CONTAINER,
              content=ft.Column(
                  spacing=10,
                  controls=[
                      ft.Text("Настройки аккаунта и ИИ", size=15, weight=ft.FontWeight.BOLD),
                      auth_status,
                      token_field,
                      gemini_field,
                      proxy_field,
                      ft.Row(
                          spacing=8,
                          controls=[
                              ft.OutlinedButton(
                                  content=ft.Text("Найти прокси", size=11),
                                  icon=ft.Icons.SEARCH,
                                  on_click=on_find_proxy,
                              ),
                              ft.OutlinedButton(
                                  content=ft.Text("Без прокси", size=11),
                                  on_click=on_clear_proxy,
                              ),
                              ft.OutlinedButton(
                                  content=ft.Text("Аватарка", size=11),
                                  icon=ft.Icons.IMAGE,
                                  on_click=on_change_avatar,
                              ),
                          ],
                      ),
                      ft.FilledButton(
                          content=ft.Text("Сохранить и обновить дневник"),
                          icon=ft.Icons.LOGIN,
                          on_click=on_login_click,
                      ),
                  ],
              ),
          ),
      ],
  )

  # --- ОСНОВНОЙ КОНТЕЙНЕР И НАВИГАЦИЯ ---
  tab_container = ft.Container(content=lessons_view, expand=True)

  def on_nav(e):
    idx = e.control.selected_index
    if idx == 0:
      tab_container.content = lessons_view
    elif idx == 1:
      tab_container.content = hw_view
    elif idx == 2:
      tab_container.content = grades_view
    else:
      tab_container.content = auth_view
    page.update()

  page.navigation_bar = ft.NavigationBar(
      selected_index=0,
      on_change=on_nav,
      destinations=[
          ft.NavigationBarDestination(icon=ft.Icons.CALENDAR_TODAY_OUTLINED, selected_icon=ft.Icons.CALENDAR_TODAY, label="Уроки"),
          ft.NavigationBarDestination(icon=ft.Icons.ASSIGNMENT_OUTLINED, selected_icon=ft.Icons.ASSIGNMENT, label="Задания"),
          ft.NavigationBarDestination(icon=ft.Icons.GRADE_OUTLINED, selected_icon=ft.Icons.GRADE, label="Оценки"),
          ft.NavigationBarDestination(icon=ft.Icons.PERSON_OUTLINE, selected_icon=ft.Icons.PERSON, label="Вход"),
      ],
  )

  render_week_strip()
  render_birthdays()
  render_day_lessons()
  render_homeworks()
  render_grades()

  page.add(
      ft.Column(
          expand=True,
          spacing=0,
          controls=[
              header_bar,
              ft.Container(
                  expand=True,
                  padding=ft.Padding.symmetric(horizontal=14, vertical=10),
                  content=ft.Column(
                      expand=True,
                      spacing=10,
                      controls=[ai_card, tab_container],
                  ),
              ),
          ],
      )
  )

  if token_field.value:
    on_login_click(None)


if __name__ == "__main__":
  ft.run(main)
