"""Offline AWS boundary and real BidiAgent dispatch fixtures."""

import ast
import asyncio
import importlib
from contextlib import asynccontextmanager
from copy import deepcopy
from types import SimpleNamespace

import boto3
import pytest
from botocore.client import BaseClient
from botocore.httpsession import URLLib3Session
from fastapi import WebSocketDisconnect
from moto import mock_aws
from strands.types._events import ToolResultEvent, ToolUseStreamEvent

import agent as application
from clients.dynamodb_client import DynamoDBClient


class ModelTransport:
    """Replace only the external model; the SDK runs its real event loop."""

    config = {}

    def __init__(self):
        self.events = asyncio.Queue()
        self.results = {}
        self.ready = asyncio.Event()
        self.specs = []
        self.counter = 0
        self.input_received = asyncio.Event()

    async def start(self, system_prompt=None, tools=None, messages=None, **kwargs):
        self.specs = tools
        self.ready.set()

    async def stop(self):
        pass

    async def receive(self):
        while True:
            yield await self.events.get()

    async def send(self, event):
        if isinstance(event, ToolResultEvent):
            result = event.tool_result
            self.results[result["toolUseId"]].set_result(result)
        else:
            self.input_received.set()

    async def call(self, name, **arguments):
        self.counter += 1
        tool_id = f"test-{self.counter}"
        result = asyncio.get_running_loop().create_future()
        self.results[tool_id] = result
        await self.events.put(
            ToolUseStreamEvent(
                delta={},
                current_tool_use={
                    "toolUseId": tool_id,
                    "name": name,
                    "input": arguments,
                },
            )
        )
        envelope = await asyncio.wait_for(result, timeout=5)
        if envelope["status"] == "error":
            return {"success": False, "message": envelope["content"][0]["text"]}
        # Strands 1.26.0 wraps ordinary dicts with str(), not JSON.
        return ast.literal_eval(envelope["content"][0]["text"])

    async def authenticate(self, name="Alice", ssn="1111"):
        return await self.call(
            "authenticate_patient",
            first_name=name,
            last_name="Example",
            ssn_last_four=ssn,
        )


class SocketTransport:
    """In-memory caller transport, with no ASGI server or browser."""

    query_params = {}

    def __init__(self):
        self.inputs = asyncio.Queue()
        self.outputs = []
        self.close_reason = None

    async def accept(self):
        pass

    async def receive_json(self):
        value = await self.inputs.get()
        if value is None:
            raise WebSocketDisconnect()
        return value

    async def send_json(self, value):
        self.outputs.append(value)

    async def close(self, code, reason):
        self.close_reason = reason


@pytest.fixture
def call_session(monkeypatch):
    @asynccontextmanager
    async def start():
        model = ModelTransport()
        socket = SocketTransport()
        monkeypatch.setattr(application, "BidiNovaSonicModel", lambda **kwargs: model)
        task = asyncio.create_task(application.websocket_endpoint(socket))
        try:
            await asyncio.wait_for(model.ready.wait(), timeout=5)
            yield model, socket
        finally:
            await socket.inputs.put(None)
            await asyncio.wait_for(task, timeout=5)
            assert socket.close_reason is None

    return start


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    for key, value in {
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
        "AWS_SESSION_TOKEN": "testing",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_REGION": "us-east-1",
        "AWS_EC2_METADATA_DISABLED": "true",
        "PATIENTS_TABLE": "Patients",
        "APPOINTMENTS_TABLE": "Appointments",
        "AVAILABLE_SLOTS_TABLE": "AvailableSlots",
    }.items():
        monkeypatch.setenv(key, value)

    def forbid_network(*args, **kwargs):
        raise AssertionError("Tests must never send real AWS HTTP requests")

    monkeypatch.setattr(URLLib3Session, "send", forbid_network)
    names = (
        "authenticate_patient",
        "confirm_appointment",
        "cancel_appointment",
        "find_available_slots",
        "book_appointment_slot",
        "record_health_update",
        "escalate_to_agent",
    )
    modules = [importlib.import_module(f"tools.{name}") for name in names]
    for module in modules:
        module._db_client = None
    modules[0]._failed_attempts.clear()
    modules[-1]._sns_client = None
    yield
    for module in modules:
        module._db_client = None
    modules[0]._failed_attempts.clear()
    modules[-1]._sns_client = None


@pytest.fixture
def aws(monkeypatch, offline):
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        definitions = (
            ("Patients", "PatientId", [("FirstLastSSNIndex", "FirstName", "LastName")]),
            ("Appointments", "AppointmentId", [("PatientIndex", "PatientId", None)]),
            (
                "AvailableSlots",
                "SlotId",
                [("ProviderDateIndex", "ProviderId", "SlotDate")],
            ),
        )
        for name, key, indexes in definitions:
            attributes = {key}
            gsis = []
            for index, partition, sort in indexes:
                attributes.add(partition)
                schema = [{"AttributeName": partition, "KeyType": "HASH"}]
                if sort:
                    attributes.add(sort)
                    schema.append({"AttributeName": sort, "KeyType": "RANGE"})
                gsis.append(
                    {
                        "IndexName": index,
                        "KeySchema": schema,
                        "Projection": {"ProjectionType": "ALL"},
                    }
                )
            resource.create_table(
                TableName=name,
                KeySchema=[{"AttributeName": key, "KeyType": "HASH"}],
                AttributeDefinitions=[
                    {"AttributeName": attr, "AttributeType": "S"}
                    for attr in sorted(attributes)
                ],
                BillingMode="PAY_PER_REQUEST",
                GlobalSecondaryIndexes=gsis,
            )
        db = DynamoDBClient()
        for patient, name, ssn in (
            ("patient-a", "Alice", "1111"),
            ("patient-b", "Bob", "2222"),
            ("patient-c", "Carol", "3333"),
        ):
            db.patients_table.put_item(
                Item={
                    "PatientId": patient,
                    "FirstName": name,
                    "LastName": "Example",
                    "SSNLast4": ssn,
                }
            )
        for letter in ("a", "b"):
            db.appointments_table.put_item(
                Item={
                    "AppointmentId": f"appointment-{letter}",
                    "PatientId": f"patient-{letter}",
                    "Status": "Scheduled",
                    "AppointmentDate": "2030-01-01",
                    "AppointmentTime": "09:00",
                    "ProviderId": f"provider-{letter}",
                    "ProviderName": f"Doctor {letter.upper()}",
                    "Reason": f"Private reason {letter}",
                }
            )
        db.appointments_table.put_item(
            Item={
                "AppointmentId": "ownerless",
                "Status": "Scheduled",
                "ProviderId": "provider-b",
                "ProviderName": "Doctor B",
            }
        )
        db.available_slots_table.put_item(
            Item={
                "SlotId": "slot-a",
                "ProviderId": "provider-a",
                "ProviderName": "Doctor A",
                "SlotDate": "2030-02-01",
                "SlotTime": "10:00",
                "Available": True,
            }
        )
        topic = boto3.client("sns").create_topic(Name="escalations")["TopicArn"]
        monkeypatch.setenv("ESCALATION_TOPIC_ARN", topic)
        boundary = SimpleNamespace(db=db, calls=[], before_call=None, after_call=None)
        original = BaseClient._make_api_call

        def aws_call(client, operation, parameters):
            service = client.meta.service_model.service_name
            boundary.calls.append((service, operation, deepcopy(parameters)))
            if boundary.before_call:
                boundary.before_call(service, operation, parameters)
            response = original(client, operation, parameters)
            if boundary.after_call:
                return boundary.after_call(service, operation, parameters, response)
            return response

        monkeypatch.setattr(BaseClient, "_make_api_call", aws_call)
        yield boundary


def side_effects(aws):
    return [
        call
        for call in aws.calls
        if call[1]
        in {
            "UpdateItem",
            "PutItem",
            "DeleteItem",
            "TransactWriteItems",
            "BatchWriteItem",
            "Publish",
        }
    ]
