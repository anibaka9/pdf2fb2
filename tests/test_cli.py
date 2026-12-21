import pytest

from pdf2fb2.cli import main


def test_help_exits_zero(capsys):
    with pytest.raises(SystemExit) as e:
        main(["--help"])
    assert e.value.code == 0
    assert "convert" in capsys.readouterr().out


def test_missing_file(tmp_path, capsys):
    assert main(["convert", str(tmp_path / "nope.pdf")]) == 2
    assert "нет файла" in capsys.readouterr().err
