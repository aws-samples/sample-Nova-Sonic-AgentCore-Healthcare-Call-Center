"""Anonymous escalation preserves the existing help path without identity claims."""

import asyncio
import json

import pytest
from botocore.exceptions import ClientError


@pytest.mark.parametrize("appointment", ["UNKNOWN", ""])
def test_anonymous_escalation_never_reads_or_updates_appointments(
    aws, call_session, appointment
):
    async def scenario():
        async with call_session() as (model, _):
            aws.calls.clear()
            result = await model.call(
                "escalate_to_agent", appointment_id=appointment, reason="Please help"
            )
            assert result["success"]
            assert not any(service == "dynamodb" for service, _, _ in aws.calls)
            assert [op for _, op, _ in aws.calls] == ["Publish"]
            payload = json.loads(aws.calls[0][2]["Message"])
            assert payload["patient_id"] == "UNKNOWN"
            assert payload["appointment_id"] == "UNKNOWN"
            assert "24 hours" not in result["message"]
            assert "will call" not in result["message"]
            assert result["reference_number"] in payload["reason"]

    asyncio.run(scenario())


def test_failed_reauthentication_escalates_anonymously(aws, call_session):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            assert (await model.authenticate("Bob", "wrong"))["success"] is False
            aws.calls.clear()
            assert (
                await model.call(
                    "escalate_to_agent", appointment_id="appointment-a", reason="Help"
                )
            )["success"] is False
            assert aws.calls == []
            assert (
                await model.call(
                    "escalate_to_agent", appointment_id="UNKNOWN", reason="Help"
                )
            )["success"]
            assert [op for _, op, _ in aws.calls] == ["Publish"]
            payload = json.loads(aws.calls[0][2]["Message"])
            assert payload["patient_id"] == payload["appointment_id"] == "UNKNOWN"

    asyncio.run(scenario())


def test_authenticated_patient_can_request_help_without_an_appointment(
    aws, call_session
):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate("Carol", "3333"))["success"]
            aws.calls.clear()
            assert (
                await model.call(
                    "escalate_to_agent", appointment_id="UNKNOWN", reason="Help"
                )
            )["success"]
            assert [op for _, op, _ in aws.calls] == ["Publish"]
            payload = json.loads(aws.calls[0][2]["Message"])
            assert payload["patient_id"] == "patient-c"
            assert payload["appointment_id"] == "UNKNOWN"

    asyncio.run(scenario())


def test_sns_failure_does_not_report_success_or_callback(aws, call_session):
    def reject_publish(service, operation, parameters):
        if operation == "Publish":
            raise ClientError(
                {"Error": {"Code": "InternalError", "Message": "synthetic failure"}},
                operation,
            )

    async def scenario():
        async with call_session() as (model, _):
            aws.before_call = reject_publish
            result = await model.call(
                "escalate_to_agent", appointment_id="UNKNOWN", reason="Help"
            )
            assert result["success"] is False
            assert result["reference_number"] is None
            assert "will call" not in result["message"]

    asyncio.run(scenario())
