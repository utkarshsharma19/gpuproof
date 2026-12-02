import threading
import time

from gpuproof import llm


def test_ember_client_paces_requests(monkeypatch, tmp_path):
    monkeypatch.setenv("GPUPROOF_RPM", "600")          # one slot every 0.1 s
    c = llm.EmberClient(llm.Budget(1.0, tmp_path / "s.json"), "test-key")
    stamps = []
    def go():
        c._pace()
        stamps.append(time.monotonic())
    ts = [threading.Thread(target=go) for _ in range(5)]
    t0 = time.monotonic()
    [t.start() for t in ts]
    [t.join() for t in ts]
    stamps.sort()
    assert stamps[-1] - t0 >= 0.38                     # 5 calls need at least 4 gaps
    assert all(b - a >= 0.09 for a, b in zip(stamps, stamps[1:]))


def test_pacing_off_for_other_models(monkeypatch, tmp_path):
    monkeypatch.delenv("GPUPROOF_RPM", raising=False)
    c = llm.EmberClient(llm.Budget(1.0, tmp_path / "s.json"), "k", model="other", prices=(0, 0, 0))
    assert c._gap == 0


def test_default_provider_is_ember_but_mock_without_live(monkeypatch):
    monkeypatch.delenv("GPUPROOF_AI", raising=False)
    monkeypatch.delenv("GPUPROOF_LIVE", raising=False)
    assert llm.make_ai_client().is_mock               # no key, not live: nothing is spent
