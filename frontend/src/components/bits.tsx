import { useEffect, useRef, useState } from 'react'
import { api } from '../api'
import { LABELS, type Tone } from '../format'
import type { FixOutcome, Label, Verdict } from '../types'

export function VerdictPill({ label, large }: { label: Label | Verdict | null | undefined; large?: boolean }) {
  if (!label) return <span className="pill status-neutral">Not run</span>
  const l = LABELS[label]
  return (
    <span className={`pill status-${l.tone}${large ? ' lg' : ''}`}>
      <span aria-hidden="true">{l.icon}</span>
      {l.text}
    </span>
  )
}

const FIX: Record<FixOutcome, { text: string; tone: Tone; icon: string }> = {
  approved: { text: 'Fix approved', tone: 'good', icon: '✓' },
  changes_requested: { text: 'Fix needs work', tone: 'warning', icon: '!' },
  rejected: { text: 'Fix rejected', tone: 'critical', icon: '✕' },
  unreviewed: { text: 'Fix unreviewed', tone: 'neutral', icon: '·' },
}

/** The reviewer's verdict on the latest fix, and the person's decision when there is one. */
export function FixPill({ outcome, decision }: { outcome: FixOutcome | null | undefined; decision?: string | null }) {
  if (!outcome) return <span className="muted small">—</span>
  const f = FIX[outcome]
  return (
    <span className="row nowrap">
      <span className={`pill status-${f.tone}`}><span aria-hidden="true">{f.icon}</span>{f.text}</span>
      {decision && <span className="small muted">· you {decision}</span>}
    </span>
  )
}

export function ReviewPill({ label }: { label: 'true_positive' | 'false_positive' | null | undefined }) {
  if (!label) return <span className="muted small">—</span>
  return (
    <span className="small">
      <span aria-hidden="true">👤 </span>
      {LABELS[label].text}
    </span>
  )
}

/** Confidence in the consensus label, 0–100, as a small meter with the number beside it. */
export function Confidence({ value }: { value: number | null | undefined }) {
  if (value === null || value === undefined) return <span className="muted small">—</span>
  return (
    <span className="conf" title={`${value}% confident in this verdict`}>
      <span className="meter" aria-hidden="true">
        <span className="meter-fill" style={{ width: `${value}%`, display: 'block' }} />
      </span>
      <span className="num small">{value}%</span>
    </span>
  )
}

/** Where a judge put the finding between "certainly a false positive" (0) and "certainly real" (100). */
export function ProbabilityScale({ value, before }: { value: number; before?: number }) {
  const tone: Tone = value > 55 ? 'critical' : value < 45 ? 'good' : 'warning'
  return (
    <div>
      <div className="pscale" role="img" aria-label={`Probability it is a true positive: ${value}%${
        before !== undefined && before !== value ? ` (was ${before}% before the rebuttal)` : ''}`}>
        <span className="pscale-track" />
        <span className="pscale-mid" />
        {before !== undefined && before !== value && (
          <span className="pscale-mark hollow" style={{ left: `${before}%` }} title={`Before rebuttal: ${before}%`} />
        )}
        <span className={`pscale-mark status-${tone}`} style={{ left: `${value}%` }} title={`${value}%`} />
      </div>
      <div className="pscale-ends">
        <span>False positive</span>
        <span className="num">P(true positive) = {value}%</span>
        <span>True positive</span>
      </div>
    </div>
  )
}

export function Severity({ value }: { value: string }) {
  if (!value) return <span className="muted small">—</span>
  return <span className={`sev sev-${value}`}>{value}</span>
}

export function Spinner({ label }: { label?: string }) {
  return <span className="spinner" role="status" aria-label={label || 'Working'} />
}

export function ErrorBox({ error }: { error: string }) {
  return error ? <div className="alert" role="alert">{error}</div> : null
}

/** Shows code from a project's repositories in a dialog, with the cited lines marked. */
export function CodeDialog({ pid, repo, path, start, end, onClose }: {
  pid: string; repo: string; path: string; start: number; end: number; onClose: () => void
}) {
  const [text, setText] = useState('')
  const [error, setError] = useState('')
  const ref = useRef<HTMLDivElement>(null)
  useEffect(() => {
    const from = Math.max(1, start - 15)
    api.code(pid, repo, path, from, Math.max(end, start) + 15).then(setText, (e) => setError(e.message))
  }, [pid, repo, path, start, end])
  useEffect(() => {
    ref.current?.focus()
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose()
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [onClose])
  const lines = text.split('\n')
  return (
    <div className="dialog-backdrop" onClick={onClose}>
      <div className="dialog" role="dialog" aria-modal="true" aria-label={`${repo}:${path}`} tabIndex={-1} ref={ref}
        onClick={(e) => e.stopPropagation()}>
        <div className="card-head">
          <h2 className="mono wrap">{repo}:{path}</h2>
          <button onClick={onClose}>Close</button>
        </div>
        <ErrorBox error={error} />
        {!text && !error && <Spinner label="Loading code" />}
        {text && (
          <pre className="code">
            {lines.map((l, i) => {
              const n = Number(l.slice(0, 6).trim())
              const hit = n >= start && n <= Math.max(end, start)
              return <span key={i} className={hit ? 'hit' : undefined}>{l}{'\n'}</span>
            })}
          </pre>
        )}
        <p className="muted small">Lines {start}{end > start ? `–${end}` : ''} are highlighted. Code is shown from
          the local clone the judges read.</p>
      </div>
    </div>
  )
}
