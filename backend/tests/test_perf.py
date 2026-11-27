from app import perf


def setup_function():
    perf.reset()


def trace():
    t = perf.RunTrace(7, "move report.txt into Archive")
    a = t.step(1)
    a.model_s, a.prompt_chars, a.messages = 2.5, 9000, 3
    b = t.step(2)
    b.model_s, b.tools_s, b.tools = 6.0, 1.2, ["move_path"]
    t.check_s = 2.0
    t.total_s = 12.2
    t.status = "completed"
    return t


def test_summary_says_where_the_time_went():
    s = trace().summary()
    assert "12.2s" in s and "thinking 8.5s over 2 model calls" in s and "slowest 6.0s" in s
    assert "tools 1.2s" in s and "move_path" in s and "self-check 2.0s" in s


def test_summary_with_no_model_call_is_still_readable():
    t = perf.RunTrace(1, "x")
    t.finish("completed")
    assert "no model calls" in t.summary()


def test_recent_keeps_the_last_runs_as_plain_data():
    for i in range(25):
        t = trace()
        t.run_id = i
        perf.record(t)
    runs = perf.recent()
    assert len(runs) == 20 and runs[-1]["run_id"] == 24
    assert runs[-1]["steps"][1]["tools"] == ["move_path"] and runs[-1]["model_s"] == 8.5
    assert perf.last_summary().startswith("“move report.txt")


def test_long_goals_are_shortened():
    t = perf.RunTrace(1, "word " * 50)
    t.finish("completed")
    assert len(t.summary()) < 160
