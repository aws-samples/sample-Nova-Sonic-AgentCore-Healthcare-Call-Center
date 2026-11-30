"""Exercise authentication lifetime through real Bidi SDK dispatch."""

import asyncio
import threading

import pytest
from botocore.exceptions import ClientError

from conftest import side_effects
from test_sdk_ownership import TOOLS


@pytest.mark.parametrize("name,arguments", TOOLS[:-1])
def test_failed_reauthentication_revokes_previous_identity(
    aws, call_session, name, arguments
):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            assert (await model.authenticate("Bob", "wrong"))["success"] is False
            aws.calls.clear()
            assert (
                await model.call(name, appointment_id="appointment-a", **arguments)
            )["success"] is False
            assert aws.calls == []
            assert (await model.authenticate())["success"]
            assert (
                await model.call(name, appointment_id="appointment-a", **arguments)
            )["success"]

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "arguments",
    [
        {},
        {"first_name": "Bob", "last_name": "Example", "ssn_last_four": None},
        {"first_name": [], "last_name": "Example", "ssn_last_four": "2222"},
    ],
)
def test_sdk_validation_failure_revokes_previous_identity(aws, call_session, arguments):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            assert (await model.call("authenticate_patient", **arguments))[
                "success"
            ] is False
            aws.calls.clear()
            assert (
                await model.call("confirm_appointment", appointment_id="appointment-a")
            )["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["client_error", "unexpected_error"])
def test_authentication_exception_revokes_previous_identity(aws, call_session, failure):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]

            def fail(service, operation, parameters):
                if service == "dynamodb" and operation == "Query":
                    if failure == "client_error":
                        raise ClientError(
                            {
                                "Error": {
                                    "Code": "InternalServerError",
                                    "Message": "synthetic failure",
                                }
                            },
                            operation,
                        )
                    raise RuntimeError("synthetic failure")

            aws.before_call = fail
            assert (await model.authenticate("Bob", "2222"))["success"] is False
            aws.before_call = None
            aws.calls.clear()
            assert (
                await model.call("cancel_appointment", appointment_id="appointment-a")
            )["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())


def test_locked_out_reauthentication_does_not_preserve_old_identity(aws, call_session):
    async def scenario():
        async with call_session() as (model, _):
            for _ in range(3):
                assert (await model.authenticate("Bob", "wrong"))["success"] is False
            assert (await model.authenticate())["success"]
            assert (await model.authenticate("Bob", "2222"))["success"] is False
            aws.calls.clear()
            assert (
                await model.call("confirm_appointment", appointment_id="appointment-a")
            )["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())


def test_successful_reauthentication_replaces_identity(aws, call_session):
    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]
            assert (await model.authenticate("Bob", "2222"))["success"]
            aws.calls.clear()
            assert (
                await model.call("cancel_appointment", appointment_id="appointment-a")
            )["success"] is False
            assert side_effects(aws) == []
            assert (
                await model.call("confirm_appointment", appointment_id="appointment-b")
            )["success"]

    asyncio.run(scenario())


def test_patient_without_appointments_is_authenticated(aws, call_session):
    async def scenario():
        async with call_session() as (model, _):
            result = await model.authenticate("Carol", "3333")
            assert result["success"] is True
            assert result["appointment_id"] is None
            # A later appointment belonging to this verified patient is accessible.
            aws.db.appointments_table.put_item(
                Item={
                    "AppointmentId": "new-c",
                    "PatientId": "patient-c",
                    "Status": "Scheduled",
                }
            )
            assert (await model.call("confirm_appointment", appointment_id="new-c"))[
                "success"
            ]

    asyncio.run(scenario())


def test_parallel_calls_and_reconnection_do_not_share_identity(aws, call_session):
    async def scenario():
        async with call_session() as (alice, _), call_session() as (bob, _):
            assert (await alice.authenticate())["success"]
            aws.calls.clear()
            for name, arguments in TOOLS:
                assert (
                    await bob.call(name, appointment_id="appointment-a", **arguments)
                )["success"] is False
            assert aws.calls == []
            assert (await bob.authenticate("Bob", "2222"))["success"]
            aws.calls.clear()
            denied = await asyncio.gather(
                alice.call("cancel_appointment", appointment_id="appointment-b"),
                bob.call("cancel_appointment", appointment_id="appointment-a"),
            )
            assert all(result["success"] is False for result in denied)
            assert side_effects(aws) == []
            own = await asyncio.gather(
                alice.call("confirm_appointment", appointment_id="appointment-a"),
                bob.call("confirm_appointment", appointment_id="appointment-b"),
            )
            assert all(result["success"] for result in own)
            assert (await alice.authenticate("Bob", "wrong"))["success"] is False
            assert (
                await bob.call(
                    "record_health_update",
                    appointment_id="appointment-b",
                    health_update="Synthetic note",
                )
            )["success"]
        async with call_session() as (new_call, _):
            aws.calls.clear()
            assert (
                await new_call.call(
                    "confirm_appointment", appointment_id="appointment-a"
                )
            )["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())


def test_reauthentication_cannot_overtake_an_inflight_operation(aws, call_session):
    """Use a DB boundary barrier, not sleeps, to overlap the SDK's tool tasks."""
    entered = threading.Event()
    release = threading.Event()
    reauthentication_read = threading.Event()

    async def scenario():
        async with call_session() as (model, _):
            assert (await model.authenticate())["success"]

            def hold_write(service, operation, parameters):
                if operation == "Query" and parameters.get("TableName") == "Patients":
                    reauthentication_read.set()
                if (
                    operation == "UpdateItem"
                    and parameters.get("TableName") == "Appointments"
                ):
                    entered.set()
                    assert release.wait(timeout=5)

            aws.before_call = hold_write
            pending_write = asyncio.create_task(
                model.call(
                    "record_health_update",
                    appointment_id="appointment-a",
                    health_update="Before reauth",
                )
            )
            try:
                assert await asyncio.to_thread(entered.wait, 5)
                pending_auth = asyncio.create_task(model.authenticate("Bob", "wrong"))
                # Reauthentication must not reach AWS while the first write is held.
                # A bounded event wait lets the real SDK/thread pool make progress.
                assert not await asyncio.to_thread(reauthentication_read.wait, 0.5)
                assert not pending_auth.done()
            finally:
                release.set()
            assert (await pending_write)["success"]
            assert (await pending_auth)["success"] is False
            aws.before_call = None
            aws.calls.clear()
            assert (
                await model.call("confirm_appointment", appointment_id="appointment-a")
            )["success"] is False
            assert aws.calls == []

    asyncio.run(scenario())
