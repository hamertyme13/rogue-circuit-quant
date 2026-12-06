import plistlib
import sys
from pathlib import Path

import pytest

import scripts.install_macos_launcher as installer
from scripts.install_macos_launcher import write_launcher


def test_launcher_uses_public_health_check_and_detaches(tmp_path):
    launcher = tmp_path / "launcher"
    write_launcher(launcher)
    script = launcher.read_text()
    assert "/api/health" in script
    assert '"app": "circuit-alpha"' in script
    assert "/api/state" not in script
    assert "launchctl kickstart" in script
    assert "nohup" not in script
    assert '"$ROOT/web_app.py"' not in script
    assert 'wait "$SERVER_PID"' not in script
    assert "Port $PORT is occupied by another process" in script
    assert "background service is not installed" in script


def test_background_service_owns_server_without_forced_architecture(tmp_path, monkeypatch):
    monkeypatch.setattr(installer, "ROOT", tmp_path)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    calls = []
    monkeypatch.setattr(installer.subprocess, "run", lambda args, **kwargs: calls.append(args))

    service_path = installer.install_background_service()
    with service_path.open("rb") as handle:
        payload = plistlib.load(handle)
    assert payload["ProgramArguments"] == [
        str(Path(installer.shutil.which("python3"))), str(tmp_path / "web_app.py")
    ]
    assert payload["KeepAlive"] is True
    assert [call[1] for call in calls] == ["bootout", "bootstrap"]


def test_installer_preserves_existing_app_if_service_update_fails(tmp_path, monkeypatch):
    app_path = tmp_path / "Circuit Alpha.app"
    app_path.mkdir()
    (app_path / "version").write_text("old")
    monkeypatch.setattr(sys, "argv", ["installer", "--target", str(tmp_path)])
    monkeypatch.setattr(installer, "create_app_bundle", lambda path: (
        path.mkdir(), (path / "version").write_text("new")
    ))
    monkeypatch.setattr(installer, "install_background_service", lambda: (_ for _ in ()).throw(RuntimeError("service failed")))

    with pytest.raises(RuntimeError, match="service failed"):
        installer.main()
    assert (app_path / "version").read_text() == "old"


def test_installer_swaps_bundle_after_service_update(tmp_path, monkeypatch):
    app_path = tmp_path / "Circuit Alpha.app"
    app_path.mkdir()
    (app_path / "version").write_text("old")
    monkeypatch.setattr(sys, "argv", ["installer", "--target", str(tmp_path)])
    monkeypatch.setattr(installer, "create_app_bundle", lambda path: (
        path.mkdir(), (path / "version").write_text("new")
    ))
    monkeypatch.setattr(installer, "install_background_service", lambda: tmp_path / "service.plist")

    assert installer.main() == 0
    assert (app_path / "version").read_text() == "new"
