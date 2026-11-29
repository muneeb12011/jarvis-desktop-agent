"""Applying for jobs and pitching clients with your own CV and portfolio (appkit.py).

application_kit  what to send for a post (CV, portfolio or both) and which CV; finds your CV files the first time
save_application_item  keep a CV file or portfolio link (only when you say so)
attach_file      fill the file picker a site opened (after Zuvo clicked its Upload/Attach button) with one of your CVs

Safety: attach_file only works when a Windows file picker is in front, so it can't type a path anywhere else. A
file that isn't one of your saved CVs always needs a hard yes, so a web page can't talk Zuvo into uploading some
other file from your PC. The policy engine treats it as sending something out.
"""

from __future__ import annotations

import time
from pathlib import Path

from .. import appkit
from ..autonomy import HardConfirm
from . import ToolResult, tool

DIALOG_CLASS = "#32770"  # the Windows Open / File Upload dialog


@tool(
    "application_kit",
    "Before applying to a job or offering your work to a client: pass the post text. Says whether to send the CV, the "
    "portfolio link or both, and which CV fits best (it learns from which ones got replies). If no CV is saved yet it "
    "lists the CV/resume files it found on this PC so you can ask the user which to use.",
    {"post": {"type": "string", "description": "The job or client post text (title, description)."}},
    [],
    category="leads",
)
def application_kit(post: str = "") -> ToolResult:
    items = appkit.load()
    if not items:
        found = appkit.discover()
        if not found:
            return ToolResult("No CV or portfolio saved, and no file named CV/resume/portfolio found in Documents, "
                              "Downloads or Desktop. Ask the user for their CV file and portfolio link "
                              "(save_application_item). Until then, don't say a CV was sent.")
        return ToolResult("No CV saved yet. Found these files: " + "; ".join(found)
                          + ". Ask the user which one(s) to use and their portfolio link, then call save_application_item.")
    if not post.strip():
        return ToolResult("Saved: " + "; ".join(f"[{i['id']}] {i['kind']} '{i['label']}' {i['path'] or i['url']}"
                                                f" ({i['wins']} replies / {i['uses']} uses)" for i in appkit.public()))
    c = appkit.choose(post)
    lines = [f"Send: {c['send']} ({c['why']})."]
    if c["cv"]:
        lines.append(f"CV: '{c['cv']['label']}' {c['cv']['path']}" + (f" ({c['cv']['why']})" if c["cv"]["why"] else "")
                     + ". To upload it: click the site's upload/attach button, then attach_file with this path.")
    if c["portfolio"]:
        p = c["portfolio"]
        lines.append(f"Portfolio: '{p['label']}' {p['url'] or p['path']}" + (" (put the link in the message)" if p["url"] else ""))
    if c["missing"]:
        lines.append("Missing: " + ", ".join(c["missing"]) + ". Ask the user for it; don't pretend it was sent.")
    return ToolResult("\n".join(lines))


@tool(
    "save_application_item",
    "Keep one of the user's CV/resume files (a PDF or Word path) or their portfolio link, so applications use it. "
    "Only for files or links the user named or confirmed.",
    {"path_or_url": {"type": "string"}, "label": {"type": "string", "description": "e.g. 'Full-stack CV', 'AI/ML CV'"},
     "remove_id": {"type": "string"}},
    [],
    category="leads",
    mutates=True,
)
def save_application_item(path_or_url: str = "", label: str = "", remove_id: str = "") -> ToolResult:
    if remove_id:
        return ToolResult("Removed." if appkit.remove(remove_id) else "Nothing with that id.")
    v = (path_or_url or "").strip()
    try:
        it = appkit.add_link(v, label) if v.lower().startswith(("http://", "https://")) else appkit.add_file(v, label)
    except ValueError as e:
        return ToolResult(f"Not saved: {e}.", ok=False)
    return ToolResult(f"Saved {it['kind']} '{it['label']}' [{it['id']}].")


def _attach_confirm(args: dict):
    path = str(args.get("path", ""))
    it = appkit.allowed_file(path)
    if it:
        return f"Attach your CV '{it['label']}' ({Path(path).name}) in the file picker?"
    return HardConfirm(f"Upload this file from your PC to the website?\n{path}\n(It isn't one of your saved CVs.)")


@tool(
    "attach_file",
    "Fill the Windows file picker that a website opened (after you clicked its Upload / Attach CV button) with a file "
    "path and confirm it. Use with a CV path from application_kit.",
    {"path": {"type": "string"}, "lead_id": {"type": "integer"}},
    ["path"],
    category="leads",
    ui_thread=True,
    mutates=True,
    confirm=_attach_confirm,
)
def attach_file(path: str, lead_id: int = 0) -> ToolResult:
    from .. import actuator, winapi

    p = Path(str(path).strip().strip('"')).expanduser()
    if not p.is_file():
        return ToolResult(f"Not attached: there's no file at {p}.", ok=False)
    fg = winapi.foreground()
    if not fg or winapi.class_name(fg.hwnd) != DIALOG_CLASS:
        return ToolResult("Not attached: no file picker is open. Click the site's Upload / Attach button first "
                          "(then the Open window appears), and call attach_file again.", ok=False)
    picker = fg.hwnd
    actuator.hotkey(["alt", "n"])  # the "File name" box
    time.sleep(0.15)
    actuator.hotkey(["ctrl", "a"])
    actuator.type_text(str(p.resolve()))
    time.sleep(0.15)
    actuator.hotkey(["enter"])
    for _ in range(20):
        time.sleep(0.15)
        now = winapi.foreground()
        if not now or now.hwnd != picker:
            break
    else:
        return ToolResult("The file picker is still open: Windows didn't accept the path. Look at the screen; it may "
                          "show an error (file not found, or a type the site doesn't take).", ok=False)
    it = appkit.allowed_file(str(p))
    if it:
        appkit.record_use(it["id"], lead_id or None)
    return ToolResult(f"Attached {p.name}. The file picker closed. Check the page shows the file name before you "
                      "submit; some sites need a moment to upload it.")
