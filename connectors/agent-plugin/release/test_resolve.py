"""Exercise the workflow entry point without contacting GitHub or git."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import resolve


class ResolveWorkflow(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name) / "outputs"
        self.env = {
            "GITHUB_EVENT_NAME": "pull_request",
            "GITHUB_REPOSITORY": "YFGaia/dify-plus",
            "GITHUB_REF": "refs/pull/168/merge",
            "GITHUB_SHA": "abc",
            "GITHUB_OUTPUT": str(self.output),
        }
        api = patch.object(resolve, "sh")
        self.api = api.start()
        self.addCleanup(api.stop)

    def resolve(self, *args):
        with patch.dict(os.environ, self.env, clear=True), patch.object(sys, "argv", ["resolve.py", *args]), \
                patch.object(resolve, "remote_head", return_value=None), patch("builtins.print"):
            resolve.main()
        return dict(line.split("=", 1) for line in self.output.read_text().splitlines())

    def test_pr_builds_from_official_releases_on_upstream_and_forks(self):
        self.api.return_value = json.dumps([
            [{"tag_name": "1.22.0", "assets": [{"name": "difyctl-v1.21.1-checksums.txt"}]}],
            [{"tag_name": "1.21.1", "assets": [{"name": "difyctl-v1.21.1-checksums.txt"}]}],
        ])
        for repo in ("langgenius/dify", "YFGaia/dify-plus"):
            with self.subTest(repo=repo):
                self.env["GITHUB_REPOSITORY"] = repo
                out = self.resolve("--dry-run")
                self.api.assert_called_once_with("gh", "api", "--paginate", "--slurp", "repos/langgenius/dify/releases")
                self.assertEqual((out["build"], out["publish"]), ("true", "false"))
                self.assertEqual((out["version"], out["difyctl_tag"]), ("1.21.1", "1.21.1"))
                self.api.reset_mock()
                self.output.unlink()

    def test_no_matching_official_checksums_fails(self):
        self.api.return_value = json.dumps([[
            {"tag_name": "1.22.0", "assets": []},
            {"tag_name": "1.21.1", "draft": True, "assets": [{"name": "difyctl-v1.21.1-checksums.txt"}]},
        ]])
        with self.assertRaisesRegex(SystemExit, "langgenius/dify.*checksums"):
            self.resolve("--dry-run")
        self.assertFalse(self.output.exists())

    def test_api_and_json_errors_fail_before_build(self):
        self.api.side_effect = [subprocess.CalledProcessError(1, ["gh", "api"]), "invalid json"]
        for reason in ("non-zero exit status", "Expecting value"):
            with self.subTest(reason=reason), self.assertRaisesRegex(SystemExit, reason):
                self.resolve("--dry-run")
            self.assertFalse(self.output.exists())

    def test_release_uses_event_tag_and_only_upstream_can_publish(self):
        payload = self.output.with_name("event.json")
        payload.write_text(json.dumps({"action": "released", "release": {"tag_name": "1.21.1"}}))
        self.env.update(GITHUB_EVENT_NAME="release", GITHUB_REF="refs/tags/1.21.1", GITHUB_EVENT_PATH=str(payload))
        for repo, publish in (("langgenius/dify", "true"), ("YFGaia/dify-plus", "false")):
            with self.subTest(repo=repo):
                self.env["GITHUB_REPOSITORY"] = repo
                out = self.resolve("--release-tag", "1.21.1")
                self.api.assert_not_called()
                self.assertEqual((out["difyctl_tag"], out["publish"]), ("1.21.1", publish))
                self.output.unlink()
