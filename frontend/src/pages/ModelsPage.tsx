import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { ErrorBox, Spinner } from '../components/bits'
import { PROVIDER_SHORT } from '../format'
import type { Model, ModelInput, Status } from '../types'

const BLANK: ModelInput = {
  label: '', provider: 'anthropic', model: 'claude-opus-5-5', effort: 'high', tool_budget: 30,
  base_url: '', region: '', project: '', resource: '', persona: 'careful',
}

const MODEL_HINT: Record<string, string> = {
  anthropic: 'For example claude-opus-5-5 or claude-sonnet-5-5',
  'anthropic-bedrock': 'The Bedrock model ID, for example anthropic.claude-opus-5-5',
  'anthropic-vertex': 'For example claude-opus-5-5',
  'anthropic-foundry': 'Your Foundry deployment name',
  openai: 'The model name as OpenAI lists it',
  'openai-compatible': 'The model name the server knows, for example qwen3:32b',
  gemini: 'The model name as Google lists it',
  mock: 'Any name',
}

const CREDENTIAL_HINT: Record<string, string> = {
  anthropic: 'Run `ant auth login`, or set ANTHROPIC_API_KEY in .env',
  'anthropic-bedrock': 'Set AWS_REGION and your AWS credentials in .env',
  'anthropic-vertex': 'Set GOOGLE_CLOUD_PROJECT in .env and sign in with `gcloud auth application-default login`',
  'anthropic-foundry': 'Set ANTHROPIC_FOUNDRY_API_KEY and ANTHROPIC_FOUNDRY_RESOURCE in .env',
  openai: 'Set OPENAI_API_KEY in .env',
  gemini: 'Set GEMINI_API_KEY in .env',
}

function toInput(m: Model): ModelInput {
  return {
    label: m.label, provider: m.provider, model: m.model, effort: m.options.effort ?? '',
    tool_budget: m.options.tool_budget ?? 30, base_url: m.options.base_url ?? '', region: m.options.region ?? '',
    project: m.options.project ?? '', resource: m.options.resource ?? '', persona: m.options.persona ?? 'careful',
  }
}

export default function ModelsPage({ status }: { status: Status | null }) {
  const [models, setModels] = useState<Model[] | null>(null)
  const [editing, setEditing] = useState<{ id: string | null; input: ModelInput } | null>(null)
  const [error, setError] = useState('')
  const [tests, setTests] = useState<Record<string, { busy?: boolean; ok?: boolean; text?: string }>>({})

  const load = useCallback(() => { api.models().then(setModels, (e) => setError(e.message)) }, [])
  useEffect(load, [load])

  async function test(m: Model) {
    setTests((t) => ({ ...t, [m.id]: { busy: true } }))
    try {
      const r = await api.testModel(m.id)
      setTests((t) => ({
        ...t, [m.id]: r.ok
          ? { ok: true, text: `Working (${r.seconds}s)${r.notes?.length ? ` · ${r.notes.join('; ')}` : ''}` }
          : { ok: false, text: r.error },
      }))
    } catch (e) {
      setTests((t) => ({ ...t, [m.id]: { ok: false, text: (e as Error).message } }))
    }
  }

  async function remove(m: Model) {
    if (!window.confirm(`Delete the model “${m.label}”?`)) return
    try {
      await api.deleteModel(m.id)
      load()
    } catch (e) {
      setError((e as Error).message)
    }
  }

  return (
    <>
      <div className="page-head">
        <div>
          <h1>Models</h1>
          <p className="muted">The LLMs that can act as a champion or a challenger. Pick models from different
            vendors for a project, so the second opinion is independent.</p>
        </div>
        <button className="primary" onClick={() => setEditing({ id: null, input: { ...BLANK } })}>Add model</button>
      </div>
      <ErrorBox error={error} />
      {editing && (
        <ModelForm status={status} initial={editing.input} id={editing.id}
          onCancel={() => setEditing(null)} onSaved={() => { setEditing(null); load() }} />
      )}
      <div className="card">
        {!models && <Spinner label="Loading models" />}
        {models && models.length === 0 && <p className="muted">No models yet. Add at least two.</p>}
        {models && models.length > 0 && (
          <div className="table-scroll">
            <table className="table">
              <thead>
                <tr><th>Name</th><th>Provider</th><th>Model</th><th>Effort</th><th className="num">Tool budget</th>
                  <th>Credentials</th><th /></tr>
              </thead>
              <tbody>
                {models.map((m) => {
                  const ready = status?.credentials[m.provider]
                  const t = tests[m.id]
                  return (
                    <tr key={m.id}>
                      <td><b>{m.label}</b>{t && !t.busy && (
                        <div className={`small ${t.ok ? 'text-good' : 'text-critical'}`} role="status">{t.text}</div>
                      )}</td>
                      <td>{PROVIDER_SHORT[m.provider] || m.provider}</td>
                      <td className="mono wrap">{m.model}{m.options.base_url &&
                        <div className="muted small">{m.options.base_url}</div>}</td>
                      <td>{m.options.effort || <span className="muted">off</span>}</td>
                      <td className="num">{m.options.tool_budget ?? 30}</td>
                      <td>{ready === undefined ? '' : ready
                        ? <span className="small text-good">✓ Set up</span>
                        : <span className="small text-critical" title={CREDENTIAL_HINT[m.provider]}>✕ Missing</span>}</td>
                      <td>
                        <div className="row end">
                          <button className="sm" onClick={() => test(m)} disabled={t?.busy}
                            title="Sends one small request (billed like any request)">
                            {t?.busy ? <Spinner label="Testing" /> : 'Test'}
                          </button>
                          <button className="sm" onClick={() => setEditing({ id: m.id, input: toInput(m) })}>Edit</button>
                          <button className="sm danger" onClick={() => remove(m)}>Delete</button>
                        </div>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
          </div>
        )}
      </div>
      <div className="card">
        <div className="card-head"><h2>Where your code goes</h2></div>
        <p className="muted small">Judges read your source code and send the parts they need to the model’s provider.
          A model on an OpenAI-compatible server on your own network (Ollama, vLLM, LM Studio) keeps the code there.
          Credentials live in the <code>.env</code> file next to the app and are never shown here.</p>
        {status && (
          <ul className="plain small">
            {Object.entries(status.providers).map(([k, v]) => (
              <li key={k}>{v}: {status.credentials[k]
                ? <span className="text-good">set up</span>
                : <span className="muted">not set up{CREDENTIAL_HINT[k] ? ` — ${CREDENTIAL_HINT[k]}` : ''}</span>}</li>
            ))}
          </ul>
        )}
      </div>
    </>
  )
}

function ModelForm({ status, initial, id, onCancel, onSaved }: {
  status: Status | null; initial: ModelInput; id: string | null; onCancel: () => void; onSaved: () => void
}) {
  const [m, setM] = useState<ModelInput>(initial)
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = <K extends keyof ModelInput>(k: K, v: ModelInput[K]) => setM((x) => ({ ...x, [k]: v }))

  function changeProvider(p: string) {
    setM((x) => ({
      ...x, provider: p,
      model: p.startsWith('anthropic') && !x.model ? 'claude-opus-5-5' : x.model,
      effort: p === 'openai-compatible' ? '' : x.effort || 'high',
    }))
  }

  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const body = { ...m, label: m.label.trim() || `${PROVIDER_SHORT[m.provider]} ${m.model}` }
      if (id) await api.updateModel(id, body)
      else await api.createModel(body)
      onSaved()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const p = m.provider
  return (
    <form className="card" onSubmit={save}>
      <div className="card-head"><h2>{id ? 'Edit model' : 'Add a model'}</h2></div>
      <ErrorBox error={error} />
      {status && status.credentials[p] === false && CREDENTIAL_HINT[p] && (
        <div className="notice small">This provider isn’t set up yet. {CREDENTIAL_HINT[p]}, then restart the app.</div>
      )}
      <div className="form-grid">
        <label className="field">Provider
          <select value={p} onChange={(e) => changeProvider(e.target.value)}>
            {Object.entries(status?.providers || { [p]: p }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        <label className="field">Model
          <input value={m.model} onChange={(e) => set('model', e.target.value)} required maxLength={200} />
          <span className="hint">{MODEL_HINT[p]}</span>
        </label>
        <label className="field">Display name
          <input value={m.label} onChange={(e) => set('label', e.target.value)} maxLength={100}
            placeholder={`${PROVIDER_SHORT[p] || p} ${m.model}`} />
        </label>
        <label className="field">Reasoning effort
          <select value={m.effort} onChange={(e) => set('effort', e.target.value)}>
            <option value="">Off (model doesn’t support it)</option>
            {['minimal', 'low', 'medium', 'high', 'xhigh', 'max'].map((x) => <option key={x}>{x}</option>)}
          </select>
          <span className="hint">Higher is more thorough and costs more. “high” suits security review.</span>
        </label>
        <label className="field">Tool budget
          <input type="number" min={5} max={100} value={m.tool_budget}
            onChange={(e) => set('tool_budget', Number(e.target.value))} />
          <span className="hint">The most code look-ups a judge makes per finding.</span>
        </label>
        {p === 'openai-compatible' && (
          <label className="field">Server base URL
            <input value={m.base_url} onChange={(e) => set('base_url', e.target.value)} required
              placeholder="http://localhost:11434/v1" />
          </label>
        )}
        {(p === 'anthropic-bedrock' || p === 'anthropic-vertex') && (
          <label className="field">Region
            <input value={m.region} onChange={(e) => set('region', e.target.value)}
              placeholder={p === 'anthropic-bedrock' ? 'us-east-1 (or AWS_REGION)' : 'global (or CLOUD_ML_REGION)'} />
          </label>
        )}
        {p === 'anthropic-vertex' && (
          <label className="field">Google Cloud project
            <input value={m.project} onChange={(e) => set('project', e.target.value)}
              placeholder="Uses GOOGLE_CLOUD_PROJECT if empty" />
          </label>
        )}
        {p === 'anthropic-foundry' && (
          <label className="field">Foundry resource
            <input value={m.resource} onChange={(e) => set('resource', e.target.value)}
              placeholder="Uses ANTHROPIC_FOUNDRY_RESOURCE if empty" />
          </label>
        )}
        {p === 'mock' && (
          <label className="field">Persona
            <select value={m.persona} onChange={(e) => set('persona', e.target.value)}>
              <option value="careful">Careful</option>
              <option value="skeptical">Skeptical (dismisses admin-only code)</option>
            </select>
          </label>
        )}
      </div>
      <div className="row end mt">
        <button type="button" onClick={onCancel}>Cancel</button>
        <button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save model'}</button>
      </div>
    </form>
  )
}
