from fastapi.testclient import TestClient

from circuitcity import __version__
from circuitcity.api.app import app


def test_health():
    response = TestClient(app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": __version__}
