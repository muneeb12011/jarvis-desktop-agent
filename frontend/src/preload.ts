/**
 * The only bridge between the sandboxed HUD page and Electron.
 */

import { contextBridge, ipcRenderer, webUtils } from "electron";

contextBridge.exposeInMainWorld("hud", {
  config: (): Promise<{ token: string; backend: string }> => ipcRenderer.invoke("hud:config"),
  setLayout: (l: "panel" | "mini") => ipcRenderer.invoke("hud:setLayout", l),
  hide: () => ipcRenderer.send("hud:hide"),
  show: () => ipcRenderer.send("hud:show"),
  notify: (title: string, body: string) => ipcRenderer.send("hud:notify", title, body),
  openConfig: (which: "integrations" | "plugins") => ipcRenderer.send("hud:openConfig", which),
  openExternal: (url: string) => ipcRenderer.send("hud:openExternal", url),
  onLayout: (cb: (l: "panel" | "mini") => void) => ipcRenderer.on("hud:layout", (_e, l) => cb(l)),
  onListen: (cb: () => void) => ipcRenderer.on("hud:listen", () => cb()),
  onStop: (cb: () => void) => ipcRenderer.on("hud:stop", () => cb()),
  onTextAction: (cb: () => void) => ipcRenderer.on("hud:textAction", () => cb()),
  onDictate: (cb: () => void) => ipcRenderer.on("hud:dictate", () => cb()),
  // Files and folders for Zuvo: the backend runs on this PC, so the HUD hands over paths, not bytes.
  pathForFile: (f: File): string => {
    try {
      return webUtils.getPathForFile(f) || "";
    } catch {
      return "";
    }
  },
  pickPaths: (kind: "files" | "folder"): Promise<string[]> => ipcRenderer.invoke("hud:pickPaths", kind),
});
