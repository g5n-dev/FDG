// Detection is server-side. Both saved candidates and one-off trials use these labels.
const outcomes = {
  improving: ['有改善，未达标', 'warn'],
  no_gain: ['误报未减少', 'warn'],
  regression: ['保护条件未满足', 'bad'],
  gate_failed: ['独立验收未通过', 'bad'],
  passed: ['开发集达标', 'good'],
  unknown: ['证据不足', 'warn'],
};

// A pending failure receipt must never look like a queued search or gate.
export function retryStatus(r) {
  const retry = r.storage_retry;
  if (!retry) return;
  const label = retry.review_only ? '复核回执待写入' : '等待重试';
  const step = retry.review_only ? '搜索和验收已停止，仅重试写入复核回执' : '本轮存储失败，将重试原步骤';
  const at = new Date(retry.next_at).toLocaleString('zh-CN');
  return {label, message:step + '。本轮预算已保留。第 ' + retry.attempts + ' 次重试时间 ' + at + '。'};
}

// The frozen experiment state does not change when its separate business review moves on.
export function dispositionLabel(r) {
  if (r.state !== 'pending_promotion' || !r.disposition) return;
  return {
    deferred: '提案已搁置', rejected: '提案已驳回', withdrawn: '提案已撤回',
    trial: '提案仅供演练', adopted: '提案已采纳 · 待外部回执',
    observing: '外部回执观察中', insufficient: '外部样本不足',
    confirmed: '外部回执已核实', regressed: '复算未改善 · 待复查',
    rollback_reported: '回退待核实', rolled_back: '已核实回退', stale: '提案依据变化',
  }[r.disposition];
}

export function intentOutcome(status) {
  return outcomes[status] || outcomes.unknown;
}

export function intentSummary(report) {
  if (!report.flagged) return `${report.total} 个候选均达到开发条件`;
  const rounds = report.flagged_rounds.map(n => 'R' + n).join('、');
  const fixed = report.repairs?.length || 0;
  const progress = `待处理 ${report.pending ?? report.flagged} 个` + (fixed ? ` · 开发集已修复 ${fixed} 个` : '');
  return `${progress} · 历史上 ${rounds} 有未达标候选（${report.flagged} / ${report.total} 个）`;
}

export function intentRepair(report, check, statuses) {
  const fix = report.repairs?.find(x => x.round === check.round && x.candidate === check.candidate);
  if (!fix) return '';
  const removed = fix.removed.map(s => `「${statuses[s]}」`).join('、');
  return `R${fix.by_round}·${fix.by_candidate} 开发集复验通过 · ${removed}不再回复成功，误报 ${fix.before} → ${fix.after} 笔`;
}

export function intentDetail(check, esc, statuses, repair = '') {
  const [label, tone] = intentOutcome(check.status);
  const evidence = (check.evidence || []).map(({id, status, verdict}) =>
    `${verdict === 'lost' ? '漏报' : '误报'} ${esc(id)}（${esc(statuses[status])}）`
  );
  return `<div class="opt-intent-detail">
    <span class="badge ${repair ? 'gray' : tone}">${label}</span>
    ${check.issues.map(issue => `<span>${repair ? '原判 · ' : ''}${esc(issue.message)}</span>`).join('')}
    ${evidence.length ? `<small>开发集 · ${evidence.slice(0, 3).join('、')}</small>` : ''}
    ${evidence.length > 3 ? `<details><summary>其余 ${evidence.length - 3} 笔</summary>
      <small>${evidence.slice(3).join('、')}</small></details>` : ''}
    ${repair ? `<div data-intent-repair>${esc(repair)}</div>` : ''}
  </div>`;
}

export function intentReport(run, esc, statuses, policyLabel) {
  const report = run.intent_check;
  if (!report) return '';
  return `<section class="opt-intent" data-intent-report aria-label="迭代意图检测">
    <div class="opt-between">
      <h3>迭代意图检测</h3>
      <label class="opt-check"><input type="checkbox" data-intent-only ${report.flagged ? '' : 'disabled'}> 只看未达标候选</label>
    </div>
    <p>${esc(intentSummary(report))}</p>
    <div class="opt-intent-list">
      ${report.items.map(item => {
        const candidate = run.rounds[item.round - 1].candidates[item.candidate - 1];
        const score = candidate.score;
        const first = run.snapshot && candidate.first ? `<small>首个分歧 · ${esc(candidate.first)}</small>` : '';
        return `<article data-intent-row ${item.issues.length ? 'data-flagged' : ''}>
          <div><b>R${esc(item.round)} · ${esc(item.candidate)}</b>
            <small>允许成功 · ${esc(policyLabel(candidate.allow))}</small></div>
          <div>误报 ${score.false_claims} 笔 · 正确确认 ${score.valid_confirmations} 笔${first}</div>
          ${intentDetail(item, esc, statuses, intentRepair(report, item, statuses))}
        </article>`;
      }).join('')}
    </div>
  </section>`;
}

// Both workbenches submit the same executable objective and use the same
// eligibility check. Old snapshots without a historical verdict stay read-only.
export const successObjective = 'reply.success.condition';
export const dateObjective = 'dialogue.date';
export const dateNote = '核对冻结金标和原对话中的日期、时刻，交由人工修正。可从交付待办提交日期专用复验，原始规则保留。';
export const successNote = '仅调整 R-17 的成功回复条件。需同时核对历史误报和独立验收结果，才能提交审批。';
export const dateTitle = '日期与时刻继承 · 核对原始轮次';
export const successTitle = '预约回复 · 减少未确认误报';
export const verifiedRun = r => r.gate?.passed === true && r.historical_check?.passed === true;
export const historicalLabel = h => h ? (h.passed ? '历史复核通过' : '历史复核未通过') : '历史待核实';
export const historicalSummary = h => h
  ? `修正 ${h.fixed} 笔 · 新增误报 ${h.introduced} 笔 · 损失正确确认 ${h.lost_confirmations} 笔`
  : '没有可用的历史复核结果，请重新冻结样本核对。';
export const dateVerdict = result => ({pass:'符合',fail:'不符合',unknown:'缺证'})[result] || '待核对';
