"""An eventually consistent GSI must not authorize appointment disclosure."""

import asyncio
from copy import deepcopy

import pytest


@pytest.mark.parametrize(
    "change", ["other_owner", "deleted", "new_details", "cancelled"]
)
def test_authentication_checks_current_base_record_before_disclosure(
    aws, call_session, change
):
    stale = deepcopy(aws.db._get_appointment("appointment-a"))
    stale["Reason"] = "STALE PRIVATE DETAILS"
    if change == "deleted":
        aws.db.appointments_table.delete_item(Key={"AppointmentId": "appointment-a"})
    else:
        current = deepcopy(stale)
        current["Reason"] = "CURRENT PRIVATE DETAILS"
        current["ProviderName"] = "Current Provider"
        if change == "other_owner":
            current["PatientId"] = "patient-b"
        elif change == "cancelled":
            current["Status"] = "Cancelled"
        aws.db.appointments_table.put_item(Item=current)

    def stale_index(service, operation, parameters, response):
        if operation == "Query" and parameters.get("IndexName") == "PatientIndex":
            return {"Items": [stale]}
        return response

    aws.after_call = stale_index
    aws.calls.clear()

    async def scenario():
        async with call_session() as (model, _):
            result = await model.authenticate()
            assert result["success"] is True
            assert "STALE PRIVATE DETAILS" not in str(result)
            if change == "new_details":
                assert (
                    result["appointment_details"]["reason"] == "CURRENT PRIVATE DETAILS"
                )
                assert result["appointment_details"]["provider"] == "Current Provider"
            else:
                assert result["appointment_id"] is None
                assert result["appointment_details"] is None
                assert "CURRENT PRIVATE DETAILS" not in str(result)
                assert "Current Provider" not in str(result)
            reads = [
                params
                for _, op, params in aws.calls
                if op == "GetItem" and params.get("TableName") == "Appointments"
            ]
            assert reads and all(
                params.get("ConsistentRead") is True for params in reads
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("patient_id", [None, "", "   "])
def test_invalid_database_patient_identity_cannot_preserve_auth(
    aws, call_session, patient_id
):
    def malformed_patient(service, operation, parameters, response):
        if operation == "Query" and parameters.get("TableName") == "Patients":
            return {
                "Items": [
                    {"PatientId": patient_id, "FirstName": "Bob", "LastName": "Example"}
                ]
            }
        return response

    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            aws.after_call = malformed_patient
            assert (await model.authenticate("Bob", "2222"))["success"] is False
            aws.calls.clear()
            assert (
                await model.call("confirm_appointment", appointment_id="appointment-a")
            )["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())
