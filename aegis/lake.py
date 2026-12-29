"""File storage for Parquet files and warehouse snapshots: MinIO/S3, or a folder for tests."""

import shutil
from pathlib import Path
from typing import Protocol
from urllib.parse import urlparse
from urllib.request import url2pathname

from aegis.config import Settings


class Lake(Protocol):
    def upload(self, source: Path, key: str) -> None: ...
    def download(self, key: str, target: Path) -> None: ...
    def exists(self, key: str) -> bool: ...


class LocalLake:
    def __init__(self, root: Path):
        self.root = root

    def upload(self, source: Path, key: str) -> None:
        target = self.root / key
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, target)

    def download(self, key: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(self.root / key, target)

    def exists(self, key: str) -> bool:
        return (self.root / key).is_file()


class S3Lake:
    def __init__(self, bucket: str, settings: Settings):
        import boto3
        from botocore.config import Config

        self.bucket = bucket
        self.client = boto3.client(
            "s3", endpoint_url=settings.s3_endpoint, region_name="us-east-1",
            aws_access_key_id=settings.s3_access_key, aws_secret_access_key=settings.s3_secret_key,
            config=Config(s3={"addressing_style": "path"}, connect_timeout=5, retries={"max_attempts": 3}),
        )

    def create_bucket(self) -> None:
        existing = [b["Name"] for b in self.client.list_buckets()["Buckets"]]
        if self.bucket not in existing:
            self.client.create_bucket(Bucket=self.bucket)

    def upload(self, source: Path, key: str) -> None:
        self.client.upload_file(str(source), self.bucket, key)

    def download(self, key: str, target: Path) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        self.client.download_file(self.bucket, key, str(target))

    def exists(self, key: str) -> bool:
        from botocore.exceptions import ClientError

        try:
            self.client.head_object(Bucket=self.bucket, Key=key)
            return True
        except ClientError as error:
            if error.response["Error"]["Code"] in ("404", "NoSuchKey"):
                return False
            raise


def open_lake(url: str, settings: Settings | None = None) -> Lake:
    parsed = urlparse(url)
    if parsed.scheme == "file":
        return LocalLake(Path(url2pathname(parsed.path)))
    if parsed.scheme == "s3":
        return S3Lake(parsed.netloc, settings or Settings())
    raise ValueError(f"Unsupported lake URL: {url}")
