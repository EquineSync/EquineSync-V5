// Prints the walk job's matrix for GitHub Actions: `matrix={"include":[...]}`.
//
// ROWS is "all", or a comma-separated list of row ids (every person's walk of
// that row) and run ids (<row>.<PERSON>, one walk). Only walks listed in
// rows.json on this commit can run, so a dispatch input can pick walks but
// never name a file, a person or a place.
'use strict';

const { loadRegistry } = require('./lib/registry');

function selectRows(input, registry) {
  const text = String(input || '').trim();
  if (!/^[A-Za-z0-9 ,._-]{1,2000}$/.test(text)) throw new Error('ROWS must be "all" or row ids separated by commas');
  if (text.toLowerCase() === 'all') return registry;
  const wanted = [...new Set(text.split(',').map((s) => s.trim().toUpperCase()).filter(Boolean))];
  if (!wanted.length) throw new Error('ROWS names no row');
  const picked = [];
  const unknown = [];
  for (const id of wanted) {
    const matches = registry.filter((r) => r.run === id || r.row === id);
    if (!matches.length) unknown.push(id);
    for (const m of matches) if (!picked.includes(m)) picked.push(m);
  }
  if (unknown.length) throw new Error(`not in rows.json: ${unknown.join(', ')}`);
  return picked;
}

function main() {
  const rows = selectRows(process.env.ROWS || 'all', loadRegistry());
  if (!rows.length) throw new Error('rows.json lists no rows');
  const matrix = { include: rows.map((r) => ({ run: r.run, row: r.row, person: r.person })) };
  process.stdout.write(`matrix=${JSON.stringify(matrix)}\n`);
  for (const r of rows) process.stderr.write(`will walk ${r.row} as ${r.person}\n`);
}

if (require.main === module) {
  try {
    main();
  } catch (error) {
    process.stderr.write(`${error.message}\n`);
    process.exit(1);
  }
}

module.exports = { selectRows };
