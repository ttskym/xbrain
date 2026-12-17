"""Pytest bootstrap.

mem0ai turns on PostHog telemetry the instant it is imported. `xbrain.mem_service` disables it
before its own `import mem0`, but a test module may import mem0 first (e.g. `mem0.configs.base`),
so the switch has to be set here, before any test module is collected.
"""

import os

os.environ.setdefault("MEM0_TELEMETRY", "false")
