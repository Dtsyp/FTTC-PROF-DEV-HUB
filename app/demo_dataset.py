"""Build and validate portable synthetic demo fixtures; load only into isolated fttc_test."""
import argparse
import csv
import json
from datetime import date, timedelta
from pathlib import Path
from uuid import UUID, uuid5

from sqlalchemy import MetaData, Table, create_engine, literal, select, text
from sqlalchemy.dialects.postgresql import insert

from .achievements import AchievementFields, KINDS
from .annual_details import AnnualFields
from .catalogs import CatalogFields
from .catalog_review import blockers as catalog_blockers
from .colleagues import SKILLS, Skills
from .config import read_config
from .database import database_url
from .demo_scenarios import ACHIEVEMENT_TEXT, SCENARIOS
from .meetings import MeetingCreate
from .outcomes import OutcomeLine
from .plans import Activity, PlanEdit
from .projects import ProjectFields
from .seed import PROFILES

NAMESPACE = UUID('dc088ad1-1372-4c8f-8571-fc4cdf8765a9')
REVISION = '0025_demo_dataset_imports'
TEACHER_NAMES = tuple('Преподаватель ' + letter for letter in 'АБВГДЕЖЗИКЛМНОПР')
SUPERVISOR_NAMES = tuple('Руководитель ' + letter for letter in 'АБВ')
TABLES = (
    'hub.profiles', 'hub.supervision', 'hub.catalog_editors', 'taxonomy.editors', 'taxonomy.versions',
    'hub.plans', 'hub.plan_tracks', 'taxonomy.annual_details', 'taxonomy.task_decisions',
    'hub.plan_activities', 'hub.manual_achievements', 'hub.achievement_decisions',
    'hub.colleague_profiles', 'hub.shared_achievements',
    'hub.catalog_cards', 'hub.catalog_revisions', 'hub.catalog_decisions',
    'hub.catalog_logistics', 'hub.registration_deadlines',
    'hub.catalog_favorites', 'hub.catalog_participations', 'hub.participation_marks', 'hub.planning_changes',
    'hub.projects', 'hub.project_specs', 'hub.project_applications', 'hub.project_transfers', 'hub.notifications',
    'hub.reminder_settings',
    'hub.meetings', 'hub.outcome_sets', 'hub.outcome_drafts', 'hub.outcome_line_keys',
    'hub.outcome_releases', 'hub.plan_drafts', 'hub.plan_deliveries', 'hub.notification_events',
)


def identifier(key):
    return str(uuid5(NAMESPACE, key))


def catalog_examples(as_of):
    examples = json.loads(Path(__file__).with_name('demo_catalog_sources.json').read_text(encoding='utf-8'))
    result = [{'id':row['id'],'state':'published','fields':row['fields']} for row in examples]
    for key, title, catalog, card_type, state, offset, duration in [
        ('card/internal/1','Завершённый практикум: оценивание устной речи (SYN-01)','internal','Курс','published',-20,1),
        ('card/external/2','Будущий вебинар: упражнения по академическому письму (SYN-02)','external','Вебинар','published',14,0),
        ('card/internal/12','Черновик курса без расписания (SYN-12)','internal','Курс','draft',None,0),
        ('card/external/15','Семинар по цифровой дидактике: снято с публикации (SYN-15)','external','Семинар','withdrawn',7,0),
        ('card/internal/load-01','Мастерская критического чтения (SYN-CAT-01)','internal','Мероприятие','published',21,1),
        ('card/external/load-02','Конференция по оцениванию языковых навыков (SYN-CAT-02)','external','Конференция','published',75,2),
        ('card/external/load-03','Семинар по цифровой педагогике (SYN-CAT-03)','external','Семинар','published',-120,1),
        ('card/internal/load-04','Курс по проектированию заданий (SYN-CAT-04)','internal','Курс','published',None,0),
        ('card/external/load-05','Дискуссия о методах обратной связи (SYN-CAT-05)','external','Другое','published',None,0),
        ('card/internal/load-06','Практикум по доступным материалам (SYN-CAT-06)','internal','Курс','published',35,0),
        ('card/external/load-07','Межвузовская конференция по корпусным заданиям (SYN-CAT-07)','external','Конференция','published',210,1),
        ('card/internal/load-08','Стажировка по формирующему оцениванию (SYN-CAT-08)','internal','Стажировка','published',-7,1),
    ]:
        start = (as_of + timedelta(days=offset)).isoformat() if offset is not None else None
        fields = dict(title=title,catalog_kind=catalog,card_type=card_type,tracks=['learning'],
            starts_on=start,ends_on=(as_of + timedelta(days=offset+duration)).isoformat() if start and duration else None,
            source_url='https://example.invalid/synthetic/' + key,venue='Синтетическая онлайн-площадка',
            event_format='Онлайн',registration_until=(as_of+timedelta(days=offset-3)).isoformat() if start else None)
        result.append({'id':identifier(key),'fields':fields,'state':state})
    return result


def build(as_of: date):
    year = as_of.year if as_of.month >= 9 else as_of.year - 1
    tables = {name: [] for name in TABLES}
    cases = []

    def add(table, **values):
        tables[table].append(values)
        return values

    def day(offset):
        return (as_of + timedelta(days=offset)).isoformat()

    base = {subject: (name, roles) for subject, name, roles in PROFILES}
    teachers = ['teacher-a', 'teacher-b'] + [f'syn-teacher-{i:02}' for i in range(3, 16)] + ['teacher-heavy']
    empty_teacher = 'teacher-empty'
    supervisors = ['supervisor-a', 'supervisor-b', 'syn-supervisor-c']
    subjects = [*teachers, empty_teacher, *supervisors, 'admin', 'editor']
    names = {**dict(zip(teachers, TEACHER_NAMES)), **dict(zip(supervisors, SUPERVISOR_NAMES)),
             empty_teacher: 'Преподаватель С',
             'admin': 'Администратор', 'editor': 'Редактор справочников'}
    for subject in subjects:
        _, roles = base.get(subject, ('',
            ['supervisor'] if subject in supervisors else ['teacher']))
        add('hub.profiles', id=identifier('profile/' + subject), provider='local-synthetic', subject=subject,
            display_name=names[subject], roles=roles, active=True)
    editor, admin = identifier('profile/editor'), identifier('profile/admin')
    add('hub.catalog_editors', profile_id=editor)
    add('taxonomy.editors', profile_id=admin)
    add('hub.supervision', employee_id=identifier('profile/' + empty_teacher),
        supervisor_id=identifier('profile/supervisor-b'))
    add('hub.colleague_profiles', id=identifier('profile/' + empty_teacher), visible=False, skills=[])
    for subject in [*teachers, empty_teacher]:
        add('hub.reminder_settings', owner_id=identifier('profile/' + subject),
            enabled=subject not in ('teacher-b', empty_teacher),
            changed_at=f'{as_of.isoformat()}T09:00:00+03:00')
    for academic_year in [year - 1, year, year + 1]:
        add('taxonomy.versions', category='year', code=str(academic_year), version=1,
            name=f'{academic_year}/{academic_year + 1}', active=True,
            starts_on=f'{academic_year}-09-01', ends_on=f'{academic_year + 1}-08-31', author=admin)
    for category, label in [('autumn','Комиссия ППА, осень'), ('spring','Комиссия ППА, весна'),
                            ('conference','Конференция ППС')]:
        calendar_year = year + (category == 'spring')
        for code, name, reference_year, active, description in [
            (f'syn-{category}-01', f'{label} {calendar_year} (SYN-01)', year, True,
             'Действующий синтетический вариант для проверки выбора в текущем ИПР.'),
            (f'syn-{category}-{year-1}', f'{label} {calendar_year-1} (SYN-{year-1})', year-1, True,
             'Синтетический вариант предыдущего учебного года; не предлагается в текущем ИПР.'),
            (f'syn-{category}-retired', f'{label}: отменённый вариант (SYN)', year, False,
             'Неактивная синтетическая позиция для проверки истории и сохранённых значений.'),
        ]:
            add('taxonomy.versions', category=category, code=code, version=1,
                name=name, active=active, year=reference_year, author=admin, description=description)

    # This account intentionally has both roles. Give the supervising teacher an IPR.
    supervisor_teacher = identifier('profile/supervisor-a')
    supervisor_plan = identifier(f'plan/supervisor-a/{year}')
    add('hub.plans', id=supervisor_plan, owner_id=supervisor_teacher, start_year=year,
        goal='Проверить программу мастерской по академической добросовестности')
    add('hub.plan_tracks', plan_id=supervisor_plan, code='extra_1')
    add('taxonomy.annual_details', plan_id=supervisor_plan, version=1, author=supervisor_teacher,
        data={'signed':False,'choices':[],'january':'','june':'','schedule':'','other':'','comment':''})
    add('hub.plan_activities', id=identifier('activity/supervisor-a/1'), plan_id=supervisor_plan,
        track='learning', kind='training', title='Проверить учебный маршрут наставника (SYN-LEAD-01)',
        due_date=f'{year+1}-03-15', description='Сверить этапы и критерии готовности маршрута.')
    add('hub.colleague_profiles', id=supervisor_teacher, visible=True, skills=['assessment'])

    topics = [scenario[0] for scenario in SCENARIOS]
    examples = catalog_examples(as_of)
    evidence_events = []
    for item in examples:
        fields = item['fields']
        basic = {key:fields.get(key) for key in ('title','catalog_kind','starts_on','ends_on','source_url')}
        state = item['state']
        add('hub.catalog_cards',id=item['id'],**basic,version=1,published=state=='published')
        add('hub.catalog_revisions',card_id=item['id'],version=1,action='publish' if state=='published' else
            'withdraw' if state=='withdrawn' else 'create',actor_id=editor,edited_by=editor,state=state,
            **basic,card_type=fields['card_type'],tracks=fields['tracks'])
        add('hub.catalog_logistics',card_id=item['id'],version=1,venue=fields.get('venue'),event_format=fields.get('event_format'))
        if fields.get('registration_until'):
            add('hub.registration_deadlines',card_id=item['id'],version=1,registration_until=fields['registration_until'])
    past = next(item for item in examples if item['id']==identifier('card/internal/1'))
    future = next(item for item in examples if item['id']==identifier('card/external/2'))
    participation_options = [past] + [item for item in examples
        if item['state'] == 'published' and item['id'] != past['id']]
    for i, subject in enumerate(teachers, 1):
        topic, goal, task_title, deliverable, project_roles, schedule = SCENARIOS[i-1]
        owner = identifier('profile/' + subject)
        supervisor = identifier('profile/' + supervisors[(i - 1) % 3])
        add('hub.supervision', employee_id=owner, supervisor_id=supervisor)
        years = [year] + ([year - 1] if i <= 5 else []) + ([year + 1] if i <= 5 or i == 16 else [])
        for plan_year in years:
            plan = identifier(f'plan/{subject}/{plan_year}')
            add('hub.plans', id=plan, owner_id=owner, start_year=plan_year,
                goal=(goal if plan_year==year else
                    f'Развить результат предыдущего года: {deliverable}' if plan_year>year else
                    f'Подвести итоги разработки: {deliverable}'))
            for extra in range(1, 2 + (i % 3)):
                add('hub.plan_tracks', plan_id=plan, code=f'extra_{extra}')
        plan = identifier(f'plan/{subject}/{year}')
        task = f'syn-task-{i:02}'
        capacity, occupied = [(3, 0), (3, 2), (2, 2)][(i - 1) % 3]
        add('taxonomy.versions', category='fostering', code=task, version=1,
            name=f'{task_title} (SYN-{i:02})', active=True, year=year, capacity=capacity,
            description=f'Ожидаемый результат: {deliverable}. Все примеры и материалы — синтетические.',
            staffing=project_roles[:100], section=['Методические материалы','Учебные события','Экспертиза'][i % 3], author=admin)
        choices = [{'category':'fostering', 'code':task, 'version':1}]
        for category, divisor in [('autumn',2), ('spring',3), ('conference',4)]:
            if i % divisor == 0 and i < 15:
                choices.append({'category':category,'code':f'syn-{category}-01','version':1})
        annual = {'signed':[None, False, True][(i - 1) % 3], 'choices':choices,
            'january':f'Практикум «{topic}»: разобрать примеры и согласовать критерии' if i % 3 != 0 else '',
            'june':f'Представить результат: {deliverable}' if i % 3 != 1 else '',
            'schedule':schedule if i % 4 else '',
            'other':f'Обменяться материалами с командой «{topics[(i+2)%len(topics)]}»' if i % 2 else '',
            'comment':['Нужна рецензия на критерии проверки','Срок апробации уточняется после подготовки материалов',
                'Нужен короткий методический разбор','Предусмотреть альтернативный формат представления результата',
                'Тема следующего года уточняется после итоговой встречи'][i % 5] if i % 5 == 0 else ''}
        if i == 15:
            annual['january'] = annual['june'] = ''
        add('taxonomy.annual_details', plan_id=plan, version=1, author=owner, data=annual)
        # Team occupants have their own annual choice; an approval never counts as an achievement.
        for member in range(occupied):
            member_subject = teachers[(i + member) % len(teachers)]
            member_owner = identifier('profile/' + member_subject)
            member_plan = identifier(f'plan/{member_subject}/{year}')
            add('taxonomy.task_decisions', plan_id=member_plan, code=task, task_version=1,
                revision=1, status='approved', actor_id=identifier('profile/' + supervisors[teachers.index(member_subject) % 3]))
        if i % 3 == 1:
            state = ['pending','declined','withdrawn','removed','pending','declined'][(i - 1) // 3]
            add('taxonomy.task_decisions', plan_id=plan, code=task, task_version=1, revision=1,
                status=state, actor_id=owner if state in ('pending','withdrawn') else supervisor)
        if i < 13:
            for n in range(3):
                add('hub.plan_activities', id=identifier(f'activity/{i}/{n}'), plan_id=plan,
                    track='learning' if n != 2 else 'extra_1', kind=['training','event','project'][n],
                    title=[f'Разобрать примеры: {topic}',f'Провести обсуждение: {task_title.lower()}',
                        f'Подготовить результат: {topic}'][n] + f' (SYN-{i:02})',
                    due_date=f'{year + 1}-0{2 + n}-{10 + i:02}',
                    description=[f'Сопоставить два подхода и выбрать критерии для темы «{topic}».',
                        f'Обсудить с учебной командой: {deliverable}.',f'Разработать и проверить: {deliverable}.'][n],
                    result=f'Подготовлен синтетический образец: {deliverable}.' if n == 0 else None)
        if subject == 'teacher-heavy':
            for n in range(22):
                add('hub.plan_activities', id=identifier(f'activity/heavy/{n}'), plan_id=plan,
                    track='extra_1' if n % 4 == 0 else 'learning',
                    kind=['training','event','project'][n % 3],
                    title=f'Дополнительная учебная задача {n+1:02}: {topic} (SYN-LOAD-{n+1:02})',
                    due_date=day(30 + n * 9),
                    description=f'Проверить этап {n+1}: {deliverable}.',
                    result=f'Синтетический результат этапа {n+1}: {deliverable}.' if n % 3 == 0 else None)
        for n in range(22 if subject == 'teacher-heavy' else (2 if i < 15 and i != 2 else 0)):
            kind = list(KINDS)[(i + n) % len(KINDS)]
            achievement_title, organization, role = ACHIEVEMENT_TEXT[kind]
            add('hub.manual_achievements', owner_id=owner, id=identifier(f'achievement/{i}/{n}'),
                version=1, request_id=identifier(f'achievement-request/{i}/{n}'), kind=kind,
                title=(f'{achievement_title} «{topic}», запись {n+1} (SYN-LOAD-{n+1:02})'
                    if subject == 'teacher-heavy' else f'{achievement_title} «{topic}» (SYN-{i:02})'), starts_on=day(-60-i-n),
                organization=organization, role=role, track='learning')
        add('hub.colleague_profiles', id=owner, visible=i % 3 != 0,
            skills=[] if i == 2 or i % 4 == 0 else sorted({list(SKILLS)[(i - 1) % len(SKILLS)], 'assessment'}))
        if i == 1:
            add('hub.shared_achievements', owner_id=owner, id=identifier('achievement/1/0'),
                version=1, skills=['assessment'])

        selected_card = None
        if i <= 16:
            item = participation_options[(i-1) % len(participation_options)]
            fields = item['fields']
            selected_card = item['id']
            add('hub.catalog_favorites',owner_id=owner,card_id=selected_card)
            participation = identifier(f'participation/{i}')
            activity_kind = 'training' if fields['catalog_kind']=='internal' else 'event'
            add('hub.catalog_participations',id=participation,owner_id=owner,plan_id=plan,
                card_id=selected_card,track='learning',kind=activity_kind,due_date=f'{year+1}-06-01',
                title=fields['title'],catalog_kind=fields['catalog_kind'],card_version=1,
                source_url=fields['source_url'],starts_on=fields['starts_on'],ends_on=fields['ends_on'])
            # A past event date alone is not evidence that the teacher attended.
            # Keep marks explicit so regenerating the fixture on another date is stable.
            if i in (2, 10):
                add('hub.participation_marks',participation_id=participation,version=1,marked=True)
            if i==8:
                add('hub.planning_changes',participation_id=participation,owner_id=owner,version=1,
                    action='cancel',plan_id=plan,track='learning',kind=activity_kind,
                    due_date=f'{year+1}-06-01',card_version=1)
            if i == 9:
                add('hub.planning_changes',participation_id=participation,owner_id=owner,version=1,
                    action='edit',plan_id=plan,track='learning',kind=activity_kind,
                    due_date=f'{year+1}-08-15',card_version=1)
            if i == 16:
                add('hub.planning_changes',participation_id=participation,owner_id=owner,version=1,
                    action='replan',plan_id=identifier(f'plan/{subject}/{year+1}'),track='learning',
                    kind=activity_kind,due_date=f'{year+2}-03-01',card_version=1)
            if i in (1,12):
                evidence_events.append({
                    'event':{
                        'delivery_id':identifier(f'evidence/delivery/{i}'),
                        'basis_id':identifier(f'evidence/basis/{i}'),
                        'owner_id':owner,'participation_id':participation,
                        'catalog':fields['catalog_kind'],'version':1,'action':'confirm',
                        'edition_id':identifier(f'evidence/edition/{i}'),
                        'role':'участник','disputed':i == 12,
                    },
                    'reviewer_id':editor if i == 12 else None,
                })

        project = identifier(f'project/{i}')
        published = i <= 10
        add('hub.projects', id=project, author_id=owner, title=f'{task_title} (SYN-{i:02})',
            description=f'Учебный проект: {goal}.\n\nОжидаемый результат: {deliverable}.\n\nЭтапы: {schedule}.',
            contact_url=f'https://example.invalid/synthetic/projects/{i}', published=published, version=1)
        add('hub.project_specs', project_id=project, goal=f'Подготовить: {deliverable}.',
            roles=project_roles, deadline=day([-7,7,30,60,90][i % 5]), track='learning', archived=i in (11,12))
        for n, state in enumerate(['pending','accepted','rejected','withdrawn']):
            applicant = identifier('profile/' + teachers[(i+n) % 15])
            application = identifier(f'application/{i}/{n}')
            add('hub.project_applications', id=application, project_id=project, applicant_id=applicant,
                message=[f'Готов взять роль «{project_roles.split(";")[0]}» и подготовить первый вариант.',
                    f'Предлагаю проверить результат: {deliverable}. Готов участвовать в обсуждении.',
                    f'Хочу подключиться к теме «{topic}»; пока нет готового образца работы.',
                    'Отзываю учебную заявку: выбран другой синтетический проект.'][n], status=state)
            if state == 'pending':
                add('hub.notifications', id=identifier(f'notice/{i}'), recipient_id=owner,
                    event_id=application, kind='application', project_id=project, for_owner=True, seen=i % 2 == 0)
        if i <= 15:
            application = identifier(f'application/heavy-load/base/{i}')
            add('hub.project_applications', id=application, project_id=project,
                applicant_id=identifier('profile/teacher-heavy'),
                message=f'Готов подключиться к проекту: {deliverable}. Синтетическая заявка {i:02}.',
                status=['pending','accepted','rejected','withdrawn'][i % 4])

        meeting = identifier(f'meeting/{i}')
        add('hub.meetings', id=meeting, employee_id=owner, author_id=supervisor, plan_id=plan,
            meeting_date=day(-i), agreements=f'Согласован результат — {deliverable}. Следующий шаг: {schedule}.',
            staff_comment=
                ['Уточнить критерии готовности до начала апробации.',
                 'Согласовать нагрузку команды и оставить один основной результат.',
                 'Нужна рецензия на синтетический образец; дату обсуждения уточнить.'][i % 3],
            archived=i >= 13, request_id=identifier(f'meeting-request/{i}'))
        add('hub.outcome_sets', meeting_id=meeting)
        line = dict(kind='recommendation', text=f'Доработать результат — {deliverable}',
            responsible='employee', due_date=f'{year + 1}-{9 + i % 4:02}-{10 + i:02}', status='open',
            track='learning', reason=f'Для следующего цикла требуется проверить результат по теме «{topic}».', card_id=None)
        add('hub.outcome_drafts', meeting_id=meeting, version=1, lines=[line])
        add('hub.outcome_line_keys', meeting_id=meeting, version=1, position=0, line_id=identifier(f'line/{i}'))
        draft = identifier(f'draft/{i}')
        add('hub.plan_drafts', id=draft, owner_id=owner, start_year=year + 1, note='', revision=0)
        release = None
        if i <= 10:
            release = identifier(f'release/{i}')
            add('hub.outcome_releases', id=release, meeting_id=meeting, version=1, selected=[0],
                fields={'0':['responsible','due_date','status','track','reason']}, card_versions={},
                target_year=year + 1, employee_id=owner, author_id=supervisor)
            add('hub.plan_deliveries', release_id=release, draft_id=draft, status='offered' if i <= 5 else 'applied')
            add('hub.notification_events', id=identifier(f'outcome-notice/{i}'), recipient_id=owner,
                kind='outcome', object_id=meeting, version=1)
        cases.append(dict(code=f'SYN-{i:02}', teacher_subject=subject, supervisor_subject=supervisors[(i-1)%3],
            teacher_name=names[subject], supervisor_name=names[supervisors[(i-1)%3]],
            plan_id=plan, task_code=task, capacity=capacity, occupied=occupied,
            seat_case=['free','last','full'][(i-1)%3], project_id=project, meeting_id=meeting,
            release_id=release, next_year_draft_id=draft, card_id=selected_card,
            profile_case='empty_skills' if i == 2 or i % 4 == 0 else 'filled',
            plan_case='no_activities' if i >= 13 else 'filled'))

    # Extra projects give the heavy profile more than twenty distinct applications.
    heavy = identifier('profile/teacher-heavy')
    for n in range(5):
        author = identifier('profile/' + teachers[n])
        project = identifier(f'project/heavy-load/{n+1}')
        title = f'Расширенный набор учебных материалов {n+1} (SYN-LOAD-P{n+1:02})'
        goal = f'Подготовить и проверить пакет учебных материалов, вариант {n+1}.'
        add('hub.projects', id=project, author_id=author, title=title,
            description=f'{goal}\n\nОжидаемый результат: пакет материалов и протокол проверки.',
            contact_url=f'https://example.invalid/synthetic/projects/heavy-load/{n+1}',
            published=True, version=1)
        add('hub.project_specs', project_id=project, goal=goal,
            roles='Автор материалов; рецензент; координатор', deadline=day(45+n*10),
            track='learning', archived=False)
        app_id = identifier(f'application/heavy-load/extra/{n+1}')
        add('hub.project_applications', id=app_id, project_id=project, applicant_id=heavy,
            message=f'Готов выполнить этап {n+1} и передать его на рецензию. Синтетическая заявка.',
            status=['pending','accepted','rejected','withdrawn'][n % 4])
        if n == 0:
            add('hub.notifications', id=identifier('notice/heavy-load/1'), recipient_id=author,
                event_id=app_id, kind='application', project_id=project, for_owner=True, seen=False)

    # A pending and a closed transfer cover both visible lifecycle states.
    add('hub.project_transfers', id=identifier('transfer/1'), project_id=identifier('project/1'),
        author_id=identifier('profile/teacher-a'), membership_id=identifier('application/1/1'),
        version=1, status='pending')
    add('hub.project_transfers', id=identifier('transfer/2'), project_id=identifier('project/2'),
        author_id=identifier('profile/teacher-b'), membership_id=identifier('application/2/1'),
        version=2, status='closed')

    # Pin every occupied task in its member's annual choices, not just its history table.
    annual_by_plan = {row['plan_id']:row for row in tables['taxonomy.annual_details']}
    for decision in tables['taxonomy.task_decisions']:
        choices = annual_by_plan[decision['plan_id']]['data']['choices']
        pick = {'category':'fostering', 'code':decision['code'], 'version':1}
        if pick not in choices:
            choices.append(pick)
    return {'format':'fttc-synthetic-v1', 'schema_revision':REVISION, 'base_commit':'c1081ba',
        'source_structure':{'name':'Таблица FLTC (сверены только заголовки)',
            'checked_on':'2026-12-21', 'scope':'Only header structure; no teacher records copied',
            'headers':['ФИО','подписан ИП','Трек по умолчанию','Трек 1','Темы МК по треку Training (в январе и июне)',
                'Трек 2','Трек 3','задача в рамках Fostering (можно отметить несколько)','планируемые сроки выполнения',
                'Комиссия ППА (осень 26)','Комиссия ППА (весна 27)',
                'Конференция ППС','Дополнительные задачи (вне рамок трека)','Комментарий']},
        'as_of':as_of.isoformat(), 'academic_year':year, 'tables':tables, 'cases':cases,
        'evidence_events':evidence_events}


def validate(data):
    if data['format'] != 'fttc-synthetic-v1' or data['schema_revision'] != REVISION:
        raise ValueError('Неподдерживаемая версия набора')
    if set(data['tables']) != set(TABLES):
        raise ValueError('Набор содержит неожиданные таблицы')
    rows = data['tables']
    for profile in rows['hub.profiles']:
        if profile['provider'] != 'local-synthetic' or not set(profile['roles']) <= {'teacher','supervisor','admin'}:
            raise ValueError('Допустимы только синтетические профили известных ролей')
    for row in rows['hub.plans']:
        PlanEdit.model_validate({'goal':row['goal']})
    for row in rows['hub.colleague_profiles']:
        Skills.model_validate({'skills':row['skills']})
    for row in rows['taxonomy.annual_details']:
        AnnualFields.model_validate(row['data'])
    for row in rows['hub.plan_activities']:
        Activity.model_validate({k:row[k] for k in ('track','kind','title','due_date','description')})
    for row in rows['hub.manual_achievements']:
        AchievementFields.model_validate({k:v for k,v in row.items() if k not in ('owner_id','id','version','request_id')})
    for row in rows['hub.catalog_revisions']:
        CatalogFields.model_validate({k:row[k] for k in ('title','catalog_kind','starts_on','ends_on','source_url','card_type','tracks')})
    revisions = {(row['card_id'], row['version']): row for row in rows['hub.catalog_revisions']}
    for card in rows['hub.catalog_cards']:
        revision = revisions.get((card['id'], card['version']))
        if revision is None:
            raise ValueError('У карточки нет ревизии её текущей версии')
        CatalogFields.model_validate({**{k:card[k] for k in
            ('title','catalog_kind','starts_on','ends_on','source_url')},
            **{k:revision[k] for k in ('card_type','tracks')}})
        for field in ('title','catalog_kind','starts_on','ends_on','source_url'):
            if card[field] != revision[field]:
                raise ValueError(f'Карточка и текущая ревизия расходятся в поле {field}')
        if card['published'] != (revision['state'] == 'published'):
            raise ValueError('Статус публикации карточки не совпадает с текущей ревизией')
        if card['published'] and catalog_blockers(card):
            raise ValueError('Опубликованная карточка не проходит штатные условия публикации')
    specs = {row['project_id']:row for row in rows['hub.project_specs']}
    for row in rows['hub.projects']:
        if specs[row['id']]['archived'] and row['published']:
            raise ValueError('Архивный проект не должен быть опубликован')
        ProjectFields.model_validate({**{k:row[k] for k in ('title','description','contact_url')},
            'spec':{k:v for k,v in specs[row['id']].items() if k not in ('project_id','archived')}})
    for row in rows['hub.meetings']:
        MeetingCreate.model_validate({k:row[k] for k in ('plan_id','request_id','meeting_date','agreements','staff_comment')})
    for row in rows['hub.outcome_drafts']:
        for line in row['lines']:
            OutcomeLine.model_validate(line)
    from .evidence import Decision
    for item in data['evidence_events']:
        Decision.model_validate(item['event'])
    decisions = {}
    for row in rows['taxonomy.task_decisions']:
        key = (row['plan_id'], row['code'])
        if key not in decisions or row['revision'] > decisions[key]['revision']:
            decisions[key] = row
    occupied = {}
    for row in decisions.values():
        if row['status'] == 'approved':
            occupied[row['code']] = occupied.get(row['code'], 0) + 1
    tasks = {(row['code'], row['version']): row for row in rows['taxonomy.versions']
        if row['category'] == 'fostering'}
    for case in data['cases']:
        task = tasks.get((case['task_code'], 1))
        if task is None or case['capacity'] != task['capacity']:
            raise ValueError('Вместимость кейса не совпадает со справочником задачи')
        if case['occupied'] != occupied.get(case['task_code'], 0) or case['occupied'] > task['capacity']:
            raise ValueError('Занятые места не соответствуют утверждённым заявкам')
    return {table:len(items) for table,items in rows.items()}


def replace_ids(value, mapping):
    if isinstance(value, dict):
        return {k:replace_ids(v, mapping) for k,v in value.items()}
    if isinstance(value, list):
        return [replace_ids(v, mapping) for v in value]
    return mapping.get(value, value) if isinstance(value, str) else value


def write_cases(data, path):
    """Export portable case labels and IDs without an environment-specific script."""
    fields = (
        ('code','Кейс'), ('teacher_subject','Аккаунт преподавателя'),
        ('supervisor_subject','Аккаунт руководителя'), ('teacher_name','Имя преподавателя'),
        ('supervisor_name','Имя руководителя'), ('plan_id','План'), ('task_code','Задача'),
        ('capacity','Вместимость'), ('occupied','Занято'), ('seat_case','Состояние набора'),
        ('project_id','Проект'), ('meeting_id','Встреча'), ('release_id','Итоги'),
        ('next_year_draft_id','Черновик следующего года'), ('profile_case','Профиль'),
        ('plan_case','Планирование'),
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('w', encoding='utf-8-sig', newline='') as stream:
        writer = csv.writer(stream, delimiter=';')
        writer.writerow([label for _,label in fields])
        writer.writerows([[case[key] for key,_ in fields] for case in data['cases']])


def load(data, config, apply=False):
    validate(data)
    if not read_config(config).local_login:
        raise ValueError('Загрузка разрешена только с конфигурацией local-synthetic')
    engine = create_engine(database_url('fttc_migrator'), hide_parameters=True)
    try:
        with engine.connect() as conn:
            transaction = conn.begin()
            try:
                if conn.scalar(text('SELECT current_database()')) != 'fttc_test':
                    raise ValueError('Нужна отдельная БД fttc_test')
                if conn.scalar(text('SELECT version_num FROM alembic_version')) != REVISION:
                    raise ValueError('Сначала примените миграции совместимой версии')
                if conn.scalar(text("SELECT EXISTS(SELECT FROM hub.profiles WHERE provider <> 'local-synthetic')")):
                    raise ValueError('В базе есть несинтетические профили; загрузка запрещена')
                conn.execute(text('SELECT pg_advisory_xact_lock(126, 20261221)'))
                imported = conn.scalar(text(
                    'SELECT EXISTS(SELECT FROM hub.demo_dataset_imports WHERE dataset=:dataset)'),
                    {'dataset':data['format']})
                if imported:
                    if apply:
                        transaction.commit()
                    else:
                        transaction.rollback()
                    return {'applied':apply, 'inserted':{name:0 for name in TABLES},
                            'cases':data['cases'], 'evidence':[]}
                metadata = MetaData()
                definitions = {name:Table(name.split('.')[1], metadata, schema=name.split('.')[0], autoload_with=conn)
                    for name in TABLES}
                mapping = {}
                for name, keys in [('hub.profiles',('provider','subject')), ('hub.plans',('owner_id','start_year')),
                                   ('hub.plan_drafts',('owner_id','start_year'))]:
                    table = definitions[name]
                    for original in data['tables'][name]:
                        row = replace_ids(original, mapping)
                        existing = conn.scalar(select(table.c.id).where(*(table.c[k] == row[k] for k in keys)))
                        if existing is not None:
                            mapping[original['id']] = str(existing)
                # Reuse an already loaded real sample only on an exact edition match.
                # An edited/different edition needs an operator decision, not an inferred merge.
                catalog = definitions['hub.catalog_cards']
                existing_catalog = set()
                catalog_versions = {}
                for row in data['tables']['hub.catalog_cards']:
                    existing = conn.scalar(select(catalog.c.id).where(catalog.c.id == row['id']))
                    if existing is None and '.invalid' not in row['source_url']:
                        candidates = conn.execute(select(catalog).where(catalog.c.source_url == row['source_url'])).mappings().all()
                        exact = [r for r in candidates if
                            r['title'] == row['title'] and r['catalog_kind'] == row['catalog_kind'] and
                            (r['starts_on'].isoformat() if r['starts_on'] else None) == row['starts_on'] and
                            (r['ends_on'].isoformat() if r['ends_on'] else None) == row['ends_on'] and
                            r['published'] == row['published']]
                        if len(exact) > 1 or (candidates and not exact):
                            raise ValueError('Карточка источника отличается по публикации или содержимому: требуется ручная сверка')
                        if exact:
                            existing = exact[0]['id']
                    if existing is not None:
                        current = conn.execute(select(catalog).where(catalog.c.id == existing)).mappings().one()
                        current_revision = conn.execute(select(definitions['hub.catalog_revisions']).where(
                            definitions['hub.catalog_revisions'].c.card_id == existing,
                            definitions['hub.catalog_revisions'].c.version == current['version'])).mappings().one_or_none()
                        expected_revision = next(revision for revision in data['tables']['hub.catalog_revisions']
                            if revision['card_id'] == row['id'] and revision['version'] == row['version'])
                        def same_value(field):
                            actual, expected = current_revision[field], expected_revision[field]
                            if field in ('starts_on','ends_on'):
                                actual = actual.isoformat() if actual else None
                            return actual == expected
                        if not current['published'] or current_revision is None or any(
                            not same_value(field)
                            for field in ('title','catalog_kind','starts_on','ends_on','source_url','card_type','tracks','state')
                        ):
                            raise ValueError('Совпавшая карточка не опубликована или её текущая версия отличается; нужна ручная сверка')
                        mapping[row['id']] = str(existing)
                        existing_catalog.add(str(existing))
                        catalog_versions[str(row['id'])] = current['version']
                participation = definitions['hub.catalog_participations']
                for original in data['tables']['hub.catalog_participations']:
                    row = replace_ids(original, mapping)
                    existing = conn.scalar(select(participation.c.id).where(
                        participation.c.owner_id == row['owner_id'], participation.c.card_id == row['card_id']))
                    if existing is not None:
                        mapping[original['id']] = str(existing)
                resolved = replace_ids(data, mapping)
                participation_cards = {row['id']:row['card_id']
                    for row in data['tables']['hub.catalog_participations']}
                for original, row in zip(data['tables']['hub.catalog_participations'],
                                         resolved['tables']['hub.catalog_participations']):
                    if str(original['card_id']) in catalog_versions:
                        row['card_version'] = catalog_versions[str(original['card_id'])]
                for original, row in zip(data['tables']['hub.planning_changes'],
                                         resolved['tables']['hub.planning_changes']):
                    original_card_id = participation_cards[original['participation_id']]
                    if str(original_card_id) in catalog_versions:
                        row['card_version'] = catalog_versions[str(original_card_id)]
                inserted = {}
                for name in TABLES:
                    table = definitions[name]
                    inserted[name] = 0
                    for row in resolved['tables'][name]:
                        if name in ('hub.catalog_revisions','hub.catalog_logistics','hub.registration_deadlines') and row['card_id'] in existing_catalog:
                            continue
                        if not set(row) <= set(table.c.keys()):
                            raise ValueError(f'Неизвестные поля {name}')
                        result = conn.execute(insert(table).values(**row).on_conflict_do_nothing().returning(literal(1)))
                        inserted[name] += int(result.scalar_one_or_none() is not None)
                from .evidence import Decision, apply_decision
                evidence_outcomes = []
                for item in resolved['evidence_events']:
                    event = Decision.model_validate(item['event'])
                    outcome = apply_decision(conn, event)
                    evidence_outcomes.append(outcome)
                    if outcome == 'review' and item.get('reviewer_id'):
                        conn.execute(text("""
                            INSERT INTO evidence.grants (basis_id, version, reviewer)
                            VALUES (:basis_id, :version, :reviewer) ON CONFLICT DO NOTHING
                        """), {'basis_id':str(event.basis_id),'version':event.version,
                               'reviewer':item['reviewer_id']})
                from .scope import SessionQuery
                from .track_suggestions import calculate, decision as save_decision
                query = SessionQuery(conn, b'', None, 'local-synthetic')
                inserted['hub.catalog_decisions'] = 0
                for revision in resolved['tables']['hub.catalog_revisions']:
                    if revision['card_id'] in existing_catalog:
                        continue
                    view = calculate(query, 'catalog', revision['card_type'], revision['title'])
                    snapshot = save_decision(view, None, revision['tracks'])
                    result = conn.execute(insert(definitions['hub.catalog_decisions']).values(
                        card_id=revision['card_id'], version=revision['version'], decision=json.loads(snapshot)
                    ).on_conflict_do_nothing().returning(literal(1)))
                    inserted['hub.catalog_decisions'] += int(result.scalar_one_or_none() is not None)
                inserted['hub.achievement_decisions'] = 0
                for achievement in resolved['tables']['hub.manual_achievements']:
                    view = calculate(query, 'achievement', achievement['kind'], achievement['title'])
                    snapshot = save_decision(view, None, [achievement['track']])
                    result = conn.execute(insert(definitions['hub.achievement_decisions']).values(
                        owner_id=achievement['owner_id'], id=achievement['id'], version=achievement['version'],
                        decision=json.loads(snapshot)
                    ).on_conflict_do_nothing().returning(literal(1)))
                    inserted['hub.achievement_decisions'] += int(result.scalar_one_or_none() is not None)
                if apply:
                    conn.execute(text('INSERT INTO hub.demo_dataset_imports (dataset) VALUES (:dataset)'),
                        {'dataset':data['format']})
                    transaction.commit()
                else:
                    transaction.rollback()
                return {'applied':apply, 'inserted':inserted, 'cases':resolved['cases'],
                        'evidence':evidence_outcomes}
            except BaseException:
                if transaction.is_active:
                    transaction.rollback()
                raise
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest='action', required=True)
    command = actions.add_parser('build')
    command.add_argument('file', type=Path)
    command.add_argument('--as-of', type=date.fromisoformat, required=True)
    command.add_argument('--cases', type=Path, help='Сохранить таблицу проверочных сценариев CSV')
    for action in ['check','load']:
        command = actions.add_parser(action)
        command.add_argument('file', type=Path)
        if action == 'load':
            command.add_argument('--config', type=Path, default=Path('local-login.example.toml'))
            command.add_argument('--apply', action='store_true', help='Сохранить записи; без флага вся загрузка откатывается')
            command.add_argument('--report', type=Path)
    args = parser.parse_args()
    if args.action == 'build':
        data = build(args.as_of)
        validate(data)
        args.file.parent.mkdir(parents=True, exist_ok=True)
        args.file.write_text(json.dumps(data, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        if args.cases:
            write_cases(data, args.cases)
        print(json.dumps(validate(data), ensure_ascii=False))
    else:
        data = json.loads(args.file.read_text(encoding='utf-8'))
        result = validate(data) if args.action == 'check' else load(data, args.config, args.apply)
        if args.action == 'load' and args.report:
            args.report.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        print(json.dumps(result if args.action == 'check' else {k:v for k,v in result.items() if k != 'cases'}, ensure_ascii=False))


if __name__ == '__main__':
    main()
