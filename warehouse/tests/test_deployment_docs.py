"""
Інструкція запуску в README й Dockerfile не розходиться з налаштуваннями застосунку.
"""

import os
import re
import subprocess
import sys

from django.conf import settings
from django.test import SimpleTestCase

from warehouse.forms import MAX_UPLOAD_SIZE_MB


class DeploymentDocsTests(SimpleTestCase):
    def read(self, name):
        return (settings.BASE_DIR / name).read_text(encoding="utf-8")

    def test_nginx_example_lets_the_largest_photo_through(self):
        limit = re.search(r"client_max_body_size (\d+)m;", self.read("README.md"))
        self.assertIsNotNone(limit)
        # Крім фото, у формі є інші поля
        self.assertGreater(int(limit[1]), MAX_UPLOAD_SIZE_MB)

    def test_docker_build_passes_every_required_setting(self):
        command = re.search(
            r"^RUN ((?:\w+=\S+ \\\n\s*)+)python manage\.py collectstatic",
            self.read("Dockerfile"),
            re.MULTILINE,
        )
        self.assertIsNotNone(command)
        env = {"PATH": os.environ.get("PATH", "")}
        env.update(re.findall(r"(\w+)=(\S+)", command[1]))
        # Значення з локального .env не мають приховати пропущене налаштування
        code = (
            "import dotenv; dotenv.load_dotenv = lambda *a, **k: False; "
            "import construction_crm.settings"
        )
        result = subprocess.run(
            [sys.executable, "-c", code],
            cwd=settings.BASE_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertEqual(result.returncode, 0, result.stderr[-500:])
