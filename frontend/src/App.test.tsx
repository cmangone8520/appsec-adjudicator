import { render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'
import App, { parseRoute } from './App'
import type { Finding, FindingRow, JudgeVerdict, ModelScore, Project, Repo, Scoreboard } from './types'

const verdict = (v: JudgeVerdict['verdict'], p: number): JudgeVerdict => ({
  verdict: v, tp_probability: p, summary: `${v} summary`,
  validity: { assessment: v === 'true_positive' ? 'confirmed' : 'not_present', explanation: 'read the code' },
  exploitability: { rating: 'high', attack_path: 'GET /admin/banner', preconditions: ['admin session'] },
  mitigating_factors: v === 'false_positive' ? [{ description: 'Only admins reach it', location: 'gateway:conf/routes.yaml', effect: 'reduces' }] : [],
  evidence: [{ repo: 'shop-api', path: 'app/admin.py', line_start: 9, line_end: 9, observation: 'concatenated into HTML' }],
  fp_definition: { applies: false, clauses: [], explanation: '' }, severity: 'medium',
  recommended_action: 'Escape the banner', open_questions: [],
})

const project: Project = {
  id: 'aaaaaaaaaaaa', name: 'Shop', fp_definition: 'Tests are false positives', champion_id: 'm1', challenger_id: 'm2',
  remediator_id: 'm3', remediation_guidance: '', remediator: null, created_at: '', warnings: [], repos: [],
  champion: { id: 'm1', label: 'Opus', provider: 'anthropic', model: 'claude-opus-5-5', options: {}, family: 'anthropic',
    key: { uses_key: true, env: 'ANTHROPIC_API_KEY', own: false, set: true }, warnings: [] },
  challenger: { id: 'm2', label: 'GPT', provider: 'openai', model: 'gpt-x', options: {}, family: 'openai',
    key: { uses_key: true, env: 'OPENAI_API_KEY', own: false, set: false }, warnings: [] },
}

const row = (id: string, title: string, label: FindingRow['label'], confidence: number | null): FindingRow => ({
  id, external_id: '', title, severity: 'high', cwe: 'CWE-89', repo: 'shop-api', path: 'app/x.py', line: 3, source: 'json',
  created_at: '', adjudication_id: label ? `a${id}` : null, status: label ? 'done' : null, label, confidence,
  tp_probability: null, agreement: label ? 'agree' : null, error: null, review_label: null,
  remediation_id: null, remediation_status: null, remediation_outcome: null, remediation_decision: null,
})

const finding: Finding = {
  id: 'ffffffffffff', project_id: project.id, external_id: 'M-3', title: 'Stored XSS in banner', severity: 'medium',
  cwe: 'CWE-79', repo: 'shop-api', path: 'app/admin.py', line: 9, description: 'banner is rendered unescaped',
  source: 'json', created_at: '', review: null,
  remediations: [{
    id: 'r1', finding_id: 'ffffffffffff', status: 'done', outcome: 'approved', error: '', decision: null,
    decision_note: '', created_at: '', finished_at: '',
    data: {
      fix: { summary: 'Escape the banner', root_cause: 'Raw HTML concatenation', approach: 'Use escape_html',
        edits: [], tests: ['Add a test'], risks: [], confidence: 85 },
      patches: { 'shop-api': 'diff --git a/app/admin.py b/app/admin.py\n--- a/app/admin.py\n+++ b/app/admin.py\n@@ -9 +9 @@\n-    return "<p>" + banner\n+    return "<p>" + escape_html(banner)\n' },
      files: [{ repo: 'shop-api', path: 'app/admin.py', status: 'modified', additions: 1, deletions: 1 }],
      remediator: { model_id: 'm3', model_label: 'Fixer', provider: 'anthropic', model: 'claude-opus-5-5', error: '',
        transcript: [], usage: {}, tool_calls: 3, seconds: 9, notes: [] },
      reviewer: { model_id: 'm2', model_label: 'GPT', provider: 'openai', model: 'gpt-x', error: '',
        transcript: [], usage: {}, tool_calls: 2, seconds: 5, notes: [] },
      review: { verdict: 'approve', fixes_vulnerability: 'yes', summary: 'Closes the XSS.', issues: [],
        regression_risk: 'low', confidence: 80 },
      revision: null,
    },
  }],
  adjudications: [{
    id: 'a1', status: 'done', label: 'needs_review', confidence: null, tp_probability: 50, agreement: 'disagree',
    error: '', created_at: '', finished_at: '',
    data: {
      rebuttal_round: true,
      consensus: { label: 'needs_review', confidence: null, tp_probability: 50, agreement: 'disagree' },
      champion: { role: 'champion', model_id: 'm1', model_label: 'Opus', provider: 'anthropic', model: 'claude-opus-5-5',
        verdict: verdict('true_positive', 60), error: '', transcript: [{ type: 'tool', name: 'read_file',
          args: { repo: 'shop-api', path: 'app/admin.py' }, error: false, chars: 20, preview: 'def banner():' }],
        usage: { input_tokens: 1000, output_tokens: 200, cache_read_tokens: 800 }, tool_calls: 1, seconds: 3, notes: [],
        rebuttal: { initial: verdict('true_positive', 85), verdict: verdict('true_positive', 60) } },
      challenger: { role: 'challenger', model_id: 'm2', model_label: 'GPT', provider: 'openai', model: 'gpt-x',
        verdict: verdict('false_positive', 40), error: '', transcript: [], usage: {}, tool_calls: 0, seconds: 2, notes: [] },
    },
  }],
}

function mockApi(routes: Record<string, unknown>) {
  const calls: { url: string; init?: RequestInit }[] = []
  vi.stubGlobal('fetch', vi.fn(async (url: string, init?: RequestInit) => {
    calls.push({ url, init })
    const path = url.split('?')[0]
    const body = routes[`${init?.method || 'GET'} ${path}`] ?? routes[path]
    if (body instanceof Response) return body.clone()
    if (body === undefined) return new Response(JSON.stringify({ error: 'Not found' }), { status: 404 })
    return new Response(JSON.stringify(body), { status: 200 })
  }))
  return calls
}

const status = { providers: { anthropic: 'Claude API (Anthropic)', openai: 'OpenAI' },
  credentials: { anthropic: true, openai: false }, github_token: false, running: [] }

afterEach(() => { vi.unstubAllGlobals(); window.location.hash = '' })

describe('project controls and trustworthy scoring', () => {
  it('Given Setup, when rules and a repository are saved, then it refreshes the repository and reports a failed update', async () => {
    window.location.hash = `#/p/${project.id}/setup`
    const url = `/api/projects/${project.id}`
    const gateway: Repo = { id: 'gateway', name: 'gateway', url: 'https://github.com/example/gateway',
      ref: 'main', role: 'Routes requests', status: 'ready', detail: '1 files', commit_sha: 'abcdef1234', synced_at: null }
    const updated = { ...project, champion_id: 'm2', challenger_id: 'm1', champion: project.challenger,
      challenger: project.champion, fp_definition: 'Ignore synthetic samples' }
    const routes = {
      '/api/status': status, '/api/projects': { projects: [project] }, [url]: project,
      '/api/models': { models: [project.champion, project.challenger] },
      [`PUT ${url}`]: updated, [`POST ${url}/repos`]: gateway,
      [`POST /api/repos/${gateway.id}/sync`]: new Response(JSON.stringify({ error: 'Sync unavailable' }), { status: 502 }),
    }
    const calls = mockApi(routes)
    const user = userEvent.setup()
    render(<App />)
    const champion = await screen.findByRole('combobox', { name: /^Champion/ })
    await within(champion).findByRole('option', { name: /GPT/ })
    await user.selectOptions(champion, 'm2')
    await user.selectOptions(screen.getByRole('combobox', { name: /^Challenger/ }), 'm1')
    const definition = screen.getByRole('textbox', { name: /What counts as a false positive/ })
    await user.clear(definition)
    await user.type(definition, updated.fp_definition)
    await user.click(screen.getByRole('button', { name: 'Save' }))
    expect(await screen.findByText(/Saved\. New adjudications/)).toBeInTheDocument()
    const save = calls.find((c) => c.url === url && c.init?.method === 'PUT')!
    expect(JSON.parse(String(save.init?.body))).toMatchObject({
      champion_id: 'm2', challenger_id: 'm1', fp_definition: updated.fp_definition,
    })

    routes[url] = { ...updated, repos: [gateway] }
    await user.type(screen.getByRole('textbox', { name: 'GitHub URL' }), gateway.url)
    await user.type(screen.getByRole('textbox', { name: /Branch, tag/ }), gateway.ref)
    await user.type(screen.getByRole('textbox', { name: 'Role (optional)' }), gateway.role)
    await user.click(screen.getByRole('button', { name: 'Add repository' }))
    const repository = await screen.findByRole('row', { name: /gateway.*Ready/ })
    const add = calls.find((c) => c.url === `${url}/repos` && c.init?.method === 'POST')!
    expect(JSON.parse(String(add.init?.body))).toEqual({ url: gateway.url, ref: gateway.ref, role: gateway.role })
    await user.click(within(repository).getByRole('button', { name: 'Update' }))
    expect(await screen.findByText('Sync unavailable')).toBeInTheDocument()
    expect(repository).toBeInTheDocument()
  })

  it('Given a stronger challenger, when ten reviews qualify it, then suggests promotion and shows swapped roles', async () => {
    window.location.hash = `#/p/${project.id}/scoreboard`
    const url = `/api/projects/${project.id}`
    const score: ModelScore = { model_id: 'm1', label: 'Opus', reviewed: 10, correct: 5, uncertain: 0,
      dismissed_true_positives: 1, false_alarms: 4, as_champion: 10, as_challenger: 0, accuracy: 50, coverage: 100 }
    const challenger: ModelScore = { ...score, model_id: 'm2', label: 'GPT', reviewed: 9, correct: 8,
      false_alarms: 0, as_champion: 0, as_challenger: 9, accuracy: 89 }
    const board: Scoreboard = { models: [score, challenger], champion_id: 'm1', challenger_id: 'm2',
      consensus: { reviewed: 10, correct: 5, needs_review: 0, dismissed_true_positives: 1,
        false_alarms: 4, accuracy: 50, coverage: 100 } }
    const swapped = { ...project, champion_id: 'm2', challenger_id: 'm1', champion: project.challenger,
      challenger: project.champion }
    const calls = mockApi({
      '/api/status': status, '/api/projects': { projects: [project] }, [url]: project,
      [`${url}/scoreboard`]: board, [`POST ${url}/promote`]: swapped,
    })
    const confirm = vi.spyOn(window, 'confirm').mockReturnValue(true)
    try {
      const initial = render(<App />)
      await screen.findByRole('row', { name: /GPT Challenger/ })
      expect(screen.queryByText(/Consider promoting it/)).not.toBeInTheDocument()
      initial.unmount()

      board.models[1] = { ...challenger, reviewed: 10, correct: 9, as_challenger: 10, accuracy: 90 }
      render(<App />)
      expect(await screen.findByText(/more accurate over 10 reviewed findings/)).toBeInTheDocument()
      await userEvent.click(screen.getByRole('button', { name: 'Promote challenger' }))
      expect(await screen.findByRole('row', { name: /GPT Champion/ })).toBeInTheDocument()
      expect(screen.getByRole('row', { name: /Opus Challenger/ })).toBeInTheDocument()
      expect(calls.some((c) => c.url === `${url}/promote` && c.init?.method === 'POST')).toBe(true)
    } finally {
      confirm.mockRestore()
    }
  })
})

describe('routing', () => {
  it('parses hashes', () => {
    expect(parseRoute('#/p/abc/setup')).toEqual({ page: 'project', pid: 'abc', tab: 'setup' })
    expect(parseRoute('#/p/abc')).toEqual({ page: 'project', pid: 'abc', tab: 'findings' })
    expect(parseRoute('#/f/xyz')).toEqual({ page: 'finding', fid: 'xyz' })
    expect(parseRoute('#/models')).toEqual({ page: 'models' })
    expect(parseRoute('')).toEqual({ page: 'home' })
  })
})

describe('findings', () => {
  it('shows verdicts with labels and confidence, and starts adjudication of new findings', async () => {
    window.location.hash = `#/p/${project.id}`
    const calls = mockApi({
      '/api/status': status, '/api/projects': { projects: [project] }, [`/api/projects/${project.id}`]: project,
      [`/api/projects/${project.id}/findings`]: { findings: [
        row('1', 'SQL injection', 'true_positive', 85), row('2', 'Safe search', 'false_positive', 90), row('3', 'New one', null, null)] },
      [`POST /api/projects/${project.id}/adjudicate`]: { started: 1 },
    })
    render(<App />)
    const table = await screen.findByRole('table')
    expect(within(table).getByText('True positive')).toBeInTheDocument()
    expect(within(table).getByText('85%')).toBeInTheDocument()
    expect(within(table).getByText('Not run')).toBeInTheDocument()
    expect(screen.getByRole('img', { name: /True positive: 1, False positive: 1, Needs review: 0, Not run yet: 1/ }))
      .toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Adjudicate new (1)' }))
    expect(await screen.findByText('Started 1 adjudication.')).toBeInTheDocument()
    const post = calls.find((c) => c.init?.method === 'POST')!
    expect(JSON.parse(post.init!.body as string)).toEqual({ scope: 'pending', finding_ids: [] })
    expect((post.init!.headers as Record<string, string>)['Content-Type']).toBe('application/json')
  })
})

describe('finding detail', () => {
  it('shows both judges side by side, the rebuttal and the review controls', async () => {
    window.location.hash = `#/f/${finding.id}`
    const calls = mockApi({
      '/api/status': status, '/api/projects': { projects: [project] }, [`/api/findings/${finding.id}`]: finding,
      [`PUT /api/findings/${finding.id}/review`]: { review: { label: 'true_positive', note: '', created_at: '' } },
    })
    render(<App />)
    const champion = await screen.findByRole('region', { name: 'champion: Opus' })
    const challenger = screen.getByRole('region', { name: 'challenger: GPT' })
    expect(within(champion).getByText('kept its verdict after the rebuttal')).toBeInTheDocument()
    expect(within(champion).getByRole('img', { name: /60% \(was 85% before the rebuttal\)/ })).toBeInTheDocument()
    expect(within(challenger).getByText('False positive', { selector: '.pill' })).toBeInTheDocument()
    expect(within(challenger).getByText(/Only admins reach it/)).toBeInTheDocument()
    expect(screen.getByText(/Judges disagree, after a rebuttal round/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: /It’s a true positive/ }))
    await waitFor(() => expect(calls.some((c) => c.init?.method === 'PUT')).toBe(true))
    const put = calls.find((c) => c.init?.method === 'PUT')!
    expect(JSON.parse(put.init!.body as string)).toEqual({ label: 'true_positive', note: '' })
  })
})

describe('fixes', () => {
  it('shows the reviewed fix with its diff, patch download and decision buttons', async () => {
    window.location.hash = `#/f/${finding.id}`
    const calls = mockApi({
      '/api/status': status, '/api/projects': { projects: [project] }, [`/api/findings/${finding.id}`]: finding,
      'PUT /api/remediations/r1/decision': { ...finding.remediations[0], decision: 'accepted' },
    })
    render(<App />)
    const card = await screen.findByRole('region', { name: 'Fix' })
    expect(within(card).getByText('Fix approved')).toBeInTheDocument()
    expect(within(card).getByText('Escape the banner')).toBeInTheDocument()
    expect(within(card).getByText(/escape_html\(banner\)/).className).toBe('d-add')
    expect(within(card).getByRole('link', { name: 'Download patch' }))
      .toHaveAttribute('href', '/api/remediations/r1/patch?repo=shop-api')
    expect(within(card).getByRole('button', { name: 'Write a new fix' })).toBeEnabled()
    await userEvent.click(within(card).getByRole('button', { name: /Accept fix/ }))
    await waitFor(() => expect(calls.some((c) => c.url === '/api/remediations/r1/decision')).toBe(true))
  })
})

describe('pull requests', () => {
  it('is off until GITHUB_PR_TOKEN is set', async () => {
    window.location.hash = `#/f/${finding.id}`
    mockApi({ '/api/status': { ...status, pull_requests: false }, '/api/projects': { projects: [project] },
      [`/api/findings/${finding.id}`]: finding })
    render(<App />)
    const card = await screen.findByRole('region', { name: 'Fix' })
    const button = within(card).getByRole('button', { name: 'Open pull request' })
    expect(button).toBeDisabled()
    expect(button).toHaveAttribute('title', expect.stringContaining('GITHUB_PR_TOKEN'))
  })

  it('is off until the fix is accepted', async () => {
    window.location.hash = `#/f/${finding.id}`
    mockApi({ '/api/status': { ...status, pull_requests: true }, '/api/projects': { projects: [project] },
      [`/api/findings/${finding.id}`]: finding })
    render(<App />)
    const card = await screen.findByRole('region', { name: 'Fix' })
    const button = within(card).getByRole('button', { name: 'Open pull request' })
    await waitFor(() => expect(button).toHaveAttribute('title', expect.stringContaining('accept this fix')))
    expect(button).toBeDisabled()
  })

  it('names the CI and build files it changes and sends their approval', async () => {
    window.location.hash = `#/f/${finding.id}`
    const accepted = { ...finding.remediations[0], decision: 'accepted' as const,
      sensitive_paths: { 'shop-api': ['.github/workflows/ci.yml'] } }
    const calls = mockApi({ '/api/status': { ...status, pull_requests: true }, '/api/projects': { projects: [project] },
      [`/api/findings/${finding.id}`]: { ...finding, remediations: [accepted] },
      'POST /api/remediations/r1/pull-request': accepted })
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    render(<App />)
    const card = await screen.findByRole('region', { name: 'Fix' })
    const button = await within(card).findByRole('button', { name: 'Open pull request' })
    await waitFor(() => expect(button).toBeEnabled())
    await userEvent.click(button)
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('.github/workflows/ci.yml'))
    const post = calls.find((c) => c.url === '/api/remediations/r1/pull-request')
    expect(JSON.parse(String(post?.init?.body)))
      .toEqual({ repo: 'shop-api', approved_paths: ['.github/workflows/ci.yml'], confirm_unreviewed: false })
  })

  it('opens one after confirmation, then links to it', async () => {
    window.location.hash = `#/f/${finding.id}`
    const pr = { url: 'https://github.com/example/shop-api/pull/7', number: 7, branch: 'b', base: 'main', draft: true }
    const accepted = { ...finding.remediations[0], decision: 'accepted' as const }
    const rem = { ...accepted, data: { ...accepted.data, pull_requests: { 'shop-api': pr } } }
    const routes: Record<string, unknown> = {
      '/api/status': { ...status, pull_requests: true }, '/api/projects': { projects: [project] },
      [`/api/findings/${finding.id}`]: { ...finding, remediations: [accepted] },
      'POST /api/remediations/r1/pull-request': rem,
    }
    const calls = mockApi(routes)
    const confirm = vi.fn(() => true)
    vi.stubGlobal('confirm', confirm)
    render(<App />)
    const card = await screen.findByRole('region', { name: 'Fix' })
    const button = await within(card).findByRole('button', { name: 'Open pull request' })
    await waitFor(() => expect(button).toBeEnabled())
    routes[`/api/findings/${finding.id}`] = { ...finding, remediations: [rem] }
    await userEvent.click(button)
    expect(confirm).toHaveBeenCalledWith(expect.stringContaining('open a draft pull request'))
    const post = calls.find((c) => c.url === '/api/remediations/r1/pull-request')
    expect(JSON.parse(String(post?.init?.body))).toEqual({ repo: 'shop-api', approved_paths: [], confirm_unreviewed: false })
    expect(await within(card).findByRole('link', { name: /Draft pull request #7/ })).toHaveAttribute('href', pr.url)
  })
})

describe('bulk import', () => {
  it('sends an Excel file base64-encoded and reports skipped rows', async () => {
    window.location.hash = `#/p/${project.id}`
    const calls = mockApi({
      '/api/status': status, '/api/projects': { projects: [project] }, [`/api/projects/${project.id}`]: project,
      [`/api/projects/${project.id}/findings`]: { findings: [] },
      [`POST /api/projects/${project.id}/import`]: { imported: 12, format: 'xlsx', skipped: ['Row 9: no title or description'], skipped_count: 1 },
    })
    render(<App />)
    await userEvent.click(await screen.findByRole('button', { name: 'Import findings' }))
    expect(screen.getByRole('link', { name: 'download a template' })).toHaveAttribute('href', '/api/import-template.csv')
    const bytes = new Uint8Array([0x50, 0x4b, 0x03, 0x04, 0xff])
    const file = new File([bytes], 'mythos.xlsx', { type: 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet' })
    await userEvent.upload(screen.getByLabelText(/Findings file/), file)
    await screen.findByText('mythos.xlsx is ready to import')
    await userEvent.click(screen.getByRole('button', { name: 'Import' }))
    expect(await screen.findByText(/Imported 12 findings \(XLSX\)\. Skipped 1 row: Row 9/)).toBeInTheDocument()
    const post = calls.find((c) => c.url.endsWith('/import'))!
    const body = JSON.parse(post.init!.body as string)
    expect(body).toMatchObject({ filename: 'mythos.xlsx', format: 'auto', content: 'UEsDBP8=' })
  })
})

describe('models from any vendor', () => {
  it('shows where each key comes from and sends a new key, auth header and extras without showing the key', async () => {
    window.location.hash = '#/models'
    const acme = {
      id: 'm9', label: 'Acme LLM', provider: 'openai-compatible', model: 'acme-coder-2', family: 'acme',
      options: { base_url: 'http://10.0.0.5/v1', api_key_env: 'MODEL_M9_API_KEY', auth_header: 'X-Acme-Key',
        headers: { 'X-Team': 'appsec' }, vendor: 'acme', effort: '' },
      key: { uses_key: true, env: 'MODEL_M9_API_KEY', own: true, set: true },
      warnings: ['The key is sent over plain HTTP to 10.0.0.5.'],
    }
    const calls = mockApi({
      '/api/status': { ...status, providers: { ...status.providers, 'openai-compatible': 'Any OpenAI-compatible API' },
        credentials: { ...status.credentials, 'openai-compatible': true } },
      '/api/projects': { projects: [] }, '/api/models': { models: [acme] },
      'PUT /api/models/m9': acme,
    })
    render(<App />)
    expect(await screen.findByText(/Own key/)).toBeInTheDocument()
    expect(screen.getByText('MODEL_M9_API_KEY')).toBeInTheDocument()
    expect(screen.getByText(/plain HTTP to 10\.0\.0\.5/)).toBeInTheDocument()

    await userEvent.click(screen.getByRole('button', { name: 'Edit' }))
    const key = screen.getByLabelText(/^API key/)
    expect(key).toHaveAttribute('type', 'password')
    expect(key).toHaveValue('')
    expect(screen.getByLabelText(/^Header name/)).toHaveValue('X-Acme-Key')
    await userEvent.type(key, 'acme-new-key-123456')
    await userEvent.clear(screen.getByLabelText(/^Query parameters/))
    await userEvent.type(screen.getByLabelText(/^Query parameters/), 'api-version=7')
    await userEvent.click(screen.getByRole('button', { name: 'Save model' }))
    await waitFor(() => expect(calls.some((c) => c.init?.method === 'PUT')).toBe(true))
    const body = JSON.parse(calls.find((c) => c.init?.method === 'PUT')!.init!.body as string)
    expect(body).toMatchObject({ provider: 'openai-compatible', api_key: 'acme-new-key-123456',
      api_key_env: 'MODEL_M9_API_KEY', auth_header: 'X-Acme-Key', headers: { 'X-Team': 'appsec' },
      query: { 'api-version': '7' }, vendor: 'acme' })
  })
})

describe('switching which model is edited', () => {
  it('loads the newly chosen model instead of keeping the previous draft', async () => {
    window.location.hash = '#/models'
    const mk = (id: string, label: string, url: string) => ({
      id, label, provider: 'openai-compatible', model: `${id}-model`, family: 'local', warnings: [],
      options: { base_url: url, effort: '' }, key: { uses_key: true, env: 'OPENAI_COMPATIBLE_API_KEY', own: false, set: false },
    })
    const calls = mockApi({
      '/api/status': { ...status, providers: { ...status.providers, 'openai-compatible': 'Any OpenAI-compatible API' } },
      '/api/projects': { projects: [] },
      '/api/models': { models: [mk('ma', 'Alpha', 'https://alpha.example/v1'), mk('mb', 'Beta', 'https://beta.example/v1')] },
      'PUT /api/models/mb': mk('mb', 'Beta', 'https://beta.example/v1'),
    })
    render(<App />)
    const [editA, editB] = await screen.findAllByRole('button', { name: 'Edit' })
    await userEvent.click(editA)
    await userEvent.type(screen.getByLabelText(/^API key/), 'alpha-secret-key-1')
    await userEvent.click(editB)
    expect(screen.getByLabelText(/^API base URL/)).toHaveValue('https://beta.example/v1')
    expect(screen.getByLabelText(/^API key/)).toHaveValue('')
    await userEvent.click(screen.getByRole('button', { name: 'Save model' }))
    await waitFor(() => expect(calls.some((c) => c.init?.method === 'PUT')).toBe(true))
    const body = JSON.parse(calls.find((c) => c.init?.method === 'PUT')!.init!.body as string)
    expect(body).toMatchObject({ label: 'Beta', base_url: 'https://beta.example/v1', api_key: '' })
  })
})
