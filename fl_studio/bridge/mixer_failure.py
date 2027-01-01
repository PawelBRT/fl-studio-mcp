# Vendored from PostFader FL Studio MCP (Apache-2.0), file fl_studio_mcp/mixer_failure.py.
# Upstream pinned commit: 480bedd1cde98fe272c5e02f66efd7aa83315d0b. modified: two more commands in the list (effect slot on/off and mix). See docs/VENDORED.md, fl_studio/bridge/LICENSE-POSTFADER.
"""Typed mixer refusal/partial evidence, distinct from successful receipts."""
from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, model_validator

MixerCommand = Literal['mixer.set_volume','mixer.set_volume_db','mixer.set_pan',
    'mixer.set_mute','mixer.set_solo','mixer.set_arm','mixer.set_color',
    'mixer.set_stereo_separation','mixer.select_track','mixer.set_eq',
    'mixer.set_name','mixer.set_send','mixer.set_send_level','channel.route_to_mixer',
    'mixer.set_slot_enabled','mixer.set_slot_mix']


class MixerOutcome(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    schema_version: Literal['1.0']
    command: MixerCommand
    verified: Literal[False]
    status: Literal['refused','interrupted']
    outcome: Literal['not_executed','unknown']
    original_session: str = Field(pattern=r'^[0-9a-f]{32}$')
    request_id: int | None = Field(default=None, ge=0)
    handler_steps_started: int = Field(ge=0)
    handler_yields_completed: int = Field(ge=0)
    stage: Literal['before_handler','handler_entered']
    message: str = Field(max_length=2048)

    @model_validator(mode='before')
    @classmethod
    def exact_boolean(cls, value):
        if isinstance(value, dict) and value.get('verified') is not False:
            raise ValueError('Mixer failure verified must be exact false')
        return value

    @model_validator(mode='after')
    def consistent(self):
        if not 0 <= self.handler_steps_started - self.handler_yields_completed <= 1:
            raise ValueError('Mixer entered steps and completed yields are inconsistent')
        expected = ('refused','not_executed','before_handler') if self.handler_steps_started == 0 else (
            'interrupted','unknown','handler_entered')
        if (self.status,self.outcome,self.stage) != expected:
            raise ValueError('Mixer outcome contradicts handler entry evidence')
        return self


class MixerOperationFailure(BaseModel):
    model_config = ConfigDict(extra='forbid')
    status: Literal['not_executed','interrupted']
    verified: Literal[False] = False
    error: str
    mixer_outcome: MixerOutcome

    @model_validator(mode='after')
    def consistent(self):
        if (self.status == 'not_executed') != (self.mixer_outcome.outcome == 'not_executed'):
            raise ValueError('Mixer failure wrapper contradicts native evidence')
        return self


def mcp_mixer_failure(error):
    from mcp.types import CallToolResult, TextContent
    evidence = MixerOutcome.model_validate(error.mixer_outcome)
    data = MixerOperationFailure(status='not_executed' if evidence.outcome=='not_executed' else 'interrupted',
        error=str(error), mixer_outcome=evidence)
    return CallToolResult(is_error=True, structured_content={'result':data.model_dump(mode='json')},
        content=[TextContent(type='text',text=data.model_dump_json())])
