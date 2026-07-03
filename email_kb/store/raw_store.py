"""Immutable raw archive of canonical messages, keyed by Message-ID hash.

Lets extraction/embedding be re-run when models or prompts change WITHOUT
re-fetching from Graph or re-parsing PSTs. Backends: local filesystem or S3/MinIO.
"""
from __future__ import annotations

import json
import os
from typing import Iterator, Optional

from ..models import CanonicalMessage


class RawStore:
    def __init__(self, backend: str = "local", local_dir: str = "./data/raw",
                 s3_kwargs: Optional[dict] = None, bucket: str = "email-kb-raw"):
        self.backend = backend
        self.local_dir = local_dir
        self.bucket = bucket
        if backend == "local":
            os.makedirs(local_dir, exist_ok=True)
        else:
            import boto3
            self._s3 = boto3.client("s3", **(s3_kwargs or {}))
            try:
                self._s3.head_bucket(Bucket=bucket)
            except Exception:  # noqa: BLE001
                self._s3.create_bucket(Bucket=bucket)

    def put(self, msg: CanonicalMessage) -> None:
        blob = json.dumps(msg.to_dict(), ensure_ascii=False).encode("utf-8")
        if self.backend == "local":
            with open(os.path.join(self.local_dir, msg.key() + ".json"), "wb") as f:
                f.write(blob)
        else:
            self._s3.put_object(Bucket=self.bucket, Key=msg.key() + ".json", Body=blob)

    def get(self, key: str) -> Optional[CanonicalMessage]:
        try:
            if self.backend == "local":
                with open(os.path.join(self.local_dir, key + ".json")) as f:
                    data = json.load(f)
            else:
                obj = self._s3.get_object(Bucket=self.bucket, Key=key + ".json")
                data = json.loads(obj["Body"].read())
        except Exception:  # noqa: BLE001
            return None
        return CanonicalMessage(**data)

    def iter_all(self) -> Iterator[CanonicalMessage]:
        if self.backend == "local":
            for name in os.listdir(self.local_dir):
                if name.endswith(".json"):
                    m = self.get(name[:-5])
                    if m:
                        yield m
        else:
            paginator = self._s3.get_paginator("list_objects_v2")
            for page in paginator.paginate(Bucket=self.bucket):
                for obj in page.get("Contents", []):
                    m = self.get(obj["Key"][:-5])
                    if m:
                        yield m

    def delete(self, key: str) -> None:
        if self.backend == "local":
            p = os.path.join(self.local_dir, key + ".json")
            if os.path.exists(p):
                os.remove(p)
        else:
            self._s3.delete_object(Bucket=self.bucket, Key=key + ".json")
