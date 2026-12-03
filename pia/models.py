"""Local model profiles. Encryption protects database exports; key stays in the local data directory."""
import os
from threading import Lock
from urllib.parse import urlsplit

import httpx
from cryptography.fernet import Fernet
from pydantic import BaseModel, Field, model_validator

from . import store

_lock = Lock()


class ModelSettings(BaseModel):
    base_url: str = Field(min_length=1, max_length=2000)
    model: str = Field(min_length=1, max_length=200)
    api_key: str = Field(default="", max_length=4000)

    @model_validator(mode="after")
    def validate_settings(self):
        self.base_url = self.base_url.strip().rstrip("/")
        self.model = self.model.strip()
        self.api_key = self.api_key.strip()
        url = urlsplit(self.base_url)
        if (url.scheme not in {"http", "https"} or not url.hostname
            or url.username or url.password or url.query or url.fragment or not self.model):
            raise ValueError("请填写有效的模型名称和 HTTP(S) API 基础地址，不要在地址中包含密钥。")
        if url.scheme == "http" and url.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("远程模型服务必须使用 HTTPS。")
        return self


def cipher():
    path = store.DATA / "model-secret.key"
    with _lock:
        if not path.exists():
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "wb") as output:
                output.write(Fernet.generate_key())
        return Fernet(path.read_bytes())


def configured():
    with store.database() as conn:
        row = conn.execute("SELECT base_url, model, secret FROM model_settings WHERE id=1").fetchone()
    if row:
        return {"base_url": row["base_url"], "model": row["model"],
                "api_key": cipher().decrypt(row["secret"].encode()).decode(), "source": "settings"}
    return {"base_url": os.getenv("PIA_MODEL_BASE_URL", ""), "model": os.getenv("PIA_MODEL_NAME", ""),
            "api_key": os.getenv("PIA_MODEL_API_KEY", ""), "source": "environment"}


def public_settings():
    config = configured()
    return {key: config[key] for key in ("base_url", "model", "source")} | {"has_key": bool(config["api_key"])}


def resolve(settings):
    config = settings.model_dump()
    current = configured()
    if not config["api_key"]:
        if current["base_url"].rstrip("/") != config["base_url"]:
            raise ValueError("更换服务地址时，请重新填写该服务的 API Key。")
        config["api_key"] = current["api_key"]
    if not config["api_key"]:
        raise ValueError("请填写 API Key；无需密钥的本地服务可填写 local。")
    return config


def save(settings):
    config = resolve(settings)
    secret = cipher().encrypt(config["api_key"].encode()).decode()
    with store.database() as conn:
        conn.execute("""INSERT INTO model_settings(id,base_url,model,secret) VALUES(1,?,?,?)
            ON CONFLICT(id) DO UPDATE SET base_url=excluded.base_url, model=excluded.model, secret=excluded.secret""",
            (config["base_url"], config["model"], secret))
    return public_settings()


def test_connection(settings):
    config = resolve(settings)
    response = httpx.post(config["base_url"] + "/chat/completions",
        headers={"Authorization": "Bearer " + config["api_key"]},
        json={"model": config["model"], "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 16},
        timeout=30)
    response.raise_for_status()
    if not response.json().get("choices"):
        raise ValueError("服务响应缺少 choices，请检查是否兼容 Chat Completions。")
    return {"ok": True}
