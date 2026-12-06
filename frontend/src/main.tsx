import { createRoot } from 'react-dom/client';
import { ConfigProvider } from 'antd';
import { QueryClientProvider } from '@tanstack/react-query';
import { CatalogDetail, CatalogList, selectedCatalog } from './Catalog';
import { catalogNames } from './labels';
import { ReadError } from './ReadError';
import { queryClient, useProfile, type Profile } from './session';
import './style.css';

const route = location.pathname.replace(/^\/catalogs\/?/, '').replace(/\/$/, '');

function Sidebar({ profile }: { profile?: Profile }) {
  return <aside className="sidebar">
    <div className="brand"><span className="brand-mark" aria-hidden="true">PD</span>
      <div><strong>PROF DEV HUB</strong><small>ИТМО · иностранные языки</small></div>
    </div>
    <nav aria-label="Навигация">
      <a href="/">В кабинет</a>
      {profile && <>
        <span className="nav-heading">Возможности</span>
        <a href="/catalogs" aria-current={!route && !selectedCatalog ? 'page' : undefined}>Все каталоги</a>
        {Object.entries(catalogNames).map(([kind, name]) => <a key={kind} href={'/catalogs?kind=' + kind}
          aria-current={!route && selectedCatalog === kind ? 'page' : undefined}>{name}</a>)}
      </>}
    </nav>
    {profile && <div className="identity"><span className="avatar" aria-hidden="true">{profile.display_name.slice(0, 1)}</span>
      <div><strong>{profile.display_name}</strong></div></div>}
  </aside>;
}

function CatalogApp() {
  const profile = useProfile();
  return <div className="shell">
    <Sidebar profile={profile.data ?? undefined} />
    <main>
      {profile.isError && <ReadError error={profile.error} retry={() => profile.refetch()} />}
      {profile.isPending ? <p role="status">Проверяем профиль…</p>
        : !profile.data && profile.isError ? null
        : !profile.data ? <section className="panel"><h1>Требуется вход</h1><p>Войдите в кабинет, чтобы открыть каталоги.</p></section>
        : !route || route === 'new' ? <CatalogList create={route === 'new'} />
        : <CatalogDetail id={route} />}
    </main>
  </div>;
}

createRoot(document.getElementById('root')!).render(
  <ConfigProvider theme={{ token: {
    colorPrimary: '#2945c7', colorText: '#191d27', colorBorder: '#cbd1dd',
    borderRadius: 7, fontSize: 15, fontFamily: 'Inter, system-ui, sans-serif',
    controlHeight: 39,
  } }}>
    <QueryClientProvider client={queryClient}><CatalogApp /></QueryClientProvider>
  </ConfigProvider>,
);
