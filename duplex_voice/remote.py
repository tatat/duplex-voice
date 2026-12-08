"""The app on AgentCore Runtime, reached from a script: signed as the AWS identity, with no one to sign in.

People come in through the page, with a Cognito token, to the Runtime behind a JWT authorizer (web/src/direct.ts,
deploy/terraform/cognito.tf). A script such as scripts/room_client.py uses the other Runtime, which takes SigV4
instead (deploy/terraform/main.tf): the same image, the same rooms.

A room is one Runtime session, that is, one container: everyone in it talks to the same conversation.
"""

from __future__ import annotations

import json
from urllib.parse import quote

from . import aws

SESSION_HEADER = "X-Amzn-Bedrock-AgentCore-Runtime-Session-Id"


def room_session(room: str) -> str:
    """The Runtime session of a room: the same for everyone in it, and 33 characters at least (as the page makes it).

    The name's length goes before it, so that the filling at the end is not taken for part of a name: "demo" and
    "demo-" are two sessions."""
    return f"duplex-voice-room-{len(room)}-{room}".ljust(33, "-")


def signed(arn: str, region: str, profile: str | None, session: str) -> tuple[str, dict]:
    """The Runtime's WebSocket address, and the headers that prove who asks. Connect to the address exactly as
    it is (yarl's ``URL(url, encoded=True)``): left to itself, a library would write the ARN's colons back."""
    from botocore.auth import SigV4Auth
    from botocore.awsrequest import AWSRequest

    host = f"bedrock-agentcore.{region}.amazonaws.com"
    path = f"/runtimes/{quote(arn, safe='')}/ws"
    request = AWSRequest(method="GET", url=f"https://{host}{path}", headers={"host": host, SESSION_HEADER: session})
    credentials = aws.session(profile).get_credentials().get_frozen_credentials()
    SigV4Auth(credentials, "bedrock-agentcore", region).add_auth(request)
    return f"wss://{host}{path}", dict(request.headers)


def ask(arn: str, region: str, profile: str | None, session: str, payload: dict) -> dict:
    """What ``/invocations`` answers, as the page asks it (``{"op": "speakers", "room": …}``): the session's container wakes."""
    client = aws.session(profile).client("bedrock-agentcore", region_name=region)
    answer = client.invoke_agent_runtime(
        agentRuntimeArn=arn,
        runtimeSessionId=session,
        payload=json.dumps(payload).encode(),
        contentType="application/json",
    )
    return json.loads(answer["response"].read())
