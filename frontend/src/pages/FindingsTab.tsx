import { useCallback, useEffect, useMemo, useState } from 'react'
import { api } from '../api'
import { Confidence, ErrorBox, FixPill, ReviewPill, Severity, Spinner, VerdictPill } from '../components/bits'
import { AGREEMENT, LABELS, location, plural, type Tone } from '../format'
import type { FindingRow, Label, Project, Status } from '../types'

type Filter = 'all' | Label | 'not_run'

const SEV_ORDER: Record<string, number> = { critical: 0, high: 1, medium: 2, low: 3, info: 4, '': 5 }
// Running more findings than this at once asks first: every run calls two models and uses API credit.
const CONFIRM_ABOVE = 25

export default function FindingsTab({ project }: { project: Project }) {
  const [rows, setRows] = useState<FindingRow[] | null>(null)
  const [running, setRunning] = useState<Status['running']>([])
  const [fixing, setFixing] = useState<Status['remediating']>([])
  const [selected, setSelected] = useState<Set<string>>(new Set())
  const [filter, setFilter] = useState<Filter>('all')
  const [query, setQuery] = useState('')
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')
  const [showImport, setShowImport] = useState(false)

  const load = useCallback(() => api.findings(project.id).then(setRows, (e) => setError(e.message)), [project.id])
  useEffect(() => { load() }, [load])

  const active = (rows || []).some((r) => r.status === 'queued' || r.status === 'running'
    || r.remediation_status === 'queued' || r.remediation_status === 'running')
  useEffect(() => {
    if (!active) { setRunning([]); setFixing([]); return }
    const tick = () => {
      load()
      api.status().then((s) => { setRunning(s.running); setFixing(s.remediating || []) }, () => {})
    }
    tick()
    const t = window.setInterval(tick, 2000)
    return () => window.clearInterval(t)
  }, [active, load])

  const counts = useMemo(() => {
    const c = { total: 0, true_positive: 0, false_positive: 0, needs_review: 0, not_run: 0 }
    for (const r of rows || []) {
      c.total++
      if (r.status === 'done' && r.label) c[r.label]++
      else if (r.status !== 'queued' && r.status !== 'running') c.not_run++
    }
    return c
  }, [rows])

  const shown = useMemo(() => {
    const q = query.trim().toLowerCase()
    return (rows || [])
      .filter((r) => filter === 'all' || (filter === 'not_run' ? !r.label : r.label === filter))
      .filter((r) => !q || `${r.title} ${r.repo} ${r.path} ${r.cwe} ${r.external_id}`.toLowerCase().includes(q))
      .sort((a, b) => (SEV_ORDER[a.severity] ?? 5) - (SEV_ORDER[b.severity] ?? 5))
  }, [rows, filter, query])

  const confirmedToFix = (rows || []).filter((r) => (r.review_label ? r.review_label === 'true_positive'
    : r.status === 'done' && r.label === 'true_positive') && !r.remediation_status).length

  async function fixConfirmed() {
    setError('')
    setNotice('')
    if (!window.confirm(`Write fixes for ${plural(confirmedToFix, 'confirmed finding')}? Each calls the remediator and a reviewer.`)) return
    try {
      const r = await api.remediate(project.id, 'true_positives')
      setNotice(`Started ${plural(r.started, 'fix', 'fixes')}.`)
      load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  async function run(scope: 'selected' | 'pending' | 'all') {
    setError('')
    setNotice('')
    if (scope === 'all' && !window.confirm(`Re-run every finding (${counts.total})? Each run calls both models.`)) return
    const n = scope === 'pending' ? counts.not_run : selected.size
    if (scope !== 'all' && n > CONFIRM_ABOVE
        && !window.confirm(`Adjudicate ${plural(n, 'finding')}? Each run calls both models, which uses API credit.`)) return
    try {
      const r = await api.adjudicate(project.id, scope, [...selected])
      setNotice(r.started ? `Started ${plural(r.started, 'adjudication')}.` : 'Those findings are already running.')
      setSelected(new Set())
      load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  const toggle = (id: string) => setSelected((s) => {
    const n = new Set(s)
    if (n.has(id)) n.delete(id)
    else n.add(id)
    return n
  })
  const allShown = shown.length > 0 && shown.every((r) => selected.has(r.id))
  const readyRepos = project.repos.filter((r) => r.status === 'ready').length
  const progress = new Map(running.map((r) => [r.adjudication_id, r.progress]))
  const fixProgress = new Map(fixing.map((r) => [r.remediation_id, r.progress]))

  if (!rows) return <Spinner label="Loading findings" />

  return (
    <>
      <Summary counts={counts} />
      <ErrorBox error={error} />
      {notice && <div className="ok-note small" role="status">{notice}</div>}
      {project.repos.length > 0 && readyRepos === 0 && (
        <div className="notice small">No repository is ready yet, so judges can only read the finding itself.</div>
      )}

      <div className="row toolbar">
        <button className="primary" onClick={() => setShowImport((v) => !v)} aria-expanded={showImport}>
          Import findings
        </button>
        <span className="spacer" />
        <button disabled={!selected.size} onClick={() => run('selected')}>
          Adjudicate selected{selected.size ? ` (${selected.size})` : ''}
        </button>
        <button disabled={!counts.not_run} onClick={() => run('pending')}>Adjudicate new ({counts.not_run})</button>
        <button disabled={!counts.total} onClick={() => run('all')}>Re-run all</button>
        {project.remediator_id && (
          <button disabled={!confirmedToFix} onClick={fixConfirmed}
            title="Writes a fix for each true positive that doesn't have one yet">
            Fix confirmed ({confirmedToFix})
          </button>
        )}
        <a className="button" href={api.reportUrl(project.id, 'md')}>Export Markdown</a>
        <a className="button" href={api.reportUrl(project.id, 'json')}>Export JSON</a>
      </div>

      {showImport && <ImportCard project={project} onDone={(n) => { setShowImport(false); setNotice(n); load() }} />}

      <div className="card">
        {rows.length === 0 ? (
          <p className="muted">No findings yet. Import a Mythos report (JSON, SARIF or text), or add one by hand.</p>
        ) : (
          <>
            <div className="filters">
              <div className="seg" role="group" aria-label="Filter by verdict">
                {([['all', 'All'], ['true_positive', 'True positives'], ['false_positive', 'False positives'],
                  ['needs_review', 'Needs review'], ['not_run', 'Not run']] as [Filter, string][]).map(([k, label]) => (
                  <button key={k} aria-pressed={filter === k} onClick={() => setFilter(k)}>{label}</button>
                ))}
              </div>
              <input type="search" placeholder="Search title, file, CWE…" value={query} aria-label="Search findings"
                onChange={(e) => setQuery(e.target.value)} />
              <span className="muted small">{plural(shown.length, 'finding')}</span>
            </div>
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th><input type="checkbox" aria-label="Select all shown" checked={allShown}
                      onChange={() => setSelected(allShown ? new Set() : new Set(shown.map((r) => r.id)))} /></th>
                    <th>Severity</th><th>Finding</th><th>Verdict</th><th>Confidence</th><th>Judges</th>
                    <th>Human review</th>{project.remediator_id && <th>Fix</th>}
                  </tr>
                </thead>
                <tbody>
                  {shown.map((r) => (
                    <tr key={r.id}>
                      <td><input type="checkbox" aria-label={`Select ${r.title}`} checked={selected.has(r.id)}
                        onChange={() => toggle(r.id)} /></td>
                      <td><Severity value={r.severity} /></td>
                      <td>
                        <a className="title" href={`#/f/${r.id}`}>{r.title}</a>
                        <div className="small loc mono">{location(r.repo, r.path, r.line)}{r.cwe ? ` · ${r.cwe}` : ''}</div>
                      </td>
                      <td>
                        {r.status === 'queued' || r.status === 'running' ? (
                          <span className="small"><Spinner label="Adjudicating" />{' '}
                            {(r.adjudication_id && progress.get(r.adjudication_id)) || (r.status === 'queued' ? 'Queued' : 'Running')}
                          </span>
                        ) : r.status === 'failed' ? (
                          <span className="small text-critical" title={r.error || ''}>✕ Failed</span>
                        ) : <VerdictPill label={r.label} />}
                      </td>
                      <td><Confidence value={r.status === 'done' ? r.confidence : null} /></td>
                      <td className="small muted">{r.status === 'done' && r.agreement ? AGREEMENT[r.agreement] : ''}</td>
                      <td><ReviewPill label={r.review_label} /></td>
                      {project.remediator_id && (
                        <td>{r.remediation_status === 'queued' || r.remediation_status === 'running' ? (
                          <span className="small"><Spinner label="Writing a fix" />{' '}
                            {(r.remediation_id && fixProgress.get(r.remediation_id)) || 'Queued'}</span>
                        ) : r.remediation_status === 'failed' ? <span className="small text-critical">✕ Failed</span>
                          : <FixPill outcome={r.remediation_outcome} decision={r.remediation_decision} />}</td>
                      )}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          </>
        )}
      </div>
    </>
  )
}

function Summary({ counts }: { counts: Record<'total' | Label | 'not_run', number> }) {
  const parts: { key: string; label: string; tone: Tone; n: number }[] = [
    { key: 'true_positive', label: LABELS.true_positive.text, tone: 'critical', n: counts.true_positive },
    { key: 'false_positive', label: LABELS.false_positive.text, tone: 'good', n: counts.false_positive },
    { key: 'needs_review', label: LABELS.needs_review.text, tone: 'warning', n: counts.needs_review },
    { key: 'not_run', label: 'Not run yet', tone: 'neutral', n: counts.not_run },
  ]
  return (
    <>
      <div className="kpis">
        <div className="kpi"><span className="kpi-label">Findings</span><span className="kpi-value">{counts.total}</span></div>
        {parts.map((p) => (
          <div className="kpi" key={p.key}>
            <span className="kpi-label"><span className={`dot status-${p.tone}`} aria-hidden="true" />{p.label}</span>
            <span className="kpi-value">{p.n}</span>
          </div>
        ))}
      </div>
      {counts.total > 0 && (
        <div className="card">
          <div className="dist" role="img" aria-label={parts.map((p) => `${p.label}: ${p.n}`).join(', ')}>
            {parts.filter((p) => p.n).map((p) => (
              <span key={p.key} className={`dist-part status-${p.tone}`} style={{ flexGrow: p.n }}
                title={`${p.label}: ${p.n} (${Math.round((100 * p.n) / counts.total)}%)`} />
            ))}
          </div>
          <ul className="legend">
            {parts.map((p) => (
              <li key={p.key}><span className={`dot status-${p.tone}`} aria-hidden="true" />{p.label}
                <span className="muted num">{Math.round((100 * p.n) / counts.total)}%</span></li>
            ))}
          </ul>
        </div>
      )}
    </>
  )
}

function ImportCard({ project, onDone }: { project: Project; onDone: (message: string) => void }) {
  const [mode, setMode] = useState<'file' | 'paste' | 'one'>('file')
  const [content, setContent] = useState('')
  const [filename, setFilename] = useState('')
  const [format, setFormat] = useState('auto')
  const [repo, setRepo] = useState('')
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const [one, setOne] = useState({ title: '', severity: 'high', cwe: '', repo: '', path: '', line: '', description: '' })

  async function readFile(f: File | undefined) {
    if (!f) return
    setError('')
    const excel = /\.(xlsx|xlsm)$/i.test(f.name)
    if (/\.xls$/i.test(f.name)) { setError('Older .xls files aren’t read. In Excel, save it as .xlsx or .csv.'); return }
    if (f.size > (excel ? 14 : 20) * 1024 * 1024) { setError(`That file is larger than ${excel ? 14 : 20} MB`); return }
    setFilename(f.name)
    // Excel files are binary, so they travel base64-encoded inside the JSON request.
    setContent(excel ? toBase64(await f.arrayBuffer()) : await f.text())
    setFormat('auto')
  }

  async function submit(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      if (mode === 'one') {
        await api.addFinding(project.id, { ...one, line: one.line ? Number(one.line) : null })
        onDone('Added the finding.')
      } else {
        const r = await api.importFindings(project.id, content, filename, format, repo)
        onDone(`Imported ${plural(r.imported, 'finding')} (${r.format.toUpperCase()}).` + (r.skipped_count
          ? ` Skipped ${plural(r.skipped_count, 'row')}: ${r.skipped.slice(0, 5).join('; ')}${r.skipped_count > 5 ? '…' : ''}`
          : ''))
      }
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const repoNames = project.repos.map((r) => r.name)
  return (
    <form className="card" onSubmit={submit}>
      <div className="card-head">
        <div>
          <h2>Import findings</h2>
          <p className="muted small">CSV, Excel (.xlsx), JSON and SARIF are read directly; a spreadsheet needs one row per
            finding under a heading row (<a href="/api/import-template.csv">download a template</a>). A Markdown or text report is read by the champion
            model, which turns it into findings without judging them.</p>
        </div>
        <div className="seg" role="group" aria-label="How to add findings">
          {([['file', 'Upload a file'], ['paste', 'Paste a report'], ['one', 'Add one finding']] as const).map(([k, l]) => (
            <button type="button" key={k} aria-pressed={mode === k}
              onClick={() => { setMode(k); setContent(''); setFilename(''); setFormat('auto'); setError('') }}>{l}</button>
          ))}
        </div>
      </div>
      <ErrorBox error={error} />
      {mode !== 'one' ? (
        <div className="form-grid">
          {mode === 'file' ? (
            <label className="field full">Findings file (.csv, .xlsx, .json, .sarif, .md, .txt)
              <input type="file"
                accept=".csv,.tsv,.xlsx,.xlsm,.json,.sarif,.md,.markdown,.txt,application/json,text/*,application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
                onChange={(e) => readFile(e.target.files?.[0])} />
              {filename && <span className="hint">{filename} is ready to import</span>}
            </label>
          ) : (
            <label className="field full">Report
              <textarea rows={10} value={content} onChange={(e) => { setContent(e.target.value); setFilename('') }}
                placeholder="Paste CSV (with a heading row), JSON, SARIF, Markdown or plain text" />
            </label>
          )}
          <label className="field">Format
            <select value={format} onChange={(e) => setFormat(e.target.value)}>
              <option value="auto">Detect automatically</option>
              <option value="json">JSON</option>
              <option value="sarif">SARIF</option>
              <option value="csv">CSV</option>
              {mode === 'file' && <option value="xlsx">Excel (.xlsx)</option>}
              <option value="text">Markdown or text (read by the champion model)</option>
            </select>
          </label>
          <label className="field">Repository, if the report doesn’t say
            <select value={repo} onChange={(e) => setRepo(e.target.value)}>
              <option value="">Work it out from the file paths</option>
              {repoNames.map((n) => <option key={n}>{n}</option>)}
            </select>
          </label>
        </div>
      ) : (
        <div className="form-grid">
          <label className="field full">Title
            <input value={one.title} required maxLength={300} onChange={(e) => setOne({ ...one, title: e.target.value })}
              placeholder="SQL injection in get_user" />
          </label>
          <label className="field">Severity
            <select value={one.severity} onChange={(e) => setOne({ ...one, severity: e.target.value })}>
              {['critical', 'high', 'medium', 'low', 'info'].map((s) => <option key={s}>{s}</option>)}
            </select>
          </label>
          <label className="field">CWE
            <input value={one.cwe} onChange={(e) => setOne({ ...one, cwe: e.target.value })} placeholder="CWE-89" />
          </label>
          <label className="field">Repository
            <select value={one.repo} onChange={(e) => setOne({ ...one, repo: e.target.value })}>
              <option value="">Work it out from the path</option>
              {repoNames.map((n) => <option key={n}>{n}</option>)}
            </select>
          </label>
          <div className="form-grid">
            <label className="field">File path
              <input value={one.path} onChange={(e) => setOne({ ...one, path: e.target.value })} placeholder="app/users.py" />
            </label>
            <label className="field">Line
              <input type="number" min={1} value={one.line} onChange={(e) => setOne({ ...one, line: e.target.value })} />
            </label>
          </div>
          <label className="field full">Description
            <textarea rows={5} value={one.description} maxLength={20000}
              onChange={(e) => setOne({ ...one, description: e.target.value })}
              placeholder="What the scanner said: the source, the sink, why it thinks it's exploitable" />
          </label>
        </div>
      )}
      <div className="row end mt">
        <button className="primary" disabled={busy || (mode === 'one' ? !one.title.trim() : !content.trim())}>
          {busy ? <><Spinner label="Importing" /> Importing…</> : mode === 'one' ? 'Add finding' : 'Import'}
        </button>
      </div>
    </form>
  )
}

function toBase64(buf: ArrayBuffer): string {
  const bytes = new Uint8Array(buf)
  let binary = ''
  for (let i = 0; i < bytes.length; i += 0x8000) binary += String.fromCharCode(...bytes.subarray(i, i + 0x8000))
  return btoa(binary)
}
