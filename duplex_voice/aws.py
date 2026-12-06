"""Who this process is to AWS.

On a person's machine: what the AWS CLI would sign with, since it knows more kinds
of sign-in than the libraries do. Where there is no CLI (a container on AWS): the
role the container was given, as botocore finds it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import datetime


def exported(profile: str | None = None) -> dict:
    """``AccessKeyId``, ``SecretAccessKey``, and ``SessionToken`` and ``Expiration`` (ISO 8601) where there are any."""
    if shutil.which("aws"):
        command = ["aws", "configure", "export-credentials", "--format", "process"] + (["--profile", profile] if profile else [])
        return json.loads(subprocess.run(command, check=True, capture_output=True).stdout)
    global _session
    import boto3

    if _session is None:  # kept: it renews what it holds by itself
        _session = boto3.Session(profile_name=profile)
    found = _session.get_credentials()
    if found is None:
        raise RuntimeError("no AWS credentials: neither the AWS CLI nor a role for this container")
    frozen = found.get_frozen_credentials()
    expires = getattr(found, "_expiry_time", None)
    return {
        "AccessKeyId": frozen.access_key, "SecretAccessKey": frozen.secret_key, "SessionToken": frozen.token,
        "Expiration": expires.isoformat() if expires else None,
    }


_session = None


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
