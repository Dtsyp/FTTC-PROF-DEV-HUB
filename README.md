# FTTC PROF DEV HUB

Платформа профессионального развития преподавателей иностранных языков ИТМО. В первом пилоте преподаватель ведёт годовой ИПР, выбирает возможности из двух каталогов и знакомится с проектами коллег на общей доске. На встрече 1-на-1 руководитель сравнивает план и факт и фиксирует договорённости.

Текущие [задачи MVP](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/milestone/1) и [порядок их реализации](docs/architecture/delivery.md) учитывают встречу с ИТМО 3 декабря 2026 года. [Архитектура и дорожная карта](docs/FTTC_PROF_DEV_HUB_Architecture_and_Roadmap.md) связывают первый пилот с полной платформой.

[Архитектурная приёмка](docs/architecture/acceptance.md) · [Требования ИТМО и расхождения](docs/architecture/requirements-trace.md) · [План команды](docs/architecture/delivery.md) · [Backlog по требованиям](docs/architecture/backlog.md).

## Локальный запуск

Нужны Git, Python 3.13 с `venv` и `pip`, доступ к PyPI при установке и современный браузер с JavaScript. В CI используется Python 3.13.18. Для проверки связи с FastAPI достаточно свободного порта 8000. Для [входа под двумя профилями](#вход-под-двумя-тестовыми-профилями) нужны также PostgreSQL 17 и Docker Compose v2.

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

### Локальная PostgreSQL и миграции

Понадобятся Docker с Compose v2 (команда `docker compose up --wait`), свободный порт 55432 и виртуальное окружение из раздела выше. Выполняйте команды из корня репозитория. В новом терминале активируйте окружение и один раз скопируйте настройки:

| Терминал | Активация | Первичная настройка |
| --- | --- | --- |
| PowerShell | `.\.venv\Scripts\Activate.ps1` | `Copy-Item .env.example .env` |
| Bash / zsh | `source .venv/bin/activate` | `cp .env.example .env` |

`compose.yaml` запускает PostgreSQL 17.12 на `127.0.0.1`. На новом томе образ создаёт пустую БД и выполняет [инициализацию ролей](db/init.sql). Пример содержит синтетические пароли для локальной разработки. Настройки берутся из `.env`, переменные окружения имеют приоритет. Если порт занят, поменяйте `FTTC_DB_PORT` в `.env` до запуска.

```shell
docker compose up -d --wait db
python -m alembic upgrade head
python -m alembic current --check-heads
docker compose exec db psql -X -h 127.0.0.1 -U fttc_app -d fttc -W -c "SELECT current_database(), current_user"
```

Введите значение `FTTC_APP_PASSWORD` из `.env`. Для настроек примера последняя команда выводит `fttc | fttc_app`. При изменении имени БД передайте его в `-d`.

| Подключение | Какие операции выполняет |
| --- | --- |
| `postgres` | Образ PostgreSQL создаёт БД и роли при первом старте тома. |
| `fttc_migrator` | Alembic создаёт объекты в схеме `hub` и хранит текущую ревизию в `public.alembic_version`. |
| `fttc_app` | Прикладной код подключается через `create_engine(database_url("fttc_app"))` из SQLAlchemy и [app.database](app/database.py). Роль получает `USAGE` на `hub` и права на отдельные объекты по мере появления модулей. |

Остановка с сохранением данных — `docker compose down`. Повторите `up` и `upgrade head`, чтобы продолжить работу. Инициализация ролей выполняется только на пустом томе. Для существующего тома смена пароля требует сменить его в PostgreSQL и обновить `.env`. При ошибке начальной инициализации проверьте `docker compose logs db`. Если том содержит ценные данные, сохраните его для восстановления.

**Следующая миграция модуля.** При актуальной локальной базе создайте ревизию:

```shell
python -m alembic revision -m "add module table"
```

Откройте новый файл в `migrations/versions/` и проверьте `down_revision`. В `upgrade()` создайте свою таблицу через `op.create_table(..., schema="hub")`. В той же ревизии выдайте приложению только нужные права, например `GRANT SELECT, INSERT ON hub.<таблица> TO fttc_app`. Для отдельной последовательности, где приложение вызывает `nextval`, выдайте `USAGE`. В `downgrade()` опишите обратные операции с явной схемой. Выполните `python -m alembic upgrade head` и `python -m alembic current --check-heads`, проверьте операцию модуля под `fttc_app` и включите файл ревизии в PR.

**Интеграционная проверка на пустой БД.** В отдельном терминале активируйте то же окружение. Используйте отдельный проект Compose, имя базы и порт. Следующие значения изолируют тест от рабочего тома:

| Терминал | Команда |
| --- | --- |
| PowerShell | `$env:COMPOSE_PROJECT_NAME="fttc-db-test"; $env:FTTC_DB_NAME="fttc_test"; $env:FTTC_DB_PORT="55433"` |
| Bash / zsh | `export COMPOSE_PROJECT_NAME=fttc-db-test FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55433` |

```shell
docker compose up -d --wait db
python -m unittest discover -s tests/database -v
docker compose down -v
```

Последняя команда удаляет том **тестового проекта**. Для нового прогона нужен пустой том. Тест применяет миграции, записывает строку от имени приложения, повторяет обновление и читает ту же строку. Также он проверяет отказ PostgreSQL с кодом `42501` при попытках изменить таблицу и удалить запись Alembic. Закройте тестовый терминал перед возвратом к рабочей БД.

### Вход под двумя тестовыми профилями

Из корня чистой копии создайте и активируйте Python-окружение, установите `requirements.txt` и скопируйте `.env.example` в `.env`, как описано выше. Если кабинет уже работает на 8000, остановите его через Ctrl+C. Затем выполните:

```shell
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.seed local-login.example.toml
python -m app local-login.example.toml
```

1. В обычном окне откройте [кабинет](http://127.0.0.1:8000/) и нажмите «Войти как преподаватель».
2. В приватном окне откройте тот же адрес и нажмите «Войти как руководитель». В обычном окне профиль содержит `SYN-PROFILE-A`, в приватном — `SYN-PROFILE-SUP-A`. [Ответ FastAPI для текущего окна](http://127.0.0.1:8000/api/me) содержит ID, имя и роли его пользователя.
3. В обычном окне нажмите «Выйти». Обновите `/api/me` в обоих окнах. В первом FastAPI вернёт 401, во втором останется профиль руководителя. Автотест ниже также повторяет запрос с копией cookie, сделанной **до** выхода.

Повторный `app.seed` сохраняет локальные UUID и текущую активность пользователей. Подготовка использует `fttc_migrator`, HTTP-запросы — `fttc_app`. Поверх `0001_hub` ревизия `0002_sessions` создаёт таблицы профилей и сессий. Срок сессии — 8 часов. В БД хранится SHA-256 от случайного токена. После выхода строка сессии удаляется.

**Конфигурация пилота.** Запуск `python -m app` использует `local.example.toml` с режимом `pilot`. Тестовый маршрут входа в этом режиме отсутствует, а `/api/me` возвращает 401 даже с действующей локальной cookie. Способ входа реальных пользователей ожидает согласования по [ADR-0003](docs/adr/0003-pilot-environment.md) и проверки в [#57](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/57). Режим `local-synthetic` предназначен только для запуска на `127.0.0.1` без публикации через прокси или туннель.

**Проверка сессий из CI.** В отдельном тестовом терминале задайте `fttc-db-test`, `fttc_test` и порт 55433, как в разделе о миграциях. На пустом тестовом томе выполните:

```shell
docker compose up -d --wait db
python -m pip install -r tests/web/requirements.txt
python -m playwright install --only-shell chromium
python -m unittest discover -s tests/database -v
python -m unittest discover -s tests/auth -v
docker compose down -v
```

Тесты сессий сами запускают кабинеты на портах 18029 и 18030 с общей тестовой БД. Они проверяют выход с повтором прежней cookie, одновременный доступ второго пользователя, деактивацию, срок действия и прямой POST тестового входа в пилотном режиме.

### Объектный доступ на тестовой БД

Выполняйте из корня чистой копии. Понадобятся PostgreSQL 17 через Docker Compose v2, Python 3.13, свободные порты 55433 и 8000. Для демонстрации выделен отдельный проект Compose `fttc-access-31` с базой `fttc_test`. При повторе используйте ту же копию и терминал.

**Windows PowerShell 5.1.** Если команда `py` отсутствует, а Python 3.13 доступен как `python`, используйте `python -m venv .venv` в первой строке.

```powershell
py -3.13 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
$env:COMPOSE_PROJECT_NAME = 'fttc-access-31'
$env:FTTC_DB_NAME = 'fttc_test'
$env:FTTC_DB_PORT = '55433'
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.access_fixtures local-login.example.toml reset
$api = Start-Process -FilePath .\.venv\Scripts\python.exe -ArgumentList '-m','app','local-login.example.toml' -PassThru
```

**WSL/zsh.**

```zsh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
export COMPOSE_PROJECT_NAME=fttc-access-31 FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55433
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.access_fixtures local-login.example.toml reset
python -m app local-login.example.toml &
api_pid=$!
```

**Отзыв доступа в открытой сессии.**

1. В [кабинете](http://127.0.0.1:8000/) войдите как руководитель. В двух вкладках того же окна вставьте адреса непосредственно в адресную строку: `http://127.0.0.1:8000/api/employees` и `http://127.0.0.1:8000/api/meeting-comments/00000031-0000-4000-8000-000000000002`. При переходе по ссылке с GitHub браузер с cookie `SameSite=Strict` может вернуть 401. В списке есть `SYN-PROFILE-A`, в комментарии — `SYN-COMMENT-ARCHIVE`.
2. В том же терминале передайте сотрудника второму руководителю. В Windows PowerShell 5.1 выполните `.\.venv\Scripts\python.exe -m app.access_fixtures local-login.example.toml transfer`. В WSL/zsh — `python -m app.access_fixtures local-login.example.toml transfer`.
3. Обновите обе вкладки. Список вернёт `{"items":[],"total":0}`, архивная ссылка — HTTP 404. Введите `http://127.0.0.1:8000/api/me` в адресную строку. Собственный профиль по-прежнему возвращает HTTP 200 и `SYN-PROFILE-SUP-A`.

Для проверки второго руководителя в WSL/zsh после этих шагов используйте отдельную cookie. Первый запрос к архиву даст 404, запрос после выдачи допуска — 200.

```zsh
jar=$(mktemp)
api=http://127.0.0.1:8000/api
curl -fsS -c "$jar" -H 'Content-Type: application/json' -H 'X-FTTC-Action: session' \
  -d '{"account":"supervisor-b"}' "$api/auth/local-login"
curl -fsS -b "$jar" "$api/employees"
archive="$api/meeting-comments/00000031-0000-4000-8000-000000000002"
curl -sS -b "$jar" -w '\nHTTP %{http_code}\n' "$archive"
python -m app.access_fixtures local-login.example.toml grant-archive
curl -sS -b "$jar" -w '\nHTTP %{http_code}\n' "$archive"
rm "$jar"
```

`app.seed` добавляет недостающие тестовые профили и сохраняет UUID, активность, сессии и выданные права. Команда `app.access_fixtures ... reset` явно возвращает демонстрационные объекты и права в исходное состояние внутри `fttc_test`. `transfer` меняет только назначение, `grant-archive` даёт второму руководителю допуск на архивную встречу, `unpublish` снимает тестовый проект с публикации. Команды подготовки используют `fttc_migrator`, приложение — `fttc_app`. Маршруты входа в дополнительные профили работают только с конфигурацией `local-synthetic`.

Полный набор проверок запускается на подготовленной БД. В **WSL/zsh** выполните `python -m pip install -r tests/web/requirements.txt`, затем `python -m unittest discover -s tests/access -v`. В **Windows PowerShell 5.1** для обеих команд используйте `.\.venv\Scripts\python.exe` вместо `python`. Тест поднимает FastAPI на портах 18031 и 18032, проверяет также свой и чужой ИПР, снятие публикации и изменение карточки с правом редактора и после его отзыва.

Чтобы остановить демонстрацию с сохранением данных, в **Windows PowerShell 5.1** выполните `Stop-Process -Id $api.Id`, в **WSL/zsh** — `kill "$api_pid"`. Затем в том же терминале выполните `docker compose down`.

### Доска проектов

Для запуска из чистой копии нужны Python 3.13, Node.js 24 LTS с npm, Docker Compose v2 и свободные порты 55435 и 8000. Выполните команды из корня репозитория. Для приёмки PR до слияния выберите ветку `feature/35-project-board`. Проект Compose `fttc-projects-35` хранит данные доски в собственном томе.

**Windows PowerShell 5.1**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
$env:COMPOSE_PROJECT_NAME = 'fttc-projects-35'
$env:FTTC_DB_NAME = 'fttc_test'
$env:FTTC_DB_PORT = '55435'
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.seed local-login.example.toml
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m app local-login.example.toml
```

**WSL / zsh**

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
export COMPOSE_PROJECT_NAME=fttc-projects-35 FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55435
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.seed local-login.example.toml
npm --prefix frontend ci
npm --prefix frontend run build
python -m app local-login.example.toml
```

1. Откройте [кабинет](http://127.0.0.1:8000/), нажмите «Войти как преподаватель» и проверьте имя «Преподаватель А». Через «Доска проектов» → «Создать проект» введите название, описание и ссылку, например `https://example.org/?contact=teacher-a`. Сохраните черновик, скопируйте адрес карточки, отредактируйте её. Черновик также доступен через «Мои проекты».
2. В приватном окне войдите под профилем преподавателя Б. До публикации доска не содержит проект, а по скопированной ссылке отображается «Проект недоступен». Опубликуйте проект в окне А. В окне Б обновите доску, откройте карточку и нажмите «Связаться с автором». Ссылка откроется в новой вкладке.
3. Оставьте карточку открытой у Б. У А нажмите «Снять с публикации». У Б нажмите «Обновить» на карточке и вернитесь на доску. Название, описание и контакт исчезнут. У А карточка остаётся доступной по прежнему адресу. Измените и опубликуйте её ещё раз, затем обновите страницу у Б.
4. Если две формы автора открыты одновременно, сохранение устаревшей версии покажет конфликт и оставит введённый текст для сравнения. Для завершения работы нажмите Ctrl+C и выполните `docker compose down` из того же терминала. Том сохранится для следующего запуска.

При переходе с #31 прежние UUID, автор, название и публикация сохраняются. Карточка с неизвестными описанием и контактом показывает это явно. Автор может дополнить оба поля одним сохранением или снять проект с публикации и заполнить черновик в несколько шагов. Для повторной публикации нужны все поля.

### Встречи 1-на-1 и сравнение плана с фактом

Из корня чистой копии выполните команды для своей оболочки. Понадобятся Python 3.13, Node.js 24 с npm, Docker Compose v2 и свободные порты 8000 и 55450. Проект Compose `fttc-meetings-50` хранит синтетические данные в отдельном томе. Для обновления существующей тестовой БД сохраните её `.env`, имя проекта и порт. Миграции и подготовка примера выполняются под `fttc_migrator`, сервер использует `fttc_app`.

**Windows PowerShell 5.1**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
$env:COMPOSE_PROJECT_NAME = 'fttc-meetings-50'
$env:FTTC_DB_NAME = 'fttc_test'
$env:FTTC_DB_PORT = '55450'
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.meeting_fixtures local-login.example.toml prepare
npm.cmd --prefix frontend ci
.\.venv\Scripts\python.exe -m app.generate_types
npm.cmd --prefix frontend run build
$api = Start-Process -FilePath .\.venv\Scripts\python.exe -ArgumentList '-m','app','local-login.example.toml' -PassThru
```

**WSL / zsh**

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
export COMPOSE_PROJECT_NAME=fttc-meetings-50 FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55450
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.meeting_fixtures local-login.example.toml prepare
npm --prefix frontend ci
python -m app.generate_types
npm --prefix frontend run build
python -m app local-login.example.toml &
api_pid=$!
```

1. В [кабинете](http://127.0.0.1:8000/) войдите как руководитель А. Откройте встречи 1-на-1, выберите «Преподаватель А» и 2025/2026. На одном экране видны «Практикум по обратной связи» с ручным результатом «Подготовлена рубрика для устных ответов» и «Семинар по формирующему оцениванию» с отметкой преподавателя.
2. В приватном окне войдите как преподаватель А. В разделе «Моё участие» откройте семинар и нажмите «Снять отметку участия». Обновите сравнение в окне руководителя. У семинара осталась одна плановая строка и срок 03.06.2026, ручной результат практикума сохранился. Редактор может исправить или снять с публикации карточку семинара. Преподаватель по-прежнему откроет её сохранённую версию через «Моё участие».
3. В окне руководителя создайте встречу на 15.06.2026. Заполните договорённости и служебный комментарий двумя разными синтетическими текстами. После сохранения нажмите «Повторить отправку». В истории останется одна запись. Откройте её и сохраните ссылку. Создайте вторую встречу с другим комментарием, чтобы проверить границу допуска.
4. В окне преподавателя откройте следующий год, указав 2026 в поле «Год начала». В новом ИПР выбран только Learning, список активностей пуст. Руководитель А после выхода и повторного входа выбирает 2026/2027 и открывает историю сотрудника. Прежние записи относятся к 2025/2026. Прежние встречи из #31, если они были до миграции, доступны своим читателям с пометками об отсутствующих данных.
5. Передайте преподавателя А руководителю Б командой из таблицы. Обновите открытую встречу в прежней сессии А. Ссылка закрывается. Войдите в кабинет как руководитель Б. ИПР преподавателя доступен, обе прежние встречи закрыты.
6. Выдайте Б право на первую встречу командой `grant`. В качестве UUID введите последнюю часть сохранённой ссылки `/meetings/{id}`. При повторном чтении у Б открывается только эта встреча, вторая ссылка остаётся закрытой. Преподаватель по ссылке не получает договорённости и служебный комментарий.

Команды ниже выполняются в терминале, из которого запущен сервер. Обычный повтор `prepare` сохраняет ручной результат, изменения каталога, текущее назначение и исправленную самоотметку. Для продолжения на следующий день достаточно поднять тот же проект Compose и запустить приложение.

| Действие | Windows PowerShell 5.1 | WSL / zsh |
| --- | --- | --- |
| Передать сотрудника | `.\.venv\Scripts\python.exe -m app.meeting_fixtures local-login.example.toml transfer` | `python -m app.meeting_fixtures local-login.example.toml transfer` |
| Прочитать UUID встречи из терминала | `$meetingId = Read-Host 'UUID встречи'` | `read -r meeting_id` |
| Выдать допуск на эту встречу | `.\.venv\Scripts\python.exe -m app.meeting_fixtures local-login.example.toml grant $meetingId` | `python -m app.meeting_fixtures local-login.example.toml grant "$meeting_id"` |
| Остановить сервер | `Stop-Process -Id $api.Id` | `kill "$api_pid"` |
| Остановить PostgreSQL с сохранением тома | `docker compose down` | `docker compose down` |

### Участие из каталога, годовой ИПР и портфолио

Для чистого запуска нужны Python 3.13, Node.js 22.12+ и Docker Compose v2. Команды выполняются из корня репозитория. Проект Compose `fttc-participation-46` хранит демонстрационные данные в отдельном томе. Для обновления прежней демонстрации используйте её имя проекта, порт и файл `.env`.

**Windows PowerShell 5.1**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
if (!(Test-Path .env)) { Copy-Item .env.example .env }
$env:COMPOSE_PROJECT_NAME = 'fttc-participation-46'
$env:FTTC_DB_NAME = 'fttc_test'
$env:FTTC_DB_PORT = '55446'
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.seed local-login.example.toml --grant-catalog-editor --sample-catalogs
npm.cmd --prefix frontend ci
.\.venv\Scripts\python.exe -m app.generate_types
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m app local-login.example.toml
```

**WSL / zsh**

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
test -f .env || cp .env.example .env
export COMPOSE_PROJECT_NAME=fttc-participation-46 FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55446
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.seed local-login.example.toml --grant-catalog-editor --sample-catalogs
npm --prefix frontend ci
python -m app.generate_types
npm --prefix frontend run build
python -m app local-login.example.toml
```

1. Войдите в [кабинет](http://127.0.0.1:8000/) как преподаватель А. Откройте нужный учебный год и сохраните хотя бы один дополнительный трек. Пример для форума — 2025/2026.
2. Откройте «Каталоги» → «Форум преподавателей языков». В разделе «Моё участие» выберите свой ИПР, трек и вид активности, укажите срок и нажмите «Запланировать». Ссылка на ИПР ведёт к одной плановой строке. Дата форума прошла, портфолио ещё пусто. Второй пример, «Лаборатория языковых практик», демонстрирует внутреннюю карточку без даты.
3. Откройте личную запись во второй вкладке. Нажмите «Отметить участие». В ИПР появится факт, в портфолио — одна запись с основанием «Отмечено преподавателем». Повтор того же запроса из второй вкладки сохраняет количество и версию. «Снять отметку участия» возвращает активность в план.
4. Под редактором в приватном окне измените название или даты форума и снимите карточку с публикации. Под А откройте «Моё участие» из кабинета. В личной записи видны исходное название, даты, источник и история. Снимите отметку и сравните ИПР и портфолио. У Б по адресу этой личной записи появится «Личная запись недоступна».
5. Остановите сервер через Ctrl+C. Команда `docker compose down` в том же терминале сохраняет том. Повторный `--sample-catalogs` оставляет редакторские изменения и статус публикации существующих примеров.

Для июньского сравнения `GET /api/plans/{plan_id}` возвращает в `activities` ручные и каталоговые строки с полями `source`, `marked` и `result`. Для каталога доступны также UUID карточки и версия отметки. Переход по `GET /api/plans/{plan_id}/activities/{id}` проверяет те же права владельца или действующего руководителя. Владелец читает сохранённую версию карточки и последовательность исправлений через `GET /api/participations/{id}`. В портфолио попадают только действующие самоотметки.

Приёмочный тест на отдельной синтетической БД `fttc_test` запускается командой `python -m unittest discover -s tests/participations -v` после миграции, сборки клиента, установки `tests/web/requirements.txt` и `python -m playwright install --only-shell chromium`. В PowerShell используйте `.\.venv\Scripts\python.exe` для этих команд.

### Каталоги пилота

Для сборки нужны Node.js 24 LTS и npm. Выполняйте команды из корня чистой копии. Ниже для каталогов выделены собственный проект Compose и порт 55436. В них можно оставлять свои синтетические карточки между запусками.

**Windows PowerShell 5.1** (команда `python` должна запускать Python 3.13, проверить можно через `python --version`).

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
$env:COMPOSE_PROJECT_NAME = 'fttc-catalogs-36'
$env:FTTC_DB_NAME = 'fttc_test'
$env:FTTC_DB_PORT = '55436'
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.seed local-login.example.toml --grant-catalog-editor
npm.cmd --prefix frontend ci
npm.cmd --prefix frontend run build
.\.venv\Scripts\python.exe -m app local-login.example.toml
```

**WSL / zsh**

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
export COMPOSE_PROJECT_NAME=fttc-catalogs-36 FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55436
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.seed local-login.example.toml --grant-catalog-editor
npm --prefix frontend ci
npm --prefix frontend run build
python -m app local-login.example.toml
```

1. Откройте [кабинет](http://127.0.0.1:8000/) и войдите как редактор. Перейдите в каталоги. Создайте внутреннюю возможность «Лаборатория обратной связи» и внешнее мероприятие «Форум языковых практик». Введите даты и ссылки на синтетические источники, например `https://training.example.invalid/lab` и `https://forum.example.invalid/annual`. Опубликуйте обе карточки, сохраните адреса.
2. В приватном окне войдите как преподаватель. Найдите обе карточки и откройте сохранённые ссылки. В каждой карточке видны дата или период и источник. Для неизвестной даты оставьте обе даты пустыми при вводе.
3. Под редактором перенесите форум на прошедшую дату. Обновите список преподавателя и откройте тот же URL. Затем снимите форум с публикации. У преподавателя он исчезнет из списка, а сохранённая ссылка закроется при повторном чтении. У редактора по этой ссылке останется форма исправления.
4. Вернитесь в кабинет по ссылке из каталога. Сессия и закладка `/?plan=<UUID>` работают по-прежнему. После остановки приложения выполните `docker compose down` в том же терминале, чтобы сохранить том.

Если два редактора открыли одну версию карточки, второе сохранение после чужой правки вернёт конфликт. Введённый текст остаётся в форме, редактор может сверить и загрузить актуальную версию.

Период включает день окончания. Для однодневного события достаточно даты начала. Граница дня определяется по Москве. Карточки из #31 сохраняют ID, название и выданные права редакторов. Изначально эти карточки видны редактору в черновиках. Для публикации он указывает вид каталога и источник. Обычная команда `app.seed` сохраняет текущие права, а флаг `--grant-catalog-editor` явно выдаёт право локальному тестовому редактору.

После изменения Pydantic-контракта запустите `python -m app.generate_types` из корня с активным Python-окружением и установленными зависимостями frontend. В PowerShell можно вызвать `.\.venv\Scripts\python.exe -m app.generate_types`. Включите изменения `frontend/src/schema.d.ts` в тот же PR. Для проверки каталога на отдельной БД `fttc_test` установите `tests/web/requirements.txt`, выполните `python -m playwright install --only-shell chromium`, соберите клиент и запустите `python -m unittest discover -s tests/catalogs -v`.

### Годовой ИПР преподавателя

Для демонстрации нужны Python 3.13, Docker Compose v2 и свободные порты 55434 и 8000. Выполните команды из корня чистой копии в отдельном терминале. Проект Compose `fttc-annual-33` создаёт свой том. Если веб-кабинет уже запущен на 8000, остановите его или задайте другой порт в копии `local-login.example.toml`.

**Windows PowerShell 5.1**

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
Copy-Item .env.example .env
$env:COMPOSE_PROJECT_NAME = 'fttc-annual-33'
$env:FTTC_DB_NAME = 'fttc_test'
$env:FTTC_DB_PORT = '55434'
docker compose up -d --wait db
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m app.access_fixtures local-login.example.toml reset
.\.venv\Scripts\python.exe -m app local-login.example.toml
```

Если Python 3.13 установлен через Windows Launcher, первая команда — `py -3.13 -m venv .venv`.

**WSL / zsh**

```sh
python3.13 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
export COMPOSE_PROJECT_NAME=fttc-annual-33 FTTC_DB_NAME=fttc_test FTTC_DB_PORT=55434
docker compose up -d --wait db
python -m alembic upgrade head
python -m app.access_fixtures local-login.example.toml reset
python -m app local-login.example.toml
```

1. В [кабинете](http://127.0.0.1:8000/) нажмите «Войти как преподаватель». Откройте 2026/2027, указав 2026 в поле «Год начала». В черновике выбран Learning. Отметьте один или несколько дополнительных треков и нажмите «Сохранить треки».
2. Добавьте обучение, мероприятие или работу над проектом с названием и сроком. В строке появится «Запланировано». Введите результат и нажмите «Отметить результат». Появится «Выполнено» с вашим текстом. Трек с активностью остаётся в плане при попытке снять его.
3. Выйдите и войдите снова. Откройте 2027/2028. В новом ИПР есть только Learning. Через «Архив» откройте 2026/2027 и проверьте прежний результат. Ссылка содержит прежний UUID. Повторное открытие года возвращает тот же ИПР.
4. В приватном окне войдите как руководитель. Назначенный сотрудник отображается по имени, его планы доступны для чтения. Для проверки передачи назначения используйте команду `transfer` из предыдущего раздела и обновите страницу прежнего руководителя.

Для остановки нажмите Ctrl+C, затем выполните `docker compose down` в том же терминале. Том демонстрации сохранится. Чтобы продолжить с теми же данными, достаточно снова поднять БД и запустить кабинет.

Ревизия `0004_annual_plans` сохраняет владельца, UUID и цель каждого ИПР из #31. Там год не записывался, поэтому старые записи доступны в архиве как «Год не указан». Год для нового ИПР преподаватель задаёт явно. Уникальное ограничение защищает пару «владелец + год» при одновременном открытии. Откат на #31 при наличии годовых планов останавливается до удаления данных. Подтверждённое название трека — Learning ([ADR-0004](docs/adr/0004-pilot-scope.md)). Остальные три названия в синтетическом кабинете временные, до сверки с Excel-шаблоном ИТМО.

Проверки CI для годовых ИПР запускаются на отдельной БД `fttc_test` после `tests/database`, `tests/auth` и `tests/access`. В окружении с зависимостями из `tests/web/requirements.txt` и установленным Chromium выполните `python -m unittest discover -s tests/plans -v`. В PowerShell можно вызвать тот же модуль через `.\.venv\Scripts\python.exe`.

### Браузерный тест из CI

Оставьте приложение запущенным с настройками из примера. Во втором терминале из корня репозитория выполните команды ниже. В PowerShell вместо `.venv/bin/python` используйте `.\.venv\Scripts\python.exe`.

```bash
.venv/bin/python -m pip install -r tests/web/requirements.txt
.venv/bin/python -m playwright install --only-shell chromium
.venv/bin/python -m unittest discover -s tests/web -v
```

Для чистой Linux-системы с недостающими системными библиотеками используйте `playwright install --with-deps --only-shell chromium` через тот же интерпретатор. Тест открывает страницу в Chromium, проверяет ответ работающего FastAPI, потерю связи, повторное подключение и обработку ошибочных ответов.

## Дизайн

Новые экраны кабинета разрабатываем на **React + TypeScript + Ant Design**. [Каталоги](#каталоги-пилота) и [доска проектов](#доска-проектов) работают на этом стеке. Вход, профиль и ИПР пока открываются в исходном кабинете. [ADR-0005. Стек фронтенда и перенос кабинета](docs/adr/0005-frontend-stack.md)

Макеты каталогов и модерации лежат в [Figma](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq). Правки обсуждаем комментариями прямо на нужном экране.

- **Преподаватель** видит только опубликованные карточки. Он ищет возможности по названию, фильтрует их по типу, треку и датам, открывает карточку со всеми полями и сроками и отмечает «Интересно» или «Запланировать». Экраны: [каталог](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=3-2) · [внутренняя карточка](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=3-175) · [внешнее мероприятие](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=4-60).
- **Модератору** доступна очередь карточек с полнотой и причинами. Он дополняет неизвестные поля с указанием основания, выбирает вариант при конфликте источников и видит карточки, которые ждут решения о применимости поля (#24). Пока у карточки есть причины, передать её на публикацию нельзя. Экраны: [очередь](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=4-236) · [неполная карточка](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=5-120) · [конфликт источников](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=6-151) · [неприменимое поле](https://www.figma.com/design/ZYipM6JfUBgHkcW3BOldMq?node-id=7-182).

## Как начать работу над задачей

1. Выбери задачу в [GitHub Issues](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues). Порядок работы с задачами, ветками и PR описан в [CONTRIBUTING.md](CONTRIBUTING.md).
2. Открой корень рабочей копии в привычном редакторе или AI-инструменте. Командные [правила работы агента](AGENTS.md) уже в репозитории. Модель, skills и способ делегирования каждый выбирает сам.
3. Можно начать с одной фразы, подставив номер своей задачи:

   > Прочитай AGENTS.md в корне и возьми задачу #42.

   Если агенту недоступна Issue, вставь её текст. Для обычного поручения достаточно описать проблему своими словами.
