"""Release the checked main commit. Run inside the demo release concurrency group."""
import base64
import http.client
import json
import os
import re
import subprocess
import sys
import time
from urllib.parse import urlsplit

PENDING = {"created", "queued", "build_in_progress", "pre_deploy_in_progress", "update_in_progress"}


def request_json(url, authorization, *, payload=None):
    """Never follow redirects with credentials or re-submit a deployment on an ambiguous POST."""
    target = urlsplit(url)
    headers = {"Authorization": authorization, "Accept": "application/json"}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    body = json.dumps(payload).encode() if payload is not None else None
    for attempt in range(4):
        connection = http.client.HTTPSConnection(target.hostname, timeout=30)
        try:
            connection.request("GET" if body is None else "POST", target.path, body, headers)
            response = connection.getresponse()
            if 200 <= response.status < 300:
                data = response.read()
                if not data:
                    raise RuntimeError("Empty API response; check the Render deploy history before retrying")
                return json.loads(data)
            if response.status != 429 and response.status < 500:
                raise RuntimeError(f"{target.hostname} returned HTTP {response.status}")
            error = f"HTTP {response.status}"
        except (OSError, http.client.HTTPException) as exc:
            error = type(exc).__name__
        finally:
            connection.close()
        if body is not None or attempt == 3:
            raise RuntimeError(f"Request to {target.hostname} failed ({error})")
        time.sleep(2 ** attempt)


def current_main():
    output = subprocess.check_output(
        ["git", "ls-remote", "--exit-code", "origin", "refs/heads/main"], text=True, timeout=30,
    )
    return output.split()[0]


def migrate():
    env = os.environ.copy()
    for key in ("RENDER_API_KEY", "FTTC_DEMO_PASSWORD"):
        env.pop(key, None)
    # A driver error can include connection parameters. Keep the hosted log secret-free.
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "-x", "mode=demo", "upgrade", "head"], env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=180,
    )
    if result.returncode:
        raise RuntimeError(f"Alembic failed (exit {result.returncode}); deploy was not requested")


def release():
    if os.environ["GITHUB_EVENT_NAME"] != "push" or os.environ["GITHUB_REF"] != "refs/heads/main":
        raise RuntimeError("Only a push to main can release the demo")
    sha = os.environ["GITHUB_SHA"]
    if not re.fullmatch(r"[0-9a-f]{40}", sha) or subprocess.check_output(
        ["git", "rev-parse", "HEAD"], text=True,
    ).strip() != sha:
        raise RuntimeError("Checked-out commit differs from the workflow commit")
    if current_main() != sha:
        print(f"Skipping superseded {sha}")
        return

    service_id = os.environ["RENDER_SERVICE_ID"]
    origin = os.environ["DEMO_ORIGIN"]
    if not re.fullmatch(r"srv-[a-z0-9]+", service_id):
        raise RuntimeError("Invalid RENDER_SERVICE_ID")
    if not re.fullmatch(r"https://[a-z0-9-]+\.onrender\.com", origin):
        raise RuntimeError("DEMO_ORIGIN must be the HTTPS origin of the Render service")
    if not all(os.environ.get(name) for name in ("FTTC_MIGRATOR_DEMO_URL", "RENDER_API_KEY", "FTTC_DEMO_PASSWORD")):
        raise RuntimeError("Required demo environment secrets are missing")
    service_url = f"https://api.render.com/v1/services/{service_id}"
    bearer = "Bearer " + os.environ["RENDER_API_KEY"]
    service = request_json(service_url, bearer)
    if (service.get("autoDeploy") != "no" or service.get("branch") != "main"
            or service["serviceDetails"].get("url") != origin):
        raise RuntimeError("Check the service URL, main branch and disabled Render auto-deploy")

    migrate()
    if current_main() != sha:
        print(f"Skipping superseded {sha} after migration")
        return
    deploys = service_url + "/deploys"
    created = request_json(deploys, bearer, payload={"commitId": sha})
    deploy_id = created.get("id", "")
    if not re.fullmatch(r"dep-[a-z0-9]+", deploy_id):
        raise RuntimeError("Render did not return a deploy ID")
    print(f"Requested Render deploy {deploy_id} for {sha}", flush=True)
    deadline = time.monotonic() + 25 * 60
    while time.monotonic() < deadline:
        deploy = request_json(f"{deploys}/{deploy_id}", bearer)
        if deploy.get("id") != deploy_id:
            raise RuntimeError("Render returned a different deploy ID")
        status = deploy["status"]
        if status == "live":
            if deploy.get("commit", {}).get("id") != sha:
                raise RuntimeError("Live Render deploy differs from the checked commit")
            break
        if status not in PENDING:
            raise RuntimeError(f"Render deploy {deploy_id} stopped with status {status}")
        time.sleep(10)
    else:
        raise RuntimeError(f"Timed out waiting for Render deploy {deploy_id}")

    credentials = base64.b64encode(("demo:" + os.environ["FTTC_DEMO_PASSWORD"]).encode()).decode("ascii")
    live = request_json(f"{origin}/api/demo/version", "Basic " + credentials)
    if live.get("sha") != sha:
        raise RuntimeError("The HTTPS application returned a different commit")
    print(f"Verified {origin} at {sha} (Render {deploy_id})")


if __name__ == "__main__":
    try:
        release()
    except (RuntimeError, ValueError, KeyError, subprocess.SubprocessError) as error:
        raise SystemExit(f"Demo release failed: {error}") from None
