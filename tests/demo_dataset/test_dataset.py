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

from app.demo_dataset import build, identifier, load, replace_ids, validate, write_cases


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
        yield SimpleNamespace(get=lambda path:request('GET',path),post=lambda path,**kw:request('POST',path,**kw))
    finally:
        server.should_exit = True
        thread.join(timeout=5)
        listener.close()


class DatasetChecks(unittest.TestCase):
    def test_build_is_reproducible_and_covers_fltc_fields(self):
        data = build(date(2026,12,21))
        self.assertEqual(data, build(date(2026,12,21)))
        counts = validate(data)
        self.assertEqual(counts['hub.profiles'],20)
        self.assertEqual(counts['hub.catalog_cards'],11)
        self.assertEqual(counts['hub.meetings'],15)
        self.assertEqual({c['seat_case'] for c in data['cases']},{'free','last','full'})
        self.assertEqual({r['data']['signed'] for r in data['tables']['taxonomy.annual_details']},{None,False,True})
        self.assertEqual({(bool(r['data']['january']),bool(r['data']['june']))
            for r in data['tables']['taxonomy.annual_details']},{(False,False),(False,True),(True,False),(True,True)})
        self.assertEqual({r['category'] for r in data['tables']['taxonomy.versions']},
            {'year','fostering','autumn','spring','conference'})

    def test_academic_year_is_explicit_and_handles_january(self):
        self.assertEqual(build(date(2027,1,1))['academic_year'],2026)
        self.assertEqual(build(date(2027,9,1))['academic_year'],2027)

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
        self.assertEqual(len(rows),15)
        self.assertEqual(rows[0]['Имя преподавателя'],'Преподаватель А')
        self.assertEqual(rows[0]['План'],data['cases'][0]['plan_id'])
        self.assertEqual(rows[0]['Задача'],data['cases'][0]['task_code'])

    def test_demo_names_are_readable_without_changing_fixture_identities(self):
        rows = build(date(2026,12,21))['tables']
        profiles = {r['subject']: r for r in rows['hub.profiles']}
        self.assertEqual(profiles['teacher-a']['display_name'], 'Преподаватель А')
        self.assertEqual(profiles['supervisor-a']['display_name'], 'Руководитель А')
        self.assertEqual(profiles['admin']['display_name'], 'Администратор')
        self.assertEqual(profiles['editor']['display_name'], 'Редактор справочников')
        self.assertEqual({r['display_name'] for r in profiles.values()},
            {'Преподаватель ' + letter for letter in 'АБВГДЕЖЗИКЛМНОП'} |
            {'Руководитель ' + letter for letter in 'АБВ'} | {'Администратор', 'Редактор справочников'})
        self.assertEqual(profiles['teacher-a']['id'], identifier('profile/teacher-a'))
        self.assertEqual(len({r['display_name'] for r in profiles.values()}), 20)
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

    def test_examples_have_distinct_work_and_only_four_synthetic_catalog_cards(self):
        data = build(date(2026,12,21))
        rows = data['tables']
        self.assertEqual(len([r for r in rows['hub.catalog_cards'] if '.invalid' in r['source_url']]),4)
        self.assertEqual(len({r['roles'] for r in rows['hub.project_specs']}),15)
        self.assertEqual(len({r['description'] for r in rows['hub.projects']}),15)
        tasks = [r for r in rows['taxonomy.versions'] if r['category']=='fostering']
        self.assertEqual(len({r['description'] for r in tasks}),15)
        self.assertTrue(all('Ожидаемый результат:' in r['description'] for r in tasks))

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


@unittest.skipUnless(os.environ.get('FTTC_DATASET_TESTS') == '1', 'Requires an empty isolated migrated fttc_test')
class DatabaseChecks(unittest.TestCase):
    def test_load_rollback_repeat_manual_edit_and_object_access(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.exc import IntegrityError
        from app.database import database_url
        from app.main import create_app

        engine = create_engine(database_url('fttc_migrator'), hide_parameters=True)
        config = Path('local-login.example.toml')
        data = build(date(2026,12,21))
        def count():
            with engine.connect() as conn:
                self.assertEqual(conn.scalar(text('SELECT current_database()')),'fttc_test')
                return conn.scalar(text('SELECT count(*) FROM hub.profiles'))
        self.assertEqual(count(),0, 'Use a fresh dedicated database; this test never deletes existing data')
        broken = copy.deepcopy(data)
        broken['tables']['hub.meetings'][0]['plan_id'] = identifier('nonexistent-plan')
        with self.assertRaises(IntegrityError):
            load(broken, config, True)
        self.assertEqual(count(),0, 'Partial failure must roll back earlier inserts')
        self.assertFalse(load(data,config)['applied'])
        self.assertEqual(count(),0, 'Dry run must not persist data')
        first = load(data,config,True)
        self.assertEqual(first['inserted']['hub.profiles'],20)
        self.assertEqual(first['inserted']['hub.catalog_cards'],11)
        self.assertEqual(count(),20)
        self.assertEqual(sum(load(data,config,True)['inserted'].values()),0)
        real = next(r for r in data['tables']['hub.catalog_cards'] if '.invalid' not in r['source_url'])
        different_id = replace_ids(data,{real['id']:identifier('same-real-edition-different-export-id')})
        self.assertEqual(sum(load(different_id,config,True)['inserted'].values()),0)
        case_a, case_b = first['cases'][:2]
        with engine.begin() as conn:
            conn.execute(text('UPDATE hub.projects SET title=:title WHERE id=:id'),
                {'id':case_a['project_id'],'title':'SYN: ручная правка оператора'})
        self.assertEqual(sum(load(data,config,True)['inserted'].values()),0)
        with engine.connect() as conn:
            self.assertEqual(conn.scalar(text('SELECT title FROM hub.projects WHERE id=:id'),
                {'id':case_a['project_id']}),'SYN: ручная правка оператора')
            for case in first['cases']:
                occupied = conn.scalar(text('SELECT occupied FROM taxonomy.task_places WHERE code=:code'),
                    {'code':case['task_code']}) or 0
                self.assertEqual(occupied,case['occupied'])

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
                self.assertEqual(response.json()['total'],4)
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
        engine.dispose()


if __name__ == '__main__':
    unittest.main()
