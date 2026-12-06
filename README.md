# FTTC PROF DEV HUB

Платформа профессионального развития преподавателей иностранных языков ИТМО. В первом пилоте преподаватель ведёт годовой ИПР, выбирает возможности из двух каталогов и знакомится с проектами коллег на общей доске. На встрече 1-на-1 руководитель сравнивает план и факт и фиксирует договорённости.

Текущие [задачи MVP](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/milestone/1) и [порядок их реализации](docs/architecture/delivery.md) учитывают встречу с ИТМО 3 декабря 2026 года. [Архитектура и дорожная карта](docs/FTTC_PROF_DEV_HUB_Architecture_and_Roadmap.md) связывают первый пилот с полной платформой.

[Архитектурная приёмка](docs/architecture/acceptance.md) · [Требования ИТМО и расхождения](docs/architecture/requirements-trace.md) · [План команды](docs/architecture/delivery.md) · [Backlog по требованиям](docs/architecture/backlog.md).

## Локальный запуск

Нужны Git, Python 3.13 с `venv` и `pip`, доступ к PyPI при установке и современный браузер с JavaScript. В CI используется Python 3.13.18. Для локального кабинета достаточно свободного порта 8000.

```shell
git clone https://github.com/Dtsyp/FTTC-PROF-DEV-HUB.git
cd FTTC-PROF-DEV-HUB
```

**Windows, PowerShell**

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app
```

**Linux, WSL и macOS**

```bash
python3.13 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python -m app
```

Откройте [локальный кабинет](http://127.0.0.1:8000/). Страница сама запрашивает [`GET /api/health`](http://127.0.0.1:8000/api/health). При успехе видны «FastAPI доступен», HTTP 200 и полученный JSON `{"status":"ok"}`.

Чтобы проверить отказ, оставьте вкладку открытой, остановите сервер через `Ctrl+C` и нажмите «Проверить ещё раз». Появится «Нет ответа от FastAPI», прежний ответ исчезнет. Страница также повторяет запрос через 10 секунд после каждой проверки и ждёт ответ до 5 секунд. Снова запустите сервер и повторите проверку в той же вкладке.

Команда запуска читает [local.example.toml](local.example.toml) с адресом `127.0.0.1:8000`. Если порт занят, скопируйте файл в `local.toml`, измените `port` и передайте путь последним аргументом команды запуска (`-m app local.toml`). Откройте страницу на выбранном порту.

### Браузерный тест из CI

Оставьте приложение запущенным с настройками из примера. Во втором терминале из корня репозитория выполните команды ниже. В PowerShell вместо `.venv/bin/python` используйте `.\.venv\Scripts\python.exe`.

```bash
.venv/bin/python -m pip install -r tests/web/requirements.txt
.venv/bin/python -m playwright install --only-shell chromium
.venv/bin/python -m unittest discover -s tests/web -v
```

Для чистой Linux-системы с недостающими системными библиотеками используйте `playwright install --with-deps --only-shell chromium` через тот же интерпретатор. Тест открывает страницу в Chromium, проверяет ответ работающего FastAPI, потерю связи, повторное подключение и обработку ошибочных ответов.

## Дизайн

Макеты каталогов и модерации лежат в [Figma](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq). Правки обсуждаем комментариями прямо на нужном экране.

- **Преподаватель** видит только опубликованные карточки. Он ищет возможности по названию, фильтрует их по типу, треку и датам, открывает карточку со всеми полями и сроками и отмечает «Интересно» или «Запланировать». Экраны: [каталог](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=3-2) · [внутренняя карточка](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=3-175) · [внешнее мероприятие](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=4-60).
- **Модератору** доступна очередь карточек с полнотой и причинами. Он дополняет неизвестные поля с указанием основания, выбирает вариант при конфликте источников и видит карточки, которые ждут решения о применимости поля (#24). Пока у карточки есть причины, передать её на публикацию нельзя. Экраны: [очередь](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=4-236) · [неполная карточка](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=5-120) · [конфликт источников](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=6-151) · [неприменимое поле](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=7-182).

## Как начать работу над задачей

1. Выбери задачу в [GitHub Issues](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues). Порядок работы с задачами, ветками и PR описан в [CONTRIBUTING.md](CONTRIBUTING.md).
2. Открой корень рабочей копии в привычном редакторе или AI-инструменте. Командные [правила работы агента](AGENTS.md) уже в репозитории. Модель, skills и способ делегирования каждый выбирает сам.
3. Можно начать с одной фразы, подставив номер своей задачи:

   > Прочитай AGENTS.md в корне и возьми задачу #42.

   Если агенту недоступна Issue, вставь её текст. Для обычного поручения достаточно описать проблему своими словами.
