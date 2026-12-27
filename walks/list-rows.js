// Prints the walk job's matrix for GitHub Actions: `matrix={"include":[...]}`.
//
// ROWS is "all" or a comma-separated list of row ids from rows.json. Only ids
// listed in rows.json on this commit can be walked, so a dispatch input can
// pick rows but never name a file, a person or a place.
'use strict';

const { ROW_ID, loadRegistry } = require('./lib/registry');

function selectRows(input, registry) {
  const text = String(input || '').trim();
  if (!/^[A-Za-z0-9 ,-]{1,2000}$/.test(text)) throw new Error('ROWS must be "all" or row ids separated by commas');
  if (text.toLowerCase() === 'all') return registry;
  const wanted = [...new Set(text.split(',').map((s) => s.trim().toUpperCase()).filter(Boolean))];
  if (!wanted.length) throw new Error('ROWS names no row');
  const byId = new Map(registry.map((r) => [r.row, r]));
  const unknown = wanted.filter((id) => !ROW_ID.test(id) || !byId.has(id));
  if (unknown.length) throw new Error(`not in rows.json: ${unknown.join(', ')}`);
  return wanted.map((id) => byId.get(id));
}

function main() {
  const rows = selectRows(process.env.ROWS || 'all', loadRegistry());
  if (!rows.length) throw new Error('rows.json lists no rows');
  const matrix = { include: rows.map((r) => ({ row: r.row, person: r.person })) };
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
