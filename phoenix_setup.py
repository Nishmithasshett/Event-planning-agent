"""
Phoenix tracing setup for Event Planning Agent.
Call setup_phoenix() once at startup — it registers the global
OpenTelemetry tracer provider and auto-instruments LangChain.
"""

import os
import logging

logger = logging.getLogger(__name__)


def setup_phoenix():
    api_key = os.environ.get("PHOENIX_API_KEY")
    project_name = os.environ.get("PHOENIX_PROJECT_NAME", "event-planning-eval")
    endpoint = os.environ.get(
        "PHOENIX_COLLECTOR_ENDPOINT",
        "https://app.phoenix.arize.com/v1/traces",
    )

    if not api_key:
        logger.warning("PHOENIX_API_KEY not set — tracing disabled")
        return

    try:
        from phoenix.otel import register
        from openinference.instrumentation.langchain import LangChainInstrumentor

        # Register global tracer provider → sends spans to Phoenix Cloud
        tracer_provider = register(
            project_name=project_name,
            api_key=api_key,
            endpoint=endpoint,
            # Use batch processor for production — fewer HTTP round-trips
            batch=True,
        )

        # Auto-instrument all LangChain/LangGraph calls
        LangChainInstrumentor().instrument(tracer_provider=tracer_provider)

        logger.info(
            f"Phoenix tracing enabled → project='{project_name}' endpoint='{endpoint}'"
        )
        print(f"[Phoenix] Tracing active → project: {project_name}")

    except ImportError as e:
        logger.warning(f"Phoenix packages not installed, tracing disabled: {e}")
        print(f"[Phoenix] Import error: {e}")
        print("[Phoenix] Run: pip install arize-phoenix-otel openinference-instrumentation-langchain")

    except Exception as e:
        logger.error(f"Phoenix setup failed: {e}")
        print(f"[Phoenix] Setup failed: {e}")


if __name__ == "__main__":
    # Quick connectivity test
    import time
    from opentelemetry import trace

    setup_phoenix()

    tracer = trace.get_tracer(__name__)
    with tracer.start_as_current_span("phoenix-connection-test") as span:
        span.set_attribute("test", "hello-from-event-planner")

    time.sleep(3)  # allow BatchSpanProcessor to flush
    print("[Phoenix] Test span sent — check your Phoenix dashboard")