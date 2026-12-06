from pathlib import Path
from typing import Literal

from fastapi import FastAPI
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

app = FastAPI(title="FTTC PROF DEV HUB")


class Health(BaseModel):
    status: Literal["ok"]


@app.get("/api/health")
async def health() -> Health:
    return Health(status="ok")


app.mount("/", StaticFiles(directory=Path(__file__).parent / "static", html=True))
