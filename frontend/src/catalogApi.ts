import axios from 'axios';
import { type Query, useMutation, useQuery } from '@tanstack/react-query';
import type { Participation } from './participationApi';
import type { components } from './schema';
import { offline, assertCurrentSession, http, queryClient, readVisible } from './session';

export type Card = components['schemas']['CatalogCard'];
export type Fields = components['schemas']['CatalogFields'];
type List = components['schemas']['CatalogList'];
type Publication = components['schemas']['Publication'];
const collection = '/catalog-cards';
const listKey = ['catalogs', 'list'] as const;
const detailKey = (id: string) => ['catalogs', 'card', id] as const;

export function useCatalogList(create = false) {
  return useQuery({ queryKey: create ? ['catalogs', 'create'] : listKey, queryFn: ({ signal }) => readVisible<List>(collection, signal) });
}

export function useCatalogCard(id: string) {
  return useQuery({ queryKey: detailKey(id), queryFn: ({ signal }) => readVisible<Card>(collection + '/' + id, signal) });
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
      if (change.action === 'create') {
        if (card) await refreshCards('publication', card.id);
        return;
      }
      const withdrawn = change.action === 'publish' && !change.publication.published;
      await refreshCards(withdrawn ? 'withdrawn' : 'publication', change.id);
    },
    onError: async (error, change) => {
      if (!denied(error)) return;
      if (change.action === 'create') await queryClient.resetQueries({ queryKey: ['catalogs', 'create'] });
      else await refreshCards('denied', change.id);
    },
  });
}

function denied(error: unknown) {
  return axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0);
}

const updates = ['favorites', 'publication', 'withdrawn', 'denied'] as const;
type Update = typeof updates[number];
// Send only an invalidation, never persist personal IDs or card data in storage.
const channel = !offline && 'BroadcastChannel' in window ? new BroadcastChannel('fttc-catalog') : null;
channel?.addEventListener('message', ({ data }) => {
  if (typeof data?.id === 'string' && updates.includes(data.update)) {
    void refreshCards(data.update, data.id, false);
  }
});
window.addEventListener('pagehide', () => channel?.close());

async function refreshCards(update: Update, id: string, broadcast = true) {
  assertCurrentSession();
  if (broadcast) channel?.postMessage({ update, id });
  // Never unmount an unrelated edit or planning form in another tab.
  function affected({ queryKey: [resource, view, target], state }: Query) {
    if (resource === 'catalogs') return view === 'list' || (view === 'card' && target === id);
    if (update === 'favorites' || resource !== 'participations') return false;
    if (view === 'detail') return !state.data || (state.data as Participation).card_id === id;
    return view === 'calendar' || (view === 'list' && (!target || target === id));
  }
  const filters = { predicate: affected };
  if (update === 'denied') return queryClient.resetQueries(filters);
  if (update === 'withdrawn') {
    // An editor retains access to the draft. Keep the form's original version
    // for conflict detection, but remove the published state immediately.
    const queryKey = detailKey(id);
    const editor = queryClient.getQueryData<Card>(queryKey)?.can_edit;
    const reset = queryClient.resetQueries({
      predicate: q => affected(q) && !(editor && q.queryKey[1] === 'card'),
    });
    if (!editor) return reset;
    await queryClient.cancelQueries({ queryKey });
    assertCurrentSession();
    queryClient.setQueryData<Card>(queryKey, card => card && { ...card, published: false, favorite: false });
    await Promise.all([reset, queryClient.invalidateQueries({ queryKey })]);
    return;
  }
  await queryClient.cancelQueries(filters);
  assertCurrentSession();
  await queryClient.invalidateQueries(filters);
}

export function useFavoriteChange() {
  return useMutation({
    mutationFn: async ({ id, favorite }: Pick<Card, 'id' | 'favorite'>) => {
      await http.request({
        url: collection + '/' + id + '/favorite',
        method: favorite ? 'DELETE' : 'PUT',
        headers: { 'X-FTTC-Action': 'edit' },
      });
    },
    // A delayed write response cannot restore a hidden card or its bookmark.
    onSuccess: (_, card) => refreshCards('favorites', card.id),
    onError: (error, card) => denied(error)
      ? refreshCards('denied', card.id) : refreshCards('favorites', card.id, false),
  });
}
