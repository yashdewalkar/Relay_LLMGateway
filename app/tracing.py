from contextlib import contextmanager
import os

class Tracer:
    def __init__(self):
        self.provider=None
        self.tracer=None
        if os.getenv("OTEL_EXPORTER_OTLP_ENDPOINT"):
            from opentelemetry.sdk.trace import TracerProvider
            from opentelemetry.sdk.resources import Resource
            from opentelemetry.sdk.trace.export import BatchSpanProcessor
            from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter
            self.provider=TracerProvider(resource=Resource.create({"service.name":"relayllm"}))
            self.provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter()))
            self.tracer=self.provider.get_tracer("relayllm")
    @contextmanager
    def span(self,name,attrs):
        if self.tracer:
            with self.tracer.start_as_current_span(name,attributes=attrs,record_exception=False,set_status_on_exception=False) as span:
                yield span
        else:
            yield None
    def close(self):
        if self.provider: self.provider.shutdown()
