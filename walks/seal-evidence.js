// node seal-evidence.js results/<row>
//
// Seals the row's screenshots and private notes into results/<row>/evidence.sealed
// with WALK_EVIDENCE_KEY, and records that in result.json. Without the key the
// screenshots are not kept at all: they are never uploaded in the clear. On
// GitHub the unsealed copies are deleted either way.
'use strict';

const crypto = require('crypto');
const fs = require('fs');
const path = require('path');
const { seal, FOLDERS, FORMAT } = require('./lib/sealed');

function main(dir) {
  const resultFile = path.join(dir, 'result.json');
  if (!fs.existsSync(resultFile)) {
    console.log('No result file to seal evidence for.');
    return;
  }
  const result = JSON.parse(fs.readFileSync(resultFile, 'utf8'));
  const files = [];
  for (const folder of FOLDERS) {
    const where = path.join(dir, folder);
    if (!fs.existsSync(where)) continue;
    for (const name of fs.readdirSync(where).sort()) files.push({ folder, name, data: fs.readFileSync(path.join(where, name)) });
  }
  const key = process.env.WALK_EVIDENCE_KEY || '';
  if (!files.length) {
    result.sealed_evidence = { sealed: false, reason: 'the row left no screenshots or notes' };
  } else if (!key) {
    result.sealed_evidence = { sealed: false, reason: 'WALK_EVIDENCE_KEY is not set, so screenshots were not kept' };
  } else {
    try {
      const sealed = seal(files, key);
      fs.writeFileSync(path.join(dir, 'evidence.sealed'), sealed);
      result.sealed_evidence = {
        sealed: true,
        file: 'evidence.sealed',
        sha256: crypto.createHash('sha256').update(sealed).digest('hex'),
        format: FORMAT,
        files: files.map((f) => `${f.folder}/${f.name}`),
      };
    } catch (error) {
      result.sealed_evidence = { sealed: false, reason: error.message };
    }
  }
  if (process.env.GITHUB_ACTIONS) for (const folder of FOLDERS) fs.rmSync(path.join(dir, folder), { recursive: true, force: true });
  const temporary = `${resultFile}.tmp`;
  fs.writeFileSync(temporary, JSON.stringify(result, null, 2) + '\n');
  fs.renameSync(temporary, resultFile);
  const s = result.sealed_evidence;
  console.log(s.sealed ? `Sealed ${s.files.length} evidence file(s), sha256 ${s.sha256}.` : `Evidence not sealed: ${s.reason}.`);
}

main(process.argv[2] || '');
