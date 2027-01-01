# Vendored from PostFader FL Studio MCP (Apache-2.0), file fl_studio_mcp/parameter_failure.py.
# Upstream pinned commit: 480bedd1cde98fe272c5e02f66efd7aa83315d0b. modified: only these two comment lines added. See docs/VENDORED.md, fl_studio/bridge/LICENSE-POSTFADER.
"""Typed failure evidence, deliberately separate from successful write receipts."""
from typing import Any, Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator


class ParameterOutcome(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)
    schema_version: Literal['1.0']
    command: Literal['plugin.set_param','plugin.set_param_display','plugin.set_param_option']
    verified: Literal[False]
    status: Literal['interrupted']
    outcome: Literal['unknown']
    original_target_state: Literal['unknown']
    original_session: str
    request_id: int | None = None
    target: dict[str, Any] | None
    target_fingerprint: str | None
    parameter_index: int | None
    parameter_name: str | None
    before: dict[str, Any] | None
    last_observed_probe: dict[str, Any] | None
    last_requested_value: float | int | None
    setter_calls_started: int = Field(ge=0)
    setter_calls_returned: int = Field(ge=0)
    restore_calls_started: int = Field(ge=0)
    restore_attempted: bool
    restore_verified: bool | None
    undo_point_created: bool | None
    stage: str
    error_chain: list[dict[str, str]] = Field(min_length=1, max_length=6)

    @model_validator(mode='after')
    def counts_agree(self):
        if max(self.setter_calls_returned, self.restore_calls_started) > self.setter_calls_started:
            raise ValueError('Parameter failure counts contradict attempted setter calls')
        return self


class ParameterOperationFailure(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['interrupted'] = 'interrupted'
    verified: Literal[False] = False
    error: str
    parameter_outcome: ParameterOutcome


def mcp_parameter_failure(error):
    """An explicit MCP execution error, with a schema covered by the tool union."""
    from mcp.types import CallToolResult, TextContent
    data = ParameterOperationFailure(error=str(error), parameter_outcome=error.parameter_outcome)
    return CallToolResult(is_error=True, structured_content={'result':data.model_dump(mode='json')},
                          content=[TextContent(type='text', text=(
                              'Outcome unknown; do not retry automatically. '
                              f'Setter calls started: {data.parameter_outcome.setter_calls_started}.\n'
                              + data.model_dump_json()))])
