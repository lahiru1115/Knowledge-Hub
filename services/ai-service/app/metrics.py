"""AI tokens and estimated cost as OpenTelemetry metrics (NFR-OBS-03, Doc 02 §11).

The same figures as the usage table, recorded when they are written there. Data leaves the process only when an OTLP
endpoint is configured with the standard `OTEL_EXPORTER_OTLP_ENDPOINT` setting, as in the Core API. The labels are
the operation, provider and model: never a user.
"""

import logging

from opentelemetry.exporter.otlp.proto.http.metric_exporter import OTLPMetricExporter
from opentelemetry.metrics import MeterProvider, NoOpMeterProvider
from opentelemetry.sdk.metrics import MeterProvider as SdkMeterProvider
from opentelemetry.sdk.metrics.export import PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

log = logging.getLogger(__name__)

METER_NAME = "KnowledgeHub"  # the same as the Core API's


class _Instruments:
    def __init__(self, provider: MeterProvider) -> None:
        meter = provider.get_meter(METER_NAME)
        self.tokens = meter.create_counter("kh.ai.tokens", description="Tokens used by AI calls")
        self.cost = meter.create_counter("kh.ai.cost_usd", description="Estimated cost of AI calls in US dollars")


_instruments = _Instruments(NoOpMeterProvider())


def use(provider: MeterProvider) -> None:
    """Records into `provider` from now on."""
    global _instruments
    _instruments = _Instruments(provider)


def start(endpoint: str | None, protocol: str | None) -> SdkMeterProvider | None:
    """Starts exporting if an endpoint is configured. The caller shuts the result down, which sends what is left."""
    if not endpoint or not endpoint.strip():
        return None
    if protocol and protocol.strip() != "http/protobuf":
        log.warning("Metrics are not exported: the AI service supports only OTLP over http/protobuf")
        return None
    provider = SdkMeterProvider(
        resource=Resource.create({"service.name": "ai-service"}),
        metric_readers=[PeriodicExportingMetricReader(OTLPMetricExporter())],  # reads the OTEL_* settings itself
    )
    use(provider)
    return provider


def record_usage(operation: str, provider: str, model: str, tokens_in: int, tokens_out: int, cost_usd: float) -> None:
    if not tokens_in and not tokens_out:
        return  # nothing was used: a cached summary, or a question with no sources to send
    labels = {"operation": operation, "provider": provider, "model": model}
    _instruments.tokens.add(tokens_in, {**labels, "direction": "input"})
    _instruments.tokens.add(tokens_out, {**labels, "direction": "output"})
    _instruments.cost.add(cost_usd, labels)
