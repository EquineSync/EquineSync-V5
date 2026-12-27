// WALK_EVIDENCE_KEY=... node open-evidence.js <evidence.sealed> <out-dir>
//
// Opens a downloaded artifact's sealed evidence into <out-dir>/screenshots and
// <out-dir>/private. Pass the key in the environment, read straight from where
// it is stored, never typed on the command line or printed.
'use strict';

const fs = require('fs');
const path = require('path');
const { open } = require('./lib/sealed');

const [sealedFile, outDir] = process.argv.slice(2);
if (!sealedFile || !outDir) {
  console.error('usage: node open-evidence.js <evidence.sealed> <out-dir>');
  process.exit(2);
}
try {
  const files = open(fs.readFileSync(sealedFile), process.env.WALK_EVIDENCE_KEY || '');
  for (const f of files) {
    fs.mkdirSync(path.join(outDir, f.folder), { recursive: true });
    fs.writeFileSync(path.join(outDir, f.folder, f.name), f.data);
  }
  console.log(`Opened ${files.length} file(s) into ${outDir}.`);
} catch (error) {
  console.error(error.message);
  process.exit(1);
}
