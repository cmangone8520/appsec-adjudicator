import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { go } from '../App'
import { CodeDialog, ErrorBox, FixPill, ProbabilityScale, Severity, Spinner, VerdictPill } from '../components/bits'
import { AGREEMENT, human, location, PROVIDER_SHORT, tokens, when } from '../format'
import type {
  Adjudication, ChangedFile, Evidence, Finding, FixReview, JudgeResult, JudgeVerdict, Remediation, TranscriptEntry,
} from '../types'

type CodeRef = { repo: string; path: string; start: number; end: number }

export default function FindingPage({ fid }: { fid: string }) {
  const [f, setF] = useState<Finding | null>(null)
  const [error, setError] = useState('')
  const [pick, setPick] = useState(0)
  const [code, setCode] = useState<CodeRef | null>(null)

  const load = useCallback(() => api.finding(fid).then(setF, (e) => setError(e.message)), [fid])
  useEffect(() => { load() }, [load])

  const busy = f?.adjudications.some((a) => a.status === 'queued' || a.status === 'running')
  const fixing = f?.remediations?.some((r) => r.status === 'queued' || r.status === 'running')
  useEffect(() => {
    if (!fixing) return
    const t = window.setInterval(load, 2000)
    return () => window.clearInterval(t)
  }, [fixing, load])
  useEffect(() => {
    if (!busy) return
    const t = window.setInterval(load, 2000)
    return () => window.clearInterval(t)
  }, [busy, load])

  if (error) return <ErrorBox error={error} />
  if (!f) return <Spinner label="Loading finding" />

  async function rerun() {
    try {
      await api.adjudicateOne(fid)
      setPick(0)
      load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  async function remove() {
    if (!f || !window.confirm('Delete this finding and its verdicts?')) return
    await api.deleteFinding(f.id).then(() => go(`#/p/${f.project_id}`), (e) => setError(e.message))
  }

  const adj = f.adjudications[pick]
  const show = (e: Evidence | CodeRef) => setCode('line_start' in e
    ? { repo: e.repo, path: e.path, start: e.line_start || 1, end: e.line_end || e.line_start || 1 } : e)

  return (
    <>
      <div className="crumb"><a href={`#/p/${f.project_id}`}>← Findings</a></div>
      <div className="page-head">
        <div>
          <h1>{f.title}</h1>
          <p className="small">
            <Severity value={f.severity} />{f.cwe && <> · {f.cwe}</>} ·{' '}
            {f.path ? (
              <button className="link mono" onClick={() => show({ repo: f.repo, path: f.path, start: f.line || 1, end: f.line || 1 })}>
                {location(f.repo, f.path, f.line)}
              </button>
            ) : <span className="muted">No location given</span>}
            {f.external_id && <span className="muted"> · {f.external_id}</span>}
            <span className="muted"> · from {f.source}</span>
          </p>
        </div>
        <div className="row">
          <button className="primary" onClick={rerun} disabled={busy}>{f.adjudications.length ? 'Re-run' : 'Adjudicate'}</button>
          <button className="danger" onClick={remove}>Delete</button>
        </div>
      </div>

      {f.description && (
        <details className="card more" open={!f.adjudications.length}>
          <summary>What the scanner reported</summary>
          <p className="wrap pre-line">{f.description}</p>
        </details>
      )}

      {f.adjudications.length > 1 && (
        <div className="row toolbar">
          <label className="small muted" htmlFor="run">Run</label>
          <select id="run" className="auto" value={pick} onChange={(e) => setPick(Number(e.target.value))}>
            {f.adjudications.map((a, i) => (
              <option key={a.id} value={i}>{when(a.created_at)}{i === 0 ? ' (latest)' : ''} — {human(a.label || a.status)}</option>
            ))}
          </select>
        </div>
      )}

      {!adj && <div className="card"><p className="muted">Not adjudicated yet.</p></div>}
      {adj && <AdjudicationView adj={adj} onCode={show} />}
      <ReviewCard finding={f} onSaved={load} />
      <FixCard finding={f} busy={!!fixing} onChanged={load} onError={setError} />
      {code && <CodeDialog pid={f.project_id} {...code} onClose={() => setCode(null)} />}
    </>
  )
}

function AdjudicationView({ adj, onCode }: { adj: Adjudication; onCode: (e: Evidence) => void }) {
  if (adj.status === 'queued' || adj.status === 'running') {
    return <div className="card"><Spinner label="Adjudicating" /> The champion and challenger are investigating…</div>
  }
  const d = adj.data
  const c = d.consensus
  return (
    <>
      {adj.status === 'failed' && <div className="alert">This run failed: {adj.error || 'unknown error'}</div>}
      {c && c.label && (
        <div className="card">
          <div className="card-head">
            <div>
              <div className="role">Combined verdict</div>
              <div className="row mt-sm">
                <VerdictPill label={c.label} large />
                {c.confidence !== null && <span className="kpi-value">{c.confidence}%<span className="muted small"> confidence</span></span>}
              </div>
              <p className="muted small mt-sm">{AGREEMENT[c.agreement]}{d.rebuttal_round ? ', after a rebuttal round' : ''}.
                {c.label === 'needs_review' && ' A person should decide this one.'}</p>
            </div>
            <p className="muted small">{when(adj.finished_at)}</p>
          </div>
          {c.tp_probability !== null && <ProbabilityScale value={c.tp_probability} />}
          {adj.error && <p className="small text-critical mt-sm">{adj.error}</p>}
        </div>
      )}
      <div className="judges">
        {d.champion && <JudgeCard j={d.champion} onCode={onCode} />}
        {d.challenger && <JudgeCard j={d.challenger} onCode={onCode} />}
      </div>
      {d.context && (
        <details className="card more">
          <summary>Context both judges were given</summary>
          <pre className="code">{d.context.text}</pre>
        </details>
      )}
    </>
  )
}

function JudgeCard({ j, onCode }: { j: JudgeResult; onCode: (e: Evidence) => void }) {
  const v = j.verdict
  const before = j.rebuttal?.initial
  return (
    <section className="card judge" aria-label={`${j.role}: ${j.model_label}`}>
      <div className="role">{j.role}</div>
      <h2>{j.model_label} <span className="muted small">{PROVIDER_SHORT[j.provider] || j.provider} · {j.model}</span></h2>
      {j.error && <div className="alert small mt-sm">{j.error}</div>}
      {v && (
        <>
          <div className="row mt-sm">
            <VerdictPill label={v.verdict} />
            {before && before.verdict !== v.verdict && (
              <span className="change">changed from {human(before.verdict)} after the rebuttal</span>
            )}
            {before && before.verdict === v.verdict && <span className="change">kept its verdict after the rebuttal</span>}
          </div>
          <ProbabilityScale value={v.tp_probability} before={before?.tp_probability} />
          <p className="mt-sm wrap">{v.summary}</p>
          <VerdictDetails v={v} onCode={onCode} />
        </>
      )}
      {j.rebuttal?.error && <p className="small text-critical">Rebuttal failed: {j.rebuttal.error}</p>}
      <details className="more">
        <summary>Investigation trail ({j.tool_calls + (j.rebuttal?.tool_calls || 0)} code look-ups)</summary>
        <Trail entries={j.transcript} />
        {j.rebuttal?.transcript && j.rebuttal.transcript.length > 0 && (
          <><h3>During the rebuttal</h3><Trail entries={j.rebuttal.transcript} /></>
        )}
      </details>
      <p className="muted small mt-sm">
        {j.seconds}s · {tokens(j.usage.input_tokens)} in ({tokens(j.usage.cache_read_tokens)} cached) ·{' '}
        {tokens(j.usage.output_tokens)} out{j.notes.length ? ` · ${j.notes.join('; ')}` : ''}
      </p>
    </section>
  )
}

function VerdictDetails({ v, onCode }: { v: JudgeVerdict; onCode: (e: Evidence) => void }) {
  return (
    <>
      <dl className="facts">
        <dt>Is it there?</dt><dd><b>{human(v.validity.assessment)}</b> — {v.validity.explanation}</dd>
        <dt>Exploitability</dt><dd><b>{human(v.exploitability.rating)}</b>
          {v.exploitability.attack_path && <> — {v.exploitability.attack_path}</>}</dd>
        {v.exploitability.preconditions.length > 0 && (
          <><dt>Attacker needs</dt><dd>{v.exploitability.preconditions.join('; ')}</dd></>
        )}
        <dt>Severity</dt><dd><span className={`sev sev-${v.severity}`}>{v.severity}</span></dd>
        <dt>Your definition</dt><dd>{v.fp_definition.applies
          ? <><b>Applies</b>{v.fp_definition.clauses.length > 0 && <> — “{v.fp_definition.clauses.join('”, “')}”</>}</>
          : 'Doesn’t apply'}{v.fp_definition.explanation && <span className="muted"> · {v.fp_definition.explanation}</span>}</dd>
        <dt>Next step</dt><dd>{v.recommended_action}</dd>
      </dl>
      {v.mitigating_factors.length > 0 && (
        <>
          <h3>Mitigating factors</h3>
          <ul className="plain">
            {v.mitigating_factors.map((m, i) => (
              <li key={i}><b>{human(m.effect)}:</b> {m.description}
                {m.location && <span className="muted mono small"> ({m.location})</span>}</li>
            ))}
          </ul>
        </>
      )}
      {v.evidence.length > 0 && (
        <>
          <h3>Evidence</h3>
          <ul className="evidence">
            {v.evidence.map((e, i) => (
              <li key={i}>
                <button className="link where" onClick={() => onCode(e)}>
                  {e.repo}:{e.path}:{e.line_start}{e.line_end > e.line_start ? `-${e.line_end}` : ''}
                </button>
                <div>{e.observation}</div>
              </li>
            ))}
          </ul>
        </>
      )}
      {v.open_questions.length > 0 && (
        <>
          <h3>Open questions</h3>
          <ul className="plain">{v.open_questions.map((q, i) => <li key={i}>{q}</li>)}</ul>
        </>
      )}
    </>
  )
}

function describe(args: Record<string, unknown>): string {
  const a = args as Record<string, string | number | boolean>
  if (a.query) return `“${a.query}”${a.repo ? ` in ${a.repo}` : ''}${a.path_glob ? ` (${a.path_glob})` : ''}`
  if (a.symbol) return `${a.symbol}${a.repo ? ` in ${a.repo}` : ''}`
  if (a.path !== undefined) return `${a.repo ? `${a.repo}:` : ''}${a.path || '/'}${a.start_line ? `:${a.start_line}-${a.end_line || ''}` : ''}`
  return ''
}

function Trail({ entries }: { entries: TranscriptEntry[] }) {
  if (!entries.length) return <p className="muted small">No code was read.</p>
  return (
    <ol className="trail">
      {entries.map((t, i) => t.type === 'note' ? (
        <li key={i} className="muted">{t.text}</li>
      ) : (
        <li key={i} className={t.error ? 'err' : undefined}>
          <details>
            <summary><span className="mono">{t.name}</span> <span className="muted">{describe(t.args)}</span></summary>
            <pre>{t.preview}{t.chars > t.preview.length ? `\n… (${t.chars.toLocaleString()} characters in all)` : ''}</pre>
          </details>
        </li>
      ))}
    </ol>
  )
}

function ReviewCard({ finding, onSaved }: { finding: Finding; onSaved: () => void }) {
  const [note, setNote] = useState(finding.review?.note || '')
  const [error, setError] = useState('')
  const current = finding.review?.label || null

  async function save(label: 'true_positive' | 'false_positive' | null) {
    setError('')
    try {
      await api.review(finding.id, label, label ? note : '')
      if (!label) setNote('')
      onSaved()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <div className="card">
      <div className="card-head">
        <div>
          <h2>Your review</h2>
          <p className="muted small">Record what this finding really is. Reviews score the champion and challenger on the
            scoreboard.</p>
        </div>
        {current && <span className="small">Recorded: <b>{human(current)}</b> {when(finding.review?.created_at)}</span>}
      </div>
      <ErrorBox error={error} />
      <label className="field">Note (optional)
        <textarea rows={2} value={note} maxLength={5000} onChange={(e) => setNote(e.target.value)}
          placeholder="Why, for whoever reads this later" />
      </label>
      <div className="row end mt">
        {current && <button onClick={() => save(null)}>Clear review</button>}
        <button onClick={() => save('false_positive')} aria-pressed={current === 'false_positive'}>
          ✓ It’s a false positive
        </button>
        <button onClick={() => save('true_positive')} aria-pressed={current === 'true_positive'}>
          ● It’s a true positive
        </button>
      </div>
    </div>
  )
}

// ---------- remediation ----------

const REVIEW_TEXT: Record<FixReview['verdict'], string> = {
  approve: 'Approved', request_changes: 'Changes requested', reject: 'Rejected',
}

function FixCard({ finding, busy, onChanged, onError }: {
  finding: Finding; busy: boolean; onChanged: () => void; onError: (e: string) => void
}) {
  const [pick, setPick] = useState(0)
  const rems = finding.remediations || []
  const rem = rems[pick]
  const reviewedFalse = finding.review?.label === 'false_positive'
    || (!finding.review && finding.adjudications[0]?.status === 'done' && finding.adjudications[0]?.label === 'false_positive')

  async function start() {
    try {
      await api.remediateOne(finding.id)
      setPick(0)
      onChanged()
    } catch (e) {
      onError((e as Error).message)
    }
  }

  return (
    <section className="card" aria-label="Fix">
      <div className="card-head">
        <div>
          <h2>Fix</h2>
          <p className="muted small">The project’s remediator writes a change; a judge from a different model reviews it.
            Download the patch to apply it yourself, or open a draft pull request for it.</p>
        </div>
        <div className="row">
          {rems.length > 1 && (
            <select className="auto" aria-label="Fix attempt" value={pick} onChange={(e) => setPick(Number(e.target.value))}>
              {rems.map((r, i) => <option key={r.id} value={i}>{when(r.created_at)}{i === 0 ? ' (latest)' : ''}</option>)}
            </select>
          )}
          <button className={rems.length ? undefined : 'primary'} onClick={start} disabled={busy || reviewedFalse}
            title={reviewedFalse ? 'This finding was judged a false positive' : undefined}>
            {rems.length ? 'Write a new fix' : 'Write a fix'}
          </button>
        </div>
      </div>
      {!rem && <p className="muted small">{reviewedFalse ? 'False positives aren’t fixed.' : 'No fix yet.'}</p>}
      {rem && <FixView rem={rem} onChanged={onChanged} onError={onError} />}
    </section>
  )
}

function FixView({ rem, onChanged, onError }: { rem: Remediation; onChanged: () => void; onError: (e: string) => void }) {
  const [canOpenPr, setCanOpenPr] = useState(false)
  useEffect(() => { api.status().then((s) => setCanOpenPr(!!s.pull_requests), () => setCanOpenPr(false)) }, [])
  if (rem.status === 'queued' || rem.status === 'running') {
    return <p><Spinner label="Writing a fix" /> The remediator is writing a fix…</p>
  }
  if (rem.status === 'failed') return <div className="alert small">The fix couldn’t be written: {rem.error}</div>
  const d = rem.data
  const fix = d.fix
  if (!fix) return null
  return (
    <>
      <div className="row">
        <FixPill outcome={rem.outcome} decision={rem.decision} />
        <span className="small muted">Written by <b>{d.remediator?.model_label}</b>
          {d.reviewer && <> · reviewed by <b>{d.reviewer.model_label}</b></>} · remediator’s confidence {fix.confidence}%</span>
      </div>
      <p className="mt-sm wrap"><b>{fix.summary}</b></p>
      <dl className="facts">
        <dt>Root cause</dt><dd>{fix.root_cause}</dd>
        <dt>Approach</dt><dd>{fix.approach}</dd>
        {fix.tests.length > 0 && <><dt>Tests</dt><dd><ul className="plain">{fix.tests.map((t, i) => <li key={i}>{t}</li>)}</ul></dd></>}
        {fix.risks.length > 0 && <><dt>Risks</dt><dd><ul className="plain">{fix.risks.map((t, i) => <li key={i}>{t}</li>)}</ul></dd></>}
      </dl>
      {d.review && <ReviewBox review={d.review} />}
      {d.reviewer?.error && <p className="small text-critical">The review failed: {d.reviewer.error}</p>}
      {d.revision && (
        <details className="more">
          <summary>Before the revision: the reviewer asked for changes</summary>
          <ReviewBox review={d.revision.review} />
          {d.revision.error && <p className="small text-critical">The revision failed: {d.revision.error}</p>}
          <Diffs patches={d.revision.patches} files={d.revision.files} />
        </details>
      )}
      <h3>Change</h3>
      <Diffs patches={d.patches || {}} files={d.files || []} rem={rem} canOpenPr={canOpenPr}
        onChanged={onChanged} onError={onError} />
      <details className="more">
        <summary>Remediator’s investigation ({d.remediator?.tool_calls || 0} code look-ups)</summary>
        <Trail entries={d.remediator?.transcript || []} />
      </details>
      {d.reviewer && d.reviewer.transcript.length > 0 && (
        <details className="more">
          <summary>Reviewer’s investigation ({d.reviewer.tool_calls} code look-ups)</summary>
          <Trail entries={d.reviewer.transcript} />
        </details>
      )}
      <Decision rem={rem} onChanged={onChanged} onError={onError} />
    </>
  )
}

function ReviewBox({ review }: { review: FixReview }) {
  const tone = review.verdict === 'approve' ? 'good' : review.verdict === 'reject' ? 'critical' : 'warning'
  return (
    <div className={`review-box tone-${tone}`}>
      <div className="small"><b>{REVIEW_TEXT[review.verdict]}</b> · fixes the vulnerability: {review.fixes_vulnerability}
        {' '}· regression risk: {review.regression_risk} · reviewer’s confidence {review.confidence}%</div>
      <p className="small mt-sm wrap">{review.summary}</p>
      {review.issues.length > 0 && (
        <ul className="plain small">
          {review.issues.map((i, n) => (
            <li key={n}><b className={i.severity === 'blocker' ? 'text-critical' : undefined}>{i.severity}:</b>{' '}
              {i.description}{i.location && <span className="muted mono"> ({i.location})</span>}</li>
          ))}
        </ul>
      )}
    </div>
  )
}

function Diffs({ patches, files, rem, canOpenPr, onChanged, onError }: {
  patches: Record<string, string>; files: ChangedFile[]; rem?: Remediation; canOpenPr?: boolean
  onChanged?: () => void; onError?: (e: string) => void
}) {
  const rid = rem?.id
  return (
    <>
      {Object.entries(patches).map(([repo, diff]) => (
        <div key={repo} className="diff-block">
          <div className="row diff-head">
            <b>{repo}</b>
            <span className="small muted">{files.filter((f) => f.repo === repo).map((f) =>
              `${f.path}${f.status === 'added' ? ' (new)' : ''} +${f.additions} −${f.deletions}`).join(' · ')}</span>
            <span className="spacer" />
            {rem && <PullRequestButton rem={rem} repo={repo} enabled={!!canOpenPr} onChanged={onChanged}
              onError={onError} />}
            {rid && <a className="button sm" href={api.patchUrl(rid, repo)}>Download patch</a>}
          </div>
          <pre className="code diff" aria-label={`Changes to ${repo}`}>
            {diff.split('\n').map((line, i) => (
              <span key={i} className={line.startsWith('+++') || line.startsWith('---') || line.startsWith('diff ')
                ? 'd-file' : line.startsWith('@@') ? 'd-hunk' : line.startsWith('+') ? 'd-add'
                  : line.startsWith('-') ? 'd-del' : undefined}>{line}{'\n'}</span>
            ))}
          </pre>
          {rid && <p className="small muted">Apply with <code>git apply {'<file>'}.patch</code> in a branch of {repo}, then
            run its tests.</p>}
        </div>
      ))}
    </>
  )
}

function PullRequestButton({ rem, repo, enabled, onChanged, onError }: {
  rem: Remediation; repo: string; enabled: boolean; onChanged?: () => void; onError?: (e: string) => void
}) {
  const [busy, setBusy] = useState(false)
  const pr = rem.data.pull_requests?.[repo]
  if (pr) {
    return <a className="button sm" href={pr.url} target="_blank" rel="noopener noreferrer">
      {pr.draft ? 'Draft pull request' : 'Pull request'} #{pr.number} ↗</a>
  }
  const accepted = rem.decision === 'accepted'
  const title = !enabled ? 'Set GITHUB_PR_TOKEN in .env and restart to open pull requests'
    : rem.decision === 'rejected' ? 'You rejected this fix'
      : !accepted ? 'Review the changes and accept this fix to open a pull request'
        : `Push this change to a new branch of ${repo} and open a draft pull request`
  async function open() {
    const review = rem.data.review?.verdict
    const unreviewed = rem.outcome !== 'approved'
    const caution = !unreviewed ? '' : review ? `\n\nThe reviewer didn’t approve this fix (${REVIEW_TEXT[review]}).`
      : '\n\nThis fix wasn’t reviewed by a second model.'
    const sensitive = rem.sensitive_paths?.[repo] ?? []
    const warning = sensitive.length === 0 ? '' : '\n\nThis fix changes files that CI or build tools can run, or ' +
      'that control access. Pushing the branch can run them in CI with its secrets. Check each one before ' +
      `approving:\n${sensitive.map((p) => `  • ${p}`).join('\n')}`
    if (!window.confirm(`Push this change to a new branch of ${repo} on GitHub and open a draft pull request?` +
      `\n\nNothing is merged: the pull request waits for your review.${caution}${warning}`)) return
    setBusy(true)
    try {
      await api.openPullRequest(rem.id, repo, { approved_paths: sensitive, confirm_unreviewed: unreviewed })
      onChanged?.()
    } catch (e) {
      onError?.((e as Error).message)
    } finally {
      setBusy(false)
    }
  }
  return (
    <button className="sm" onClick={open} disabled={!enabled || !accepted || busy} title={title}>
      {busy ? <Spinner label="Opening pull request" /> : 'Open pull request'}
    </button>
  )
}

function Decision({ rem, onChanged, onError }: { rem: Remediation; onChanged: () => void; onError: (e: string) => void }) {
  const [note, setNote] = useState(rem.decision_note || '')
  async function save(decision: 'accepted' | 'rejected' | null) {
    try {
      await api.decide(rem.id, decision, decision ? note : '')
      if (!decision) setNote('')
      onChanged()
    } catch (e) {
      onError((e as Error).message)
    }
  }
  return (
    <div className="mt">
      <label className="field">Your decision on this fix (optional note)
        <input value={note} maxLength={5000} onChange={(e) => setNote(e.target.value)}
          placeholder="For example: merged in PR #123, or why it was rejected" />
      </label>
      <div className="row end mt-sm">
        {rem.decision && <button onClick={() => save(null)}>Clear</button>}
        <button aria-pressed={rem.decision === 'rejected'} onClick={() => save('rejected')}>✕ Reject fix</button>
        <button aria-pressed={rem.decision === 'accepted'} onClick={() => save('accepted')}>✓ Accept fix</button>
      </div>
    </div>
  )
}
