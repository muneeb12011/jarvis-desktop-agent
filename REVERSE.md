# Reverse engineering in Zuvo

Zuvo can look inside programs, app folders, data files and websites, and explain how they work. Everything is read-only: the original files are never changed and nothing is sent anywhere. Passwords and keys it finds stay hidden.

It's meant for your own software and the software you use for work. Use it to get your data out of old programs, to automate or connect them, and to check what a program does before you trust it. Zuvo says no to cracking, keygens, licence or activation bypass, DRM, cheats and other people's private data.

## What to say

| You say | Zuvo does |
|---|---|
| "What is this program?" (give it the .exe or the app's folder) | `re_inspect`: what it's built with (.NET, Delphi, VB6, FoxPro, Access, Electron, Python, Java, Qt...), its version and signer, and what it can do (internet, database, registry, keyboard hooks, reading other programs' memory). For a .NET program it also lists screens, business classes, actions, SQL and connection strings. It spots installers and packers, finds data and settings files, and shows where the app keeps data (AppData, ProgramData, registry). |
| "Where does Busy keep its data?" / "get my data out of the old billing software" | `re_inspect` on the app's folder, then `re_data` on the data file. It reads SQLite, FoxPro/dBase .dbf, Access (needs Microsoft's free Access Database Engine), JSON, XML/.config and INI. Then `excel_build` turns the data into an Excel file. |
| "What's hidden in this file?" | `re_strings`: web addresses, API paths, SQL, connection strings, registry keys, paths and messages. |
| "Take this app apart" | `re_unpack` into `DATA_DIR/reverse/unpacked/`. It handles Electron app.asar, PyInstaller .exe, .jar/.apk/.msix/.nupkg/zip/tar files, .NET back to C# (if `ilspycmd` is installed), and installers and anything else through 7-Zip (if installed). It lists the app's servers and its window-to-back-end messages. Read the code with `code_overview`. |
| "Learn the API of portal.example.com" | `re_api start`. Use the site in Zuvo's Chrome window (`web_show`), then say "stop". Zuvo writes a map to `DATA_DIR/reverse/api/<site>.md`: each endpoint with its method, path, query and body fields, the shape of its answers, and how it signs in (secrets hidden). |

Reports are saved in `DATA_DIR/reverse/reports/`.

## Optional free helpers
- 7-Zip (7-zip.org): opens installers (NSIS, Inno Setup, MSI) and most archives.
- ILSpy command line: `dotnet tool install -g ilspycmd`. Turns .NET programs back into C# source.
- Microsoft Access Database Engine 2016 Redistributable plus `pip install pyodbc`: reads .mdb/.accdb files.

## Files
- backend/app/reverse.py, backend/app/tools/reverse_tools.py, backend/tests/test_reverse.py (12 tests)
- apply_reverse.py wires these in:
  - the tools list
  - the "reverse" tool group and its keywords
  - the re_* output marked as outside content
  - the prompt rule "- REVERSE ENGINEERING:"
- Backup: backend/logs/claude-reverse-backup.tgz
