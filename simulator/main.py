import json
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel


class ServiceMetadata(BaseModel):
    service_id: str
    service_name: str
    owner: str
    service_type: str
    region: str
    data_classification: str
    persists_data: bool
    downstream_service_ids: list[str]


CONFIG_PATH = Path(__file__).with_name("services.json")


def create_app(service_records):
    services = {record["service_id"]: ServiceMetadata(**record) for record in service_records}
    app = FastAPI(title="ClaimGuard Simulator", openapi_url=None)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/services/gateway")
    def get_gateway() -> ServiceMetadata:
        return get_service("gateway")

    @app.get("/services/{service_id}")
    def get_service(service_id: str) -> ServiceMetadata:
        service = services.get(service_id)
        if service is None:
            raise HTTPException(status_code=404, detail="Service not found")
        return service

    return app


app = create_app(json.loads(CONFIG_PATH.read_text(encoding="utf-8")))
