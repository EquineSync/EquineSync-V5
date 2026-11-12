// FF-31-R012: the client refuses what the server would, in the server's words.
import { documentFileProblem, documentFileType, documentUploadHint, fileTypeLabel, formatFileSize, storedFileFacts } from "./uploadLimits";

const file = (type, size) => ({ type, size, name: "f" });

test("the hint names the types and the limit", () => {
  expect(documentUploadHint).toBe("PDF, JPEG or PNG, up to 20 MB");
});

test("a PDF, JPEG or PNG within the limit passes", () => {
  for (const type of ["application/pdf", "image/jpeg", "image/png"]) expect(documentFileProblem(file(type, 1024))).toBeNull();
  expect(documentFileProblem(file("application/pdf", 20 * 1024 * 1024))).toBeNull();
  expect(documentFileProblem(null)).toBeNull();
});

test("another type, an empty file or one over the limit says what to do", () => {
  expect(documentFileProblem(file("image/webp", 10))).toBe("This file type is not accepted here. Use a PDF, JPEG or PNG file.");
  expect(documentFileProblem(file("", 10))).toBe("This file type is not accepted here. Use a PDF, JPEG or PNG file.");
  expect(documentFileProblem(file("application/pdf", 0))).toBe("This file is empty. Choose the file again.");
  expect(documentFileProblem(file("application/pdf", 20 * 1024 * 1024 + 1))).toBe("This file is 20.1 MB; files here can be up to 20 MB.");
});

test("a file with no browser type takes the type its name says, when a caller asks", () => {
  expect(documentFileType({ type: "", name: "Signed Lease.PDF" })).toBe("application/pdf");
  expect(documentFileType({ type: "", name: "scan.jpg" })).toBe("image/jpeg");
  expect(documentFileType({ type: "", name: "scan" })).toBe("");
  expect(documentFileType({ type: "image/png", name: "x.pdf" })).toBe("image/png");
  const untyped = { type: "", name: "lease.pdf", size: 10 };
  expect(documentFileProblem(untyped)).toBe("This file type is not accepted here. Use a PDF, JPEG or PNG file.");
  expect(documentFileProblem(untyped, documentFileType(untyped))).toBeNull();
});

test("FF-31-R004: stored facts read as a person would say them", () => {
  expect(fileTypeLabel("application/pdf")).toBe("PDF");
  expect(fileTypeLabel("image/jpeg; charset=binary")).toBe("JPEG");
  expect(fileTypeLabel("image/heic")).toBe("HEIC");
  expect(fileTypeLabel("text/csv")).toBe("text/csv");
  expect(fileTypeLabel(null)).toBeNull();
  expect(formatFileSize(512)).toBe("512 bytes");
  expect(formatFileSize(2048)).toBe("2 KB");
  expect(formatFileSize(1572864)).toBe("1.5 MB");
  expect(formatFileSize(0)).toBeNull();
  expect(formatFileSize(undefined)).toBeNull();
  expect(storedFileFacts({ filename: "a.pdf", mime_type: "application/pdf", byte_size: 2048 })).toBe("a.pdf · PDF · 2 KB");
  expect(storedFileFacts({ filename: "a.pdf" })).toBe("a.pdf");
  expect(storedFileFacts({})).toBe("");
});
