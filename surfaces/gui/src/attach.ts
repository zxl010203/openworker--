import type { Attachment } from "./types";

const MAX_BYTES = 10 * 1024 * 1024; // skip files larger than ~10MB
const MAX_ARCHIVE_BYTES = 30 * 1024 * 1024; // zip: the server extracts it (30MB decoded cap)
const MAX_TABLE_BYTES = 20 * 1024 * 1024; // xlsx: the server parses it (20MB decoded cap)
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

// P2 2026-12-11: xlsx tables — the server parses the workbook into a text table and
// saves the original into the workspace. (.csv already rides as plain text.)
export const isTableFile = (file: File) =>
  file.type === "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet" || /\.xlsx$/i.test(file.name);

export function readFile(file: File): Promise<Attachment | null> {
  const isImage = file.type.startsWith("image/");
  const isPdf = isPdfFile(file);
  const isArchive = isArchiveFile(file);
  const isTable = isTableFile(file);
  const isText = !isPdf && !isArchive && !isTable && (file.type.startsWith("text/") || TEXT_RE.test(file.name));
  const cap = isArchive ? MAX_ARCHIVE_BYTES : isTable ? MAX_TABLE_BYTES : MAX_BYTES;
  if ((!isImage && !isPdf && !isText && !isArchive && !isTable) || file.size > cap) return Promise.resolve(null);
  return new Promise((resolve) => {
    const reader = new FileReader();
    reader.onerror = () => resolve(null);
    reader.onload = () => {
      // Archives: normalize the data-URL prefix. The browser builds it from file.type,
      // which on Windows is often empty or "application/x-zip-compressed" for .zip —
      // the server only accepts data:application/zip;base64, so rewrite it. Tables get
      // the same treatment (Windows .xlsx mimes vary across browsers).
      const base64 = String(reader.result).split(",", 2)[1] || "";
      resolve(
        isImage
          ? { kind: "image", name: file.name || "image", mime: file.type, data_url: String(reader.result) }
          : isPdf
            ? { kind: "pdf", name: file.name || "file.pdf", mime: "application/pdf", data_url: String(reader.result) }
            : isArchive
              ? { kind: "archive", name: file.name || "archive.zip", mime: "application/zip", data_url: "data:application/zip;base64," + base64 }
              : isTable
                ? { kind: "table", name: file.name || "table.xlsx", mime: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", data_url: "data:application/vnd.openxmlformats-officedocument.spreadsheetml.sheet;base64," + base64 }
                : { kind: "text", name: file.name || "file.txt", mime: file.type, text: String(reader.result) },
      );
    };
    if (isImage || isPdf || isArchive || isTable) reader.readAsDataURL(file);
    else reader.readAsText(file);
  });
}

// -- folder drag & drop (P2 2026-12-11) ----------------------------------------------

const MAX_FOLDER_FILES = 500; // mirrors the server's zip-entry cap
const MAX_FOLDER_TOTAL = 256 * 1024 * 1024; // mirrors the server's zip-uncompressed cap
const MAX_FOLDER_FILE = 64 * 1024 * 1024; // per-file cap inside a dropped folder

export interface FolderCollect {
  files: { file: File; path: string }[];
  oversize: string[]; // names skipped: single file over 64MB
  truncatedFiles: boolean; // hit the 500-file cap
  truncatedBytes: boolean; // hit the 256MB total cap
}

/** Walk dropped items (files AND folders, recursively) into a flat file list.
 * MUST be called synchronously from the drop handler — `webkitGetAsEntry()` is
 * only valid inside the event, before any await. Caps mirror the zip guards;
 * everything over a cap is skipped visibly (the caller shows the notices). */
export async function collectDroppedEntries(items: DataTransferItemList): Promise<FolderCollect> {
  const roots: FileSystemEntry[] = [];
  for (const item of Array.from(items)) {
    const entry = (item as DataTransferItem & { webkitGetAsEntry?: () => FileSystemEntry | null })
      .webkitGetAsEntry?.();
    if (entry) roots.push(entry);
  }
  const out: FolderCollect = { files: [], oversize: [], truncatedFiles: false, truncatedBytes: false };
  if (!roots.length) return out;
  let total = 0;

  // Older TS dom libs omit readEntries from FileSystemDirectoryEntry — extend locally.
  type DirReader = FileSystemDirectoryEntry & {
    readEntries: (ok: (batch: FileSystemEntry[]) => void, err?: () => void) => void;
  };

  const readDir = (dir: FileSystemDirectoryEntry): Promise<FileSystemEntry[]> =>
    new Promise((resolve) => {
      const all: FileSystemEntry[] = [];
      const reader = dir as DirReader;
      const step = () =>
        reader.readEntries(
          (batch) => {
            if (!batch.length) return resolve(all);
            all.push(...batch);
            step();
          },
          () => resolve(all), // unreadable dir → contribute what we got
        );
      step();
    });

  const walk = async (entry: FileSystemEntry, path: string): Promise<void> => {
    if (out.files.length >= MAX_FOLDER_FILES) {
      out.truncatedFiles = true;
      return;
    }
    if (entry.isFile) {
      const file = await new Promise<File | null>((res) =>
        (entry as FileSystemFileEntry).file(res, () => res(null)),
      );
      if (!file) return;
      if (file.size > MAX_FOLDER_FILE) {
        out.oversize.push(path || file.name);
        return;
      }
      if (total + file.size > MAX_FOLDER_TOTAL) {
        out.truncatedBytes = true;
        return;
      }
      total += file.size;
      out.files.push({ file, path });
    } else if (entry.isDirectory) {
      const children = await readDir(entry as FileSystemDirectoryEntry);
      for (const child of children) {
        await walk(child, path ? `${path}/${child.name}` : child.name);
        if (out.files.length >= MAX_FOLDER_FILES) {
          out.truncatedFiles = true;
          break;
        }
      }
    }
  };

  for (const root of roots) await walk(root, root.name);
  return out;
}
