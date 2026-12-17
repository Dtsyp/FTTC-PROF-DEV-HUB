"""Container health probe: the demo gate answers /healthz, the pilot site /api/health."""
import os
from urllib.request import urlopen

path = "/healthz" if os.environ.get("FTTC_SITE_MODE") == "demo" else "/api/health"
with urlopen("http://127.0.0.1:8000" + path, timeout=2) as response:
    print(f"{path} {response.status}")
