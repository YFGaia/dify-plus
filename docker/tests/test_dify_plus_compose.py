"""Render only checked-in Plus inputs in a disposable directory. No daemon or deployment data."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

DOCKER_DIR = Path(__file__).resolve().parents[1]
TOKENS = ("DIFY_AGENT_SERVER_SECRET_KEY", "DIFY_AGENT_API_TOKEN", "DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN")


class PlusComposeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix="dify-plus-compose-")
        self.addCleanup(temp.cleanup)
        self.project = Path(temp.name)
        for name in ("dify-plus", "local-build", "local-images"):
            shutil.copyfile(DOCKER_DIR / f"docker-compose.{name}.yaml", self.project / f"{name}.yaml")
        shutil.copyfile(DOCKER_DIR / ".env.example", self.project / ".env")
        self.env = {key: os.environ[key] for key in ("PATH", "HOME") if key in os.environ}
        self.env.update({key: f"test-{index}" for index, key in enumerate(TOKENS)})

    def render(self, overlay=None, missing=None, *, base="dify-plus.yaml"):
        command = ["docker", "compose", "--profile", "*", "-f", base]
        if overlay:
            command.extend(["-f", f"{overlay}.yaml"])
        result = subprocess.run(
            [*command, "config", "--format", "json"], cwd=self.project, env=self.env, capture_output=True, text=True
        )
        if missing:
            self.assertNotEqual(result.returncode, 0)
            self.assertIn(missing, result.stderr)
            return
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)["services"]

    def test_postgres_image_matches_upstream(self):
        shutil.copyfile(DOCKER_DIR / "docker-compose.yaml", self.project / "upstream.yaml")
        for source in (DOCKER_DIR / "envs").rglob("*.defaults"):
            target = self.project / source.relative_to(DOCKER_DIR)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(source, target)
        upstream = self.render(base="upstream.yaml")["db_postgres"]
        self.assertEqual(self.render()["db_postgres"]["image"], upstream["image"])

    def test_agent_v2_defaults_and_overrides(self):
        for overrides, expected in (
            ({}, "true"),
            ({"ENABLE_AGENT_V2": "false"}, "false"),
            ({"ENABLE_AGENT_V2": "false", "NEXT_PUBLIC_ENABLE_AGENT_V2": "true"}, "true"),
            ({"ENABLE_AGENT_V2": "true", "NEXT_PUBLIC_ENABLE_AGENT_V2": "false"}, "false"),
        ):
            with self.subTest(overrides=overrides), patch.dict(self.env, overrides):
                services = self.render()
                self.assertEqual(services["web"]["environment"]["NEXT_PUBLIC_ENABLE_AGENT_V2"], expected)
                for service in ("web", "api", "worker"):
                    self.assertEqual(services[service]["environment"]["ENABLE_AGENT_V2"], expected)

    def test_missing_agent_secrets_block_startup(self):
        for name in TOKENS:
            with self.subTest(name=name):
                value = self.env.pop(name)
                self.render(missing=name)
                self.env[name] = value

    def test_fork_precedence_and_credential_boundaries(self):
        with (self.project / ".env").open("a") as env:
            env.write("\nMIGRATION_ENABLED=true\nCELERY_WORKER_QUEUES=custom\nPASSWORD_PEPPER=sample\n")
            env.write("PLUGIN_DIFY_INNER_API_KEY=inner\nDIFY_AGENT_API_TOKEN=overridden\n")
        services = self.render()
        agent = services["agent_backend"]["environment"]
        sandbox = services["local_sandbox"]
        self.assertEqual(agent["DIFY_AGENT_API_TOKEN"], self.env["DIFY_AGENT_API_TOKEN"])
        self.assertEqual(agent["DIFY_AGENT_LOCAL_SANDBOX_AUTH_TOKEN"], sandbox["environment"]["SHELLCTL_AUTH_TOKEN"])
        self.assertIn("--require-auth-token", sandbox["command"])
        self.assertNotIn("default", sandbox["networks"])
        self.assertEqual(agent["DIFY_AGENT_INNER_API_KEY"], "inner")
        plugin = services["plugin_daemon"]
        self.assertEqual(plugin["environment"]["DIFY_INNER_API_KEY"], "inner")
        self.assertIn("init_permissions", plugin["depends_on"])
        for name in ("web", "plugin_daemon", "nginx", "local_sandbox", "agent_backend"):
            for key in ("PASSWORD_PEPPER", "AGENT_BACKEND_API_TOKEN"):
                self.assertNotIn(key, services[name]["environment"])
        for name in (
            "api",
            "api_websocket",
            "worker",
            "worker-gaia",
            "worker-dataset",
            "worker_external_agents",
            "worker_beat",
        ):
            env = services[name]["environment"]
            self.assertEqual(env["MIGRATION_ENABLED"], "false")
            self.assertEqual(env["PASSWORD_PEPPER"], "sample")
            self.assertEqual(env["AGENT_BACKEND_API_TOKEN"], agent["DIFY_AGENT_API_TOKEN"])
            self.assertEqual(env["INNER_API_KEY_FOR_PLUGIN"], "inner")
            self.assertEqual(services[name]["image"], services["migration"]["image"])
        self.assertEqual(services["worker"]["environment"]["CELERY_WORKER_QUEUES"], "custom")
        self.assertEqual(services["worker-gaia"]["environment"]["CELERY_WORKER_QUEUES"], "extend_high,extend_low")
        self.assertEqual(services["worker-dataset"]["environment"]["CELERY_WORKER_QUEUES"], "dataset,priority_dataset")
        external = services["worker_external_agents"]["environment"]
        self.assertNotIn("CELERY_WORKER_QUEUES", external)
        self.assertEqual(external["CELERY_WORKER_POOL"], "prefork")
        migration = services["migration"]
        self.assertEqual(migration["deploy"]["replicas"], 1)
        script = migration["command"][0]
        self.assertLess(script.index("flask db upgrade"), script.index("flask extend_db upgrade"))

    def test_agent_call_settings_are_shared_by_api_workers_and_beat(self):
        self.env.update(AGENT_CALL_CONCURRENT_LIMIT="3", ENABLE_AGENT_CALL_RECOVERY_TASK="false")
        services = self.render()
        for name in ("api", "worker", "worker_beat"):
            env = services[name]["environment"]
            self.assertEqual(env["AGENT_CALL_CONCURRENT_LIMIT"], "3")
            self.assertEqual(env["AGENT_CALL_EXECUTION_TIMEOUT_SECONDS"], "900")
            self.assertEqual(env["AGENT_CALL_DISPATCH_LEASE_SECONDS"], "120")
            self.assertEqual(env["AGENT_CALL_RECOVERY_INTERVAL_SECONDS"], "5")
            self.assertEqual(env["ENABLE_AGENT_CALL_RECOVERY_TASK"], "false")
            self.assertNotIn("DIFY_BUILDER_ENABLED", env)
            self.assertNotIn("ENABLE_DIFY_BUILDER_RECONCILER", env)
        self.assertNotIn("SERVER_CONSOLE_API_URL", services["web"]["environment"])

    def test_chroma_uses_only_explicit_external_client_settings(self):
        services = self.render()
        self.assertNotIn("chroma", services)
        api = services["api"]["environment"]
        self.assertEqual(api["CHROMA_HOST"], "")
        self.assertEqual(api["CHROMA_AUTH_CREDENTIALS"], "")

        self.env.update(CHROMA_HOST="private-chroma", CHROMA_AUTH_CREDENTIALS="test-client")
        self.env["CHROMA_SERVER_AUTHN_CREDENTIALS"] = "server-only"
        services = self.render()
        for name in ("api", "worker", "worker-dataset"):
            env = services[name]["environment"]
            self.assertEqual(env["CHROMA_HOST"], "private-chroma")
            self.assertEqual(env["CHROMA_AUTH_CREDENTIALS"], "test-client")
            self.assertNotIn("CHROMA_SERVER_AUTHN_CREDENTIALS", env)

    def test_local_images_and_root_build_context(self):
        for overlay in ("local-build", "local-images"):
            services = self.render(overlay)
            for name in ("api", "web", "agent_backend", "local_sandbox"):
                service = services[name]
                self.assertTrue(service["image"].endswith(":local"))
                self.assertEqual(service["pull_policy"], "never")
                if overlay == "local-build":
                    self.assertEqual(Path(service["build"]["context"]).resolve(), self.project.parent.resolve())
                    self.assertTrue((DOCKER_DIR.parent / service["build"]["dockerfile"]).is_file())
                else:
                    self.assertNotIn("build", service)
