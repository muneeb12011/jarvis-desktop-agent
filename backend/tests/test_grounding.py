"""Screen grounding: coordinate transforms, refusing bad clicks, calibration, and the click logs.

Property tests are seeded random (no new dependency): many resolutions, 100%-200% scale, multi-monitor layouts
with negative offsets, and windows that move or resize between the screenshot and the click."""

import json
import logging
import random
from types import SimpleNamespace

import pytest

from app import actuator, calibrate, capture, config, grounding
from app.tools import screen

RES = [(1280, 720), (1366, 768), (1600, 900), (1920, 1080), (1920, 1200), (2560, 1440), (2560, 1600), (2880, 1800),
       (3440, 1440), (3840, 2160), (1080, 1920), (1440, 2560)]
SCALES = [1.0, 1.25, 1.5, 1.75, 2.0]


@pytest.fixture(autouse=True)
def clean(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(grounding, "_window_at", lambda x, y: None)
    monkeypatch.setattr(grounding, "_window_now", lambda t: None)
    monkeypatch.setattr(calibrate, "_state", {**calibrate._state, "requested": set(), "failed": {}, "running": False})
    monkeypatch.delenv("JARVIS_CALIBRATE", raising=False)
    monkeypatch.delenv("JARVIS_CLICK_WINDOW_CHECK", raising=False)
    grounding._loaded.update(key=None, items={})
    yield
    grounding.set_desktop(None)


def frame_for(mon: grounding.Monitor) -> capture.Frame:
    w, h = mon.width, mon.height
    s = min(1.0, capture.MAX_EDGE / max(w, h))
    return capture.Frame(None, (int(w * s), int(h * s)), (w, h), (mon.left, mon.top))


def layout(rnd: random.Random) -> grounding.Desktop:
    """1-3 monitors: primary at (0,0), others left/right/above/below (negative offsets included)."""
    w, h = rnd.choice(RES)
    mons = [grounding.Monitor(1, 0, 0, w, h, rnd.choice(SCALES), True)]
    for i in range(rnd.randint(0, 2)):
        w2, h2 = rnd.choice(RES)
        side = rnd.choice(["left", "right", "above", "below"])
        b = mons[-1]
        x, y = {
            "left": (b.left - w2, b.top + rnd.randint(-300, 300)),
            "right": (b.right, b.top + rnd.randint(-300, 300)),
            "above": (b.left + rnd.randint(-300, 300), b.top - h2),
            "below": (b.left + rnd.randint(-300, 300), b.bottom),
        }[side]
        cand = grounding.Monitor(i + 2, x, y, w2, h2, rnd.choice(SCALES))
        if any(not (cand.right <= m.left or cand.left >= m.right or cand.bottom <= m.top or cand.top >= m.bottom) for m in mons):
            continue  # overlapping monitors don't exist
        mons.append(cand)
    return grounding.Desktop(tuple(mons))


# ------------------------------------------------------------------ the model's point


def test_known_bug_y960_on_a_1280x720_screenshot_never_lands_off_screen():
    """The real-log bug: y=960 on a 1280x720 screenshot. Read as a 0-1000 grid, it lands on screen; it is never
    clicked as pixel 960."""
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.5, True),)))
    f = capture.Frame(None, (1280, 720), (1920, 1080), (0, 0))
    r = grounding.resolve(500, 960, f)
    assert r.note and "0-1000 grid" in r.note
    assert 0 <= r.physical[0] < 1920 and 0 <= r.physical[1] < 1080
    assert r.physical[1] > 1000  # near the bottom, where the model meant


def test_points_outside_everything_are_refused_not_clamped():
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),)))
    f = capture.Frame(None, (1280, 720), (1920, 1080), (0, 0))
    for x, y in [(1500, 300), (-1, 10), (10, -1), (1281, 1001), (float("nan"), 5), (float("inf"), 5)]:
        with pytest.raises(grounding.OutOfBounds):
            grounding.resolve(x, y, f)


def test_property_screenshot_to_physical_round_trips_and_stays_on_its_monitor():
    rnd = random.Random(11)
    for _ in range(400):
        d = layout(rnd)
        grounding.set_desktop(d)
        for mon in d.monitors:
            f = frame_for(mon)
            for _ in range(10):
                sx, sy = rnd.randrange(f.scaled_size[0]), rnd.randrange(f.scaled_size[1])
                px, py = f.to_screen(sx, sy)
                assert mon.contains(px, py), (mon, sx, sy, px, py)
                assert d.monitor_at(px, py) == mon
                assert f.to_image(px, py) == (sx, sy)


def test_property_the_click_is_within_one_screenshot_pixel_of_what_the_model_meant():
    rnd = random.Random(12)
    for _ in range(300):
        d = layout(rnd)
        grounding.set_desktop(d)
        mon = rnd.choice(d.monitors)
        f = frame_for(mon)
        ratio = mon.width / f.scaled_size[0]
        sx, sy = rnd.uniform(0, f.scaled_size[0] - 1), rnd.uniform(0, f.scaled_size[1] - 1)
        r = grounding.resolve(sx, sy, f)
        ideal = (mon.left + (sx + 0.5) * ratio, mon.top + (sy + 0.5) * ratio)
        assert abs(r.physical[0] - ideal[0]) <= ratio and abs(r.physical[1] - ideal[1]) <= ratio
        assert r.send == r.physical  # not calibrated: nothing added


def test_property_every_model_point_is_either_on_screen_or_refused():
    rnd = random.Random(13)
    for _ in range(3000):
        d = layout(rnd)
        grounding.set_desktop(d)
        mon = rnd.choice(d.monitors)
        f = frame_for(mon)
        x, y = rnd.uniform(-200, 4000), rnd.uniform(-200, 4000)
        try:
            r = grounding.resolve(x, y, f)
        except grounding.OutOfBounds:
            continue
        assert mon.contains(*r.physical)


def test_dpi_logical_and_physical_round_trip_at_every_scale():
    rnd = random.Random(14)
    for scale in SCALES:
        mon = grounding.Monitor(2, -2560, -200, 2560, 1440, scale)
        for _ in range(200):
            lx = rnd.randint(mon.left, mon.left + int(mon.width / scale) - 1)
            ly = rnd.randint(mon.top, mon.top + int(mon.height / scale) - 1)
            px, py = grounding.logical_to_physical(lx, ly, mon)
            assert mon.contains(px, py)
            assert grounding.physical_to_logical(px, py, mon) == (lx, ly)


def test_window_fractions_round_trip_and_are_not_clamped():
    rect = (-1500, 100, -300, 900)
    for fx, fy in [(0, 0), (0.5, 0.5), (0.999, 0.999), (1.2, 0.5), (-0.1, 0.3)]:
        x, y = grounding.window_to_physical((fx, fy), rect)
        back = grounding.physical_to_window(x, y, rect)
        assert abs(back[0] - fx) < 0.002 and abs(back[1] - fy) < 0.002
    assert grounding.physical_to_window(-100, 50, rect)[0] > 1  # outside stays outside
    with pytest.raises(grounding.OutOfBounds):
        grounding.window_to_physical((0.5, 0.5), (10, 10, 10, 50))


def test_phone_tap_outside_the_screen_is_refused():
    mon = grounding.Monitor(1, -1920, 0, 1920, 1080, 1.25)
    assert grounding.monitor_fraction_to_physical(0, 0, mon) == (-1920, 0)
    assert grounding.monitor_fraction_to_physical(1, 1, mon) == (-1, 1079)
    for bad in [(1.01, 0.5), (-0.01, 0.5)]:
        with pytest.raises(grounding.OutOfBounds):
            grounding.monitor_fraction_to_physical(*bad, mon)


# ------------------------------------------------------------------ the target window


def win(hwnd=7, pid=70, title="Gmail - Chrome", rect=(100, 100, 1100, 800), minimized=False):
    return SimpleNamespace(hwnd=hwnd, pid=pid, title=title, rect=rect, minimized=minimized, name="chrome.exe", exe="")


def setup_one(monkeypatch, under=None, now=None):
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),)))
    monkeypatch.setattr(grounding, "_window_at", lambda x, y: under(x, y) if callable(under) else under)
    monkeypatch.setattr(grounding, "_window_now", lambda t: now if now is not None else win(rect=t.rect))
    return capture.Frame(None, (1920, 1080), (1920, 1080), (0, 0)), grounding.target_from(win())


def test_click_outside_the_target_window_is_refused(monkeypatch):
    f, t = setup_one(monkeypatch, under=lambda x, y: win(hwnd=9, pid=90, title="WhatsApp") if x > 1100 else win())
    assert grounding.resolve(500, 400, f, t).physical == (500, 400)
    with pytest.raises(grounding.OutOfBounds, match="outside the window you are working in.*WhatsApp"):
        grounding.resolve(1500, 400, f, t)


def test_menu_of_the_same_app_outside_its_window_is_allowed(monkeypatch):
    f, t = setup_one(monkeypatch, under=lambda x, y: win(hwnd=8, pid=70, title="") if x > 1100 else win())
    assert grounding.resolve(1150, 400, f, t).physical == (1150, 400)


def test_another_app_on_top_of_the_window_is_refused(monkeypatch):
    f, t = setup_one(monkeypatch, under=win(hwnd=9, pid=90, title="Microsoft Edge"))
    with pytest.raises(grounding.OutOfBounds, match="Edge.*on top"):
        grounding.resolve(500, 400, f, t)


def test_click_on_zuvos_own_window_is_refused(monkeypatch):
    from app import winapi

    hud = SimpleNamespace(hwnd=3, pid=30, title="Zuvo", rect=(0, 0, 400, 300), minimized=False, name="Jarvis.exe", exe="")
    f, _ = setup_one(monkeypatch, under=hud)
    monkeypatch.setattr(winapi, "is_jarvis", lambda i: i is hud)
    with pytest.raises(grounding.OutOfBounds, match="Zuvo's own window"):
        grounding.resolve(50, 50, f, None)


def test_window_check_can_be_switched_off_but_screen_bounds_cannot(monkeypatch):
    f, t = setup_one(monkeypatch, under=win(hwnd=9, pid=90, title="WhatsApp"))
    monkeypatch.setenv("JARVIS_CLICK_WINDOW_CHECK", "off")
    assert grounding.resolve(1500, 400, f, t).physical == (1500, 400)
    f2 = capture.Frame(None, (1920, 1080), (1920, 1080), (1000, 0))  # a screenshot of a monitor that isn't there
    with pytest.raises(grounding.OutOfBounds, match="off every screen"):
        grounding.resolve(1500, 400, f2, t)


def test_property_window_moves_are_followed_and_resizes_refused(monkeypatch):
    rnd = random.Random(15)
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, -1920, 0, 1920, 1080, 1.0), grounding.Monitor(2, 0, 0, 2560, 1440, 1.5, True))))
    f = capture.Frame(None, (1280, 720), (2560, 1440), (0, 0))
    for _ in range(500):
        left, top = rnd.randint(0, 1200), rnd.randint(0, 600)
        w, h = rnd.randint(400, 1300), rnd.randint(300, 800)
        rect = (left, top, left + w, top + h)
        t = grounding.target_from(win(rect=rect))
        dx, dy = rnd.randint(-300, 300), rnd.randint(-300, 300)
        resized = rnd.random() < 0.3
        now_rect = (left + dx, top + dy, left + dx + w + (50 if resized else 0), top + dy + h)
        monkeypatch.setattr(grounding, "_window_now", lambda t_, r=now_rect: win(rect=r))
        monkeypatch.setattr(grounding, "_window_at", lambda x, y: win())
        sx, sy = rnd.uniform(0, 1279), rnd.uniform(0, 719)
        px, py = f.to_screen(sx, sy)
        try:
            r = grounding.resolve(sx, sy, f, t)
        except grounding.OutOfBounds as e:
            assert resized or not grounding.Desktop(grounding.desktop().monitors).contains(px + dx, py + dy) or "changed size" in str(e)
            continue
        assert not resized
        if grounding.inside(px, py, rect):
            assert r.physical == (px + dx, py + dy)  # followed the window
            assert "moved" in r.note


def test_a_closed_window_refuses_the_click(monkeypatch):
    f, t = setup_one(monkeypatch)
    monkeypatch.setattr(grounding, "_window_now", lambda t_: win(rect=(0, 0, 0, 0)))
    with pytest.raises(grounding.OutOfBounds, match="gone or minimized"):
        grounding.resolve(500, 400, f, t)


# ------------------------------------------------------------------ calibration


def test_fit_recovers_a_known_offset_and_scale():
    true = [(100, 100), (900, 120), (500, 400), (120, 700), (880, 690)]
    mapped = [(x * 0.98 + 7, y * 1.01 - 4) for x, y in true]
    landed = [(x + 3, y - 2) for x, y in true]
    cal = grounding.fit("fp", list(zip(mapped, true)), list(zip(true, landed)))
    assert cal.ok and cal.residual < 0.6
    for m, t in zip(mapped, true):
        got = cal.capture(*m)
        assert abs(got[0] - t[0]) <= 1 and abs(got[1] - t[1]) <= 1
    sx, sy = cal.to_send(500, 400)
    assert (sx + 3, sy - 2) == (500, 400)  # sent there, it lands on the target


def test_implausible_fits_are_stored_but_not_used():
    true = [(100, 100), (900, 120), (500, 400), (120, 700)]
    wild = grounding.fit("fp", [((x * 1.6, y), (x, y)) for x, y in true], [((x, y), (x, y)) for x, y in true])
    assert not wild.ok and "scale" in wild.note
    noisy = grounding.fit("fp", [((x + random.Random(i).randint(-30, 30), y), (x, y)) for i, (x, y) in enumerate(true)], [((x, y), (x, y)) for x, y in true])
    assert not noisy.ok and "disagree" in noisy.note
    few = grounding.fit("fp", [((1, 1), (1, 1))], [((1, 1), (1, 1))])
    assert not few.ok
    assert wild.capture(500, 500) == (500, 500) and wild.to_send(500, 500) == (500, 500)


def test_calibration_is_per_screen_setup_and_survives_a_damaged_file(tmp_path):
    d1 = grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.5, True),))
    d2 = grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.25, True),))  # same size, other scale
    assert d1.fingerprint() != d2.fingerprint()
    true = [(100, 100), (900, 120), (500, 400), (120, 700)]
    cal = grounding.fit(d1.fingerprint(), [((x, y), (x + 5, y)) for x, y in true], [((x, y), (x, y)) for x, y in true])
    grounding.save(cal)
    assert grounding.current(d1).ok and grounding.current(d2) is None
    (tmp_path / "calibration.json").write_text("{not json", encoding="utf-8")
    assert grounding.current(d1) is None
    (tmp_path / "calibration.json").write_text(json.dumps({"items": [{"fingerprint": d1.fingerprint(), "input_x": {"a": 0, "b": 0}}]}))
    assert grounding.current(d1).ok is False  # a zero scale would divide by zero: refused


def test_a_calibrated_click_is_corrected_and_a_new_setup_asks_for_a_measurement(monkeypatch):
    d = grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.5, True),))
    grounding.set_desktop(d)
    true = [(100, 100), (900, 120), (500, 400), (120, 700)]
    grounding.save(grounding.fit(d.fingerprint(), [((x, y), (x + 4, y + 2)) for x, y in true], [((x, y), (x - 3, y)) for x, y in true]))
    f = capture.Frame(None, (1920, 1080), (1920, 1080), (0, 0))
    r = grounding.resolve(500, 400, f)
    assert r.calibrated and r.physical == (504, 402) and r.send == (507, 402)
    d2 = grounding.Desktop((grounding.Monitor(1, 0, 0, 2560, 1440, 1.0, True),))
    grounding.set_desktop(d2)
    monkeypatch.setattr("sys.platform", "win32")
    r2 = grounding.resolve(500, 400, capture.Frame(None, (1280, 720), (2560, 1440), (0, 0)))
    assert not r2.calibrated and d2.fingerprint() in calibrate._state["requested"]


def test_calibrate_off_means_plain_maths_and_no_requests(monkeypatch):
    d = grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),))
    grounding.set_desktop(d)
    true = [(100, 100), (900, 120), (500, 400), (120, 700)]
    grounding.save(grounding.fit(d.fingerprint(), [((x, y), (x + 4, y)) for x, y in true], [((x, y), (x, y)) for x, y in true]))
    monkeypatch.setenv("JARVIS_CALIBRATE", "off")
    r = grounding.resolve(500, 400, capture.Frame(None, (1920, 1080), (1920, 1080), (0, 0)))
    assert not r.calibrated and r.physical == (500, 400)
    assert calibrate._state["requested"] == set()


def test_calibration_waits_for_an_idle_pc_and_a_free_screen(monkeypatch):
    from app import screen_lease, winapi

    monkeypatch.setattr("sys.platform", "win32")
    monkeypatch.setattr(winapi, "idle_seconds", lambda: 3.0)
    monkeypatch.setattr(winapi, "foreground", lambda: None)
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),)))
    assert calibrate.run(False)["reason"] == "you are using the PC"
    monkeypatch.setattr(winapi, "idle_seconds", lambda: 60.0)
    monkeypatch.setattr(screen_lease.LEASE, "_owner", "a1")
    monkeypatch.setattr(screen_lease.LEASE, "_label", "Agent 1")
    assert "using the screen" in calibrate.run(False)["reason"]
    monkeypatch.setattr(screen_lease.LEASE, "_owner", None)
    monkeypatch.setitem(calibrate._state, "busy", lambda: "working on a request")
    assert "busy" in calibrate.run(True)["reason"]


def test_calibration_run_stores_a_good_measurement(monkeypatch):
    monkeypatch.setattr("sys.platform", "win32")
    d = grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.5, True),))
    grounding.set_desktop(d)
    monkeypatch.setattr(calibrate, "_why_not_now", lambda force: "")
    true = [(800, 450), (1100, 450), (960, 560), (800, 690), (1100, 690)]
    monkeypatch.setattr(calibrate, "_measure", lambda d_: ([((x + 2, y + 1), (x, y)) for x, y in true], [((x, y), (x + 1, y)) for x, y in true], ""))
    out = calibrate.run(True)
    assert out["ok"] and out["calibrated"] and grounding.current(d).ok
    monkeypatch.setattr(calibrate, "_measure", lambda d_: ([], [], "interrupted (the mouse moved to a screen corner)"))
    out = calibrate.run(True)
    assert not out["ok"] and "interrupted" in out["reason"] and grounding.current(d).ok  # the good one is kept
    monkeypatch.setattr(calibrate, "_measure", lambda d_: 1 / 0)
    assert "couldn't measure" in calibrate.run(True)["reason"] and not calibrate.running()


def test_failed_setup_isnt_retried_for_30_minutes():
    d = grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),))
    grounding.set_desktop(d)
    assert calibrate.needed(d)
    calibrate._state["failed"][d.fingerprint()] = __import__("time").time()
    assert not calibrate.needed(d)


def test_find_marks_locates_squares_in_a_downscaled_screenshot():
    from PIL import Image, ImageDraw

    full = Image.new("RGB", (2560, 1440), "white")
    dr = ImageDraw.Draw(full)
    centres = [(1100, 600), (1400, 600), (1280, 760), (1100, 850), (1400, 850)]
    for cx, cy in centres:
        dr.rectangle([cx - 12, cy - 12, cx + 12, cy + 12], fill="#ff00ff")
    small = full.resize((1280, 720), Image.Resampling.LANCZOS)
    f = capture.Frame(small, (1280, 720), (2560, 1440), (0, 0))
    marks = calibrate._find_marks(f, centres)
    for m, c in zip(marks, centres):
        x, y = f.to_screen(*m)
        assert abs(x - c[0]) <= 2 and abs(y - c[1]) <= 2


# ------------------------------------------------------------------ the mouse itself, logs and the screen tools


def test_actuator_refuses_points_off_every_screen(monkeypatch):
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),)))
    moved = []
    monkeypatch.setattr(actuator, "pg", lambda: SimpleNamespace(moveTo=lambda *a, **k: moved.append(a), click=lambda *a, **k: moved.append(a), FailSafeException=Exception, dragTo=lambda *a, **k: None, scroll=lambda *a: None))
    with pytest.raises(actuator.OffScreen):
        actuator.click(500, 1300)
    with pytest.raises(actuator.OffScreen):
        actuator.drag(10, 10, 2000, 10)
    with pytest.raises(actuator.OffScreen):
        actuator.scroll(-120, -5, 10)
    assert moved == []
    actuator.click(500, 500)
    assert moved and moved[0][:2] == (500, 500)


def test_every_click_is_logged_with_model_and_real_pixels(monkeypatch, caplog):
    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.5, True),)))
    f = capture.Frame(None, (1280, 720), (1920, 1080), (0, 0))
    with caplog.at_level(logging.INFO, logger="jarvis.grounding"):
        grounding.resolve(640, 360, f)
        with pytest.raises(grounding.OutOfBounds):
            grounding.resolve(1500, 300, f)
    ok = next(r for r in caplog.records if r.getMessage().startswith("click {"))
    data = json.loads(ok.getMessage().split(" ", 1)[1])
    assert data["model"] == [640.0, 360.0] and data["physical"] == [960, 540] and hasattr(ok, "trace_id")
    bad = next(r for r in caplog.records if "refused" in r.getMessage())
    assert "outside the 1280x720 screenshot" in bad.getMessage()


def test_click_puts_the_pixels_on_the_trace_span(monkeypatch):
    from app import tracing

    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.5, True),)))
    f = capture.Frame(None, (1280, 720), (1920, 1080), (0, 0))
    with tracing.span("click", "tool") as sp:
        grounding.resolve(640, 360, f)
    assert sp.attrs.get("click_px") == "960,540" and sp.attrs.get("click_model") == "640,360"


def test_screen_tools_refuse_and_never_touch_the_mouse_for_bad_points(monkeypatch):
    from app.tools import ToolResult

    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),)))
    f = capture.Frame(None, (1280, 720), (1920, 1080), (0, 0))
    f.target = grounding.target_from(win(rect=(0, 0, 900, 700)))
    monkeypatch.setattr(grounding, "_window_now", lambda t: win(rect=(0, 0, 900, 700)))
    monkeypatch.setattr(grounding, "_window_at", lambda x, y: win(hwnd=9, pid=90, title="WhatsApp") if x >= 900 else win())
    monkeypatch.setitem(screen.STATE, "frame", f)
    moved = []
    monkeypatch.setattr(actuator, "click", lambda *a, **k: moved.append(("click", a)))
    monkeypatch.setattr(actuator, "drag", lambda *a, **k: moved.append(("drag", a)))
    monkeypatch.setattr(actuator, "scroll", lambda *a, **k: moved.append(("scroll", a)))
    monkeypatch.setattr(screen, "_observe", lambda note="", **k: ToolResult(note))
    for r in [screen.click(1000, 300), screen.drag(10, 10, 1000, 10), screen.scroll(-3, 1000, 300), screen.click(2000, 2000)]:
        assert not r.ok and r.text.startswith("Not ")
    el = SimpleNamespace(id=4, name="Send", control_type="Button", rect=(1300, 300, 1400, 340), center=(1350, 320))
    monkeypatch.setitem(screen.STATE, "elements", [el])
    assert not screen.click_element(4).ok
    assert moved == []
    assert screen.click(300, 300).ok and moved[0][0] == "click"


# ------------------------------------------------------------------ Zuvo never edits its own safety code


@pytest.mark.parametrize(
    "tool,args",
    [
        ("write_file", {"path": "__APP__/grounding.py", "content": "x"}),
        ("delete_path", {"path": "__APP__/policy_engine.py"}),
        ("move_path", {"src": "__APP__/verify.py", "dst": "C:/tmp/v.py"}),
        ("code_edit", {"path": "backend/app/capabilities.py", "old": "a", "new": "b"}),
        ("write_file", {"path": "__DATA__/calibration.json", "content": "{}"}),
        ("run_powershell", {"command": "Set-Content backend\\app\\audit.py ''"}),
    ],
)
def test_safety_code_cannot_be_changed_by_any_tool(tool, args, tmp_path, monkeypatch):
    import os

    from app import guard, policy_engine

    app_dir = os.path.dirname(policy_engine.__file__)
    args = {k: (v.replace("__APP__", app_dir).replace("__DATA__", str(tmp_path)) if isinstance(v, str) else v) for k, v in args.items()}
    t = SimpleNamespace(name=tool, mutates=True, source="builtin", confirm=lambda a: "asks", ui_thread=False)
    for engine in (True, False):
        monkeypatch.setattr(config, "POLICY_ENGINE", engine, raising=False)
        d = policy_engine.decide(t, args, None, taint=guard.Taint(), ledger=None, cap=None)
        assert d.action == policy_engine.DENY and d.rule == "self.protected", (tool, engine, d)


def test_reading_safety_code_and_editing_your_own_files_of_the_same_name_still_work():
    from app import guard, policy_engine

    read = SimpleNamespace(name="read_file", mutates=False, source="builtin", confirm=None, ui_thread=False)
    import os

    d = policy_engine.decide(read, {"path": os.path.join(os.path.dirname(policy_engine.__file__), "grounding.py")}, None, taint=guard.Taint(), ledger=None, cap=None)
    assert d.rule != "self.protected"
    w = SimpleNamespace(name="write_file", mutates=True, source="builtin", confirm=None, ui_thread=False)
    for p in ("D:/projects/shop/verify.py", "C:/Users/me/code/policy.py", "notes/guard.py"):
        d = policy_engine.decide(w, {"path": p, "content": "x"}, None, taint=guard.Taint(), ledger=None, cap=None)
        assert d.rule != "self.protected", p


# ------------------------------------------------------------------ faults


def test_fault_monitor_query_fails_window_check_still_applies(monkeypatch):
    grounding.set_desktop(grounding.Desktop(()))  # the OS gave no monitors
    f = capture.Frame(None, (1280, 720), (1920, 1080), (0, 0))
    t = grounding.target_from(win(rect=(0, 0, 800, 600)))
    monkeypatch.setattr(grounding, "_window_now", lambda t_: win(rect=(0, 0, 800, 600)))
    monkeypatch.setattr(grounding, "_window_at", lambda x, y: win(hwnd=9, pid=90, title="Edge") if x >= 800 else win())
    with pytest.raises(grounding.OutOfBounds, match="outside the window"):
        grounding.resolve(1000, 100, f, t)
    with pytest.raises(grounding.OutOfBounds):
        grounding.resolve(1300, 100, f, t)  # still outside the screenshot


def test_fault_window_lookup_raises(monkeypatch):
    from app import winapi

    grounding.set_desktop(grounding.Desktop((grounding.Monitor(1, 0, 0, 1920, 1080, 1.0, True),)))
    monkeypatch.undo()
    monkeypatch.setattr(config, "DATA_DIR", __import__("pathlib").Path("/nonexistent-zuvo"))
    monkeypatch.setattr(winapi, "window_at", lambda x, y: 1 / 0)
    monkeypatch.setattr(winapi, "window_info", lambda h: 1 / 0)
    assert grounding._window_at(5, 5) is None and grounding._window_now(grounding.Target(1, 1, "", (0, 0, 1, 1))) is None
    f = capture.Frame(None, (1920, 1080), (1920, 1080), (0, 0))
    assert grounding.resolve(100, 100, f).physical == (100, 100)
    t = grounding.target_from(win())
    with pytest.raises(grounding.OutOfBounds, match="gone"):
        grounding.resolve(100, 100, f, t)  # can't confirm the window is still there: refuse


def test_fault_policy_check_crash_denies(monkeypatch):
    from app import guard, policy_engine

    monkeypatch.setattr(policy_engine, "_touches_safety_code", lambda t, a: 1 / 0)
    t = SimpleNamespace(name="write_file", mutates=True, source="builtin", confirm=None, ui_thread=False)
    d = policy_engine.decide(t, {"path": "x"}, None, taint=guard.Taint(), ledger=None, cap=None)
    assert d.action == policy_engine.DENY and d.rule == "engine.error"
