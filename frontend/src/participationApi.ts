import axios from 'axios';
import { type Query, useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { offline, assertCurrentSession, http, queryClient, readVisible } from './session';

export type Participation = components['schemas']['Participation'];
type Plan = components['schemas']['ParticipationPlan'];
type Planning = components['schemas']['Planning'];
const key = ['participations'] as const;
const changeKey = 'fttc-participation-change';

function affected({ queryKey: [resource, view, , section] }: Query) {
  return resource === 'notifications' || resource === 'notice-destination' || (resource === 'achievements' && view === 'evidence') || resource === 'participations' || (resource === 'plans' && view === 'detail')
    || (resource === 'meetings' && section === 'plan');
}

async function refreshParticipation(leavingRecommendation = false) {
  // Let the originating form navigate to the saved record before its card disappears.
  const refresh = (q: Query) => affected(q) && !(leavingRecommendation && q.queryKey[2] === 'recommendations' && q.queryKey[4]);
  // Invalidate alone would reuse an initial GET started before another tab's write.
  await queryClient.cancelQueries({ predicate: refresh });
  assertCurrentSession();
  await queryClient.invalidateQueries({ predicate: refresh });
}

window.addEventListener('storage', event => {
  if (event.key === changeKey) void refreshParticipation();
});

const detailKey = (id: string) => [...key, 'detail', id];

export type CalendarEntry = components['schemas']['CalendarEntry'];

const calendarKey = [...key, 'calendar'];
export async function refreshCalendar() {
  await queryClient.cancelQueries({ queryKey: calendarKey });
  assertCurrentSession();
  await queryClient.invalidateQueries({ queryKey: calendarKey });
}

export function useCalendar() {
  return useQuery({
    queryKey: calendarKey,
    queryFn: ({ signal }) => readVisible<CalendarEntry[]>('/calendar', signal),
  });
}

export function useParticipationPlans() {
  return useQuery({
    queryKey: ['participation-plans'],
    queryFn: ({ signal }) => readVisible<Plan[]>('/participation-plans', signal),
  });
}

export function useParticipations(cardId?: string, markedOnly = false) {
  const params = new URLSearchParams();
  if (cardId) params.set('card_id', cardId);
  if (markedOnly) params.set('marked_only', 'true');
  return useQuery({
    queryKey: [...key, 'list', cardId ?? null, markedOnly],
    queryFn: ({ signal }) => readVisible<Participation[]>('/participations?' + params, signal),
  });
}

export function useParticipation(id: string) {
  return useQuery({
    queryKey: detailKey(id),
    queryFn: ({ signal }) => readVisible<Participation>('/participations/' + id, signal),
  });
}

type Change =
  | { action: 'plan'; cardId: string; fields: Planning }
  | { action: 'cancel'; id: string; fields: components['schemas']['PlanVersion'] }
  | { action: 'edit'; id: string; fields: components['schemas']['PlanningEdit'] }
  | { action: 'replan'; id: string; cardId: string; fields: components['schemas']['Replanning'] }
  | { action: 'mark'; id: string; fields: components['schemas']['MarkChange'] };

export function useParticipationChange() {
  return useMutation({
    mutationFn: async (change: Change) => {
      const url = change.action === 'plan' ? '/catalog-cards/' + change.cardId + '/participation'
        : '/participations/' + change.id + '/' + change.action;
      const { data } = await http.put<Participation>(url, change.fields, { headers: { 'X-FTTC-Action': 'edit' } });
      return data;
    },
    onSuccess: async (_, change) => {
      assertCurrentSession();
      // Other tabs re-read their own authorized projections. Only the signal is shared.
      try { if (!offline) localStorage.setItem(changeKey, crypto.randomUUID()); }
      catch { /* The plan can still be reloaded when localStorage is unavailable. */ }
      await refreshParticipation('recommendation_id' in change.fields && !!change.fields.recommendation_id);
    },
    onError: async (error, change) => {
      assertCurrentSession();
      if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
        // The next read may also fail. Remove denied data before starting it.
        await queryClient.resetQueries({ predicate: q => affected(q) || q.queryKey[0] === 'participation-plans'
          || ('cardId' in change && q.queryKey[0] === 'catalogs' && q.queryKey[2] === change.cardId) });
        return;
      }
      await refreshParticipation();
      if (change.action === 'plan' || change.action === 'replan' || change.action === 'edit') {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: ['participation-plans'] }),
          'cardId' in change && queryClient.invalidateQueries({ queryKey: ['catalogs', 'card', change.cardId] }),
        ]);
      }
    },
  });
}
