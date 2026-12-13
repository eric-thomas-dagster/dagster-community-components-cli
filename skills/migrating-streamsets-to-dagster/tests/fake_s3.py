"""An in-memory S3 behind boto3's Session, so the registry's aws_s3_resource (and dagster-aws's S3Resource under it) run for real and only the network is faked.

Both `dagster_aws.s3.utils.construct_s3_client` and the registry's path-style subclass build their client as
`boto3.session.Session(profile_name=...).resource("s3", ...).meta.client`; `install` replaces `boto3.session.Session` and records each `resource()` call's
keyword arguments (endpoint, credentials, botocore Config) in `FakeS3.sessions`."""
from __future__ import annotations

import datetime as dt
import io
from types import SimpleNamespace


class _Paginator:
    def __init__(self, s3):
        self.s3 = s3

    def paginate(self, Bucket, Prefix=""):
        keys = sorted(k for b, k in self.s3.objects if b == Bucket and k.startswith(Prefix))
        yield {"Contents": [{"Key": k, "LastModified": self.s3.objects[(Bucket, k)][1], "ETag": f'"etag-{k}"', "Size": len(self.s3.objects[(Bucket, k)][0])}
                            for k in keys]}


class _Client:
    def __init__(self, s3):
        self.s3 = s3
        self.meta = SimpleNamespace(events=SimpleNamespace(register=lambda *a, **k: None))

    def get_paginator(self, name):
        assert name == "list_objects_v2", name
        return _Paginator(self.s3)

    def get_object(self, Bucket, Key):
        data, _ = self.s3.objects[(Bucket, Key)]
        self.s3.reads.append(Key)
        return {"Body": io.BytesIO(data), "ContentType": "text/csv"}


class FakeS3:
    def __init__(self):
        self.objects: dict = {}
        self.sessions: list = []
        self.reads: list = []

    def put(self, bucket: str, key: str, data: bytes, when: dt.datetime | None = None):
        self.objects[(bucket, key.lstrip("/"))] = (data, when or dt.datetime(2020, 1, 2, tzinfo=dt.timezone.utc))

    def install(self, monkeypatch):
        import boto3
        fake = self

        class _Session:
            def __init__(self, profile_name=None, **kw):
                pass

            def resource(self, name, **kw):
                assert name == "s3"
                fake.sessions.append(kw)
                return SimpleNamespace(meta=SimpleNamespace(client=_Client(fake)))

        monkeypatch.setattr(boto3.session, "Session", _Session)
        return self

    def addressing_style(self, i: int = -1):
        cfg = self.sessions[i].get("config")
        return ((getattr(cfg, "s3", None) or {}).get("addressing_style")) if cfg is not None else None
