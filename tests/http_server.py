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
        path.write_text(Path(config).read_text().replace("port = 8000", f"port = {urlsplit(url).port}"))
        process = subprocess.Popen([sys.executable, "-m", "app", str(path)])
        try:
            # A cold worker may accept TCP before it can answer the first request.
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    raise RuntimeError(f"Кабинет завершился при запуске {config}")
                try:
                    with urlopen(url + "/api/health", timeout=1):
                        break
                except (URLError, TimeoutError):
                    time.sleep(0.1)
            else:
                raise RuntimeError(f"Кабинет не запустился с {config}")
            yield
        finally:
            if process.poll() is None:
                process.terminate()
            process.wait(timeout=10)
