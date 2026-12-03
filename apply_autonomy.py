"""Wire Settings > Check everything into the HUD: renderer.ts hook, index.html script tag, style.css block.
Run from the screen-agent folder. Safe to run twice."""
from pathlib import Path

root = Path(__file__).resolve().parent
src = root / "frontend" / "src"

r = src / "renderer.ts"
t = r.read_text("utf-8")
hook = "  ckHandle(m); // Settings > Check everything (checkup-ui.ts)\n"
anchor = "  officeHandle(m); // the speed meter and Settings > Office & sales (office-ui.ts)\n"
if hook not in t:
    assert anchor in t, "renderer.ts anchor not found"
    t = t.replace(anchor, anchor + hook, 1)
    r.write_text(t, "utf-8", newline="")
    print("renderer.ts: hook added")

h = src / "index.html"
t = h.read_text("utf-8")
tag = '  <script src="checkup-ui.js"></script>\n'
anchor = '  <script src="renderer.js"></script>\n'
if tag not in t:
    assert anchor in t, "index.html anchor not found"
    t = t.replace(anchor, tag + anchor, 1)
    h.write_text(t, "utf-8", newline="")
    print("index.html: script added")

c = src / "style.css"
t = c.read_text("utf-8")
block = (root / "ck.css").read_text("utf-8")
if "Settings > Check everything (checkup-ui.ts)" not in t:
    c.write_text(t.rstrip("\n") + "\n\n" + block, "utf-8", newline="")
    print("style.css: block added")
print("done")
