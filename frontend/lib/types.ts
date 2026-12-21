export type Role = 'admin' | 'fde' | 'fde_summary' | 'expert' | 'arbiter' | 'owner' | 'approver' | 'auditor'
export interface Tenant {
  id: string
  name: string
  industry: string
  mode: 'full' | 'io'
  role: Role
}
export interface User extends Tenant {
  username: string
  tenant: string
  tenant_name: string
  is_agent: boolean
}
export interface Session {
  user: User
  tenants: Tenant[]
  csrf: string
  view: string
  roles: Record<Role, string>
}
export interface ApiOptions {
  method?: string
  body?: unknown
  signal?: AbortSignal
  headers?: HeadersInit
}
export type Api = <T>(path: string, options?: ApiOptions) => Promise<T>
export type Toast = (message: string, type?: 'info' | 'error' | 'success') => void
export interface PageProps {
  user: User
  hash: string
  view: string
  api: Api
  go: (hash: string) => void
  toast: Toast
  refresh: () => void
}
export interface WorkspaceProps extends PageProps {
  session: Session
  updateSession: (next: Session) => void
  recheck: (reason: string) => void
  switchTenant: (tenant: string, destination?: string) => Promise<void>
  signout: () => Promise<void>
}
