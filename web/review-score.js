// Preserve routing precision. A value just below 0.60 still gets one reviewer.
export function formatUncertainty(value) {
  if (!Number.isFinite(value)) return '—';
  const fixed = value.toFixed(2);
  return Number(fixed) === value ? fixed : String(value);
}
