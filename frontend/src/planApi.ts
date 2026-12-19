import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { assertCurrentSession, http, offline, queryClient, readVisible } from './session';

type Schema = components['schemas'];
export type AnnualPlan = Schema['AnnualPlan'];
export type PlanSummary = Omit<AnnualPlan, 'activities' | 'tracks'>;
type PlanList = { items: PlanSummary[]; total: number };

export function usePlans() {
  return useQuery({
    queryKey: ['plans', 'list'],
    queryFn: ({ signal }) => readVisible<PlanList>('/plans', signal),
  });
}

export function usePlan(id: string) {
  return useQuery({
    queryKey: ['plans', 'detail', id],
    enabled: !!id,
    queryFn: ({ signal }) => readVisible<AnnualPlan>('/plans/' + encodeURIComponent(id), signal),
  });
}

type Change =
  | { action: 'create'; body: Schema['PlanCreate'] }
  | { action: 'tracks'; body: Schema['TrackSelection'] }
  | { action: 'goal'; body: Schema['PlanEdit'] }
  | { action: 'add'; body: Schema['Activity'] }
  | { action: 'description'; activity: string; body: Schema['DescriptionEdit'] }
  | { action: 'result'; activity: string; body: Schema['Result'] };

const changeKey = 'fttc-plan-change';
function refreshPlans() {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: ['plans'] }),
    queryClient.invalidateQueries({ queryKey: ['participation-plans'] }),
  ]);
}

window.addEventListener('storage', event => {
  // Only signal that the authorized projections must be fetched again.
  if (event.key === changeKey || event.key === 'fttc-participation-change') void refreshPlans();
});

export function usePlanChange(id: string) {
  const config = { headers: { 'X-FTTC-Action': 'edit' } };
  const url = '/plans/' + encodeURIComponent(id);
  return useMutation({
    mutationFn: async (change: Change) => {
      switch (change.action) {
        case 'create': return (await http.post<PlanSummary>('/plans', change.body, config)).data.id;
        case 'tracks': await http.put(url + '/tracks', change.body, config); break;
        case 'goal': await http.patch(url, change.body, config); break;
        case 'add': await http.post(url + '/activities', change.body, config); break;
        case 'description':
          await http.put(url + '/activities/' + change.activity + '/description', change.body, config);
          break;
        case 'result': await http.patch(url + '/activities/' + change.activity, change.body, config); break;
      }
      return id;
    },
    onSuccess: () => {
      assertCurrentSession();
      try { if (!offline) localStorage.setItem(changeKey, crypto.randomUUID()); }
      catch { /* The current tab refreshes even when storage is unavailable. */ }
    },
    onSettled: refreshPlans,
  });
}
