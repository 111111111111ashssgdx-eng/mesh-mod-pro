# МЭШ Expressive — Flet 1.x

## Установка

```bash
python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt
```

## Запуск

```bash
python main.py
```

## Важная настройка API МЭШ

В присланном исходнике URL МЭШ отсутствовали: вместо конкретных API-путей стояло
`https://mos.ru`, к которому просто дописывался ID. Такой адрес не является
корректным API endpoint, поэтому восстановить рабочие пути из этого фрагмента
невозможно.

Перед запуском задайте реальные URL через переменные окружения:

- `MESH_PROFILE_URL` — профиль; без шаблонных параметров.
- `MESH_SCHEDULE_URL` — расписание; поддерживает `{student_id}` и `{date}`.
- `MESH_HOMEWORK_URL` — домашние задания; поддерживает `{student_id}`,
  `{from_date}`, `{to_date}`.
- `MESH_MARKS_URL` — оценки; поддерживает `{student_id}`.

Пример шаблонов (это НЕ реальные адреса МЭШ):

```text
MESH_PROFILE_URL=https://your-api.example/profile
MESH_SCHEDULE_URL=https://your-api.example/students/{student_id}/schedule?date={date}
MESH_HOMEWORK_URL=https://your-api.example/students/{student_id}/homeworks?from={from_date}&to={to_date}
MESH_MARKS_URL=https://your-api.example/students/{student_id}/marks
```

Не публикуйте токен МЭШ или ключ Gemini и не вставляйте их в исходный код.

## Что изменено для Flet 1.x

- `ft.run(main, ...)` вместо удалённого `ft.app(target=...)`.
- `ft.SharedPreferences` вместо удалённого `page.client_storage`.
- `ft.Clipboard` вместо `page.set_clipboard`.
- Асинхронные HTTP-запросы через `httpx.AsyncClient`.
- Фоновые задачи UI через `page.run_task` и `asyncio`.
- Правильный URL Gemini `generativelanguage.googleapis.com/v1beta`.
- Отдельная обработка ошибок профиля, расписания, ДЗ и оценок.

Примечание: это миграция интерфейса и HTTP-слоя. Реальная интеграция МЭШ
заработает только после подстановки используемых вами действительных API URL.
