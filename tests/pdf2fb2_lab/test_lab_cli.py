"""CLI лаборатории `pdf2fb2-lab` (этап 24i): свои команды, команд конвейера в нём нет."""

import pytest

from pdf2fb2_lab.cli import main


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    assert "bench" in out and "review-notes" in out and "convert" not in out


def test_missing_manifest(tmp_path, capsys):
    assert main(["holdout", str(tmp_path)]) == 2
    assert "manifest.json" in capsys.readouterr().err
