"""Generate the frontend contract from FastAPI without a running server or DB."""
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from .demo_auth import router as demo_login_router
from .main import create_app


def main() -> None:
    app = create_app()
    app.include_router(demo_login_router)
    frontend = Path(__file__).resolve().parents[1] / "frontend"
    cli = frontend / "node_modules/openapi-typescript/bin/cli.js"
    with TemporaryDirectory() as directory:
        schema = Path(directory) / "openapi.json"
        schema.write_text(json.dumps(app.openapi(), ensure_ascii=False), encoding="utf-8")
        subprocess.run(
            ["node", str(cli), str(schema), "--output", "src/schema.d.ts"],
            cwd=frontend, check=True,
        )


if __name__ == "__main__":
    main()
