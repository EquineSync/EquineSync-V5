// The sealed evidence file: a row's screenshots and private failure notes,
// gzipped and encrypted with a passphrase (WALK_EVIDENCE_KEY), so a public
// artifact holds nothing a page showed.
//
// Format ESWALK1: "ESWALK1\n", a 16-byte salt, a 12-byte nonce, a 16-byte
// tag, then AES-256-GCM ciphertext. The key is PBKDF2-SHA256 of the
// passphrase, 600,000 rounds. The plaintext is gzipped JSON:
// {"files": [{"folder", "name", "data" (base64)}]}.
'use strict';

const crypto = require('crypto');
const zlib = require('zlib');

const MAGIC = Buffer.from('ESWALK1\n');
const ROUNDS = 600_000;
const FOLDERS = ['screenshots', 'private'];
const NAME = /^[A-Za-z0-9][A-Za-z0-9._-]{0,120}$/;
const MIN_KEY = 20;
const TAG = 16;
const HEADER = 8 + 16 + 12 + TAG;

function keyFrom(passphrase, salt) {
  return crypto.pbkdf2Sync(passphrase, salt, ROUNDS, 32, 'sha256');
}

function seal(files, passphrase) {
  if (!passphrase || passphrase.length < MIN_KEY) throw new Error(`the evidence key must be at least ${MIN_KEY} characters`);
  for (const f of files) {
    if (!FOLDERS.includes(f.folder) || !NAME.test(f.name)) throw new Error('an evidence file has an unexpected name');
  }
  const plain = zlib.gzipSync(Buffer.from(JSON.stringify({
    files: files.map((f) => ({ folder: f.folder, name: f.name, data: f.data.toString('base64') })),
  })));
  const salt = crypto.randomBytes(16);
  const nonce = crypto.randomBytes(12);
  const cipher = crypto.createCipheriv('aes-256-gcm', keyFrom(passphrase, salt), nonce, { authTagLength: TAG });
  const body = Buffer.concat([cipher.update(plain), cipher.final()]);
  return Buffer.concat([MAGIC, salt, nonce, cipher.getAuthTag(), body]);
}

function open(sealed, passphrase) {
  if (!sealed.subarray(0, MAGIC.length).equals(MAGIC)) throw new Error('not a sealed walk evidence file');
  // A file too short to hold the whole header (a cut tag above all) is refused
  // before decrypting: the tag length is fixed, never read from the file.
  if (sealed.length <= HEADER) throw new Error('the evidence key does not open this file, or the file was changed');
  let at = MAGIC.length;
  const salt = sealed.subarray(at, at += 16);
  const nonce = sealed.subarray(at, at += 12);
  const tag = sealed.subarray(at, at += TAG);
  const decipher = crypto.createDecipheriv('aes-256-gcm', keyFrom(passphrase || '', salt), nonce, { authTagLength: TAG });
  decipher.setAuthTag(tag);
  let plain;
  try {
    plain = Buffer.concat([decipher.update(sealed.subarray(at)), decipher.final()]);
  } catch (_) {
    throw new Error('the evidence key does not open this file, or the file was changed');
  }
  const data = JSON.parse(zlib.gunzipSync(plain).toString('utf8'));
  return data.files.map((f) => {
    if (!FOLDERS.includes(f.folder) || !NAME.test(f.name)) throw new Error('a sealed file has an unexpected name');
    return { folder: f.folder, name: f.name, data: Buffer.from(f.data, 'base64') };
  });
}

module.exports = { seal, open, FOLDERS, MIN_KEY, FORMAT: 'ESWALK1 aes-256-gcm, pbkdf2-sha256 600000 rounds' };
