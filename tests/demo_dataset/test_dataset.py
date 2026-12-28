import copy
import csv
import os
import unittest
import json as jsonlib
import http.cookiejar
import socket
import threading
import time
import tempfile
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError
from urllib.request import HTTPCookieProcessor, Request, build_opener

from app.demo_dataset import build, identifier, load, validate, write_cases


@contextmanager
def local_client(app):
    import uvicorn
    listener = socket.socket()
    listener.bind(('127.0.0.1',0))
    listener.listen()
    port = listener.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app,log_level='error',access_log=False))
    thread = threading.Thread(target=lambda: server.run(sockets=[listener]),daemon=True)
    thread.start()
    for _ in range(500):
        if server.started:
            break
        time.sleep(.01)
    if not server.started:
        server.should_exit = True
        listener.close()
        raise RuntimeError('Test HTTP server failed to start')
    opener = build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
    def request(method,path, json=None, headers=None):
        body = jsonlib.dumps(json).encode() if json is not None else None
        query = Request(f'http://localhost:{port}' + path,method=method,data=body,
            headers={'Content-Type':'application/json', **(headers or {})})
        try:
            response = opener.open(query,timeout=10)
        except HTTPError as error:
            response = error
        with response:
            value = response.read().decode()
            return SimpleNamespace(status_code=response.status,text=value,json=lambda: jsonlib.loads(value))
    try:
        yield SimpleNamespace(get=lambda path:request('GET',path),post=lambda path,**kw:request('POST',path,**kw),
            put=lambda path,**kw:request('PUT',path,**kw))
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()


class DatasetChecks(unittest.TestCase):
    def test_build_is_reproducible_and_covers_fltc_fields(self):
        data = build(date(2026,12,21))
        self.assertEqual(data, build(date(2026,12,21)))
        counts = validate(data)
        self.assertEqual(counts['hub.profiles'],22)
        self.assertEqual(counts['hub.catalog_cards'],19)
        self.assertEqual(counts['hub.meetings'],16)
        self.assertEqual(counts['hub.catalog_participations'],16)
        self.assertEqual(counts['hub.project_applications'],84)
        self.assertEqual(counts['hub.project_transfers'],2)
        self.assertEqual(counts['hub.reminder_settings'],17)
        self.assertNotIn('url', build(date(2026,12,21))['source_structure'])
        self.assertEqual({c['seat_case'] for c in data['cases']},{'free','last','full'})
        self.assertEqual({r['data']['signed'] for r in data['tables']['taxonomy.annual_details']},{None,False,True})
        self.assertEqual({(bool(r['data']['january']),bool(r['data']['june']))
            for r in data['tables']['taxonomy.annual_details']},{(False,False),(False,True),(True,False),(True,True)})
        self.assertEqual({r['category'] for r in data['tables']['taxonomy.versions']},
            {'year','fostering','autumn','spring','conference'})

    def test_academic_year_is_explicit_and_handles_january(self):
        self.assertEqual(build(date(2027,1,1))['academic_year'],2026)
        self.assertEqual(build(date(2027,9,1))['academic_year'],2027)

    def test_participation_marks_do_not_follow_event_dates(self):
        winter = build(date(2026,12,21))
        spring = build(date(2027,3,24))
        self.assertEqual(winter['tables']['hub.participation_marks'],
            spring['tables']['hub.participation_marks'])
        self.assertEqual(len(winter['tables']['hub.participation_marks']),2)

    def test_checked_in_json_and_csv_match_the_generator(self):
        data = build(date(2026,12,21))
        self.assertEqual(jsonlib.loads(Path('docs/demo/synthetic-v1.json').read_text(encoding='utf-8')),data)
        with Path('docs/demo/cases.csv').open(encoding='utf-8-sig',newline='') as stream:
            rows = list(csv.DictReader(stream,delimiter=';'))
        self.assertEqual(len(rows),16)
        self.assertEqual(rows[-1]['Аккаунт преподавателя'],'teacher-heavy')

    def test_archived_projects_are_not_published_and_invalid_state_is_rejected(self):
        data = build(date(2026,12,21))
        projects = {row['id']:row for row in data['tables']['hub.projects']}
        archived = [row for row in data['tables']['hub.project_specs'] if row['archived']]
        self.assertEqual(len(archived), 2)
        self.assertTrue(all(not projects[row['project_id']]['published'] for row in archived))
        projects[archived[0]['project_id']]['published'] = True
        with self.assertRaisesRegex(ValueError, 'Архивный проект'):
            validate(data)

    def test_exported_cases_preserve_anonymous_labels_and_linked_ids(self):
        data = build(date(2026,12,21))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'nested' / 'cases.csv'
            write_cases(data,path)
            with path.open(encoding='utf-8-sig',newline='') as stream:
                rows = list(csv.DictReader(stream,delimiter=';'))
        self.assertEqual(len(rows),16)
        self.assertEqual(rows[0]['Имя преподавателя'],'Преподаватель А')
        self.assertEqual(rows[0]['План'],data['cases'][0]['plan_id'])
        self.assertEqual(rows[0]['Задача'],data['cases'][0]['task_code'])

    def test_demo_names_are_readable_without_changing_fixture_identities(self):
        rows = build(date(2026,12,21))['tables']
        profiles = {r['subject']: r for r in rows['hub.profiles']}
        self.assertEqual(profiles['teacher-a']['display_name'], 'Преподаватель А')
        self.assertEqual(profiles['supervisor-a']['display_name'], 'Руководитель А')
        self.assertEqual(profiles['teacher-heavy']['display_name'], 'Преподаватель Р')
        self.assertEqual(profiles['teacher-empty']['display_name'], 'Преподаватель С')
        self.assertEqual(profiles['admin']['display_name'], 'Администратор')
        self.assertEqual(profiles['editor']['display_name'], 'Редактор справочников')
        self.assertEqual({r['display_name'] for r in profiles.values()},
            {'Преподаватель ' + letter for letter in 'АБВГДЕЖЗИКЛМНОПРС'} |
            {'Руководитель ' + letter for letter in 'АБВ'} | {'Администратор', 'Редактор справочников'})
        self.assertEqual(profiles['teacher-a']['id'], identifier('profile/teacher-a'))
        self.assertEqual(len({r['display_name'] for r in profiles.values()}), 22)
        for table in ('hub.projects', 'hub.plan_activities', 'hub.manual_achievements'):
            self.assertTrue(all(not r['title'].startswith('SYN') and r['title'].endswith(')') for r in rows[table]))
        self.assertTrue(all('SYN-' not in r['goal'] for r in rows['hub.plans']))
        self.assertTrue(all('SYN-' not in r['agreements'] for r in rows['hub.meetings']))

    def test_committees_and_conference_are_options_not_duplicate_test_cases(self):
        data = build(date(2026,12,21))
        references = data['tables']['taxonomy.versions']
        identities = {(r['category'],r['code'],r['version']) for r in references}
        for category in ['autumn','spring','conference']:
            current = [r for r in references if r['category'] == category and r['year'] == 2026 and r['active']]
            self.assertEqual(len(current),1)
            self.assertTrue(any(r['category'] == category and not r['active'] for r in references))
            self.assertTrue(any(r['category'] == category and r['year'] == 2025 for r in references))
        for annual in data['tables']['taxonomy.annual_details']:
            for pick in annual['data']['choices']:
                self.assertIn((pick['category'],pick['code'],pick['version']),identities)

    def test_examples_have_distinct_work_and_extended_catalog_coverage(self):
        data = build(date(2026,12,21))
        rows = data['tables']
        self.assertEqual(len([r for r in rows['hub.catalog_cards'] if '.invalid' in r['source_url']]),12)
        self.assertEqual(sum(r['published'] for r in rows['hub.catalog_cards']),17)
        self.assertGreaterEqual(sum(r['starts_on'] is None for r in rows['hub.catalog_cards']),2)
        self.assertGreaterEqual(sum(bool(r['starts_on'] and r['starts_on'] < '2026-12-21')
                                    for r in rows['hub.catalog_cards']),3)
        self.assertEqual(len({r['roles'] for r in rows['hub.project_specs']}),17)
        self.assertEqual(len({r['description'] for r in rows['hub.projects']}),21)
        tasks = [r for r in rows['taxonomy.versions'] if r['category']=='fostering']
        self.assertEqual(len({r['description'] for r in tasks}),16)
        self.assertTrue(all('Ожидаемый результат:' in r['description'] for r in tasks))

    def test_empty_and_heavy_profiles_cover_extreme_record_volumes(self):
        data = build(date(2026,12,21))
        tables = data['tables']
        profiles = {r['subject']:r for r in tables['hub.profiles']}
        empty_id = profiles['teacher-empty']['id']
        heavy_id = profiles['teacher-heavy']['id']
        self.assertFalse(any(r['owner_id']==empty_id for r in tables['hub.plans']))
        self.assertTrue(any(r['owner_id']==profiles['supervisor-a']['id'] for r in tables['hub.plans']))
        heavy_plan = next(r['id'] for r in tables['hub.plans']
                          if r['owner_id']==heavy_id and r['start_year']==2026)
        self.assertGreaterEqual(sum(r['plan_id']==heavy_plan for r in tables['hub.plan_activities']),20)
        self.assertGreaterEqual(sum(r['owner_id']==heavy_id for r in tables['hub.manual_achievements']),20)
        self.assertGreaterEqual(sum(r['applicant_id']==heavy_id for r in tables['hub.project_applications']),20)
        self.assertEqual({r['action'] for r in tables['hub.planning_changes']},{'cancel','edit','replan'})
        self.assertEqual(len(data['evidence_events']),2)
        self.assertEqual(sum(r['enabled'] for r in tables['hub.reminder_settings']),15)
        self.assertEqual({r['status'] for r in tables['hub.project_transfers']},{'pending','closed'})
        self.assertEqual(len(tables['hub.shared_achievements']),1)

    def test_unsafe_targets_and_inconsistent_capacity_are_rejected(self):
        data = build(date(2026,12,21))
        data['tables']['hub.profiles'][0]['provider'] = 'staff'
        with self.assertRaises(ValueError):
            validate(data)
        data = build(date(2026,12,21))
        data['cases'][0]['occupied'] = 2
        with self.assertRaises(ValueError):
            validate(data)
        data = build(date(2026,12,21))
        data['tables']['hub.credentials'] = []
        with self.assertRaises(ValueError):
            validate(data)

    def test_catalog_fields_and_capacity_are_checked_against_authoritative_rows(self):
        data = build(date(2026,12,21))
        data['tables']['hub.catalog_cards'][0]['source_url'] = 'malformed'
        with self.assertRaises(ValueError):
            validate(data)
        data = build(date(2026,12,21))
        data['tables']['hub.catalog_cards'][0]['catalog_kind'] = None
        data['tables']['hub.catalog_revisions'][0]['catalog_kind'] = None
        with self.assertRaisesRegex(ValueError, 'условия публикации'):
            validate(data)
        data = build(date(2026,12,21))
        task = next(row for row in data['tables']['taxonomy.versions']
            if row['category'] == 'fostering' and row['code'] == data['cases'][0]['task_code'])
        task['capacity'] = 1
        with self.assertRaisesRegex(ValueError, 'Вместимость'):
            validate(data)


@unittest.skipUnless(os.environ.get('FTTC_DATASET_TESTS') == '1', 'Requires an empty isolated migrated fttc_test')
class DatabaseChecks(unittest.TestCase):
    def cleanup_dataset(self, engine, data, preserved_catalog_ids, test_created_catalog_ids):
        from sqlalchemy import MetaData, Table, delete, text
        from app.demo_dataset import TABLES
        metadata = MetaData()
        with engine.begin() as conn:
            definitions = {name:Table(name.split('.')[1],metadata,schema=name.split('.')[0],autoload_with=conn)
                for name in TABLES}
            profiles = data['tables']['hub.profiles']
            owner_ids = [row['id'] for row in profiles]
            basis_ids = [item['event']['basis_id'] for item in data['evidence_events']]
            card_ids = [str(row['id']) for row in data['tables']['hub.catalog_cards']]
            removable_card_ids = [value for value in card_ids if value not in preserved_catalog_ids]
            achievement_ids = [row['id'] for row in data['tables']['hub.manual_achievements']]
            if basis_ids:
                for table in ('outbox','grants','reviews','history','deliveries'):
                    conn.execute(text(f'DELETE FROM evidence.{table} WHERE basis_id = ANY(:ids)'),{'ids':basis_ids})
                conn.execute(text('DELETE FROM evidence.sources WHERE id = ANY(:ids)'),{'ids':basis_ids})
            if owner_ids:
                conn.execute(text('DELETE FROM evidence.links WHERE owner_id = ANY(:ids)'),{'ids':owner_ids})
                conn.execute(text('DELETE FROM evidence.results WHERE owner_id = ANY(:ids)'),{'ids':owner_ids})
                conn.execute(text('DELETE FROM hub.notifications WHERE recipient_id = ANY(:ids)'),{'ids':owner_ids})
                conn.execute(text('DELETE FROM hub.notification_events WHERE recipient_id = ANY(:ids)'),{'ids':owner_ids})
            if removable_card_ids:
                conn.execute(text('DELETE FROM hub.catalog_decisions WHERE card_id = ANY(:ids)'),
                    {'ids':removable_card_ids})
            if owner_ids and achievement_ids:
                conn.execute(text('DELETE FROM hub.achievement_decisions WHERE owner_id = ANY(:owners) AND id = ANY(:ids)'),
                    {'owners':owner_ids,'ids':achievement_ids})
            for name in reversed(TABLES):
                table = definitions[name]
                if name == 'hub.profiles' and test_created_catalog_ids:
                    conn.execute(text('DELETE FROM hub.participation_marks WHERE participation_id IN '
                        '(SELECT id FROM hub.catalog_participations WHERE card_id = ANY(:ids))'),
                        {'ids':list(test_created_catalog_ids)})
                    conn.execute(text('DELETE FROM hub.planning_changes WHERE participation_id IN '
                        '(SELECT id FROM hub.catalog_participations WHERE card_id = ANY(:ids))'),
                        {'ids':list(test_created_catalog_ids)})
                    conn.execute(text('DELETE FROM hub.catalog_participations WHERE card_id = ANY(:ids)'),
                        {'ids':list(test_created_catalog_ids)})
                    conn.execute(text('DELETE FROM hub.catalog_favorites WHERE card_id = ANY(:ids)'),
                        {'ids':list(test_created_catalog_ids)})
                    conn.execute(text('DELETE FROM hub.catalog_decisions WHERE card_id = ANY(:ids)'),
                        {'ids':list(test_created_catalog_ids)})
                    conn.execute(text('DELETE FROM hub.catalog_revisions WHERE card_id = ANY(:ids)'),
                        {'ids':list(test_created_catalog_ids)})
                    conn.execute(text('DELETE FROM hub.catalog_cards WHERE id = ANY(:ids)'),
                        {'ids':list(test_created_catalog_ids)})
                for row in data['tables'][name]:
                    if name == 'taxonomy.versions' and row.get('author') != identifier('profile/admin'):
                        continue
                    if name in ('hub.catalog_cards','hub.catalog_revisions','hub.catalog_decisions',
                                'hub.catalog_logistics','hub.registration_deadlines'):
                        object_id = row.get('id',row.get('card_id'))
                        if str(object_id) in preserved_catalog_ids:
                            continue
                    key = [column for column in table.primary_key.columns]
                    if not all(column.name in row for column in key):
                        continue
                    conn.execute(delete(table).where(*(column == row[column.name] for column in key)))
            conn.execute(text('DELETE FROM hub.sessions WHERE profile_id = ANY(:ids)'),{'ids':owner_ids})
            conn.execute(text('DELETE FROM hub.demo_dataset_imports WHERE dataset=:dataset'),
                {'dataset':data['format']})
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM hub.profiles')),0)
        engine.dispose()

    def test_load_rollback_repeat_manual_edit_and_object_access(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import IntegrityError
        from app.database import database_url
        from app.main import create_app

        engine = create_engine(database_url('fttc_migrator'), hide_parameters=True)
        config = Path('local-login.example.toml')
        data = build(date(2026,12,21))
        created_catalog_ids = set()
        def count():
            with engine.connect() as conn:
                self.assertEqual(conn.scalar(text('SELECT current_database()')),'fttc_test')
                return conn.scalar(text('SELECT count(*) FROM hub.profiles'))
        self.assertEqual(count(),0, 'Use a fresh dedicated database; this test never deletes existing data')
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT count(*) FROM hub.catalog_cards')),0,
                'Use a fresh dedicated database; this test never deletes existing data')
        real_urls = [row['source_url'] for row in data['tables']['hub.catalog_cards'] if '.invalid' not in row['source_url']]
        self.addCleanup(self.cleanup_dataset,engine,data,set(),created_catalog_ids)
        editor = next(row for row in data['tables']['hub.profiles'] if row['subject']=='editor')
        with engine.begin() as conn:
            conn.execute(text("""INSERT INTO hub.profiles (id,provider,subject,display_name,roles,active)
                VALUES (:id,'local-synthetic','editor','Редактор справочников',ARRAY['teacher'],true)"""),
                {'id':editor['id']})
            conn.execute(text('INSERT INTO hub.catalog_editors (profile_id) VALUES (:id)'),{'id':editor['id']})
        draft_card_ids = []
        with local_client(create_app(local_login=True)) as editor_client:
            self.assertEqual(editor_client.post('/api/auth/local-login',json={'account':'editor'},
                headers={'X-FTTC-Action':'session'}).status_code,204)
            for source_url in real_urls[:2]:
                sample = next(row for row in data['tables']['hub.catalog_cards'] if row['source_url']==source_url)
                revision = next(row for row in data['tables']['hub.catalog_revisions']
                    if row['card_id']==sample['id'])
                logistics = next(row for row in data['tables']['hub.catalog_logistics']
                    if row['card_id']==sample['id'])
                deadline = next((row for row in data['tables']['hub.registration_deadlines']
                    if row['card_id']==sample['id']),{})
                created = editor_client.post('/api/catalog-cards',json={**{k:revision[k] for k in
                    ('title','catalog_kind','starts_on','ends_on','source_url','card_type','tracks')},
                    **{k:logistics[k] for k in ('venue','event_format')},
                    'registration_until':deadline.get('registration_until')},headers={'X-FTTC-Action':'edit'})
                self.assertEqual(created.status_code,201,created.text)
                created_id = created.json()['id']
                created_catalog_ids.add(created_id)
                draft_card_ids.append(created_id)
                if len(draft_card_ids) == 1:
                    published = editor_client.put(f"/api/catalog-cards/{created_id}/publication?version=1",
                        json={'published':True},headers={'X-FTTC-Action':'edit'})
                    self.assertEqual(published.status_code,200,published.text)
                    self.assertEqual(published.json()['version'],2)
        self.assertEqual(count(),1)
        with self.assertRaisesRegex(ValueError, 'публикации'):
            load(data,config,True)
        self.assertEqual(count(),1, 'Unpublished matching cards must stop the load before writes')
        with local_client(create_app(local_login=True)) as editor_client:
            self.assertEqual(editor_client.post('/api/auth/local-login',json={'account':'editor'},
                headers={'X-FTTC-Action':'session'}).status_code,204)
            published = editor_client.put(f"/api/catalog-cards/{draft_card_ids[1]}/publication?version=1",
                json={'published':True},headers={'X-FTTC-Action':'edit'})
            self.assertEqual(published.status_code,200,published.text)
            self.assertEqual(published.json()['version'],2)
        broken = copy.deepcopy(data)
        broken['tables']['hub.meetings'][0]['plan_id'] = identifier('nonexistent-plan')
        with self.assertRaises(IntegrityError):
            load(broken, config, True)
        self.assertEqual(count(),1, 'Partial failure must roll back earlier inserts')
        self.assertFalse(load(data,config)['applied'])
        self.assertEqual(count(),1, 'Dry run must not persist data')
        first = load(data,config,True)
        self.assertEqual(first['inserted']['hub.profiles'],21)
        self.assertEqual(first['inserted']['hub.catalog_cards'],17)
        self.assertEqual(first['inserted']['hub.catalog_decisions'],17)
        self.assertEqual(first['inserted']['hub.achievement_decisions'],48)
        self.assertEqual(first['evidence'],['confirmed','review'])
        self.assertEqual(count(),22)
        with engine.connect() as conn:
            self.assertTrue(conn.scalar(text('SELECT EXISTS(SELECT FROM hub.demo_dataset_imports WHERE dataset=:dataset)'),
                {'dataset':data['format']}))
            mapped_card = conn.execute(text('SELECT card_id,card_version FROM hub.catalog_participations WHERE id=:id'),
                {'id':identifier('participation/2')}).one()
            self.assertEqual((str(mapped_card.card_id),mapped_card.card_version),(draft_card_ids[0],2))
        self.assertEqual(sum(load(data,config,True)['inserted'].values()),0)
        case_a, case_b = first['cases'][:2]
        with engine.begin() as conn:
            conn.execute(text('UPDATE hub.projects SET title=:title WHERE id=:id'),
                {'id':case_a['project_id'],'title':'SYN: ручная правка оператора'})
        self.assertEqual(sum(load(data,config,True)['inserted'].values()),0)
        with engine.begin() as conn:
            self.assertEqual(conn.scalar(text('SELECT title FROM hub.projects WHERE id=:id'),
                {'id':case_a['project_id']}),'SYN: ручная правка оператора')
            for case in first['cases']:
                occupied = conn.scalar(text('SELECT occupied FROM taxonomy.task_places WHERE code=:code'),
                    {'code':case['task_code']}) or 0
                self.assertEqual(occupied,case['occupied'])
            favorite_card = conn.scalar(text('SELECT card_id FROM hub.catalog_favorites WHERE owner_id=:owner'),
                {'owner':identifier('profile/teacher-a')})
            conn.execute(text('DELETE FROM hub.catalog_favorites WHERE owner_id=:owner AND card_id=:card'),
                {'owner':identifier('profile/teacher-a'),'card':favorite_card})
            conn.execute(text('DELETE FROM hub.plan_tracks WHERE plan_id=:plan AND code=\'extra_2\''),
                {'plan':identifier('plan/teacher-a/2026')})
        self.assertEqual(sum(load(data,config,True)['inserted'].values()),0)
        with engine.connect() as conn:
            self.assertIsNone(conn.scalar(text('SELECT card_id FROM hub.catalog_favorites WHERE owner_id=:owner'),
                {'owner':identifier('profile/teacher-a')}))
            self.assertIsNone(conn.scalar(text('SELECT code FROM hub.plan_tracks WHERE plan_id=:plan AND code=\'extra_2\''),
                {'plan':identifier('plan/teacher-a/2026')}))

        def login(client, role):
            self.assertEqual(client.post('/api/auth/local-login',json={'account':role},
                headers={'X-FTTC-Action':'session'}).status_code,204)
        with local_client(create_app(local_login=True)) as client:
            login(client,'teacher-a')
            for case in first['cases'][10:12]:
                self.assertEqual(client.get('/api/projects/' + case['project_id']).status_code,404)
            self.assertEqual(client.get('/api/plans/' + case_a['plan_id']).status_code,200)
            self.assertEqual(client.get('/api/plans/' + case_b['plan_id']).status_code,404)
            self.assertEqual(client.get('/api/plans/' + case_a['plan_id'] + '/annual').status_code,200)
            self.assertEqual(client.get('/api/meetings/' + case_a['meeting_id']).status_code,404)
            released = client.get('/api/outcomes/' + case_a['release_id'])
            self.assertEqual(released.status_code,200)
            private_comment = data['tables']['hub.meetings'][0]['staff_comment']
            self.assertNotIn(private_comment,released.text)
            draft_response = client.get('/api/plan-drafts/' + case_a['next_year_draft_id'])
            self.assertEqual(draft_response.status_code,200)
            draft = draft_response.json()
            line = draft['lines'][0]
            adoption = {'plan_id':draft['plan_id'], 'start_year':draft['start_year'],
                'plan_version':draft['plan_version'], 'revision':draft['revision'], 'choices':[
                    {'line_id':line['line_id'], 'release_id':line['release_id'], 'revision':line['revision'],
                     'activity':{'title':line['text'],'kind':'training','track':'learning',
                         'due_date':line['due_date'],'description':None}}]}
            before = len(client.get('/api/plans/' + draft['plan_id']).json()['activities'])
            for _ in range(2):
                response = client.post('/api/plan-drafts/' + draft['id'] + '/apply', json=adoption,
                    headers={'X-FTTC-Action':'edit'})
                self.assertEqual(response.status_code,204,response.text)
            self.assertEqual(len(client.get('/api/plans/' + draft['plan_id']).json()['activities']),before + 1)
            self.assertEqual(client.get('/api/projects/' + case_a['project_id'] + '/applications').status_code,200)
            for kind, card_type in [('internal','Курс'),('external','Конференция')]:
                response = client.post('/api/catalog-cards/search',json={'kind':kind,'types':[card_type]})
                self.assertEqual(response.status_code,200)
                self.assertGreater(response.json()['total'],0)
            portfolio = client.get('/api/portfolio/evidence')
            self.assertEqual(portfolio.status_code,200)
            self.assertEqual(sum(item['confirmed'] for item in portfolio.json()),1)
            for path in ['/api/participations','/api/achievements','/api/notifications','/api/colleagues/sharing']:
                response = client.get(path)
                self.assertEqual(response.status_code,200,response.text)
            self.assertEqual(client.post('/api/colleagues/search',json={}).status_code,200)
            login(client,'supervisor-a')
            self.assertEqual(client.get('/api/meetings/' + case_a['meeting_id']).status_code,200)
            self.assertEqual(client.get('/api/meetings/' + case_b['meeting_id']).status_code,404)
            self.assertEqual(client.get('/api/meetings/' + case_a['meeting_id'] + '/outcomes').status_code,200)
            login(client,'supervisor-b')
            self.assertEqual(client.get('/api/meetings/' + case_a['meeting_id']).status_code,404)
            login(client,'editor')
            self.assertEqual(client.get('/api/catalog-cards/' + identifier('card/internal/12')).status_code,200)
            review_queue = client.get('/api/catalog-cards/review')
            self.assertEqual(review_queue.status_code,200)
            self.assertEqual({item['review']['state'] for item in review_queue.json()['items']},
                {'draft','withdrawn'})
            evidence_queue = client.get('/api/portfolio/reviews')
            self.assertEqual(evidence_queue.status_code,200)
            self.assertEqual(len(evidence_queue.json()),1)


if __name__ == '__main__':
    unittest.main()
