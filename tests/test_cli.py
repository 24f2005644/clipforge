from typer.testing import CliRunner

from clipforge.cli import app

runner = CliRunner()


def test_help_lists_run_command() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "run" in result.output


def test_settings_load_defaults(monkeypatch, tmp_path) -> None:
    from clipforge.config import Settings

    monkeypatch.chdir(tmp_path)  # no .env here
    monkeypatch.delenv("DATA_DIR", raising=False)
    s = Settings()
    assert s.job_dir("abc").as_posix() == "data/jobs/abc"
