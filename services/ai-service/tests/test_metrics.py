import uuid
from collections.abc import Iterator

import pytest
from opentelemetry.metrics import NoOpMeterProvider
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import InMemoryMetricReader

from app import metrics
from app.db import make_engine
from app.indexing import IndexInput, IndexService
from app.pricing import CostCalculator, Price
from app.quota import UsageMeter

from .conftest import settings
from .fakes import ConceptEmbedder

MODEL = "metrics-test-model"


@pytest.fixture
def reader() -> Iterator[InMemoryMetricReader]:
    r = InMemoryMetricReader()
    metrics.use(MeterProvider(metric_readers=[r]))
    yield r
    metrics.use(NoOpMeterProvider())


def points(reader: InMemoryMetricReader, name: str) -> list[tuple[dict[str, object], float]]:
    data = reader.get_metrics_data()
    return [
        (dict(p.attributes or {}), p.value)
        for r in (data.resource_metrics if data else [])
        for s in r.scope_metrics
        for m in s.metrics
        if m.name == name
        for p in m.data.data_points
    ]


def test_usage_becomes_token_and_cost_counters(reader: InMemoryMetricReader) -> None:
    metrics.record_usage("chat", "claude", "m", 100, 20, 0.5)
    metrics.record_usage("chat", "claude", "m", 1, 2, 0.25)

    labels = {"operation": "chat", "provider": "claude", "model": "m"}
    assert sorted(points(reader, "kh.ai.tokens"), key=str) == [
        ({**labels, "direction": "input"}, 101),
        ({**labels, "direction": "output"}, 22),
    ]
    assert points(reader, "kh.ai.cost_usd") == [(labels, 0.75)]


def test_a_call_that_used_nothing_records_nothing(reader: InMemoryMetricReader) -> None:
    metrics.record_usage("summarize", "claude", "m", 0, 0, 0.0)

    assert points(reader, "kh.ai.tokens") == []


@pytest.mark.parametrize(("endpoint", "protocol"), [(None, None), ("", None), ("http://jaeger:4317", "grpc")])
def test_nothing_is_exported_without_a_usable_endpoint(endpoint: str | None, protocol: str | None) -> None:
    assert metrics.start(endpoint, protocol) is None


@pytest.mark.db
async def test_the_meter_records_what_a_finished_call_used(reader: InMemoryMetricReader) -> None:
    engine = make_engine(settings())
    meter = UsageMeter(engine, {}, "claude", CostCalculator({MODEL: Price(2.0, 10.0)}))
    user = uuid.uuid4()
    try:
        cancelled = await meter.reserve(user, "chat", MODEL)
        await meter.cancel(cancelled)
        r = await meter.reserve(user, "summarize", MODEL)
        await meter.finish(r, 1000, 100)
    finally:
        await engine.dispose()

    labels = {"operation": "summarize", "provider": "claude", "model": MODEL}
    assert points(reader, "kh.ai.cost_usd") == [(labels, pytest.approx(0.003))]


@pytest.mark.db
async def test_indexing_records_its_embedding_tokens(reader: InMemoryMetricReader) -> None:
    engine = make_engine(settings())
    user, resource = uuid.uuid4(), uuid.uuid4()
    index = IndexService(engine, ConceptEmbedder(), "free")
    try:
        await index.put(user, resource, IndexInput("A title", "Some words to embed", None, None, None))
        await index.delete(user, resource, forget=True)
    finally:
        await engine.dispose()

    [(labels, tokens), _] = sorted(points(reader, "kh.ai.tokens"), key=str)
    assert (labels["operation"], labels["direction"]) == ("embed", "input")
    assert tokens > 0
