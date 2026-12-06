import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { assertCurrentSession, http, queryClient, readVisible } from './session';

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

export function useProject(id: string) {
  return useQuery({ queryKey: detailKey(id), queryFn: ({ signal }) => readVisible<Project>(collection + '/' + id, signal) });
}

type Change =
  | { action: 'create'; fields: Fields }
  | { action: 'edit'; id: string; version: number; fields: Fields }
  | { action: 'publication'; id: string; version: number; fields: Publication };

export function useProjectChange() {
  return useMutation({
    mutationFn: async (change: Change) => {
      const path = change.action === 'create' ? collection : collection + '/' + change.id;
      const { data } = await http.request<Project>({
        method: change.action === 'create' ? 'POST' : 'PUT',
        url: change.action === 'publication' ? path + '/publication' : path,
        params: change.action === 'create' ? undefined : { version: change.version },
        headers: { 'X-FTTC-Action': 'edit' },
        data: change.fields,
      });
      return data;
    },
    onSuccess: async project => {
      await queryClient.cancelQueries({ queryKey: key });
      assertCurrentSession();
      queryClient.setQueryData(detailKey(project.id), project);
      await queryClient.invalidateQueries({ queryKey: key });
    },
  });
}
