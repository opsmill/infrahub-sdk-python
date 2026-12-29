from __future__ import annotations

from pathlib import Path

import pytest
import typer

from infrahub_sdk.ctl.config import ConfiguredSettings


def test_invalid_toml_reports_file_without_traceback(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    config_file = tmp_path / "infrahubctl.toml"
    config_file.write_text("server_address = http://localhost:8000\n", encoding="utf-8")

    with pytest.raises(typer.Abort):
        ConfiguredSettings().load_and_exit(config_file=config_file)

    captured = capsys.readouterr()
    output = captured.out + captured.err
    assert str(config_file) in output
    assert "not valid TOML" in output
    assert "Traceback" not in output
