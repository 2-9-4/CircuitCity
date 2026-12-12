from fastapi import FastAPI
from pydantic import BaseModel

from circuitcity import __version__

app = FastAPI(title="CircuitCity", version=__version__)


class Health(BaseModel):
    status: str
    version: str


@app.get("/health", response_model=Health)
def health() -> Health:
    return Health(status="ok", version=__version__)
