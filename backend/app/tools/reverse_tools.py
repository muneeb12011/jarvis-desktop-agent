"""Reverse engineering tools (REVERSE.md). All of them only read; nothing is patched or sent."""

from __future__ import annotations

from .. import reverse
from . import ToolResult, tool

_USE = (" For the user's own software and software they use for their work (get their data out, automate or connect "
        "it, check what it does). Never for cracking, licence/activation/DRM bypass or other people's private data.")


def _run(fn, *a, **k) -> ToolResult:
    try:
        return ToolResult(fn(*a, **k))
    except (FileNotFoundError, ValueError) as e:
        return ToolResult(str(e), ok=False)
    except Exception as e:  # odd files must never crash a turn
        return ToolResult(f"Couldn't read it: {type(e).__name__}: {str(e)[:200]}", ok=False)


@tool(
    "re_inspect",
    "Reverse engineer a program (.exe/.dll), an installed app's folder, or any unknown file: what it's built with "
    "(.NET, Delphi, VB6, Electron, Python, Java, FoxPro, Access...), version and signer, what it can do (internet, "
    "database, registry, keyboard hooks, other programs' memory), .NET screens/classes/actions and the SQL and "
    "connection strings in its code, installers and packers, its data files and settings, where it keeps data "
    "(AppData, ProgramData, registry), and the structure of unknown binary files." + _USE,
    {"path": {"type": "string", "description": "file or folder, e.g. C:\\Program Files\\Busy\\busy.exe"}},
    ["path"],
    category="reverse",
    parallel_safe=True,
)
def re_inspect(path: str) -> ToolResult:
    return _run(reverse.inspect, path)


@tool(
    "re_strings",
    "The readable text hidden inside any file or program, sorted: web addresses, API paths, SQL, connection "
    "strings, registry keys, file paths, emails, messages. search = words to find; kind = one of those groups. "
    "Passwords and keys are hidden." + _USE,
    {"path": {"type": "string"}, "search": {"type": "string"}, "kind": {"type": "string"}},
    ["path"],
    category="reverse",
    parallel_safe=True,
)
def re_strings(path: str, search: str = "", kind: str = "") -> ToolResult:
    return _run(reverse.strings, path, search=search, kind=kind)


@tool(
    "re_data",
    "Open an app's own data or settings file read-only: SQLite (.db/.sqlite), dBase/FoxPro (.dbf), Access "
    "(.mdb/.accdb), JSON, XML/.config, INI. Without table: its tables and columns with row counts. With table: "
    "the first rows (for .dbf, table = words to find in rows). Password-like columns are hidden. To copy the data "
    "into Excel afterwards use excel_build." + _USE,
    {"path": {"type": "string"}, "table": {"type": "string"}, "limit": {"type": "integer"}},
    ["path"],
    category="reverse",
    parallel_safe=True,
)
def re_data(path: str, table: str = "", limit: int = 20) -> ToolResult:
    return _run(reverse.data, path, table=table, limit=limit)


@tool(
    "re_unpack",
    "Take a program or package apart into a folder under Zuvo's data (the original is untouched): Electron apps "
    "(app.asar or the app folder), PyInstaller .exe, .jar/.apk/.msix/.nupkg/zip/tar, .NET programs back to C# when "
    "ILSpy (ilspycmd) is installed, installers and anything else via 7-Zip when installed. Then lists its "
    "servers, window<->back-end messages and packages; read the code with code_overview/code_search." + _USE,
    {"path": {"type": "string"}},
    ["path"],
    category="reverse",
)
def re_unpack(path: str) -> ToolResult:
    return _run(reverse.unpack, path)


@tool(
    "re_api",
    "Learn a website's hidden API by watching Zuvo's own Chrome tab while the user uses the site: action start "
    "(site = its domain, optional url to open), then the user works in the site (web_show), then action stop "
    "writes the map: each endpoint with method, path, query and body fields, the shape of its answers, status and "
    "how it signs in (secrets hidden). action maps lists saved maps or shows one (site); status shows progress. "
    "Only reads traffic; sends nothing." + _USE,
    {"action": {"type": "string", "enum": ["start", "stop", "status", "maps"]},
     "site": {"type": "string"}, "url": {"type": "string"}},
    ["action"],
    category="reverse",
)
def re_api(action: str, site: str = "", url: str = "") -> ToolResult:
    a = (action or "").lower()
    if a == "start":
        return _run(reverse.api_start, site=site, url=url)
    if a == "stop":
        return _run(reverse.api_stop)
    if a == "status":
        return _run(reverse.api_status)
    return _run(reverse.api_maps, site=site)
