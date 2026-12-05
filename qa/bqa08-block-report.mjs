import { mkdir, writeFile } from 'node:fs/promises';
import { join } from 'node:path';

// Deliberately accepts no request, URL, exception, page text or other data.
export async function writeBqa08BlockedReport(reportDir, reason = 'unexpected-traffic') {
  const report = {
    schema: 'bqa08-readonly-v1',
    target: 'QA only',
    status: 'BLOCKED',
    reason: reason === 'browser-closed' ? 'browser-closed' : 'unexpected-traffic',
    summary: { total: 1, passed: 0, failed: 0, blocked: 1 },
  };
  await mkdir(reportDir, { recursive: true });
  await writeFile(join(reportDir, 'report.json'), JSON.stringify(report, null, 2), { mode: 0o600 });
}
