import type { Agreement, Label, Verdict } from './types'

export type Tone = 'good' | 'warning' | 'critical' | 'neutral'

/** A true positive is a real vulnerability (critical); a false positive can be closed (good). */
export const LABELS: Record<Label | Verdict, { text: string; tone: Tone; icon: string }> = {
  true_positive: { text: 'True positive', tone: 'critical', icon: '●' },
  false_positive: { text: 'False positive', tone: 'good', icon: '✓' },
  needs_review: { text: 'Needs review', tone: 'warning', icon: '?' },
  uncertain: { text: 'Uncertain', tone: 'warning', icon: '?' },
}

export const AGREEMENT: Record<Agreement, string> = {
  agree: 'Both judges agree',
  partial: 'One judge was uncertain',
  disagree: 'Judges disagree',
  one_judge: 'Only one judge answered',
  none: 'No verdict',
}

export const PROVIDER_SHORT: Record<string, string> = {
  anthropic: 'Claude API',
  'anthropic-bedrock': 'Claude on Bedrock',
  'anthropic-vertex': 'Claude on Vertex AI',
  'anthropic-foundry': 'Claude on Foundry',
  openai: 'OpenAI',
  'openai-compatible': 'OpenAI-compatible',
  'anthropic-compatible': 'Anthropic-compatible',
  gemini: 'Gemini',
  mock: 'Mock',
}

export function location(repo: string, path: string, line: number | null): string {
  if (!path) return repo || '—'
  return `${repo ? `${repo}:` : ''}${path}${line ? `:${line}` : ''}`
}

export function when(iso: string | null | undefined): string {
  if (!iso) return ''
  const d = new Date(iso)
  return Number.isNaN(d.getTime()) ? '' : d.toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })
}

export function plural(n: number, word: string, many = `${word}s`): string {
  return `${n.toLocaleString()} ${n === 1 ? word : many}`
}

export function tokens(n: number | undefined): string {
  if (!n) return '0'
  return n >= 10_000 ? `${Math.round(n / 1000)}k` : n.toLocaleString()
}

export const human = (s: string) => (s || '').replace(/_/g, ' ')
