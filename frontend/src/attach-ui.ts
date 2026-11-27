/**
 * Sending him pictures, files and folders.
 *
 * Pictures: attach with the paperclip, paste (Ctrl+V) or drag a picture into the window. Up to four. Each one is shrunk
 * here (longest side 1600 px, JPEG) so a phone photo does not turn into a 15 MB message, and shown as a small
 * thumbnail above the chat box until you send. The picture goes to the model along with your words, and stays
 * available for follow-ups ("now the next row").
 *
 * Files and folders (documents, code, a whole project): drag them in, pick files with the paperclip, or a folder
 * with the folder button. The backend runs on this PC, so only their paths are sent (up to 20); Zuvo reads them
 * where they are, and a code folder is indexed so he understands the project.
 *
 * Plain script like brains.ts: no import/export, every top-level name starts with `attach`. It uses these
 * renderer.ts globals at call time: el, addMsg.
 */

const ATTACH_MAX = 4;
const ATTACH_MAX_SIDE = 1600;
const ATTACH_MAX_CHARS = 2_800_000; // under the 3,000,000 the backend accepts

const ATTACH_MAX_FILES = 20;
const attachItems: string[] = []; // base64 JPEG, no "data:" prefix
const attachFiles: string[] = []; // local paths of files and folders

interface AttachBridge {
  pathForFile?: (f: File) => string;
  pickPaths?: (kind: "files" | "folder") => Promise<string[]>;
}
function attachBridge(): AttachBridge {
  return ((window as unknown as { hud?: AttachBridge }).hud ?? {}) as AttachBridge;
}

function attachPeekFiles(): string[] {
  return attachFiles.slice();
}

/** Add local file or folder paths. Returns how many were added. */
function attachAddPaths(paths: string[]): number {
  let added = 0;
  for (const raw of paths) {
    const p = String(raw || "").trim();
    if (!p || attachFiles.includes(p)) continue;
    if (attachFiles.length >= ATTACH_MAX_FILES) {
      addMsg("notice", `I can take up to ${ATTACH_MAX_FILES} files or folders at a time.`);
      break;
    }
    attachFiles.push(p);
    added++;
  }
  attachRender();
  return added;
}

function attachBaseName(p: string): string {
  const parts = p.replace(/[\\/]+$/, "").split(/[\\/]/);
  return parts[parts.length - 1] || p;
}

function attachShowSentFiles(paths: string[]) {
  const last = document.getElementById("stream")?.lastElementChild;
  if (!last || !paths.length) return;
  const row = document.createElement("div");
  row.className = "msg-files";
  for (const p of paths) {
    const chip = document.createElement("span");
    chip.textContent = `📎 ${attachBaseName(p)}`;
    chip.title = p;
    row.appendChild(chip);
  }
  last.appendChild(row);
}

function attachStrip(): HTMLElement | null {
  return document.getElementById("attachStrip");
}

function attachPeek(): string[] {
  return attachItems.slice();
}

function attachClear() {
  attachItems.length = 0;
  attachFiles.length = 0;
  attachRender();
}

/** Add an already-encoded picture. Returns false when the four slots are full. */
function attachPush(b64: string): boolean {
  if (attachItems.length >= ATTACH_MAX) {
    addMsg("notice", `I can take up to ${ATTACH_MAX} pictures at a time.`);
    return false;
  }
  attachItems.push(b64);
  attachRender();
  return true;
}

function attachRemove(index: number) {
  attachItems.splice(index, 1);
  attachRender();
}

function attachRender() {
  const strip = attachStrip();
  if (!strip) return;
  strip.textContent = "";
  attachItems.forEach((b64, i) => {
    const cell = document.createElement("div");
    cell.className = "attach-thumb";
    const img = document.createElement("img");
    img.src = `data:image/jpeg;base64,${b64}`;
    img.alt = `Attached picture ${i + 1}`;
    const x = document.createElement("button");
    x.type = "button";
    x.textContent = "×";
    x.setAttribute("aria-label", `Remove picture ${i + 1}`);
    x.addEventListener("click", () => attachRemove(i));
    cell.append(img, x);
    strip.appendChild(cell);
  });
  attachFiles.forEach((p, i) => {
    const chip = document.createElement("div");
    chip.className = "attach-file";
    chip.title = p;
    const name = document.createElement("span");
    name.textContent = `📎 ${attachBaseName(p)}`;
    const x = document.createElement("button");
    x.type = "button";
    x.textContent = "×";
    x.setAttribute("aria-label", `Remove ${attachBaseName(p)}`);
    x.addEventListener("click", () => {
      attachFiles.splice(i, 1);
      attachRender();
    });
    chip.append(name, x);
    strip.appendChild(chip);
  });
  const any = attachItems.length + attachFiles.length > 0;
  strip.hidden = !any;
  document.getElementById("composer")?.classList.toggle("has-attachments", any);
}

/** Show the pictures that were just sent, under the message they belong to. */
function attachShowSent(images: string[]) {
  const last = document.getElementById("stream")?.lastElementChild;
  if (!last || !images.length) return;
  const row = document.createElement("div");
  row.className = "msg-pics";
  for (const b64 of images) {
    const img = document.createElement("img");
    img.src = `data:image/jpeg;base64,${b64}`;
    img.alt = "Picture you sent";
    row.appendChild(img);
  }
  last.appendChild(row);
}

/** Read a picture file, shrink it, and return it as base64 JPEG. */
async function attachShrink(file: Blob): Promise<string> {
  const bitmap = await createImageBitmap(file);
  let side = ATTACH_MAX_SIDE;
  let quality = 0.88;
  for (let attempt = 0; attempt < 4; attempt++) {
    const scale = Math.min(1, side / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const g = canvas.getContext("2d");
    if (!g) break;
    g.fillStyle = "#ffffff"; // transparent PNGs would otherwise turn black
    g.fillRect(0, 0, canvas.width, canvas.height);
    g.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const b64 = canvas.toDataURL("image/jpeg", quality).split(",")[1] ?? "";
    if (b64 && b64.length <= ATTACH_MAX_CHARS) return b64;
    side = Math.round(side * 0.75);
    quality = Math.max(0.6, quality - 0.1);
  }
  throw new Error("picture too large");
}

/** Pictures become pictures he can see; everything else (documents, code, folders) is handed over by path. */
async function attachAddFiles(files: ArrayLike<File>) {
  const all = Array.from(files);
  const pictures = all.filter((f) => f.type.startsWith("image/"));
  const others = all.filter((f) => !f.type.startsWith("image/"));
  if (others.length) {
    const toPath = attachBridge().pathForFile;
    const paths = toPath ? others.map((f) => toPath(f)).filter(Boolean) : [];
    if (paths.length) attachAddPaths(paths);
    else addMsg("notice", "I couldn't get where that file is on the PC. Try the folder button instead.");
  }
  if (!pictures.length) return;
  for (const file of pictures) {
    try {
      if (!attachPush(await attachShrink(file))) return;
    } catch {
      addMsg("error", `I couldn't read “${file.name || "that picture"}”. Try a JPEG or PNG.`);
    }
  }
}

document.getElementById("attachBtn")?.addEventListener("click", () => document.getElementById("attachInput")?.click());

document.getElementById("attachFolderBtn")?.addEventListener("click", async () => {
  const pick = attachBridge().pickPaths;
  if (!pick) return;
  try {
    attachAddPaths(await pick("folder"));
  } catch {
    addMsg("error", "I couldn't open the folder picker.");
  }
});

document.getElementById("attachInput")?.addEventListener("change", (e) => {
  const input = e.target as HTMLInputElement;
  if (input.files) void attachAddFiles(input.files);
  input.value = ""; // so choosing the same file again still fires
});

document.addEventListener("paste", (e) => {
  const files = Array.from(e.clipboardData?.files ?? []).filter((f) => f.type.startsWith("image/"));
  if (!files.length) return; // plain text pastes as usual
  e.preventDefault();
  void attachAddFiles(files);
});

document.addEventListener("dragover", (e) => {
  if (Array.from(e.dataTransfer?.types ?? []).includes("Files")) {
    e.preventDefault();
    document.body.classList.add("drag-pictures");
  }
});
document.addEventListener("dragleave", (e) => {
  if (!e.relatedTarget) document.body.classList.remove("drag-pictures");
});
document.addEventListener("drop", (e) => {
  document.body.classList.remove("drag-pictures");
  const files = Array.from(e.dataTransfer?.files ?? []);
  if (!files.length) return;
  e.preventDefault();
  void attachAddFiles(files);
});
