// FU-HLC-01: a horse photo's two copies, drawn on this device before they are sent. The edges are the most the
// browser draws; the server accepts each copy up to its own long edge and size. Mirrors core/horse_photo.py (DISPLAY,
// THUMB, DISPLAY_DRAW_EDGE, THUMB_DRAW_EDGE) and core/media_attachments.py's TOO_LARGE sentence;
// backend/tests/test_horse_photo.py keeps the two in step.
export const PHOTO_LIMITS = {
  displayEdge: 1600,
  thumbEdge: 640,
  displayMaxEdge: 2048,
  thumbMaxEdge: 800,
  displayMaxBytes: 2097152,
  thumbMaxBytes: 409600,
};

export const PHOTO_TOO_LARGE = "This photo's file is too large to save. Choose another photo.";
