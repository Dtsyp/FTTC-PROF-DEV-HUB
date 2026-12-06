import axios from 'axios';
import { useMutation, useQuery } from '@tanstack/react-query';
import type { components } from './schema';
import { assertCurrentSession, http, queryClient } from './session';

export type Card = components['schemas']['CatalogCard'];
export type Fields = components['schemas']['CatalogFields'];
type List = components['schemas']['CatalogList'];
type Publication = components['schemas']['Publication'];
const collection = '/catalog-cards';
const listKey = ['catalogs', 'list'] as const;
const detailKey = (id: string) => ['catalogs', 'card', id] as const;

async function read<T>(path: string, signal: AbortSignal): Promise<T | null> {
  try {
    const response = await http.get<T>(path, { signal });
    return response.data;
  } catch (error) {
    if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
      // Replace previous data in Query's cache, including after a background refetch.
      return null;
    }
    throw error;
  }
}

export function useCatalogList() {
  return useQuery({ queryKey: listKey, queryFn: ({ signal }) => read<List>(collection, signal) });
}

export function useCatalogCard(id: string) {
  return useQuery({ queryKey: detailKey(id), queryFn: ({ signal }) => read<Card>(collection + '/' + id, signal) });
}

type Change =
  | { action: 'create'; fields: Fields }
  | { action: 'save'; id: string; version: number; fields: Fields }
  | { action: 'publish'; id: string; publication: Publication };

export function useCatalogChange() {
  return useMutation({
    mutationFn: async (change: Change) => {
      const path = change.action === 'create' ? collection : collection + '/' + change.id;
      const response = await http.request<Card>({
        url: change.action === 'publish' ? path + '/publication' : path,
        params: change.action === 'save' ? { version: change.version } : undefined,
        method: change.action === 'create' ? 'POST' : 'PUT',
        headers: { 'X-FTTC-Action': 'edit' },
        data: change.action === 'publish' ? change.publication : change.fields,
      });
      return response.status === 204 ? null : response.data;
    },
    onSuccess: async (card, change) => {
      assertCurrentSession();
      await queryClient.cancelQueries({ queryKey: ['catalogs'] });
      assertCurrentSession();
      if (card) queryClient.setQueryData(detailKey(card.id), card);
      const id = change.action === 'create' ? card?.id : change.id;
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: listKey }),
        id && queryClient.invalidateQueries({ queryKey: detailKey(id) }),
      ]);
    },
    onError: async error => {
      if (axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0)) {
        assertCurrentSession();
        await queryClient.invalidateQueries({ queryKey: ['catalogs'] });
      }
    },
  });
}
