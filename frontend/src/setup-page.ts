/**
 * The first-run "installing" screen.
 *
 * It is shown while bootstrap.ps1 downloads a private Python, Zuvo's packages and the speech model (a few
 * minutes, once). Instead of a bare progress bar it shows the same person you will talk to, who says hello and
 * tells you what is happening: the steps, ticked off as they finish, a bar that keeps moving, and a plain
 * message if something goes wrong. The page is one self-contained string (it is loaded as a data: URL), and the
 * person is drawn by stage.js, inlined, so there is one drawing of him and not two.
 *
 * The window calls update({ step, n, total }), update({ log }), update({ fail: true, step }) and update({ done }).
 */

export function buildSetupPage(stageJs: string): string {
  const figure = stageJs
    ? `<script>var reduceMotion=false,state='speaking',levels={mic:0,voice:0,tone:.5},tint={r:212,g:255,b:63,energy:0};\n${stageJs.replace(/<\/script/gi, "<\\/script")}</script>`
    : "";
  return `<!DOCTYPE html><html><head><meta charset="utf-8"><title>Setting up Zuvo</title>
<link href="https://fonts.googleapis.com/css2?family=Geist:wght@400;500;600;700&display=swap" rel="stylesheet">
<style>
  :root{--cream:#f3f5ef;--haze:#9ea397;--amber:#d4ff3f;--ink:#07080a;--line:rgba(255,255,255,.12)}
  *{box-sizing:border-box}
  html,body{margin:0;height:100%;background:var(--ink);color:var(--cream);overflow:hidden;
    font:14px "Geist","Segoe UI","Noto Naskh Arabic",sans-serif;-webkit-app-region:drag;user-select:none}
  main{display:grid;grid-template-columns:270px 1fr;height:100%;
    background:radial-gradient(70% 80% at 20% 45%,rgba(212,255,63,.14),transparent 70%),radial-gradient(60% 60% at 100% 0%,rgba(62,224,192,.07),transparent 70%),linear-gradient(#101215,#07080a)}
  #who{position:relative;display:grid;place-items:center;padding:10px 0 0}
  #who canvas{width:260px;height:200px}
  #brand{position:absolute;top:18px;left:22px;display:flex;align-items:center;gap:8px;font:600 13px "Geist",sans-serif;letter-spacing:-.01em;color:var(--cream)}
  #brand svg{width:26px;height:21px}
  #talk{padding:38px 36px 22px 10px;display:flex;flex-direction:column;min-width:0}
  h1{margin:0 0 6px;font:700 27px/1.2 "Geist",sans-serif;letter-spacing:-.035em}
  #sub{margin:0;color:var(--haze);line-height:1.5;min-height:3em;font:400 14.5px/1.5 "Geist",sans-serif}
  ol{list-style:none;margin:22px 0 0;padding:0;display:grid;gap:9px}
  li{display:flex;gap:10px;align-items:center;color:var(--haze);font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  li i{flex:none;width:18px;height:18px;border-radius:50%;border:1.5px solid var(--line);display:grid;place-items:center;font-size:10px;font-style:normal;font-weight:700}
  li.done{color:var(--cream)}li.done i{background:var(--amber);border-color:var(--amber);color:#0b0d06}
  li.now{color:var(--cream)}li.now i{border-color:var(--amber);border-top-color:transparent;animation:spin .9s linear infinite}
  @keyframes spin{to{transform:rotate(360deg)}}
  @keyframes sheen{from{transform:translateX(-100%)}to{transform:translateX(400%)}}
  .bar{position:relative;height:6px;margin:24px 0 9px;border-radius:6px;background:rgba(255,255,255,.07);overflow:hidden}
  .bar b{position:relative;display:block;height:100%;width:3%;background:linear-gradient(90deg,#9df03a,#d4ff3f);border-radius:6px;transition:width .5s ease;box-shadow:0 0 14px rgba(212,255,63,.45);overflow:hidden}
  .bar b:after{content:"";position:absolute;inset:0;width:30%;background:linear-gradient(90deg,transparent,rgba(255,255,255,.55),transparent);animation:sheen 1.8s ease-in-out infinite}
  #meta{display:flex;justify-content:space-between;font-size:12px;color:var(--haze);font-variant-numeric:tabular-nums}
  #log{margin-top:auto;padding:9px 11px;border:1px solid var(--line);border-radius:9px;background:rgba(0,0,0,.25);font:11px "Cascadia Code",Consolas,monospace;color:rgba(158,163,151,.85);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
  #log:empty{display:none}
  body.fail h1{color:#ff8fa3}body.fail .bar b{background:#ff5c7a;box-shadow:none}body.fail .bar b:after{display:none}body.fail li.now i{animation:none;border-color:#ff5c7a}
</style></head><body><main>
  <div id="who"><div id="brand"><svg viewBox="56 96 400 320" aria-hidden="true"><defs>
  <radialGradient id="jvCore" cx=".36" cy=".32" r=".75"><stop offset="0" stop-color="#f6ffd0"/><stop offset=".45" stop-color="#d4ff3f"/><stop offset="1" stop-color="#7fae12"/></radialGradient>
  <radialGradient id="jvHalo"><stop offset="0" stop-color="#d4ff3f" stop-opacity=".5"/><stop offset="1" stop-color="#d4ff3f" stop-opacity="0"/></radialGradient>
</defs>
<circle cx="256" cy="256" r="150" fill="url(#jvHalo)"/>
<g transform="translate(256 256) rotate(-24)">
  <path d="M-178 0 A178 64 0 0 1 178 0" fill="none" stroke="#d4ff3f" stroke-opacity=".55" stroke-width="20" stroke-linecap="round"/>
</g>
<circle cx="256" cy="256" r="74" fill="url(#jvCore)"/>
<g transform="translate(256 256) rotate(-24)">
  <path d="M178 0 A178 64 0 0 1 -178 0" fill="none" stroke="#07080a" stroke-width="40"/>
  <path d="M178 0 A178 64 0 0 1 -178 0" fill="none" stroke="#d4ff3f" stroke-width="20" stroke-linecap="round"/>
  <circle cx="-118" cy="48" r="17" fill="#f6ffd0"/>
</g>
</svg>Zuvo</div><canvas id="face" width="520" height="400"></canvas></div>
  <section id="talk">
    <h1 id="head"></h1>
    <p id="sub"></p>
    <ol id="steps"></ol>
    <div class="bar"><b id="bar"></b></div>
    <div id="meta"><span id="count">Starting…</span><span id="eta">Usually 3 to 6 minutes. Needs the internet.</span></div>
    <div id="log"></div>
  </section>
</main>${figure}<script>
(function () {
  var $ = function (id) { return document.getElementById(id); };
  var steps = [], total = 0, cur = 0, stepStart = performance.now(), finished = false, failed = false;
  var mood = "speaking", mouth = 0, smile = 0.3, concern = 0, blinkAt = 2200, blinkT = -1;

  // He says hello, one letter at a time, with his mouth moving while he does.
  var hello = "Hi, I'm Zuvo.";
  var line = "Give me a few minutes. I'm setting myself up on this computer, and I only have to do it once.";
  var typed = 0, typedSub = 0;
  var typer = setInterval(function () {
    if (typed < hello.length) typed++; else if (typedSub < line.length) typedSub++; else { clearInterval(typer); mood = "thinking"; }
    $("head").textContent = hello.slice(0, typed);
    if (!finished && !failed) $("sub").textContent = line.slice(0, typedSub);
  }, 32);

  function render() {
    var ol = $("steps");
    ol.textContent = "";
    for (var i = 1; i <= total; i++) {
      var li = document.createElement("li");
      var done = finished || i < cur;
      li.className = done ? "done" : i === cur ? "now" : "";
      var mark = document.createElement("i");
      mark.textContent = done ? "\\u2713" : "";
      var text = document.createElement("span");
      text.textContent = steps[i - 1] || "\\u2026";
      li.appendChild(mark); li.appendChild(text); ol.appendChild(li);
    }
    $("count").textContent = finished ? "Done" : total ? "Step " + Math.min(cur, total) + " of " + total : "Starting\\u2026";
  }

  window.update = function (s) {
    if (s.log) $("log").textContent = s.log;
    if (s.fail) {
      failed = true; mood = "idle"; concern = 1; document.body.className = "fail";
      $("head").textContent = "That didn't work.";
      $("sub").textContent = (s.step || "Setup stopped.") + " Starting Zuvo again tries once more. It needs the internet.";
      $("eta").textContent = "Details: %APPDATA%\\\\Jarvis\\\\logs\\\\install.log";
      render(); return;
    }
    if (s.done || s.step === "Ready.") {
      finished = true; mood = "speaking"; smile = 0.7; $("bar").style.width = "100%";
      $("head").textContent = "All set.";
      $("sub").textContent = "I'm ready when you are.";
      $("eta").textContent = ""; render();
      setTimeout(function () { mood = "idle"; }, 1400); return;
    }
    if (s.step !== undefined) {
      if (s.n !== cur) stepStart = performance.now();
      steps[s.n - 1] = s.step; cur = s.n; total = s.total; render();
    }
  };

  function frame(now) {
    var talking = typed < hello.length || typedSub < line.length || (finished && mood === "speaking");
    if (typeof stageDrawBot === "function") {
      state = failed ? "error" : talking ? "speaking" : finished ? "idle" : "thinking";
      levels.voice = talking ? 0.3 + 0.3 * Math.abs(Math.sin(now / 90)) : 0;
      stageDrawBot($("face"), now / 1000, false);
    } else if (typeof stageDrawPerson === "function") {
      mouth += ((talking ? 0.25 + 0.3 * Math.abs(Math.sin(now / 90)) : 0) - mouth) * 0.4;
      stageDrawPerson($("face"), now / 1000, { mood: mood, mouth: mouth, tone: 0.5, smile: smile, concern: concern,
        lookX: Math.sin(now / 1900) * 0.5, lookY: mood === "thinking" ? -0.5 : 0, lid: 0 });
    }
    // The bar creeps through the current step, so a long download never looks frozen.
    if (total && !finished && !failed) {
      var creep = Math.min(0.9, (performance.now() - stepStart) / 90000);
      $("bar").style.width = Math.max(3, Math.round(100 * ((Math.max(1, cur) - 1 + creep) / total))) + "%";
    }
    requestAnimationFrame(frame);
  }
  requestAnimationFrame(frame);
  render();
})();
</script></body></html>`;
}
