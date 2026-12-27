// A quiet reporter for public logs: one line per row and per step, from the
// row's own result file. It never prints a test's stdout, stderr or error
// text, which can repeat what a page said.
'use strict';

const fs = require('fs');
const path = require('path');
const { redact } = require('./redact');

const RESULTS = path.resolve(__dirname, '..', 'results');

class WalkReporter {
  onBegin(config, suite) {
    console.log(`Walking ${suite.allTests().length} row(s) on staging.`);
  }

  onTestEnd(test, result) {
    const row = test.title; // the run id, <row>.<PERSON>
    let data = null;
    try {
      data = JSON.parse(fs.readFileSync(path.join(RESULTS, row, 'result.json'), 'utf8'));
    } catch (_) { /* reported below */ }
    if (!data) {
      console.log(`${row}: ${result.status}, no result file was written`);
      return;
    }
    for (const step of data.steps) {
      const why = step.failure ? ` (${step.failure.kind}: ${step.failure.summary})` : '';
      console.log(`  ${row} step ${step.n} ${step.id}: ${step.outcome}${why}`);
    }
    const before = (data.staging && data.staging.before) || {};
    console.log(`${row}: ${data.outcome.toUpperCase()}, ${data.steps_passed}/${data.steps_total} steps, staging api ${before.api_commit || 'unread'}, site ${before.site_commit || 'unread'}`);
  }

  onError(error) {
    // A load or config error (a spec that does not parse, a missing row). The
    // first line names the file; the rest can be long, so it is left out.
    const first = redact(String((error && error.message) || error)).split('\n')[0].slice(0, 300);
    console.log(`Walk error: ${first}`);
  }

  printsToStdio() {
    return true;
  }
}

module.exports = WalkReporter;
