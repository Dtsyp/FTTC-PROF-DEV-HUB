// Loaded exclusively by the offline entry point. Unsupported paths never fall back to XHR.
import { AxiosError, type AxiosAdapter } from 'axios';
import kinds from '../../app/achievement_types.json';
import catalogSynonyms from '../../app/catalog_synonyms.json';
import { http } from '../src/session';
import type { components } from '../src/schema';
import {
  cards, employees, manual, meeting, meetings, newPlan, nextId, participation, plans, project, projects,
  records, supervisor, teacher,
} from './fixtures';

type Schema = components['schemas'];
type Plan = Schema['AnnualPlan'];
type Role = 'teacher' | 'supervisor';
const achievements = new Map<string, Schema['Achievement']>();
const commands = new Map<string, { id: string; data: string }>();
const favorites = new Set<string>();
const receipts = new Map<string, string>();
const list = <T>(items: T[]) => ({ items, total: items.length });
const selected = (plan: Plan) => plan.tracks.filter(track => track.selected);

function summary(plan: Plan, actor: string) {
  const { activities, tracks, ...fields } = plan;
  return { ...fields, editable: plan.owner_id === actor };
}

// Derive the catalog part of the plan on every read, including after a mark is withdrawn.
function detail(plan: Plan, actor: string): Plan {
  const entries = records.filter(item => item.active && item.plan_id === plan.id).map<Schema['PlanActivity']>(item => ({
    id: item.id, track: item.track, kind: item.kind, title: item.title, due_date: item.due_date,
    source: 'catalog', description: null, result: item.marked ? 'отмечено преподавателем' : null,
    marked: item.marked, card_id: item.card_id, version: item.version,
  }));
  return { ...summary(plan, actor), tracks: plan.tracks,
    activities: [...plan.activities, ...entries].sort((a, b) => a.due_date.localeCompare(b.due_date)) };
}

// The standalone demo has no FastAPI. Mirror the search endpoint only in this adapter.
function searchCards(items: Schema['CatalogCard'][], filters: Schema['CatalogSearch'], names: Record<string,string>) {
  const { kind, favorites, dates, starts_on, ends_on, types = [], tracks = [], q } = filters;
  const words = q.toLocaleLowerCase('ru').split(/\s+/).filter(Boolean);
  const variants = words.map(word => catalogSynonyms.find(group => group.includes(word)) ?? [word]);
  const found = items.filter(card => {
    if (kind && card.catalog_kind !== kind) return false;
    if (favorites && !card.favorite) return false;
    if (dates && card.time_group !== dates) return false;
    if (starts_on && (!card.starts_on || (card.ends_on ?? card.starts_on) < starts_on)) return false;
    if (ends_on && (!card.starts_on || card.starts_on > ends_on)) return false;
    if (types.length && !types.includes(card.card_type ?? 'none')) return false;
    const labels = card.tracks.length ? card.tracks : ['none'];
    if (tracks.length && !labels.some(code => tracks.includes(code))) return false;
    const text = [card.title, card.card_type, ...card.tracks.map(code => names[code] ?? '')].join(' ').toLocaleLowerCase('ru');
    return variants.every(group => group.some(word => text.includes(word)));
  });
  const score = (card: Schema['CatalogCard']) => variants.filter(group =>
    group.some(word => card.title.toLocaleLowerCase('ru').includes(word))).length;
  return found.sort((a,b) => (filters.sort === 'title' ? a.title.localeCompare(b.title,'ru')
    : filters.sort === 'relevance' ? score(b)-score(a) : 0) || items.indexOf(a)-items.indexOf(b));
}

function adapterFor(role: Role): AxiosAdapter {
  const teaching = role === 'teacher';
  const actor = teaching ? teacher : supervisor;
  return async config => {
    const { pathname, searchParams } = new URL(config.url ?? '/', 'https://preview.invalid');
    const [, resource, id, sub, child, field] = pathname.split('/');
    const method = config.method;
    const read = method === 'get';
    const fields = typeof config.data === 'string' ? JSON.parse(config.data) : config.data;
    // Do not pass live references to the query cache or the forms.
    function reply(data: unknown, status = 200) {
      return { config, data: structuredClone(data), status, headers: {}, statusText: String(status) };
    }
    function fail(status = 404, detail = 'Запись недоступна'): never {
      throw new AxiosError(detail, undefined, config, undefined, reply({ detail }, status));
    }

    if (pathname === '/me') return reply({ ...actor, roles: [role] });
    if (pathname === '/health') return reply({ status: 'ok' });
    if (pathname === '/auth/options') return reply({ local_login: false });
    if (pathname === '/auth/logout') return reply(null, 204);

    if (resource === 'achievements' && teaching) {
      const tracks = Object.fromEntries(plans[0].tracks.map(track => [track.code, track.name]));
      if (read && id === 'options') return reply({ kinds, tracks });
      if (read && !id) return reply([...achievements.values()].sort((a, b) => b.starts_on.localeCompare(a.starts_on)));
      const old = achievements.get(id);
      if (read) return reply(old ?? fail());
      if (fields.expected_profile !== actor.id || (id && !old)) fail();
      const receipt = commands.get(fields.request_id);
      const data = JSON.stringify([id, fields]);
      if (receipt) return receipt.data === data ? reply(achievements.get(receipt.id)) : fail(409);
      if (old && old.version !== fields.version) fail(409, 'Запись уже изменилась.');
      const { request_id, expected_profile, ...values } = fields;
      const item: Schema['Achievement'] = {
        ...values, id: old?.id ?? nextId(), version: (old?.version ?? 0) + 1, origin: 'manual',
        track_name: tracks[fields.track], kind_name: kinds[fields.kind as keyof typeof kinds],
      };
      commands.set(request_id, { id: item.id, data });
      achievements.set(item.id, item);
      return reply(item, old ? 200 : 201);
    }

    const visible = plans.filter(p => teaching ? p.owner_id === actor.id : employees.some(e => e.id === p.owner_id));
    if (resource === 'plans') {
      if (!id && read) return reply(list(visible.map(p => summary(p, actor.id))));
      if (!id && teaching && method === 'post') {
        const year = fields.start_year;
        if (!Number.isInteger(year) || year < 1000 || year > 9998) fail(422, 'Проверьте учебный год.');
        const existing = visible.find(p => p.start_year === year);
        if (existing) return reply(summary(existing, actor.id));
        const plan = newPlan(teacher, year);
        plans.unshift(plan);
        return reply(summary(plan, actor.id), 201);
      }
      const plan = visible.find(p => p.id === id);
      if (!plan) fail();
      if (read && !sub) return reply(detail(plan, actor.id));
      if (!teaching) fail();
      if (method === 'put' && sub === 'tracks') {
        const codes: string[] = fields.extra_tracks;
        if (!codes.length) fail(422, 'Выберите дополнительный трек.');
        if (detail(plan, actor.id).activities.some(a => a.track !== 'learning' && !codes.includes(a.track))) {
          fail(409, 'Трек содержит активность и должен остаться в плане');
        }
        plan.tracks.forEach(t => { t.selected = t.code === 'learning' || codes.includes(t.code); });
        return reply(null, 204);
      }
      if (selected(plan).length < 2) fail(409, 'Сначала выберите дополнительный трек');
      if (method === 'patch' && !sub) {
        if (!fields.goal.trim()) fail(422, 'Укажите цель плана.');
        plan.goal = fields.goal.trim();
        return reply({ id, goal: plan.goal });
      }
      if (method === 'post' && sub === 'activities') {
        if (!selected(plan).some(t => t.code === fields.track) || !fields.title.trim()) fail(422, 'Проверьте трек и название.');
        const item = manual(fields);
        plan.activities.push(item);
        return reply({ id: item.id }, 201);
      }
      if (method === 'put' && sub === 'activities' && field === 'description') {
        const item = plan.activities.find(a => a.id === child);
        if (!item) fail();
        if (item.description !== fields.expected_description && item.description !== fields.description) {
          fail(409, 'Описание уже изменено.');
        }
        item.description = fields.description;
        return reply(null, 204);
      }
      if (method === 'patch' && sub === 'activities') {
        const item = plan.activities.find(a => a.id === child);
        if (!item) fail();
        if (!fields.result.trim()) fail(422, 'Укажите результат.');
        item.result = fields.result.trim();
        item.marked = true;
        return reply(null, 204);
      }
    }

    if (resource === 'employees' && !teaching) {
      if (!id && read) return reply(list(employees));
      if (!employees.some(e => e.id === id)) fail();
      const annual = visible.filter(p => p.owner_id === id);
      if (sub === 'annual-plans' && read) {
        if (!child) return reply(list(annual.map(p => ({ id: p.id, start_year: p.start_year }))));
        const plan = annual.find(p => p.id === child);
        return plan ? reply(detail(plan, actor.id)) : fail();
      }
      if (sub === 'meetings') {
        if (read) return reply(list(meetings.filter(m => m.employee_id === id)));
        const body: Schema['MeetingCreate'] = fields;
        const plan = annual.find(p => p.id === body.plan_id);
        if (!plan) fail();
        if (!body.agreements.trim() || !body.staff_comment.trim()) fail(422, 'Заполните итоги встречи.');
        const previous = receipts.get(body.request_id);
        if (previous) return reply({ id: previous, created: false });
        const item = meeting(plan, body);
        meetings.push(item);
        receipts.set(body.request_id, item.id);
        return reply({ id: item.id, created: true }, 201);
      }
    }
    if (resource === 'meetings' && !teaching && read) {
      const item = meetings.find(m => m.id === id);
      return item ? reply(item) : fail();
    }

    if (resource === 'participation-plans' && teaching && read) {
      return reply(visible.filter(p => selected(p).length > 1).map(p =>
        ({ id: p.id, start_year: p.start_year, tracks: selected(p).map(({ code, name }) => ({ code, name })) })));
    }
    if (resource === 'calendar' && teaching && read) {
      return reply(records.filter(r => r.active).map<Schema['CalendarEntry']>(r => {
        const card = cards.find(c => c.id === r.card_id && c.published);
        const event = card ?? r;
        return { id: r.id, title: event.title, catalog_kind: event.catalog_kind!, marked: r.marked,
          starts_on: event.starts_on, ends_on: event.ends_on, available: !!card, due_date: r.due_date,
          original_start: r.starts_on, original_end: r.ends_on };
      }));
    }
    if (resource === 'catalog-cards') {
      const view = (c: Schema['CatalogCard']) => ({ ...c, favorite: teaching && c.published && favorites.has(c.id) });
      const track_names = Object.fromEntries(plans[0].tracks.map(t => [t.code, t.name]));
      const types = ['Курс', 'Стажировка', 'Проект', 'Грант', 'Мероприятие', 'Конференция', 'Семинар', 'Вебинар', 'Другое'];
      if ((read && !id) || (method === 'post' && id === 'search')) {
        const visibleCards = cards.filter(c => c.published).map(view);
        const items = read ? visibleCards : searchCards(visibleCards, fields, track_names);
        return reply({ ...list(items), can_edit: false, types, track_names });
      }
      const card = cards.find(c => c.id === id);
      if (!card?.published) fail();
      if (read) return reply({ ...view(card), track_names });
      if (teaching && sub === 'favorite' && (method === 'put' || method === 'delete')) {
        if (method === 'put') favorites.add(id);
        else favorites.delete(id);
        return reply(null, 204);
      }
      if (teaching && sub === 'participation' && method === 'put') {
        const body: Schema['Planning'] = fields;
        const plan = visible.find(p => p.id === body.plan_id);
        if (!plan || !selected(plan).some(t => t.code === body.track)) fail();
        const existing = records.find(r => r.card_id === id);
        if (existing) {
          if (existing.planning_version || existing.plan_id !== body.plan_id || existing.track !== body.track
              || existing.kind !== body.kind || existing.due_date !== body.due_date) fail(409, 'План уже изменился.');
          return reply(existing);
        }
        if (!card.published || card.version !== body.card_version || selected(plan).length < 2) fail(409);
        const record = participation(plan, card, body);
        records.unshift(record);
        return reply(record);
      }
    }
    if (resource === 'participations' && teaching) {
      const card = searchParams.get('card_id');
      const marked = searchParams.get('marked_only') === 'true';
      if (!id && read) return reply(records.filter(r => (!card || r.card_id === card) && (!marked || r.marked)));
      const item = records.find(r => r.id === id);
      if (!item) fail();
      if (read) return reply(item);
      if (method !== 'put') fail();
      if ((fields.planning_version ?? 0) !== item.planning_version) fail(409, 'План уже изменился.');
      if (sub === 'cancel' || sub === 'edit' || sub === 'replan') {
        if (item.marked || item.active === (sub === 'replan')) fail(409, 'Проверьте состояние участия.');
        const previous = item.planning_history[item.planning_history.length - 1];
        const plan = visible.find(p => p.id === (sub === 'replan' ? fields.plan_id : item.plan_id));
        if (!plan || !plan.start_year) fail();
        const track = selected(plan).find(t => t.code === (sub === 'cancel' ? item.track : fields.track));
        if (!track || selected(plan).length < 2) fail(409, 'Проверьте треки ИПР.');
        if (sub === 'replan' && (!item.current_card || fields.card_version !== item.current_card.version)) fail(409);
        if (sub === 'edit' && fields.track === item.track && fields.due_date === item.due_date) return reply(item);
        const choice = { plan_id: plan.id, start_year: plan.start_year, track: track.code, track_name: track.name,
          kind: sub === 'replan' ? fields.kind : item.kind, due_date: sub === 'cancel' ? item.due_date : fields.due_date };
        Object.assign(item, choice, { active: sub !== 'cancel' });
        item.planning_history.push({ ...choice, version: ++item.planning_version, action: sub,
          card_version: sub === 'replan' ? fields.card_version : previous.card_version, changed_at: new Date().toISOString() });
        return reply(item);
      }
      if (sub === 'mark') {
        if (!item.active) fail(409, 'План отменён.');
        if (fields.marked !== item.marked) {
          if (item.version !== fields.version) fail(409, 'Запись изменилась, обновите страницу.');
          item.marked = fields.marked;
          item.history.push({ version: ++item.version, marked: item.marked, changed_at: new Date().toISOString() });
        }
        return reply(item);
      }
    }

    if (resource === 'projects') {
      const mine = searchParams.get('mine') === 'true';
      if (read && !id) return reply(list(projects.filter(p => mine ? p.owner === actor.id : p.published)
        .map(({ id, title, published }) => ({ id, title, published }))));
      const creating = !id && method === 'post';
      const item = creating ? project(actor, fields) : projects.find(p => p.id === id);
      if (!item || (item.owner !== actor.id && !(read && item.published))) fail();
      const changes = method === 'put' && !sub ? project(actor, fields) : item;
      if (!changes.title.trim()) fail(422, 'Укажите название проекта.');
      if (changes.contact_url) {
        const value = changes.contact_url;
        if (!/^https:\/\/[^\s\\]+$/i.test(value) || !URL.canParse(value)) fail(422, 'Укажите HTTPS-ссылку для связи.');
        const url = new URL(value);
        if (url.username || url.password) fail(422, 'Укажите HTTPS-ссылку без логина и пароля.');
      }
      const publishing = method === 'put' && sub === 'publication' ? fields.published : item.published;
      if (publishing && (!changes.description || !changes.contact_url)) fail(409, 'Для публикации заполните описание и ссылку для связи.');
      if (creating) projects.unshift(item);
      if (method === 'put') {
        item.title = changes.title;
        item.description = changes.description;
        item.contact_url = changes.contact_url;
        item.published = publishing;
        item.version++;
      }
      const { owner, ...result } = item;
      return reply({ ...result, can_edit: owner === actor.id }, creating ? 201 : 200);
    }
    return fail();
  };
}

export function switchRole(role: Role) {
  http.defaults.adapter = adapterFor(role);
}

export function installPreview() {
  switchRole('teacher');
}
