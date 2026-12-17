"""Server entry point on the ITMO VM, behind Caddy. FTTC_SITE_MODE selects what the site serves.

pilot  - start page only; sign-in is closed until ITMO ID is connected.
demo   - the password-protected demo from docs/demo.md on its own database fttc_demo,
         separate from the pilot database. Only fictional data belongs there.
"""
import os
import sys

from sqlalchemy import create_engine

from .database import database_url
from .demo import DemoGate, DemoSettings
from .demo_seed import initialize
from .main import create_app

DEMO_DATABASE = "fttc_demo"


def site_mode() -> str:
    mode = os.environ.get("FTTC_SITE_MODE", "pilot")
    if mode not in ("pilot", "demo"):
        raise ValueError("FTTC_SITE_MODE must be pilot or demo")
    return mode


def application():
    if site_mode() == "pilot":
        return create_app()
    # The database runs on the internal Compose network, so the demo uses the
    # regular role URLs for a separate database instead of Neon's TLS endpoint.
    settings = DemoSettings(os.environ["FTTC_PUBLIC_HOSTNAME"], os.environ["FTTC_RELEASE_COMMIT"],
                            os.environ["FTTC_DEMO_PASSWORD"])
    return DemoGate(create_app(demo_url=database_url("fttc_app").set(database=DEMO_DATABASE),
                               public_origin="https://" + settings.hostname), settings)


def prepare_demo() -> None:
    """Load the demo example once; later runs keep what people changed during shows."""
    engine = create_engine(database_url("fttc_migrator").set(database=DEMO_DATABASE), hide_parameters=True)
    try:
        with engine.begin() as connection:
            print("Demo initialized" if initialize(connection) else "Demo already initialized")
    finally:
        engine.dispose()


if __name__ == "__main__":
    if sys.argv[1:] != ["prepare-demo"]:
        sys.exit("usage: python -m app.site prepare-demo")
    prepare_demo()
