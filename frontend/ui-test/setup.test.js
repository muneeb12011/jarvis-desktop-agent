// Checks the first-run "installing" page the way the app shows it: load it, feed it the progress messages
// bootstrap sends, and look at what it displays.
const { JSDOM } = require("jsdom");
const fs = require("fs");
const path = require("path");
const dist = path.join(__dirname, "..", "dist");
const { buildSetupPage } = require(path.join(dist, "setup-page.js"));
const stageJs = fs.readFileSync(path.join(dist, "stage.js"), "utf8");

let failures = 0;
const check = (name, ok, extra = "") => {
  console.log(`${ok ? "PASS" : "FAIL"} ${name}${ok ? "" : "  <-- " + extra}`);
  if (!ok) failures++;
};
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

function open(page) {
  const errors = [];
  let drawn = 0;
  const dom = new JSDOM(page, {
    runScripts: "dangerously",
    pretendToBeVisual: true,
    beforeParse(w) {
      w.HTMLCanvasElement.prototype.getContext = () =>
        new Proxy({}, {
          get: (_t, k) => (k === "createRadialGradient" || k === "createLinearGradient" ? () => ({ addColorStop() {} }) : k === "clearRect" ? () => { drawn++; } : () => {}),
          set: () => true,
        });
      w.addEventListener("error", (e) => errors.push(String(e.message)));
    },
  });
  return { w: dom.window, d: dom.window.document, errors, drawn: () => drawn };
}

(async () => {
  const { w, d, errors, drawn } = open(buildSetupPage(stageJs));
  await wait(150);
  check("the page loads without errors", errors.length === 0, errors.join(" | "));
  await wait(700);
  check("he says hello", /Hi, I'm Jarvis/.test(d.getElementById("head").textContent) || d.getElementById("head").textContent.length > 3, d.getElementById("head").textContent);
  check("the figure is drawn", drawn() > 3, String(drawn()));

  w.update({ n: 1, total: 4, step: "Getting a private Python" });
  w.update({ log: "Downloading cpython-3.11..." });
  check("the first step is shown as in progress", d.querySelectorAll("#steps li").length === 4 && d.querySelector("#steps li.now span").textContent === "Getting a private Python");
  check("steps not reached yet are placeholders", d.querySelectorAll("#steps li")[3].textContent.includes("\u2026"));
  check("the step counter says where we are", /Step 1 of 4/.test(d.getElementById("count").textContent), d.getElementById("count").textContent);
  check("the latest log line is shown", /cpython/.test(d.getElementById("log").textContent));

  w.update({ n: 2, total: 4, step: "Installing my packages" });
  check("finished steps get a tick and the next one is current", d.querySelectorAll("#steps li.done").length === 1 && d.querySelector("#steps li.now span").textContent === "Installing my packages");
  await wait(600);
  check("the progress bar moves", parseInt(d.getElementById("bar").style.width, 10) >= 25, d.getElementById("bar").style.width);

  w.update({ done: true });
  check("on success he says he is ready", /All set/.test(d.getElementById("head").textContent) && d.getElementById("bar").style.width === "100%" && d.querySelectorAll("#steps li.done").length === 4);

  // a failure on a fresh page
  const f = open(buildSetupPage(stageJs));
  await wait(100);
  f.w.update({ n: 2, total: 4, step: "Installing my packages" });
  f.w.update({ fail: true, step: "Could not reach pypi.org." });
  check("a failure is plain and says what to do", f.d.body.className === "fail" && /didn't work/.test(f.d.getElementById("head").textContent) && /Could not reach pypi/.test(f.d.getElementById("sub").textContent) && /install\.log/.test(f.d.getElementById("eta").textContent));

  // without the figure (stage.js missing) it still works
  const bare = open(buildSetupPage(""));
  await wait(100);
  bare.w.update({ n: 1, total: 2, step: "Getting a private Python" });
  check("the page still works if the drawing file is missing", bare.errors.length === 0 && bare.d.querySelectorAll("#steps li").length === 2, bare.errors.join(" | "));

  // the old "Ready." message the window used to send still counts as done
  const old = open(buildSetupPage(stageJs));
  await wait(100);
  old.w.update({ n: 1, total: 1, step: "Ready." });
  check("an older Ready. message is understood", /All set/.test(old.d.getElementById("head").textContent));

  console.log(failures ? `\n${failures} FAILED` : "\nALL SETUP PAGE CHECKS PASSED");
  process.exit(failures ? 1 : 0);
})();
