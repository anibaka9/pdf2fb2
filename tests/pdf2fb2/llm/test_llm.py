import pytest

from pdf2fb2.llm.client import BudgetExceeded, Client, load_config


@pytest.fixture
def client(tmp_path, monkeypatch):
    cfg = load_config(tmp_path / "none.toml")
    cfg["api"].update(
        key_file=str(tmp_path / "key"),
        ledger=str(tmp_path / "spend.jsonl"),
        cache_dir=str(tmp_path / "cache"),
        budget_usd=0.01,
    )
    (tmp_path / "key").write_text("k")
    c = Client(cfg, job_dir=tmp_path / "job")
    calls = []

    def fake_post(body, timeout):
        calls.append(body)
        return {
            "choices": [
                {"message": {"content": '```json\n{"ok": 1}\n```'}, "finish_reason": "stop"}
            ],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "cost": 0.004},
        }

    monkeypatch.setattr(c, "_post", fake_post)
    c.calls = calls
    return c


def test_cache_ledger_budget(client):
    r = client.chat("proofread", "привет")
    assert r.json() == {"ok": 1} and not r.cached and r.cost == 0.004
    again = client.chat("proofread", "привет")
    assert again.cached and len(client.calls) == 1  # из кэша — без вызова
    assert client.spent() == pytest.approx(0.004)
    assert (client.job_dir / "llm" / "spend.jsonl").exists()
    client.chat("proofread", "второй")
    client.chat("proofread", "третий")  # 0.012 >= 0.01
    with pytest.raises(BudgetExceeded):
        client.chat("proofread", "четвёртый")
    assert client.calls[0]["reasoning_effort"] == "none"
    assert client.calls[0]["model"] == "deepseek-v4.1-flash"


def test_images_payload(client):
    client.chat("repair", "что тут", images=[b"\x89PNG"])
    content = client.calls[0]["messages"][-1]["content"]
    assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
