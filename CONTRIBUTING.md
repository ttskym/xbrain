# Contributing to xBrain

Thank you for your interest in contributing to **xBrain**!

## Development Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
```

## Before Opening a Pull Request

1. **Run Python unit tests**:
   ```bash
   MEM0_DIR=/tmp/mem0-test MEM0_TELEMETRY=false .venv/bin/pytest tests -q --ignore=tests/test_consolidation_integration.py
   ```
2. **Run macOS tests (when touching `apps/macos/`)**:
   ```bash
   cd apps/macos && swift run XBrainKitTestsRunner
   ```
3. **Run the productization guard**:
   ```bash
   python3 scripts/check_product_templates.py
   ```
   All release templates and code must stay free of personal paths, private RFC1918 IPs, and literal credentials.
4. **Keep bilingual docs in sync (when updating documentation)**:
   - Update both `README.md` (English default) and `README.zh-CN.md` (Simplified Chinese), preserving the `#remote-server-upgrade` anchor used by the macOS app.
