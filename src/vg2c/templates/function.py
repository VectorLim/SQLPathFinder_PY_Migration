"""Local Docker bridge to SOIMS v1.5. This connects to real services."""

from __future__ import annotations

import json
import os
from collections.abc import Callable

import docker

IMAGE_NAME = "amr-registry.caas.intel.com/soia/ng-icm-pcs-main-config:1.5"
RESULT_MARKER = "__RESULT__"


class Function_import:
    def __init__(self, facility: str) -> None:
        self.facility = facility
        self.client = docker.from_env()

    def _exec(self, code: str) -> dict[str, object]:
        # Keep credentials out of the command and use a private, disposable helper.
        env = {k: os.environ[k] for k in ("API_KEY", "API_CONFIG") if k in os.environ}
        program = (
            "from pathlib import Path\n"
            "import json, shutil\n"
            "cert = Path('IntelSHA256RootCA-Base64.crt')\n"
            "if not cert.exists():\n"
            "    shutil.copy('/usr/local/share/ca-certificates"
            "/IntelSHA256RootCA-base64.crt', cert)\n"
            + code
            + f"\nprint('{RESULT_MARKER}' + json.dumps(result))"
        )
        output = self.client.containers.run(
            IMAGE_NAME,
            entrypoint="python3",
            command=["-c", program],
            environment=env,
            working_dir="/app",
            remove=True,
        )
        result = json.loads(output.decode().rsplit(RESULT_MARKER, 1)[1])
        if not isinstance(result, dict):
            raise TypeError("Expected a mapping from the SOIMS helper")
        return result

    def import_remote_variable(self, module_name: str, variable_name: str) -> dict[str, object]:
        return self._exec(f"import {module_name}\nresult = {module_name}.{variable_name}")

    def import_remote_method(
        self, module_name: str, class_name: str, method_name: str
    ) -> Callable[..., dict[str, object]]:
        def call(*args: object) -> dict[str, object]:
            return self._exec(
                f"from {module_name} import {class_name}\n"
                f"from config import MARS\n"
                f"client = {class_name}(MARS[{self.facility!r}].split('_', 1)[0])\n"
                f"result = client.{method_name}(*json.loads({json.dumps(args)!r}))"
            )

        return call
