"""Trusted identity for one call, never populated from model tool arguments."""

import asyncio

from strands.experimental.hooks.events import (
    BidiAfterToolCallEvent,
    BidiBeforeToolCallEvent,
)
from strands.hooks import HookProvider, HookRegistry
from strands.types.tools import ToolContext


class PatientSession(HookProvider):
    """Serialize tool dispatch within one call, including SDK input validation.

    BidiAgent dispatches tools concurrently. Holding this gate across validation
    and execution prevents reauthentication from changing identity mid-operation.
    It is not a cross-call booking lock or an authentication rate limiter.
    """

    def __init__(self):
        self.patient_id = None
        self.closed = False
        self._dispatch_lock = asyncio.Lock()

    def register_hooks(self, registry: HookRegistry, **kwargs):
        registry.add_callback(BidiBeforeToolCallEvent, self.before_tool)
        registry.add_callback(BidiAfterToolCallEvent, self.after_tool)

    async def before_tool(self, event: BidiBeforeToolCallEvent):
        await self._dispatch_lock.acquire()
        if self.closed or event.invocation_state.get("patient_session") is not self:
            event.cancel_tool = "The call is no longer available."
        if event.tool_use["name"] == "authenticate_patient":
            # Clear even when the SDK rejects malformed inputs before the tool runs.
            self.patient_id = None

    def after_tool(self, event: BidiAfterToolCallEvent):
        self._dispatch_lock.release()

    def authenticate(self, patient_id: str):
        if self.closed or not isinstance(patient_id, str) or not patient_id.strip():
            raise PermissionError("Patient authentication is required.")
        self.patient_id = patient_id

    def require_patient_id(self) -> str:
        if self.closed or not self.patient_id:
            raise PermissionError("Patient authentication is required.")
        return self.patient_id

    def close(self):
        self.closed = True
        self.patient_id = None


def get_patient_session(tool_context: ToolContext) -> PatientSession:
    """Accept only the server-created object passed through SDK context."""
    session = tool_context.invocation_state.get("patient_session")
    if not isinstance(session, PatientSession) or session.closed:
        raise PermissionError("Patient authentication is required.")
    return session
