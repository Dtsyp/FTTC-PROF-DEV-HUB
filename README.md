# FTTC PROF DEV HUB

Кабинет профессионального развития преподавателей иностранных языков ИТМО. Преподаватель ведёт годовой индивидуальный план развития (ИПР), планирует участие в мероприятиях и отмечает результаты. Руководитель сравнивает план с фактом и сохраняет договорённости по встречам 1-на-1.

[Запуск для сотрудников и управление доступом](docs/staff-access.md)

## Локальный запуск

Понадобятся Python 3.13, Node.js 24 с npm и Docker с Compose v2. Выполняйте команды из корня репозитория.

1. Скопируйте `.env.example` в `.env` и установите в нём `FTTC_DB_NAME=fttc_test`. Это база для примера с тестовыми профилями.
2. Запустите PostgreSQL 17. По умолчанию база занимает порт 55432. Если он занят, измените `FTTC_DB_PORT` в `.env` перед запуском.

   ```sh
   docker compose -p fttc-demo up -d --wait db
   ```

3. Установите зависимости, соберите клиент и запустите кабинет командами для своей оболочки.

   **Windows PowerShell 5.1**

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   npm.cmd --prefix frontend ci
   npm.cmd --prefix frontend run build
   .\.venv\Scripts\python.exe -m alembic upgrade head
   .\.venv\Scripts\python.exe -m app.meeting_fixtures local-login.example.toml prepare
   .\.venv\Scripts\python.exe -m app local-login.example.toml
   ```

   **WSL / bash / zsh**

   ```sh
   python3.13 -m venv .venv
   .venv/bin/python -m pip install -r requirements.txt
   npm --prefix frontend ci
   npm --prefix frontend run build
   .venv/bin/python -m alembic upgrade head
   .venv/bin/python -m app.meeting_fixtures local-login.example.toml prepare
   .venv/bin/python -m app local-login.example.toml
   ```

4. Откройте [кабинет](http://127.0.0.1:8000/). Кнопки «Войти как преподаватель» и «Войти как руководитель» открывают кабинеты с тестовыми данными.

Для расширенной проверки используйте [связанный синтетический набор](docs/demo/README.md):
20 профилей, ИПР за разные годы, проекты, заявки и встречи. Его загрузка заменяет
подготовку примера командой `app.meeting_fixtures` на шаге 3; порядок описан в инструкции.

Для остановки нажмите `Ctrl+C` и выполните `docker compose -p fttc-demo down`. Данные останутся в томе. Для следующего запуска достаточно снова поднять базу и выполнить последнюю команду для своей оболочки.

## Автономный прототип

После установки зависимостей клиента выполните `npm --prefix frontend run build:preview` и откройте `frontend/dist/FTTC-Cabinet.html` в браузере. Переключатель вверху меняет профиль. Попробуйте отметить результат в ИПР, затем откройте «План и факт» у руководителя. Данные синтетические, перезагрузка сбрасывает изменения. Сервер и БД для этого режима не нужны.

## Разработка

[Как внести изменения](CONTRIBUTING.md) · [Архитектура и дорожная карта](docs/FTTC_PROF_DEV_HUB_Architecture_and_Roadmap.md) · [Принятые решения](docs/adr/) · [План разработки](docs/architecture/delivery.md)

## Дизайн

- Кабинет преподавателя в Figma — [каталог](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=3-2), [внутренняя карточка](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=3-175), [внешнее мероприятие](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=4-60).
- Модерация в Figma — [очередь](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=4-236), [неполная карточка](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=5-120), [конфликт источников](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=6-151), [неприменимое поле](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=7-182).
