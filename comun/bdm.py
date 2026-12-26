"""Connections for a local PostgreSQL catalog and an S3-compatible bucket."""
import os

S3_BUCKET = os.getenv("MUSE_BUCKET", "muse")


def conectare(autocommit=True):
    import psycopg
    return psycopg.connect(autocommit=autocommit)


def client_s3():
    import boto3
    from botocore.config import Config
    return boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT_URL"],
                        config=Config(s3={"addressing_style": "path"}))
