"""Этап 7: клиент моделей (OpenAI-совместимый API, по умолчанию OpenCode Zen).

- модель и параметры — на этап, из конфига (`config.toml` в пакете, поверх —
  `~/.config/pdf2fb2/config.toml` или `$PDF2FB2_CONFIG`);
- каждый ответ кэшируется на диске по хэшу запроса: повтор бесплатен, этап перезапускаем;
- стоимость каждого вызова (`usage.cost`) пишется в журнал расходов; при достижении бюджета
  вызовы прекращаются (`BudgetExceeded`) — дорогая ошибка в цикле не съест баланс.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_CONFIG = Path(__file__).with_name("config.toml")


class BudgetExceeded(RuntimeError):
    pass


class LLMError(RuntimeError):
    pass


class NotCached(LLMError):
    """Ответа нет в кэше, а вызов запрещён (`cache_only`)."""


def _merge(a: dict, b: dict) -> dict:
    out = dict(a)
    for k, v in b.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path: Path | None = None) -> dict:
    cfg = tomllib.loads(DEFAULT_CONFIG.read_text(encoding="utf-8"))
    user = path or Path(
        os.environ.get("PDF2FB2_CONFIG", Path.home() / ".config/pdf2fb2/config.toml")
    )
    if user.exists():
        cfg = _merge(cfg, tomllib.loads(user.read_text(encoding="utf-8")))
    return cfg


def _expand(p: str) -> Path:
    return Path(os.path.expandvars(os.path.expanduser(p)))


_LOCK = threading.Lock()


@dataclass
class Reply:
    text: str
    cost: float
    cached: bool
    usage: dict = field(default_factory=dict)

    def json(self) -> object:
        """Ответ как JSON: модели любят оборачивать его в ```json …```."""
        t = self.text.strip()
        if t.startswith("```"):
            t = t.split("\n", 1)[1] if "\n" in t else t[3:]
            t = t.rsplit("```", 1)[0]
        return json.loads(t)


class Client:
    def __init__(self, cfg: dict | None = None, job_dir: Path | None = None) -> None:
        self.cfg = cfg or load_config()
        api = self.cfg["api"]
        self.base_url = api["base_url"].rstrip("/")
        self.key_file = _expand(api["key_file"])
        self.budget = float(api["budget_usd"])
        self.ledger = _expand(api["ledger"])
        self.cache_dir = _expand(api["cache_dir"])
        self.job_dir = job_dir
        self._key: str | None = None

    # --- деньги ------------------------------------------------------------------

    def spent(self) -> float:
        if not self.ledger.exists():
            return 0.0
        total = 0.0
        for line in self.ledger.read_text(encoding="utf-8").splitlines():
            if line.strip():
                total += json.loads(line).get("cost", 0.0)
        return total

    def _record(self, stage: str, model: str, usage: dict, cost: float) -> None:
        rec = {
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "stage": stage,
            "model": model,
            "job": self.job_dir.name if self.job_dir else None,
            "prompt_tokens": usage.get("prompt_tokens"),
            "completion_tokens": usage.get("completion_tokens"),
            "cost": cost,
        }
        with _LOCK:  # вызовы идут из нескольких потоков (OCR страниц)
            for path in [self.ledger] + (
                [self.job_dir / "llm" / "spend.jsonl"] if self.job_dir else []
            ):
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("a", encoding="utf-8") as f:
                    f.write(json.dumps(rec, ensure_ascii=False) + "\n")

    # --- вызов -------------------------------------------------------------------

    def stage(self, name: str) -> dict:
        st = self.cfg["stages"].get(name)
        if st is None:
            raise KeyError(f"в конфиге нет этапа [stages.{name}]")
        return st

    def chat(
        self,
        stage: str,
        prompt: str,
        system: str | None = None,
        images: list[bytes] | None = None,
        cache_only: bool = False,
        **overrides,
    ) -> Reply:
        """Ответ модели этапа `stage` (из кэша, если такой запрос уже был). `cache_only` —
        только из кэша, иначе `NotCached`: так пересобирают оплаченное, не платя заново."""
        st = {**self.stage(stage), **overrides}
        content: str | list = prompt
        if images:
            content = [{"type": "text", "text": prompt}] + [
                {
                    "type": "image_url",
                    "image_url": {"url": "data:image/png;base64," + base64.b64encode(b).decode()},
                }
                for b in images
            ]
        messages = ([{"role": "system", "content": system}] if system else []) + [
            {"role": "user", "content": content}
        ]
        body = {
            "model": st["model"],
            "messages": messages,
            "max_tokens": st.get("max_tokens", 4096),
            "temperature": st.get("temperature", 0),
        }
        if st.get("reasoning_effort"):
            body["reasoning_effort"] = st["reasoning_effort"]
        if st.get("json"):
            body["response_format"] = {"type": "json_object"}
        key = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
        cache = self.cache_dir / key[:2] / f"{key}.json"
        if cache.exists():
            d = json.loads(cache.read_text(encoding="utf-8"))
            return Reply(d["text"], 0.0, True, d.get("usage", {}))
        if cache_only:
            raise NotCached(f"нет в кэше (этап {stage})")
        if self.spent() >= self.budget:
            raise BudgetExceeded(
                f"потрачено ${self.spent():.4f} из ${self.budget:.2f} — вызовы остановлены"
            )
        d = self._post(body, st.get("timeout", 300))
        try:
            msg = d["choices"][0]["message"]
            text = msg.get("content") or ""
        except (KeyError, IndexError) as e:
            raise LLMError(f"неожиданный ответ: {str(d)[:300]}") from e
        usage = d.get("usage", {})
        cost = float(usage.get("cost") or 0.0)
        self._record(stage, st["model"], usage, cost)
        finish = d["choices"][0].get("finish_reason")
        if finish == "length":
            raise LLMError(f"ответ обрезан по max_tokens={body['max_tokens']} (этап {stage})")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(
            json.dumps({"text": text, "usage": usage, "model": st["model"]}, ensure_ascii=False),
            encoding="utf-8",
        )
        return Reply(text, cost, False, usage)

    def _post(self, body: dict, timeout: float) -> dict:
        if self._key is None:
            self._key = self.key_file.read_text(encoding="utf-8").strip()
        data = json.dumps(body).encode()
        delay = 5.0
        for attempt in range(5):
            req = urllib.request.Request(
                self.base_url + "/chat/completions",
                data=data,
                headers={
                    "Authorization": f"Bearer {self._key}",
                    "Content-Type": "application/json",
                    # стандартный Python-urllib Cloudflare отвергает (403, error 1010)
                    "User-Agent": "pdf2fb2/0.1",
                },
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    return json.loads(r.read())
            except urllib.error.HTTPError as e:
                detail = e.read()[:500].decode(errors="replace")
                if e.code in (429, 500, 502, 503, 504) and attempt < 4:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise LLMError(f"HTTP {e.code}: {detail}") from e
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < 4:
                    time.sleep(delay)
                    delay *= 2
                    continue
                raise LLMError(f"сеть: {e}") from e
        raise LLMError("не дождались ответа")
