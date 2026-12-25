"""--settings wiring so a clean-environment claude.exe can authenticate in --bare mode."""
import io

from speech import claude_engine as ce


def test_claude_settings_args_prefers_existing_override(monkeypatch, tmp_path):
    missing = tmp_path / "nope.json"
    monkeypatch.setenv("CLAUDE_SETTINGS_FILE", str(missing))
    assert ce._claude_settings_args() == []
    real = tmp_path / "settings.json"
    real.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_SETTINGS_FILE", str(real))
    assert ce._claude_settings_args() == ["--settings", str(real)]


def test_send_and_wait_stream_passes_settings_flag(monkeypatch, tmp_path):
    settings = tmp_path / "settings.json"
    settings.write_text("{}", encoding="utf-8")
    monkeypatch.setenv("CLAUDE_SETTINGS_FILE", str(settings))
    captured = {}

    class FakeProc:
        def __init__(self):
            self.stdout = io.StringIO('{"type":"result","result":"你好"}\n')
            self.stderr = io.StringIO("")

        def wait(self, timeout=None):
            return 0

        def terminate(self):
            pass

    def fake_popen(cmd, **kwargs):
        captured["cmd"] = cmd
        return FakeProc()

    monkeypatch.setattr(ce.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(ce, "_build_system_prompt", lambda: "PERSONA")
    text = ce.ClaudeEngine().send_and_wait_stream("hi")
    assert text == "你好"
    cmd = captured["cmd"]
    assert "--bare" in cmd
    i = cmd.index("--settings")
    assert cmd[i + 1] == str(settings)
