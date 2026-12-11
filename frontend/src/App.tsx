import { useCallback, useEffect, useState } from 'react'
import { api } from './api'
import { ErrorBox } from './components/bits'
import FindingPage from './pages/FindingPage'
import ModelsPage from './pages/ModelsPage'
import ProjectPage from './pages/ProjectPage'
import type { ProjectSummary, Status } from './types'

export type Route =
  | { page: 'home' }
  | { page: 'models' }
  | { page: 'project'; pid: string; tab: 'findings' | 'setup' | 'scoreboard' }
  | { page: 'finding'; fid: string }

export function parseRoute(hash: string): Route {
  const parts = hash.replace(/^#\/?/, '').split('/').filter(Boolean)
  if (parts[0] === 'models') return { page: 'models' }
  if (parts[0] === 'p' && parts[1]) {
    const tab = parts[2] === 'setup' || parts[2] === 'scoreboard' ? parts[2] : 'findings'
    return { page: 'project', pid: parts[1], tab }
  }
  if (parts[0] === 'f' && parts[1]) return { page: 'finding', fid: parts[1] }
  return { page: 'home' }
}

export const go = (hash: string) => { window.location.hash = hash }

export default function App() {
  const [route, setRoute] = useState<Route>(() => parseRoute(window.location.hash))
  const [projects, setProjects] = useState<ProjectSummary[] | null>(null)
  const [status, setStatus] = useState<Status | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    const onHash = () => setRoute(parseRoute(window.location.hash))
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const refreshProjects = useCallback(() => {
    api.projects().then(setProjects, (e) => setError(e.message))
  }, [])
  useEffect(() => {
    refreshProjects()
    api.status().then(setStatus, (e) => setError(e.message))
  }, [refreshProjects])

  const activePid = route.page === 'project' ? route.pid : null

  return (
    <div className="layout">
      <aside className="sidebar">
        <a className="brand" href="#/">
          <img src="/favicon.svg" alt="" width="26" height="26" />
          AppSec Adjudicator
        </a>
        <nav aria-label="Projects">
          <div className="side-title">Projects</div>
          <ul className="nav">
            {(projects || []).map((p) => (
              <li key={p.id}>
                <a href={`#/p/${p.id}`} aria-current={p.id === activePid ? 'page' : undefined}>{p.name}</a>
              </li>
            ))}
            <li><a href="#/" aria-current={route.page === 'home' ? 'page' : undefined}>+ New project</a></li>
          </ul>
        </nav>
        <nav aria-label="Settings">
          <div className="side-title">Settings</div>
          <ul className="nav">
            <li><a href="#/models" aria-current={route.page === 'models' ? 'page' : undefined}>Models</a></li>
          </ul>
        </nav>
        <p className="side-foot muted small">
          Verdicts are written by AI models. Check the cited code before acting on them.
        </p>
      </aside>
      <main className="main">
        <ErrorBox error={error} />
        {route.page === 'home' && <Home projects={projects} onCreated={refreshProjects} />}
        {route.page === 'models' && <ModelsPage status={status} />}
        {route.page === 'project' && (
          <ProjectPage key={route.pid} pid={route.pid} tab={route.tab} status={status}
            onChanged={refreshProjects} />
        )}
        {route.page === 'finding' && <FindingPage key={route.fid} fid={route.fid} />}
      </main>
    </div>
  )
}

function Home({ projects, onCreated }: { projects: ProjectSummary[] | null; onCreated: () => void }) {
  const [name, setName] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function create(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const p = await api.createProject({
        name: name.trim(), fp_definition: '', champion_id: null, challenger_id: null, remediator_id: null,
        remediation_guidance: '',
      })
      onCreated()
      go(`#/p/${p.id}/setup`)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="empty">
      <h1>Separate real vulnerabilities from noise</h1>
      <p className="muted">
        Import the findings a frontier model such as Mythos reported. Two different models — a champion and a
        challenger — each investigate every finding in your application’s code, across all its repositories, and
        decide whether it’s a true or false positive, how exploitable it is, and what mitigates it. You define what
        a false positive means in plain language.
      </p>
      <form className="card" onSubmit={create}>
        <div className="card-head"><h2>New project</h2></div>
        <ErrorBox error={error} />
        <div className="row">
          <input aria-label="Project name" placeholder="Application name, for example Checkout service"
            value={name} onChange={(e) => setName(e.target.value)} maxLength={120} required className="spacer" />
          <button className="primary" disabled={busy || !name.trim()}>Create</button>
        </div>
      </form>
      {projects && projects.length > 0 && (
        <p className="muted small">Or open a project from the list on the left.</p>
      )}
      <p className="muted small">First time? Add your models in <a href="#/models">Models</a>.</p>
    </div>
  )
}
