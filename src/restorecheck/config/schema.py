"""JSON Schema of the configuration file, for editors and CI linters."""

from datetime import timedelta
from typing import Any

from pydantic.json_schema import GenerateJsonSchema

from restorecheck.config.models import RestorecheckConfig
from restorecheck.config.units import format_duration

SCHEMA_DIALECT = "https://json-schema.org/draft/2020-12/schema"


class _ConfigSchemaGenerator(GenerateJsonSchema):
    # Any matches pydantic's signature: a default can be any value a field accepts.
    def encode_default(self, dft: Any) -> Any:
        # Defaults are encoded without the field's serializer, which would turn 30 minutes into
        # "PT30M"; the file format writes durations as "30m".
        if isinstance(dft, timedelta):
            return format_duration(dft)
        return super().encode_default(dft)


def config_json_schema() -> dict[str, Any]:
    """JSON Schema (draft 2020-12) describing a configuration file as it is written."""
    # Any: a JSON Schema is an arbitrary JSON document.
    schema: dict[str, Any] = RestorecheckConfig.model_json_schema(
        schema_generator=_ConfigSchemaGenerator
    )
    return {"$schema": SCHEMA_DIALECT, **schema}
