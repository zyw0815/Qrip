"""Guard the validated FastAPI/telemetry pair used by frozen installers (#111)."""
import importlib.metadata
from pathlib import Path
import unittest

import httpx
from fastapi import FastAPI


class DependencyCompatibilityTests(unittest.IsolatedAsyncioTestCase):
    def test_build_and_installed_telemetry_use_the_validated_version(self):
        requirements = (Path(__file__).resolve().parents[2] / 'python/requirements-build.txt').read_text()
        declarations = [line.split('#', 1)[0].strip() for line in requirements.splitlines()]
        self.assertIn('opentelemetry-api==1.45.3', declarations)
        self.assertEqual(importlib.metadata.version('opentelemetry-api'), '1.45.3')

    async def test_real_fastapi_request_exercises_native_telemetry(self):
        app = FastAPI()

        @app.get('/dependency-smoke')
        async def dependency_smoke():
            return {'status': 'ok'}

        # No mocked logger: 1.46 raises TypeError in FastAPI before routing.
        transport = httpx.ASGITransport(app=app, raise_app_exceptions=True)
        async with httpx.AsyncClient(transport=transport, base_url='http://dependency.test') as client:
            response = await client.get('/dependency-smoke')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {'status': 'ok'})


if __name__ == '__main__':
    unittest.main()
