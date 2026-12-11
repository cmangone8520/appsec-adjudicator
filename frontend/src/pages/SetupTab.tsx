import { useEffect, useState } from 'react'
import { api } from '../api'
import { ErrorBox, Spinner } from '../components/bits'
import { PROVIDER_SHORT, when } from '../format'
import type { Model, Project, Repo, Status } from '../types'

const FP_EXAMPLE = `A finding is a false positive if any of these is true:
- The code is only in tests, fixtures, examples or developer tooling that never ships.
- The input can't be controlled by an attacker (it comes from our own config or a trusted internal service).
- A framework or gateway control fully blocks it (for example the gateway requires SSO for that route).
- It needs an attacker who is already an administrator.
Hard-coded secrets in test code are false positives. Missing rate limiting on its own is not a vulnerability for us.`

const GUIDANCE_EXAMPLE = `- Use our existing helpers: escape_html() in shop-api/app/html.py for output, db.query() for SQL.
- Don't add new dependencies.
- Keep public API responses unchanged.
- Add a pytest regression test next to the existing tests.`

export default function SetupTab({ project, status, onSaved, reload }: {
  project: Project; status: Status | null; onSaved: (p: Project) => void; reload: () => void
}) {
  const [models, setModels] = useState<Model[]>([])
  const [form, setForm] = useState({
    name: project.name, fp_definition: project.fp_definition,
    champion_id: project.champion_id, challenger_id: project.challenger_id,
    remediator_id: project.remediator_id, remediation_guidance: project.remediation_guidance || '',
  })
  const [error, setError] = useState('')
  const [saved, setSaved] = useState(false)
  const [busy, setBusy] = useState(false)

  useEffect(() => { api.models().then(setModels, (e) => setError(e.message)) }, [])

  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    setSaved(false)
    try {
      onSaved(await api.updateProject(project.id, { ...form, name: form.name.trim() }))
      setSaved(true)
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const option = (m: Model) => (
    <option key={m.id} value={m.id}>{m.label} — {PROVIDER_SHORT[m.provider] || m.provider} {m.model}</option>
  )

  return (
    <>
      <form className="card" onSubmit={save}>
        <div className="card-head">
          <div>
            <h2>Judging rules</h2>
            <p className="muted small">Both judges follow your definition, and say which parts of it applied.</p>
          </div>
        </div>
        <ErrorBox error={error} />
        {saved && <div className="ok-note small" role="status">Saved. New adjudications use these settings.</div>}
        <div className="form-grid">
          <label className="field full">Project name
            <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} required maxLength={120} />
          </label>
          <label className="field full">What counts as a false positive, in plain language
            <textarea rows={8} value={form.fp_definition} maxLength={20000}
              onChange={(e) => setForm({ ...form, fp_definition: e.target.value })}
              placeholder={FP_EXAMPLE} />
            <span className="hint">Leave empty to use the usual meaning: the vulnerability isn’t really there, or no
              attacker can reach or exploit it.{' '}
              {!form.fp_definition && (
                <button type="button" className="link" onClick={() => setForm({ ...form, fp_definition: FP_EXAMPLE })}>
                  Start from the example
                </button>
              )}</span>
          </label>
          <label className="field">Champion
            <select value={form.champion_id || ''} onChange={(e) => setForm({ ...form, champion_id: e.target.value || null })}>
              <option value="">Choose a model…</option>
              {models.map(option)}
            </select>
            <span className="hint">The model whose judgement you trust today.</span>
          </label>
          <label className="field">Challenger
            <select value={form.challenger_id || ''}
              onChange={(e) => setForm({ ...form, challenger_id: e.target.value || null })}>
              <option value="">Choose a model…</option>
              {models.filter((m) => m.id !== form.champion_id).map(option)}
            </select>
            <span className="hint">A different model that checks the champion. Promote it if it scores better.</span>
          </label>
        </div>
        <h3 className="section">Fixes</h3>
        <div className="form-grid">
          <label className="field">Remediator
            <select value={form.remediator_id || ''}
              onChange={(e) => setForm({ ...form, remediator_id: e.target.value || null })}>
              <option value="">None (no fixes)</option>
              {models.map(option)}
            </select>
            <span className="hint">Writes a fix for each confirmed finding. A judge from a different vendor, when
              there is one, reviews every fix. Strong coding models do best here.</span>
          </label>
          <label className="field full">How fixes should be written, in plain language (optional)
            <textarea rows={4} value={form.remediation_guidance} maxLength={20000}
              onChange={(e) => setForm({ ...form, remediation_guidance: e.target.value })}
              placeholder={GUIDANCE_EXAMPLE} />
            <span className="hint">The remediator follows this, and the reviewer checks the fix against it.</span>
          </label>
        </div>
        {models.length < 2 && (
          <p className="small muted mt">You need at least two models. <a href="#/models">Add models</a>.</p>
        )}
        <div className="row end mt">
          <button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save'}</button>
        </div>
      </form>
      <Repositories project={project} status={status} reload={reload} />
    </>
  )
}

function Repositories({ project, status, reload }: { project: Project; status: Status | null; reload: () => void }) {
  const [url, setUrl] = useState('')
  const [ref, setRef] = useState('')
  const [role, setRole] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)

  async function add(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      await api.addRepo(project.id, url.trim(), ref.trim(), role.trim())
      setUrl('')
      setRef('')
      setRole('')
      reload()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  async function act(fn: () => Promise<unknown>) {
    setError('')
    try {
      await fn()
      reload()
    } catch (err) {
      setError((err as Error).message)
    }
  }

  return (
    <div className="card">
      <div className="card-head">
        <div>
          <h2>Repositories</h2>
          <p className="muted small">Every repository that makes up the application — services, gateway, shared
            libraries, infrastructure — so the judges can follow data and controls across them. Each is cloned
            read-only to this computer.</p>
        </div>
      </div>
      {status && !status.github_token && (
        <div className="notice small">No GITHUB_TOKEN is set, so only public repositories can be cloned. Add a
          read-only token to <code>.env</code> for private ones.</div>
      )}
      <ErrorBox error={error} />
      {project.repos.length > 0 && (
        <div className="table-scroll">
          <table className="table">
            <thead><tr><th>Repository</th><th>Role in the application</th><th>Status</th><th /></tr></thead>
            <tbody>
              {project.repos.map((r) => <RepoRow key={r.id} repo={r} act={act} />)}
            </tbody>
          </table>
        </div>
      )}
      <form onSubmit={add} className="mt">
        <div className="form-grid">
          <label className="field">GitHub URL
            <input value={url} onChange={(e) => setUrl(e.target.value)} required placeholder="https://github.com/org/repo" />
          </label>
          <label className="field">Branch, tag or commit (optional)
            <input value={ref} onChange={(e) => setRef(e.target.value)} placeholder="Default branch" />
          </label>
          <label className="field full">Role (optional)
            <input value={role} onChange={(e) => setRole(e.target.value)} maxLength={1000}
              placeholder="For example: API gateway in front of every service; enforces SSO on /admin" />
          </label>
        </div>
        <div className="row end mt">
          <button className="primary" disabled={busy || !url.trim()}>{busy ? 'Adding…' : 'Add repository'}</button>
        </div>
      </form>
    </div>
  )
}

function RepoRow({ repo: r, act }: { repo: Repo; act: (fn: () => Promise<unknown>) => void }) {
  const [role, setRole] = useState(r.role)
  return (
    <tr>
      <td>
        <b>{r.name}</b>
        <div className="muted small wrap">{r.url}{r.ref ? ` @ ${r.ref}` : ''}</div>
      </td>
      <td>
        <input aria-label={`Role of ${r.name}`} value={role} onChange={(e) => setRole(e.target.value)}
          onBlur={() => role !== r.role && act(() => api.setRepoRole(r.id, role))} maxLength={1000} />
      </td>
      <td className="small">
        {r.status === 'ready' && <span className="text-good">✓ Ready</span>}
        {(r.status === 'cloning' || r.status === 'new') && <><Spinner label="Cloning" /> Cloning…</>}
        {r.status === 'error' && <span className="text-critical">✕ Failed</span>}
        <div className="muted wrap">{r.status === 'error' ? r.detail : [r.detail, r.commit_sha.slice(0, 10),
          when(r.synced_at)].filter(Boolean).join(' · ')}</div>
      </td>
      <td>
        <div className="row end">
          <button className="sm" disabled={r.status === 'cloning'} onClick={() => act(() => api.syncRepo(r.id))}>
            Update
          </button>
          <button className="sm danger" disabled={r.status === 'cloning'}
            onClick={() => window.confirm(`Remove ${r.name} and its cloned code?`) && act(() => api.deleteRepo(r.id))}>
            Remove
          </button>
        </div>
      </td>
    </tr>
  )
}
