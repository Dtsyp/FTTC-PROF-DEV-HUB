import tomllib
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    host: str
    port: int
    local_login: bool


def read_config(path: Path) -> Settings:
    with path.open("rb") as stream:
        config = tomllib.load(stream)
    host = config["server"]["host"]
    mode = config.get("auth", {}).get("mode", "pilot")
    if mode not in ("pilot", "local-synthetic"):
        raise ValueError("Неизвестный режим входа")
    if mode == "local-synthetic" and host != "127.0.0.1":
        raise ValueError("Для тестового входа требуется адрес 127.0.0.1")
    return Settings(host, config["server"]["port"], mode == "local-synthetic")
