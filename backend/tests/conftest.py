import pytest


@pytest.fixture(autouse=True)
def _act_like_the_windows_desktop(monkeypatch):
    """Most tests describe Zuvo on a Windows desktop (PowerShell rules, screen tools). They run on Linux machines
    without a screen too, so by default they see a Windows desktop. tests/test_platforms.py turns this off to test
    the real macOS/Linux behaviour (platforms.py, the bash shell, headless Chrome)."""
    monkeypatch.setenv("JARVIS_PLATFORM_GATE", "off")
    monkeypatch.setenv("JARVIS_SHELL_DIALECT", "powershell")


@pytest.fixture(autouse=True)
def _no_live_model_probe(monkeypatch):
    """Testing a key also sends the chosen model one tiny chat request. Keep that off the network in tests;
    tests that care about it patch onboarding._probe themselves."""
    from app import onboarding

    monkeypatch.setattr(onboarding, "_probe", lambda *a, **k: (True, ""))


@pytest.fixture(autouse=True)
def _private_security_files(tmp_path, monkeypatch):
    """The action log and tool policy write to the data folder; keep tests out of the real one."""
    from app import audit, policy

    monkeypatch.setattr(audit, "_dir", lambda: tmp_path)
    monkeypatch.setattr(policy, "_path", lambda: tmp_path / "tool_policy.json")
    audit.reset_for_tests()
    policy.reset_for_tests()
    yield
    audit.reset_for_tests()
    policy.reset_for_tests()


@pytest.fixture(autouse=True)
def _private_proof_files(tmp_path_factory, monkeypatch):
    """Rehearsals, proof cards and the compiler's run log stay out of the real data folder in tests, and the
    independent checker runs on code checks only (no model call)."""
    from app import compiler, proofs

    own = tmp_path_factory.mktemp("proofwork")  # not tmp_path: some tests snapshot that whole folder
    monkeypatch.setenv("JARVIS_REHEARSAL_DIR", str(own / "rehearsals"))
    monkeypatch.setenv("JARVIS_JUDGE_MODEL", "none")
    (own / "proofs").mkdir()
    monkeypatch.setattr(proofs, "_dir", lambda: own / "proofs")
    monkeypatch.setattr(compiler, "_db_path", lambda: own / "compiler.db")


@pytest.fixture(autouse=True)
def _private_trace_store(tmp_path_factory, monkeypatch):
    """Request traces (tracing.py) go to a throwaway database in tests, and the detectors start clean."""
    from app import trace_detect, tracing

    tracing.use_store_path(tmp_path_factory.mktemp("traces") / "traces.db")
    trace_detect.reset()
    tracing.reset_metrics()
    yield
    tracing.use_store_path(None)
    trace_detect.reset()


@pytest.fixture(autouse=True)
def _private_provenance_registry(tmp_path_factory, monkeypatch):
    """Phase 2: what tainted requests saved (provenance.py) goes to a throwaway database in tests."""
    from app import provenance

    own = tmp_path_factory.mktemp("provenance")
    monkeypatch.setattr(provenance, "_reg_path", lambda: own / "provenance.db")


@pytest.fixture(autouse=True)
def _private_contract_and_replay_files(tmp_path_factory, monkeypatch):
    """Sent-message keys (contracts.py) and the replay event log (replay.py) stay out of the real data folder."""
    from app import contracts

    own = tmp_path_factory.mktemp("contracts")
    monkeypatch.setattr(contracts, "_keys_path", lambda: own / "sent_keys.json")
    try:
        from app import replay

        monkeypatch.setattr(replay, "_db_path", lambda: own / "replay.db")
        replay._reset_for_tests()
    except ImportError:
        pass


@pytest.fixture(autouse=True)
def _standing_prefs(tmp_path_factory, monkeypatch):
    """Standing preferences (standing_prefs.py) go to a throwaway file. Older tests were written for "any browser";
    test_chrome_only.py turns Chrome-only on itself."""
    from app import standing_prefs

    monkeypatch.setattr(standing_prefs, "FILE", tmp_path_factory.mktemp("prefs") / "standing_prefs.json")
    monkeypatch.setenv("JARVIS_BROWSER", "any")


@pytest.fixture(autouse=True)
def _private_contacted_list(tmp_path_factory, monkeypatch):
    """Who was messaged (recipients.py) never comes from, or goes to, the real contacted.json."""
    from app import recipients

    monkeypatch.setattr(recipients, "FILE", tmp_path_factory.mktemp("contacted") / "contacted.json")
    monkeypatch.setattr(recipients, "STATE", recipients._State())
    # On Windows the real read looks at whatever chat is on the screen right now: tests never read the screen.
    monkeypatch.setattr(recipients, "READ", lambda: recipients.Chat())


@pytest.fixture(autouse=True)
def _brains_switched_off_reset(monkeypatch):
    """Settings' "switched off" brain list is process-wide; one test turning a brain off must not leak."""
    from app import config

    monkeypatch.setattr(config, "LLM_OFF", [], raising=False)
    monkeypatch.delenv("LLM_OFF", raising=False)
    yield


@pytest.fixture(autouse=True)
def _private_job_queue(tmp_path_factory, monkeypatch):
    """The persistent job queue and exactly-once ledger (jobstore.py) use a throwaway database in tests."""
    from app import jobstore

    path = tmp_path_factory.mktemp("jobqueue") / "jobqueue.db"
    monkeypatch.setattr(jobstore, "_path", lambda: path)
