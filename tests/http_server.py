import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import urlopen


@contextmanager
def server(config: str, url: str):
    # Exercise the distributed configurations and their normal CLI entry point.
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "server.toml"
        port = urlsplit(url).port
        # The OIDC callback URL carries the port too.
        path.write_text(Path(config).read_text(encoding="utf-8")
                        .replace("port = 8000", f"port = {port}")
                        .replace("127.0.0.1:8000/", f"127.0.0.1:{port}/"), encoding="utf-8")
        process = subprocess.Popen([sys.executable, "-m", "app", str(path)])
        try:
            for _ in range(100):
                if process.poll() is not None:
                    raise RuntimeError(f"Кабинет завершился при запуске {config}")
                try:
                    with urlopen(url + "/api/health", timeout=1):
                        break
                except URLError:
                    time.sleep(0.1)
            else:
                raise RuntimeError(f"Кабинет не запустился с {config}")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
