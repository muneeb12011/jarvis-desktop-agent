// electron-builder afterPack hook: scan the packed app with tools/privacy_scan.py before any installer is made.
// Anything personal inside (a name, an e-mail, a home folder, a key, a database, a log) stops the build.
// This is a release requirement: there is no switch to skip it.
const { spawnSync } = require("child_process");
const fs = require("fs");
const path = require("path");

function python() {
  const root = path.resolve(__dirname, "..");
  const venv = [path.join(root, "backend", "venv", "Scripts", "python.exe"), path.join(root, "backend", "venv", "bin", "python")];
  for (const p of venv) if (fs.existsSync(p)) return [p, []];
  for (const [cmd, args] of [["py", ["-3"]], ["python", []], ["python3", []]]) {
    const r = spawnSync(cmd, [...args, "--version"], { encoding: "utf8" });
    if (r.status === 0) return [cmd, args];
  }
  return null;
}

exports.default = async function privacyGate(context) {
  const py = python();
  if (!py) throw new Error("Privacy gate: Python not found, so the build can't be checked. Install Python 3 and build again.");
  const scanner = path.resolve(__dirname, "..", "tools", "privacy_scan.py");
  const r = spawnSync(py[0], [...py[1], scanner, "--identity", "--release", context.appOutDir], { encoding: "utf8", maxBuffer: 64 << 20 });
  process.stdout.write(r.stdout || "");
  process.stderr.write(r.stderr || "");
  if (r.status !== 0) {
    throw new Error("Privacy gate: personal information found in the packed app (listed above). Fix it, then build again.");
  }
};
