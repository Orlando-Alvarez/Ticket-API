from fastapi.testclient import TestClient
from prometheus_client.parser import text_string_to_metric_families

from app.main import create_application


def get_metric_samples(client: TestClient, metric_name: str) -> list:
    response = client.get("/metrics")

    assert response.status_code == 200

    return [
        sample
        for family in text_string_to_metric_families(response.text)
        for sample in family.samples
        if sample.name == metric_name
    ]

def test_metrics_endpoint():
    with TestClient(create_application()) as client:
        response = client.get("/metrics")

        assert response.status_code == 200
        assert response.headers["content-type"].startswith("text/plain")
        assert "# TYPE http_requests_total counter" in response.text

def test_metrics_count_successful_requests():
    with TestClient(create_application()) as client:
        for _ in range(5):
            response = client.get("/api/v1/health")
            assert response.status_code == 200

        samples = get_metric_samples(client, "http_requests_total")

        matching_samples = [
            sample
            for sample in samples
            if sample.labels == {
                "handler": "/api/v1/health",
                "method": "GET",
                "status": "2xx",
            }
        ]

        assert len(matching_samples) == 1
        assert matching_samples[0].value == 5

def test_metrics_record_request_duration():
    with TestClient(create_application()) as client:
        response = client.get("/api/v1/health")

        assert response.status_code == 200

        counts = get_metric_samples(
            client,
            "http_request_duration_seconds_count",
        )

        matching_samples = [
            sample
            for sample in counts
            if sample.labels == {
                "handler": "/api/v1/health",
                "method": "GET",
            }
        ]

        assert len(matching_samples) == 1
        assert matching_samples[0].value == 1

def test_metrics_group_unknown_routes():
    with TestClient(create_application()) as client:
        for path in [
            "/invalid-route-1",
            "/invalid-route-2",
            "/invalid-route-3",
        ]:
            response = client.get(path)
            assert response.status_code == 404

        samples = get_metric_samples(client, "http_requests_total")

        assert len(samples) == 1
        assert samples[0].labels == {
            "handler": "none",
            "method": "GET",
            "status": "4xx",
        }
        assert samples[0].value == 3

def test_metrics_group_dynamic_routes():
    with TestClient(create_application()) as client:
        for ticket_id in [1, 2, 99999]:
            response = client.get(
                f"/api/v1/tickets/{ticket_id}"
            )
            assert response.status_code == 401

        samples = get_metric_samples(client, "http_requests_total")

        assert len(samples) == 1
        assert samples[0].labels == {
            "handler": "/api/v1/tickets/{ticket_id}",
            "method": "GET",
            "status": "4xx",
        }
        assert samples[0].value == 3

def test_metrics_exclude_internal_and_documentation_routes():
    with TestClient(create_application()) as client:
        response = client.get("/api/v1/health")
        assert response.status_code == 200

        before = get_metric_samples(
            client,
            "http_requests_total",
        )

        for path in [
            "/metrics",
            "/docs",
            "/redoc",
            "/openapi.json",
        ]:
            response = client.get(path)
            assert response.status_code == 200

        after = get_metric_samples(
            client,
            "http_requests_total",
        )

        assert before == after

def test_metrics_record_internal_server_errors():
    application = create_application()

    @application.get("/test-error")
    def trigger_error():
        raise RuntimeError("Simulated internal error")

    with TestClient(
        application,
        raise_server_exceptions=False,
    ) as client:
        response = client.get("/test-error")

        assert response.status_code == 500

        samples = get_metric_samples(
            client,
            "http_requests_total",
        )

        assert len(samples) == 1
        assert samples[0].labels == {
            "handler": "/test-error",
            "method": "GET",
            "status": "5xx",
        }
        assert samples[0].value == 1

def test_metrics_registry_is_isolated():
    with (
        TestClient(create_application()) as first_client,
        TestClient(create_application()) as second_client,
    ):
        response = first_client.get("/api/v1/health")
        assert response.status_code == 200

        first_samples = get_metric_samples(
            first_client,
            "http_requests_total",
        )

        second_samples = get_metric_samples(
            second_client,
            "http_requests_total",
        )

        assert len(first_samples) == 1
        assert first_samples[0].value == 1
        assert second_samples == []

        for _ in range(2):
            response = second_client.get("/api/v1/health")
            assert response.status_code == 200

        first_samples = get_metric_samples(
            first_client,
            "http_requests_total",
        )

        second_samples = get_metric_samples(
            second_client,
            "http_requests_total",
        )

        assert first_samples[0].value == 1
        assert second_samples[0].value == 2

def test_metrics_endpoint_is_hidden_from_openapi():
    with TestClient(create_application()) as client:
        response = client.get("/openapi.json")

        assert response.status_code == 200

        schema = response.json()

        assert "/metrics" not in schema["paths"]
        assert "/api/v1/health" in schema["paths"]
