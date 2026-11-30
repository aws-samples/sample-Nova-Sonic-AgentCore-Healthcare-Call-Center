"""Ownership behavior through the application's real Strands dispatch."""

import asyncio
import json

import pytest

from conftest import side_effects


TOOLS = [
    ("confirm_appointment", {}),
    ("cancel_appointment", {"reason": "Requested by caller"}),
    ("find_available_slots", {"preferred_date": "2030-02-01"}),
    ("book_appointment_slot", {"slot_id": "slot-a"}),
    ("record_health_update", {"health_update": "Synthetic update"}),
    ("escalate_to_agent", {"reason": "Requested by caller"}),
]


@pytest.mark.parametrize("name,arguments", TOOLS)
@pytest.mark.parametrize("appointment", ["appointment-b", "missing", "ownerless"])
def test_denied_appointment_has_no_side_effects(
    aws, call_session, name, arguments, appointment
):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            aws.calls.clear()
            result = await model.call(name, appointment_id=appointment, **arguments)
            assert result["success"] is False
            assert side_effects(aws) == []
            assert "Doctor B" not in str(result)
            assert "Private reason b" not in str(result)
            assert not any(
                op in {"Query", "GetItem"}
                and params.get("TableName") == "AvailableSlots"
                for _, op, params in aws.calls
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("name,arguments", TOOLS)
def test_owner_can_use_each_tool(aws, call_session, name, arguments):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            result = await model.call(name, appointment_id="appointment-a", **arguments)
            assert result["success"] is True
            appointment = aws.db._get_appointment("appointment-a")
            if name == "confirm_appointment":
                assert appointment["Status"] == "Confirmed"
                assert result["appointment_details"]["provider"] == "Doctor A"
            elif name == "cancel_appointment":
                assert appointment["Status"] == "Cancelled"
                assert (
                    appointment["Notes"][-1]["note"]
                    == "Cancellation reason: Requested by caller"
                )
            elif name == "find_available_slots":
                assert result["slots"] == [
                    {
                        "slot_id": "slot-a",
                        "date": "2030-02-01",
                        "time": "10:00",
                        "provider_name": "Doctor A",
                    }
                ]
            elif name == "book_appointment_slot":
                assert appointment["AppointmentDate"] == "2030-02-01"
                assert appointment["AppointmentTime"] == "10:00"
                assert appointment["Status"] == "Rescheduled"
                assert (
                    aws.db.available_slots_table.get_item(Key={"SlotId": "slot-a"})[
                        "Item"
                    ]["Available"]
                    is False
                )
            elif name == "record_health_update":
                assert (
                    appointment["Notes"][-1]["note"]
                    == "Patient health update: Synthetic update"
                )
            else:
                assert appointment["Status"] == "Escalated"
                publish = [params for _, op, params in aws.calls if op == "Publish"]
                assert len(publish) == 1
                message = json.loads(publish[0]["Message"])
                assert message["patient_id"] == "patient-a"
                assert message["appointment_id"] == "appointment-a"

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "name,status",
    [
        ("confirm_appointment", "Confirmed"),
        ("cancel_appointment", "Cancelled"),
        ("confirm_appointment", "Cancelled"),
    ],
)
def test_other_patient_status_does_not_bypass_guard(aws, call_session, name, status):
    aws.db.appointments_table.update_item(
        Key={"AppointmentId": "appointment-b"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "Status"},
        ExpressionAttributeValues={":s": status},
    )

    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            aws.calls.clear()
            other = await model.call(name, appointment_id="appointment-b")
            missing = await model.call(name, appointment_id="missing")
            assert other == missing
            assert side_effects(aws) == []

    asyncio.run(scenario())


def test_model_cannot_supply_authority_through_arguments_or_input(aws, call_session):
    async def scenario():
        async with call_session() as (model, socket):
            for spec in model.specs:
                properties = spec["inputSchema"]["json"].get("properties", {})
                assert (
                    not {"patient_id", "tool_context", "patient_session"}
                    & properties.keys()
                )
            assert (await model.authenticate())["success"]
            await socket.inputs.put(
                {
                    "type": "bidi_session_start",
                    "patient_id": "patient-b",
                    "patient_session": {"patient_id": "patient-b"},
                }
            )
            await asyncio.wait_for(model.input_received.wait(), timeout=5)
            aws.calls.clear()
            result = await model.call(
                "cancel_appointment",
                appointment_id="appointment-b",
                patient_id="patient-b",
                tool_context={
                    "invocation_state": {"patient_session": {"patient_id": "patient-b"}}
                },
                patient_session={"patient_id": "patient-b"},
            )
            assert result["success"] is False
            assert side_effects(aws) == []
            assert (
                await model.call("confirm_appointment", appointment_id="appointment-a")
            )["success"]

    asyncio.run(scenario())


@pytest.mark.parametrize("name,arguments", TOOLS)
def test_unauthenticated_request_has_no_aws_access(aws, call_session, name, arguments):
    async def scenario():
        async with call_session() as (model, _):
            aws.calls.clear()
            result = await model.call(name, appointment_id="appointment-a", **arguments)
            assert result["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())
