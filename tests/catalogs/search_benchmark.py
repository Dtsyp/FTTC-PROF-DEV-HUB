"""Bounded SQL-only search measurement; every inserted example is rolled back.

Run from the repository root: python -m tests.catalogs.search_benchmark --cards 1000
Use an isolated, migrated fttc_test with profiles prepared by app.seed.
This measures SQL and result retrieval, not HTTP, authorization, concurrency or an SLO.
"""
import argparse
import json
import time
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, text

from app.catalogs import CatalogSearch, find_cards
from app.config import read_config
from app.database import database_url


class SyntheticReader:
    """Use a known fixture actor on the same connection as uncommitted examples."""
    def __init__(self, connection):
        self.connection = connection

    def one(self, statement, **params):
        actor = """WITH actor AS (
            SELECT id, roles FROM hub.profiles
            WHERE provider='local-synthetic' AND subject='teacher-a' AND active
              AND 'teacher'=ANY(roles)
        ) """
        return dict(self.connection.execute(text(actor + statement), params).mappings().one())


def measure(cards, repeats, config):
    if not 1 <= cards <= 5000 or not 1 <= repeats <= 10:
        raise ValueError('Допустимо 1–5000 карточек и 1–10 повторов')
    if not read_config(config).local_login:
        raise ValueError('Нужна конфигурация local-synthetic')
    prefix = f'https://example.invalid/search-benchmark/{uuid4()}/'
    engine = create_engine(database_url('fttc_migrator'), hide_parameters=True)
    try:
        with engine.connect() as connection:
            if connection.scalar(text('SELECT current_database()')) != 'fttc_test':
                raise ValueError('Нужна изолированная БД fttc_test')
            if connection.scalar(text("SELECT EXISTS(SELECT FROM hub.profiles WHERE provider <> 'local-synthetic')")):
                raise ValueError('В БД есть несинтетические профили')
            if connection.scalar(text("""SELECT count(*) FROM hub.profiles
                    WHERE provider='local-synthetic' AND subject IN ('teacher-a','editor')
                      AND active AND 'teacher'=ANY(roles)""")) != 2:
                raise ValueError('Сначала подготовьте тестовые профили командой app.seed')
            baseline = connection.scalar(text('SELECT count(*) FROM hub.catalog_cards'))
            connection.rollback()
            transaction = connection.begin()
            try:
                connection.execute(text("""
                    INSERT INTO hub.catalog_cards(id,title,catalog_kind,starts_on,source_url,published)
                    SELECT gen_random_uuid(),'Занятия для педагогов · SQL-BENCH-'||n,'internal',NULL,
                           :prefix||n,true FROM generate_series(1,:cards) n
                """), {'prefix':prefix, 'cards':cards})
                connection.execute(text("""
                    INSERT INTO hub.catalog_revisions
                        (card_id,version,action,actor_id,edited_by,state,title,catalog_kind,source_url,card_type,tracks)
                    SELECT c.id,c.version,'publish',p.id,p.id,'published',c.title,c.catalog_kind,
                           c.source_url,'Курс',ARRAY['learning']
                    FROM hub.catalog_cards c CROSS JOIN hub.profiles p
                    WHERE c.source_url LIKE :prefix||'%' AND p.provider='local-synthetic' AND p.subject='editor'
                """), {'prefix':prefix})
                connection.execute(text("""
                    INSERT INTO hub.catalog_logistics(card_id,version,venue,event_format)
                    SELECT id,version,'Writing workshops','Дистанционные занятия'
                    FROM hub.catalog_cards WHERE source_url LIKE :prefix||'%'
                """), {'prefix':prefix})
                results = []
                for filters in (CatalogSearch(), CatalogSearch(q='дистанционный',sort='relevance'),
                                CatalogSearch(q='воркшоп',sort='relevance'), CatalogSearch(q='несуществующийтермин')):
                    samples = []
                    for _ in range(repeats):
                        started = time.perf_counter()
                        result = find_cards(SyntheticReader(connection), filters)
                        samples.append(round((time.perf_counter()-started)*1000,1))
                    results.append({'query':filters.q,'sort':filters.sort,'total':result['total'],'milliseconds':samples})
            finally:
                transaction.rollback()
            if connection.scalar(text('SELECT count(*) FROM hub.catalog_cards WHERE source_url LIKE :prefix||\'%\''),
                                 {'prefix':prefix}) != 0:
                raise RuntimeError('Записи замера остались в БД')
            return {'added_cards':cards,'baseline_cards':baseline,'sql_only':True,
                    'rollback_verified':True,'results':results}
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cards', type=int, default=1000)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--config', type=Path, default=Path('local-login.example.toml'))
    args = parser.parse_args()
    if not 1 <= args.cards <= 5000 or not 1 <= args.repeats <= 10:
        parser.error('Допустимо 1–5000 карточек и 1–10 повторов')
    print(json.dumps(measure(args.cards,args.repeats,args.config),ensure_ascii=False))


if __name__ == '__main__':
    main()
