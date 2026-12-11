import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { go } from '../App'
import { ErrorBox, Spinner } from '../components/bits'
import type { Project, Status } from '../types'
import FindingsTab from './FindingsTab'
import ScoreboardTab from './ScoreboardTab'
import SetupTab from './SetupTab'

export default function ProjectPage({ pid, tab, status, onChanged }: {
  pid: string; tab: 'findings' | 'setup' | 'scoreboard'; status: Status | null; onChanged: () => void
}) {
  const [project, setProject] = useState<Project | null>(null)
  const [error, setError] = useState('')

  const load = useCallback(() => api.project(pid).then(setProject, (e) => setError(e.message)), [pid])
  useEffect(() => { load() }, [load])

  // While a repository is cloning, check back until it's ready.
  const cloning = project?.repos.some((r) => r.status === 'cloning' || r.status === 'new')
  useEffect(() => {
    if (!cloning) return
    const t = window.setInterval(load, 2000)
    return () => window.clearInterval(t)
  }, [cloning, load])

  if (error) return <ErrorBox error={error} />
  if (!project) return <Spinner label="Loading project" />

  async function remove() {
    if (!project || !window.confirm(`Delete “${project.name}”, its findings, verdicts and cloned code?`)) return
    try {
      await api.deleteProject(project.id)
      onChanged()
      go('#/')
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const tabs: [typeof tab, string][] = [['findings', 'Findings'], ['setup', 'Setup'], ['scoreboard', 'Champion vs challenger']]
  return (
    <>
      <div className="page-head">
        <div>
          <h1>{project.name}</h1>
          <p className="muted small">
            Champion: <b>{project.champion?.label || 'not chosen'}</b> · Challenger: <b>{project.challenger?.label
              || 'not chosen'}</b> · {project.repos.length} {project.repos.length === 1 ? 'repository' : 'repositories'}
          </p>
        </div>
        <button className="danger sm" onClick={remove}>Delete project</button>
      </div>
      {project.warnings.map((w) => <div className="notice small" key={w}>{w}</div>)}
      <nav className="tabs" aria-label="Project">
        {tabs.map(([k, label]) => (
          <a key={k} href={`#/p/${pid}${k === 'findings' ? '' : `/${k}`}`} aria-current={tab === k ? 'page' : undefined}>
            {label}
          </a>
        ))}
      </nav>
      {tab === 'findings' && <FindingsTab project={project} />}
      {tab === 'setup' && (
        <SetupTab project={project} status={status} onSaved={(p) => { setProject(p); onChanged() }} reload={load} />
      )}
      {tab === 'scoreboard' && <ScoreboardTab project={project} onPromoted={setProject} />}
    </>
  )
}
