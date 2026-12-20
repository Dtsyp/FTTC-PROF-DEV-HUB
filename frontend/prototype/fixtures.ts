// Synthetic examples for the standalone preview only. Dates follow the day it is opened.
import type { components } from '../src/schema';

type Schema = components['schemas'];
type Plan = Schema['AnnualPlan'];
type Person = Schema['Employee'];
let sequence = 0;
export const nextId = () => '00000100-0000-4000-8000-' + String(++sequence).padStart(12, '0');

const today = new Date();
const year = today.getFullYear() - Number(today.getMonth() < 8);
const date = (offset: number) =>
  new Date(Date.UTC(today.getFullYear(), today.getMonth(), today.getDate() + offset)).toISOString().slice(0, 10);

const person = (display_name: string): Person => ({ id: nextId(), display_name });
export const teacher = person('Анна Смирнова');
export const supervisor = person('Дмитрий Орлов');
export const employees = [teacher, person('Михаил Волков'), person('Елена Кузнецова'), person('Илья Соколов')];

export function newPlan(owner: Person, start_year: number, goal = '', activities: Plan['activities'] = []): Plan {
  return {
    id: nextId(), owner_id: owner.id, owner_name: owner.display_name, start_year, goal, activities,
    editable: owner.id === teacher.id,
    tracks: [
      { code: 'learning', name: 'Learning', active: true, selected: true },
      { code: 'extra_1', name: 'Методика', active: true, selected: !!goal },
      { code: 'extra_2', name: 'Исследования', active: true, selected: false },
      { code: 'extra_3', name: 'Наставничество', active: true, selected: false },
    ],
  };
}

export function manual(fields: Schema['Activity'], result: string | null = null): Schema['PlanActivity'] {
  return { ...fields, description: fields.description ?? null, id: nextId(), source: 'manual', result, marked: !!result, card_id: null, version: null };
}

const activity = (title: string, kind: Schema['Activity']['kind'], offset: number, result?: string) =>
  manual({ title, kind, due_date: date(offset), track: kind === 'training' ? 'learning' : 'extra_1' }, result);

const current = newPlan(teacher, year, 'Научить студентов уверенно выступать на английском', [
  activity('Подготовить критерии оценки выступлений', 'project', -16, 'Составила рубрику и проверила её на пяти выступлениях.'),
  activity('Провести открытое занятие по дебатам', 'event', 6),
  activity('Записать три примера научного питча', 'project', 12),
]);
export const plans = [
  current,
  newPlan(teacher, year - 1, 'Разработать практикум по академическому письму', [
    activity('Подготовить разборы студенческих эссе', 'project', -379, 'Собрала восемь разборов с комментариями.'),
    activity('Организовать взаимное рецензирование', 'event', -370, 'Провела практикум в двух группах.'),
  ]),
  newPlan(employees[1], year, 'Внедрить проектную работу на курсе английского для инженеров', [
    activity('Проектный подход в преподавании', 'training', -21, 'Завершил курс.'),
    activity('Подготовить задания для команд', 'project', 3),
    activity('Организовать защиту прототипов', 'event', 24),
  ]),
  newPlan(employees[2], year, 'Адаптировать материалы для смешанных групп', [
    activity('Дифференцированное обучение', 'training', -28, 'Опробовала новые техники в двух группах.'),
    activity('Разработать задания для уровней B1 и B2', 'project', -9, 'Подготовила шесть пар заданий.'),
  ]),
];

function card(title: string, catalog_kind: 'external' | 'internal', offset: number,
              card_type: string | null = null, tracks: string[] = []): Schema['CatalogCard'] {
  return { id: nextId(), title, catalog_kind, card_type, tracks, published: true, favorite: false, can_edit: false, version: 1,
    starts_on: date(offset), ends_on: null, time_group: offset < 0 ? 'past' : 'current',
    source_url: 'https://' + (catalog_kind === 'internal' ? 'campus' : 'events') + '.example.org/' + sequence };
}
const pastCourses = [
  card('Практикум по публичным выступлениям', 'external', -7),
  card('Формирующее оценивание в языковых курсах', 'internal', -24),
];
export const cards: Schema['CatalogCard'][] = [
  card('Обратная связь на занятиях по английскому', 'internal', 2, 'Курс', ['learning', 'extra_1']),
  card('Сторителлинг в научных презентациях', 'external', 8, 'Вебинар', ['learning']),
  card('Как вести дискуссии в разноуровневой группе', 'internal', 14),
  card('Конференция по академическому английскому', 'external', 27, 'Конференция', ['extra_2']),
  { ...card('Академическое письмо на английском', 'internal', 30, 'Курс', ['learning']), ends_on: date(34) },
  card('Академическое письмо на английском', 'external', 34, 'Вебинар', ['learning']),
  ...pastCourses,
  { ...card('Мастерская для преподавателей', 'internal', 0), starts_on: null, time_group: 'unknown' },
];

export function participation(plan: Plan, item: Schema['CatalogCard'], fields: Schema['Planning'],
                              completed = false): Schema['Participation'] {
  const at = item.starts_on + 'T12:00:00Z';
  const planned = completed ? date(-30) + 'T12:00:00Z' : new Date().toISOString();
  const track_name = plan.tracks.find(t => t.code === fields.track)!.name;
  return {
    ...fields, id: nextId(), card_id: item.id, title: item.title, start_year: plan.start_year!,
    track_name, active: true, planning_version: 0,
    current_card: { ...item, source_url: item.source_url! },
    planning_history: [{ ...fields, action: 'plan', start_year: plan.start_year!, track_name,
      changed_at: planned, version: 0 }],
    catalog_kind: item.catalog_kind!, source_url: item.source_url!, starts_on: item.starts_on, ends_on: item.ends_on,
    planned_at: planned,
    marked: completed, version: Number(completed),
    history: completed ? [{ version: 1, marked: true, changed_at: at }] : [],
  };
}

export const records = [cards[0], ...pastCourses].map(item => participation(current, item, {
  plan_id: current.id, card_version: item.version, kind: item.catalog_kind === 'internal' ? 'training' : 'event',
  track: 'learning', due_date: item.starts_on!,
}, item.time_group === 'past'));

export function meeting(plan: Plan, data: Schema['MeetingCreate']): Schema['Meeting'] {
  return {
    id: nextId(), employee_id: plan.owner_id, plan_id: plan.id, start_year: plan.start_year,
    author_id: supervisor.id, author_name: supervisor.display_name, archived: false,
    meeting_date: data.meeting_date, agreements: data.agreements, staff_comment: data.staff_comment,
  };
}

export const meetings = [
  meeting(current, { request_id: nextId(), plan_id: current.id, meeting_date: date(-10),
    agreements: 'Провести открытое занятие по дебатам и обсудить со студентами критерии оценки.',
    staff_comment: 'Пригласить коллег из разговорного клуба на занятие.' }),
  meeting(plans[2], { request_id: nextId(), plan_id: plans[2].id, meeting_date: date(-14),
    agreements: 'Обсудить задания для команд на кафедре.', staff_comment: 'Уточнить дату защиты проектов.' }),
];

export function project(owner: Person, fields: Schema['ProjectFields'], published = false) {
  return { id: nextId(), owner: owner.id, title: fields.title, description: fields.description ?? null,
    contact_url: fields.contact_url ?? null, published, version: 1 };
}

export const projects = [
  project(teacher, { title: 'Клуб научных выступлений', description: 'Репетируем короткие доклады на английском и обсуждаем их в малых группах.',
    contact_url: 'https://projects.example.org/talks' }, true),
  project(supervisor, { title: 'Методическая мастерская', description: 'Собираем сценарии занятий и организуем взаимные посещения пар.',
    contact_url: 'https://projects.example.org/workshop' }, true),
  project(employees[1], { title: 'Английский для инженеров', description: 'Разрабатываем задания на основе реальных инженерных задач.',
    contact_url: 'https://projects.example.org/engineering' }, true),
  project(teacher, { title: 'Библиотека примеров обратной связи' }),
];
