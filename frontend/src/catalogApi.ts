import axios from 'axios';
import { useEffect, useState } from 'react';
import { type Query, useMutation, useQuery } from '@tanstack/react-query';
import type { Participation } from './participationApi';
import type { components } from './schema';
import { offline, assertCurrentSession, http, queryClient, readVisible } from './session';

export type Card = components['schemas']['CatalogCard'];
export type Detail = components['schemas']['CardDetail'];
export type Review = components['schemas']['Review'];
type Queue = components['schemas']['ReviewQueue'];
type Options = components['schemas']['EditorOptions'];
export type Fields = components['schemas']['CatalogFields'];
export type SearchParams = components['schemas']['CatalogSearch'];
export type List = components['schemas']['CatalogList'];
type Publication = components['schemas']['Publication'];
const collection = '/catalog-cards';
const listKey = ['catalogs', 'list'] as const;
const detailKey = (id: string) => ['catalogs', 'card', id] as const;

const queueKey = ['catalogs', 'review'] as const;
const optionsKey = ['catalogs', 'editor-options'] as const;

export function useReviewQueue() {
  return useQuery({ queryKey: queueKey, queryFn: ({ signal }) => readVisible<Queue>(collection + '/review', signal) });
}

export function useEditorOptions() {
  return useQuery({ queryKey: optionsKey, queryFn: ({ signal }) => readVisible<Options>(collection + '/editor-options', signal) });
}

export function useCatalogList(params: SearchParams, valid: boolean) {
  const [settled, setSettled] = useState(params.q);
  useEffect(() => {
    const timer = window.setTimeout(() => setSettled(params.q), 250);
    return () => window.clearTimeout(timer);
  }, [params.q]);

  const filtered = params.q || params.kind || params.dates || params.starts_on || params.ends_on
    || params.types?.length || params.tracks?.length || params.favorites || (params.sort && params.sort !== 'date');
  // Switch keys immediately so even a response during the debounce belongs to the old query.
  const list = useQuery({
    queryKey: [...listKey, params],
    enabled: valid && (!params.q || params.q === settled),
    queryFn: ({ signal }) => filtered
      ? readVisible<List>(collection + '/search', signal, params)
      : readVisible<List>(collection, signal),
  });

  // Keep only public labels while waiting. Never reuse cards, counts or editor privileges across keys.
  const [options, setOptions] = useState<Pick<List, 'types' | 'track_names'>>({ types: [], track_names: {} });
  useEffect(() => {
    if (list.data) setOptions({ types: list.data.types, track_names: list.data.track_names });
  }, [list.data]);
  return { list, options: list.data ?? options };
}

export function useCatalogCard(id: string) {
  return useQuery({ queryKey: detailKey(id), queryFn: ({ signal }) => readVisible<Detail>(collection + '/' + id, signal) });
}

type Change =
  | { action: 'create'; fields: Fields }
  | { action: 'save'; id: string; version: number; fields: Fields }
  | { action: 'publish'; id: string; version: number; publication: Publication };

export function useCatalogChange() {
  return useMutation({
    mutationFn: async (change: Change) => {
      const path = change.action === 'create' ? collection : collection + '/' + change.id;
      const response = await http.request<components['schemas']['SavedCard']>({
        url: change.action === 'publish' ? path + '/publication' : path,
        params: change.action !== 'create' ? { version: change.version } : undefined,
        method: change.action === 'create' ? 'POST' : 'PUT',
        headers: { 'X-FTTC-Action': 'edit' },
        data: change.action === 'publish' ? change.publication : change.fields,
      });
      return response.status === 204 ? null : response.data;
    },
    onSuccess: async (card, change) => {
      if (change.action === 'create') {
        if (card) await refreshCards('draft', card.id);
        return;
      }
      // A successful write can be followed by a failed read. Retire the old
      // checks without recreating a closed view or rolling back a newer version.
      if (card) {
        const queryKey = detailKey(change.id);
        await queryClient.cancelQueries({ queryKey });
        assertCurrentSession();
        queryClient.setQueryData<Detail | null>(queryKey, current =>
          current?.can_edit && current.version < card.version ? { ...current, ...card, review: null } : current);
      }
      const withdrawn = change.action === 'publish' && !change.publication.published;
      const draft = change.action === 'save' && card && !card.published;
      if (withdrawn) await refreshCards('withdrawn', change.id, true, card?.version);
      else await refreshCards(draft ? 'draft' : 'publication', change.id);
    },
    onError: async (error, change) => {
      if (change.action === 'publish' && axios.isAxiosError(error) && error.response?.status === 409) {
        await queryClient.invalidateQueries({ queryKey: detailKey(change.id) });
      }
      if (!denied(error)) return;
      if (change.action === 'create') await queryClient.resetQueries({ queryKey: optionsKey });
      else await refreshCards('denied', change.id);
    },
  });
}

function denied(error: unknown) {
  return axios.isAxiosError(error) && [403, 404].includes(error.response?.status ?? 0);
}

const updates = ['favorites', 'draft', 'publication', 'withdrawn', 'denied'] as const;
type Update = typeof updates[number];
// Send only an invalidation, never persist personal IDs or card data in storage.
const channel = !offline && 'BroadcastChannel' in window ? new BroadcastChannel('fttc-catalog') : null;
channel?.addEventListener('message', ({ data }) => {
  if (typeof data?.id === 'string' && updates.includes(data.update)) {
    void refreshCards(data.update, data.id, false, data.version);
  }
});
window.addEventListener('pagehide', () => channel?.close());

async function refreshCards(update: Update, id: string, broadcast = true, version?: number) {
  assertCurrentSession();
  if (broadcast) channel?.postMessage({ update, id, version });
  // The editor can continue as soon as the card is current, independently
  // of the inbox request. Withdrawals also invalidate a pending transition.
  if (!offline && (update === 'publication' || update === 'withdrawn')) {
    const inbox = { predicate: ({ queryKey: [resource] }: Query) =>
      resource === 'notifications' || resource === 'notice-destination' };
    await queryClient.cancelQueries(inbox);
    assertCurrentSession();
    if (update === 'withdrawn') void queryClient.resetQueries(inbox);
    else void queryClient.invalidateQueries(inbox);
  }
  if (update !== 'favorites') {
    if (update === 'denied') void queryClient.resetQueries({ queryKey: queueKey });
    else {
      await queryClient.cancelQueries({ queryKey: queueKey });
      void queryClient.invalidateQueries({ queryKey: queueKey });
    }
  }
  if (update !== 'favorites' && update !== 'draft') {
    const matches = (q: Query) => q.queryKey[2] === 'recommendations'
      && (!q.queryKey[4] || q.queryKey[4] === id);
    await queryClient.cancelQueries({ predicate: matches });
    assertCurrentSession();
    if (update === 'withdrawn' || update === 'denied') {
      // Remove only this card while the server fills the vacant slot.
      queryClient.setQueriesData<components['schemas']['Selection']>(
        { predicate: q => matches(q) && !q.queryKey[4] },
        data => data && { ...data, items: data.items.filter(card => card.id !== id
          || (version !== undefined && card.version > version)) });
      queryClient.setQueriesData({ predicate: q => matches(q) && !!q.queryKey[4] }, null);
    }
    void queryClient.invalidateQueries({ predicate: matches });
  }
  // Never unmount an unrelated edit or planning form in another tab.
  function affected({ queryKey: [resource, view, target], state }: Query) {
    if (resource === 'catalogs') return view === 'list' || (view === 'card' && target === id);
    if (update === 'favorites' || update === 'draft' || resource !== 'participations') return false;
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
    queryClient.setQueryData<Detail>(queryKey, card => {
      // A delayed withdrawal can arrive after a subsequent republication.
      if (!card || (version !== undefined && card.version > version)) return card;
      return { ...card, published: false, favorite: false, review: null };
    });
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
