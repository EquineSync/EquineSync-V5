import { fitWithin, preparePhoto, stripMetadata, PHOTO_UNREADABLE } from "./photoPrepare";
import { PHOTO_LIMITS, PHOTO_TOO_LARGE } from "./photoLimits";

// FU-HLC-01: the two copies are drawn on the device; nothing the camera wrote travels with them.
const segment = (marker, payload) => [0xff, marker, ((payload.length + 2) >> 8) & 0xff, (payload.length + 2) & 0xff, ...payload];
const SOI = [0xff, 0xd8];
const SCAN = [0xff, 0xda, 0x00, 0x04, 0x01, 0x02, 0x11, 0x22, 0x33, 0xff, 0xd9];
const APP0 = segment(0xe0, [0x4a, 0x46, 0x49, 0x46, 0x00]);
const EXIF = segment(0xe1, [0x45, 0x78, 0x69, 0x66, 0x00, 0x00, 0x09]);
const IPTC = segment(0xed, [0x50, 0x68, 0x6f]);
const ICC = segment(0xe2, [0x49, 0x43, 0x43]);
const QUANT = segment(0xdb, [0x00, 0x01, 0x02]);

test("fitWithin keeps the shape, fits the long edge and never enlarges", () => {
  expect(fitWithin(4000, 3000, 1600)).toEqual({ width: 1600, height: 1200 });
  expect(fitWithin(3000, 4000, 640)).toEqual({ width: 480, height: 640 });
  expect(fitWithin(800, 600, 1600)).toEqual({ width: 800, height: 600 });
  expect(fitWithin(5000, 1, 640)).toEqual({ width: 640, height: 1 });
});

test("stripMetadata drops the EXIF, XMP and IPTC blocks and keeps everything else in order", () => {
  const bytes = Uint8Array.from([...SOI, ...APP0, ...EXIF, ...ICC, ...IPTC, ...QUANT, ...SCAN]);
  expect(Array.from(stripMetadata(bytes))).toEqual([...SOI, ...APP0, ...ICC, ...QUANT, ...SCAN]);
});

test("stripMetadata leaves bytes it cannot walk as they are, for the server to refuse", () => {
  const notJpeg = Uint8Array.from([0x89, 0x50, 0x4e, 0x47]);
  expect(stripMetadata(notJpeg)).toBe(notJpeg);
  const cut = Uint8Array.from([...SOI, 0xff, 0xe1, 0x00, 0x40, 0x01]);
  expect(stripMetadata(cut)).toBe(cut);
});

const readBlob = (blob) => new Promise((resolve, reject) => {
  const reader = new FileReader();
  reader.onload = () => resolve(new Uint8Array(reader.result));
  reader.onerror = () => reject(reader.error);
  reader.readAsArrayBuffer(blob);
});
const blobOf = (size) => ({ arrayBuffer: async () => Uint8Array.from([...SOI, ...EXIF, ...new Array(size).fill(0x10), 0xff, 0xd9]).buffer });

test("preparePhoto draws a display copy and a thumbnail within their edges, as JPEGs without EXIF", async () => {
  const drawn = [];
  const encode = async (source, width, height, quality) => { drawn.push({ width, height, quality }); return blobOf(1000); };
  const close = jest.fn();
  const copies = await preparePhoto({}, { decode: async () => ({ width: 4032, height: 3024, close }), encode });
  expect(drawn).toEqual([{ width: 1600, height: 1200, quality: 0.85 }, { width: 640, height: 480, quality: 0.85 }]);
  expect(copies.display).toMatchObject({ width: 1600, height: 1200 });
  expect(copies.thumb).toMatchObject({ width: 640, height: 480 });
  expect(copies.display.blob.type).toBe("image/jpeg");
  const kept = await readBlob(copies.display.blob);
  expect(Array.from(kept.slice(0, 4))).toEqual([0xff, 0xd8, 0x10, 0x10]);
  expect(close).toHaveBeenCalled();
});

test("preparePhoto steps the quality down until a copy fits its size, and says so when none does", async () => {
  const qualities = [];
  const shrinking = async (source, width, height, quality) => {
    qualities.push(quality);
    return blobOf(width > 700 && quality > 0.6 ? PHOTO_LIMITS.displayMaxBytes : 100);
  };
  const copies = await preparePhoto({}, { decode: async () => ({ width: 2000, height: 1500 }), encode: shrinking });
  expect(qualities).toEqual([0.85, 0.75, 0.65, 0.55, 0.85]);
  expect(copies.display.blob.size).toBeLessThanOrEqual(PHOTO_LIMITS.displayMaxBytes);

  const huge = async () => blobOf(PHOTO_LIMITS.displayMaxBytes);
  await expect(preparePhoto({}, { decode: async () => ({ width: 2000, height: 1500 }), encode: huge }))
    .rejects.toMatchObject({ photoProblem: PHOTO_TOO_LARGE });
});

test("a picture this browser cannot open says so", async () => {
  await expect(preparePhoto({}, { decode: async () => { throw new Error("decode"); } }))
    .rejects.toMatchObject({ photoProblem: PHOTO_UNREADABLE });
  await expect(preparePhoto({}, { decode: async () => ({ width: 0, height: 0 }), encode: async () => blobOf(10) }))
    .rejects.toMatchObject({ photoProblem: PHOTO_UNREADABLE });
});
