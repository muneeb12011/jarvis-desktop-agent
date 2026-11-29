/* Code signing for the Zuvo installer (LAUNCH.md). electron-builder calls this for every .exe/.dll it signs.
 *
 * Without a certificate it does nothing and the installer is built unsigned (Windows SmartScreen then warns
 * "Windows protected your PC"). Pick ONE of these before running build-installer.cmd:
 *
 *   ZUVO_CERT_NAME=<the name on your certificate>   a certificate in the Windows certificate store, a USB token,
 *                                                    or Certum SimplySign / a cloud card that shows up as one
 *   ZUVO_SIGN_CMD=<a command with {file} in it>      any signing tool: SSL.com CodeSignTool, Azure Artifact
 *                                                    Signing, jsign... e.g. CodeSignTool sign -input_file_path="{file}" ...
 *   CSC_LINK=<path to a .pfx>, CSC_KEY_PASSWORD=...  an old-style certificate file
 *
 * Every file gets an RFC 3161 timestamp, so signatures stay valid after the certificate expires.
 */
const { execFileSync, execSync } = require("child_process");
const fs = require("fs");
const path = require("path");

const TIMESTAMP = process.env.ZUVO_TIMESTAMP_URL || "http://timestamp.digicert.com";

function findSigntool() {
  if (process.env.SIGNTOOL && fs.existsSync(process.env.SIGNTOOL)) return process.env.SIGNTOOL;
  const roots = [process.env["ProgramFiles(x86)"], process.env.ProgramFiles].filter(Boolean)
    .map((p) => path.join(p, "Windows Kits", "10", "bin"));
  for (const root of roots) {
    if (!fs.existsSync(root)) continue;
    const versions = fs.readdirSync(root).filter((d) => /^10\./.test(d)).sort().reverse();
    for (const v of versions) {
      const exe = path.join(root, v, "x64", "signtool.exe");
      if (fs.existsSync(exe)) return exe;
    }
  }
  return "signtool.exe"; // on PATH, or the error below says what to install
}

exports.default = async function sign(configuration) {
  const file = configuration.path;
  const name = process.env.ZUVO_CERT_NAME;
  const cmd = process.env.ZUVO_SIGN_CMD;
  const pfx = process.env.CSC_LINK;
  if (!name && !cmd && !pfx) {
    console.log(`[sign] no certificate set: ${path.basename(file)} left unsigned`);
    return;
  }
  if (cmd) {
    execSync(cmd.split("{file}").join(file), { stdio: "inherit" });
  } else {
    const args = ["sign", "/fd", "sha256", "/tr", TIMESTAMP, "/td", "sha256"];
    if (name) args.push("/n", name);
    else args.push("/f", pfx, "/p", process.env.CSC_KEY_PASSWORD || "");
    args.push(file);
    execFileSync(findSigntool(), args, { stdio: "inherit" });
  }
  console.log(`[sign] signed ${path.basename(file)}`);
};
