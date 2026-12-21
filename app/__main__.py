import argparse
from pathlib import Path

import uvicorn

from .config import read_config
from .main import create_app


def main() -> None:
    parser = argparse.ArgumentParser(description="Запуск кабинета")
    parser.add_argument("config", nargs="?", type=Path, default=Path("local.example.toml"))
    args = parser.parse_args()
    settings = read_config(args.config)
    uvicorn.run(create_app(local_login=settings.local_login, public_origin=settings.public_origin,
                            oidc=settings.oidc), host=settings.host,
                port=settings.port, proxy_headers=False, access_log=False)


if __name__ == "__main__":
    main()
