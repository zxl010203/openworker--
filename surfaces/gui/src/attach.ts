import type { Attachment } from "./types";

const MAX_BYTES = 10 * 1024 * 1024; // skip files larger than ~10MB
const MAX_ARCHIVE_BYTES = 30 * 1024 * 1024; // zip: the server extracts it (30MB decoded cap)
const TEXT_RE =
  /\.(txt|md|markdown|csv|tsv|json|ya?ml|log|ini|toml|py|js|ts|tsx|jsx|rs|go|java|c|h|cpp|sh|html?|css|sql|xml)$/i;

// Read a File into an Attachment (image/PDF/archive → data URL, text → inline text). Returns
// null for unsupported types or oversized files. Shared by the composer and the session
// start panel.
export const isPdfFile = (file: File) =>
  file.type === "application/pdf" || /\.pdf$/i.test(file.name);

// P2 2026-12-10: zip archives — the server extracts them into the session workspace and
// the model gets a file listing, so dragging a project zip works end to end.
export const isArchiveFile = (file: File) =>
  file.type === "application/zip" || file.type === "application/x-zip-compressed" || /\.zip$/i.test(file.name);

export function readFile(file: File): Promise<Attachment | null> {
  const isImage = file.type.startsWith("image/");
  const isPdf = isPdfFile(file);
  const isArchive = isArchiveFile(file);
  const isText = !isPdf && !isArchive && (file.type.startsWith("text/") || TEXT_RE.test(file.name));
  const cap = isArchive ? MAX_ARCHIVE_BYTES : MAX_BYTES;
  if ((!isImage && !isPdf && !isText && !isArchive) || file.size > cap) return Promise.resolve(null);
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onerror = () => resolve(null);
    reader.onload = () => {
      // Archives: normalize the data-URL prefix. The browser builds it from file.type,
      // which on Windows is often empty or "application/x-zip-compressed" for .zip —
      // the server only accepts data:application/zip;base64, so rewrite it.
      const base64 = String(reader.result).split(",", 2)[1] || "";
      resolve(
        isImage
          ? { kind: "image", name: file.name || "image", mime: file.type, data_url: String(reader.result) }
          : isPdf
            ? { kind: "pdf", name: file.name || "file.pdf", mime: "application/pdf", data_url: String(reader.result) }
            : isArchive
              ? { kind: "archive", name: file.name || "archive.zip", mime: "application/zip", data_url: "data:application/zip;base64," + base64 }
              : { kind: "text", name: file.name || "file.txt", mime: file.type, text: String(reader.result) },
      );
    };
    if (isImage || isPdf || isArchive) reader.readAsDataURL(file);
    else reader.readAsText(file);
  });
}
