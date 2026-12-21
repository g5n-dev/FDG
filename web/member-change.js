// Only the version displayed in the open confirmation may authorize this edit.
// A missing receipt or superseded membership leads to a read, never a second edit.
export async function changeMember(api, member, kind) {
  if (!member.version) throw Error('请先核对最新成员。')
  const path = '/api/members/' + encodeURIComponent(member.id)
  const headers = { 'If-Match': '"' + member.version + '"' }
  if (kind === 'remove') {
    const receipt = await api(path, { method: 'DELETE', headers })
    if (receipt?.ok !== true) throw Error('未取得移除回执。')
  } else if (kind === 'scope') {
    const role = member.role === 'fde' ? 'fde_summary' : 'fde'
    const receipt = await api(path + '/fde-scope', {
      method: 'POST',
      headers,
      body: { previous: member.role, role },
    })
    if (receipt?.role !== role) throw Error('未取得权限调整回执。')
  } else {
    throw Error('请核对成员操作。')
  }
}

export function memberNotice(error) {
  if ([404, 409, 412].includes(error?.status)) return '成员授权已变化，本次操作未执行。请核对最新成员。'
  return '未能确认操作结果。请核对最新成员，勿重复提交。'
}

export async function readMembers(api) {
  const roster = await api('/api/workspace')
  // Both workbenches replace the entire workspace after a recovery read.
  const present = (value) => typeof value === 'string' && value.trim().length > 0
  if (
    !Array.isArray(roster?.targets) ||
    !roster.targets.every((t) => [t?.id, t?.name, t?.kind, t?.mode].every(present)) ||
    !Array.isArray(roster.members) ||
    !roster.members.length ||
    !roster.members.every((m) =>
      [m?.id, m?.username, m?.role, m?.version, roster.roles?.[m?.role]].every(present),
    )
  ) {
    throw Error('暂时无法核对成员，请重试。')
  }
  return roster
}
