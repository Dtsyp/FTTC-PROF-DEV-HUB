import axios from 'axios';
import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { assertCurrentSession, http, offline, queryClient, readVisible } from './session';

type Schema = components['schemas'];
export type Achievement = Schema['Achievement'];
export type Entry = Schema['AchievementCreate'];
const path = '/achievements';
const signalKey = 'fttc-achievement-change';
const records = ['achievements', 'records'] as const;

export function useAchievements() {
  return useQuery({
    queryKey: [...records, 'list'],
    queryFn: ({ signal }) => readVisible<Achievement[]>(path, signal),
  });
}

export function useAchievement(id: string) {
  return useQuery({
    queryKey: [...records, id],
    queryFn: ({ signal }) => readVisible<Achievement>(path + '/' + encodeURIComponent(id), signal),
  });
}

export function useAchievementOptions() {
  return useQuery({
    queryKey: ['achievements', 'options'],
    queryFn: ({ signal }) => readVisible<Schema['AchievementOptions']>(path + '/options', signal),
  });
}

async function refresh(id: string) {
  const affected = { predicate: ({ queryKey: k }: { queryKey: readonly unknown[] }) =>
    k[0] === records[0] && k[1] === records[1] && (k[2] === 'list' || k[2] === id) };
  await queryClient.cancelQueries(affected);
  assertCurrentSession();
  await queryClient.invalidateQueries(affected);
}

window.addEventListener('storage', event => {
  if (event.key === signalKey && event.newValue) void refresh(event.newValue.split(':')[0]);
});

type Save = { id?: never; fields: Entry } | { id: string; fields: Schema['AchievementEdit'] };

export function useSaveAchievement() {
  return useMutation({
    gcTime: 0,
    mutationFn: async ({ id, fields }: Save) => {
      const headers = { 'X-FTTC-Action': 'edit' };
      const response = id ? await http.put<Achievement>(path + '/' + id, fields, { headers })
        : await http.post<Achievement>(path, fields, { headers });
      return response.data;
    },
    onSuccess: async item => {
      assertCurrentSession();
      try { if (!offline) localStorage.setItem(signalKey, item.id + ':' + crypto.randomUUID()); }
      catch { /* Focus and polling also refresh other tabs. */ }
      await refresh(item.id);
    },
    onError: async (error, { id }) => {
      assertCurrentSession();
      if (!axios.isAxiosError(error)) return;
      if ([403, 404].includes(error.response?.status ?? 0)) {
        await queryClient.resetQueries({ queryKey: ['achievements'] });
      } else if (id && error.response?.status === 409) await refresh(id);
    },
  });
}
