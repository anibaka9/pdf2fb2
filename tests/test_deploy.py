"""./deploy: выбор тега версии и тег после выкладки.

На временном репозитории с голым origin и поддельным docker — без настоящей выкладки.
"""

import datetime
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TODAY = datetime.date.today().isoformat()

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="нужен git")


def run(*args, cwd, env=None, check=True):
    return subprocess.run(args, cwd=cwd, env=env, check=check, capture_output=True, text=True)


def next_tag(date, *existing):
    """Функция next_tag из ./deploy: имена существующих тегов — на stdin."""
    fn = f'source <(sed -n "/^next_tag()/,/^}}/p" {ROOT / "deploy"})'
    script = fn + '; printf "%s\\n" "${@:2}" | next_tag "$1"'
    return run("bash", "-c", script, "-", date, *existing, cwd=ROOT).stdout.strip()


def test_next_tag():
    assert next_tag("2026-12-25") == "deploy-2026-12-25"
    assert next_tag("2026-12-25", "deploy-2026-12-24") == "deploy-2026-12-25"
    assert next_tag("2026-12-25", "deploy-2026-12-25") == "deploy-2026-12-25-2"
    assert (
        next_tag("2026-12-25", "deploy-2026-12-25", "deploy-2026-12-25-2") == "deploy-2026-12-25-3"
    )
    assert next_tag("2026-12-25", "deploy-2026-12-25-2") == "deploy-2026-12-25"
    assert next_tag("2026-12-25", "deploy-2026-12-250") == "deploy-2026-12-25"


@pytest.fixture
def repo(tmp_path):
    """Клон с голым origin: ./deploy, CHANGELOG.md, compose.yaml; docker — заглушка."""
    origin = tmp_path / "origin.git"
    work = tmp_path / "work"
    run("git", "init", "-q", "--bare", "-b", "main", str(origin), cwd=tmp_path)
    run("git", "clone", "-q", str(origin), str(work), cwd=tmp_path)
    for k, v in {
        "user.name": "t",
        "user.email": "t@t",
        "commit.gpgsign": "false",
        "tag.gpgsign": "false",
    }.items():
        run("git", "config", k, v, cwd=work)
    run("git", "checkout", "-q", "-b", "main", cwd=work)
    shutil.copy(ROOT / "deploy", work / "deploy")
    (work / "compose.yaml").write_text("services: {}\n")
    (work / "CHANGELOG.md").write_text(
        "# История\n\n## [Не выложено]\n\n- Новая кнопка.\n\n## [deploy-2026-01-01]\n\n- Старое.\n"
    )
    run("git", "add", ".", cwd=work)
    run("git", "commit", "-q", "-m", "init", cwd=work)
    run("git", "push", "-q", "origin", "main", cwd=work)

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "docker"
    fake.write_text('#!/bin/sh\necho "$DEPLOY_REV" >> "$DOCKER_LOG"\n[ -z "$DOCKER_FAIL" ]\n')
    fake.chmod(0o755)
    env = dict(
        os.environ, PATH=f"{bin_dir}:{os.environ['PATH']}", DOCKER_LOG=str(tmp_path / "docker.log")
    )
    return work, origin, env


def remote_tags(work):
    out = run("git", "ls-remote", "--tags", "--refs", "origin", cwd=work).stdout
    return sorted(line.split("refs/tags/")[1] for line in out.splitlines())


def test_deploy_tags_after_success(repo):
    work, origin, env = repo
    run("./deploy", cwd=work, env=env)
    assert remote_tags(work) == [f"deploy-{TODAY}"]
    msg = run("git", "tag", "-l", "-n99", f"deploy-{TODAY}", cwd=work).stdout
    assert "Новая кнопка." in msg and "Старое." not in msg
    assert f"deploy-{TODAY}" in (work.parent / "docker.log").read_text()

    # Тот же коммит ещё раз — версия та же, нового тега нет.
    out = run("./deploy", cwd=work, env=env).stdout
    assert remote_tags(work) == [f"deploy-{TODAY}"]
    assert "уже выложен" in out

    # Новый коммит в тот же день — N = 2.
    (work / "x").write_text("x")
    run("git", "add", "x", cwd=work)
    run("git", "commit", "-q", "-m", "x", cwd=work)
    run("git", "push", "-q", "origin", "main", cwd=work)
    assert run("./deploy", "--tag-name", cwd=work, env=env).stdout.strip() == f"deploy-{TODAY}-2"
    run("./deploy", cwd=work, env=env)
    assert remote_tags(work) == [f"deploy-{TODAY}", f"deploy-{TODAY}-2"]


def test_deploy_failed_no_tag(repo):
    work, origin, env = repo
    r = run("./deploy", cwd=work, env=dict(env, DOCKER_FAIL="1"), check=False)
    assert r.returncode != 0
    assert remote_tags(work) == []
    assert run("git", "tag", cwd=work).stdout == ""


def test_deploy_checks_kept(repo):
    work, origin, env = repo
    (work / "dirty").write_text("x")
    r = run("./deploy", cwd=work, env=env, check=False)
    assert r.returncode != 0 and "незакоммиченные" in r.stderr
    assert not (work.parent / "docker.log").exists()
