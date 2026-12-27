// node summarise.js <downloaded-artifacts-dir> <summary.json>
//
// Reads every walk-row-<run id>/result.json the walk jobs uploaded, writes one
// summary file for the run, and prints a Markdown table for the job summary.
// MATRIX (the plan job's matrix) names the walks that should have a result,
// so a walk whose job died before writing one is listed as missing.
'use strict';

const fs = require('fs');
const path = require('path');

function main(dir, out) {
  const expected = JSON.parse(process.env.MATRIX || '{"include":[]}').include.map((r) => r.run);
  const results = new Map();
  if (fs.existsSync(dir)) {
    for (const name of fs.readdirSync(dir).sort()) {
      const file = path.join(dir, name, 'result.json');
      if (!/^walk-row-/.test(name) || !fs.existsSync(file)) continue;
      const r = JSON.parse(fs.readFileSync(file, 'utf8'));
      results.set(r.run, r);
    }
  }
  const rows = [...new Set([...expected, ...results.keys()])].map((run) => {
    const r = results.get(run);
    if (!r) return { run, row: run.split('.')[0], outcome: 'missing', steps_passed: 0, steps_total: 0, failure: null };
    // A walk whose job died mid-run leaves a result that still says running:
    // it did not finish, so it shows as incomplete, never as passed.
    const outcome = r.outcome === 'pass' || r.outcome === 'fail' ? r.outcome : 'incomplete';
    return {
      run,
      row: r.row,
      leg: r.leg,
      person: r.person,
      evidence: r.evidence,
      outcome,
      steps_passed: r.steps_passed,
      steps_total: r.steps_total,
      failure: r.failure,
      staging_api_commit: r.staging && r.staging.before && r.staging.before.api_commit,
      staging_site_commit: r.staging && r.staging.before && r.staging.before.site_commit,
      staging_changed_during_walk: r.staging && r.staging.changed_during_walk,
      sealed_evidence_sha256: r.sealed_evidence && r.sealed_evidence.sha256 || null,
    };
  });
  const summary = {
    schema: 'equinesync-staging-walk-summary/1',
    run_id: process.env.GITHUB_RUN_ID || null,
    run_attempt: process.env.GITHUB_RUN_ATTEMPT || null,
    commit: process.env.GITHUB_SHA || null,
    event: process.env.GITHUB_EVENT_NAME || null,
    written_at: new Date().toISOString(),
    passed: rows.filter((r) => r.outcome === 'pass').length,
    total: rows.length,
    rows,
  };
  fs.writeFileSync(out, JSON.stringify(summary, null, 2) + '\n');

  const lines = [
    `### Staging walks: ${summary.passed} of ${summary.total} walks passed`,
    '',
    '| Row | Person | Outcome | Steps | Failed step | Staging API commit |',
    '| --- | --- | --- | --- | --- | --- |',
  ];
  for (const r of rows) {
    const failed = r.failure ? `${r.failure.step || '—'} (${r.failure.kind})` : '—';
    const commit = r.staging_api_commit ? r.staging_api_commit.slice(0, 12) : '—';
    const changed = r.staging_changed_during_walk ? ' (staging changed during the walk)' : '';
    lines.push(`| ${r.row} | ${r.person || r.run.split('.')[1] || '—'} | ${r.outcome} | ${r.steps_passed}/${r.steps_total} | ${failed} | ${commit}${changed} |`);
  }
  process.stdout.write(lines.join('\n') + '\n');
}

main(process.argv[2] || 'downloaded', process.argv[3] || 'summary.json');
