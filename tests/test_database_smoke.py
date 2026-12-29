"""Set RUN_DB_SMOKE=1 to require live, authenticated local databases."""

import os

import psycopg
import pytest
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from sqlalchemy.engine import make_url

from src.config import Settings


pytestmark = pytest.mark.skipif(
    os.getenv("RUN_DB_SMOKE") != "1", reason="Set RUN_DB_SMOKE=1 for local Compose tests"
)


def local_url(secret):
    url = make_url(secret.get_secret_value())
    if url.host != "127.0.0.1" or not url.username or not url.password:
        pytest.fail("Expected local database credentials", pytrace=False)
    return url


def test_postgres_authenticated():
    url = local_url(Settings().require_postgres().database_url)
    try:
        with psycopg.connect(
            host=url.host,
            port=url.port or 5432,
            dbname=url.database,
            user=url.username,
            password=url.password,
            connect_timeout=5,
        ) as conn:
            row = conn.execute("SELECT current_user, current_database()").fetchone()
            assert row == (url.username, url.database)
    except psycopg.Error:
        pytest.fail("PostgreSQL connection or query failed", pytrace=False)


def test_mongodb_authenticated():
    settings = Settings().require_mongodb()
    url = local_url(settings.mongodb_uri)
    try:
        with MongoClient(
            settings.mongodb_uri.get_secret_value(), directConnection=True, timeoutMS=5000
        ) as client:
            db = client[settings.mongodb_database]
            assert db.command("ping")["ok"] == 1
            users = db.command("connectionStatus")["authInfo"]["authenticatedUsers"]
            assert any(user["user"] == url.username for user in users)
    except PyMongoError:
        pytest.fail("MongoDB connection or command failed", pytrace=False)
