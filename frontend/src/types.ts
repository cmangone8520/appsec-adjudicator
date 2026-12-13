export type Label = 'true_positive' | 'false_positive' | 'needs_review'
export type Verdict = 'true_positive' | 'false_positive' | 'uncertain'
export type Agreement = 'agree' | 'partial' | 'disagree' | 'one_judge' | 'none'

export interface Status {
  providers: Record<string, string>
  credentials: Record<string, boolean>
  github_token: boolean
  pull_requests: boolean
  running: { adjudication_id: string; progress: string }[]
  remediating: { remediation_id: string; progress: string }[]
}

export interface ModelOptions {
  effort?: string
  tool_budget?: number
  base_url?: string
  region?: string
  project?: string
  resource?: string
  persona?: string
  api_key_env?: string
  api_style?: 'chat' | 'responses'
  auth_header?: string
  headers?: Record<string, string>
  query?: Record<string, string>
  vendor?: string
  strict?: boolean
}

/** Where a model's key comes from. The key itself is never sent to the dashboard. */
export interface KeyStatus {
  uses_key: boolean
  env?: string
  own?: boolean
  set?: boolean
  /** The app made this variable for the model, so it removes it with the model. Names you chose stay. */
  app_made?: boolean
}

export interface Model {
  id: string
  label: string
  provider: string
  model: string
  options: ModelOptions
  family: string
  key: KeyStatus
  warnings: string[]
}

export interface Repo {
  id: string
  name: string
  url: string
  ref: string
  role: string
  status: 'new' | 'cloning' | 'ready' | 'error'
  detail: string
  commit_sha: string
  synced_at: string | null
}

export interface ProjectSummary {
  id: string
  name: string
  fp_definition: string
  champion_id: string | null
  challenger_id: string | null
  remediator_id: string | null
  remediation_guidance: string
  created_at: string
}

export interface Project extends ProjectSummary {
  champion: Model | null
  challenger: Model | null
  remediator: Model | null
  repos: Repo[]
  warnings: string[]
}

export interface FindingRow {
  id: string
  external_id: string
  title: string
  severity: string
  cwe: string
  repo: string
  path: string
  line: number | null
  source: string
  created_at: string
  adjudication_id: string | null
  status: 'queued' | 'running' | 'done' | 'failed' | null
  label: Label | null
  confidence: number | null
  tp_probability: number | null
  agreement: Agreement | null
  error: string | null
  review_label: 'true_positive' | 'false_positive' | null
  remediation_id: string | null
  remediation_status: Remediation['status'] | null
  remediation_outcome: FixOutcome | null
  remediation_decision: 'accepted' | 'rejected' | null
}

export interface Evidence {
  repo: string
  path: string
  line_start: number
  line_end: number
  observation: string
}

export interface JudgeVerdict {
  verdict: Verdict
  tp_probability: number
  summary: string
  validity: { assessment: string; explanation: string }
  exploitability: { rating: string; attack_path: string; preconditions: string[] }
  mitigating_factors: { description: string; location: string; effect: string }[]
  evidence: Evidence[]
  fp_definition: { applies: boolean; clauses: string[]; explanation: string }
  severity: string
  recommended_action: string
  open_questions: string[]
}

export type TranscriptEntry =
  | { type: 'tool'; name: string; args: Record<string, unknown>; error: boolean; chars: number; preview: string }
  | { type: 'note'; text: string }

export interface Usage {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
}

export interface JudgeResult {
  role: 'champion' | 'challenger'
  model_id: string
  model_label: string
  provider: string
  model: string
  verdict: JudgeVerdict | null
  error: string
  transcript: TranscriptEntry[]
  usage: Partial<Usage>
  tool_calls: number
  seconds: number
  notes: string[]
  rebuttal?: {
    initial: JudgeVerdict
    verdict: JudgeVerdict | null
    transcript?: TranscriptEntry[]
    tool_calls?: number
    error?: string
  }
}

export interface Consensus {
  label: Label | null
  confidence: number | null
  tp_probability: number | null
  agreement: Agreement
}

export interface AdjudicationData {
  context?: { location: [string, string, number] | null; symbol: string; text: string }
  champion?: JudgeResult
  challenger?: JudgeResult
  rebuttal_round?: boolean
  consensus?: Consensus
  fp_definition?: string
}

export interface Adjudication {
  id: string
  status: 'queued' | 'running' | 'done' | 'failed'
  label: Label | null
  confidence: number | null
  tp_probability: number | null
  agreement: Agreement | null
  data: AdjudicationData
  error: string
  created_at: string
  finished_at: string | null
}

export interface Review {
  label: 'true_positive' | 'false_positive'
  note: string
  created_at: string
}

export interface Finding {
  id: string
  project_id: string
  external_id: string
  title: string
  severity: string
  cwe: string
  repo: string
  path: string
  line: number | null
  description: string
  source: string
  created_at: string
  adjudications: Adjudication[]
  review: Review | null
  remediations: Remediation[]
}

export type FixOutcome = 'approved' | 'changes_requested' | 'rejected' | 'unreviewed'

export interface FixEdit {
  repo: string
  path: string
  old_text: string
  new_text: string
  explanation: string
}

export interface Fix {
  summary: string
  root_cause: string
  approach: string
  edits: FixEdit[]
  tests: string[]
  risks: string[]
  confidence: number
}

export interface FixReview {
  verdict: 'approve' | 'request_changes' | 'reject'
  fixes_vulnerability: 'yes' | 'partially' | 'no'
  summary: string
  issues: { severity: 'blocker' | 'major' | 'minor'; description: string; location: string }[]
  regression_risk: 'low' | 'medium' | 'high'
  confidence: number
}

export interface FixRole {
  model_id: string
  model_label: string
  provider: string
  model: string
  error: string
  transcript: TranscriptEntry[]
  usage: Partial<Usage>
  tool_calls: number
  seconds: number
  notes: string[]
}

export interface ChangedFile {
  repo: string
  path: string
  status: 'added' | 'modified'
  additions: number
  deletions: number
}

export interface PullRequest {
  url: string
  number: number
  branch: string
  base: string
  draft: boolean
}

export interface Remediation {
  id: string
  finding_id: string
  status: 'queued' | 'running' | 'done' | 'failed'
  outcome: FixOutcome | null
  error: string
  decision: 'accepted' | 'rejected' | null
  decision_note: string
  created_at: string
  finished_at: string | null
  /** Per repository, the changed files that CI or build tools run, or that control access. */
  sensitive_paths?: Record<string, string[]>
  data: {
    fix?: Fix
    patches?: Record<string, string>
    files?: ChangedFile[]
    remediator?: FixRole
    reviewer?: FixRole | null
    review?: FixReview | null
    revision?: { fix: Fix; patches: Record<string, string>; files: ChangedFile[]; review: FixReview; error?: string } | null
    guidance?: string
    outcome?: FixOutcome
    targets?: Record<string, { repo_id: string; url: string; ref: string; commit: string }>
    pull_requests?: Record<string, PullRequest>
  }
}

export interface ModelScore {
  model_id: string
  label: string
  reviewed: number
  correct: number
  uncertain: number
  dismissed_true_positives: number
  false_alarms: number
  as_champion: number
  as_challenger: number
  accuracy: number | null
  coverage: number | null
}

export interface Scoreboard {
  models: ModelScore[]
  consensus: {
    reviewed: number
    correct: number
    needs_review: number
    dismissed_true_positives: number
    false_alarms: number
    accuracy: number | null
    coverage: number | null
  }
  champion_id: string | null
  challenger_id: string | null
}

export interface ModelInput {
  label: string
  provider: string
  model: string
  effort: string
  tool_budget: number
  base_url: string
  region: string
  project: string
  resource: string
  persona: string
  api_key: string
  api_key_env: string
  clear_key: boolean
  api_style: 'chat' | 'responses'
  auth_header: string
  headers: Record<string, string>
  query: Record<string, string>
  vendor: string
  strict: boolean
}
