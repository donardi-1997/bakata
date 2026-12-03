export function bqa08ExitCode(summary) {
  if (summary.failed > 0) return 1;
  if (summary.blocked > 0 || summary.total === 0 || summary.passed !== summary.total) return 2;
  return 0;
}
