# -*- coding: utf-8 -*-
"""Backward-compatible entry: delegates to test_ota_hardening."""
import asyncio

from test_ota_hardening import test_end_unreachable_success


if __name__ == "__main__":
    asyncio.run(test_end_unreachable_success())
