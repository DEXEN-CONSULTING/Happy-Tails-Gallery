import io
import os
import time
from urllib.parse import quote

import boto3
from botocore.config import Config
from PIL import Image

BUCKET = os.getenv("S3_BUCKET", "")
URL_EXPIRES_SECONDS = int(os.getenv("S3_URL_EXPIRES_SECONDS", "604800"))
CACHE_CONTROL = "public, max-age=31536000, immutable"
MINI_SIZE = 400

signed_urls = {}
minis = set()

client = boto3.client(
    "s3",
    endpoint_url=os.getenv("S3_ENDPOINT") or None,
    region_name=os.getenv("S3_REGION", "auto"),
    aws_access_key_id=os.getenv("S3_ACCESS_KEY_ID"),
    aws_secret_access_key=os.getenv("S3_SECRET_ACCESS_KEY"),
    config=Config(signature_version="s3v4", s3={"addressing_style": os.getenv("S3_URL_STYLE", "virtual")}),
)


def mini_key(thumb_key: str):
    return f"minis/{thumb_key.removeprefix('thumbs/')}"


def put(key: str, data: bytes, content_type: str):
    client.put_object(Bucket=BUCKET, Key=key, Body=data, ContentType=content_type, CacheControl=CACHE_CONTROL)
    if key.startswith("thumbs/"):
        put_mini(key, data)


def put_mini(thumb_key: str, data: bytes):
    image = Image.open(io.BytesIO(data)).convert("RGB")
    image.thumbnail((MINI_SIZE, MINI_SIZE), Image.LANCZOS)
    buffer = io.BytesIO()
    image.save(buffer, "JPEG", quality=82, optimize=True, progressive=True)
    client.put_object(Bucket=BUCKET, Key=mini_key(thumb_key), Body=buffer.getvalue(), ContentType="image/jpeg", CacheControl=CACHE_CONTROL)
    minis.add(mini_key(thumb_key))


def url(key: str, download_name: str | None = None):
    cached = signed_urls.get((key, download_name))
    if cached and cached[1] > time.time():
        return cached[0]
    params = {"Bucket": BUCKET, "Key": key, "ResponseCacheControl": CACHE_CONTROL}
    if download_name:
        params["ResponseContentDisposition"] = f"attachment; filename*=UTF-8''{quote(download_name)}"
    signed = client.generate_presigned_url("get_object", Params=params, ExpiresIn=URL_EXPIRES_SECONDS)
    signed_urls[(key, download_name)] = (signed, time.time() + URL_EXPIRES_SECONDS / 2)
    return signed


def small_url(thumb_key: str):
    return url(mini_key(thumb_key) if mini_key(thumb_key) in minis else thumb_key)


def fill_minis():
    pages = client.get_paginator("list_objects_v2")
    minis.update(item["Key"] for page in pages.paginate(Bucket=BUCKET, Prefix="minis/") for item in page.get("Contents", []))
    for page in pages.paginate(Bucket=BUCKET, Prefix="thumbs/"):
        for item in page.get("Contents", []):
            if mini_key(item["Key"]) not in minis:
                put_mini(item["Key"], get(item["Key"]))


def delete(keys: list[str]):
    keys = keys + [mini_key(key) for key in keys if key.startswith("thumbs/")]
    for start in range(0, len(keys), 1000):
        batch = keys[start:start + 1000]
        client.delete_objects(Bucket=BUCKET, Delete={"Objects": [{"Key": key} for key in batch], "Quiet": True})


def get(key: str):
    return client.get_object(Bucket=BUCKET, Key=key)["Body"].read()
