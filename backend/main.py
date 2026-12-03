# -*- coding: utf-8 -*-
"""冷链跨段 Litestar entry."""
from __future__ import annotations

import os
from pathlib import Path

from litestar import Litestar
from litestar.static_files import create_static_files_router

from routes_api import API_HANDLERS
from routes_pages import PAGE_HANDLERS
from seed import seed_data
from services.f12_case import ensure_bianmiao09

seed_data()
# cs_f12：幂等就位「汴苗匣09 释扣带超温」现场，供放行席四下与 race_cs_12 核验。
ensure_bianmiao09()

FRONTEND = Path(os.environ.get("COLDSPAN_FRONTEND", str(Path(__file__).resolve().parents[1] / "frontend")))

static_router = create_static_files_router(
    path="/static",
    directories=[FRONTEND],
    html_mode=False,
)

app = Litestar(
    route_handlers=[*PAGE_HANDLERS, *API_HANDLERS, static_router],
    debug=False,
)
