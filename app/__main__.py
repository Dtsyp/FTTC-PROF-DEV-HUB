import argparse
import tomllib
from pathlib import Path

import uvicorn

from .main import app


def main() -> None:
    parser = argparse.ArgumentParser(description="Запуск локального кабинета")
    parser.add_argument("config", nargs="?", type=Path, default=Path("local.example.toml"))
    args = parser.parse_args()
    with args.config.open("rb") as config:
        server = tomllib.load(config)["server"]
    uvicorn.run(app, host=server["host"], port=server["port"])


if __name__ == "__main__":
    main()
