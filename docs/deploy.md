# Развёртывание на ВМ ИТМО

Кабинет работает на одной Linux-ВМ в Docker Compose. На ВМ два стенда с отдельными БД и паролями:

| Стенд | Каталог и проект Compose | Что выкладывается | Данные |
| --- | --- | --- | --- |
| prod | `/opt/fttc`, `fttc` | Только `main`, кнопкой в GitHub Actions | Сохраняются между выкладками, ночной бэкап |
| dev | `/opt/fttc-dev`, `fttc-dev` | Каждый PR из этого репозитория автоматически, стенд занимает последний push | Создаются заново при каждой выкладке, только вымышленные |

Каждый стенд — PostgreSQL, одноразовый контейнер миграций и приложение FastAPI с собранным React-клиентом. Наружу открыт общий Caddy на портах 80/443: он выбирает стенд по имени сайта и сам выпускает сертификаты. Условия площадки и открытые вопросы к ИТМО — в [ADR-0003](adr/0003-pilot-environment.md). [Задача #57](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/57)

| Файл | Назначение |
| --- | --- |
| [Dockerfile](../Dockerfile) | Сборка клиента и образ приложения под непривилегированным пользователем |
| [deploy/compose.yaml](../deploy/compose.yaml) | Состав одного стенда. БД недоступна снаружи, приложение подключено к общей сети `fttc-edge` под именем `prod-app` или `dev-app` |
| [deploy/edge/](../deploy/edge/) | Общий Caddy для обоих стендов. Пересоздаётся только при выкладке prod |
| [deploy/bootstrap.sh](../deploy/bootstrap.sh) | Однократная подготовка чистой Ubuntu 24.04 и `.env` обоих стендов |
| [deploy/deploy.sh](../deploy/deploy.sh) | Выкладка закоммиченной ревизии на стенд по SSH из GitHub Actions или с локальной машины |
| [deploy/release.sh](../deploy/release.sh) | Серверная часть выкладки: сертификаты БД, сборка, миграции, healthcheck |
| [deploy/app/](../deploy/app/) | Запуск приложения в контейнере и healthcheck |
| [.github/workflows/deploy.yml](../.github/workflows/deploy.yml) | Выкладка на dev из PR и на prod из `main` |
| [deploy/backup.sh](../deploy/backup.sh) | Ночной дамп БД с хранением 14 дней |

## Что сейчас доступно на сервере

Оба стенда запускают кабинет в режиме `production` по [инструкции для сотрудников](staff-access.md). Вход только по логину и паролю, которые выдаёт оператор. ITMO ID подключается после регистрации клиента. Приложение отказывается стартовать, если в БД есть тестовые профили `local-synthetic`. Поэтому синтетические учётные записи для проверки создаются как обычные учётки сотрудников. Миграции применяются к БД при каждой выкладке. Реальные данные на сервер не загружаются до решений по #20 и #23.

Приложение подключается к PostgreSQL по TLS с проверкой сертификата. При первой выкладке `release.sh` создаёт в `tls/` стенда собственный центр сертификации и сертификат для имени `db`. Каталог лежит вне `src` и сохраняется между выкладками.

## Учётные записи

Команды из [инструкции для сотрудников](staff-access.md#ручной-доступ) выполняются на ВМ в одноразовом контейнере миграций. Пароль запрашивается интерактивно:

```shell
cd /opt/fttc          # dev: /opt/fttc-dev и -p fttc-dev
c="docker compose -p fttc --env-file .env -f src/deploy/compose.yaml"
$c run --rm migrate python -m app.accounts create teacher01 --name "Анна Иванова"
```

На dev учётные записи пропадают при каждой выкладке вместе с БД.

## Первый запуск

Нужны SSH-доступ по ключу к пользователю с `sudo` и Git Bash или Linux на локальной машине.

1. Скопировать скрипт подготовки и выполнить его на сервере. С доменом prod отвечает на `<домен>`, dev — на `dev.<домен>`:

   ```shell
   scp deploy/bootstrap.sh <user>@<host>:
   ssh <user>@<host> 'sudo bash bootstrap.sh <user> <домен>'
   ```

   Скрипт ставит Docker Engine из официального репозитория, открывает в ufw только SSH, 80 и 443, создаёт `/opt/fttc/.env` и `/opt/fttc-dev/.env` со случайными паролями и cron для бэкапа prod. Повторный запуск не перезаписывает `.env`.

2. Переподключиться, чтобы применилась группа `docker`, и выложить prod из корня репозитория:

   ```shell
   bash deploy/deploy.sh prod <user>@<host> main
   ```

   Скрипт передаёт `git archive` выбранной ревизии в `src` стенда, пишет её SHA в `src/REVISION`, собирает образ, применяет миграции и ждёт healthcheck. Незакоммиченные изменения не отправляются. Первая выкладка prod поднимает общий Caddy, поэтому выполняется раньше dev.

3. Настроить выкладку из GitHub — см. следующий раздел.

## Выкладка из GitHub

- **dev** — при открытии PR и каждом новом push в него workflow [Deploy](../.github/workflows/deploy.yml) выкладывает голову PR на dev. Стенд один, его занимает последний выложенный PR. БД dev создаётся заново, поэтому PR с разными миграциями не мешают друг другу.
- **prod** — Actions → Deploy → Run workflow на ветке `main`. Перед выкладкой проходят те же проверки в Chromium и PostgreSQL, что и для PR. Запуск с другой ветки останавливается с ошибкой.

Однократная настройка владельцем репозитория:

1. Создать на своей машине два ключа без пароля, отдельно для dev и prod:

   ```shell
   ssh-keygen -t ed25519 -N "" -C fttc-deploy-dev -f fttc-deploy-dev
   ssh-keygen -t ed25519 -N "" -C fttc-deploy-prod -f fttc-deploy-prod
   ```

   Открытые части `*.pub` дописать в `~/.ssh/authorized_keys` пользователя выкладки на ВМ.
2. Settings → Environments → **dev**: секрет `FTTC_DEPLOY_SSH_KEY` с закрытым ключом `fttc-deploy-dev`, переменная `FTTC_SITE_URL`, например `https://dev.<домен>`.
3. Settings → Environments → **prod**: Deployment branches — Selected branches, только `main`. Секрет `FTTC_DEPLOY_SSH_KEY` с закрытым ключом `fttc-deploy-prod`, переменная `FTTC_SITE_URL`. По желанию — Required reviewers, чтобы выкладку prod подтверждал второй человек.
4. Settings → Secrets and variables → Actions → Variables на уровне репозитория: `FTTC_DEPLOY_TARGET` — `<user>@<host>`, `FTTC_DEPLOY_KNOWN_HOSTS` — вывод `ssh-keyscan -t ed25519 <host>`, сверенный с отпечатком ключа на ВМ.
5. Удалить закрытые ключи с локальной машины.

Ограничение доверия: на dev выполняется код PR, включая Dockerfile и Compose, под пользователем из группы `docker`. По сути это root на ВМ, где работает и prod. Поэтому PR из форков на dev не выкладываются, а открыть PR в репозитории могут только участники с правом записи. Если такого доверия станет недостаточно, dev переносится на отдельную ВМ сменой `FTTC_DEPLOY_TARGET` на уровне окружения dev.

## Домен и HTTPS

Кабинет работает только по HTTPS, поэтому в `FTTC_SITE_ADDRESS` указывается доменное имя, направленное на ВМ. После смены имени стенд выкладывается заново. Caddy сам получает и продлевает сертификат Let's Encrypt и переадресует HTTP на HTTPS. Если ИТМО выдаёт собственный сертификат, Caddyfile нужно дополнить директивой `tls` с путями к нему.

Пока у ВМ нет своего домена, используется имя сервиса [sslip.io](https://sslip.io), которое всегда указывает на IP из имени: для `176.53.245.134` prod — `176-53-245-134.sslip.io`, dev — `dev.176-53-245-134.sslip.io`. ИТМО разрешило выпускать сертификат самостоятельно. При переходе на домен меняются `FTTC_SITE_ADDRESS` и `FTTC_DEV_SITE_ADDRESS` в `/opt/fttc/.env`, `FTTC_SITE_ADDRESS` в `/opt/fttc-dev/.env` и переменные `FTTC_SITE_URL` окружений, затем выкладываются prod и dev. Адрес возврата для ITMO ID регистрируется уже на постоянный домен.

## Резервные копии и восстановление

Cron в 03:30 UTC запускает `backup.sh`: дамп `pg_dump -Fc` попадает в `/opt/fttc/backups`, файлы старше 14 дней удаляются, журнал — `backups/backup.log`. Копии пока лежат на той же ВМ. Место хранения вне ВМ, сроки и RPO/RTO согласуются с ИТМО по вопросу №21 ADR-0003.

Восстановление проверять сначала в отдельной БД:

```shell
cd /opt/fttc
c="docker compose --env-file .env -f src/deploy/compose.yaml"
$c exec -T db sh -ec 'PGPASSWORD="$POSTGRES_PASSWORD" createdb -h 127.0.0.1 -U postgres -O fttc_migrator fttc_restore'
$c exec -T db sh -ec 'PGPASSWORD="$POSTGRES_PASSWORD" pg_restore -h 127.0.0.1 -U postgres -d fttc_restore --no-owner --role=fttc_migrator' < backups/<файл>.dump
```

## Обслуживание

```shell
cd /opt/fttc          # dev: /opt/fttc-dev и -p fttc-dev
c="docker compose -p fttc --env-file .env -f src/deploy/compose.yaml"
$c ps                 # состояние сервисов
$c logs -f app        # журналы приложения
docker logs -f fttc-edge-proxy-1  # журналы общего Caddy
cat src/REVISION      # выложенная ревизия
```

Для отката prod выложить предыдущую ревизию `main`: `bash deploy/deploy.sh prod <user>@<host> <sha>`. Откат схемы БД выполняется только отдельным решением — `deploy.sh` применяет миграции вперёд.
