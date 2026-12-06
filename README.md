# FTTC PROF DEV HUB

Платформа профессионального развития преподавателей иностранных языков ИТМО. В первом пилоте преподаватель ведёт годовой ИПР, выбирает возможности из двух каталогов и знакомится с проектами коллег на общей доске. На встрече 1-на-1 руководитель сравнивает план и факт и фиксирует договорённости.

Текущие [задачи MVP](https://github.com/Dtsyp/FTTC-PROF-DEV-HUB/milestone/1) и [порядок их реализации](docs/architecture/delivery.md) учитывают встречу с ИТМО 3 декабря 2026 года. [Архитектура и дорожная карта](docs/FTTC_PROF_DEV_HUB_Architecture_and_Roadmap.md) связывают первый пилот с полной платформой.

[Архитектурная приёмка](docs/architecture/acceptance.md) · [Требования ИТМО и расхождения](docs/architecture/requirements-trace.md) · [План команды](docs/architecture/delivery.md) · [Backlog по требованиям](docs/architecture/backlog.md).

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

Для новой рабочей копии команды одинаковы в PowerShell, WSL, macOS и Linux:

```shell
git clone https://github.com/Dtsyp/FTTC-PROF-DEV-HUB.git
cd FTTC-PROF-DEV-HUB
```
