# Бэклог пилота FTTC PROF DEV HUB

Срез от 6 декабря 2026 года учитывает встречу с ИТМО 3 декабря. Цель первого пилота — провести один годовой цикл от выбора треков до разговора с руководителем и дать преподавателям общую доску проектов. У каждой задачи в GitHub есть проверяемый результат. Там же видны её исполнитель и текущий статус.

[15 задач MVP](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/milestone/1) · [37 открытых задач после пилота](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/milestone/2) · [Доска команды](https://github.com/users/Dtsyp/projects/1) · [Порядок разработки и приёмки](delivery.md) · [Решение о границах](../adr/0004-pilot-scope.md)

## Что нужно для приёмки

Предшественники нужны, чтобы закончить задачу. Макеты, тестовые примеры и подбор источников можно готовить раньше. Условия допуска реальных участников относятся к [#20](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/20), [#23](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/23), [#57](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/57) и [#63](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/63). Локальную разработку можно начинать на вымышленных данных.

| Задача | Что можно проверить | Нужны для завершения |
|---|---|---|
| [#20](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/20) | Уточнить состав группы, приёмку и условия работы с данными. | Можно начинать |
| [#23](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/23) | Согласовать площадку ИТМО и проверить разрешённый вход. | Можно начинать |
| [#26](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/26) | Открыть локальный веб-кабинет, получить ответ FastAPI, выполнить тест в CI. | Можно начинать |
| [#27](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/27) | Поднять PostgreSQL и повторно применить миграции без потери записи. | Можно начинать |
| [#29](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/29) | Войти в свой профиль и выйти из него. Для разработки есть тестовый вход. | [#26](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/26), [#27](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/27) |
| [#31](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/31) | Проверить на сервере свой и чужой ИПР, назначения руководителей и права редактора. | [#29](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/29) |
| [#33](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/33) | Заполнить годовой ИПР по трекам, добавить активность вручную и открыть архив. | [#27](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/27), [#31](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/31) |
| [#35](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/35) | Опубликовать проект на общей доске, связаться с автором и снять публикацию. | [#27](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/27), [#31](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/31) |
| [#36](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/36) | Внести и опубликовать карточки внутренних возможностей и внешних событий. | [#27](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/27), [#31](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/31) |
| [#41](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/41) | Опубликовать в каталоге примеры из одного согласованного источника ИТМО. | [#36](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/36) |
| [#42](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/42) | Опубликовать в каталоге примеры из одного согласованного внешнего источника. | [#36](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/36) |
| [#46](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/46) | Запланировать участие, самостоятельно отметить посещение и исправить отметку. | [#33](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/33), [#36](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/36) |
| [#50](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/50) | Сопоставить план с фактом к июню, сохранить договорённости и служебный комментарий. | [#33](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/33), [#46](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/46) |
| [#52](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/52) | Утвердить выбранные строки и поля новой встречи, получить отклик и раздельно отозвать рекомендацию или доступ. | [#50](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/50), [ADR-0004](../adr/0004-pilot-scope.md) |
| [#53](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/53) | Сформировать отдельный черновик следующего ИПР по утверждённым рекомендациям. Преподаватель выбирает активности. | [#52](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/52), [ADR-0009](../adr/0009-next-plan-draft.md) |
| [#57](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/57) | На площадке ИТМО проверить вход, границы доступа и восстановление из копии. | [#20](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/20), [#23](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/23), [#26](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/26), [#27](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/27), [#31](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/31) |
| [#63](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/63) | Пройти сквозной сценарий с участниками и зафиксировать их решение. | [#20](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/20), [#35](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/35), [#41](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/41), [#42](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/42), [#50](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/50), [#57](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/57) |

## Текущая работа и принятые материалы

| Материал | Как использовать в пилоте |
|---|---|
| [#17](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/17) · [PR #77](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/pull/77) | Готовые примеры профилей пригодятся при проверке прав в [#31](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/31). |
| [#18](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/18) · [PR #76](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/pull/76) | Эталоны показывают поля полного ТЗ. Минимальные поля пилота заданы в [#36](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/36). |
| [#23](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/23) · [PR #78](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/pull/78) | Черновик решения и локальная проверка FastAPI. Для завершения нужны условия площадки и проверка входа. |
| [#80](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/80) · [PR #81](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/pull/81) | Макет принят в main, задача закрыта. Для старта API и миграций достаточно сценариев в карточках. |

На доске `Todo` содержит очередь первого пилота, `Backlog` — открытые задачи следующих поставок. Уже начатая работа остаётся в рабочих колонках. Снятые с плана карточки закрыты с причиной и архивированы на доске.

## После пилота

| Тема | Задачи |
|---|---|
| Правила зачёта, доступ и расширенные справочники | [#21](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/21), [#22](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/22), [#25](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/25), [#30](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/30), [#32](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/32) |
| Автосбор, модерация, поиск и полный набор источников | [#28](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/28), [#38](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/38) и [#108](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/108), [#39](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/39), [#40](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/40), [#43](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/43) и [#110](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/110), [#64](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/64), [#65](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/65) |
| Портфолио, рекомендации, подтверждение и команды проектов | [#34](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/34), [#37](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/37), [#44](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/44), [#45](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/45), [#47](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/47), [#48](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/48), [#49](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/49) и [#114](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/114), [#66](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/66), [#67](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/67), [#69](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/69) |
| Расширенные встречи, аналитика, уведомления и материалы | [#117](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/117), [#54](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/54), [#55](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/55), [#56](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/56), [#68](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/68), [#70](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/70), [#71](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/71) и [#112](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/112), [#72](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/72), [#73](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/73) |
| Расширенные эксплуатационные и сквозные проверки | [#58](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/58), [#59](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/59), [#61](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/61), [#62](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/62), [#75](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/75) |

В [#66](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/66) остаются приглашения, заявки и состав команды. Саму доску реализуем в [#35](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/35). Для этих задач дата следующей поставки пока не определена.

В полном ТЗ остаются решения о расширенных правах [D-ACCESS · #22](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/22) и доступе к аналитической записке [D-MEET · #25](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/25). Эти идентификаторы используют эталоны прав. Правила публикации структурированных итогов по #20 и #25 закреплены в [ADR-0004](../adr/0004-pilot-scope.md).

## Что закрыто при ревизии

| Карточки | Куда перешёл результат |
|---|---|
| [#12](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/12), [#13](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/13), [#14](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/14), [#15](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/15), [#16](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/16) | Пять эпиков дублировали навигацию по этапам и таблице задач. Исходные описания сохранены в закрытых карточках. |
| [#19](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/19) | Повторы и исправления самоотметки проверяются в [#46](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/46), повторы внешнего подтверждения и отзывы — в [#47](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/47). |
| [#24](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/24) | Два первых источника выбираются в [#41](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/41) и [#42](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/42), расширенные требования к полям и источникам перенесены в [#108](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/108) и [#64](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/64). |
| [#51](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/51) | Печать на русском и английском, читаемость и проверки прав вошли в [#70](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/70). Для пилота достаточно экранной сводки [#50](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/50). |
| [#60](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/60) | Нагрузочная проверка с измерением p95 и ошибок включена в эксплуатационную приёмку [#75](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/75). |
| [#74](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/74) | Анализ эмоционального тона опционален по §3.2.4 полного ТЗ. Вернуться можно по явному запросу ИТМО. Условие сохранено в [#73](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/issues/73) и строке B2-10 матрицы. |

## Требование → первичные задачи

[Матрица](requirements-trace.md) связывает сценарии пилота с исходным ТЗ. [Ноябрьский реестр](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/blob/6d28e055e772b79d321d906122e3f13d1e05a9a9/docs/architecture/backlog.md) сохраняет полное соответствие 52 требований и исходной декомпозиции. Первоначальный приоритет P0 в нём отражает план на 19 ноября.
