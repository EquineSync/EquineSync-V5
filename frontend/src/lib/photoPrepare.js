// FU-HLC-01: a chosen picture is drawn afresh as two JPEG copies, the display copy and the thumbnail, so nothing the
// camera wrote (where it was taken, the device) travels with it. The server checks the same: it refuses a copy with
// an EXIF, XMP or IPTC block. Some browsers write a small EXIF block of their own when they encode, so those blocks
// are taken out of the encoded bytes here too.
import { PHOTO_LIMITS, PHOTO_TOO_LARGE } from "./photoLimits";

export const PHOTO_UNREADABLE = "This browser cannot open this photo. Choose a JPEG or PNG, or save the photo as a JPEG first.";
export const PHOTO_NOT_DRAWN = "This photo could not be prepared on this device. Choose another photo.";
const QUALITIES = [0.85, 0.75, 0.65, 0.55, 0.45];
// APP1 (EXIF, XMP) and APP13 (IPTC): the blocks that describe the picture.
const DROPPED = new Set([0xe1, 0xed]);

const problem = (message) => Object.assign(new Error(message), { photoProblem: message });

/** The size that fits within ``edge`` on the long side, never larger than the picture. */
export function fitWithin(width, height, edge) {
  const scale = Math.min(1, edge / Math.max(width, height));
  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

/** A JPEG's bytes without its APP1 and APP13 segments, walked as the server walks them: fill bytes (0xFF) may come
 *  before a marker, and RSTn and TEM carry no length. Bytes that are not a JPEG this can walk come back as given:
 *  the server refuses those. */
export function stripMetadata(bytes) {
  if (bytes.length < 4 || bytes[0] !== 0xff || bytes[1] !== 0xd8) return bytes;
  const kept = [bytes.subarray(0, 2)];
  let i = 2;
  while (i < bytes.length && bytes[i] === 0xff) {
    let at = i + 1;
    while (at < bytes.length && bytes[at] === 0xff) at += 1;   // fill bytes are dropped with the marker they precede
    if (at >= bytes.length) return bytes;
    const marker = bytes[at];
    if (marker === 0xda || marker === 0xd9) break;     // start of scan (the rest is the picture), or end of image
    if (marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) {
      kept.push(bytes.subarray(at - 1, at + 1));
      i = at + 1;
      continue;
    }
    if (at + 3 > bytes.length) return bytes;
    const length = (bytes[at + 1] << 8) | bytes[at + 2];
    if (length < 2 || at + 1 + length > bytes.length) return bytes;
    if (!DROPPED.has(marker)) kept.push(bytes.subarray(at - 1, at + 1 + length));
    i = at + 1 + length;
  }
  kept.push(bytes.subarray(i));
  const out = new Uint8Array(kept.reduce((n, part) => n + part.length, 0));
  let at = 0;
  kept.forEach((part) => { out.set(part, at); at += part.length; });
  return out;
}

const bytesOf = (blob) => (typeof blob.arrayBuffer === "function"
  ? blob.arrayBuffer().then((buffer) => new Uint8Array(buffer))
  : new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(new Uint8Array(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsArrayBuffer(blob);
  }));

async function decodeImage(file) {
  if (typeof createImageBitmap === "function") {
    try { return await createImageBitmap(file, { imageOrientation: "from-image" }); } catch (_) { /* below */ }
  }
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    await new Promise((resolve, reject) => { image.onload = resolve; image.onerror = reject; image.src = url; });
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

function drawJpeg(source, width, height, quality) {
  const canvas = document.createElement("canvas");
  canvas.width = width;
  canvas.height = height;
  const context = canvas.getContext("2d");
  context.fillStyle = "#ffffff";                    // a transparent picture becomes white, not black
  context.fillRect(0, 0, width, height);
  context.imageSmoothingQuality = "high";
  context.drawImage(source, 0, 0, width, height);
  return new Promise((resolve) => canvas.toBlob(resolve, "image/jpeg", quality));
}

async function copyOf(source, size, maxBytes, encode) {
  for (const quality of QUALITIES) {
    const encoded = await encode(source, size.width, size.height, quality);
    if (!encoded) throw problem(PHOTO_NOT_DRAWN);     // the browser could not encode the drawing at all
    const blob = new Blob([stripMetadata(await bytesOf(encoded))], { type: "image/jpeg" });
    if (blob.size > 0 && blob.size <= maxBytes) return { blob, width: size.width, height: size.height };
  }
  throw problem(PHOTO_TOO_LARGE);
}

/** The two copies of ``file``: ``{display, thumb}``, each ``{blob, width, height}``. Throws an Error whose
 *  ``photoProblem`` is the sentence to show. */
export async function preparePhoto(file, { decode = decodeImage, encode = drawJpeg } = {}) {
  let source;
  try {
    source = await decode(file);
  } catch (_) {
    throw problem(PHOTO_UNREADABLE);
  }
  try {
    const width = source.naturalWidth || source.width;
    const height = source.naturalHeight || source.height;
    if (!(width > 0 && height > 0)) throw problem(PHOTO_UNREADABLE);
    const display = await copyOf(source, fitWithin(width, height, PHOTO_LIMITS.displayEdge), PHOTO_LIMITS.displayMaxBytes, encode);
    const thumb = await copyOf(source, fitWithin(width, height, PHOTO_LIMITS.thumbEdge), PHOTO_LIMITS.thumbMaxBytes, encode);
    return { display, thumb };
  } finally {
    if (source && typeof source.close === "function") source.close();
  }
}
