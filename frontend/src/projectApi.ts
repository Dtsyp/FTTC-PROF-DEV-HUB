import axios from 'axios';
import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { assertCurrentSession, http, offline, queryClient, readVisible, refreshVisible } from './session';

export type Project = components['schemas']['Project'];
type Fields = components['schemas']['ProjectFields'];
type Publication = components['schemas']['ProjectPublication'];
type List = components['schemas']['ProjectList'];
const collection = '/projects';
const key = ['projects'] as const;
const detailKey = (id: string) => [...key, 'detail', id];

export function useProjects(mine: boolean) {
  return useQuery({
    queryKey: [...key, 'list', mine],
    queryFn: ({ signal }) => readVisible<List>(mine ? collection + '?mine=true' : collection, signal),
  });
}

// Both reads depend on publication. A denial invalidates the paired read,
// including a delayed response from before the author withdrew the project.
function forgetInboxProject(id: string) {
  const queryKey = ['notifications'];
  void queryClient.cancelQueries({ queryKey });
  queryClient.setQueriesData<components['schemas']['Notice'][] | null>(
    { queryKey }, notices => notices?.filter(n => n.project_id !== id) ?? notices,
  );
  void queryClient.invalidateQueries({ queryKey });
}

function forgetProject(id: string) {
  forgetInboxProject(id);
  for (const queryKey of [detailKey(id), [...key, 'applications', id]]) {
    void queryClient.cancelQueries({ queryKey });
    queryClient.setQueriesData({ queryKey }, null);
  }
}

async function readProjectPart<T>(id: string, url: string, signal: AbortSignal, pairedKey: readonly string[]) {
  const value = await readVisible<T>(url, signal);
  if (value === null && !offline && !signal.aborted) {
    assertCurrentSession();
    forgetInboxProject(id);
    void queryClient.cancelQueries({ queryKey: pairedKey });
    queryClient.setQueryData(pairedKey, null);
  }
  return value;
}

export function useProject(id: string, profile: string) {
  return useQuery({
    queryKey: detailKey(id),
    queryFn: ({ signal }) => readProjectPart<Project>(id, collection + '/' + id, signal, applicationsKey(id, profile)),
  });
}

export function useProjectTracks() {
  return useQuery({
    enabled: !offline, queryKey: ['project-tracks'], staleTime: Infinity, refetchInterval: false,
    queryFn: ({ signal }) => readVisible<Record<string, string>>(collection + '/tracks', signal),
  });
}

type Change =
  | { action: 'archive'; id: string; version: number; fields: components['schemas']['Archive'] }
  | { action: 'create'; fields: Fields }
  | { action: 'edit'; id: string; version: number; fields: Fields }
  | { action: 'publication'; id: string; version: number; fields: Publication };

export function useProjectChange() {
  return useMutation({
    mutationFn: async (change: Change) => {
      const path = change.action === 'create' ? collection : collection + '/' + change.id;
      const { data } = await http.request<Project>({
        method: change.action === 'create' ? 'POST' : 'PUT',
        url: change.action === 'publication' || change.action === 'archive' ? path + '/' + change.action : path,
        params: change.action === 'create' ? undefined : { version: change.version },
        headers: { 'X-FTTC-Action': 'edit' },
        data: change.fields,
      });
      return data;
    },
    onError: (error, change) => {
      if ('id' in change && axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
        assertCurrentSession();
        forgetProject(change.id);
      }
    },
    onSuccess: async project => {
      await queryClient.cancelQueries({ queryKey: key });
      assertCurrentSession();
      queryClient.setQueryData(detailKey(project.id), project);
      if (!project.published) forgetInboxProject(project.id);
      await queryClient.invalidateQueries({ queryKey: key });
    },
  });
}

export type Applications = components['schemas']['Team'] | components['schemas']['PersonalStatus'];
type Schema = components['schemas'];
type ApplicationChange = Schema['ApplicationInput']
  | Schema['InvitationInput'] | Schema['TransferInput']
  | ({ proposal: string } & Schema['TransferDecision'])
  | ({ id: string } & components['schemas']['Resolution']);
const applicationsKey = (id: string, profile: string) => [...key, 'applications', id, profile];
const applicationsUrl = (id: string) => collection + '/' + id + '/applications';

export function useApplications(id: string, profile: string) {
  return useQuery({
    queryKey: applicationsKey(id, profile),
    enabled: !offline,
    queryFn: ({ signal }) => readProjectPart<Applications>(id, applicationsUrl(id), signal, detailKey(id)),
  });
}

export function useApplicationChange(id: string, profile: string) {
  const queryKey = applicationsKey(id, profile);
  return useMutation({
    mutationFn: async (change: ApplicationChange) => {
      const headers = { 'X-FTTC-Action': 'edit' };
      const path = collection + '/' + id;
      if ('recipient' in change) {
        await http.post(path + '/invitations', change, { headers });
      } else if ('membership' in change) {
        await http.post(path + '/transfers', change, { headers });
      } else if ('proposal' in change) {
        await http.put(path + '/transfers/' + change.proposal, { status: change.status }, { headers });
      } else if ('id' in change) {
        await http.put(applicationsUrl(id) + '/' + change.id, { status: change.status }, { headers });
      } else {
        await http.post(applicationsUrl(id), change, { headers });
      }
    },
    onSettled: async (_, error, variables) => {
      assertCurrentSession();
      void refreshVisible(['notifications', profile]);
      if (!error && 'proposal' in variables && variables.status === 'accepted') {
        await queryClient.cancelQueries({ queryKey: key });
        assertCurrentSession();
        await queryClient.resetQueries({ queryKey: key });
        return;
      }
      assertCurrentSession();
      const status = axios.isAxiosError(error) ? error.response?.status : undefined;
      if (status === 403 || status === 404) {
        if ('recipient' in variables) {
          await refreshVisible(['colleagues', 'search', profile]);
          if (axios.isAxiosError(error) && error.response?.headers['x-fttc-conflict'] === 'stale-recipient') return;
        }
        forgetProject(id);
        // A stale decision may be denied while the author can still open the draft.
        await Promise.all([queryKey, detailKey(id)].map(key => queryClient.invalidateQueries({ queryKey: key })));
        return;
      }
      if (!error || status === 409) {
        await queryClient.invalidateQueries({ queryKey });
        if (status === 409) await queryClient.invalidateQueries({ queryKey: detailKey(id) });
      }
    },
  });
}
