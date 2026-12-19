import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { offline, assertCurrentSession, http, queryClient, readVisible } from './session';

export type Participation = components['schemas']['Participation'];
type Plan = components['schemas']['ParticipationPlan'];
type Planning = components['schemas']['Planning'];
const key = ['participations'] as const;
const changeKey = 'fttc-participation-change';
window.addEventListener('storage', event => {
  if (event.key === changeKey) void queryClient.invalidateQueries({ queryKey: key });
});

const detailKey = (id: string) => [...key, 'detail', id];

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
  | { action: 'mark'; id: string; fields: components['schemas']['MarkChange'] };

export function useParticipationChange() {
  return useMutation({
    mutationFn: async (change: Change) => {
      const url = change.action === 'plan' ? '/catalog-cards/' + change.cardId + '/participation'
        : '/participations/' + change.id + '/mark';
      const { data } = await http.put<Participation>(url, change.fields, { headers: { 'X-FTTC-Action': 'edit' } });
      return data;
    },
    onSuccess: async item => {
      void queryClient.invalidateQueries({ queryKey: ['plans'] });
      await queryClient.cancelQueries({ queryKey: key });
      assertCurrentSession();
      queryClient.setQueryData(detailKey(item.id), item);
      // Other tabs re-read their own authorized projections. Only the signal is shared.
      try { if (!offline) localStorage.setItem(changeKey, crypto.randomUUID()); }
      catch { /* The plan can still be reloaded when localStorage is unavailable. */ }
      await queryClient.invalidateQueries({ queryKey: key });
    },
    onError: async (_error, change) => {
      assertCurrentSession();
      await queryClient.invalidateQueries({ queryKey: key });
      if (change.action === 'plan') {
        await Promise.all([
          queryClient.invalidateQueries({ queryKey: ['participation-plans'] }),
          queryClient.invalidateQueries({ queryKey: ['catalogs', 'card', change.cardId] }),
        ]);
      }
    },
  });
}
