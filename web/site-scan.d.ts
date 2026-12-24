export const SITE_SCAN: '/api/capabilities/site-scan'
export const pageKinds: Record<'home' | 'list' | 'detail' | 'other', string>
export const fieldTypes: Record<'text' | 'number' | 'date' | 'boolean' | 'enum' | 'unknown', string>

export type Field = {
  path: string
  type: string
  format: string
  required: boolean
  nullable: boolean
  ref: string
}
export type Shape = { name: string; status: string; media: string; fields: Field[] }
export type Operation = {
  method: string
  path: string
  operation_id: string
  parameters: Field[]
  request: Shape[]
  responses: Shape[]
  gaps: string[]
  pages: string[]
}
export type Contracts = {
  operations: Operation[]
  objects: Shape[]
  gaps: string[]
  declared: number
  modeled: number
}
export type Report = {
  product: string
  version: string
  fingerprint: string
  model_version: string
  match: 'new' | 'exact' | 'partial'
  basis: 'tenant' | 'template' | 'none'
  pages: {
    name: string
    path: string
    kind: keyof typeof pageKinds
    fields: {
      label: string
      type: keyof typeof fieldTypes
      suggestion?: keyof typeof fieldTypes
    }[]
  }[]
  candidates: { source: string; target: string; field: string }[]
  contracts?: Contracts
  gaps: string[]
  diff: { added: string[]; missing: string[]; changed: string[]; reused: number }
}
export type Job = {
  id: string
  tenant: string
  target: string
  status: 'starting' | 'login' | 'scanning' | 'ready' | 'failed' | 'stopped'
  count: number
  message: string
  report: Report | null
  base_revision: number
}
export type Saved = { revision: number; report: Report; created_at: string }
export type Site = {
  url: string
  entries?: string[]
  entry_patterns?: string[]
  has_contract?: boolean
  target: string
  name: string
  product: string
  version: string
  pages: number
  shared?: boolean
  job: Job | null
  saved: Saved | null
}
export type Catalog = { tenant: string; sites: Site[] }
export function siteEntries(site: Site): string[]
export function siteForEntry(sites: Site[], value: string): { site: Site; url: string } | undefined
export function assertSites(data: unknown, tenant: string): Catalog
export function assertJob(job: unknown, tenant: string, site: Site, id?: string): Job
export function assertSaved(saved: unknown, site: Site, job?: Job): Saved
export function isScanning(job?: Job | null): boolean
export function sameSiteReport(a: Report, b: Report): boolean
