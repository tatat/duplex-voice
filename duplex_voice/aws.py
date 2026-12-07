"""Who this process is to AWS: what botocore finds for the profile, as the AWS CLI would.

On a person's machine that is the profile (``aws login``, SSO, keys, ``credential_process``);
in a container on AWS, the role the container was given. botocore renews what it holds by itself.
"""

from __future__ import annotations

import threading
from datetime import datetime

import boto3

_sessions: dict[str | None, boto3.Session] = {}
_lock = threading.Lock()  # asked from the event loop's executor threads, several at once


def session(profile: str | None = None) -> boto3.Session:
    """One for each profile, kept: what it holds is renewed when it runs out."""
    with _lock:
        if profile not in _sessions:
            _sessions[profile] = boto3.Session(profile_name=profile)
        return _sessions[profile]


def exported(profile: str | None = None) -> dict:
    """``AccessKeyId``, ``SecretAccessKey``, and ``SessionToken`` and ``Expiration`` (ISO 8601) where there are any:
    for the libraries that are not built on botocore."""
    found = session(profile).get_credentials()
    if found is None:
        raise RuntimeError("no AWS credentials: neither a profile nor a role for this container")
    frozen = found.get_frozen_credentials()
    expires = getattr(found, "_expiry_time", None)
    return {
        "AccessKeyId": frozen.access_key, "SecretAccessKey": frozen.secret_key, "SessionToken": frozen.token,
        "Expiration": expires.isoformat() if expires else None,
    }


class Resolver:
    """The same, for the clients built on smithy (Bedrock's two-way streams): asked again before each request."""

    def __init__(self, profile: str | None = None) -> None:
        self.profile = profile

    async def get_identity(self, *, properties=None):
        import asyncio

        from smithy_aws_core.identity import AWSCredentialsIdentity

        found = await asyncio.get_running_loop().run_in_executor(None, exported, self.profile)
        return AWSCredentialsIdentity(
            access_key_id=found["AccessKeyId"], secret_access_key=found["SecretAccessKey"], session_token=found.get("SessionToken"),
            expiration=datetime.fromisoformat(found["Expiration"]) if found.get("Expiration") else None,
        )


def secret(name: str, region: str, profile: str | None = None) -> str:
    """The text of a Secrets Manager secret (its ARN or name)."""
    return session(profile).client("secretsmanager", region_name=region).get_secret_value(SecretId=name)["SecretString"]
