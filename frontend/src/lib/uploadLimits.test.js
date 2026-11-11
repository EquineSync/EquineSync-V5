// FF-31-R012: the client refuses what the server would, in the server's words.
import { documentFileProblem, documentUploadHint } from "./uploadLimits";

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
