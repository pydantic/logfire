# Native ARQ instrumentation

Instrument an explicit ArqRedis pool or Worker in place. Record enqueue and task invocation spans, propagate context through a reserved field in the serialized job envelope, preserve task arguments and application outcomes, and treat retries and cancellation as control flow. Capture no task arguments, results, or metrics.

Explicit object selection avoids global class patches and permits independent Logfire configurations. Repeated calls retain the first configuration. Instrument workers before running them. Instrumented producers remain compatible with uninstrumented workers because ARQ reads only its defined envelope fields.

Default pickle serialization carries context metadata under the reserved key `__logfire_trace_context__`, whose value is a string-to-string propagation carrier in the pickled job dictionary. Custom serializers receive their original input unchanged and do not inject context, preserving strict schema serializers. Workers may still extract metadata when their deserializer supports it. Wrap the configured serializer/deserializer without changing their invocation count. Keep per-job extracted context isolated with ContextVar state established around Worker.run_job. Copy worker function registrations before wrapping coroutines so shared registrations and other workers remain unaffected.

Verify real Redis jobs, full telemetry snapshots, errors, retries, duplicate IDs, positional and keyword enqueue, custom serialization, mixed instrumentation, context isolation, repeated installation, and configuration independence. No community instrumentor dependency, metrics, public uninstall API, or terminal job lifecycle tracking.
