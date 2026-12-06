import { useEffect } from 'react';
import { createRoot } from 'react-dom/client';
import { ConfigProvider } from 'antd';
import { QueryClientProvider } from '@tanstack/react-query';
import { CatalogDetail, CatalogList, selectedCatalog } from './Catalog';
import { catalogNames } from './labels';
import { ReadError } from './ReadError';
import { queryClient, useProfile, type Profile } from './session';
import { clearMeetingAttempt } from './meetingApi';
import { MeetingDetail, MeetingWorkspace } from './Meetings';
import { ProjectBoard, ProjectDetail, ProjectForm } from './Projects';
import { ParticipationDetail, ParticipationList } from './Participation';
import './style.css';

const [, section, route = ''] = location.pathname.split('/');
const projects = section === 'projects';
const mine = new URLSearchParams(location.search).get('mine') === 'true';
if (section === 'meetings') document.title = 'Встречи 1-на-1 · FTTC PROF DEV HUB';
if (section === 'portfolio') document.title = 'Портфолио · FTTC PROF DEV HUB';
if (section === 'participations') document.title = 'Моё участие · FTTC PROF DEV HUB';
if (projects) document.title = 'Доска проектов · FTTC PROF DEV HUB';

function Sidebar({ profile }: { profile?: Profile }) {
  return <aside className="sidebar">
    <div className="brand"><span className="brand-mark" aria-hidden="true">PD</span>
      <div><strong>PROF DEV HUB</strong><small>ИТМО · иностранные языки</small></div>
    </div>
    <nav aria-label="Навигация">
      <a href="/">В кабинет</a>
      {profile && <>
        {profile.roles.includes('supervisor') && <a href="/meetings" aria-current={section === 'meetings' ? 'page' : undefined}>Встречи 1-на-1</a>}
        {profile.roles.includes('teacher') && <>
          <a href="/participations" aria-current={section === 'participations' && !route ? 'page' : undefined}>Моё участие</a>
          <a href="/portfolio" aria-current={section === 'portfolio' ? 'page' : undefined}>Портфолио</a>
        </>}
        <a href="/projects" aria-current={projects && !route && !mine ? 'page' : undefined}>Доска проектов</a>
        <a href="/projects?mine=true" aria-current={projects && !route && mine ? 'page' : undefined}>Мои проекты</a>
        <span className="nav-heading">Возможности</span>
        <a href="/catalogs" aria-current={section === 'catalogs' && !route && !selectedCatalog ? 'page' : undefined}>Все каталоги</a>
        {Object.entries(catalogNames).map(([kind, name]) => <a key={kind} href={'/catalogs?kind=' + kind}
          aria-current={section === 'catalogs' && !route && selectedCatalog === kind ? 'page' : undefined}>{name}</a>)}
      </>}
    </nav>
    {profile && <div className="identity"><span className="avatar" aria-hidden="true">{profile.display_name.slice(0, 1)}</span>
      <div><strong>{profile.display_name}</strong></div></div>}
  </aside>;
}

function Section({ profile }: { profile: Profile }) {
  const teacher = profile.roles.includes('teacher');
  if (section === 'meetings') {
    if (!profile.roles.includes('supervisor')) return <section className="panel"><h1>Раздел доступен руководителю</h1></section>;
    return route ? <MeetingDetail profile={profile.id} id={route} /> : <MeetingWorkspace profile={profile.id} />;
  }
  if (section === 'participations' || section === 'portfolio') {
    if (!teacher) return <section className="panel"><h1>Раздел доступен преподавателю</h1></section>;
    return route ? <ParticipationDetail id={route} /> : <ParticipationList portfolio={section === 'portfolio'} />;
  }
  if (projects) {
    if (!route) return <ProjectBoard mine={mine} />;
    return route === 'new' ? <ProjectForm /> : <ProjectDetail id={route} />;
  }
  return !route || route === 'new' ? <CatalogList create={route === 'new'} /> : <CatalogDetail id={route} teacher={teacher} />;
}

function HubApp() {
  const profile = useProfile();
  useEffect(() => {
    if (section === 'meetings' && profile.isSuccess && !profile.data?.roles.includes('supervisor')) {
      clearMeetingAttempt();
    }
  }, [profile.isSuccess, profile.data]);
  return <div className="shell">
    <Sidebar profile={profile.data ?? undefined} />
    <main>
      {profile.isError && <ReadError error={profile.error} retry={() => profile.refetch()} />}
      {profile.isPending ? <p role="status">Проверяем профиль…</p>
        : profile.isError && (section === 'meetings' || !profile.data) ? null
        : !profile.data ? <section className="panel"><h1>Требуется вход</h1><p>Войдите в кабинет, чтобы открыть раздел.</p></section>
        : <Section profile={profile.data} />}
    </main>
  </div>;
}

createRoot(document.getElementById('root')!).render(
  <ConfigProvider theme={{ token: {
    colorPrimary: '#2945c7', colorText: '#191d27', colorBorder: '#cbd1dd',
    borderRadius: 7, fontSize: 15, fontFamily: 'Inter, system-ui, sans-serif',
    controlHeight: 39,
  } }}>
    <QueryClientProvider client={queryClient}><HubApp /></QueryClientProvider>
  </ConfigProvider>,
);
