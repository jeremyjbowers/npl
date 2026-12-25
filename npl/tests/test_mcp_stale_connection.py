"""MCP over HTTP survives a Postgres connection the server already closed.

/mcp is a Starlette app beside Django, so close_old_connections() never runs
for it. A dead connection on the worker thread used to turn every keyed
request into a 500 until the app restarted.
"""

import psycopg2
from asgiref.sync import sync_to_async
from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings
from httpx import ASGITransport, AsyncClient

from npl import models
from npl.api_tokens import generate_token
from npl.mcp_app import services
from npl.mcp_app.db import db_sync
from npl.mcp_app.http_app import create_mcp_http_app

User = get_user_model()


@override_settings(ALLOWED_HOSTS=["*"])
class McpStaleConnectionTests(TransactionTestCase):
    def setUp(self):
        self.user = User.objects.create_user(email="stale@example.com", password="secret")
        models.Owner.objects.create(name="Stale Owner", email="stale@example.com", user=self.user)
        self.token, self.raw = generate_token(self.user, "agent", "read")
        self.app = create_mcp_http_app()

    def tearDown(self):
        # Hand the runner a usable connection for the flush between tests.
        connection.settings_dict["CONN_MAX_AGE"] = 0
        connection.settings_dict["CONN_HEALTH_CHECKS"] = False
        connection.close()

    async def _health(self):
        transport = ASGITransport(app=self.app)
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.get("/health", headers={"Authorization": f"Bearer {self.raw}"})

    async def test_keyed_health_after_driver_connection_closed(self):
        def close_driver_connection():
            connection.ensure_connection()
            connection.connection.close()

        await sync_to_async(close_driver_connection)()
        with self.assertLogs("npl.mcp_app.db", level="WARNING") as logs:
            resp = await self._health()
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["service"], "npl-mcp")
        self.assertTrue(any("already closed" in line for line in logs.output))
        await sync_to_async(self.token.refresh_from_db)()
        self.assertIsNotNone(self.token.last_used_at)

    async def test_keyed_health_after_server_drops_backend(self):
        def terminate_backend():
            # Persistent age, health checks off: only a failed query shows
            # Django that this backend is gone.
            connection.close()
            connection.settings_dict["CONN_MAX_AGE"] = None
            connection.settings_dict["CONN_HEALTH_CHECKS"] = False
            try:
                connection.ensure_connection()
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    pid = cursor.fetchone()[0]
                admin = psycopg2.connect(**connection.get_connection_params())
                admin.autocommit = True
                try:
                    with admin.cursor() as cursor:
                        cursor.execute("SELECT pg_terminate_backend(%s)", [pid])
                finally:
                    admin.close()
            finally:
                connection.settings_dict["CONN_MAX_AGE"] = 0

        await sync_to_async(terminate_backend)()
        with self.assertLogs("npl.mcp_app.db", level="WARNING") as logs:
            resp = await self._health()
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(
            any("reconnecting" in line or "already closed" in line for line in logs.output)
        )
        await sync_to_async(self.token.refresh_from_db)()
        self.assertIsNotNone(self.token.last_used_at)

    async def test_tool_query_after_driver_connection_closed(self):
        def close_driver_connection():
            connection.ensure_connection()
            connection.connection.close()

        await sync_to_async(close_driver_connection)()
        with self.assertLogs("npl.mcp_app.db", level="WARNING") as logs:
            data = await db_sync(services.list_teams)
        self.assertIn("teams", data)
        self.assertTrue(any("already closed" in line for line in logs.output))
