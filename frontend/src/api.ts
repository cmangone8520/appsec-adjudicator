import type {
  Finding, FindingRow, Model, ModelInput, Project, ProjectSummary, Remediation, Repo, Review, Scoreboard, Status,
} from './types'

export class ApiError extends Error {}

const enc = encodeURIComponent

async function call<T>(path: string, method = 'GET', body?: unknown): Promise<T> {
  const init: RequestInit = { method }
  if (method === 'POST' || method === 'PUT') {
    // The server only accepts JSON for changes, so every POST and PUT carries a body, even an empty one.
    init.headers = { 'Content-Type': 'application/json' }
    init.body = JSON.stringify(body ?? {})
  }
  let res: Response
  try {
    res = await fetch(path, init)
  } catch {
    throw new ApiError('Can’t reach the AppSec Adjudicator server. Is it still running?')
  }
  const data = await res.json().catch(() => ({}))
  if (!res.ok) throw new ApiError(data.error || `Request failed (${res.status})`)
  return data as T
}

export interface ProjectInput {
  name: string
  fp_definition: string
  champion_id: string | null
  challenger_id: string | null
  remediator_id: string | null
  remediation_guidance: string
}

export interface FindingInput {
  title: string
  description: string
  severity: string
  cwe: string
  repo: string
  path: string
  line: number | null
}

export const api = {
  status: () => call<Status>('/api/status'),

  models: () => call<{ models: Model[] }>('/api/models').then((d) => d.models),
  createModel: (m: ModelInput) => call<Model>('/api/models', 'POST', m),
  updateModel: (id: string, m: ModelInput) => call<Model>(`/api/models/${enc(id)}`, 'PUT', m),
  deleteModel: (id: string) => call<{ deleted: boolean }>(`/api/models/${enc(id)}`, 'DELETE'),
  testModel: (id: string) =>
    call<{ ok: boolean; error?: string; seconds?: number; notes?: string[] }>(`/api/models/${enc(id)}/test`, 'POST'),

  projects: () => call<{ projects: ProjectSummary[] }>('/api/projects').then((d) => d.projects),
  project: (id: string) => call<Project>(`/api/projects/${enc(id)}`),
  createProject: (p: ProjectInput) => call<Project>('/api/projects', 'POST', p),
  updateProject: (id: string, p: ProjectInput) => call<Project>(`/api/projects/${enc(id)}`, 'PUT', p),
  deleteProject: (id: string) => call<{ deleted: boolean }>(`/api/projects/${enc(id)}`, 'DELETE'),
  promote: (id: string) => call<Project>(`/api/projects/${enc(id)}/promote`, 'POST'),

  addRepo: (pid: string, url: string, ref: string, role: string) =>
    call<Repo>(`/api/projects/${enc(pid)}/repos`, 'POST', { url, ref, role }),
  syncRepo: (rid: string) => call<{ started: boolean }>(`/api/repos/${enc(rid)}/sync`, 'POST'),
  setRepoRole: (rid: string, role: string) => call<Repo>(`/api/repos/${enc(rid)}`, 'PUT', { role }),
  deleteRepo: (rid: string) => call<{ deleted: boolean }>(`/api/repos/${enc(rid)}`, 'DELETE'),
  code: (pid: string, repo: string, path: string, start: number, end: number) =>
    call<{ text: string }>(
      `/api/projects/${enc(pid)}/code?repo=${enc(repo)}&path=${enc(path)}&start=${start}&end=${end}`,
    ).then((d) => d.text),

  findings: (pid: string) =>
    call<{ findings: FindingRow[] }>(`/api/projects/${enc(pid)}/findings`).then((d) => d.findings),
  importFindings: (pid: string, content: string, filename: string, format: string, repo: string) =>
    call<{ imported: number; format: string; skipped: string[]; skipped_count: number }>(`/api/projects/${enc(pid)}/import`, 'POST',
      { content, filename, format, repo }),
  addFinding: (pid: string, f: FindingInput) => call<FindingRow>(`/api/projects/${enc(pid)}/findings`, 'POST', f),
  finding: (fid: string) => call<Finding>(`/api/findings/${enc(fid)}`),
  deleteFinding: (fid: string) => call<{ deleted: boolean }>(`/api/findings/${enc(fid)}`, 'DELETE'),
  review: (fid: string, label: Review['label'] | null, note: string) =>
    call<{ review: Review | null }>(`/api/findings/${enc(fid)}/review`, 'PUT', { label, note }),

  adjudicate: (pid: string, scope: 'selected' | 'pending' | 'all', findingIds: string[] = []) =>
    call<{ started: number }>(`/api/projects/${enc(pid)}/adjudicate`, 'POST', { scope, finding_ids: findingIds }),
  adjudicateOne: (fid: string) => call<{ started: number }>(`/api/findings/${enc(fid)}/adjudicate`, 'POST'),

  remediate: (pid: string, scope: 'selected' | 'true_positives', findingIds: string[] = []) =>
    call<{ started: number }>(`/api/projects/${enc(pid)}/remediate`, 'POST', { scope, finding_ids: findingIds }),
  remediateOne: (fid: string) => call<{ started: number }>(`/api/findings/${enc(fid)}/remediate`, 'POST'),
  decide: (rid: string, decision: 'accepted' | 'rejected' | null, note: string) =>
    call<Remediation>(`/api/remediations/${enc(rid)}/decision`, 'PUT', { decision, note }),
  openPullRequest: (rid: string, repo: string,
    approval: { approved_paths: string[]; confirm_unreviewed: boolean } = { approved_paths: [], confirm_unreviewed: false }) =>
    call<Remediation>(`/api/remediations/${enc(rid)}/pull-request`, 'POST', { repo, ...approval }),
  patchUrl: (rid: string, repo: string) => `/api/remediations/${enc(rid)}/patch?repo=${enc(repo)}`,

  scoreboard: (pid: string) => call<Scoreboard>(`/api/projects/${enc(pid)}/scoreboard`),
  reportUrl: (pid: string, fmt: 'json' | 'md') => `/api/projects/${enc(pid)}/report.${fmt}`,
}
