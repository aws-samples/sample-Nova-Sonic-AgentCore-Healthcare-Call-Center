"""DynamoDB condition behavior, including changes after the ownership read."""

import asyncio

import pytest

from conftest import side_effects
from test_sdk_ownership import TOOLS


@pytest.mark.parametrize("method", ["status", "notes", "booking"])
@pytest.mark.parametrize("owner", ["patient-b", "", None])
def test_database_client_requires_owner_even_without_tool_guard(aws, method, owner):
    aws.calls.clear()
    if method == "status":
        result = aws.db.update_appointment_status(
            "appointment-a", "Cancelled", patient_id=owner
        )
    elif method == "notes":
        result = aws.db.update_appointment_notes(
            "appointment-a", "Wrong patient", patient_id=owner
        )
    else:
        result = aws.db.book_slot("slot-a", "appointment-a", patient_id=owner)[
            "success"
        ]
    assert result is False
    assert aws.db._get_appointment("appointment-a")["Status"] == "Scheduled"
    assert "Notes" not in aws.db._get_appointment("appointment-a")
    assert (
        aws.db.available_slots_table.get_item(Key={"SlotId": "slot-a"})["Item"][
            "Available"
        ]
        is True
    )
    if method == "booking":
        assert side_effects(aws) == []


@pytest.mark.parametrize("method", ["status", "notes", "booking"])
def test_database_client_does_not_create_missing_appointment(aws, method):
    if method == "status":
        result = aws.db.update_appointment_status(
            "missing", "Confirmed", patient_id="patient-a"
        )
    elif method == "notes":
        result = aws.db.update_appointment_notes(
            "missing", "Note", patient_id="patient-a"
        )
    else:
        result = aws.db.book_slot("slot-a", "missing", patient_id="patient-a")[
            "success"
        ]
    assert result is False
    assert aws.db._get_appointment("missing") is None
    assert (
        aws.db.available_slots_table.get_item(Key={"SlotId": "slot-a"})["Item"][
            "Available"
        ]
        is True
    )


@pytest.mark.parametrize(
    "name,arguments", [tool for tool in TOOLS if tool[0] != "find_available_slots"]
)
@pytest.mark.parametrize("race", ["owner_changed", "deleted"])
def test_write_time_condition_protects_appointment(
    aws, call_session, name, arguments, race
):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]

            def concurrent_writer(service, operation, parameters):
                appointment_update = (
                    operation == "UpdateItem"
                    and parameters.get("TableName") == "Appointments"
                )
                if not appointment_update and operation != "TransactWriteItems":
                    return
                aws.before_call = None
                if race == "deleted":
                    aws.db.appointments_table.delete_item(
                        Key={"AppointmentId": "appointment-a"}
                    )
                else:
                    aws.db.appointments_table.update_item(
                        Key={"AppointmentId": "appointment-a"},
                        UpdateExpression="SET PatientId = :owner",
                        ExpressionAttributeValues={":owner": "patient-b"},
                    )

            aws.calls.clear()
            aws.before_call = concurrent_writer
            result = await model.call(name, appointment_id="appointment-a", **arguments)
            assert result["success"] is False
            assert not any(op == "Publish" for _, op, _ in aws.calls)
            appointment = aws.db._get_appointment("appointment-a")
            if race == "deleted":
                assert appointment is None
            else:
                assert appointment["PatientId"] == "patient-b"
                assert appointment["Status"] == "Scheduled"
                assert appointment["AppointmentDate"] == "2030-01-01"
                assert "Notes" not in appointment
            if name == "book_appointment_slot":
                slot = aws.db.available_slots_table.get_item(Key={"SlotId": "slot-a"})[
                    "Item"
                ]
                assert slot["Available"] is True

    asyncio.run(scenario())


def test_slot_taken_before_transaction_does_not_reschedule_appointment(
    aws, call_session
):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            original = aws.db._get_appointment("appointment-a")

            def concurrent_writer(service, operation, parameters):
                if operation != "TransactWriteItems":
                    return
                aws.before_call = None
                aws.db.available_slots_table.update_item(
                    Key={"SlotId": "slot-a"},
                    UpdateExpression="SET Available = :taken",
                    ExpressionAttributeValues={":taken": False},
                )

            aws.before_call = concurrent_writer
            result = await model.call(
                "book_appointment_slot",
                appointment_id="appointment-a",
                slot_id="slot-a",
            )
            assert result["success"] is False
            assert aws.db._get_appointment("appointment-a") == original
            assert (
                aws.db.available_slots_table.get_item(Key={"SlotId": "slot-a"})["Item"][
                    "Available"
                ]
                is False
            )
            assert not any(op == "Publish" for _, op, _ in aws.calls)

    asyncio.run(scenario())
