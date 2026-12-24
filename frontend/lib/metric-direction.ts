// Display semantics only. Do not infer desirability from units (WER and
// success are both percentages), or silently inherit it across versions.
type Direction = 'lte' | 'gte'
const directions = new Map<string, Direction>()

function define(scope: string, direction: Direction, metrics: string) {
  for (const name of metrics.split(/\s+/)) directions.set(scope + '.' + name + '@1', direction)
}

define(
  'tts',
  'gte',
  `naturalness human_likeness intelligibility pronunciation prosody style_fit speaker_similarity
  emotion first_audio_slo`,
)
// Imported predictors, SNR estimators and reference-based speaker scores may
// have different versions or references. The summary cannot verify them.
define('tts', 'lte', 'cer wer pinyin_cer clipping first_audio rtf')
for (const scope of ['service', 'qa', 'coaching']) {
  define(
    scope,
    'gte',
    `interruption_recovery task_success interrupted_task_success interruption_intent_accuracy
    interruption_intent_f1 reviewed_interruption_intent_accuracy`,
  )
  define(
    scope,
    'lte',
    'task_elapsed_ms agent_interruption_rate barge_in_stop_ms interruption_intent_disagreement',
  )
}
define(
  'service',
  'gte',
  `groundedness context policy helpfulness resolution escalation tool_match tool_success
  tool_name_recall tool_arg_accuracy tool_order no_tool_hallucination intent_precision intent_recall
  intent_f1 intent_sequence slot_f1 joint_goal verified_containment`,
)
define('service', 'lte', 'response aht')
define(
  'qa',
  'gte',
  'evidence_quality severity_accuracy review_helpfulness precision recall f1 exact verdict_agreement',
)
define('qa', 'lte', 'critical_miss false_pass false_fail')
define(
  'coaching',
  'gte',
  `scenario_fidelity feedback_specificity feedback_actionability scoring_quality
  objective_coverage quote_grounded critical_pass difficulty_match`,
)
define(
  'tau-voice',
  'gte',
  `task_success pass2 pass3 response_rate yield_rate selectivity_backchannel
  selectivity_vocal_tic selectivity_non_directed`,
)
define('tau-voice', 'lte', 'agent_interruption_rate response_latency_mean yield_latency_mean')
define('external', 'gte', 'task_success')
define('external', 'lte', 'wer response_ms')

export function metricDirection(id: string) {
  if (/^(tts|service|qa|coaching)\./.test(id)) return directions.get(id)
}

type Definition = { method: string; threshold?: { op: Direction } | null }

export function batchDirection(id: string, left: Definition | null, right: Definition | null) {
  if (!left || !right || left.method !== right.method) return
  const method = /^(tau-voice|external)\./.test(id) ? id : 'fdg.operator.' + id
  if (method !== left.method) return
  const direction = directions.get(id)
  // A threshold can be configured independently of the usual interpretation.
  // Conflicting objectives should show only a numerical change.
  if ([left, right].some((m) => m.threshold && m.threshold.op !== direction)) return
  return direction
}
