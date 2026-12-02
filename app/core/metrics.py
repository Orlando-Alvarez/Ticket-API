from fastapi import FastAPI
from prometheus_client import CollectorRegistry
from prometheus_fastapi_instrumentator import Instrumentator


def configure_metrics(application: FastAPI) -> None:
    registry = CollectorRegistry()

    instrumentator = Instrumentator(
        registry=registry,
        should_group_status_codes=True,
        should_ignore_untemplated=False,
        should_group_untemplated=True,
        excluded_handlers=[
            r"^/metrics(?:/.*)?$",
            r"^/docs(?:/.*)?$",
            r"^/redoc(?:/.*)?$",
            r"^/openapi\.json$",
        ],
    )

    instrumentator.instrument(application)

    instrumentator.expose(
        application,
        endpoint="/metrics",
        include_in_schema=False,
    )
