import { fitWithin, preparePhoto, stripMetadata, PHOTO_NOT_DRAWN, PHOTO_UNREADABLE } from "./photoPrepare";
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

test("stripMetadata stops at the start of scan and keeps every byte after it as it is", () => {
  // After the scan header: a stuffed 0xFF 0x00, a restart marker, then an APP1 marker. A copy the browser drew has
  // nothing after its one scan but coded data and the end marker; a block found there is left for the server, which
  // walks every scan and refuses it.
  const coded = [0xff, 0xda, 0x00, 0x04, 0x01, 0x02, 0xff, 0x00, 0x11, 0xff, 0xd0, 0x22, 0xff, 0xe1, 0x00, 0x04, 0x33, 0x44, 0xff, 0xd9];
  const bytes = Uint8Array.from([...SOI, ...APP0, ...EXIF, ...coded]);
  expect(Array.from(stripMetadata(bytes))).toEqual([...SOI, ...APP0, ...coded]);
});

test("stripMetadata walks fill bytes and markers without a length as the server does", () => {
  // Fill bytes (0xFF) may come before any marker; RSTn and TEM carry no length.
  const bytes = Uint8Array.from([...SOI, 0xff, ...EXIF, 0xff, 0xff, ...APP0, 0xff, 0xd0, 0xff, 0x01, ...QUANT, 0xff, ...IPTC, ...SCAN]);
  expect(Array.from(stripMetadata(bytes))).toEqual([...SOI, ...APP0, 0xff, 0xd0, 0xff, 0x01, ...QUANT, ...SCAN]);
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

test("a picture this browser cannot open says so, in the words the design gives", async () => {
  expect(PHOTO_UNREADABLE).toBe("This browser cannot open this photo. Choose a JPEG or PNG, or save the photo as a JPEG first.");
  await expect(preparePhoto({}, { decode: async () => { throw new Error("decode"); } }))
    .rejects.toMatchObject({ photoProblem: PHOTO_UNREADABLE });
  await expect(preparePhoto({}, { decode: async () => ({ width: 0, height: 0 }), encode: async () => blobOf(10) }))
    .rejects.toMatchObject({ photoProblem: PHOTO_UNREADABLE });
});

test("preparePhoto never enlarges a small picture", async () => {
  const drawnFor = async (width, height) => {
    const drawn = [];
    const encode = async (source, w, h) => { drawn.push([w, h]); return blobOf(100); };
    await preparePhoto({}, { decode: async () => ({ width, height }), encode });
    return drawn;
  };
  expect(await drawnFor(800, 600)).toEqual([[800, 600], [640, 480]]);
  expect(await drawnFor(500, 375)).toEqual([[500, 375], [500, 375]]);
});

test("a copy this browser cannot encode says so, not that the file is too large", async () => {
  await expect(preparePhoto({}, { decode: async () => ({ width: 2000, height: 1500 }), encode: async () => null }))
    .rejects.toMatchObject({ photoProblem: PHOTO_NOT_DRAWN });
});

test("D5: the picture is opened the way the camera held it, so a phone photo is drawn upright", async () => {
  const close = jest.fn();
  const had = global.createImageBitmap;
  global.createImageBitmap = jest.fn(async () => ({ width: 3024, height: 4032, close }));
  try {
    const drawn = [];
    const file = new File(["x"], "phone.jpg", { type: "image/jpeg" });
    await preparePhoto(file, { encode: async (source, w, h) => { drawn.push([w, h]); return blobOf(100); } });
    expect(global.createImageBitmap).toHaveBeenCalledWith(file, { imageOrientation: "from-image" });
    expect(drawn).toEqual([[1200, 1600], [480, 640]]);
    expect(close).toHaveBeenCalled();
  } finally {
    global.createImageBitmap = had;
  }
});
