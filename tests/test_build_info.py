"""Version and build date shown at start."""
import logging

import mailrouter


def test_build_date_sources(monkeypatch, tmp_path):
    monkeypatch.setenv("MAILROUTER_BUILD_DATE", "2026-12-09T21:10:05Z")
    assert mailrouter.build_date() == "2026-12-09 21:10 UTC"
    monkeypatch.setenv("MAILROUTER_BUILD_DATE", "2026-12-09T22:10:00+01:00")
    assert mailrouter.build_date() == "2026-12-09 21:10 UTC"
    monkeypatch.delenv("MAILROUTER_BUILD_DATE")
    f = tmp_path / "BUILD_DATE"
    monkeypatch.setattr(mailrouter, "__file__", str(tmp_path / "__init__.py"))
    f.write_text("2026-01-02T03:04:05Z\n", encoding="utf-8")
    assert mailrouter.build_date() == "2026-01-02 03:04 UTC"            # file written by the Dockerfile
    f.unlink()
    (tmp_path / "x.py").write_text("", encoding="utf-8")
    assert mailrouter.build_date().startswith("dev, files from ")      # source checkout
    line = mailrouter.version_line()
    assert line.startswith(f"MailRouter {mailrouter.__version__} (build dev") and "Python 3." in line


def test_version_logged_at_start(monkeypatch, tmp_path, capsys):
    from mailrouter import __main__ as main
    import waitress
    monkeypatch.setenv("MAILROUTER_BUILD_DATE", "2026-12-09T21:10:05Z")
    monkeypatch.setattr(waitress, "serve", lambda *a, **k: None)
    monkeypatch.setattr(main.signal, "signal", lambda *a: None)
    monkeypatch.chdir(tmp_path)
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    try:
        main.cmd_serve(str(tmp_path / "missing.yaml"), "127.0.0.1", 0)  # config error: web UI starts anyway
    finally:
        for h in root.handlers[:]:
            if h not in handlers:
                root.removeHandler(h)
        for h in handlers:
            if h not in root.handlers:
                root.addHandler(h)
        root.setLevel(level)
    out = capsys.readouterr()
    assert f"MailRouter {mailrouter.__version__} (build 2026-12-09 21:10 UTC" in out.out + out.err
