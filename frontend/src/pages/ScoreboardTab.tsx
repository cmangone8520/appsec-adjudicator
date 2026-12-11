import { useEffect, useState } from 'react'
import { api } from '../api'
import { ErrorBox, Spinner } from '../components/bits'
import type { ModelScore, Project, Scoreboard } from '../types'

const pct = (v: number | null) => (v === null ? '—' : `${v}%`)

export default function ScoreboardTab({ project, onPromoted }: { project: Project; onPromoted: (p: Project) => void }) {
  const [board, setBoard] = useState<Scoreboard | null>(null)
  const [error, setError] = useState('')

  useEffect(() => {
    api.scoreboard(project.id).then(setBoard, (e) => setError(e.message))
  }, [project.id, project.champion_id])

  async function promote() {
    if (!window.confirm('Make the challenger the champion, and the champion the challenger?')) return
    try {
      onPromoted(await api.promote(project.id))
    } catch (e) {
      setError((e as Error).message)
    }
  }

  if (error) return <ErrorBox error={error} />
  if (!board) return <Spinner label="Loading scoreboard" />

  const role = (id: string) => id === project.champion_id ? 'Champion' : id === project.challenger_id ? 'Challenger' : 'Former judge'
  const champ = board.models.find((m) => m.model_id === project.champion_id)
  const chall = board.models.find((m) => m.model_id === project.challenger_id)
  const challengerAhead = champ && chall && chall.reviewed >= 10 && (chall.accuracy ?? 0) > (champ.accuracy ?? 0)
    && chall.dismissed_true_positives <= champ.dismissed_true_positives
  const c = board.consensus

  return (
    <>
      <div className="card">
        <div className="card-head">
          <div>
            <h2>How each model scores against your reviews</h2>
            <p className="muted small">Every finding you mark as a true or false positive on its page is scored here.
              Accuracy counts only the findings a model decided; coverage is how often it decided at all. A dismissed
              true positive is the costliest mistake: a real vulnerability called a false positive.</p>
          </div>
          <button onClick={promote} disabled={!project.champion_id || !project.challenger_id}>
            Promote challenger
          </button>
        </div>
        {challengerAhead && (
          <div className="ok-note small">The challenger is more accurate over {chall!.reviewed} reviewed findings and
            dismisses no more true positives. Consider promoting it.</div>
        )}
        {board.models.length === 0 ? (
          <p className="muted">No reviewed findings yet. Open a finding that has a verdict and record what it really is.</p>
        ) : (
          <div className="table-scroll">
            <table className="table">
              <caption className="sr-only">Accuracy of each model against human reviews</caption>
              <thead>
                <tr><th>Model</th><th>Role now</th><th>Accuracy</th><th className="num">Coverage</th>
                  <th className="num">Reviewed</th><th className="num">Correct</th>
                  <th className="num">Dismissed true positives</th><th className="num">False alarms</th>
                  <th className="num">Uncertain</th></tr>
              </thead>
              <tbody>
                {board.models.map((m) => <Row key={m.model_id} m={m} role={role(m.model_id)} />)}
              </tbody>
            </table>
          </div>
        )}
      </div>
      {c.reviewed > 0 && (
        <div className="card">
          <div className="card-head"><h2>The combined verdict</h2></div>
          <dl className="facts">
            <dt>Reviewed</dt><dd className="num">{c.reviewed}</dd>
            <dt>Accuracy when decided</dt><dd className="num">{pct(c.accuracy)}</dd>
            <dt>Sent to a human (needs review)</dt><dd className="num">{c.needs_review}</dd>
            <dt>Dismissed true positives</dt><dd className="num">{c.dismissed_true_positives}</dd>
            <dt>False alarms</dt><dd className="num">{c.false_alarms}</dd>
          </dl>
        </div>
      )}
    </>
  )
}

function Row({ m, role }: { m: ModelScore; role: string }) {
  return (
    <tr>
      <td><b>{m.label}</b></td>
      <td className="small">{role}</td>
      <td>
        {m.accuracy === null ? <span className="muted">—</span> : (
          <span className="conf">
            <span className="meter" aria-hidden="true">
              <span className="meter-fill" style={{ width: `${m.accuracy}%`, display: 'block' }} />
            </span>
            <span className="num small">{m.accuracy}%</span>
          </span>
        )}
      </td>
      <td className="num">{pct(m.coverage)}</td>
      <td className="num">{m.reviewed}</td>
      <td className="num">{m.correct}</td>
      <td className={`num ${m.dismissed_true_positives ? 'text-critical' : ''}`}>{m.dismissed_true_positives}</td>
      <td className="num">{m.false_alarms}</td>
      <td className="num">{m.uncertain}</td>
    </tr>
  )
}
