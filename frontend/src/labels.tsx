import type { Card } from './catalogApi';

export const catalogNames = { internal: 'Возможности ИТМО', external: 'Внешние мероприятия' };
export const periodNames = { current: 'Предстоящие и текущие', past: 'Прошедшие', unknown: 'Без даты' };

const formatter = new Intl.DateTimeFormat('ru-RU', {
  day: 'numeric', month: 'long', year: 'numeric', timeZone: 'UTC',
});
export function Period({ card }: { card: Pick<Card, 'starts_on' | 'ends_on'> }) {
  const format = (date: string) => <time dateTime={date}>{formatter.format(new Date(date + 'T00:00:00Z'))}</time>;
  if (!card.starts_on) return 'Дата неизвестна';
  if (!card.ends_on || card.ends_on === card.starts_on) return format(card.starts_on);
  return <>{format(card.starts_on)} — {format(card.ends_on)}</>;
}

export function kindText(card: Card) {
  return card.catalog_kind ? catalogNames[card.catalog_kind] : 'Каталог не указан';
}
