import {
  Headphones,
  ClipboardList,
  Blocks,
  LayoutDashboard,
  Route,
  Database,
  ClipboardCheck,
  Inbox,
  MessagesSquare,
  ChartNoAxesCombined,
  BookOpenCheck,
  Workflow,
  FlaskConical,
  Building2,
  Cable,
  Network,
  Layers3,
  Bot,
  ShieldCheck,
  UserRound,
  Repeat2,
} from 'lucide-react'
import type { Role, User } from './types'

export const pages = {
  dashboard: ['FDE 大盘', LayoutDashboard],
  delivery: ['项目交付', ClipboardList],
  summary: ['问卷汇总', ChartNoAxesCombined],
  guide: ['流程指引', Route],
  modeling: ['业务建模', Blocks],
  voice: ['语音客服', Headphones],
  samples: ['数据与变异点', Database],
  reviews: ['标注与问卷', ClipboardCheck],
  tasks: ['我的任务', Inbox],
  cases: ['问题跟进', MessagesSquare],
  insights: ['评测与分析', ChartNoAxesCombined],
  rubrics: ['金标规则', BookOpenCheck],
  automation: ['自动迭代', Repeat2],
  optimization: ['规则与沙盒', Workflow],
  experiments: ['实验与审批', FlaskConical],
  workspace: ['租户与成员', Building2],
  connections: ['数据接入与工具', Cable],
  ontology: ['本体与图谱', Network],
  models: ['模型与额度', Layers3],
  ai: ['AI 委托', Bot],
  audit: ['操作审计', ShieldCheck],
  account: ['账户设置', UserRound],
  invite: ['受邀作答', ClipboardCheck],
} as const
export type View = keyof typeof pages
type Group = [string, ...View[]]
const menus: Record<Role, Group[]> = {
  fde_summary: [['汇总工作台', 'summary']],
  fde: [
    ['工作台', 'dashboard', 'delivery', 'modeling', 'guide'],
    ['质量治理', 'samples', 'reviews', 'cases', 'insights', 'rubrics'],
    ['持续调优', 'automation', 'optimization', 'experiments'],
    ['平台能力', 'connections', 'ontology', 'models', 'ai', 'workspace', 'audit'],
  ],
  admin: [['租户管理', 'workspace', 'connections', 'models', 'audit']],
  expert: [['独立评审', 'tasks']],
  arbiter: [['独立仲裁', 'tasks']],
  owner: [['金标复核', 'tasks', 'rubrics']],
  approver: [['变更控制', 'experiments', 'delivery']],
  auditor: [['审计', 'audit', 'delivery']],
}
export function menuFor(user: User) {
  return menus[user.role].map(([name, ...links]) => ({
    name,
    links: links.filter((key) => key !== 'automation' || user.mode === 'full'),
  }))
}
export function landing(user: User) {
  return menuFor(user)[0].links[0]
}
export function routeFor(user: User, hash: string) {
  const requested = hash.split('/')[0] as View
  // Keep existing contract, replay and work links without creating a second menu entry.
  if (requested === 'voice' && user.role === 'fde' && !user.is_agent) return requested
  if (user.role === 'fde_summary' && requested !== 'account') return landing(user)
  return requested === 'invite' ||
    requested === 'account' ||
    menuFor(user).some((section) => section.links.includes(requested))
    ? requested
    : landing(user)
}
