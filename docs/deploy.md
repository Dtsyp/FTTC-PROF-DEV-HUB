# Развёртывание на ВМ ИТМО

Кабинет работает на одной Linux-ВМ в Docker Compose: PostgreSQL, одноразовый контейнер миграций, приложение FastAPI с собранным React-клиентом и Caddy на портах 80/443. Условия площадки и открытые вопросы к ИТМО — в [ADR-0003](adr/0003-pilot-environment.md). [Задача #57](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/57)

| Файл | Назначение |
| --- | --- |
| [Dockerfile](../Dockerfile) | Сборка клиента и образ приложения под непривилегированным пользователем |
| [deploy/compose.yaml](../deploy/compose.yaml) | Состав сервисов. Наружу открыт только Caddy, БД и приложение доступны лишь внутри сети Compose |
| [deploy/Caddyfile](../deploy/Caddyfile) | Обратный прокси. С доменным именем Caddy сам выпускает и продлевает сертификат |
| [deploy/bootstrap.sh](../deploy/bootstrap.sh) | Однократная подготовка чистой Ubuntu 24.04 |
| [deploy/deploy.sh](../deploy/deploy.sh) | Выкладка закоммиченной ревизии с локальной машины |
| [deploy/backup.sh](../deploy/backup.sh) | Ночной дамп БД с хранением 14 дней |

## Что сейчас доступно на сервере

Приложение запускается в режиме `pilot`. Тестовый вход синтетическими профилями работает только на `127.0.0.1` и на сервере выключен. Вход через ITMO ID ещё не подключён, поэтому сервер отдаёт стартовую страницу и `GET /api/health`, а защищённые разделы отвечают «Требуется вход». Миграции применяются к БД при каждой выкладке. Реальные данные на сервер не загружаются до решений по #20 и #23.

## Первый запуск

Нужны SSH-доступ по ключу к пользователю с `sudo` и Git Bash или Linux на локальной машине.

1. Скопировать скрипт подготовки и выполнить его на сервере:

   ```shell
   scp deploy/bootstrap.sh <user>@<host>:
   ssh <user>@<host> 'sudo bash bootstrap.sh <user>'
   ```

   Скрипт ставит Docker Engine из официального репозитория, открывает в ufw только SSH, 80 и 443, создаёт `/opt/fttc/.env` со случайными паролями и cron для бэкапа. Повторный запуск не перезаписывает `.env`.

2. Переподключиться, чтобы применилась группа `docker`, и выложить текущую ревизию из корня репозитория:

   ```shell
   bash deploy/deploy.sh <user>@<host>
   ```

   Скрипт передаёт `git archive` выбранной ревизии в `/opt/fttc/src`, пишет её SHA в `/opt/fttc/src/REVISION`, собирает образ, применяет миграции и ждёт healthcheck. В конце печатается ответ `{"status":"ok"}`. Незакоммиченные изменения не отправляются. Конкретную ревизию можно передать вторым аргументом.

3. Проверить снаружи: `curl http://<host>/api/health`.

## Домен и HTTPS

С `FTTC_SITE_ADDRESS=:80` сайт работает по HTTP на IP-адресе. Для HTTPS в `/opt/fttc/.env` указывается доменное имя, направленное на ВМ, после чего `deploy.sh` повторяется. Caddy сам получает и продлевает сертификат Let's Encrypt и переадресует HTTP на HTTPS. Если ИТМО выдаёт собственный сертификат, Caddyfile нужно дополнить директивой `tls` с путями к нему.

Пока у ВМ нет своего домена, используется имя сервиса [sslip.io](https://sslip.io), которое всегда указывает на IP из имени: для `176.53.245.134` это `176-53-245-134.sslip.io`. ИТМО разрешило выпускать сертификат самостоятельно. После выдачи домена ИТМО меняется одна строка в `.env`. Адрес возврата для ITMO ID регистрируется уже на постоянный домен.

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
cd /opt/fttc
c="docker compose --env-file .env -f src/deploy/compose.yaml"
$c ps                 # состояние сервисов
$c logs -f app proxy  # журналы
cat src/REVISION      # выложенная ревизия
```

Для отката выложить предыдущую ревизию: `bash deploy/deploy.sh <user>@<host> <sha>`. Откат схемы БД выполняется только отдельным решением — `deploy.sh` применяет миграции вперёд.
