"""Docker healthcheck: GET /api/health with the public Host, which TrustedHostMiddleware requires."""
import os
import sys
import urllib.request
from urllib.parse import urlsplit

host = urlsplit(os.environ["FTTC_PUBLIC_ORIGIN"]).hostname
request = urllib.request.Request("http://127.0.0.1:8000/api/health", headers={"Host": host})
try:
    with urllib.request.urlopen(request, timeout=3) as response:
        body = response.read().decode()
except OSError as error:
    sys.exit(f"unhealthy: {error}")
print(f"/api/health {response.status} {body}")
sys.exit(0 if response.status == 200 else 1)
