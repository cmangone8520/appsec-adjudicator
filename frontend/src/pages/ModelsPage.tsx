import { useCallback, useEffect, useState } from 'react'
import { api } from '../api'
import { ErrorBox, Spinner } from '../components/bits'
import { PROVIDER_SHORT } from '../format'
import type { Model, ModelInput, Status } from '../types'

const BLANK: ModelInput = {
  label: '', provider: 'anthropic', model: 'claude-opus-5-5', effort: 'high', tool_budget: 30,
  base_url: '', region: '', project: '', resource: '', persona: 'careful',
  api_key: '', api_key_env: '', clear_key: false, api_style: 'chat', auth_header: '', headers: {}, query: {},
  vendor: '', strict: false,
}

// Providers that take an API key, and the endpoints whose address and auth you choose.
const KEYED = new Set(['anthropic', 'anthropic-foundry', 'openai', 'gemini', 'openai-compatible', 'anthropic-compatible'])
const CUSTOM = new Set(['openai-compatible', 'anthropic-compatible'])

const MODEL_HINT: Record<string, string> = {
  anthropic: 'For example claude-opus-5-5 or claude-sonnet-5-5',
  'anthropic-bedrock': 'The Bedrock model ID, for example anthropic.claude-opus-5-5',
  'anthropic-vertex': 'For example claude-opus-5-5',
  'anthropic-foundry': 'Your Foundry deployment name',
  openai: 'The model name as OpenAI lists it',
  'openai-compatible': 'The model name the API expects (for Azure, your deployment name)',
  'anthropic-compatible': 'The model name the API expects',
  gemini: 'The model name as Google lists it',
  mock: 'Any name',
}

const CREDENTIAL_HINT: Record<string, string> = {
  anthropic: 'Run `ant auth login`, set ANTHROPIC_API_KEY in .env, or give the model its own key',
  'anthropic-bedrock': 'Set AWS_REGION and your AWS credentials in .env',
  'anthropic-vertex': 'Set GOOGLE_CLOUD_PROJECT in .env and sign in with `gcloud auth application-default login`',
  'anthropic-foundry': 'Set ANTHROPIC_FOUNDRY_API_KEY and ANTHROPIC_FOUNDRY_RESOURCE in .env, or give the model its own key',
  openai: 'Set OPENAI_API_KEY in .env, or give the model its own key',
  gemini: 'Set GEMINI_API_KEY in .env, or give the model its own key',
  'openai-compatible': 'Give each model its own key, or none for local servers',
  'anthropic-compatible': 'Give each model its own key, or none if the endpoint needs none',
}

/** Starting points for well-known OpenAI-compatible APIs. Check the address in your vendor's documentation. */
const PRESETS: { name: string; base_url: string; auth_header?: string; vendor?: string }[] = [
  { name: 'Azure OpenAI', base_url: 'https://YOUR-RESOURCE.openai.azure.com/openai/v1', auth_header: 'api-key', vendor: 'openai' },
  { name: 'Mistral', base_url: 'https://api.mistral.ai/v1', vendor: 'mistral' },
  { name: 'DeepSeek', base_url: 'https://api.deepseek.com/v1', vendor: 'deepseek' },
  { name: 'xAI', base_url: 'https://api.x.ai/v1', vendor: 'xai' },
  { name: 'Groq', base_url: 'https://api.groq.com/openai/v1' },
  { name: 'Together AI', base_url: 'https://api.together.xyz/v1' },
  { name: 'Fireworks AI', base_url: 'https://api.fireworks.ai/inference/v1' },
  { name: 'OpenRouter', base_url: 'https://openrouter.ai/api/v1' },
  { name: 'Ollama (this machine)', base_url: 'http://localhost:11434/v1' },
  { name: 'vLLM (this machine)', base_url: 'http://localhost:8000/v1' },
  { name: 'LM Studio (this machine)', base_url: 'http://localhost:1234/v1' },
]

function toInput(m: Model): ModelInput {
  const o = m.options
  return {
    label: m.label, provider: m.provider, model: m.model, effort: o.effort ?? '',
    tool_budget: o.tool_budget ?? 30, base_url: o.base_url ?? '', region: o.region ?? '',
    project: o.project ?? '', resource: o.resource ?? '', persona: o.persona ?? 'careful',
    api_key: '', api_key_env: o.api_key_env ?? '', clear_key: false, api_style: o.api_style ?? 'chat',
    auth_header: o.auth_header ?? '', headers: o.headers ?? {}, query: o.query ?? {}, vendor: o.vendor ?? '',
    strict: o.strict ?? false,
  }
}

/** "Name: value" (headers) or "name=value" (query) lines, to and from an object. */
function toLines(obj: Record<string, string>, sep: string): string {
  return Object.entries(obj).map(([k, v]) => `${k}${sep}${v}`).join('\n')
}

function fromLines(text: string, sep: string, what: string): Record<string, string> {
  const out: Record<string, string> = {}
  for (const raw of text.split('\n')) {
    const line = raw.trim()
    if (!line) continue
    const i = line.indexOf(sep)
    if (i < 1) throw new Error(`Write each ${what} as name${sep.trim() === ':' ? ': ' : '='}value. “${line.slice(0, 40)}” isn’t.`)
    out[line.slice(0, i).trim()] = line.slice(i + 1).trim()
  }
  return out
}

function KeyCell({ m, status }: { m: Model; status: Status | null }) {
  if (!m.key?.uses_key) {
    const ready = status?.credentials[m.provider]
    if (ready === undefined) return null
    return ready
      ? <span className="small text-good">✓ Set up</span>
      : <span className="small text-critical" title={CREDENTIAL_HINT[m.provider]}>✕ Missing</span>
  }
  if (m.key.set) {
    return <span className="small text-good" title={`Read from ${m.key.env} in .env`}>
      ✓ {m.key.own ? 'Own key' : 'Shared key'}<div className="muted mono">{m.key.env}</div></span>
  }
  if (CUSTOM.has(m.provider) && !m.key.own) return <span className="small muted">No key sent</span>
  return <span className="small text-critical" title={CREDENTIAL_HINT[m.provider]}>
    ✕ Missing{m.key.env && <div className="mono">{m.key.env}</div>}</span>
}

export default function ModelsPage({ status }: { status: Status | null }) {
  const [models, setModels] = useState<Model[] | null>(null)
  const [editing, setEditing] = useState<{ model: Model | null; input: ModelInput } | null>(null)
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
    const note = m.key?.own && m.key.env?.startsWith('MODEL_') ? ' Its key is removed from .env too.' : ''
    if (!window.confirm(`Delete the model “${m.label}”?${note}`)) return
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
          <p className="muted">The LLMs that act as champion, challenger or remediator: from any vendor, or your own
            API. Pick models from different vendors for a project, so the second opinion is independent.</p>
        </div>
        <button className="primary" onClick={() => setEditing({ model: null, input: { ...BLANK } })}>Add model</button>
      </div>
      <ErrorBox error={error} />
      {editing && (
        <ModelForm status={status} initial={editing.input} model={editing.model}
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
                  <th>Key</th><th /></tr>
              </thead>
              <tbody>
                {models.map((m) => {
                  const t = tests[m.id]
                  return (
                    <tr key={m.id}>
                      <td><b>{m.label}</b>
                        {m.warnings?.map((w) => <div key={w} className="small text-critical">{w}</div>)}
                        {t && !t.busy && (
                          <div className={`small ${t.ok ? 'text-good' : 'text-critical'}`} role="status">{t.text}</div>
                        )}</td>
                      <td>{PROVIDER_SHORT[m.provider] || m.provider}</td>
                      <td className="mono wrap">{m.model}{m.options.base_url &&
                        <div className="muted small">{m.options.base_url}</div>}</td>
                      <td>{m.options.effort || <span className="muted">off</span>}</td>
                      <td className="num">{m.options.tool_budget ?? 30}</td>
                      <td><KeyCell m={m} status={status} /></td>
                      <td>
                        <div className="row end">
                          <button className="sm" onClick={() => test(m)} disabled={t?.busy}
                            title="Sends one small request (billed like any request)">
                            {t?.busy ? <Spinner label="Testing" /> : 'Test'}
                          </button>
                          <button className="sm" onClick={() => setEditing({ model: m, input: toInput(m) })}>Edit</button>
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
        <div className="card-head"><h2>Keys, and where your code goes</h2></div>
        <p className="muted small">Judges read your source code and send the parts they need to the model’s API.
          A model on your own network (an in-house API, Ollama, vLLM or LM Studio) keeps the code there.</p>
        <p className="muted small">Keys are saved in the <code>.env</code> file next to the app, readable only by
          your user account. They’re never stored in the database or shown here, and each key is sent only to its
          own model’s address.</p>
        {status && (
          <ul className="plain small">
            {Object.entries(status.providers).map(([k, v]) => (
              <li key={k}>{v}: {status.credentials[k]
                ? <span className="text-good">{CUSTOM.has(k) ? 'key per model' : 'set up'}</span>
                : <span className="muted">not set up{CREDENTIAL_HINT[k] ? ` — ${CREDENTIAL_HINT[k]}` : ''}</span>}</li>
            ))}
          </ul>
        )}
      </div>
    </>
  )
}

function ModelForm({ status, initial, model, onCancel, onSaved }: {
  status: Status | null; initial: ModelInput; model: Model | null; onCancel: () => void; onSaved: () => void
}) {
  const [m, setM] = useState<ModelInput>(initial)
  const [headersText, setHeadersText] = useState(toLines(initial.headers, ': '))
  const [queryText, setQueryText] = useState(toLines(initial.query, '='))
  const [customAuth, setCustomAuth] = useState(
    !!initial.auth_header && !['authorization', 'api-key', 'x-api-key'].includes(initial.auth_header.toLowerCase()))
  const [error, setError] = useState('')
  const [busy, setBusy] = useState(false)
  const set = <K extends keyof ModelInput>(k: K, v: ModelInput[K]) => setM((x) => ({ ...x, [k]: v }))
  const p = m.provider
  const key = model?.provider === p ? model.key : undefined
  const hasOwnKey = !!key?.own

  function changeProvider(next: string) {
    setM((x) => ({
      ...x, provider: next,
      model: next.startsWith('anthropic') && !next.endsWith('compatible') && !x.model ? 'claude-opus-5-5' : x.model,
      effort: CUSTOM.has(next) ? '' : x.effort || 'high',
    }))
  }

  function preset(name: string) {
    const pr = PRESETS.find((x) => x.name === name)
    if (!pr) return
    setM((x) => ({ ...x, base_url: pr.base_url, auth_header: pr.auth_header ?? '', vendor: pr.vendor ?? '',
      label: x.label || pr.name.replace(/ \(this machine\)$/, '') }))
    setCustomAuth(false)
  }

  async function save(e: React.FormEvent) {
    e.preventDefault()
    setBusy(true)
    setError('')
    try {
      const body: ModelInput = {
        ...m, label: m.label.trim() || `${PROVIDER_SHORT[p]} ${m.model}`,
        headers: CUSTOM.has(p) ? fromLines(headersText, ':', 'header') : {},
        query: CUSTOM.has(p) ? fromLines(queryText, '=', 'query parameter') : {},
      }
      if (model) await api.updateModel(model.id, body)
      else await api.createModel(body)
      onSaved()
    } catch (err) {
      setError((err as Error).message)
    } finally {
      setBusy(false)
    }
  }

  const authChoice = customAuth ? 'custom' : (m.auth_header.toLowerCase() || '')
  return (
    <form className="card" onSubmit={save} autoComplete="off">
      <div className="card-head"><h2>{model ? 'Edit model' : 'Add a model'}</h2></div>
      <ErrorBox error={error} />
      {status && status.credentials[p] === false && !KEYED.has(p) && CREDENTIAL_HINT[p] && (
        <div className="notice small">This provider isn’t set up yet. {CREDENTIAL_HINT[p]}, then restart the app.</div>
      )}
      <div className="form-grid">
        <label className="field">Provider
          <select value={p} onChange={(e) => changeProvider(e.target.value)}>
            {Object.entries(status?.providers || { [p]: p }).map(([k, v]) => <option key={k} value={k}>{v}</option>)}
          </select>
        </label>
        {p === 'openai-compatible' ? (
          <label className="field">Start from a known vendor
            <select value="" onChange={(e) => preset(e.target.value)}>
              <option value="">Choose to fill in the address…</option>
              {PRESETS.map((x) => <option key={x.name}>{x.name}</option>)}
            </select>
            <span className="hint">Or enter any address below, such as your own API.</span>
          </label>
        ) : <div />}
        {CUSTOM.has(p) && (
          <label className="field full">API base URL
            <input value={m.base_url} onChange={(e) => set('base_url', e.target.value)} required
              placeholder={p === 'openai-compatible' ? 'https://llm.example.com/v1' : 'https://llm-gateway.example.com'} />
            <span className="hint">{p === 'openai-compatible'
              ? 'The address before /chat/completions, usually ending in /v1.'
              : 'The address before /v1/messages.'}</span>
          </label>
        )}
        <label className="field">Model
          <input value={m.model} onChange={(e) => set('model', e.target.value)} required maxLength={200} />
          <span className="hint">{MODEL_HINT[p]}</span>
        </label>
        <label className="field">Display name
          <input value={m.label} onChange={(e) => set('label', e.target.value)} maxLength={100}
            placeholder={`${PROVIDER_SHORT[p] || p} ${m.model}`} />
        </label>

        {KEYED.has(p) && (
          <label className="field">API key
            <input type="password" value={m.api_key} onChange={(e) => set('api_key', e.target.value)}
              autoComplete="new-password" spellCheck={false} maxLength={4000} disabled={m.clear_key}
              placeholder={hasOwnKey ? (key?.set ? 'Saved. Type a new key to replace it.' : 'Not found in .env. Paste the key.')
                : 'Paste this model’s key (optional)'} />
            <span className="hint">
              {hasOwnKey ? <>Read from <code>{key?.env}</code> in .env.</>
                : CUSTOM.has(p) ? 'Saved to .env. Leave empty for endpoints that need no key.'
                  : <>Saved to .env. Leave empty to use the shared key{key?.env ? <> (<code>{key.env}</code>)</> : ''}.</>}
              {' '}It’s never shown again.
            </span>
          </label>
        )}
        {KEYED.has(p) && (
          <label className="field">Key’s name in .env <span className="hint">(optional)</span>
            <input value={m.api_key_env} onChange={(e) => set('api_key_env', e.target.value.toUpperCase())}
              placeholder="Made up for you, e.g. MODEL_…_API_KEY" maxLength={64} disabled={m.clear_key}
              spellCheck={false} />
            <span className="hint">Name a variable you already keep in .env (such as ACME_LLM_API_KEY) to use that key.</span>
          </label>
        )}
        {KEYED.has(p) && hasOwnKey && (
          <label className="row full small">
            <input type="checkbox" checked={m.clear_key} onChange={(e) => set('clear_key', e.target.checked)} />
            Stop using this model’s own key{key?.env?.startsWith('MODEL_') ? ' and remove it from .env' : ''}
          </label>
        )}

        {CUSTOM.has(p) && (
          <label className="field">How the key is sent
            <select value={authChoice} onChange={(e) => {
              const v = e.target.value
              setCustomAuth(v === 'custom')
              set('auth_header', v === 'custom' ? '' : v === 'authorization' ? 'Authorization' : v)
            }}>
              <option value="">{p === 'openai-compatible' ? 'Authorization: Bearer (standard)' : 'x-api-key (standard)'}</option>
              {p === 'anthropic-compatible' && <option value="authorization">Authorization: Bearer</option>}
              {p === 'openai-compatible' && <option value="api-key">api-key (Azure)</option>}
              {p === 'openai-compatible' && <option value="x-api-key">x-api-key</option>}
              <option value="custom">Another header…</option>
            </select>
          </label>
        )}
        {CUSTOM.has(p) && customAuth && (
          <label className="field">Header name
            <input value={m.auth_header} onChange={(e) => set('auth_header', e.target.value)} required
              placeholder="X-Acme-Key" maxLength={64} spellCheck={false} />
          </label>
        )}
        {p === 'openai-compatible' && (
          <label className="field">API style
            <select value={m.api_style} onChange={(e) => set('api_style', e.target.value as ModelInput['api_style'])}>
              <option value="chat">Chat Completions (most servers)</option>
              <option value="responses">Responses</option>
            </select>
          </label>
        )}
        {CUSTOM.has(p) && (
          <label className="field">Who made the model <span className="hint">(optional)</span>
            <input value={m.vendor} onChange={(e) => set('vendor', e.target.value)} maxLength={40}
              placeholder="Guessed from the model name, e.g. mistral" />
            <span className="hint">Used to warn when champion and challenger come from the same maker.</span>
          </label>
        )}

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

      {CUSTOM.has(p) && (
        <details className="more" open={!!(headersText || queryText || m.strict)}>
          <summary>Extra headers and query parameters</summary>
          <div className="form-grid">
            <label className="field">Extra headers
              <textarea rows={3} value={headersText} onChange={(e) => setHeadersText(e.target.value)}
                placeholder={'X-Team: appsec\nX-Request-Source: adjudicator'} spellCheck={false} />
              <span className="hint">One per line, as Name: value. Not for keys: they’re stored with the model.</span>
            </label>
            <label className="field">Query parameters
              <textarea rows={3} value={queryText} onChange={(e) => setQueryText(e.target.value)}
                placeholder="api-version=2025-04-01-preview" spellCheck={false} />
              <span className="hint">One per line, as name=value. Added to every request.</span>
            </label>
            {p === 'openai-compatible' && (
              <label className="row full small">
                <input type="checkbox" checked={m.strict} onChange={(e) => set('strict', e.target.checked)} />
                The API supports strict tool schemas (leave off if unsure: answers are checked either way)
              </label>
            )}
          </div>
        </details>
      )}
      <div className="row end mt">
        <button type="button" onClick={onCancel}>Cancel</button>
        <button className="primary" disabled={busy}>{busy ? 'Saving…' : 'Save model'}</button>
      </div>
    </form>
  )
}
