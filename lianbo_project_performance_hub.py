import streamlit as st
import streamlit.components.v1 as components
import pandas as pd
import numpy as np
import importlib
import gspread
import contextlib as _contextlib
import ui_theme as ui
from ui_theme import theme_css
try:
    import oee_insights as oi
except ImportError:  # oee_insights.py not uploaded yet
    oi = None

# Files that are older than this application version (shown to the admin).
OUTDATED_SUPPORT_FILES = []
try:
    # v11.1: all code files live next to this file (no folders needed for upload).
    from google_sheets_engine import (
        install_google_sheets_engine,
        clear_google_sheets_read_cache,
        fresh_reads,
    )
except ImportError:
    try:
        from core.google_sheets_engine import (
            install_google_sheets_engine,
            clear_google_sheets_read_cache,
            fresh_reads,
        )
    except ImportError:
        # An older core/google_sheets_engine.py is still in the repository. The app
        # keeps working (without live-read protection) instead of crashing.
        from core.google_sheets_engine import (
            install_google_sheets_engine,
            clear_google_sheets_read_cache,
        )

        def fresh_reads():
            return _contextlib.nullcontext()

        OUTDATED_SUPPORT_FILES.append("google_sheets_engine.py")

if not hasattr(ui, "headline_html") and hasattr(ui, "drill_card_html"):
    OUTDATED_SUPPORT_FILES.append("ui_theme.py")
if not hasattr(ui, "drill_card_html"):
    # Old ui_theme.py in the repository: keep the app running with a plain card.
    import html as _ui_html

    def _plain_drill_card(title, badge, data):
        tiles = " · ".join(f"{t.get('label')}: {t.get('value')}" for t in data.get("tiles", []))
        return f"<div><b>{_ui_html.escape(str(title))}</b><br>{_ui_html.escape(tiles)}</div>"

    ui.drill_card_html = _plain_drill_card
    ui.drill_empty_html = lambda title, message: f"<div><b>{_ui_html.escape(str(title))}</b> — {_ui_html.escape(str(message))}</div>"
    OUTDATED_SUPPORT_FILES.append("ui_theme.py")

# Install a process-wide cache/rate limiter before any worksheet is read.
GOOGLE_SHEETS_ENGINE = install_google_sheets_engine()


def _live_reads(func):
    """Decorator: every sheet read inside a write path sees the live sheet.

    Row numbers used for updates are computed from these reads, so they must
    never come from the cache.
    """
    import functools as _functools

    @_functools.wraps(func)
    def wrapper(*args, **kwargs):
        with fresh_reads():
            return func(*args, **kwargs)
    return wrapper

from google.oauth2.service_account import Credentials
import base64
import os
import re
import unicodedata
import requests
import hmac
import json
import hashlib
import html
import math
import secrets
import threading
import time as time_module
import uuid


class _LazyModule:
    """Import heavy optional UI modules only when the selected page needs them."""

    def __init__(self, module_name):
        self.module_name = module_name
        self._module = None

    def __getattr__(self, name):
        if self._module is None:
            self._module = importlib.import_module(self.module_name)
        return getattr(self._module, name)


px = _LazyModule("plotly.express")
go = _LazyModule("plotly.graph_objects")

try:
    import extra_streamlit_components as stx
except Exception:
    stx = None
try:
    from missing_work_service import calculate_monthly_penalty
except ImportError:
    from services.missing_work_service import calculate_monthly_penalty
try:
    from activity_data_layer import (
        ALL_ACTIVITY_COLUMNS, all_activities_to_kpi_raw, normalize_app_rows,
        normalize_forms_rows, normalize_forms_rows_detailed, rows_to_matrix, person_name_key,
        parse_date_value, parse_time_value, detect_slash_date_order,
    )
except ImportError as _activity_import_error:
    st.error(
        "Fajl **activity_data_layer.py** u GitHub repozitorijumu je stara verzija. "
        "Zameni ga verzijom iz paketa v9.9.0 (kao i core/google_sheets_engine.py, "
        "services/missing_work_service.py i email_service.py), pa osveži aplikaciju."
    )
    st.caption(f"Detalj: {_activity_import_error}")
    st.stop()

# Automatic checks run whenever the deployed app is awake/used. For guaranteed 11:00 delivery,
# keep the Streamlit deployment active or invoke the manual check functions from an external scheduler.
from io import BytesIO
from zoneinfo import ZoneInfo
from datetime import time, date, timedelta, datetime

st.set_page_config(page_title="Lianbo Project Performance Hub", page_icon="📊", layout="wide")
if oi is None:
    st.error("Nedostaje fajl oee_insights.py u GitHub repozitorijumu. Postavi ga iz paketa v11 (isti folder kao glavni fajl).")
    st.stop()
if not hasattr(ui, "headline_html"):
    st.error("U GitHub repozitorijumu je stari ui_theme.py. Postavi ui_theme.py iz paketa v11 (isti folder kao glavni fajl).")
    st.stop()

# Browser cookie manager used by the real Remember me option.
class _LazyCookieManager:
    """The cookie component is created only when a cookie is really needed
    (login page, login, logout). Creating it on every run rendered an extra
    browser component on every click, caused an extra script run on every page
    and the "trouble loading the cookie_manager component" warning."""

    def __init__(self):
        self._instance = None

    def _manager(self):
        if self._instance is None:
            self._instance = stx.CookieManager(key="lianbo_cookie_manager")
        return self._instance

    def get_all(self, *args, **kwargs):
        return self._manager().get_all(*args, **kwargs)

    def get(self, *args, **kwargs):
        return self._manager().get(*args, **kwargs)

    def set(self, *args, **kwargs):
        return self._manager().set(*args, **kwargs)

    def delete(self, *args, **kwargs):
        return self._manager().delete(*args, **kwargs)


COOKIE_MANAGER = _LazyCookieManager() if stx is not None else None
REMEMBER_COOKIE_NAME = "lianbo_project_hub_remember"
REMEMBER_DAYS = 30
PASSWORD_HASH_SCHEME = "pbkdf2_sha256"
PASSWORD_HASH_ITERATIONS = 600_000
LOGIN_MAX_ATTEMPTS = 5
LOGIN_ATTEMPT_WINDOW_SEC = 15 * 60

APP_VERSION = "v13.1.0"
TARGET_ACTIVITIES_PER_DAY = 4
BACKGROUND_IMAGE = "project_department.jpg"
APP_LOGO_BASE64 = "iVBORw0KGgoAAAANSUhEUgAAAUAAAABMCAMAAAAr+55XAAAAkFBMVEXsXljxl5NSZJ1dq9Oi0ugrZqEnoNM5InIIgruYrMvlGA9njrmJlbrU1+PrQzs2PIFGM3tzxeXvg33ButGGeaf2wb5RO4L+/v4mVpUCmtIZU5UWTI8CeLTw6exUeaoCicTP2ecEaaYwR4npNy+puNL51tVBKnXmIxvV5vGQpsf1t7T3yMa5x9znKyNriLQ7NHu67e2TAAAAMHRSTlP///////////////////////////////////////////////////////////////9Ppz/1AAAPl0lEQVR42u2cC3uiOBeAuaqIaC8zA8WGYoVyUen//3ffOScXEsWK03Z3n89mn53BkATy5lxDdq34YvFcV/vlPomiV05cL77RYl1qULuTp6f7/vf9RADU6rynp4lb/wAcwucBr4kubfdPpwAnT9jqvv4BeKq9HNak11BvMqbqByCWSElbL4K1onVfR8dm8ekG9fgjgJKVEi7Pu3cnsnICnsPD6lpr9gPwHMF7oNdLmgI2uQeoExPzNxeW5xda5Dn7gufkef1pgOheJZtTegri04BfGfmSERMvaxAy/9bKvlmEmeOEYVMMz44VTdg5TgYN2An40VhZEdAoXdjs2acA1mexDaK8VoHrzs/CLMtC39n3b9/5WIclP5pWl6xlSbPmdGp1k6WyQXLcoEmcTCthFxb5ML0w658Dw0SfCWM0Jf56fnGeAQkoyTopegoO1UGlvzcaA740kSVdJ93x84oO8KkGadIZ/UP+LFWgzdAi7LuE3+QF+mRN/YlA2iT4Ao7WE8U9Znu9Acwz+Zp+D5CpSmdvwk6Mkq4zc2KFr02cGhgDLMy7BCfpjgiyxteXSaxEln8iE1FK/PICoYtXq5eu6xrcCtRKtn8DMB0CmA4APOGHDTpDdJKTFuvsQ4DI2CRYd6eD0Erkfw3wHhBReRrMdzEslA2uz4fHA2RhMjAxX5sXCwemnjQfAzRsx/AqiffLrwGokXAFnRc9QqlBgZUgRj3Cvo03DuZ4gHs/HZqXq/uIoQaa8g0CTBJXl780OVPSswQHALo9CclPbRXUZPyguBAAepGUwiOCUOF+LcBFMggwY32vYeEJLgBch0x7yPmyPmcHrQG3AShcg5+Qp/rIcWAuEnGB0wnW9Mv7SoB1pvnFtSYXqkVhOgfVYjEEcN2PoSnn3lgkcOipaXDZOIDMnUlm/AquSfzq+8lQFO2JiJtaziCU4TRnY3zKaIB7v6fm+0M2rtFmqzfo8lOAfthlPcC9WiRThn14UKorcTEOoPcyg4LC5NLVjPOrz0WEwrfwbrOZCwIsun0hwKKfSlfs3f5X2Ed5auLNPlB8tAikB7jAkNuXD8mHZNgJi/2+aDpdJIdF8BhgPXnmJJ5fCMTzjPh9FFBPKIPzZs+8vervfR1A5SFSsnrdWlmwPv6QUVtgaGMWnQIksRUOQ2FhnSaAnezV9KKfJvsxAN1nAWBGF8/PLu1rTY411+3LhO9ieS/PshcH6X4DQC5ywQnAPiSnuKRWIuicABTRMwfIedMImp8PtejS741iOAJgPnk2C7KpDd+BHhgD6jqiAuH0vUtqDATN4n0DwMAweCqUPgKY9wD3gxIYNccmsDeiprsIhsPycwDdAX6RayqsV5/uvJIvOenMvgtg8hmAaREXjmyuwpywF0Bj94Cp4HAUwL0pgbQ/oPNzFT3vHov6xSXV5PcflcB1EQfp+lhZw37MoxT7KgmM69yd9QwCY0/wSYsHJ0qfa1EXkSORBXwP+w4b2HweIEhgwwGmWjKtIs1eKI9CqHEA8emBqymwd7TffBxNy21oz9WU2A1GbW39jRPBdfkqgElWDAA8cra5cy1A6ONupBeoJy9is0WEg67MfGX9i9iIRvH0ZthxE47cGfwLgE7X7b8OIMhgfRFgdj3A2FUczCRNZr08jVMsPWUGRcf42wBCGtaACfsqgGuVC/cAjzKO6C8kkPkbLIFIjCU//gP3EWqRtMhcuRdB6Pm82XjfBzBNvxJgv6OjORH2GSfCYx/iN6tVOsz56bTMvS7ea0IiiMX9LwNELwztUjMS7LeyjnaugvR6gIoCJrYvs2ce5b3MZhwmk1nzswHQw2YedQ29/7YEFlnmKILNUSCdNsY7+n8hgSFCwJWh9Iz41VqOJ+TLUxUSIN6YUd9rASb/IEAMhfI8X5hjRP7gPraWIptfED4C6PlgydJQhiWz4yzjpT7KWgTAF9Th0Bfm8xqA+rbTdwNME+43pHdN+X6MvpngN9qnwH4zoRgLMCCArkwt3OMsjX+/zPuo2RUSiXFPsEk3/ka+wYVDBNoeetaIz7SXvPAXADT2/+SGlr6jmAT7Gj/FN462N5vVFwCywG0C6MncNPVxoXlmQdGJmaNJXuaugUuZS+5j52y/D4KmCf2PI0JX34MTux0XAKKCfVqF631RqA0wsWWYa7AS/KAOb3/uA9UwwNzHL88bP/MJIMAInjdcqoZ2WUSwDWGfAopXABAKyDD/fP0xQPNL0BiAHR58+XQu3CSp+n6pwpbG+GjCzyXo+6n1ZYD6h3v0Ay6PpuvZRsO3eaYVU5UbspGg0RAAgrTWmTZGekECjVUfBfBLc2HdC6MV/Oij0vB2qgEwUluK8KjUZzyc8eiv501feKKWqypXZH/QaJLHdYi91UAXkrrwWoDBFwFMB8iorDf5+AvzOYDGt1faO3cpmvb8jVFcLdjGn6gBOUU+GL4QwAueayBT/6cB9jv14cDGy8ln4TSMxwBMTgEGMXNNfjxEqV0dp2SMAM2v05fimUh7538DoLn7d4bgOgnZtQDXDgJMQYPzmYHP50FyPfMhWvHDgKH6CnVGw1mbenDpMKT+2SY0DxelZwGqbfbXcPiYUj74TSQ5UeF0nZmmLcpOv+CDLW/YmLMxkaP1euUAgXyBgZ0sGGDTYHWYhSHf9kOlhRt4D9LIOnt91ca5vLFV4Gm8FP5Zq/iMDvml2vG2YE118C8JfKN+dvpBOaoSEsh/rrUxQtWpQQmkJ6bZ8eG/fOEYx7PwwFy2H3e8LXdeVUle0ba6GBDzqFAVuVFQqyOw9R4iJnK5aZjTKAmNscZx8sv5SF10GT2hB0hFU+FAHe0LOUDxSwHsO4mvcrJFD3AhzwcmC9YgJD/rCja0n+yoU5oYyXRFPfKAZZ6tUHicjoMMUL2amIXGscThD/Qs8Pl8mFgGp+s6EOjX1xEAoTvLi6IIxFyLoKASFNqkClEXmT/7swuqE003ki362fedcrqGjOGMYuaF29H5B7/rLp7x1TORpguaAjo0EuDeD3qbbiY0IIC5/tVjj80we9mT+GF6BFCa4CuOe/8bJYdcpYhGNBzMhRHBqkOZLIwPzmTpRSbuO1mmrw8FQQB9QfQX8a2UIYARauEKhCjvirhI1wMBZZGcHOUGu+LDkjkrFMDgpgHGzjsAJCNYICrdOYuvzoHwtABLniOBmJhM4ArhF7cNsEOAqMN1HefJq14cftRNOmxEKJPxDpEHKwD47rDbBhi8v69W7zwGZY7Ob8Vp5QZTIYIBXjjTFXS9HRN45quc844lGADIdXOx0usErgbk7tF5X72/35AGn/ku/GuKAPlW7WLV01qJ7W80kppUCt8TiY5TJ75xgDmXQK6JAfiTFS9g3ISbfpdVcE9T2EeHA3y8ZRvIioVzh/jupmTdkKaA9b7i4clC1VBl0av+dIpd7xxnEd0oQBY4zh1geHt7u5v+ecSaxfRdlCk3bsxRNVSpWLFf1BP6T4HhbYjhEcAA6U3feJn+Yr1ecpHMuYaTnCmAPajCUX2B4a/LBNnOtkv4u9xBKakKL7EjK+2HtqSr3W9ao9Ju4cdvuhuXLe/JL1vxqN1ODMRwmJgPIxrSMGVb8qFsPgw8Tl6KW/EOhhMjx3CTYc8d/lGOALhQ9ICBEC0QQa6Y71Nu7RZ3vQTeTe+0rINp/afTy9FgaW2rgwVY7C0Uy4Yq24IruGD2spofLHz/nXXAv2xrvmSxfVgiRts6zKslVsetdYBB6FktDrM9WCUOc7B2SGpZVRWNDO3s0prTQ2BsfAhWbqtqCR3gXSqEAc/F4egmg5vYfmdtbcZvXwIYORqAhfIpQjP/LISP1ihPjf8QL9f6313O52x41W2F8z0cltv5toVpzLdLQMoeYIrWlqa5286BFMwAp2BjKwA+PxB8mjhAq2jGMNPD4bC12M6qDsgROs2XMMwB+rRLGMaaP2CzarmtlsD397bCp1Q0ztxCflUlnwudD8slDgztYV3bMTawFyFOpuRY3qa9SGqQoO7NxBRo/S8KYASrWtoHeFn4o93h5MrlwcL/jL0FAbJRfECMdssKALaHOYqUXcFEkIBdthZdL6sHuOIiSD1AAbE7Kiawh5/2cg63oZGQQFiu1t7y5aJx4LcACJStFuQbn2vjIFzjUcjtUU5E0ZneFaRQXJZ/gahJJMGdDvAIEzpiQfZyNL3D9wQWJWFBCSGAaNGggtQO7RcCRGHBCXKAIICkidvDA95tY2tuCZPGdbRVw3CFR1OGlG0OsNqWbInwtxW3ETA0B2hvq5ZGRqXFpS133DagnowKY7gITbkC4hrbwjmjTrMTO3mip1JapyNcCJodoZiHpQUTKHGtD6ikD4dtyb0CEwBjkjcJsPpNNqp6wFVomZRAZMEBbg9zWBgBFjwPn4zVA7QQYEUjIzsmAFbbHV8aBAhSbG1pBKuyR8aBDEVw+uY8Csnd2vJjwZ+7xxMzKTGxtl+fBUqoFtx8DNC2HkoOkKQKJbDdoa/YchmzWgmw3YoZcgnkem4jQHsIIAwD0yOLyWxcDpTAdqwE4uNBAkG2ue6OB4iApm8UB8MSwDhKkCIugI/IjZc/zkJ4kNay9VjoxDSeB8goUgGANr0jAiyhCnXG3gEoS6pwafcA0XHAXUvYwwEJBJ+O5guhtzQMqjA5EV0CI7KBv4kU2UNuA0tpA+FPUOYHdhVAUNE7QhWhSxPvpanj4o7KH8f5Faj/k4i93dr6Grz9YqMAzvnzGWoO+Ned8MI2+VzwhlXvhWE1URZOvPCOO1cr0gECVRhmR16YnKrwwiV5YXt+4BKIawNqfUArAmPweAA9biW9sEVwUZTHA2QLLj2tCq9gWr0g5o+Pj0XxGEU6IlisZaung6OykFLFVigTYnIk9jDEA8RgFSkA98IWj9xIAnkkJ+4KFTYAUhyIcQpEmvO5cEgcIEmgBIi953Nu5kqLIkcbn7vklh/fgUvGNRKoURH84OUlyhPaUoUrFPprS1kK08nwIqKYgcnKUmUEqNOxzCfE3WgnMxG8G8mBwGsyObRo3z60TDWk2zSG6MHA0e+0l6AsxVaj6Q+5GmBsC6ECwwTxwhA+25IitD38DcH/1/3A40YU1fOo4iiTmIsbiNKyfwAOx7vLg3ARpUWarIQe4gi8U+q5+A/AEz1VArizuMCBteUI6RaLWXy7ZQTAnSXzQHBQ298UtR22ywc0+WD6hnPsH4Cmp9gJDeaBdYt7Hoclz7wqi/0AvBRt7MjJxxHuT9AWHIZZc4yzIO602h+AYwqeZUJcwh3zPAqsoHWbzuN6gLG+O0MxJoUt7KYV+FqAKHi2lkfEP8W6tsOtS9xx+R+BPrbeP/8jsAAAAABJRU5ErkJggg=="
SERVICE_ACCOUNT_FILE = "service_account.json"

KPI_SHEET_ID = "1f-mLNXA-oPlc-Q9z8vAh7RKzvblZvdYSLT0sq6aAgJY"
KPI_SHEET_NAME = "Form Responses 1"
# Unified activity database. Google Forms and in-app TASK_ACTIVITY are synchronized here.
ALL_ACTIVITIES_SHEET_ID = "1Iclk5l5XGil-c-TDJ08WIhkA3Pk0q-kqcBrMxm09i9M"
ALL_ACTIVITIES_SHEET_NAME = "all_activities"
# Read-only Google Forms source with technician downtime interventions.
PROCESS_DOWNTIME_SHEET_ID = "1HdC357shptB8qWvaKzRqZ925mikdv7yui1mLiw2bujs"
PROCESS_DOWNTIME_SHEET_NAME = "Form Responses 1"
PROCESS_DOWNTIME_SOURCE = "DOWNTIME"
PROCESS_DOWNTIME_CATEGORY = "Zastoji / intervencije"
ACTIVE_TECH_SHEET_NAME = "Aktivni Tehničari"
# New normalized missing-work-time log. The legacy Active Technicians sheet stays untouched.
MISSING_WORK_TIME_SHEET_NAME = "MISSING_WORK_TIME"
TECHNICIANS_SHEET_NAME = "Technicians"
TASKS_SHEET_NAME = "TASKS"
TASK_ACTIVITY_SHEET_NAME = "TASK_ACTIVITY"
EMAIL_LOG_SHEET_NAME = "EMAIL_LOG"
ENVA_MINUTES = 5
TECHNICIAN_TARGETS_SHEET_NAME = "TECHNICIAN_TARGETS"
# Technician photos are stored as compressed Base64 strings in TECHNICIAN_TARGETS.
# Google Drive upload is intentionally not used because standard Gmail Drive accounts do not support service-account storage quota.
TECHNICIAN_PHOTO_FOLDER_ID = ""
OEE_SHEET_ID = "15_eNq1q7zJIgQ7wQEaEAR1s-VjNp-Kub1dSv4mz5XRo"
OEE_INPUT_SHEET_NAMES = ["OEE_input", "OEE_INPUT", "OEE Input", "OEE input"]
OEE_MASTER_SHEET_NAMES = ["MASTER_DATA", "MASTER DATA", "Master Data"]

# OEE IWON (Improved Weekly OEE Necessary) planning database.
# This is intentionally separate from the real OEE database: IWON is a management target scenario.
OEE_IWON_SHEET_ID = "1Q2V7VZlSfDH3ZAb80j5hoprDkaWyRuS9COV7wzDqVnw"
OEE_IWON_TARGET_SHEET_NAMES = ["Admin podešavanja", "OEE_IWON_TARGETS", "Admin podesavanja"]
OEE_IWON_RESULT_SHEET_NAMES = ["OEE_IWON"]
OEE_IWON_TARGET_COLUMNS = ["Year", "CW", "Project", "Process", "Target_OEE", "Updated_By", "Updated_At"]
OEE_IWON_RESULT_COLUMNS = ["Year", "CW", "Project", "Process", "Machine", "Availability", "Performance", "Quality", "OEE", "Calculated_At"]

BOTTLENECK_SHEET_ID = "18g4FPWu7SWET0bKFS6XZuabhxUrm0sZy1K_j2aetFwE"
BOTTLENECK_SHEET_NAME = "Form Responses 1"

# Central BN database: separate Google Spreadsheet with two worksheets.
BN_DATABASE_SHEET_ID = "1dxsLQkIXYFC6YjNqqX1YTiFZk6DoqzeKh00UXHgrmfE"
BN_MACHINES_SHEET_NAME = "BN_MACHINES"
BN_RECORDS_SHEET_NAME = "BN_RECORDS"
BN_RECORD_COLUMNS = [
    "BN_ID", "Source", "Source_ID", "Date", "Machine_ID", "Project", "Machine",
    "BN_Time", "Station", "Entered_By", "Entered_By_Username", "Entered_By_Email", "Created_At", "Updated_At",
]
BN_DEVIATION_LIMIT_SEC = 3.0

LINE_VERIFICATION_SHEET_ID = "1jhc_JfbjPLWT9QRfIqDeVeIirKWJrWQBexFMtLc573c"
LINE_VERIFICATION_SHEET_NAMES = ["Form_Responses", "Form Responses 1", "Form responses 1"]

SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive",
]

PROJECT_ORDER = ["APP350", "APP550", "EMR4"]

# =====================================================
# LOGIN / AUTHORISATION GOOGLE SHEET
# =====================================================
AUTH_SHEET_ID = "1os2824HIUTJkbCkiskM3s5gXdv0zOEL0VUL1CrC6O_s"
USER_SHEET_NAMES = ["User&Password", "USERS"]
PERMISSION_SHEET_NAMES = ["Autorisation1", "Authorisation1", "PERMISSIONS"]


@st.cache_data(show_spinner=False)
def get_base64_image(image_path):
    if os.path.exists(image_path):
        with open(image_path, "rb") as img_file:
            return base64.b64encode(img_file.read()).decode()
    return None


def _background_image_url():
    """Serve the background as a static file instead of ~300 KB of Base64.

    Embedding the picture in CSS re-sent it to the browser on every click,
    which was one of the main causes of slow interaction on phones. With
    ``server.enableStaticServing`` (see .streamlit/config.toml) the browser
    downloads it once and caches it. The Base64 path remains as a fallback
    when the static folder is missing.
    """
    static_path = os.path.join("static", BACKGROUND_IMAGE)
    if os.path.exists(static_path):
        return f"app/static/{BACKGROUND_IMAGE}"
    # No static folder: plain dark background. Base64 would re-send ~200 KB on
    # every click and make the app slow, so it is no longer used.
    return None


bg_url = _background_image_url()
if bg_url:
    background_css = f"""
    .stApp {{
        background-image:
            linear-gradient(135deg, rgba(3, 10, 18, 0.92), rgba(7, 19, 34, 0.88), rgba(3, 10, 18, 0.94)),
            url("{bg_url}");
        background-size: cover;
        background-position: center;
        background-attachment: fixed;
    }}
    .stApp::before {{
        content: "";
        position: fixed;
        inset: 0;
        z-index: -1;
        background: radial-gradient(circle at 18% 8%, rgba(37, 99, 235, 0.18), transparent 34%),
                    radial-gradient(circle at 82% 18%, rgba(14, 165, 233, 0.12), transparent 30%),
                    rgba(2, 6, 23, 0.38);
        backdrop-filter: blur(2px);
    }}
    """
else:
    background_css = ".stApp { background: radial-gradient(circle at top left, #10233d 0, #07111f 42%, #030712 100%); }"

# v10: one consolidated industrial design system (ui_theme.py) replaces the
# eleven overlapping CSS blocks of earlier versions.
st.markdown(theme_css(background_css), unsafe_allow_html=True)

SELECT_ON_FOCUS_JS = """
<script>
(function () {
  const doc = window.parent && window.parent.document;
  if (!doc || doc.__lianboSelectOnFocus) { return; }
  doc.__lianboSelectOnFocus = true;
  doc.addEventListener("focusin", function (event) {
    const el = event.target;
    if (el && el.tagName === "INPUT" && (el.type === "number" || el.getAttribute("data-testid") === "stNumberInputField")) {
      setTimeout(function () { try { el.select(); } catch (e) {} }, 0);
    }
  }, true);
})();
</script>
"""


def install_select_on_focus():
    """Clicking a number field selects its value (typing replaces it instead of '0.00' + digits)."""
    try:
        components.html(SELECT_ON_FOCUS_JS, height=0)
    except Exception:
        pass


@st.cache_resource
def get_client():
    """Create Google Sheets/Drive client.

    Streamlit Cloud: reads credentials from st.secrets["gcp_service_account"].
    Local PC: falls back to service_account.json if present.
    """
    try:
        if "gcp_service_account" in st.secrets:
            service_account_info = dict(st.secrets["gcp_service_account"])
            if "private_key" in service_account_info:
                service_account_info["private_key"] = service_account_info["private_key"].replace("\\n", "\n")
            creds = Credentials.from_service_account_info(service_account_info, scopes=SCOPES)
        else:
            creds = Credentials.from_service_account_file(SERVICE_ACCOUNT_FILE, scopes=SCOPES)
        return gspread.authorize(creds)
    except FileNotFoundError:
        raise FileNotFoundError(
            "Google credentials not found. On Streamlit Cloud add [gcp_service_account] in Secrets, "
            "or upload service_account.json for local/private deployment."
        )


@st.cache_data(ttl=180)
def load_worksheet(sheet_id, sheet_name):
    ws = get_worksheet(sheet_id, sheet_name)
    return pd.DataFrame(ws.get_all_records())

@st.cache_resource
def get_spreadsheet(sheet_id):
    """Open and cache a spreadsheet handle without sleeping inside the cache lock.

    Request throttling is handled by the process-wide Google Sheets engine.  A
    quota error is allowed to fail quickly so one cold cache miss cannot block
    every Streamlit session for more than a minute.
    """
    return get_client().open_by_key(sheet_id)


@st.cache_resource(ttl=1800)
def get_worksheet(sheet_id, sheet_name):
    """Reuse worksheet handles; data reads still use the separate TTL cache."""
    return get_spreadsheet(sheet_id).worksheet(sheet_name)


@st.cache_data(ttl=180)
def load_all_activities():
    """Read the unified ALL_ACTIVITIES database."""
    ws = get_worksheet(ALL_ACTIVITIES_SHEET_ID, ALL_ACTIVITIES_SHEET_NAME)
    values = ws.get_all_values()
    if not values:
        return pd.DataFrame(columns=ALL_ACTIVITY_COLUMNS)
    headers = [str(x).strip() for x in values[0]]
    rows = [r + [""] * max(0, len(headers) - len(r)) for r in values[1:]]
    df = pd.DataFrame([r[:len(headers)] for r in rows], columns=headers)
    for col in ALL_ACTIVITY_COLUMNS:
        if col not in df.columns:
            df[col] = ""
    return df[ALL_ACTIVITY_COLUMNS].copy()


@st.cache_data(ttl=180, show_spinner=False)
def build_kpi_dataset():
    """ALL_ACTIVITIES -> prepared KPI frame, cached (parsing thousands of rows on
    every click made the KPI page slow). Cleared after every synchronization."""
    all_activities_df = load_all_activities()
    if all_activities_df.empty:
        return all_activities_df, None, []
    technicians, _ = load_technicians_master()
    all_activities_for_kpi = all_activities_df.reset_index(drop=True)
    df_kpi_raw = all_activities_to_kpi_raw(all_activities_for_kpi, technicians).reset_index(drop=True)
    raw_sources = all_activities_for_kpi["Source"].fillna("").astype(str).str.strip().str.upper()
    source_labels = {
        "FORM": "KPI formular",
        "APP": "Work Tickets",
        PROCESS_DOWNTIME_SOURCE: "Zastoji tehničara",
    }
    df_kpi_raw["Izvor"] = raw_sources.map(source_labels).fillna(raw_sources.replace("", "Nepoznat izvor"))
    df_kpi_raw["_Activity_Source"] = raw_sources
    df_kpi_raw["_Effective_Duration_Minutes"] = all_activities_for_kpi["Effective_Duration"]
    df_kpi, kpi_missing = prepare_kpi_data(df_kpi_raw)
    return all_activities_df, df_kpi, kpi_missing


def _yes_value(value):
    return str(value).strip().upper() in ["YES", "Y", "DA", "TRUE", "1", "YAS"]


def parse_mixed_datetime(value):
    """Parse ISO, European (23.10.2026 / 23.10.2026. / 23. 10. 2026.), slash,
    two-digit-year and Google serial dates without swapping day and month."""
    return parse_date_value(value)


def parse_mixed_datetime_series(series):
    """Series variant of :func:`parse_mixed_datetime` (cached per distinct value)."""
    if series is None:
        return pd.Series(dtype="datetime64[ns]")
    values = pd.Series(series)
    if values.empty:
        return pd.Series(dtype="datetime64[ns]", index=values.index)
    cache = {}

    def parse_one(value):
        try:
            key = (type(value).__name__, value if not isinstance(value, float) or value == value else "nan")
            hash(key)
        except TypeError:
            return parse_date_value(value)
        if key not in cache:
            cache[key] = parse_date_value(value)
        return cache[key]

    return pd.to_datetime(values.map(parse_one), errors="coerce")


def parse_time_series(series):
    """Parse a column of clock times where formats can be mixed (08:30, 8:30:00,
    8.30, Sheets fractions). Pandas otherwise infers one format from the first
    row and turns every differently formatted row into NaT, which silently
    removed entries from KPI."""
    values = pd.Series(series)
    return values.map(parse_time_value)


def is_weekend_day(value):
    """Returns True for Saturday/Sunday. Used to block missing-time alerts and logs."""
    try:
        ts = parse_mixed_datetime(value)
        if pd.isna(ts):
            return False
        return int(ts.weekday()) >= 5
    except Exception:
        return False


def is_workday(value):
    """Monday-Friday only. Weekends are not treated as missing-entry days."""
    return not is_weekend_day(value)


@st.cache_data(ttl=180)
def load_technicians_master():
    """Reads the new master technician database from the 'Technicians' sheet."""
    required = [
        "Technician_ID",
        "Technician_Name",
        "Username",
        "Position",
        "Department",
        "Email",
        "Active",
        "Picture",
        "Receive_Task_Email",
        "Receive_Task_Reminder",
        "Receive_Missing_Time_Email",
        "Receive_BN_Email",
        "Supervisor",
    ]

    try:
        ws = get_worksheet(KPI_SHEET_ID, TECHNICIANS_SHEET_NAME)
        values = ws.get_all_values()
        if not values:
            return pd.DataFrame(columns=required), []

        header = [str(h).replace("\ufeff", "").replace("​", "").strip() for h in values[0]]
        keep_idx = [i for i, h in enumerate(header) if h]
        header = [header[i] for i in keep_idx]
        rows = [[row[i] if i < len(row) else "" for i in keep_idx] for row in values[1:]]
        df = pd.DataFrame(rows, columns=header)
        df = clean_columns(df)

        def norm_col(x):
            txt = unicodedata.normalize("NFKD", str(x)).replace("\ufeff", "").replace("​", "")
            return re.sub(r"[^a-z0-9]+", "", txt.strip().lower())

        aliases = {
            "technicianid": "Technician_ID",
            "techid": "Technician_ID",
            "id": "Technician_ID",
            "technicianname": "Technician_Name",
            "technician": "Technician_Name",
            "tehnicar": "Technician_Name",
            "name": "Technician_Name",
            "username": "Username",
            "position": "Position",
            "department": "Department",
            "email": "Email",
            "emailaddress": "Email",
            "active": "Active",
            "aktivan": "Active",
            "picture": "Picture",
            "photo": "Picture",
            "photobase64": "Picture",
            "receivetaskemail": "Receive_Task_Email",
            "taskemail": "Receive_Task_Email",
            "receiveemail": "Receive_Task_Email",
            "receivetaskreminder": "Receive_Task_Reminder",
            "taskreminder": "Receive_Task_Reminder",
            "reminderemail": "Receive_Task_Reminder",
            "receivemissingtimeemail": "Receive_Missing_Time_Email",
            "receivemissingtime": "Receive_Missing_Time_Email",
            "missingtimeemail": "Receive_Missing_Time_Email",
            "receivebnemail": "Receive_BN_Email",
            "bnemail": "Receive_BN_Email",
            "receivebottleneckemail": "Receive_BN_Email",
            "supervisor": "Supervisor",
            "issupervisor": "Supervisor",
            "alertonly": "Supervisor",
        }
        rename_map = {}
        for col in df.columns:
            key = norm_col(col)
            if key in aliases:
                rename_map[col] = aliases[key]
        df = df.rename(columns=rename_map)

        for col in required:
            if col not in df.columns:
                df[col] = ""

        df = df[required].copy()
        for col in required:
            df[col] = df[col].astype(str).replace({"nan": "", "None": ""}).str.strip()

        # Default blank Active and Receive_Task_Email to YES for newly created rows.
        df.loc[df["Active"].eq(""), "Active"] = "YES"
        for notify_col in ["Receive_Task_Email", "Receive_Task_Reminder", "Receive_Missing_Time_Email", "Receive_BN_Email"]:
            df.loc[df[notify_col].eq(""), notify_col] = "YES"
        # Supervisor means alert-only user: receives selected notifications but is not
        # checked for missing work time and is not penalized in technician evaluation.
        df.loc[df["Supervisor"].eq(""), "Supervisor"] = "NO"
        df = df[df["Technician_Name"].astype(str).str.strip() != ""]
        return df, []

    except Exception as e:
        return pd.DataFrame(columns=required), [f"Technicians sheet could not be loaded: {type(e).__name__}: {e}"]


@st.cache_data(ttl=60)
def load_active_technicians():
    """Returns active technicians from the new 'Technicians' master sheet.

    Fallback: if the new sheet is not available yet, the old 'Aktivni Tehničari'
    sheet is still used so the existing KPI module does not break during migration.
    """
    technicians_master, master_errors = load_technicians_master()
    if not technicians_master.empty:
        active = technicians_master[
            technicians_master["Active"].apply(_yes_value)
            & ~technicians_master["Supervisor"].apply(_yes_value)
        ]
        return sorted(list(dict.fromkeys(active["Technician_Name"].dropna().astype(str).str.strip().tolist())))

    try:
        ws = get_worksheet(KPI_SHEET_ID, ACTIVE_TECH_SHEET_NAME)
        values = ws.get_all_values()

        technicians = []
        for row in values[1:]:
            name = str(row[0]).strip() if len(row) >= 1 else ""
            active = str(row[1]).strip().upper() if len(row) >= 2 else "DA"

            if name and active in ["DA", "YES", "TRUE", "1"]:
                technicians.append(name)

        return sorted(list(dict.fromkeys(technicians)))

    except Exception as e:
        st.error("Greška pri čitanju aktivnih tehničara. Proveri tab 'Technicians'.")
        if master_errors:
            st.write(master_errors)
        st.write(e)
        return []


@st.cache_data(ttl=60)
def load_technician_targets():
    """
    Čita Google Sheet tab za targete tehničara.

    Očekivane kolone:
    Technician | Active | Period Type | Target Activities/Hour | Target Activities | Target Utilization

    Namerno ne koristi load_worksheet()/get_all_records(), jer Google Sheet ponekad
    ima prazne dodatne kolone i tada get_all_records() može da pukne.
    """
    required = [
        "Technician",
        "Active",
        "Period Type",
        "Target Activities/Hour",
        "Target Activities",
        "Target Utilization",
    ]
    optional = [
        "Department",
        "Position",
        "Photo_File_ID",
        "Photo_File_Name",
        "Photo_Updated_At",
        "Photo_Base64",
    ]

    try:
        def norm(x):
            return str(x).strip().lower().replace(" ", "").replace("_", "")

        target_norm = norm(TECHNICIAN_TARGETS_SHEET_NAME)
        ws = None
        worksheets = []
        available_tabs = []

        # 1) Exact title match through the cached worksheet handle (no metadata
        #    request on every cache refresh).
        try:
            ws = get_worksheet(KPI_SHEET_ID, TECHNICIAN_TARGETS_SHEET_NAME)
        except Exception:
            ws = None

        # 2) Tolerant match: ignores spaces/underscores/case
        if ws is None:
            worksheets = get_spreadsheet(KPI_SHEET_ID).worksheets()
            available_tabs = [candidate.title for candidate in worksheets]
            for candidate in worksheets:
                if norm(candidate.title) == target_norm:
                    ws = candidate
                    break

        if ws is None:
            return pd.DataFrame(), [
                f"TECHNICIAN_TARGETS tab nije pronađen. Dostupni tabovi: {', '.join(available_tabs)}"
            ]

        values = ws.get_all_values()
        if not values:
            return pd.DataFrame(), ["TECHNICIAN_TARGETS tab je prazan"]

        raw_header = [str(h) for h in values[0]]
        # Skidamo BOM/nevidljive znakove i prazne dodatne kolone iz Google Sheeta.
        header = []
        keep_idx = []
        for i, h in enumerate(raw_header):
            hh = str(h).replace("\ufeff", "").replace("​", "").strip()
            if hh != "":
                header.append(hh)
                keep_idx.append(i)

        data_rows = []
        for row in values[1:]:
            data_rows.append([(row[i] if i < len(row) else "") for i in keep_idx])

        targets = pd.DataFrame(data_rows, columns=header)
        targets = clean_columns(targets)

        # Tolerantno mapiranje kolona: prihvata razmake, underscore, %, /, BOM i case razlike.
        import re
        import unicodedata

        def norm_col(x):
            txt = unicodedata.normalize("NFKD", str(x))
            txt = txt.replace("\ufeff", "").replace("​", "")
            txt = txt.strip().lower()
            return re.sub(r"[^a-z0-9]+", "", txt)

        aliases = {
            "technician": "Technician",
            "tehnician": "Technician",
            "technicar": "Technician",
            "tehnicar": "Technician",
            "active": "Active",
            "aktivan": "Active",
            "periodtype": "Period Type",
            "period": "Period Type",
            "targetactivitieshour": "Target Activities/Hour",
            "targetactivitiesperhour": "Target Activities/Hour",
            "targetactivityhour": "Target Activities/Hour",
            "targetaph": "Target Activities/Hour",
            "targetactivities": "Target Activities",
            "targetactivity": "Target Activities",
            "targetutilization": "Target Utilization",
            "targetutilisation": "Target Utilization",
            "targetutilizationpercent": "Target Utilization",
            "targetutilisationpercent": "Target Utilization",
            "department": "Department",
            "position": "Position",
            "photofileid": "Photo_File_ID",
            "photoid": "Photo_File_ID",
            "photofilename": "Photo_File_Name",
            "photoname": "Photo_File_Name",
            "photoupdatedat": "Photo_Updated_At",
            "photoupdated": "Photo_Updated_At",
            "photobase64": "Photo_Base64",
            "base64photo": "Photo_Base64",
            "photoencoded": "Photo_Base64",
        }

        rename_map = {}
        for col in targets.columns:
            key = norm_col(col)
            if key in aliases:
                rename_map[col] = aliases[key]
        targets = targets.rename(columns=rename_map)

        # If the sheet contains duplicate canonical columns (for example an extra
        # Technician column created by a previous faulty save), collapse them.
        # For each logical column we keep the first non-empty value from left to right.
        canonical_order = required + optional
        collapsed = pd.DataFrame(index=targets.index)
        for canonical in canonical_order:
            matching_cols = [c for c in targets.columns if str(c) == canonical]
            if matching_cols:
                temp = targets[matching_cols].astype(str).replace({"nan": "", "None": ""})
                if isinstance(temp, pd.Series):
                    collapsed[canonical] = temp
                else:
                    collapsed[canonical] = temp.bfill(axis=1).iloc[:, 0]
        # Preserve any not-yet-recognized columns only if they do not collide with required names.
        for col in targets.columns:
            if col not in collapsed.columns and str(col).strip() not in ["", "nan", "None"]:
                collapsed[col] = targets[col]
        targets = collapsed
        # Final safety: remove any duplicated column names after collapsing.
        targets = targets.loc[:, ~targets.columns.duplicated()].copy()

        # Fallback po poziciji ako Google Sheets vrati čudan/nevidljiv karakter u headeru.
        if "Technician" not in targets.columns and len(targets.columns) >= 1:
            targets = targets.rename(columns={targets.columns[0]: "Technician"})
        if "Active" not in targets.columns and len(targets.columns) >= 2:
            targets = targets.rename(columns={targets.columns[1]: "Active"})
        if "Period Type" not in targets.columns and len(targets.columns) >= 3:
            targets = targets.rename(columns={targets.columns[2]: "Period Type"})
        if "Target Activities/Hour" not in targets.columns and len(targets.columns) >= 4:
            targets = targets.rename(columns={targets.columns[3]: "Target Activities/Hour"})
        if "Target Activities" not in targets.columns and len(targets.columns) >= 5:
            targets = targets.rename(columns={targets.columns[4]: "Target Activities"})
        if "Target Utilization" not in targets.columns and len(targets.columns) >= 6:
            targets = targets.rename(columns={targets.columns[5]: "Target Utilization"})

        missing = [col for col in required if col not in targets.columns]
        if missing:
            return pd.DataFrame(), [
                "Nedostaju kolone: " + ", ".join(missing),
                "Pronađene kolone: " + ", ".join([str(c) for c in targets.columns]),
                "Originalne kolone iz sheeta: " + ", ".join([str(c) for c in header]),
                "Tab koji je pročitan: " + ws.title,
            ]

        for col in optional:
            if col not in targets.columns:
                targets[col] = ""

        targets = targets[required + optional].copy()
        targets["Technician"] = targets["Technician"].astype(str).str.strip()
        targets["Active"] = targets["Active"].astype(str).str.strip().str.upper()
        targets["Period Type"] = targets["Period Type"].astype(str).str.strip().str.title()

        targets["Target Activities/Hour"] = targets["Target Activities/Hour"].apply(lambda x: normalize_float_value(x, 0.0))
        targets["Target Activities"] = targets["Target Activities"].apply(lambda x: normalize_float_value(x, 0.0))
        targets["Target Utilization"] = targets["Target Utilization"].apply(lambda x: normalize_percent_value(x, 85.0))
        # Active kolona je tolerantna:
        # - prihvata YES/Y/DA/TRUE/1
        # - prihvata i čestu grešku u unosu "YAS"
        # - blokira samo eksplicitno neaktivne vrednosti NO/N/NE/FALSE/0
        active_values = targets["Active"].astype(str).str.strip().str.upper()
        inactive_values = ["NO", "N", "NE", "FALSE", "0"]
        active_mask = ~active_values.isin(inactive_values)

        targets = targets[
            (targets["Technician"] != "")
            & active_mask
        ]

        return targets, []

    except Exception as e:
        return pd.DataFrame(), [f"TECHNICIAN_TARGETS nije mogao da se učita: {type(e).__name__}: {e}"]

def grade_from_score(score):
    score = 0 if pd.isna(score) else float(score)
    if score >= 90:
        return "A", "Excellent"
    if score >= 80:
        return "B", "Very Good"
    if score >= 70:
        return "C", "Good"
    if score >= 60:
        return "D", "Needs Improvement"
    return "E", "Poor"


def score_ratio(actual, target):
    if pd.isna(actual) or pd.isna(target) or target <= 0:
        return 0.0
    return min(float(actual) / float(target), 1.0) * 100



def normalize_percent_value(value, default=85.0):
    """Return a clean 0-100 percentage for values coming from Google Sheets.

    Handles these common cases:
    - 85
    - 85%
    - 0.85
    - 8500 or 8500% caused by percent-formatted Sheet cells after raw write
    """
    try:
        txt = str(value).replace(",", ".").replace("%", "").strip()
        if txt == "" or txt.lower() in ["nan", "none"]:
            return float(default)
        num = float(txt)
        if not math.isfinite(num) or num < 0:
            return float(default)
        if num <= 1:
            num *= 100
        elif num > 100:
            # Google Sheets can expose 85 entered into a percent-formatted cell
            # as 8500/8500%.  Values just above 100 are ambiguous and invalid,
            # so never silently turn 105 into 1.05%.
            if num < 1000 or num > 10000:
                return float(default)
            num /= 100
        return max(0.0, min(float(num), 100.0))
    except Exception:
        return float(default)


def normalize_float_value(value, default=0.0):
    try:
        txt = str(value).replace(",", ".").replace("%", "").strip()
        if txt == "" or txt.lower() in ["nan", "none"]:
            return default
        number = float(txt)
        return number if math.isfinite(number) else default
    except Exception:
        return default


def parse_ui_date(value, fallback=None):
    """Parses user-facing date text and avoids mobile browser DateInput issues."""
    if fallback is None:
        fallback = date.today()
    if isinstance(value, date):
        return value
    parsed = parse_mixed_datetime(value)
    if pd.isna(parsed):
        return fallback
    return parsed.date()


def parse_ui_time(value, fallback=None):
    """Parses HH:MM text and avoids mobile browser TimeInput React issues."""
    if fallback is None:
        fallback = time(8, 0)
    if isinstance(value, time):
        return value
    txt = str(value).strip().replace(".", ":")
    for fmt in ["%H:%M", "%H:%M:%S"]:
        try:
            return datetime.strptime(txt, fmt).time().replace(second=0, microsecond=0)
        except ValueError:
            continue
    parsed = pd.to_datetime(txt, errors="coerce")
    if pd.isna(parsed):
        return fallback
    return parsed.time().replace(second=0, microsecond=0)


def format_ui_time(value):
    """Returns HH:MM from time-like values."""
    if isinstance(value, time):
        return value.strftime("%H:%M")
    text = str(value or "").strip().replace(".", ":")
    if not text or text.casefold() in {"nan", "none", "nat"}:
        return ""
    for fmt in ["%H:%M", "%H:%M:%S"]:
        try:
            return datetime.strptime(text, fmt).strftime("%H:%M")
        except (TypeError, ValueError):
            continue
    return ""

def _column_number_to_letter(col_num):
    """Converts 1-based column number to Excel/Sheets column letter."""
    result = ""
    while col_num:
        col_num, remainder = divmod(col_num - 1, 26)
        result = chr(65 + remainder) + result
    return result


def _get_note_from_notes_matrix(notes, row_idx, col_idx):
    """
    Reads Google Sheets note from gspread get_notes() output.
    Supports both list-of-lists and dict style outputs, depending on gspread version.
    row_idx and col_idx are 1-based.
    """
    if notes is None:
        return ""

    try:
        if isinstance(notes, dict):
            a1 = f"{_column_number_to_letter(col_idx)}{row_idx}"
            return str(notes.get(a1, "") or "").strip()

        if isinstance(notes, list):
            r = row_idx - 1
            c = col_idx - 1
            if r < len(notes) and isinstance(notes[r], list) and c < len(notes[r]):
                return str(notes[r][c] or "").strip()
    except Exception:
        return ""

    return ""




def _get_or_create_worksheet(sheet_id, sheet_name, headers=None):
    """Return worksheet; create it with headers only if it really does not exist.

    Uses the cached worksheet handle (no metadata request per call) and reads only
    the header row instead of the whole sheet.
    """
    try:
        ws = get_worksheet(sheet_id, sheet_name)
    except gspread.exceptions.WorksheetNotFound:
        get_worksheet.clear()
        ws = get_spreadsheet(sheet_id).add_worksheet(title=sheet_name, rows=1000, cols=max(len(headers or []), 5))
        if headers:
            ws.update("A1", [headers])
        return ws

    if headers:
        existing = [str(x).strip() for x in ws.row_values(1)]
        if not existing:
            ws.update("A1", [headers])
        elif existing[:len(headers)] != headers:
            # Keep existing data, only normalize header row.
            ws.update(f"A1:{_column_number_to_letter(len(headers))}1", [headers])
    return ws


def _normalize_date_string(value):
    ts = parse_mixed_datetime(value)
    if pd.isna(ts):
        return ""
    return ts.strftime("%d.%m.%Y")


@st.cache_data(ttl=60)
def load_missing_work_time_log():
    """Read normalized MISSING_WORK_TIME sheet.

    Expected columns:
    Timestamp | Technician_ID | Technician_Name | Missing_Date | Note
    """
    headers = ["Timestamp", "Technician_ID", "Technician_Name", "Missing_Date", "Note"]
    try:
        ws = _get_or_create_worksheet(KPI_SHEET_ID, MISSING_WORK_TIME_SHEET_NAME, headers)
        values = ws.get_all_values()
        if not values or len(values) <= 1:
            return pd.DataFrame(columns=headers)
        return _missing_work_values_to_frame(values, headers)
    except Exception:
        return pd.DataFrame(columns=headers + ["Missing_Date_Norm"])


def _missing_work_values_to_frame(values, headers):
    """Build the MISSING_WORK_TIME frame; tolerant to extra/short columns."""
    if not values or len(values) <= 1:
        return pd.DataFrame(columns=headers + ["Missing_Date_Norm"])
    header = [str(h).replace("\ufeff", "").replace("​", "").strip() for h in values[0]]
    width = len(header)
    rows = [list(r[:width]) + [""] * max(0, width - len(r)) for r in values[1:]]
    df = pd.DataFrame(rows, columns=header)
    df = df.loc[:, [c for c in df.columns if str(c).strip()]]
    df = clean_columns(df)
    df = df.loc[:, ~df.columns.duplicated()]
    for col in headers:
        if col not in df.columns:
            df[col] = ""
    df = df[headers].copy()
    for col in headers:
        df[col] = df[col].astype(str).replace({"nan": "", "None": ""}).str.strip()
    df["Missing_Date_Norm"] = df["Missing_Date"].apply(_normalize_date_string)
    return df


def get_active_technician_records():
    """Active technicians as records from Technicians master, with ID/email/name."""
    tech_df, _ = load_technicians_master()
    if tech_df.empty:
        return []
    active = tech_df[tech_df["Active"].apply(_yes_value)].copy()
    records = []
    for _, row in active.iterrows():
        name = str(row.get("Technician_Name", "")).strip()
        tech_id = str(row.get("Technician_ID", "")).strip()
        email = str(row.get("Email", "")).strip()
        if name:
            records.append({
                "Technician_ID": tech_id,
                "Technician_Name": name,
                "Email": email,
                "Receive_Missing_Time_Email": str(row.get("Receive_Missing_Time_Email", "YES")).strip(),
                "Supervisor": str(row.get("Supervisor", "NO")).strip(),
            })
    return records


def _technician_id_for_name(technician_name):
    selected = str(technician_name).strip()
    tech_df, _ = load_technicians_master()
    if tech_df.empty:
        return ""
    match = tech_df[tech_df["Technician_Name"].astype(str).str.strip() == selected]
    if match.empty:
        # Fallback: username match if evaluation selector uses username.
        match = tech_df[tech_df["Username"].astype(str).str.strip() == selected]
    if match.empty:
        return ""
    return str(match.iloc[0].get("Technician_ID", "")).strip()

def _missing_work_header_key(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _normalize_technician_id(value):
    """Normalize IDs such as TECH-000002, tech 000002 or TECH_000002."""
    raw = str(value or "").strip().upper()
    compact = re.sub(r"[^A-Z0-9]+", "", raw)
    match = re.search(r"TECH(\d+)", compact)
    if match:
        return f"TECH-{int(match.group(1)):06d}"
    return raw


def _read_missing_work_time_raw():
    """Read MISSING_WORK_TIME directly and normalize all known header variants."""
    expected = ["Timestamp", "Technician_ID", "Technician_Name", "Missing_Date", "Note"]
    ws = _get_or_create_worksheet(
        KPI_SHEET_ID,
        MISSING_WORK_TIME_SHEET_NAME,
        expected,
    )
    values = ws.get_all_values()
    if not values or len(values) <= 1:
        return pd.DataFrame(columns=expected)

    raw_headers = [
        str(value).replace("\ufeff", "").replace("​", "").strip()
        for value in values[0]
    ]
    width = len(raw_headers)
    rows = [
        list(row[:width]) + [""] * max(0, width - len(row))
        for row in values[1:]
    ]
    df = pd.DataFrame(rows, columns=raw_headers)

    aliases = {
        "timestamp": "Timestamp",
        "technicianid": "Technician_ID",
        "technicianname": "Technician_Name",
        "techniciannam": "Technician_Name",
        "technician": "Technician_Name",
        "missingdate": "Missing_Date",
        "date": "Missing_Date",
        "note": "Note",
        "notes": "Note",
    }
    rename_map = {}
    for column in df.columns:
        canonical = aliases.get(_missing_work_header_key(column))
        if canonical:
            rename_map[column] = canonical
    df = df.rename(columns=rename_map)

    for column in expected:
        if column not in df.columns:
            df[column] = ""

    df = df[expected].copy()
    for column in expected:
        df[column] = (
            df[column]
            .fillna("")
            .astype(str)
            .replace({"nan": "", "None": ""})
            .str.strip()
        )

    df["Technician_ID_Norm"] = df["Technician_ID"].map(_normalize_technician_id)
    df["Technician_Name_Norm"] = df["Technician_Name"].map(_normalize_name_key)
    df["Missing_Date_Parsed"] = parse_mixed_datetime_series(
        df["Missing_Date"]
    ).dt.normalize()
    return df


def load_missing_entry_penalty_log(technician):
    """Read the normalized log and delegate calculation to the v9 service."""
    result_columns = [
        "Godina", "Mesec", "Missing Entries", "Justified Missing Entries",
        "Unjustified Missing Entries", "Penalty Points", "Penalty Details",
    ]
    selected_name = str(technician or "").strip()
    selected_id = _technician_id_for_name(selected_name)

    tech_master, _ = load_technicians_master()
    supervisor = False
    if not tech_master.empty:
        master = tech_master.copy()
        master["_id_norm"] = master["Technician_ID"].map(_normalize_technician_id)
        master["_name_norm"] = master["Technician_Name"].map(_normalize_name_key)
        row = master[
            (master["_id_norm"] == _normalize_technician_id(selected_id))
            | (master["_name_norm"] == _normalize_name_key(selected_name))
        ]
        supervisor = bool(not row.empty and _yes_value(row.iloc[0].get("Supervisor", "NO")))

    try:
        raw = _read_missing_work_time_raw()
        service_result = calculate_monthly_penalty(
            raw,
            selected_name,
            selected_id,
            is_weekend=is_weekend_day,
            supervisor=supervisor,
        )
        st.session_state["_missing_penalty_debug"] = service_result.debug
        st.session_state.pop("_missing_penalty_error", None)
        return service_result.monthly
    except Exception as exc:
        st.session_state["_missing_penalty_debug"] = {
            "technician": selected_name,
            "technician_id": selected_id,
            "service_called": True,
            "error": f"{type(exc).__name__}: {exc}",
        }
        st.session_state["_missing_penalty_error"] = f"{type(exc).__name__}: {exc}"
        return pd.DataFrame(columns=result_columns)

def build_monthly_evaluation_data(df_source, technician, target_row, penalty_df=None):
    wanted = _normalize_name_key(technician)
    tech_df = df_source[df_source["Tehničar/Inženjer"].astype(str).map(_normalize_name_key) == wanted].copy()

    if tech_df.empty:
        monthly_eval = pd.DataFrame(columns=[
            "Godina", "Mesec", "Effective_Hours", "Activities", "Active_Days"
        ])
    else:
        monthly_eval = tech_df.groupby(["Godina", "Mesec"]).agg(
            Effective_Hours=("Duration_Hours", "sum"),
            Activities=("Duration_Hours", "count"),
        ).reset_index()
        work_days = tech_df[["Godina", "Mesec", "Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
        work_days = work_days.groupby(["Godina", "Mesec"]).size().reset_index(name="Active_Days")
        monthly_eval = monthly_eval.merge(work_days, on=["Godina", "Mesec"], how="left")

    # A month containing only missing-work records must still appear in evaluation.
    if penalty_df is not None and not penalty_df.empty and monthly_eval.empty:
        monthly_eval = penalty_df[["Godina", "Mesec"]].drop_duplicates().copy()
        monthly_eval["Effective_Hours"] = 0.0
        monthly_eval["Activities"] = 0
        monthly_eval["Active_Days"] = 0
    monthly_eval["Work_Hours"] = monthly_eval["Active_Days"] * 8
    monthly_eval["Utilization_%"] = (monthly_eval["Effective_Hours"] / monthly_eval["Work_Hours"] * 100).fillna(0)
    monthly_eval["Activities_Per_Hour"] = (monthly_eval["Activities"] / monthly_eval["Work_Hours"]).fillna(0)
    monthly_eval["Undocumented_Time"] = (monthly_eval["Work_Hours"] - monthly_eval["Effective_Hours"]).clip(lower=0)

    target_aph = float(target_row["Target Activities/Hour"])
    target_activities = float(target_row["Target Activities"])
    target_utilization = float(target_row["Target Utilization"])

    monthly_eval["Utilization Score"] = monthly_eval["Utilization_%"].apply(lambda x: score_ratio(x, target_utilization))
    monthly_eval["Activities/Hour Score"] = monthly_eval["Activities_Per_Hour"].apply(lambda x: score_ratio(x, target_aph))
    monthly_eval["Activities Count Score"] = monthly_eval["Activities"].apply(lambda x: score_ratio(x, target_activities))
    monthly_eval["Raw Overall Score"] = (
        monthly_eval["Utilization Score"] * 0.40
        + monthly_eval["Activities/Hour Score"] * 0.30
        + monthly_eval["Activities Count Score"] * 0.30
    )

    if penalty_df is not None and not penalty_df.empty:
        penalty_cols = [
            "Godina", "Mesec", "Missing Entries", "Justified Missing Entries",
            "Unjustified Missing Entries", "Penalty Points", "Penalty Details"
        ]
        # Outer merge keeps months that contain missing entries even when the technician
        # has no activity at all in that month. KPI values then default to zero.
        monthly_eval = monthly_eval.merge(penalty_df[penalty_cols], on=["Godina", "Mesec"], how="outer")
        for metric_col in ["Effective_Hours", "Activities", "Active_Days", "Work_Hours",
                           "Utilization_%", "Activities_Per_Hour", "Undocumented_Time",
                           "Utilization Score", "Activities/Hour Score",
                           "Activities Count Score", "Raw Overall Score"]:
            if metric_col in monthly_eval.columns:
                monthly_eval[metric_col] = monthly_eval[metric_col].fillna(0)
    else:
        monthly_eval["Missing Entries"] = 0
        monthly_eval["Justified Missing Entries"] = 0
        monthly_eval["Unjustified Missing Entries"] = 0
        monthly_eval["Penalty Points"] = 0.0
        monthly_eval["Penalty Details"] = "0 unjustified / 0 justified"

    for col in ["Missing Entries", "Justified Missing Entries", "Unjustified Missing Entries", "Penalty Points"]:
        monthly_eval[col] = monthly_eval[col].fillna(0)
    monthly_eval["Penalty Details"] = monthly_eval["Penalty Details"].fillna("0 unjustified / 0 justified")

    monthly_eval["Overall Score"] = (monthly_eval["Raw Overall Score"] - monthly_eval["Penalty Points"]).clip(lower=0, upper=100)
    monthly_eval["Month Date"] = pd.to_datetime(
        monthly_eval["Godina"].astype(int).astype(str) + "-" + monthly_eval["Mesec"].astype(int).astype(str).str.zfill(2) + "-01",
        errors="coerce",
    )
    monthly_eval["Month"] = monthly_eval["Month Date"].dt.strftime("%b %Y")
    monthly_eval = monthly_eval.sort_values(["Godina", "Mesec"])
    monthly_eval[["Overall Grade", "Overall Grade Text"]] = monthly_eval["Overall Score"].apply(lambda x: pd.Series(grade_from_score(x)))
    return monthly_eval


def show_evaluation_card(title, score):
    grade, text = grade_from_score(score)
    st.markdown(
        f"""
        <div class="metric-card">
            <div class="metric-title">{title}</div>
            <div class="metric-value">{grade}</div>
            <div class="metric-delta">{score:.1f}/100 · {text}</div>
        </div>
        """,
        unsafe_allow_html=True,
    )



def _safe_filename(value):
    txt = unicodedata.normalize("NFKD", str(value or "")).encode("ascii", "ignore").decode("ascii")
    txt = re.sub(r"[^A-Za-z0-9._-]+", "_", txt).strip("_")
    return txt or "technician_photo"



def photo_to_base64(uploaded_file, max_side=420, max_chars=45000):
    """Compresses an uploaded technician photo and returns a data URI safe for a Google Sheets cell."""
    if uploaded_file is None:
        return "", ""

    original_name = uploaded_file.name or "photo.jpg"
    file_bytes = uploaded_file.getvalue()

    try:
        from PIL import Image
        image = Image.open(BytesIO(file_bytes))
        image = image.convert("RGB")
        image.thumbnail((max_side, max_side))

        for quality in [82, 76, 70, 64, 58, 52, 46, 40]:
            buffer = BytesIO()
            image.save(buffer, format="JPEG", quality=quality, optimize=True)
            encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
            data_uri = f"data:image/jpeg;base64,{encoded}"
            if len(data_uri) <= max_chars:
                return data_uri, _safe_filename(os.path.splitext(original_name)[0]) + ".jpg"

        # If the image is still too large, reduce dimensions and try once more.
        image.thumbnail((300, 300))
        buffer = BytesIO()
        image.save(buffer, format="JPEG", quality=42, optimize=True)
        encoded = base64.b64encode(buffer.getvalue()).decode("utf-8")
        data_uri = f"data:image/jpeg;base64,{encoded}"
        if len(data_uri) <= max_chars:
            return data_uri, _safe_filename(os.path.splitext(original_name)[0]) + ".jpg"

        raise ValueError("Photo is still too large after compression. Use a smaller image.")
    except ImportError:
        # Fallback if Pillow is not installed: store the raw file only when it fits into one Sheets cell.
        ext = os.path.splitext(original_name)[1].lower().replace(".", "") or "png"
        mime = "image/jpeg" if ext in ["jpg", "jpeg"] else f"image/{ext}"
        encoded = base64.b64encode(file_bytes).decode("utf-8")
        data_uri = f"data:{mime};base64,{encoded}"
        if len(data_uri) > max_chars:
            raise ValueError("Photo is too large and Pillow is not installed for compression. Install Pillow or use a smaller image.")
        return data_uri, original_name


def show_base64_image(data_uri, width=150, caption=None):
    """Displays a Base64 data URI in Streamlit."""
    data_uri = str(data_uri or "").strip()
    if not data_uri:
        return
    st.image(data_uri, width=width, caption=caption)

def _find_header_index(headers, column_name):
    def norm(x):
        return re.sub(r"[^a-z0-9]+", "", str(x).strip().lower())
    target = norm(column_name)
    for idx, header in enumerate(headers, start=1):
        if norm(header) == target:
            return idx
    return None


def _canonical_admin_header(header):
    """Maps equivalent Sheet headers to one internal name.

    This prevents duplicate columns/rows when the Sheet uses underscore style
    such as Target_Activities instead of Target Activities.
    """
    def norm(x):
        return re.sub(r"[^a-z0-9]+", "", str(x).strip().lower())

    aliases = {
        "technician": "Technician",
        "tehnicar": "Technician",
        "active": "Active",
        "aktivan": "Active",
        "periodtype": "Period_Type",
        "targetactivitieshour": "Target Activities/Hour",
        "targetaph": "Target Activities/Hour",
        "targetactivities": "Target Activities",
        "targetutilization": "Target Utilization",
        "targetutilizationpct": "Target Utilization",
        "department": "Department",
        "position": "Position",
        "photofileid": "Photo_File_ID",
        "photofilename": "Photo_File_Name",
        "photoupdatedat": "Photo_Updated_At",
        "photobase64": "Photo_Base64",
    }
    return aliases.get(norm(header), str(header).strip())


def _find_canonical_header_index(headers, canonical_name):
    for idx, header in enumerate(headers, start=1):
        if _canonical_admin_header(header) == canonical_name:
            return idx
    return None


@_live_reads
def ensure_worksheet_columns(ws, required_columns):
    """Ensure the worksheet has all required columns and canonicalize known headers.

    This function intentionally does not delete duplicate columns. It rewrites known
    header names to canonical names and appends only truly missing logical columns.
    """
    values = ws.get_all_values()
    headers = values[0] if values else []
    if not headers:
        ws.update("A1", [required_columns])
        return required_columns

    headers = [str(h).replace("\ufeff", "").replace("​", "").strip() for h in headers]
    canonical_headers = []
    existing_canonicals = set()

    for h in headers:
        if h == "":
            canonical_headers.append(h)
            continue
        ch = _canonical_admin_header(h)
        canonical_headers.append(ch)
        existing_canonicals.add(ch)

    changed = canonical_headers != headers
    for col in required_columns:
        if _canonical_admin_header(col) not in existing_canonicals:
            canonical_headers.append(col)
            existing_canonicals.add(_canonical_admin_header(col))
            changed = True

    if changed:
        ws.update("A1", [canonical_headers])
    return canonical_headers

@_live_reads
def save_technician_admin_record(
    technician,
    active,
    period_type,
    target_aph,
    target_activities,
    target_utilization,
    department,
    position,
    username="",
    email="",
    receive_task_email="Yes",
    receive_task_reminder="Yes",
    receive_missing_time_email="Yes",
    receive_bn_email="Yes",
    supervisor="No",
    photo_file_id="",
    photo_file_name="",
    photo_base64="",
):
    """Creates or updates a technician in the new Technicians master sheet.

    Compatibility rule:
    - TECHNICIAN_TARGETS is still updated because Technician Evaluation uses it.
    - The old 'Aktivni Tehničari' sheet is not used as the master anymore.
      It is only kept for existing missing-entry logs until that logic is migrated.
    """
    technician = str(technician).strip()
    if not technician:
        raise ValueError("Technician name is required.")

    client = get_client()
    sh = get_spreadsheet(KPI_SHEET_ID)
    targets_ws = sh.worksheet(TECHNICIAN_TARGETS_SHEET_NAME)
    technicians_ws = sh.worksheet(TECHNICIANS_SHEET_NAME)
    active_ws = sh.worksheet(ACTIVE_TECH_SHEET_NAME)

    def normalize_name(x):
        return re.sub(r"\s+", " ", str(x or "").strip()).casefold()

    def existing_by_position(row, pos):
        return row[pos - 1] if len(row) >= pos else ""

    wanted = normalize_name(technician)
    active_status = "YES" if _yes_value(active) else "NO"
    receive_task_status = "YES" if _yes_value(receive_task_email) else "NO"
    receive_task_reminder_status = "YES" if _yes_value(receive_task_reminder) else "NO"
    receive_missing_time_status = "YES" if _yes_value(receive_missing_time_email) else "NO"
    receive_bn_status = "YES" if _yes_value(receive_bn_email) else "NO"
    supervisor_status = "YES" if _yes_value(supervisor) else "NO"

    # =====================================================
    # 1) Update the new TECHNICIANS master sheet
    # =====================================================
    technician_columns = [
        "Technician_ID", "Technician_Name", "Username", "Position", "Department",
        "Email", "Active", "Picture", "Receive_Task_Email",
        "Receive_Task_Reminder", "Receive_Missing_Time_Email", "Receive_BN_Email",
        "Supervisor"
    ]
    technicians_ws.update("A1:M1", [technician_columns])
    tech_values = technicians_ws.get_all_values()
    if not tech_values:
        tech_values = [technician_columns]

    technician_row_idx = None
    for row_idx, row in enumerate(tech_values[1:], start=2):
        row_name = row[1] if len(row) >= 2 else ""
        if normalize_name(row_name) == wanted:
            technician_row_idx = row_idx
            break

    if technician_row_idx is None:
        technician_row_idx = len(tech_values) + 1
        existing_tech_row = []
    else:
        existing_tech_row = tech_values[technician_row_idx - 1] if technician_row_idx <= len(tech_values) else []

    existing_id = existing_by_position(existing_tech_row, 1)
    if not existing_id:
        max_num = 0
        for row in tech_values[1:]:
            raw_id = row[0] if len(row) >= 1 else ""
            m = re.search(r"(\d+)$", str(raw_id))
            if m:
                max_num = max(max_num, int(m.group(1)))
        existing_id = f"TECH-{max_num + 1:06d}"

    existing_picture = existing_by_position(existing_tech_row, 8)
    master_picture = photo_base64 or existing_picture

    technicians_ws.update(f"A{technician_row_idx}:M{technician_row_idx}", [[
        existing_id,
        technician,
        str(username or existing_by_position(existing_tech_row, 3)).strip(),
        str(position or existing_by_position(existing_tech_row, 4)).strip(),
        str(department or existing_by_position(existing_tech_row, 5)).strip(),
        str(email or existing_by_position(existing_tech_row, 6)).strip(),
        active_status,
        master_picture,
        receive_task_status,
        receive_task_reminder_status,
        receive_missing_time_status,
        receive_bn_status,
        supervisor_status,
    ]])

    # =====================================================
    # 2) Keep the old 'Aktivni Tehničari' missing-entry sheet compatible
    # =====================================================
    # This sheet keeps its original structure:
    # Tehničar | Aktivan | date | date | ...
    # It is no longer the master database, but it must contain every active/inactive
    # technician row so the existing missing-hours date logging continues to work.
    active_values = active_ws.get_all_values()
    if not active_values:
        active_ws.update("A1:B1", [["Tehničar", "Aktivan"]])
        active_values = [["Tehničar", "Aktivan"]]

    active_headers = active_values[0]
    active_tech_col = _find_header_index(active_headers, "Tehničar") or 1
    active_status_col = _find_header_index(active_headers, "Aktivan") or 2

    active_row_idx = None
    for row_idx, row in enumerate(active_values[1:], start=2):
        row_name = row[active_tech_col - 1] if len(row) >= active_tech_col else ""
        if normalize_name(row_name) == wanted:
            active_row_idx = row_idx
            break

    legacy_active_status = "DA" if active_status == "YES" else "NE"
    if active_row_idx is None:
        next_row = len(active_values) + 1
        active_ws.update(f"A{next_row}:B{next_row}", [[technician, legacy_active_status]])
    else:
        active_ws.update_cell(active_row_idx, active_tech_col, technician)
        active_ws.update_cell(active_row_idx, active_status_col, legacy_active_status)

    # =====================================================
    # 3) Update TECHNICIAN_TARGETS for current evaluation logic
    # =====================================================
    target_columns = [
        "Technician", "Active", "Period_Type", "Target Activities/Hour", "Target Activities", "Target Utilization",
        "Department", "Position", "Photo_File_ID", "Photo_File_Name", "Photo_Updated_At", "Photo_Base64"
    ]

    targets_ws.update("A1:L1", [target_columns])
    values = targets_ws.get_all_values()
    if not values:
        values = [target_columns]

    target_row_idx = None
    for row_idx, row in enumerate(values[1:], start=2):
        row_name = row[0] if len(row) >= 1 else ""
        if normalize_name(row_name) == wanted:
            target_row_idx = row_idx
            break

    if target_row_idx is None:
        target_row_idx = len(values) + 1
        existing_row = []
    else:
        existing_row = values[target_row_idx - 1] if target_row_idx <= len(values) else []

    target_existing_photo = existing_by_position(existing_row, 12)
    now_value = datetime.now().strftime("%Y-%m-%d %H:%M:%S") if (photo_file_id or photo_base64) else existing_by_position(existing_row, 11)
    row_values = [
        technician,
        active_status,
        period_type,
        target_aph,
        target_activities,
        f"{normalize_percent_value(target_utilization, 85.0):g}%",
        department,
        position,
        photo_file_id or existing_by_position(existing_row, 9),
        photo_file_name or existing_by_position(existing_row, 10),
        now_value,
        photo_base64 or target_existing_photo or master_picture,
    ]

    targets_ws.update(f"A{target_row_idx}:L{target_row_idx}", [row_values])

    return True

def log_missing_technician_dates(missing_technicians, alert_day_ts):
    """Write missing work time into normalized MISSING_WORK_TIME sheet.

    The legacy 'Aktivni Tehničari' sheet is intentionally not used anymore.
    One row = one missing date for one technician.
    Duplicate key: Technician_ID + Missing_Date.
    """
    if not missing_technicians:
        return 0, []
    if is_weekend_day(alert_day_ts):
        return 0, []

    headers = ["Timestamp", "Technician_ID", "Technician_Name", "Missing_Date", "Note"]
    ws = _get_or_create_worksheet(KPI_SHEET_ID, MISSING_WORK_TIME_SHEET_NAME, headers)

    date_str = pd.to_datetime(alert_day_ts).strftime("%d.%m.%Y")
    timestamp = datetime.now(ZoneInfo("Europe/Belgrade")).strftime("%d.%m.%Y %H:%M:%S")

    tech_df, _ = load_technicians_master()
    by_name = {}
    if not tech_df.empty:
        for _, row in tech_df.iterrows():
            name = str(row.get("Technician_Name", "")).strip()
            if name:
                by_name[name] = row
                by_name[person_name_key(name)] = row

    # Duplicate protection must use the live sheet. A failed read raises instead
    # of returning an empty frame, otherwise every retry appended duplicates.
    with fresh_reads():
        existing_df = _missing_work_values_to_frame(ws.get_all_values(), headers)
    existing_keys = set()
    if not existing_df.empty:
        for _, row in existing_df.iterrows():
            key = (
                str(row.get("Technician_ID", "")).strip(),
                _normalize_date_string(row.get("Missing_Date", "")),
            )
            existing_keys.add(key)

    rows_to_append = []
    skipped = []
    for technician in missing_technicians:
        name = str(technician).strip()
        if not name:
            continue
        row = by_name.get(name)
        if row is None:
            row = by_name.get(person_name_key(name))
        tech_id = str(row.get("Technician_ID", "")).strip() if row is not None else ""

        # Fallback for temporary old data with no ID; still avoid duplicate by name/date.
        if tech_id:
            key = (tech_id, date_str)
            duplicate = key in existing_keys
        else:
            duplicate = False
            if not existing_df.empty:
                duplicate = any(
                    (person_name_key(r.get("Technician_Name", "")) == person_name_key(name) and _normalize_date_string(r.get("Missing_Date", "")) == date_str)
                    for _, r in existing_df.iterrows()
                )

        if duplicate:
            skipped.append(name)
            continue

        rows_to_append.append([timestamp, tech_id, name, date_str, ""])
        if tech_id:
            existing_keys.add((tech_id, date_str))

    if rows_to_append:
        ws.append_rows(rows_to_append, value_input_option="USER_ENTERED", table_range="A1")
        load_missing_work_time_log.clear()

    return len(rows_to_append), skipped




def _norm_text(value):
    return str(value).strip()


def _norm_key(value):
    return str(value).strip().lower().replace(" ", "_").replace("-", "_")


def _session_user():
    """Return the authenticated user without relying on a late module global."""
    user = st.session_state.get("user", {})
    return user if isinstance(user, dict) else {}


def _session_permissions():
    permissions = _session_user().get("permissions", {})
    return permissions if isinstance(permissions, dict) else {}


def _password_is_hashed(value):
    return str(value or "").startswith(f"{PASSWORD_HASH_SCHEME}$")


def _hash_password(password):
    """Create a salted PBKDF2-SHA256 password record using stdlib only."""
    raw = str(password or "")
    if not raw:
        raise ValueError("Password is required.")
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac(
        "sha256", raw.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS
    )
    salt_text = base64.urlsafe_b64encode(salt).decode("ascii")
    digest_text = base64.urlsafe_b64encode(digest).decode("ascii")
    return f"{PASSWORD_HASH_SCHEME}${PASSWORD_HASH_ITERATIONS}${salt_text}${digest_text}"


def _verify_password(stored_password, supplied_password):
    """Verify current hashes and legacy plaintext values in constant time."""
    stored = str(stored_password or "")
    supplied = str(supplied_password or "")
    if _password_is_hashed(stored):
        try:
            scheme, iterations_text, salt_text, digest_text = stored.split("$", 3)
            iterations = int(iterations_text)
            if scheme != PASSWORD_HASH_SCHEME or not 100_000 <= iterations <= 2_000_000:
                return False
            salt = base64.urlsafe_b64decode(salt_text.encode("ascii"))
            expected = base64.urlsafe_b64decode(digest_text.encode("ascii"))
            calculated = hashlib.pbkdf2_hmac(
                "sha256", supplied.encode("utf-8"), salt, iterations
            )
            return hmac.compare_digest(calculated, expected)
        except (TypeError, ValueError, UnicodeError):
            return False
    return hmac.compare_digest(stored.encode("utf-8"), supplied.encode("utf-8"))


def _password_auth_version(stored_password):
    """Non-secret fingerprint used to revoke remember tokens after password change."""
    return hashlib.sha256(str(stored_password or "").encode("utf-8")).hexdigest()[:24]


@_live_reads
def _upgrade_legacy_password(username, supplied_password):
    """Atomically replace one verified legacy plaintext password with a hash."""
    ws, _ = open_first_existing_worksheet(get_client(), AUTH_SHEET_ID, USER_SHEET_NAMES)
    values = ws.get_all_values()
    if not values:
        return None
    headers = [str(value).strip() for value in values[0]]
    username_col = next((i for i, value in enumerate(headers) if _norm_sheet_col(value) == "username"), None)
    password_col = next((i for i, value in enumerate(headers) if _norm_sheet_col(value) == "password"), None)
    if username_col is None or password_col is None:
        return None

    wanted = str(username or "").strip().casefold()
    matches = []
    for row_number, row in enumerate(values[1:], start=2):
        row_username = row[username_col] if username_col < len(row) else ""
        if str(row_username).strip().casefold() == wanted:
            matches.append((row_number, row))
    if len(matches) != 1:
        return None

    row_number, row = matches[0]
    stored = row[password_col] if password_col < len(row) else ""
    if _password_is_hashed(stored):
        return stored if _verify_password(stored, supplied_password) else None
    if not _verify_password(stored, supplied_password):
        return None

    upgraded = _hash_password(supplied_password)
    ws.update_cell(row_number, password_col + 1, upgraded)
    load_users_and_permissions.clear()
    load_admin_users_data.clear()
    return upgraded


@st.cache_resource
def _legacy_password_migration_state():
    return {"lock": threading.Lock(), "complete": False}


@_live_reads
def _migrate_all_legacy_passwords():
    """Hash every remaining legacy password in one live, serialized batch write."""
    state = _legacy_password_migration_state()
    with state["lock"]:
        if state["complete"]:
            return {}

        ws, _ = open_first_existing_worksheet(get_client(), AUTH_SHEET_ID, USER_SHEET_NAMES)
        values = ws.get_all_values()
        if not values:
            state["complete"] = True
            return {}
        headers = [str(value).strip() for value in values[0]]
        username_col = next((i for i, value in enumerate(headers) if _norm_sheet_col(value) == "username"), None)
        password_col = next((i for i, value in enumerate(headers) if _norm_sheet_col(value) == "password"), None)
        if username_col is None or password_col is None:
            raise ValueError("User&Password sheet nema Username/Password kolone.")

        password_letter = _column_number_to_letter(password_col + 1)
        updates = []
        migrated = {}
        for row_number, row in enumerate(values[1:], start=2):
            username = row[username_col] if username_col < len(row) else ""
            stored = row[password_col] if password_col < len(row) else ""
            username_key = str(username or "").strip().casefold()
            if not username_key or not str(stored or "") or _password_is_hashed(stored):
                continue
            hashed = _hash_password(stored)
            migrated[username_key] = hashed
            updates.append({
                "range": f"{password_letter}{row_number}",
                "values": [[hashed]],
            })

        if updates:
            ws.batch_update(updates, value_input_option="RAW")
            load_users_and_permissions.clear()
            load_admin_users_data.clear()
        state["complete"] = True
        return migrated


@st.cache_resource
def _login_attempt_store():
    return {"lock": threading.Lock(), "attempts": {}}


def _login_retry_after(username):
    key = str(username or "").strip().casefold() or "<blank>"
    now = time_module.monotonic()
    state = _login_attempt_store()
    with state["lock"]:
        recent = [
            stamp for stamp in state["attempts"].get(key, [])
            if now - stamp < LOGIN_ATTEMPT_WINDOW_SEC
        ]
        state["attempts"][key] = recent
        if len(recent) < LOGIN_MAX_ATTEMPTS:
            return 0
        return max(1, int(LOGIN_ATTEMPT_WINDOW_SEC - (now - recent[0])))


def _record_login_failure(username):
    key = str(username or "").strip().casefold() or "<blank>"
    now = time_module.monotonic()
    state = _login_attempt_store()
    with state["lock"]:
        recent = [
            stamp for stamp in state["attempts"].get(key, [])
            if now - stamp < LOGIN_ATTEMPT_WINDOW_SEC
        ]
        recent.append(now)
        state["attempts"][key] = recent


def _clear_login_failures(username):
    key = str(username or "").strip().casefold() or "<blank>"
    state = _login_attempt_store()
    with state["lock"]:
        state["attempts"].pop(key, None)


@st.cache_resource(ttl=1800)
def open_first_existing_worksheet(_client, sheet_id, possible_names):
    spreadsheet = get_spreadsheet(sheet_id)
    existing = {ws.title: ws for ws in spreadsheet.worksheets()}
    for name in possible_names:
        if name in existing:
            return existing[name], name
    raise ValueError(f"Ne postoji nijedan od tabova: {possible_names}. Postojeći tabovi: {list(existing.keys())}")


USER_MODULE_ACCESS = [
    ("Work_Tickets", "Work Tickets"),
    ("KPI_Process", "KPI Process"),
    ("Bottleneck", "Bottleneck"),
    ("OEE", "OEE & OLE"),
    ("Line_Verification", "Line Verification / Dummy"),
    ("Administration", "Administration"),
]
USER_ACCESS_COLUMNS = [
    column
    for module_key, _ in USER_MODULE_ACCESS
    for column in (f"View_{module_key}", f"Edit_{module_key}")
]
USER_NOTIFICATION_COLUMNS = [
    "Receive_Task_Email",
    "Receive_Task_Reminder",
    "Receive_Missing_Time_Email",
    "Receive_BN_Email",
]


@st.cache_data(ttl=60)
def load_users_and_permissions():
    client = get_client()

    users_ws, users_tab = open_first_existing_worksheet(client, AUTH_SHEET_ID, USER_SHEET_NAMES)
    perm_ws, perm_tab = open_first_existing_worksheet(client, AUTH_SHEET_ID, PERMISSION_SHEET_NAMES)

    users = pd.DataFrame(users_ws.get_all_records())
    permissions = pd.DataFrame(perm_ws.get_all_records())

    users = clean_columns(users)
    permissions = clean_columns(permissions)

    # Normalise required user columns
    user_required = ["Username", "Password", "Full_Name", "Role", "Active"]
    missing_users = [c for c in user_required if c not in users.columns]
    if missing_users:
        raise ValueError(f"Nedostaju kolone u User&Password tabu: {missing_users}")

    if "Role" not in permissions.columns:
        raise ValueError("Nedostaje kolona 'Role' u Autorisation tabu.")

    # Optional user columns used by Work Tickets / notifications.
    # They are added safely if older User&Password sheets do not have them yet.
    for optional_col in ["Email", "Technician_ID", *USER_ACCESS_COLUMNS, *USER_NOTIFICATION_COLUMNS]:
        if optional_col not in users.columns:
            users[optional_col] = ""

    users["Username_norm"] = users["Username"].astype(str).str.strip().str.lower()
    users["Password_norm"] = users["Password"].astype(str)
    users["Role_norm"] = users["Role"].astype(str).str.strip().str.lower()
    users["Active_norm"] = users["Active"].astype(str).str.strip().str.upper()
    users["Technician_ID_norm"] = users["Technician_ID"].astype(str).str.strip().str.upper()

    permissions["Role_norm"] = permissions["Role"].astype(str).str.strip().str.lower()

    return users, permissions, users_tab, perm_tab


def build_permission_dict(permissions_df, role):
    role_norm = str(role).strip().lower()
    row = permissions_df[permissions_df["Role_norm"] == role_norm]
    if row.empty:
        return {}

    row = row.iloc[0].to_dict()
    result = {}

    for col, value in row.items():
        if col in ["Role", "Role_norm"]:
            continue
        result[_norm_key(col)] = str(value).strip().upper() == "YES"

    return result


def has_permission(permission_dict, permission_name):
    key = _norm_key(permission_name)
    return bool(permission_dict.get(key, False))


def is_admin_user(user_data=None):
    if user_data is None:
        user_data = st.session_state.get("user", {})
    return str(user_data.get("role", "")).strip().lower() == "admin"


def has_any_permission(permission_dict, permission_names, allow_admin=True, user_data=None):
    if allow_admin and user_data is not None and is_admin_user(user_data):
        return True
    return any(has_permission(permission_dict, name) for name in permission_names)


# =====================================================
# V2.0 MODULE REGISTRY / PERMISSION MATRIX
# =====================================================
# One central source of truth controls:
# - sidebar visibility
# - direct-access protection
# - admin permission columns
# - labels shown to users
#
# Important rule: a module is shown only when the role has one of the
# listed permission aliases set to YES in the Authorisation/Permissions sheet.
# Admin keeps fallback access so the system cannot be locked accidentally.
MODULE_REGISTRY = [
    {
        "access_key": "Work_Tickets",
        "admin_label": "Work Tickets",
        "user_label": "My Tasks",
        "icon": "🧾",
        "permission_aliases": ["My_Tasks", "Work_Tickets", "Task", "Tasks"],
        "description": "Zadaci, Kanban tabla i unos vremena rada. Unos ovde automatski ide u KPI.",
        "admin_only_label": False,
    },
    {
        "access_key": "KPI_Process",
        "admin_label": "KPI Process",
        "user_label": "KPI Process",
        "icon": "📊",
        "permission_aliases": ["KPI_Process", "KPI", "KPI_Dashboard"],
        "description": "Iskorišćenost, aktivnosti, ocena tehničara, alarmi i izvoz izveštaja.",
        "admin_only_label": False,
    },
    {
        "access_key": "Bottleneck",
        "admin_label": "Bottleneck",
        "user_label": "Bottleneck",
        "icon": "⏱️",
        "permission_aliases": ["BN_Entry", "BN_Module", "Bottleneck", "BN"],
        "description": "Unos i praćenje bottleneck vremena po mašini, sa zaštitom od duplikata.",
        "admin_only_label": False,
    },
    {
        "access_key": "OEE",
        "admin_label": "OEE",
        "user_label": "OEE",
        "icon": "🏭",
        "permission_aliases": ["OEE"],
        "description": "Aktivne mašine, unos smene, efikasnost opreme i učinak operatera.",
        "admin_only_label": False,
    },
    {
        "access_key": "Uprava",
        "admin_label": "Uprava",
        "user_label": "Uprava",
        "icon": "🧭",
        "permission_aliases": ["Uprava", "Management", "Reports", "OEE"],
        "description": "Cela fabrika na jednom ekranu: OEE po projektu, najveći gubici, akcije i pokrivenost unosa.",
        "admin_only_label": False,
    },
    {
        "access_key": "Line_Verification",
        "admin_label": "Line Verification / Dummy",
        "user_label": "Line Verification / Dummy",
        "icon": "✅",
        "permission_aliases": ["Line_Verification", "Line Verification", "Dummy", "Line_Verification_Dummy"],
        "description": "Provera linija dummy komadima: OK/NOK pregled i nedeljni alarm.",
        "admin_only_label": False,
    },
    {
        "access_key": "Administration",
        "admin_label": "Administration",
        "user_label": "Administration",
        "icon": "⚙️",
        "permission_aliases": ["Admin_panel", "Administration", "Settings"],
        "description": "Korisnici, lozinke, prava pristupa i OEE podešavanja.",
        "admin_only_label": True,
    },
]


def get_module_config(module_label):
    for module in MODULE_REGISTRY:
        if module_label in [module["admin_label"], module["user_label"]]:
            return module
    return None


def module_display_name(module):
    if is_admin_user():
        return module["admin_label"]
    return module["user_label"]


def module_display_label(module_name):
    module = get_module_config(module_name)
    if not module:
        return module_name
    if module_name == "OEE":
        return "🏭 OEE & OLE"
    return f"{module.get('icon', '')} {module_name}"


def _parse_user_override(value):
    raw = str(value or "").strip().upper()
    if raw in ["YES", "Y", "DA", "TRUE", "1", "ALLOW", "ALLOWED"]:
        return True
    if raw in ["NO", "N", "NE", "FALSE", "0", "BLOCK", "BLOCKED"]:
        return False
    return None


def build_effective_permission_dict(permissions_df, user_row):
    """Merge role permissions with optional per-user View/Edit overrides."""
    result = build_permission_dict(permissions_df, user_row.get("Role", ""))
    admin_default = str(user_row.get("Role", "")).strip().lower() == "admin"

    for module in MODULE_REGISTRY:
        access_key = module["access_key"]
        aliases = module.get("permission_aliases", [])
        role_allowed = admin_default or any(has_permission(result, alias) for alias in aliases)
        view_override = _parse_user_override(user_row.get(f"View_{access_key}", ""))
        edit_override = _parse_user_override(user_row.get(f"Edit_{access_key}", ""))
        can_view = role_allowed if view_override is None else view_override
        can_edit = role_allowed if edit_override is None else edit_override
        if edit_override is True and view_override is not False:
            can_view = True
        if not can_view:
            can_edit = False
        result[_norm_key(f"View_{access_key}")] = bool(can_view)
        result[_norm_key(f"Edit_{access_key}")] = bool(can_edit)
    return result


def has_module_access(permission_dict, module_label, action="view", user_data=None):
    module = get_module_config(module_label)
    if not module:
        return False
    access_key = module.get("access_key", _norm_key(module.get("admin_label", module_label)))
    effective_key = _norm_key(f"{action}_{access_key}")
    if effective_key in permission_dict:
        return bool(permission_dict[effective_key])
    # Compatibility for remembered sessions created before the v9.3 columns existed.
    return has_any_permission(
        permission_dict,
        module.get("permission_aliases", []),
        allow_admin=True,
        user_data=user_data,
    )


def can_view_module(module_label, permission_dict=None):
    permissions = _session_permissions() if permission_dict is None else permission_dict
    return has_module_access(
        permissions, module_label, "view", user_data=_session_user()
    )


def can_edit_module(module_label, permission_dict=None):
    permissions = _session_permissions() if permission_dict is None else permission_dict
    return has_module_access(
        permissions, module_label, "edit", user_data=_session_user()
    )


def user_allowed_modules(permission_dict, user_data=None):
    user_data = user_data or st.session_state.get("user", {})
    modules = []

    for module in MODULE_REGISTRY:
        if has_module_access(
            permission_dict, module["admin_label"], "view", user_data=user_data
        ):
            modules.append(module_display_name(module))

    # Remove duplicates while preserving order. This protects roles that have both
    # My_Tasks and Work_Tickets aliases enabled.
    return list(dict.fromkeys(modules))


def require_module_access(internal_module_name, permission_aliases):
    module = get_module_config(internal_module_name)
    allowed = can_view_module(internal_module_name) if module else has_any_permission(
        _session_permissions(), permission_aliases, allow_admin=True, user_data=_session_user()
    )
    if not allowed:
        st.error(f"Nemaš dozvolu za {internal_module_name} modul.")
        st.stop()


def require_module_edit(internal_module_name):
    if not can_edit_module(internal_module_name):
        st.error(f"Imaš samo pregled za {internal_module_name}; unos i izmene nisu dozvoljeni.")
        st.stop()


def _user_payload_from_row(user, permissions):
    permission_dict = build_effective_permission_dict(permissions, user)
    return {
        "username": user["Username"],
        "full_name": user["Full_Name"],
        "role": user["Role"],
        "email": str(user.get("Email", "") or "").strip(),
        "technician_id": str(user.get("Technician_ID", "") or "").strip(),
        "permissions": permission_dict,
        "auth_version": _password_auth_version(user.get("Password", user.get("Password_norm", ""))),
    }


def authenticate_user(username, password):
    users, permissions, users_tab, perm_tab = load_users_and_permissions()
    username_norm = str(username).strip().lower()
    password_raw = str(password)
    candidates = users[
        (users["Username_norm"] == username_norm)
        & (users["Active_norm"] == "YES")
    ]
    for _, candidate in candidates.iterrows():
        stored = str(candidate.get("Password_norm", "") or "")
        if not _verify_password(stored, password_raw):
            continue
        user_row = candidate.to_dict()
        if not _password_is_hashed(stored):
            migrated = _migrate_all_legacy_passwords()
            upgraded = migrated.get(username_norm)
            if not upgraded:
                # Another worker may have completed the batch between our cached
                # authentication read and this migration attempt.
                upgraded = _upgrade_legacy_password(username_norm, password_raw)
            if not upgraded:
                return None
            user_row["Password"] = upgraded
            user_row["Password_norm"] = upgraded
        else:
            _migrate_all_legacy_passwords()
        payload = _user_payload_from_row(user_row, permissions)
        payload["users_tab"] = users_tab
        payload["permissions_tab"] = perm_tab
        return payload
    return None


def _load_active_user_without_password(username):
    """Restore a remembered session only for a user who still exists and is active."""
    users, permissions, users_tab, perm_tab = load_users_and_permissions()
    username_norm = str(username).strip().lower()
    match = users[(users["Username_norm"] == username_norm) & (users["Active_norm"] == "YES")]
    if match.empty:
        return None
    payload = _user_payload_from_row(match.iloc[0].to_dict(), permissions)
    payload["users_tab"] = users_tab
    payload["permissions_tab"] = perm_tab
    return payload


def _remember_secret():
    """Return the explicitly configured signing key or disable Remember me."""
    try:
        configured = str(st.secrets.get("REMEMBER_ME_SECRET", "") or "").strip()
        if configured:
            return configured.encode("utf-8")
    except Exception:
        return None
    return None


def _make_remember_token(username, auth_version):
    secret = _remember_secret()
    if not secret:
        return None
    expires = int(time_module.time()) + REMEMBER_DAYS * 24 * 60 * 60
    payload = json.dumps(
        {"u": str(username), "v": str(auth_version or ""), "exp": expires},
        separators=(",", ":"),
    )
    signature = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
    import base64 as _b64
    encoded = _b64.urlsafe_b64encode(payload.encode("utf-8")).decode("ascii")
    return f"{encoded}.{signature}"


def _read_remember_token(token):
    if not token or "." not in str(token):
        return None
    try:
        secret = _remember_secret()
        if not secret:
            return None
        import base64 as _b64
        encoded, supplied = str(token).rsplit(".", 1)
        payload = _b64.urlsafe_b64decode(encoded.encode("ascii")).decode("utf-8")
        expected = hmac.new(secret, payload.encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(supplied, expected):
            return None
        data = json.loads(payload)
        if int(data.get("exp", 0)) < int(time_module.time()):
            return None
        username = str(data.get("u", "")).strip()
        auth_version = str(data.get("v", "")).strip()
        if not username or not auth_version:
            return None
        return {"username": username, "auth_version": auth_version}
    except Exception:
        return None


def _set_remember_cookie(user_data):
    if COOKIE_MANAGER is None:
        return False
    try:
        token = _make_remember_token(
            user_data.get("username", ""), user_data.get("auth_version", "")
        )
        if not token:
            return False
        COOKIE_MANAGER.set(
            REMEMBER_COOKIE_NAME,
            token,
            expires_at=datetime.now() + timedelta(days=REMEMBER_DAYS),
            key="set_lianbo_remember_cookie",
        )
        return True
    except Exception:
        return False


def _delete_remember_cookie():
    if COOKIE_MANAGER is None:
        return
    try:
        COOKIE_MANAGER.delete(REMEMBER_COOKIE_NAME, key="delete_lianbo_remember_cookie")
    except Exception:
        return


def _try_restore_remembered_login():
    if COOKIE_MANAGER is None or st.session_state.get("remember_restore_attempted"):
        return False
    try:
        # The cookie component reports browser cookies only after it has been
        # rendered once. Reading on the very first run always returned None and
        # Remember me never worked; allow a few runs until cookies are loaded.
        all_cookies = COOKIE_MANAGER.get_all() or {}
    except Exception:
        all_cookies = {}
    attempts = int(st.session_state.get("remember_restore_runs", 0)) + 1
    st.session_state["remember_restore_runs"] = attempts
    if not all_cookies and attempts < 3:
        return False
    st.session_state["remember_restore_attempted"] = True
    try:
        token = all_cookies.get(REMEMBER_COOKIE_NAME) or COOKIE_MANAGER.get(REMEMBER_COOKIE_NAME)
        token_data = _read_remember_token(token)
        if not token_data:
            return False
        user_data = _load_active_user_without_password(token_data["username"])
        if not user_data:
            _delete_remember_cookie()
            return False
        if not hmac.compare_digest(
            str(token_data.get("auth_version", "")).encode("utf-8"),
            str(user_data.get("auth_version", "")).encode("utf-8"),
        ):
            _delete_remember_cookie()
            return False
        st.session_state["authenticated"] = True
        st.session_state["user"] = user_data
        st.session_state.setdefault("selected_module", None)
        st.session_state["remember_me_active"] = True
        return True
    except Exception:
        return False


def require_login():
    st.session_state.setdefault("authenticated", False)
    if st.session_state["authenticated"]:
        return True
    if _try_restore_remembered_login():
        st.rerun()

    st.markdown(f"""
    <div class="login-card">
        <img class="login-logo" src="data:image/png;base64,{APP_LOGO_BASE64}" />
        <div class="login-title">Sign in</div>
        <div class="login-subtitle">Lianbo Project Performance Hub</div>
    </div>
    """, unsafe_allow_html=True)

    left_login, center_login, right_login = st.columns([1.2, 1.0, 1.2])
    with center_login:
        remember_available = COOKIE_MANAGER is not None and _remember_secret() is not None
        with st.form("login_form", clear_on_submit=False):
            username = st.text_input("Username", placeholder="Username")
            password = st.text_input("Password", type="password", placeholder="Password")
            remember_me = st.checkbox(
                "Remember me",
                value=remember_available,
                key="login_remember_me",
                disabled=not remember_available,
            )
            login_clicked = st.form_submit_button("Login", use_container_width=True)
        if not remember_available:
            st.caption("Remember me is disabled until REMEMBER_ME_SECRET is configured.")

    st.markdown('<div class="login-helper">Access controlled by administrator</div>', unsafe_allow_html=True)

    if login_clicked:
        retry_after = _login_retry_after(username)
        if retry_after > 0:
            st.error(
                f"Previše neuspešnih pokušaja. Pokušaj ponovo za približno "
                f"{max(1, math.ceil(retry_after / 60))} min."
            )
        else:
            try:
                user_data = authenticate_user(username, password)
                if user_data is None:
                    _record_login_failure(username)
                    st.error("Pogrešan username/password ili korisnik nije aktivan.")
                else:
                    _clear_login_failures(username)
                    st.session_state["authenticated"] = True
                    st.session_state["user"] = user_data
                    st.session_state["selected_module"] = None
                    st.session_state["remember_me_active"] = bool(remember_me)
                    if remember_me:
                        _set_remember_cookie(user_data)
                    else:
                        _delete_remember_cookie()
                    st.rerun()
            except Exception as e:
                st.error("Login nije uspeo. Proveri AUTH Google Sheet, tabove, kolone i permission za service account.")
                st.write(e)
    st.stop()


def logout():
    for name in list(st.session_state):
        if str(name).startswith(("ops_", "oee_pending", "oee_existing", "oee_included_shift", "oee_clear_after_save", "_oee_save_notification_warning")):
            st.session_state.pop(name, None)
    st.session_state.pop("_oee_cache_report_download", None)
    _delete_remember_cookie()
    for key in ["authenticated", "user", "selected_module", "remember_me_active", "remember_restore_attempted"]:
        st.session_state.pop(key, None)
    st.rerun()


GLOBAL_REFRESH_SESSION_KEYS = {
    "_all_activities_sync_done",
    "_all_activities_sync_result",
    "automatic_checks_last_run",
    "missing_work_time_check_result",
    "missing_bn_check_result",
    "open_task_reminder_result",
    "bn_deviation_batch_result",
    "_task_status_sync_done",
    "_work_ticket_id_migration_done",
    "_work_ticket_id_migration_result",
    "_bn_forms_sync_at",
    "_bn_forms_sync_result",
}


def invalidate_all_app_data():
    """Invalidate every module data cache without logging the user out.

    The authenticated user, selected module and Remember me state are intentionally
    preserved. All Google Sheets data, cached spreadsheet/client resources and
    module synchronization markers are rebuilt on the next rerun.
    """
    # Data snapshots are refreshed globally, but the authenticated Google client
    # and opened Spreadsheet resources are intentionally preserved. Recreating
    # them on every refresh causes unnecessary metadata requests and 429 errors.
    st.cache_data.clear()
    clear_google_sheets_read_cache()
    mark_activity_sync_needed()
    try:
        getattr(GOOGLE_SHEETS_ENGINE, "stats", {})["last_stale_at"] = 0.0
    except Exception:
        pass

    for key in list(st.session_state.keys()):
        if key in GLOBAL_REFRESH_SESSION_KEYS or key.startswith((
            "_all_activities_",
            "_task_status_",
            "_data_engine_",
            "_oee_cache_",
            "_bn_cache_",
            "_kpi_cache_",
        )):
            st.session_state.pop(key, None)

    st.session_state["_global_refresh_notice"] = (
        "Svi moduli su osveženi. Google Sheets podaci i ALL_ACTIVITIES sync "
        "biće ponovo učitani iz izvora."
    )
    st.session_state["_global_refresh_at"] = datetime.now(ZoneInfo("Europe/Belgrade")).strftime(
        "%d.%m.%Y %H:%M:%S"
    )


def refresh_data():
    invalidate_all_app_data()
    st.rerun()


def clean_columns(df):
    df = df.copy()
    df.columns = (
        df.columns.astype(str)
        .str.strip()
        .str.replace("\xa0", " ", regex=False)
        .str.replace(r"\s+", " ", regex=True)
        .str.replace(".", "", regex=False)
    )
    return df


COLOR_MAP = {
    "Effective_Hours": "#22D3EE",
    "Work_Hours": "#3B82F6",
    "Undocumented_Time": "#EF4444",
    "Activities": "#F59E0B",
    "Utilization_%": "#22C55E",
    "Activity_Factor_%": "#A78BFA",
    "Efficiency_%": "#14B8A6",
    "Activities_Per_Hour": "#14B8A6",
    "Total_Hours": "#22D3EE",
    "Cumulative_%": "#F59E0B",
    "BN_sec": "#22D3EE",
    "Average_BN_sec": "#22C55E",
    "Max_BN_sec": "#EF4444",
    "Checks": "#22D3EE",
    "NOK_Checks": "#EF4444",
}

# Human readable (Serbian) series names for legends and tooltips.
SERIES_LABELS = {
    "Effective_Hours": "Efektivni sati",
    "Work_Hours": "Radni sati",
    "Undocumented_Time": "Nedokumentovano",
    "Activities": "Aktivnosti",
    "Utilization_%": "Iskorišćenost %",
    "Activity_Factor_%": "Faktor aktivnosti %",
    "Efficiency_%": "Aktivnosti / sat",
    "Activities_Per_Hour": "Aktivnosti / sat",
    "Total_Hours": "Ukupno sati",
    "Cumulative_%": "Kumulativ %",
    "BN_sec": "BN [s]",
    "NOK_Checks": "NOK provere",
    "Overall Score": "Ukupna ocena",
}

AXIS_LABELS = {
    "Radni_dan": "Radni dan", "Mesec": "Mesec", "Godina": "Godina", "Datum": "Datum",
    "Tehničar/Inženjer": "Tehničar", "Kategorija rada": "Kategorija", "Opis aktivnosti": "Aktivnost",
    "Date": "Datum", "Project": "Projekat", "Machine": "Mašina",
}

_MONTH_NAMES = {1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "Maj", 6: "Jun", 7: "Jul", 8: "Avg", 9: "Sep", 10: "Okt", 11: "Nov", 12: "Dec"}


def series_label(name):
    return SERIES_LABELS.get(name, str(name).replace("_", " "))


def format_x_label(value, x_col=None):
    if x_col == "Mesec":
        try:
            return _MONTH_NAMES.get(int(value), str(value))
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, pd.Timestamp):
        return value.strftime("%d.%m.%Y")
    try:
        if hasattr(value, "strftime"):
            return value.strftime("%d.%m.%Y")
    except Exception:
        return str(value)
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def style_chart(fig):
    """Industrial chart theme shared by every module (one look everywhere)."""
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(10,17,32,0.55)",
        colorway=ui.CHART_COLORS,
        font=dict(family="Inter, Segoe UI, Arial", size=12, color="#CBD5E1"),
        title=dict(x=0.01, xanchor="left", font=dict(family="Inter, Segoe UI, Arial", size=15, color="#F1F5F9")),
        legend=dict(
            bgcolor="rgba(0,0,0,0)",
            font=dict(family="Inter, Segoe UI, Arial", size=11, color="#CBD5E1"),
            orientation="h",
            yanchor="bottom",
            y=1.02,
            xanchor="right",
            x=1,
        ),
        margin=dict(l=48, r=24, t=64, b=44),
        hoverlabel=dict(bgcolor="#0F172A", bordercolor="#22D3EE", font=dict(size=12, color="#F8FAFC")),
        separators=",.",
    )
    fig.update_xaxes(
        showgrid=False,
        zeroline=False,
        showline=True,
        linecolor="rgba(148,163,184,0.35)",
        ticks="outside",
        tickcolor="rgba(148,163,184,0.35)",
        tickfont=dict(color="#A9B9CF", size=11),
        title_font=dict(color="#93A4BC", size=11),
    )
    fig.update_yaxes(
        gridcolor="rgba(148,163,184,0.12)",
        griddash="dot",
        zeroline=False,
        showline=False,
        tickfont=dict(color="#A9B9CF", size=11),
        title_font=dict(color="#93A4BC", size=11),
    )
    return fig


def add_label_box(fig, x, y, text):
    fig.add_annotation(
        x=x, y=y, text=text, showarrow=False, yshift=10,
        bgcolor="rgba(15, 23, 42, 0.86)", bordercolor="rgba(148, 163, 184, 0.22)", borderwidth=1, borderpad=3,
        font=dict(family="Inter, Segoe UI, Arial", size=10, color="#F8FAFC"),
        xanchor="center", yanchor="bottom",
    )


def _value_format(decimals):
    return ":,.0f" if decimals == 0 else f":,.{int(decimals)}f"


def create_grouped_bar(data, x_col, y_cols, title, y_title="", decimals=2, target=None):
    """Clean grouped bar chart: value labels on bars (hidden automatically when
    crowded), Serbian series names, optional target line."""
    fig = go.Figure()
    if data.empty:
        fig.update_layout(title=title)
        return style_chart(fig)
    x_labels = [format_x_label(v, x_col) for v in data[x_col].tolist()]
    fmt = _value_format(decimals)
    show_text = len(x_labels) * max(len(y_cols), 1) <= 36
    for y_col in y_cols:
        y_values = pd.to_numeric(data[y_col], errors="coerce").fillna(0).tolist()
        label = series_label(y_col)
        fig.add_trace(go.Bar(
            x=x_labels,
            y=y_values,
            name=label,
            marker=dict(color=COLOR_MAP.get(y_col), line=dict(width=0)),
            texttemplate=("%{y" + fmt + "}") if show_text else None,
            textposition="outside",
            textfont=dict(size=10, color="#CBD5E1"),
            cliponaxis=False,
            hovertemplate="<b>%{x}</b><br>" + label + ": %{y" + fmt + "}<extra></extra>",
        ))
    if target is not None:
        fig.add_hline(y=float(target), line_dash="dash", line_color="#F59E0B", line_width=1.5,
                      annotation_text=f"Cilj {target:g}", annotation_position="top left",
                      annotation_font=dict(color="#F59E0B", size=10))
    fig.update_layout(
        title=title,
        barmode="group",
        bargap=0.28,
        bargroupgap=0.06,
        xaxis=dict(type="category", title=AXIS_LABELS.get(x_col, x_col)),
        yaxis=dict(title=y_title),
        uniformtext=dict(minsize=8, mode="hide"),
        showlegend=len(y_cols) > 1,
    )
    return style_chart(fig)


def create_oee_gauge(value, title, max_value=None):
    try:
        value = float(value)
    except Exception:
        value = 0.0

    if max_value is None:
        max_value = 100
    max_value = 100.0

    # OEE and components are capped at 100% for dashboard display and calculation.
    red_end = min(60, max_value)
    yellow_end = min(85, max_value)

    bar_color = "#22C55E" if value >= yellow_end else ("#F59E0B" if value >= red_end else "#EF4444")
    fig = go.Figure(go.Indicator(
        mode="gauge+number",
        value=value,
        number={"suffix": "%", "valueformat": ".1f", "font": {"family": "Inter, Segoe UI, Arial", "size": 30, "color": "#F8FAFC"}},
        title={"text": title, "font": {"family": "Inter, Segoe UI, Arial", "size": 13, "color": "#93A4BC"}},
        gauge={
            "shape": "angular",
            "axis": {"range": [0, max_value], "tickwidth": 1, "tickcolor": "#475569", "tickfont": {"size": 10, "color": "#93A4BC"}},
            "bar": {"color": bar_color, "thickness": 0.28},
            "bgcolor": "rgba(15,23,42,0.6)",
            "borderwidth": 0,
            "steps": [
                {"range": [0, red_end], "color": "rgba(239,68,68,0.22)"},
                {"range": [red_end, yellow_end], "color": "rgba(245,158,11,0.22)"},
                {"range": [yellow_end, max_value], "color": "rgba(34,197,94,0.22)"},
            ],
            "threshold": {
                "line": {"color": "#F59E0B", "width": 3},
                "thickness": 0.85,
                "value": 85,
            },
        },
    ))

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Inter, Segoe UI, Arial", color="#E5E7EB"),
        margin=dict(l=18, r=18, t=45, b=12),
        height=230,
    )
    return fig


def show_gauge_row(items, key_prefix, max_value=None):
    cols = st.columns(len(items))
    for idx, (label, value) in enumerate(items):
        with cols[idx]:
            safe_key = f"{key_prefix}_{idx}_{label}".replace(" ", "_").replace("|", "_").replace("/", "_").replace(".", "_")
            st.plotly_chart(create_oee_gauge(value, label, max_value=max_value), use_container_width=True, key=safe_key)


def create_line_chart(data, x_col, y_col, title, y_title="", decimals=2, target=None):
    """Trend line with soft area fill, value labels for short series and the
    latest value highlighted."""
    fig = go.Figure()
    if data.empty:
        fig.update_layout(title=title)
        return style_chart(fig)
    x_labels = [format_x_label(v, x_col) for v in data[x_col].tolist()]
    y_values = pd.to_numeric(data[y_col], errors="coerce").fillna(0).tolist()
    color = COLOR_MAP.get(y_col, "#22D3EE")
    fmt = _value_format(decimals)
    label = series_label(y_col)
    short = len(x_labels) <= 16
    fig.add_trace(go.Scatter(
        x=x_labels,
        y=y_values,
        mode="lines+markers+text" if short else "lines+markers",
        name=label,
        line=dict(color=color, width=2.6, shape="spline", smoothing=0.6),
        marker=dict(size=7, color=color, line=dict(width=1.5, color="#0A1120")),
        fill="tozeroy",
        fillcolor="rgba(34,211,238,0.08)",
        texttemplate=("%{y" + fmt + "}") if short else None,
        textposition="top center",
        textfont=dict(size=10, color="#CBD5E1"),
        hovertemplate="<b>%{x}</b><br>" + label + ": %{y" + fmt + "}<extra></extra>",
    ))
    if x_labels:
        fig.add_trace(go.Scatter(
            x=[x_labels[-1]], y=[y_values[-1]], mode="markers", showlegend=False, hoverinfo="skip",
            marker=dict(size=13, color=color, line=dict(width=3, color="#F8FAFC")),
        ))
    if target is not None:
        fig.add_hline(y=float(target), line_dash="dash", line_color="#F59E0B", line_width=1.5,
                      annotation_text=f"Cilj {target:g}", annotation_position="top left",
                      annotation_font=dict(color="#F59E0B", size=10))
    fig.update_layout(
        title=title,
        xaxis=dict(type="category", title=AXIS_LABELS.get(x_col, x_col)),
        yaxis=dict(title=y_title, rangemode="tozero"),
        showlegend=False,
        hovermode="x",
    )
    return style_chart(fig)


def create_pareto_chart(data, label_col, value_col, cumulative_col, title):
    """Classic industrial Pareto: sorted bars + cumulative % line on a second axis
    with the 80 % reference."""
    fig = go.Figure()
    if data.empty:
        fig.update_layout(title=title)
        return style_chart(fig)
    labels = [str(v) if len(str(v)) <= 28 else str(v)[:27] + "…" for v in data[label_col].tolist()]
    values = pd.to_numeric(data[value_col], errors="coerce").fillna(0).tolist()
    cumulative = pd.to_numeric(data[cumulative_col], errors="coerce").fillna(0).tolist()
    colors = ["#22D3EE" if c <= 80 else "#475569" for c in cumulative]
    fig.add_trace(go.Bar(
        x=labels, y=values, name="Sati", marker=dict(color=colors, line=dict(width=0)),
        texttemplate="%{y:,.1f}", textposition="outside", textfont=dict(size=10, color="#CBD5E1"), cliponaxis=False,
        customdata=data[label_col].astype(str).tolist(),
        hovertemplate="<b>%{customdata}</b><br>%{y:,.2f} h<extra></extra>",
    ))
    fig.add_trace(go.Scatter(
        x=labels, y=cumulative, name="Kumulativ %", yaxis="y2", mode="lines+markers",
        line=dict(color="#F59E0B", width=2.4), marker=dict(size=7, color="#F59E0B"),
        hovertemplate="Kumulativ: %{y:,.1f} %<extra></extra>",
    ))
    fig.add_shape(type="line", xref="paper", x0=0, x1=1, yref="y2", y0=80, y1=80,
                  line=dict(color="rgba(245,158,11,0.55)", width=1, dash="dash"))
    fig.add_annotation(xref="paper", x=0.0, yref="y2", y=80, text="80 %", showarrow=False, yshift=8,
                       xanchor="left", font=dict(color="#F59E0B", size=10))
    fig.update_layout(
        title=title,
        xaxis=dict(type="category", tickangle=-30, title=""),
        yaxis=dict(title="h"),
        yaxis2=dict(title="%", overlaying="y", side="right", range=[0, 105], showgrid=False,
                    tickfont=dict(color="#F59E0B", size=11), ticksuffix=" %"),
        bargap=0.3,
        height=480,
    )
    return style_chart(fig)


def create_pie_chart(category, names_col="Kategorija rada", values_col="Effective_Hours", title="Vreme po kategoriji", unit="h"):
    """Donut chart with the total in the center."""
    data = category.copy()
    data[values_col] = pd.to_numeric(data[values_col], errors="coerce").fillna(0)
    total = float(data[values_col].sum())
    fig = go.Figure(go.Pie(
        labels=data[names_col].astype(str).tolist(),
        values=data[values_col].tolist(),
        hole=0.62,
        sort=True,
        direction="clockwise",
        textinfo="percent",
        textposition="inside",
        insidetextorientation="horizontal",
        marker=dict(colors=ui.CHART_COLORS, line=dict(color="#0A1120", width=2)),
        hovertemplate="<b>%{label}</b><br>%{value:,.1f} " + unit + " · %{percent}<extra></extra>",
    ))
    fig.update_layout(
        title=title,
        legend=dict(orientation="v", yanchor="middle", y=0.5, xanchor="left", x=1.02),
        annotations=[dict(
            text=f"<b>{ui.format_number(total, 1)}</b><br>{unit} ukupno",
            x=0.5, y=0.5, showarrow=False, font=dict(size=20, color="#F1F5F9"),
        )],
    )
    style_chart(fig)
    fig.update_layout(legend=dict(orientation="v", yanchor="middle", y=0.5, xanchor="left", x=1.02))
    return fig


def create_excel_report(df, daily, monthly, yearly, category, tech_all, pareto, alerts_missing=None, alerts_over_8h=None):
    output = BytesIO()
    with pd.ExcelWriter(output, engine="xlsxwriter") as writer:
        sheets = {
            "Filtered Data": df,
            "Daily": daily,
            "Monthly": monthly,
            "Yearly": yearly,
            "Categories": category,
            "Technicians": tech_all,
            "Pareto": pareto,
        }
        if alerts_missing is not None:
            sheets["Alerts Missing"] = alerts_missing
        if alerts_over_8h is not None:
            sheets["Alerts Over 8h"] = alerts_over_8h
        for sheet_name, sheet_df in sheets.items():
            sheet_df.to_excel(writer, sheet_name=sheet_name, index=False)
        workbook = writer.book
        header_format = workbook.add_format({"bold": True, "font_color": "white", "bg_color": "#1E88E5", "border": 1})
        number_format = workbook.add_format({"num_format": "0.00"})
        for sheet_name, sheet_df in sheets.items():
            worksheet = writer.sheets[sheet_name]
            worksheet.freeze_panes(1, 0)
            worksheet.set_column(0, 30, 20)
            for col_num, value in enumerate(sheet_df.columns.values):
                worksheet.write(0, col_num, value, header_format)
            for col_num, col_name in enumerate(sheet_df.columns):
                if pd.api.types.is_numeric_dtype(sheet_df[col_name]):
                    worksheet.set_column(col_num, col_num, 18, number_format)
    output.seek(0)
    return output


def prepare_kpi_data(df_raw):
    df_raw = clean_columns(df_raw)
    required_columns = [
        "Timestamp", "Tehničar/Inženjer", "Kategorija rada", "Opis aktivnosti",
        "Datum", "Vreme početka", "Vreme završetka aktivnosti",
    ]
    missing = [col for col in required_columns if col not in df_raw.columns]
    if missing:
        return None, missing
    df = df_raw.copy()
    df["Datum"] = parse_mixed_datetime_series(df["Datum"])
    # Times are parsed value by value. Mixed formats (08:30 from the app,
    # 08:30:00 from downtime, 8:30 from Forms) previously made pandas infer one
    # format and turn the other rows into NaT, so those entries vanished.
    df["Vreme početka"] = parse_time_series(df["Vreme početka"])
    df["Vreme završetka aktivnosti"] = parse_time_series(df["Vreme završetka aktivnosti"])
    invalid_mask = df["Datum"].isna() | df["Vreme početka"].isna() | df["Vreme završetka aktivnosti"].isna()
    dropped_count = int(invalid_mask.sum())
    df = df[~invalid_mask].copy()
    if df.empty:
        empty = df.assign(Start=pd.Series(dtype="datetime64[ns]"), End=pd.Series(dtype="datetime64[ns]"))
        empty["Duration_Hours"] = pd.Series(dtype=float)
        empty["Radni_dan"] = pd.Series(dtype="datetime64[ns]")
        empty["Godina"] = pd.Series(dtype=int)
        empty["Mesec"] = pd.Series(dtype=int)
        empty.attrs["dropped_rows"] = dropped_count
        return empty, []
    base_day = df["Datum"].dt.normalize()
    df["Start"] = base_day + pd.to_timedelta(df["Vreme početka"].map(lambda t: t.hour * 3600 + t.minute * 60 + t.second), unit="s")
    df["End"] = base_day + pd.to_timedelta(df["Vreme završetka aktivnosti"].map(lambda t: t.hour * 3600 + t.minute * 60 + t.second), unit="s")
    df.loc[df["End"] < df["Start"], "End"] = df["End"] + pd.Timedelta(days=1)
    df["Duration_Hours"] = (df["End"] - df["Start"]).dt.total_seconds() / 3600
    # Downtime records carry the technician's confirmed work duration in
    # VREME ZASTOJA. Prefer that value over the raw clock difference, which can
    # include waiting time or span midnight.
    if "_Activity_Source" in df.columns and "_Effective_Duration_Minutes" in df.columns:
        effective_minutes = pd.to_numeric(df["_Effective_Duration_Minutes"], errors="coerce")
        downtime_mask = (
            df["_Activity_Source"].astype(str).str.strip().str.upper().eq(PROCESS_DOWNTIME_SOURCE)
            & effective_minutes.gt(0)
        )
        df.loc[downtime_mask, "Duration_Hours"] = effective_minutes[downtime_mask] / 60
        df = df.drop(columns=["_Activity_Source", "_Effective_Duration_Minutes"], errors="ignore")
    df = df[df["Duration_Hours"] >= 0]
    df["Radni_dan"] = df["Datum"]

    # Robustna logika za treću/noćnu smenu.
    # Cilj: aktivnosti između 00:00 i 05:59 pripadaju prethodnom proizvodnom danu.
    # Međutim, ako je operater u formi već izabrao prethodni dan (npr. Timestamp je 11.06,
    # a Datum u formi je 10.06), ne smemo još jednom da oduzmemo dan.
    #
    # Primer A: Timestamp 11.06, Datum 11.06, start 00:45 -> Radni_dan = 10.06.
    # Primer B: Timestamp 11.06, Datum 10.06, start 00:45 -> Radni_dan = 10.06.
    night_shift_mask = df["Vreme početka"].apply(
        lambda x: pd.notna(x) and time(0, 0) <= x < time(6, 0)
    )

    timestamp_dt = parse_mixed_datetime_series(df["Timestamp"]) if "Timestamp" in df.columns else pd.Series(pd.NaT, index=df.index)
    timestamp_day = timestamp_dt.dt.normalize()
    previous_timestamp_day = timestamp_day - pd.Timedelta(days=1)

    # Ako je Datum isti kao Timestamp dan, onda ga pomeramo na prethodni dan.
    # Ako je Datum već prethodni Timestamp dan, ostavljamo ga kako jeste.
    # Ako Timestamp ne može da se pročita, koristimo osnovno pravilo: Datum - 1.
    already_previous_day = night_shift_mask & timestamp_day.notna() & (df["Datum"].dt.normalize() == previous_timestamp_day)
    needs_previous_day = night_shift_mask & ~already_previous_day

    df.loc[needs_previous_day, "Radni_dan"] = df.loc[needs_previous_day, "Datum"] - pd.Timedelta(days=1)
    df["Godina"] = df["Radni_dan"].dt.year
    df["Mesec"] = df["Radni_dan"].dt.month
    df.attrs["dropped_rows"] = dropped_count
    return df, []


def find_column(columns, contains_all):
    for col in columns:
        c = str(col).lower()
        if all(term.lower() in c for term in contains_all):
            return col
    return None


def prepare_bottleneck_data(df_raw):
    df_raw = clean_columns(df_raw)
    project_col = find_column(df_raw.columns, ["project"])
    date_col = find_column(df_raw.columns, ["date"])
    timestamp_col = find_column(df_raw.columns, ["timestamp"])
    bn_col = find_column(df_raw.columns, ["bottleneck", "time"]) or find_column(df_raw.columns, ["seconds"])
    station_col = find_column(df_raw.columns, ["station"])
    machine_cols = [col for col in df_raw.columns if "machine selection" in str(col).lower()]
    missing = []
    for needed, name in [(project_col, "Project"), (date_col, "Date"), (bn_col, "Bottleneck time"), (station_col, "Station")]:
        if needed is None:
            missing.append(name)
    if not machine_cols:
        missing.append("Machine selection")
    if missing:
        return pd.DataFrame(), missing
    df = df_raw.copy()
    df["Machine"] = ""
    for col in machine_cols:
        values = df[col].astype(str).str.strip().replace(["nan", "None"], "")
        df["Machine"] = df["Machine"].mask(df["Machine"].astype(str).str.strip().eq(""), values)
    df["Machine"] = df["Machine"].replace(["", "nan", "None"], pd.NA)
    df["Project"] = df[project_col].astype(str).str.strip()
    # The Forms date column and the Timestamp share the sheet locale; together
    # they reveal whether slash dates are day/month or month/day.
    order_sample = list(df[date_col].tolist())
    if timestamp_col in df.columns:
        order_sample += list(df[timestamp_col].tolist())
    date_order = detect_slash_date_order(order_sample)
    df["Date"] = pd.to_datetime(df[date_col].map(lambda v: parse_date_value(v, date_order)), errors="coerce")
    # Legacy parse is kept only to recognise rows imported by older versions.
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        try:
            df["Legacy_Date"] = pd.to_datetime(df[date_col], errors="coerce")
        except Exception:
            df["Legacy_Date"] = pd.NaT
    df["Timestamp"] = df[timestamp_col] if timestamp_col in df.columns else ""
    # Decimal comma (12,5) was turned into NaN and the BN entry was dropped.
    df["BN_sec"] = pd.to_numeric(df[bn_col].astype(str).str.strip().str.replace(",", ".", regex=False), errors="coerce")
    df["Station"] = df[station_col].astype(str).str.strip()
    df = df[["Timestamp", "Date", "Legacy_Date", "Project", "Machine", "BN_sec", "Station"]].copy()
    df = df.dropna(subset=["Date", "Project", "Machine", "BN_sec", "Station"])
    df = df[(df["Project"].astype(str).str.strip() != "") & (df["Station"].astype(str).str.strip() != "") & (df["BN_sec"] >= 0)]
    df["Godina"] = df["Date"].dt.year
    df["Mesec"] = df["Date"].dt.month
    return df, []



# =====================================================
# LINE VERIFICATION / DUMMY MODULE HELPERS
# =====================================================

@st.cache_data(ttl=60)
def load_line_verification_raw():
    client = get_client()
    ws, used_tab = open_first_existing_worksheet(client, LINE_VERIFICATION_SHEET_ID, LINE_VERIFICATION_SHEET_NAMES)
    return pd.DataFrame(ws.get_all_records()), used_tab


def prepare_line_verification_data(df_raw):
    df_raw = clean_columns(df_raw)

    timestamp_col = find_column(df_raw.columns, ["timestamp"])
    inspector_col = find_column(df_raw.columns, ["proverio"])
    project_col = find_column(df_raw.columns, ["projekat"])
    machine_col = find_column(df_raw.columns, ["mašina"]) or find_column(df_raw.columns, ["masina"]) or find_column(df_raw.columns, ["machine"])
    dummy_col = find_column(df_raw.columns, ["dummy"]) or find_column(df_raw.columns, ["column 4"])
    result_col = find_column(df_raw.columns, ["detektovala", "komade"]) or find_column(df_raw.columns, ["ok/ng"]) or find_column(df_raw.columns, ["linija", "komade"])
    problem_col = find_column(df_raw.columns, ["detektovan", "problem"])

    missing = []
    for needed, name in [
        (timestamp_col, "Timestamp"),
        (inspector_col, "Proverio"),
        (project_col, "Projekat"),
        (machine_col, "Mašina"),
        (result_col, "Da li je linija detektovala komade"),
    ]:
        if needed is None:
            missing.append(name)

    if missing:
        return pd.DataFrame(), missing

    df = df_raw.copy()
    lv_order = detect_slash_date_order(df[timestamp_col].tolist())
    df["Timestamp"] = pd.to_datetime(df[timestamp_col].map(lambda v: parse_date_value(v, lv_order)), errors="coerce")
    df["Date"] = df["Timestamp"].dt.normalize()
    df["Proverio"] = df[inspector_col].astype(str).str.strip()
    df["Project"] = df[project_col].astype(str).str.strip()
    df["Machine"] = df[machine_col].astype(str).str.strip()
    df["Dummy_Parts"] = df[dummy_col].astype(str).str.strip() if dummy_col is not None else ""
    df["Raw_Result"] = df[result_col].astype(str).str.strip()
    df["Detected_Problem"] = df[problem_col].astype(str).str.strip() if problem_col is not None else ""

    ok_values = {"DA", "YES", "OK", "O.K.", "TRUE", "1", "Y"}
    df["Result"] = df["Raw_Result"].astype(str).str.strip().str.upper().apply(lambda x: "OK" if x in ok_values else "NOK")

    df = df[["Timestamp", "Date", "Proverio", "Project", "Machine", "Dummy_Parts", "Raw_Result", "Result", "Detected_Problem"]].copy()
    df = df.dropna(subset=["Timestamp", "Date"])
    df = df[(df["Project"].astype(str).str.strip() != "") & (df["Machine"].astype(str).str.strip() != "")]
    df["Godina"] = df["Date"].dt.year
    df["Mesec"] = df["Date"].dt.month
    return df, []


def render_line_verification_module():

    try:
        df_lv_raw, used_tab = load_line_verification_raw()
        df_lv, lv_missing = prepare_line_verification_data(df_lv_raw)
    except Exception as e:
        st.error("Ne mogu da učitam Line Verification / Dummy podatke.")
        st.write(e)
        st.stop()

    if df_lv.empty:
        st.error("Nema Line Verification / Dummy podataka za prikaz. Proveri Google Sheet, naziv taba i kolone.")
        if lv_missing:
            st.write("Nedostaje:", lv_missing)
        st.write("Pronađene kolone:")
        st.write(clean_columns(df_lv_raw).columns.tolist() if 'df_lv_raw' in locals() else [])
        st.stop()

    st.sidebar.header("Line Verification filteri")

    min_date = df_lv["Date"].min().date()
    max_date = df_lv["Date"].max().date()
    date_range = st.sidebar.date_input(
        "Raspon datuma",
        value=(min_date, max_date),
        min_value=min_date,
        max_value=max(max_date, date.today()),
        format="DD.MM.YYYY",
        key="lv_date_range",
    )

    base_for_filters = df_lv.copy()
    filtered = df_lv.copy()
    if isinstance(date_range, tuple) and len(date_range) == 2:
        start_date = pd.to_datetime(date_range[0])
        end_date = pd.to_datetime(date_range[1])
        filtered = filtered[(filtered["Date"] >= start_date) & (filtered["Date"] <= end_date)]

    project_values = sorted(filtered["Project"].dropna().astype(str).unique().tolist())
    ordered_projects = [p for p in PROJECT_ORDER if p in project_values]
    extra_projects = [p for p in project_values if p not in ordered_projects]
    project_options = ["Svi"] + ordered_projects + extra_projects
    selected_project = st.sidebar.selectbox("Projekat", project_options, key="lv_project_filter")
    if selected_project != "Svi":
        filtered = filtered[filtered["Project"].astype(str) == selected_project]
        base_for_filters = base_for_filters[base_for_filters["Project"].astype(str) == selected_project]

    machine_options = ["Sve"] + sorted(filtered["Machine"].dropna().astype(str).unique().tolist())
    selected_machine = st.sidebar.selectbox("Linija / Mašina", machine_options, key="lv_machine_filter")
    if selected_machine != "Sve":
        filtered = filtered[filtered["Machine"].astype(str) == selected_machine]
        base_for_filters = base_for_filters[base_for_filters["Machine"].astype(str) == selected_machine]

    inspector_options = ["Svi"] + sorted(filtered["Proverio"].dropna().astype(str).unique().tolist())
    selected_inspector = st.sidebar.selectbox("Proverio", inspector_options, key="lv_inspector_filter")
    if selected_inspector != "Svi":
        filtered = filtered[filtered["Proverio"].astype(str) == selected_inspector]
        base_for_filters = base_for_filters[base_for_filters["Proverio"].astype(str) == selected_inspector]

    result_options = ["All", "OK", "NOK"]
    selected_result = st.sidebar.selectbox("Rezultat", result_options, key="lv_result_filter")
    if selected_result != "All":
        filtered = filtered[filtered["Result"] == selected_result]

    dashboard_tab, input_overview_tab, alerts_tab = st.tabs(["Dashboard", "Pregled unosa", "Alerts"])

    with dashboard_tab:
        if filtered.empty:
            st.warning("Nema podataka za izabrane filtere.")
            st.stop()

        total_checks = len(filtered)
        ok_checks = int((filtered["Result"] == "OK").sum())
        nok_checks = int((filtered["Result"] == "NOK").sum())
        success_rate = (ok_checks / total_checks * 100) if total_checks else 0

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Broj urađenih provera", total_checks)
        k2.metric("Broj OK provera", ok_checks)
        k3.metric("Broj NOK provera", nok_checks)
        k4.metric("% uspešnosti", f"{success_rate:.2f}%")

        st.divider()

        view_project_tab, view_machine_tab, view_trend_tab, view_entries_tab = st.tabs([
            "Pregled po projektu",
            "Pregled po liniji / mašini",
            "NOK trend",
            "Pregled unosa",
        ])

        with view_project_tab:
            st.markdown("### Pregled po projektu")
            project_overview = filtered.groupby("Project").agg(
                Ukupno_provera=("Result", "size"),
                OK_provera=("Result", lambda x: int((x == "OK").sum())),
                NOK_provera=("Result", lambda x: int((x == "NOK").sum())),
            ).reset_index()
            project_overview["% uspešnosti"] = project_overview.apply(
                lambda r: (r["OK_provera"] / r["Ukupno_provera"] * 100) if r["Ukupno_provera"] else 0,
                axis=1,
            ).round(2)
            project_display = project_overview.rename(columns={
                "Project": "Projekat",
                "Ukupno_provera": "Broj provera",
                "OK_provera": "OK",
                "NOK_provera": "NOK",
            })
            st.dataframe(project_display, use_container_width=True)

            project_summary = filtered.groupby(["Project", "Result"]).size().reset_index(name="Checks")
            fig_project = px.bar(
                project_summary,
                x="Project",
                y="Checks",
                color="Result",
                barmode="group",
                title="Broj provera po projektu",
                text="Checks",
            )
            fig_project.update_traces(textposition="outside")
            st.plotly_chart(style_chart(fig_project), use_container_width=True, key="lv_project_checks")

        with view_machine_tab:
            st.markdown("### Pregled po liniji / mašini")
            machine_overview = filtered.groupby(["Project", "Machine"]).agg(
                Ukupno_provera=("Result", "size"),
                OK_provera=("Result", lambda x: int((x == "OK").sum())),
                NOK_provera=("Result", lambda x: int((x == "NOK").sum())),
            ).reset_index()
            machine_overview["% uspešnosti"] = machine_overview.apply(
                lambda r: (r["OK_provera"] / r["Ukupno_provera"] * 100) if r["Ukupno_provera"] else 0,
                axis=1,
            ).round(2)
            machine_display = machine_overview.rename(columns={
                "Project": "Projekat",
                "Machine": "Mašina",
                "Ukupno_provera": "Broj provera",
                "OK_provera": "OK",
                "NOK_provera": "NOK",
            })
            st.dataframe(machine_display, use_container_width=True)

            machine_summary = filtered.groupby(["Project", "Machine", "Result"]).size().reset_index(name="Checks")
            fig_machine = px.bar(
                machine_summary,
                x="Machine",
                y="Checks",
                color="Result",
                facet_col="Project" if machine_summary["Project"].nunique() > 1 else None,
                barmode="group",
                title="Broj provera po liniji / mašini",
                text="Checks",
            )
            fig_machine.update_traces(textposition="outside")
            st.plotly_chart(style_chart(fig_machine), use_container_width=True, key="lv_machine_checks")

        with view_trend_tab:
            st.markdown("### NOK trend po danima")
            nok_trend = filtered[filtered["Result"] == "NOK"].groupby("Date").size().reset_index(name="NOK_Checks")
            all_days = pd.DataFrame({"Date": pd.date_range(filtered["Date"].min(), filtered["Date"].max(), freq="D")})
            nok_trend = all_days.merge(nok_trend, on="Date", how="left").fillna({"NOK_Checks": 0})
            st.plotly_chart(
                create_line_chart(nok_trend, "Date", "NOK_Checks", "NOK trend po danima", "NOK provere", 0),
                use_container_width=True,
                key="lv_nok_daily_trend",
            )

        with view_entries_tab:
            st.markdown("### Pregled unosa")
            display = filtered.sort_values("Timestamp", ascending=False).copy()
            display["Timestamp"] = display["Timestamp"].dt.strftime("%d.%m.%Y %H:%M")
            display["Date"] = display["Date"].dt.strftime("%d.%m.%Y")
            display = display.rename(columns={
                "Timestamp": "Vreme unosa",
                "Date": "Datum",
                "Project": "Projekat",
                "Machine": "Mašina",
                "Dummy_Parts": "Dummy komadi",
                "Raw_Result": "Odgovor",
                "Result": "Rezultat",
                "Detected_Problem": "Detektovan problem",
            })
            display_cols = ["Vreme unosa", "Datum", "Proverio", "Projekat", "Mašina", "Dummy komadi", "Odgovor", "Rezultat", "Detektovan problem"]
            st.dataframe(display[[c for c in display_cols if c in display.columns]].head(200), use_container_width=True)

    with input_overview_tab:
        st.subheader("Pregled unosa")
        st.caption("Pregled Line Verification / Dummy unosa po projektu, mašini i detaljan spisak unosa za izabrane filtere.")

        if filtered.empty:
            st.warning("Nema podataka za izabrane filtere.")
        else:
            overview_total = len(filtered)
            overview_ok = int((filtered["Result"] == "OK").sum())
            overview_nok = int((filtered["Result"] == "NOK").sum())
            overview_rate = (overview_ok / overview_total * 100) if overview_total else 0

            oc1, oc2, oc3, oc4 = st.columns(4)
            oc1.metric("Ukupno unosa", overview_total)
            oc2.metric("OK unosa", overview_ok)
            oc3.metric("NOK unosa", overview_nok)
            oc4.metric("% uspešnosti", f"{overview_rate:.2f}%")

            st.divider()

            overview_project_tab, overview_machine_tab, overview_details_tab = st.tabs(["Pregled po projektu", "Pregled po mašini", "Detaljni unosi"])

            with overview_project_tab:
                st.markdown("### Pregled unosa po projektu")
                project_overview = filtered.groupby("Project").agg(
                    Ukupno=("Result", "size"),
                    OK=("Result", lambda x: int((x == "OK").sum())),
                    NOK=("Result", lambda x: int((x == "NOK").sum())),
                ).reset_index()
                project_overview["% uspešnosti"] = project_overview.apply(
                    lambda r: (r["OK"] / r["Ukupno"] * 100) if r["Ukupno"] else 0, axis=1
                ).round(2)
                project_display = project_overview.rename(columns={"Project": "Projekat"})
                st.dataframe(project_display, use_container_width=True)

                project_chart_df = filtered.groupby(["Project", "Result"]).size().reset_index(name="Unosa")
                fig_project_overview = px.bar(
                    project_chart_df,
                    x="Project",
                    y="Unosa",
                    color="Result",
                    barmode="group",
                    title="Pregled unosa po projektu",
                    text="Unosa",
                )
                fig_project_overview.update_traces(textposition="outside")
                st.plotly_chart(style_chart(fig_project_overview), use_container_width=True, key="lv_input_project_overview_chart")

            with overview_machine_tab:
                st.markdown("### Pregled unosa po mašini")
                machine_overview = filtered.groupby(["Project", "Machine"]).agg(
                    Ukupno=("Result", "size"),
                    OK=("Result", lambda x: int((x == "OK").sum())),
                    NOK=("Result", lambda x: int((x == "NOK").sum())),
                ).reset_index()
                machine_overview["% uspešnosti"] = machine_overview.apply(
                    lambda r: (r["OK"] / r["Ukupno"] * 100) if r["Ukupno"] else 0, axis=1
                ).round(2)
                machine_display = machine_overview.rename(columns={"Project": "Projekat", "Machine": "Mašina"})
                st.dataframe(machine_display, use_container_width=True)

                machine_chart_df = filtered.groupby(["Project", "Machine", "Result"]).size().reset_index(name="Unosa")
                fig_machine_overview = px.bar(
                    machine_chart_df,
                    x="Machine",
                    y="Unosa",
                    color="Result",
                    facet_col="Project" if machine_chart_df["Project"].nunique() > 1 else None,
                    barmode="group",
                    title="Pregled unosa po mašini",
                    text="Unosa",
                )
                fig_machine_overview.update_traces(textposition="outside")
                st.plotly_chart(style_chart(fig_machine_overview), use_container_width=True, key="lv_input_machine_overview_chart")

            with overview_details_tab:
                st.markdown("### Detaljni unosi")
                detail_display = filtered.sort_values("Timestamp", ascending=False).copy()
                detail_display["Timestamp"] = detail_display["Timestamp"].dt.strftime("%d.%m.%Y %H:%M")
                detail_display["Date"] = detail_display["Date"].dt.strftime("%d.%m.%Y")
                detail_display = detail_display.rename(columns={
                    "Timestamp": "Vreme unosa",
                    "Date": "Datum",
                    "Project": "Projekat",
                    "Machine": "Mašina",
                    "Dummy_Parts": "Dummy komadi",
                    "Raw_Result": "Odgovor",
                    "Result": "Rezultat",
                    "Detected_Problem": "Detektovan problem",
                })
                detail_cols = ["Vreme unosa", "Datum", "Proverio", "Projekat", "Mašina", "Dummy komadi", "Odgovor", "Rezultat", "Detektovan problem"]
                st.dataframe(detail_display[[c for c in detail_cols if c in detail_display.columns]], use_container_width=True)

    with alerts_tab:
        st.subheader("Alerts")
        st.caption("Automatski alarm za Line Verification / Dummy. Provera se radi za ponedeljak, a alarm se aktivira u utorak u 06:30 i traje do sledećeg ponedeljka.")

        try:
            now_local = datetime.now(ZoneInfo("Europe/Belgrade"))
        except Exception:
            now_local = datetime.now()

        today_local = now_local.date()
        current_monday = today_local - timedelta(days=today_local.weekday())
        alert_start_dt = datetime.combine(current_monday + timedelta(days=1), time(6, 30))
        alert_end_dt = datetime.combine(current_monday + timedelta(days=7), time(0, 0))
        now_naive = now_local.replace(tzinfo=None) if getattr(now_local, "tzinfo", None) else now_local

        alert_is_active = alert_start_dt <= now_naive < alert_end_dt
        selected_alarm_date = current_monday
        alarm_day = pd.to_datetime(selected_alarm_date).normalize()
        alarm_df = base_for_filters[base_for_filters["Date"] == alarm_day].copy()

        s1, s2, s3 = st.columns(3)
        s1.metric("Ponedeljak koji se proverava", selected_alarm_date.strftime("%d.%m.%Y"))
        s2.metric("Alarm start", alert_start_dt.strftime("%d.%m.%Y %H:%M"))
        s3.metric("Alarm važi do", alert_end_dt.strftime("%d.%m.%Y %H:%M"))

        if not alert_is_active:
            if now_naive < alert_start_dt:
                st.info(f"ℹ️ Alarm još nije aktivan. Sledeća automatska provera je u utorak {alert_start_dt.strftime('%d.%m.%Y %H:%M')}.")
            else:
                st.info("ℹ️ Trenutni alarm ciklus je završen. Novi alarm ciklus počinje sledećeg utorka u 06:30.")

        expected_base = base_for_filters.copy()
        if selected_project != "Svi":
            expected_base = expected_base[expected_base["Project"].astype(str) == selected_project]
        if selected_machine != "Sve":
            expected_base = expected_base[expected_base["Machine"].astype(str) == selected_machine]
        if selected_inspector != "Svi":
            expected_base = expected_base[expected_base["Proverio"].astype(str) == selected_inspector]

        expected_projects = sorted(expected_base["Project"].dropna().astype(str).unique().tolist())
        expected_project_machine = expected_base[["Project", "Machine"]].drop_duplicates().copy()

        if expected_project_machine.empty:
            st.warning("Nema istorijskih Project/Machine kombinacija za izabrane filtere. Ne mogu da izračunam očekivane alarme.")
            st.stop()

        project_day_counts = alarm_df.groupby("Project").size().reset_index(name="Unosa") if not alarm_df.empty else pd.DataFrame(columns=["Project", "Unosa"])
        project_status = pd.DataFrame({"Project": expected_projects}).merge(project_day_counts, on="Project", how="left").fillna({"Unosa": 0})
        project_status["Status"] = project_status["Unosa"].apply(lambda x: "OK" if x > 0 else ("ALARM" if alert_is_active else "WAITING"))
        project_status["Alert"] = project_status.apply(
            lambda r: "Ima unos" if r["Unosa"] > 0 else ("Nema unos" if alert_is_active else "Čeka utorak 06:30"),
            axis=1,
        )

        machine_day_counts = alarm_df.groupby(["Project", "Machine"]).size().reset_index(name="Unosa") if not alarm_df.empty else pd.DataFrame(columns=["Project", "Machine", "Unosa"])
        machine_status = expected_project_machine.merge(machine_day_counts, on=["Project", "Machine"], how="left").fillna({"Unosa": 0})
        machine_status["Status"] = machine_status["Unosa"].apply(lambda x: "OK" if x > 0 else ("ALARM" if alert_is_active else "WAITING"))
        machine_status["Alert"] = machine_status.apply(
            lambda r: "Ima unos" if r["Unosa"] > 0 else ("Nema unos" if alert_is_active else "Čeka utorak 06:30"),
            axis=1,
        )

        total_expected_projects = len(project_status)
        project_alarm_count = int((project_status["Status"] == "ALARM").sum())
        total_expected_machines = len(machine_status)
        machine_alarm_count = int((machine_status["Status"] == "ALARM").sum())

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Očekivani projekti", total_expected_projects)
        c2.metric("Projekti bez unosa", project_alarm_count)
        c3.metric("Očekivane mašine", total_expected_machines)
        c4.metric("Mašine bez unosa", machine_alarm_count)

        if alert_is_active and (project_alarm_count > 0 or machine_alarm_count > 0):
            missing_projects = project_status.loc[project_status["Status"] == "ALARM", "Project"].tolist()
            missing_machines = machine_status.loc[machine_status["Status"] == "ALARM", ["Project", "Machine"]].copy()
            msg_lines = [f"🚨 Line Verification / Dummy alarm za ponedeljak {selected_alarm_date.strftime('%d.%m.%Y')}"]
            msg_lines.append(f"Alarm je aktivan od {alert_start_dt.strftime('%d.%m.%Y %H:%M')} do {alert_end_dt.strftime('%d.%m.%Y %H:%M')}.")
            if missing_projects:
                msg_lines.append("Projekti bez unosa: " + ", ".join(missing_projects))
            if not missing_machines.empty:
                machine_text = "; ".join([f"{r.Project} / {r.Machine}" for r in missing_machines.itertuples(index=False)])
                msg_lines.append("Mašine bez unosa: " + machine_text)
            st.error("\n".join(msg_lines))
        elif alert_is_active:
            st.success(f"✅ Svi očekivani projekti i mašine imaju Line Verification / Dummy unos za ponedeljak {selected_alarm_date.strftime('%d.%m.%Y')}.")
        else:
            st.info("Status je pripremljen, ali se ALARM status neće aktivirati pre utorka u 06:30.")

        project_alert_tab, machine_alert_tab, details_alert_tab = st.tabs(["Pregled po projektu", "Pregled po mašini", "Unosi za ponedeljak"])

        with project_alert_tab:
            st.markdown("### Pregled po projektu")
            project_display = project_status.copy()
            project_display = project_display.rename(columns={"Project": "Projekat"})
            project_display["Datum"] = selected_alarm_date.strftime('%d.%m.%Y')
            project_display = project_display[["Datum", "Projekat", "Unosa", "Status", "Alert"]]
            st.dataframe(project_display, use_container_width=True)

            fig_project_alert = px.bar(
                project_status,
                x="Project",
                y="Unosa",
                color="Status",
                title="Alarm pregled po projektu",
                text="Unosa",
            )
            fig_project_alert.update_traces(textposition="outside")
            st.plotly_chart(style_chart(fig_project_alert), use_container_width=True, key="lv_alarm_project_chart")

        with machine_alert_tab:
            st.markdown("### Pregled po mašini")
            machine_display = machine_status.copy()
            machine_display = machine_display.rename(columns={"Project": "Projekat", "Machine": "Mašina"})
            machine_display["Datum"] = selected_alarm_date.strftime('%d.%m.%Y')
            machine_display = machine_display[["Datum", "Projekat", "Mašina", "Unosa", "Status", "Alert"]]
            st.dataframe(machine_display, use_container_width=True)

            fig_machine_alert = px.bar(
                machine_status,
                x="Machine",
                y="Unosa",
                color="Status",
                facet_col="Project" if machine_status["Project"].nunique() > 1 else None,
                title="Alarm pregled po mašini",
                text="Unosa",
            )
            fig_machine_alert.update_traces(textposition="outside")
            st.plotly_chart(style_chart(fig_machine_alert), use_container_width=True, key="lv_alarm_machine_chart")

        with details_alert_tab:
            st.markdown("### Unosi za proveravani ponedeljak")
            if alarm_df.empty:
                st.warning("Nema nijedan unos za proveravani ponedeljak.")
            else:
                c1, c2, c3 = st.columns(3)
                c1.metric("Unosa za ponedeljak", len(alarm_df))
                c2.metric("OK", int((alarm_df["Result"] == "OK").sum()))
                c3.metric("NOK", int((alarm_df["Result"] == "NOK").sum()))

                display_alarm = alarm_df.sort_values("Timestamp", ascending=False).copy()
                display_alarm["Timestamp"] = display_alarm["Timestamp"].dt.strftime("%d.%m.%Y %H:%M")
                display_alarm["Date"] = display_alarm["Date"].dt.strftime("%d.%m.%Y")
                display_cols = ["Timestamp", "Proverio", "Project", "Machine", "Dummy_Parts", "Raw_Result", "Result", "Detected_Problem"]
                st.dataframe(display_alarm[[c for c in display_cols if c in display_alarm.columns]], use_container_width=True)

        st.info("Napomena: alarm koristi istorijske Project/Machine kombinacije kao očekivane provere. Ako dodaš novu mašinu, prvi unos će je automatski ubaciti u alarm pregled.")



# =====================================================
# OEE MODULE HELPERS
# =====================================================

def safe_div(numerator, denominator):
    try:
        denominator = float(denominator)
        numerator = float(numerator)
        if not math.isfinite(numerator) or not math.isfinite(denominator) or denominator == 0:
            return 0
        return numerator / denominator
    except Exception:
        return 0


def cap_percent(value, lower=0, upper=100):
    try:
        value = float(value)
        if not math.isfinite(value):
            value = float(lower)
    except Exception:
        value = float(lower)
    return max(lower, min(upper, value))



def parse_oee_date_series(series):
    """Robust OEE date parser.

    Google Sheets can return dates as:
    - Serbian/European text: 15.06.2026 or 15/06/2026
    - ISO text: 2026-06-15
    - Google/Excel serial number

    The OEE dashboard must always use the real date from the Datum column and
    never the order in which rows were entered in the sheet.
    """
    s = series.copy()

    # Parse ISO and European text independently so ambiguous ISO values are not
    # reinterpreted as day-first dates.
    parsed = parse_mixed_datetime_series(s)

    # Second pass: handle Google/Excel serial dates if any values are numeric.
    numeric = pd.to_numeric(s, errors="coerce")
    serial_mask = numeric.between(1, 199999, inclusive="both")
    if serial_mask.any():
        # Google Sheets / Excel serial date origin.
        parsed.loc[serial_mask] = pd.to_datetime(
            numeric.loc[serial_mask],
            unit="D",
            origin="1899-12-30",
            errors="coerce",
        )

    return parsed.dt.normalize()


def normalise_oee_master(df_raw, include_inactive=False):
    df = clean_columns(df_raw)
    rename_map = {}
    for col in df.columns:
        key = str(col).strip().lower()
        if key == "project": rename_map[col] = "Project"
        elif key == "process": rename_map[col] = "Process"
        elif key == "machine": rename_map[col] = "Machine"
        elif key in ["ct", "ct_s", "ct sec", "ct_sec"]: rename_map[col] = "CT"
        elif key == "target": rename_map[col] = "Target"
        elif key == "active": rename_map[col] = "Active"
        elif key in ["1 shift", "shift_min", "shift min", "shift"]: rename_map[col] = "1 shift"
    df = df.rename(columns=rename_map)
    required = ["Project", "Process", "Machine", "CT", "Target", "Active", "1 shift"]
    missing = [c for c in required if c not in df.columns]
    if missing:
        return pd.DataFrame(), missing
    df = df[required].copy()
    for c in ["Project", "Process", "Machine", "Active"]:
        df[c] = df[c].fillna("").astype(str).str.strip()
    for c in ["CT", "Target", "1 shift"]:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    if include_inactive:
        return df[(df["Project"] != "") & (df["Process"] != "") & (df["Machine"] != "")].copy(), []
    df = df[df["Active"].astype(str).str.strip().str.upper().isin(["DA", "YES", "TRUE", "1"])]
    df = df[(df["Project"] != "") & (df["Process"] != "") & (df["Machine"] != "")]
    return df.reset_index(drop=True), []


def _worksheet_range_to_dataframe(ws, a1_range):
    """Read only the columns used by a table instead of the worksheet's full used range.

    Google Sheets often keeps formatting or old values far to the right of the real table.
    ``get_all_records()`` then transfers those unused cells on every cache refresh.  A bounded
    range is substantially faster and all OEE normalisers already handle numeric/string values.
    """
    try:
        values = ws.get(a1_range, value_render_option="UNFORMATTED_VALUE")
    except TypeError:
        # Compatibility with older gspread releases.
        values = ws.get(a1_range)
    if not values:
        return pd.DataFrame()

    headers = [str(x).replace("\ufeff", "").replace("​", "").strip() for x in values[0]]
    while headers and not headers[-1]:
        headers.pop()
    if not headers:
        return pd.DataFrame()

    rows = []
    for row in values[1:]:
        padded = list(row) + [""] * max(0, len(headers) - len(row))
        rows.append(padded[:len(headers)])
    return pd.DataFrame(rows, columns=headers)


@st.cache_data(ttl=25, show_spinner=False)
def load_oee_master():
    # Scope selectors must allow reviewing earlier projects after a transfer.
    return _ops_state().master(), []


@st.cache_data(ttl=25, show_spinner=False)
def load_oee_input():
    return _ops_records(), []


def _oee_input_columns(df_raw):
    """Canonical column names before any numeric fallback or date filtering."""
    df = clean_columns(df_raw)
    rename_map = {}
    for col in df.columns:
        key = str(col).strip().lower()
        if key == "datum": rename_map[col] = "Datum"
        elif key == "cw": rename_map[col] = "CW"
        elif key == "dan": rename_map[col] = "Dan"
        elif key in ["project", "projekat"]: rename_map[col] = "Project"
        elif key in ["process", "proces"]: rename_map[col] = "Process"
        elif key in ["machine", "mašina", "masina"]: rename_map[col] = "Machine"
        elif key in ["shift", "smena"]: rename_map[col] = "Shift"
        elif key in ["ct_s", "ct", "ct s"]: rename_map[col] = "CT_s"
        elif key == "open time": rename_map[col] = "Open time"
        elif key == "number of shifts": rename_map[col] = "Number of shifts"
        elif key == "ok pcs": rename_map[col] = "OK pcs."
        elif key == "ok pcs.": rename_map[col] = "OK pcs."
        elif key == "nok pcs": rename_map[col] = "NOK pcs."
        elif key == "nok pcs.": rename_map[col] = "NOK pcs."
        elif key == "total pcs": rename_map[col] = "Total Pcs"
        elif key == "down time": rename_map[col] = "Down time"
        elif key == "organisational loss": rename_map[col] = "Organisational loss"
        elif key == "target pcs": rename_map[col] = "Target pcs."
        elif key == "target pcs.": rename_map[col] = "Target pcs."
        elif key in ["submitted_by", "submitted by", "created_by", "created by", "unos napravio", "uneseno od"]: rename_map[col] = "Submitted_By"
        elif key in ["included_shifts", "included shifts", "ukljucene smene", "uključene smene"]: rename_map[col] = "Included_Shifts"
        elif key == "rw": rename_map[col] = "RW"
        elif key == "scrap": rename_map[col] = "Scrap"
    df = df.rename(columns=rename_map)
    required = ["Datum", "CW", "Dan", "Project", "Process", "Machine", "CT_s", "Open time", "Number of shifts", "OK pcs.", "NOK pcs.", "Total Pcs", "Down time", "Organisational loss", "Target pcs."]
    missing = [c for c in required if c not in df.columns]
    if missing:
        return pd.DataFrame(), missing
    optional_cols = ["Submitted_By", "Shift", "Included_Shifts","RW","Scrap"]
    for col in optional_cols:
        if col not in df.columns:
            df[col] = ""
    return df[required + optional_cols].copy(), []


def prepare_oee_input_data(df_raw):
    if df_raw is None or df_raw.empty:
        return pd.DataFrame(), []
    df, missing = _oee_input_columns(df_raw)
    if missing:
        return df, missing
    # IMPORTANT:
    # OEE must be calculated by the real production date from column "Datum",
    # not by the order in which rows are entered in Google Sheets.
    df["Datum"] = parse_oee_date_series(df["Datum"])

    for c in ["CW", "CT_s", "Open time", "Number of shifts", "OK pcs.", "NOK pcs.", "Total Pcs", "Down time", "Organisational loss", "Target pcs."]:
        df[c] = pd.to_numeric(df[c], errors="coerce").fillna(0)
    df = _rw_frame(df)
    for c in ["Project", "Process", "Machine", "Submitted_By", "Shift", "Included_Shifts"]:
        if c in df.columns:
            df[c] = df[c].astype(str).str.strip()

    # Rows created before v9.3 have no Shift value. Treat them as a combined
    # daily entry so old production data remains valid and is never duplicated.
    df.loc[df["Shift"].eq(""), "Shift"] = "All shifts"

    df = df.dropna(subset=["Datum"])
    if df.empty:
        return df, []

    # Recalculate calendar fields from Datum so wrong/old input values in CW/Dan
    # cannot remove Monday/other days from charts.
    # This is the key rule: row input order in Google Sheets is irrelevant.
    # If Monday is entered after Tuesday/Wednesday, it still belongs to the same ISO week
    # and is included in Weekly/Monthly/Yearly aggregation.
    iso = df["Datum"].dt.isocalendar()
    df["Godina"] = iso.year.astype(int)
    # Keep ISO year for Year + CW matching, and calendar year for monthly/yearly views.
    # These differ around New Year (for example 01 January can belong to the previous ISO year).
    df["Calendar_Year"] = df["Datum"].dt.year.astype(int)
    df["Week"] = iso.week.astype(int)
    df["Mesec"] = df["Datum"].dt.month.astype(int)
    df["CW"] = df["Week"].astype(int)
    df["Dan"] = df["Datum"].dt.day_name()
    df["Week_Start"] = df["Datum"] - pd.to_timedelta(df["Datum"].dt.weekday, unit="D")
    df["Week_End"] = df["Week_Start"] + pd.Timedelta(days=6)

    # Stable chronological ordering for all OEE pages and charts.
    # We also keep original rows; no drop_duplicates here, because several machines/processes
    # can validly exist on the same production date.
    df = df.sort_values(["Godina", "Week", "Datum", "Project", "Process", "Machine", "Shift"]).reset_index(drop=True)

    return calculate_oee_metrics(df), []


def _oee_quality_field(metric):
    return "Quality_Pcs_%" if str(metric).endswith("_Target_%") else "Quality_%"


def _oee_pct(numerator, denominator, cap=None):
    den = pd.to_numeric(denominator, errors="coerce").fillna(0)
    num = pd.to_numeric(numerator, errors="coerce").fillna(0)
    with np.errstate(divide="ignore", invalid="ignore"):
        pct = num.div(den.where(den > 0)).mul(100.0).fillna(0.0)
    return pct.clip(lower=0, upper=cap)


def _oee_time_model(df, aggregated):
    """Sum time before dividing. Calculate the CT contribution before grouping.
    No clipping of valid CT performance or OEE: excesses are visible for review.
    Target performance and its quantity-based quality keep their original definition.
    """
    def field(line, total):
        return df[total if aggregated else line]

    opened = field("Open time", "Open_Time")
    down = field("Down time", "Down_Time")
    org = field("Organisational loss", "Organisational_Loss")
    ok = field("OK pcs.", "OK_pcs")
    total = field("Total Pcs", "Total_Pcs")
    target = field("Target pcs.", "Target_pcs")
    if not aggregated:
        df["Ideal_Time_min"] = total * df["CT_s"] / 60.0
        df["Good_Time_min"] = ok * df["CT_s"] / 60.0
    available = (opened - org).clip(lower=0)
    df["Machine_Available_Time"] = available
    df["Plant_Run_Time"] = (opened - down).clip(lower=0)
    df["Machine_Run_Time"] = (available - down).clip(lower=0)
    df["Machine_Availability_Numerator"] = df["Machine_Run_Time"]
    df["Quality_Pcs_%"] = _oee_pct(ok, total, 100)
    df["Quality_%"] = _oee_pct(df["Good_Time_min"], df["Ideal_Time_min"], 100)
    df["Performance_Target_%"] = _oee_pct(ok, target, 100)
    for level, base in (("Plant", opened), ("Machine", available)):
        running = df[level + "_Run_Time"]
        a = _oee_pct(running, base, 100)
        df[level + "_Availability_%"] = a
        df[level + "_Performance_CT_%"] = _oee_pct(df["Ideal_Time_min"], running)
        df[level + "_Performance_CT_Raw_%"] = df[level + "_Performance_CT_%"]
        df[level + "_OEE_CT_%"] = _oee_pct(df["Good_Time_min"], base)
        df[level + "_OEE_Target_%"] = a * df["Performance_Target_%"] * df["Quality_Pcs_%"] / 10000
    return df


def calculate_oee_metrics(df):
    return _oee_time_model(df.copy(), False)


def aggregate_oee(df, group_cols):
    if df is None or df.empty:
        return pd.DataFrame()
    work = df
    if "Good_Time_min" not in work or "Ideal_Time_min" not in work:
        work = calculate_oee_metrics(work)
    if "Legacy_NOK" not in work:
        work = _rw_frame(work.copy())
    agg = work.groupby(group_cols, dropna=False, sort=True).agg(
        Open_Time=("Open time", "sum"),
        Down_Time=("Down time", "sum"),
        Organisational_Loss=("Organisational loss", "sum"),
        OK_pcs=("OK pcs.", "sum"),
        NOK_pcs=("NOK pcs.", "sum"),
        RW=("RW","sum"),
        Scrap=("Scrap","sum"),
        Legacy_NOK=("Legacy_NOK","sum"),
        Total_Pcs=("Total Pcs", "sum"),
        Target_pcs=("Target pcs.", "sum"),
        Ideal_Time_min=("Ideal_Time_min", "sum"),
        Good_Time_min=("Good_Time_min", "sum"),
        Records=("Machine", "count"),
    ).reset_index()
    agg["Physical_pcs"] = (agg["OK_pcs"]+agg["Scrap"]).where(agg["Legacy_NOK"].eq(0))
    return _oee_time_model(agg, True)


def aggregate_oee_as_weighted_daily(df):
    """CT follows the productive-time ratio across the entire selection.
    Preserve v11's per-machine/day target cap only for the Target summary.
    """
    if df is None or df.empty:
        return pd.DataFrame()
    totals = aggregate_oee(df.assign(OEE_Total="Total"), ["OEE_Total"])
    daily = aggregate_oee(df, ["Datum"] + [k for k in _OP_NAMES if k in df.columns])
    weights = daily["Target_pcs"].clip(lower=0)
    if weights.sum() > 0:
        perf = float((weights * daily["Performance_Target_%"]).sum() / weights.sum())
        totals["Performance_Target_%"] = perf
        for level in ("Machine", "Plant"):
            totals[level+"_OEE_Target_%"] = totals[level+"_Availability_%"] * perf * totals["Quality_Pcs_%"] / 10000
    return totals

OEE_INPUT_COLUMNS = [
    "Datum", "CW", "Dan", "Project", "Process", "Machine", "CT_s",
    "Open time", "Number of shifts", "OK pcs.", "NOK pcs.", "Total Pcs",
    "Down time", "Organisational loss", "Target pcs.", "Submitted_By", "Shift", "Included_Shifts", "RW", "Scrap"
]

OEE_SHIFT_OPTIONS = [
    "1st shift (06:00-14:00)",
    "2nd shift (14:00-22:00)",
    "3rd shift (22:00-06:00)",
]


def ensure_oee_input_columns(ws):
    """Only extend the right edge. Preserve the original headers and every historical row."""
    headers = [_clean_header_cell(h) for h in ws.row_values(1)[:20]]
    while headers and not headers[-1]:
        headers.pop()
    _rw_header(headers)
    first = len(headers)
    if first==20:
        return headers
    if 0<first<15:
        raise _OpsError("Zaglavlje OEE_input nije kompletno. Proveri kolone A–O.")
    width = int(getattr(ws,"col_count",20))
    if width>first:
        # Do not claim a blank-titled column containing formulas or data.
        used = ws.get(f"{chr(65+first)}2:{chr(64+min(20,width))}",value_render_option="FORMULA")
        if any(str(v).strip() for row in used for v in row if v is not None):
            raise _OpsError("Ispod praznog zaglavlja u OEE_input već postoje podaci. Proveri kolone pre upisa.")
    requests = []
    if width<20:
        requests.append({"appendDimension":{"sheetId":int(ws.id),"dimension":"COLUMNS","length":20-width}})
    add = _ole_update(ws.id,0,[OEE_INPUT_COLUMNS[first:]])
    add["updateCells"]["start"]["columnIndex"] = first
    requests.append(add)
    try:
        get_spreadsheet(OEE_SHEET_ID).batch_update({"requests":requests})
    finally:
        clear_google_sheets_read_cache()
    return headers+OEE_INPUT_COLUMNS[first:]


def get_oee_input_ws():
    client = get_client()
    ws, used_tab = open_first_existing_worksheet(client, OEE_SHEET_ID, OEE_INPUT_SHEET_NAMES)
    ensure_oee_input_columns(ws)
    return ws


def get_current_oee_submitter():
    user = st.session_state.get("user", {}) if "st" in globals() else {}
    return str(user.get("full_name") or user.get("username") or "Unknown").strip()


def _oee_included_shifts_text(shift, included_shifts=None):
    """Return a compact, analysis-friendly description of the selected shifts."""
    shift_value = str(shift or "All shifts").strip()
    if shift_value != "All shifts":
        if shift_value.startswith("1st"):
            return "1st"
        if shift_value.startswith("2nd"):
            return "2nd"
        if shift_value.startswith("3rd"):
            return "3rd"
        return shift_value

    if included_shifts is None:
        return ""
    if isinstance(included_shifts, str):
        values = [x.strip() for x in re.split(r"[,|;]+", included_shifts) if x.strip()]
    else:
        values = [str(x).strip() for x in included_shifts if str(x).strip()]
    order = {"1st": 1, "2nd": 2, "3rd": 3}
    values = sorted(dict.fromkeys(values), key=lambda x: order.get(x, 99))
    return " | ".join(values)


def build_oee_row(selected_date, project, process, machine, ct, target, shift_min, number_of_shifts, ok_pcs, scrap_pcs, down_time, org_loss, submitted_by="", shift="All shifts", included_shifts=None, *, rw=0):
    dt = pd.to_datetime(selected_date)
    open_time = float(number_of_shifts) * float(shift_min)
    target_total = float(target) * float(number_of_shifts)
    ok_pcs,scrap_pcs,rw = map(_rw_int,(ok_pcs,scrap_pcs,rw))
    nok_pcs = rw+scrap_pcs
    total_pcs = int(ok_pcs) + int(nok_pcs)
    return [
        dt.strftime("%d.%m.%Y"),
        int(dt.isocalendar().week),
        dt.strftime("%A"),
        project,
        process,
        machine,
        float(ct),
        float(open_time),
        float(number_of_shifts),
        int(ok_pcs),
        int(nok_pcs),
        int(total_pcs),
        float(down_time),
        float(org_loss),
        float(target_total),
        str(submitted_by or get_current_oee_submitter()),
        str(shift or "All shifts"),
        _oee_included_shifts_text(shift, included_shifts),
        rw, scrap_pcs,
    ]


def find_oee_existing_record(ws, selected_date, project, process, machine, shift):
    """Return an exact-shift row and incompatible combined/individual rows.

    This is important because the same machine can be used for separate processes,
    for example Inspection Rotor and Inspection Stator, with different CT values.

    Uses batch_get on only the needed columns instead of reading the whole sheet.
    OEE_INPUT fixed layout:
    A = Datum, D = Project, E = Process, F = Machine, Q = Shift
    """
    target_date = pd.to_datetime(selected_date).strftime("%d.%m.%Y")
    target_project = str(project).strip()
    target_process = str(process).strip()
    target_machine = str(machine).strip()
    target_shift = str(shift or "All shifts").strip()

    try:
        with fresh_reads():
            ranges = ["A:A", "D:D", "E:E", "F:F", "Q:Q"]
            try:
                columns = ws.batch_get(ranges, value_render_option="UNFORMATTED_VALUE")
            except TypeError:
                columns = ws.batch_get(ranges)
    except Exception:
        # Fallback if batch_get is not available in the installed gspread version.
        with fresh_reads():
            values = ws.get_all_values()
        columns = [[row[i:i+1] for row in values] for i in (0, 3, 4, 5, 16)]

    # An incomplete API reply is not proof that a machine has no entry.
    if len(columns) != 5 or any(not col or not col[0] or not str(col[0][0]).strip() for col in columns[:4]):
        raise _OpsError("Nisu učitane ključne kolone OEE tabele. Ponovi proveru pre upisa.")
    dates = [r[0] if r else "" for r in columns[0]]
    projects = [r[0] if r else "" for r in columns[1]] if len(columns) > 1 else []
    processes = [r[0] if r else "" for r in columns[2]] if len(columns) > 2 else []
    machines = [r[0] if r else "" for r in columns[3]] if len(columns) > 3 else []
    shifts = [r[0] if r else "" for r in columns[4]] if len(columns) > 4 else []

    max_len = max(len(dates), len(projects), len(processes), len(machines), len(shifts), 1)
    matches = []
    parsed_dates = [pd.NaT] + parse_oee_date_series(pd.Series(dates[1:], dtype=object)).tolist()
    for i in range(1, max_len):  # skip header row; sheet row number = i + 1
        row_date = str(dates[i]).strip() if i < len(dates) else ""
        parsed = parsed_dates[i] if i < len(parsed_dates) else pd.NaT
        row_date_norm = parsed.strftime("%d.%m.%Y") if not pd.isna(parsed) else row_date
        row_project = str(projects[i]).strip() if i < len(projects) else ""
        row_process = str(processes[i]).strip() if i < len(processes) else ""
        row_machine = str(machines[i]).strip() if i < len(machines) else ""
        row_shift = str(shifts[i]).strip() if i < len(shifts) else ""
        if not row_shift:
            row_shift = "All shifts"

        if (
            row_date_norm == target_date
            and row_project == target_project
            and row_process == target_process
            and row_machine == target_machine
        ):
            matches.append({"row": i + 1, "shift": row_shift})

    exact_row = next((m["row"] for m in matches if m["shift"] == target_shift), None)
    if target_shift == "All shifts":
        conflicts = [m for m in matches if m["shift"] != "All shifts"]
    else:
        conflicts = [m for m in matches if m["shift"] == "All shifts"]
    return {"exact_row": exact_row, "conflicts": conflicts, "matches": matches}


def find_oee_existing_row(ws, selected_date, project, process, machine, shift="All shifts"):
    """Backward-compatible exact duplicate helper."""
    return find_oee_existing_record(ws, selected_date, project, process, machine, shift)["exact_row"]



IWON_TARGET_TAB_GID = 1806481969  # the tab where the targets are typed by hand


def _norm_tab_name(name):
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower())


def _iwon_target_tabs():
    """Tabs that can hold IWON targets: the hand-made tab (by its ID) first, then the known names."""
    spreadsheet = get_spreadsheet(OEE_IWON_SHEET_ID)
    tabs = spreadsheet.worksheets()
    ordered = [ws for ws in tabs if getattr(ws, "id", None) == IWON_TARGET_TAB_GID]
    names = {_norm_tab_name(n) for n in OEE_IWON_TARGET_SHEET_NAMES}
    ordered += [ws for ws in tabs if _norm_tab_name(ws.title) in names and ws not in ordered]
    return ordered


def _tab_values_unformatted(ws):
    try:
        return ws.get("A1:BZ2000", value_render_option="UNFORMATTED_VALUE") or []
    except TypeError:
        return ws.get_all_values()


def _is_app_target_layout(values):
    head = [str(x).strip() for x in (values[0] if values else [])][:5]
    return not values or head == OEE_IWON_TARGET_COLUMNS[:5]


@st.cache_data(ttl=120, show_spinner=False)
def load_iwon_target_sources():
    """Every tab with targets: (title, gid, parsed rows, read info, app-layout?)."""
    sources = []
    for ws in _iwon_target_tabs():
        values = _tab_values_unformatted(ws)
        frame, info = oi.parse_iwon_targets(values, default_year=_now_local().year)
        sources.append({"title": ws.title, "gid": getattr(ws, "id", None), "frame": frame, "info": info,
                        "app_layout": _is_app_target_layout(values)})
    return sources


def load_oee_iwon_targets():
    """Targets from all target tabs. The hand-made tab (gid in the link) wins for the same week."""
    frames = [src["frame"] for src in reversed(load_iwon_target_sources()) if not src["frame"].empty]
    if not frames:
        return pd.DataFrame(columns=OEE_IWON_TARGET_COLUMNS)
    data = pd.concat(frames, ignore_index=True)
    data["_k"] = data["Project"].str.strip().str.casefold() + "|" + data["Process"].str.strip().str.casefold()
    data = data.drop_duplicates(subset=["Year", "CW", "_k"], keep="last").drop(columns=["_k"])
    data["Updated_By"], data["Updated_At"] = "", ""
    data["Year"] = data["Year"].astype(int)
    data["CW"] = data["CW"].astype(int)
    return data[OEE_IWON_TARGET_COLUMNS].reset_index(drop=True)


load_oee_iwon_targets.clear = lambda: load_iwon_target_sources.clear()


def iwon_targets_writable_ws():
    """Where the app may save targets: a tab in the app layout (never rewrites a hand-made layout)."""
    for ws in _iwon_target_tabs():
        if _is_app_target_layout(_tab_values_unformatted(ws)[:1]):
            return ws
    spreadsheet = get_spreadsheet(OEE_IWON_SHEET_ID)
    ws = spreadsheet.add_worksheet(title="OEE_IWON_TARGETS", rows=2000, cols=10)
    ws.update("A1:G1", [OEE_IWON_TARGET_COLUMNS])
    return ws


def iwon_targets_editable():
    """False when the hand-made tab exists in its own layout: then the sheet is the only source."""
    return not any(src["gid"] == IWON_TARGET_TAB_GID and not src["app_layout"] for src in load_iwon_target_sources())


@st.cache_data(ttl=300, show_spinner=False)
def load_oee_iwon_results():
    client = get_client()
    ws, _ = open_first_existing_worksheet(client, OEE_IWON_SHEET_ID, OEE_IWON_RESULT_SHEET_NAMES)
    raw = _worksheet_range_to_dataframe(ws, "A:J")
    if raw.empty:
        return pd.DataFrame(columns=OEE_IWON_RESULT_COLUMNS)
    raw = clean_columns(raw)
    for col in OEE_IWON_RESULT_COLUMNS:
        if col not in raw.columns:
            raw[col] = ""
    for col in ["Year", "CW", "Availability", "Performance", "Quality", "OEE"]:
        raw[col] = pd.to_numeric(raw[col], errors="coerce")
    raw["Year"] = raw["Year"].fillna(0).astype(int)
    raw["CW"] = raw["CW"].fillna(0).astype(int)
    for col in ["Project", "Process", "Machine"]:
        raw[col] = raw[col].astype(str).str.strip()
    return raw[OEE_IWON_RESULT_COLUMNS].copy()


@_live_reads
def save_oee_iwon_target(year, cw, project, process, target_oee, updated_by=""):
    """Upsert one weekly target without touching any other target rows."""
    ws = iwon_targets_writable_ws()
    values = ws.get("A:G")
    if not values:
        ws.update("A1:G1", [OEE_IWON_TARGET_COLUMNS])
        values = [OEE_IWON_TARGET_COLUMNS]
    headers = [str(x).strip() for x in values[0]]
    if headers[:7] != OEE_IWON_TARGET_COLUMNS:
        ws.update("A1:G1", [OEE_IWON_TARGET_COLUMNS])
        values = ws.get("A:G")

    match_row = None
    for idx, row in enumerate(values[1:], start=2):
        padded = row + [""] * (7 - len(row))
        try:
            row_year = int(float(padded[0] or 0))
            row_cw = int(float(padded[1] or 0))
        except Exception:
            continue
        if (
            row_year == int(year)
            and row_cw == int(cw)
            and str(padded[2]).strip() == str(project).strip()
            and str(padded[3]).strip() == str(process).strip()
        ):
            match_row = idx
            break

    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    output = [
        int(year), int(cw), str(project).strip(), str(process).strip(),
        round(float(target_oee), 2), str(updated_by).strip(), now_text,
    ]
    if match_row:
        ws.update(f"A{match_row}:G{match_row}", [output], value_input_option="USER_ENTERED")
    else:
        ws.append_row(_safe_row(output), value_input_option="USER_ENTERED", table_range="A1")
    load_oee_iwon_targets.clear()
    return True


@_live_reads
def save_oee_iwon_target_grid(year, project, process, grid_df, updated_by=""):
    """Save the complete CW01-CW53 target plan for one Year + Project + Process.

    Only columns A:G are managed. Any analysis/formulas to the right of column G are left untouched.
    Blank Target_OEE cells mean that the target for that CW is not defined.
    """
    ws = iwon_targets_writable_ws()
    try:
        values = ws.get("A:G", value_render_option="UNFORMATTED_VALUE")
    except TypeError:
        values = ws.get("A:G")
    if not values:
        values = [OEE_IWON_TARGET_COLUMNS]
        ws.update("A1:G1", [OEE_IWON_TARGET_COLUMNS])
    elif [str(x).strip() for x in values[0]][:7] != OEE_IWON_TARGET_COLUMNS:
        ws.update("A1:G1", [OEE_IWON_TARGET_COLUMNS])

    keep = []
    for row in values[1:]:
        padded = row + [""] * (7 - len(row))
        try:
            same_scope = (
                int(float(padded[0] or 0)) == int(year)
                and str(padded[2]).strip() == str(project).strip()
                and str(padded[3]).strip() == str(process).strip()
            )
        except Exception:
            same_scope = False
        if not same_scope:
            keep.append(padded[:7])

    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    replacement = []
    work = grid_df.copy() if grid_df is not None else pd.DataFrame()
    if not work.empty and "CW" in work.columns and "Target_OEE" in work.columns:
        work["CW"] = pd.to_numeric(work["CW"], errors="coerce")
        work["Target_OEE"] = pd.to_numeric(work["Target_OEE"], errors="coerce")
        work = work.dropna(subset=["CW", "Target_OEE"])
        work = work[(work["CW"] >= 1) & (work["CW"] <= 53)]
        work = work[(work["Target_OEE"] > 0) & (work["Target_OEE"] <= 99)]
        for _, row in work.sort_values("CW").iterrows():
            replacement.append([
                int(year), int(row["CW"]), str(project).strip(), str(process).strip(),
                round(float(row["Target_OEE"]), 2), str(updated_by).strip(), now_text,
            ])

    matrix = keep + replacement
    old_last_row = max(len(values), 1)
    new_last_row = len(matrix) + 1
    clear_last_row = max(old_last_row, new_last_row)
    if clear_last_row >= 2:
        ws.batch_clear([f"A2:G{clear_last_row}"])
    if matrix:
        ws.update(f"A2:G{new_last_row}", matrix, value_input_option="USER_ENTERED")
    load_oee_iwon_targets.clear()
    return len(replacement)


def _balanced_iwon_components(actual_a, actual_p, actual_q, target_oee):
    """Return a balanced A/P/Q target whose product equals the requested OEE.

    The baseline Machine OEE components are used only internally. When improvement is required,
    all components are raised by the same relative factor until one reaches 100%; any remaining
    gap is then redistributed over the other components. This keeps the target scenario balanced
    while still respecting the mathematical OEE relation A × P × Q.
    """
    vals = [max(float(actual_a), 0.01), max(float(actual_p), 0.01), max(float(actual_q), 0.01)]
    vals = [min(100.0, v) for v in vals]
    target = max(0.0, min(float(target_oee), 99.0))
    if target <= 0:
        return 0.0, 0.0, 0.0

    current = vals[0] * vals[1] * vals[2] / 10000.0
    if current >= target:
        # Keep the management scenario exactly on the requested target.
        factor = (target / current) ** (1.0 / 3.0) if current > 0 else 1.0
        vals = [v * factor for v in vals]
    else:
        active = {0, 1, 2}
        for _ in range(8):
            current = vals[0] * vals[1] * vals[2] / 10000.0
            if current >= target - 1e-10 or not active:
                break
            factor = (target / current) ** (1.0 / len(active))
            hit_cap = False
            for i in list(active):
                candidate = vals[i] * factor
                if candidate >= 100.0:
                    vals[i] = 100.0
                    active.remove(i)
                    hit_cap = True
                else:
                    vals[i] = candidate
            if not hit_cap:
                break

    vals = [min(100.0, max(0.0, v)) for v in vals]
    achieved = vals[0] * vals[1] * vals[2] / 10000.0
    if achieved + 0.005 < target:
        raise ValueError(f"Target OEE {target:.2f}% nije matematički dostižan.")
    return tuple(round(v, 4) for v in vals)


def _delete_worksheet_rows_batch(ws, row_numbers):
    """Delete physical worksheet rows in one API request, bottom to top."""
    rows = sorted({int(row) for row in row_numbers if int(row) >= 2})
    if not rows:
        return 0
    groups = []
    start = previous = rows[0]
    for row in rows[1:]:
        if row == previous + 1:
            previous = row
            continue
        groups.append((start, previous))
        start = previous = row
    groups.append((start, previous))
    requests = [
        {
            "deleteDimension": {
                "range": {
                    "sheetId": ws.id,
                    "dimension": "ROWS",
                    "startIndex": start - 1,
                    "endIndex": end,
                }
            }
        }
        for start, end in reversed(groups)
    ]
    ws.spreadsheet.batch_update({"requests": requests})
    invalidate = getattr(GOOGLE_SHEETS_ENGINE, "invalidate_worksheet", None)
    if invalidate:
        invalidate(ws)
    return len(rows)


@_live_reads
def _upsert_iwon_result_rows(ws, year, cw, project, process, rows):
    """Upsert IWON rows for one scope without clearing the worksheet.

    This is deliberately row-scoped: opening IWON must never erase formulas, charts or analysis
    that the user may build in the same spreadsheet.
    """
    values = ws.get("A:J")
    if not values:
        ws.update("A1:J1", [OEE_IWON_RESULT_COLUMNS])
        values = [OEE_IWON_RESULT_COLUMNS]
    elif [str(x).strip() for x in values[0]][:10] != OEE_IWON_RESULT_COLUMNS:
        ws.update("A1:J1", [OEE_IWON_RESULT_COLUMNS])
        values = ws.get("A:J")

    existing_by_machine = {}
    duplicate_rows = []
    for idx, row in enumerate(values[1:], start=2):
        padded = row + [""] * (10 - len(row))
        try:
            same_scope = (
                int(float(padded[0] or 0)) == int(year)
                and int(float(padded[1] or 0)) == int(cw)
                and str(padded[2]).strip() == str(project).strip()
                and str(padded[3]).strip() == str(process).strip()
            )
        except Exception:
            same_scope = False
        if not same_scope:
            continue
        machine = str(padded[4]).strip()
        if machine in existing_by_machine:
            duplicate_rows.append(idx)
        else:
            existing_by_machine[machine] = idx

    new_machines = {str(output[4]).strip() for output in rows}
    stale_rows = [idx for machine, idx in existing_by_machine.items() if machine not in new_machines]
    reusable_rows = sorted(set(stale_rows + duplicate_rows))
    next_row = max(len(values) + 1, 2)
    updates = []

    for output in rows:
        machine = str(output[4]).strip()
        row_idx = existing_by_machine.get(machine)
        if not row_idx:
            row_idx = reusable_rows.pop(0) if reusable_rows else next_row
            if row_idx == next_row:
                next_row += 1
        updates.append({"range": f"A{row_idx}:J{row_idx}", "values": [output]})

    # One values.batchUpdate replaces the old update/append loop.  This is the main protection
    # against the Google Sheets "Write requests per minute" error when a process has many machines.
    if updates:
        ws.batch_update(updates, value_input_option="USER_ENTERED")

    # Remove leftover stale/duplicate rows physically; clearing cells forever
    # leaves an expanding worksheet full of holes.
    _delete_worksheet_rows_batch(ws, reusable_rows)


def calculate_and_store_iwon_week(actual_week_df, year, cw, project, process):
    """Generate one saved weekly IWON scenario from real Machine OEE data.

    This function is intentionally called from Administration only. The Weekly IWON dashboard is
    read-only and always renders the already persisted OEE_IWON rows.
    """
    targets = load_oee_iwon_targets()
    project_key = str(project).strip().casefold()
    process_key = str(process).strip().casefold()
    match = targets[
        (targets["Year"] == int(year))
        & (targets["CW"] == int(cw))
        & (targets["Project"].astype(str).str.strip().str.casefold() == project_key)
        & (targets["Process"].astype(str).str.strip().str.casefold() == process_key)
    ]
    if match.empty:
        raise ValueError(
            f"Nije definisan IWON target za {year}-CW{int(cw):02d} / {project} / {process}."
        )
    target = float(match.iloc[-1]["Target_OEE"])
    if not pd.notna(target) or target <= 0 or target > 99:
        raise ValueError("IWON Target OEE mora biti između 0 i 99%.")

    scoped = actual_week_df[
        (actual_week_df["Project"].astype(str).str.strip().str.casefold() == project_key)
        & (actual_week_df["Process"].astype(str).str.strip().str.casefold() == process_key)
    ].copy()
    if scoped.empty:
        if actual_week_df.empty:
            raise ValueError(
                f"CW{int(cw):02d} nema nijedan stvarni OEE unos za {int(year)}. "
                "IWON može da se generiše samo za nedelju koja već ima Machine OEE podatke."
            )

        available = actual_week_df[["Project", "Process"]].drop_duplicates().copy()
        available_pairs = [
            f"{str(r.Project).strip()} / {str(r.Process).strip()}"
            for r in available.itertuples(index=False)
        ]
        sample = "; ".join(available_pairs[:8])
        if len(available_pairs) > 8:
            sample += "; …"
        raise ValueError(
            f"CW{int(cw):02d} ima OEE podatke, ali nema podatke za {project} / {process}. "
            + (f"Dostupno u toj nedelji: {sample}" if sample else "")
        )

    rows = []
    now_text = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    # GLOBAL row mirrors the existing Machine=All OEE behaviour: it is calculated from summed
    # raw data for the entire selected process, never as an arithmetic average of machines.
    global_actual = aggregate_oee(scoped.assign(_IWON_SCOPE="GLOBAL"), ["_IWON_SCOPE"])
    if not global_actual.empty:
        r = global_actual.iloc[0]
        a, p, q = _balanced_iwon_components(
            r.get("Machine_Availability_%", 0),
            r.get("Machine_Performance_CT_%", 0),
            r.get("Quality_%", 0),
            target,
        )
        rows.append([
            int(year), int(cw), str(project), str(process), "GLOBAL",
            a, p, q, round(target, 4), now_text,
        ])

    actual_by_machine = aggregate_oee(scoped, ["Project", "Process", "Machine"])
    for _, r in actual_by_machine.iterrows():
        a, p, q = _balanced_iwon_components(
            r.get("Machine_Availability_%", 0),
            r.get("Machine_Performance_CT_%", 0),
            r.get("Quality_%", 0),
            target,
        )
        rows.append([
            int(year), int(cw), str(project), str(process), str(r.get("Machine", "")).strip(),
            a, p, q, round(target, 4), now_text,
        ])

    client = get_client()
    ws, _ = open_first_existing_worksheet(client, OEE_IWON_SHEET_ID, OEE_IWON_RESULT_SHEET_NAMES)
    _upsert_iwon_result_rows(ws, year, cw, project, process, rows)
    load_oee_iwon_results.clear()
    return target, len(rows)


def show_iwon_week_view(year, cw, project, process, machine_filter="Sve"):
    """Render only the saved target scenario from OEE_IWON. No actual values are shown."""
    data = load_oee_iwon_results()
    project_key = str(project).strip().casefold()
    process_key = str(process).strip().casefold()
    data = data[
        (data["Year"] == int(year))
        & (data["CW"] == int(cw))
        & (data["Project"].astype(str).str.strip().str.casefold() == project_key)
        & (data["Process"].astype(str).str.strip().str.casefold() == process_key)
    ].copy()
    if data.empty:
        st.warning(
            "Nema sačuvanog OEE IWON scenarija za izabranu nedelju/proces. "
            "U tabu IWON → Plan i prognoza izaberi CW i klikni Generiši plan."
        )
        return

    if machine_filter == "Sve":
        selected = data[data["Machine"].astype(str).str.upper() == "GLOBAL"]
        if selected.empty:
            # Backward-compatible fallback for a sheet generated by the first v9.4 build.
            selected = data.iloc[[0]]
    else:
        selected = data[
            data["Machine"].astype(str).str.strip().str.casefold()
            == str(machine_filter).strip().casefold()
        ]

    if selected.empty:
        st.warning("Nema sačuvanog IWON targeta za izabranu mašinu.")
        return

    row = selected.iloc[0]
    cards = '<div class="oee-card-row">'
    cards += render_oee_progress_card("OEE IWON", row["OEE"], is_main=True)
    cards += render_oee_progress_card("Availability", row["Availability"])
    cards += render_oee_progress_card("Performance", row["Performance"])
    cards += render_oee_progress_card("Q-rate", row["Quality"])
    cards += '</div>'
    st.markdown(cards, unsafe_allow_html=True)

    st.markdown("### IWON target overview")
    plot_oee_components_bar(
        [
            {"Metric": "OEE", "Value": row["OEE"]},
            {"Metric": "Availability", "Value": row["Availability"]},
            {"Metric": "Q-rate", "Value": row["Quality"]},
            {"Metric": "Performance", "Value": row["Performance"]},
        ],
        f"OEE IWON | {int(year)}-CW{int(cw):02d} | {project} | {process}",
        f"iwon_components_{year}_{cw}_{project}_{process}_{machine_filter}",
        show_target=False,
    )

    machine_rows = data[data["Machine"].astype(str).str.upper() != "GLOBAL"].copy()
    if machine_filter == "Sve" and len(machine_rows) > 1:
        st.markdown("### Target per machine")
        display = machine_rows[["Machine", "Availability", "Performance", "Quality", "OEE"]].copy()
    else:
        display = selected[["Machine", "Availability", "Performance", "Quality", "OEE"]].copy()

    for c in ["Availability", "Performance", "Quality", "OEE"]:
        display[c] = pd.to_numeric(display[c], errors="coerce").round(2)
    st.dataframe(display, use_container_width=True, hide_index=True)


def aggregate_iwon_period(actual_period_df, project, process, group_cols=None, include_global=True, iwon_data=None):
    """Roll saved weekly IWON scenarios into any calendar period.

    Weekly A/P/Q percentages cannot be added or averaged directly.  Each component is weighted
    by the same real denominator used by Machine OEE, limited to the dates in the selected period:
      * Availability -> Machine available time
      * Performance  -> Machine run time
      * Quality      -> Total pieces
    The period IWON OEE is then recalculated as Availability × Performance × Quality.
    This also splits an ISO week correctly when it crosses a month or year boundary.
    """
    group_cols = list(dict.fromkeys(group_cols or []))
    empty_columns = group_cols + [
        "Machine", "Availability", "Performance", "Quality", "IWON_OEE_%",
        "Covered_CWs", "Expected_CWs", "Coverage_%",
    ]
    if actual_period_df is None or actual_period_df.empty:
        return pd.DataFrame(columns=empty_columns), pd.DataFrame()

    actual = actual_period_df.copy()
    required = {"Project", "Process", "Machine"}
    if not required.issubset(actual.columns):
        return pd.DataFrame(columns=empty_columns), pd.DataFrame()

    project_key = str(project).strip().casefold()
    process_key = str(process).strip().casefold()
    actual = actual[
        actual["Project"].astype(str).str.strip().str.casefold().eq(project_key)
        & actual["Process"].astype(str).str.strip().str.casefold().eq(process_key)
    ].copy()
    if actual.empty:
        return pd.DataFrame(columns=empty_columns), pd.DataFrame()

    if "Godina" not in actual.columns or "Week" not in actual.columns:
        actual["Datum"] = parse_oee_date_series(actual.get("Datum", pd.Series(index=actual.index, dtype=object)))
        iso = actual["Datum"].dt.isocalendar()
        actual["Godina"] = iso.year.astype("Int64")
        actual["Week"] = iso.week.astype("Int64")

    # Derive the denominator columns when this helper receives an older prepared OEE frame.
    for col in ["Open time", "Down time", "Organisational loss", "Total Pcs"]:
        if col not in actual.columns:
            actual[col] = 0.0
        actual[col] = pd.to_numeric(actual[col], errors="coerce").fillna(0.0)
    if "Machine_Available_Time" not in actual.columns:
        actual["Machine_Available_Time"] = (
            actual["Open time"] - actual["Organisational loss"]
        ).clip(lower=0)
    if "Machine_Run_Time" not in actual.columns:
        actual["Machine_Run_Time"] = (
            actual["Open time"] - actual["Down time"] - actual["Organisational loss"]
        ).clip(lower=0)

    for col in ["Machine_Available_Time", "Machine_Run_Time", "Total Pcs"]:
        actual[col] = pd.to_numeric(actual[col], errors="coerce").fillna(0.0).clip(lower=0)

    # Build machine rows and, only when requested, one GLOBAL copy matching Machine = Sve.
    actual["IWON_Machine"] = actual["Machine"].astype(str).str.strip()
    actual["IWON_Machine_Key"] = actual["IWON_Machine"].str.casefold()
    frames = [actual]
    if include_global:
        global_actual = actual.copy()
        global_actual["IWON_Machine"] = "GLOBAL"
        global_actual["IWON_Machine_Key"] = "global"
        frames.append(global_actual)
    weighted_source = pd.concat(frames, ignore_index=True)

    weekly_group_cols = list(dict.fromkeys(
        group_cols + ["Godina", "Week", "IWON_Machine_Key", "IWON_Machine"]
    ))
    weekly_weights = weighted_source.groupby(weekly_group_cols, dropna=False, sort=True).agg(
        Availability_Weight=("Machine_Available_Time", "sum"),
        Performance_Weight=("Machine_Run_Time", "sum"),
        Quality_Weight=("Total Pcs", "sum"),
    ).reset_index()

    saved = load_oee_iwon_results() if iwon_data is None else iwon_data.copy()
    if saved.empty:
        missing = weekly_weights.copy()
        return pd.DataFrame(columns=empty_columns), missing

    saved = saved[
        saved["Project"].astype(str).str.strip().str.casefold().eq(project_key)
        & saved["Process"].astype(str).str.strip().str.casefold().eq(process_key)
    ].copy()
    saved["Godina"] = pd.to_numeric(saved["Year"], errors="coerce").astype("Int64")
    saved["Week"] = pd.to_numeric(saved["CW"], errors="coerce").astype("Int64")
    saved["IWON_Machine_Key"] = saved["Machine"].astype(str).str.strip().str.casefold()
    for col in ["Availability", "Performance", "Quality", "OEE"]:
        saved[col] = pd.to_numeric(saved[col], errors="coerce")
    saved = saved.dropna(subset=["Godina", "Week", "Availability", "Performance", "Quality"])
    saved = saved.drop_duplicates(["Godina", "Week", "IWON_Machine_Key"], keep="last")

    merged = weekly_weights.merge(
        saved[["Godina", "Week", "IWON_Machine_Key", "Availability", "Performance", "Quality", "OEE"]],
        on=["Godina", "Week", "IWON_Machine_Key"],
        how="left",
        validate="many_to_one",
    )
    missing_mask = merged[["Availability", "Performance", "Quality"]].isna().any(axis=1)
    missing = merged.loc[missing_mask, group_cols + ["Godina", "Week", "IWON_Machine"]].copy()
    covered = merged.loc[~missing_mask].copy()
    if covered.empty:
        return pd.DataFrame(columns=empty_columns), missing

    final_group_cols = list(dict.fromkeys(group_cols + ["IWON_Machine_Key", "IWON_Machine"]))
    weighted_rules = {
        "Availability": "Availability_Weight",
        "Performance": "Performance_Weight",
        "Quality": "Quality_Weight",
    }
    for value_col, weight_col in weighted_rules.items():
        covered[f"_{value_col}_Numerator"] = covered[value_col] * covered[weight_col]

    sum_columns = [
        "Availability_Weight", "Performance_Weight", "Quality_Weight",
        "_Availability_Numerator", "_Performance_Numerator", "_Quality_Numerator",
    ]
    result = covered.groupby(final_group_cols, dropna=False, sort=True)[sum_columns].sum().reset_index()
    means = covered.groupby(final_group_cols, dropna=False, sort=True)[
        ["Availability", "Performance", "Quality"]
    ].mean().reset_index()
    result = result.merge(means, on=final_group_cols, how="left", suffixes=("", "_Mean"))

    for value_col, weight_col in weighted_rules.items():
        denominator = result[weight_col]
        calculated = result[f"_{value_col}_Numerator"].div(denominator.where(denominator.ne(0)))
        result[value_col] = calculated.fillna(result[value_col]).clip(lower=0, upper=100)

    expected_counts = weekly_weights.groupby(final_group_cols, dropna=False).size().rename("Expected_CWs")
    covered_counts = covered.groupby(final_group_cols, dropna=False).size().rename("Covered_CWs")
    result = result.merge(expected_counts.reset_index(), on=final_group_cols, how="left")
    result = result.merge(covered_counts.reset_index(), on=final_group_cols, how="left")
    result["Coverage_%"] = (
        result["Covered_CWs"].div(result["Expected_CWs"].where(result["Expected_CWs"].ne(0))).mul(100)
    ).fillna(0).clip(lower=0, upper=100)
    result["IWON_OEE_%"] = (
        result["Availability"] * result["Performance"] * result["Quality"] / 10000.0
    ).clip(lower=0, upper=100)
    result = result.rename(columns={"IWON_Machine": "Machine"})

    keep_cols = [c for c in empty_columns if c in result.columns]
    return result[keep_cols].copy(), missing

def format_oee_percent_columns(df):
    df = df.copy()
    percent_cols = [c for c in df.columns if c.endswith("_%")]
    for c in percent_cols:
        df[c] = df[c].round(2)
    numeric_cols = df.select_dtypes(include="number").columns
    for c in numeric_cols:
        if c not in percent_cols:
            df[c] = df[c].round(2)
    if all(k in df for k in ("Legacy_NOK","RW","Scrap")):
        unknown = df["Legacy_NOK"].gt(0) & (df["RW"].fillna(0)+df["Scrap"].fillna(0)).eq(0)
        if unknown.any():
            df.loc[unknown,["RW","Scrap"]] = np.nan
    return df.rename(columns={"Total Pcs":"Prolazi","Total_Pcs":"Prolazi","NOK pcs.":"NOK prolazi",
                              "NOK_pcs":"NOK prolazi","Physical_pcs":"Fizički komadi","Legacy_NOK":"Stari NOK bez podele"})


def clear_oee_operational_input_fields():
    """Clear only operational OEE input fields after successful save/update."""
    for key in ("oee_ok", "oee_nok", "oee_rw", "oee_scrap", "oee_down", "oee_org"):
        st.session_state[key] = None
    _clear_oee_cause_rows()


OEE_CAUSE_ROW_KEYS = {"down": "oee_down_rows", "org": "oee_org_rows"}


def _oee_cause_rows(kind, prefix=""):
    rows = st.session_state.get(prefix+OEE_CAUSE_ROW_KEYS[kind])
    if not isinstance(rows, list) or not rows:
        rows = [uuid.uuid4().hex[:8]]
        st.session_state[prefix+OEE_CAUSE_ROW_KEYS[kind]] = rows
    return rows


def _oee_add_cause_row(kind,prefix=""):
    st.session_state[prefix+OEE_CAUSE_ROW_KEYS[kind]] = _oee_cause_rows(kind,prefix) + [uuid.uuid4().hex[:8]]


def _oee_remove_cause_row(kind, row_id,prefix=""):
    rows = [r for r in _oee_cause_rows(kind,prefix) if r != row_id]
    st.session_state[prefix+OEE_CAUSE_ROW_KEYS[kind]] = rows or [uuid.uuid4().hex[:8]]
    st.session_state.pop(f"oee_{kind}_cause_{row_id}", None)
    st.session_state.pop(f"oee_{kind}_min_{row_id}", None)


def _clear_oee_cause_rows():
    for kind, list_key in OEE_CAUSE_ROW_KEYS.items():
        for row_id in st.session_state.get(list_key) or []:
            st.session_state.pop(f"oee_{kind}_cause_{row_id}", None)
            st.session_state.pop(f"oee_{kind}_min_{row_id}", None)
        st.session_state.pop(list_key, None)


def render_oee_cause_rows(down_time, org_loss, logged_events,prefix=""):
    """Under 'Zastoj' / 'Org. gubici': one row per stop (reason typed freely + minutes).

    One stop of 30 min or two of 10 + 20 min are different stories, so every
    stop gets its own row ('➕' adds one); the rows must add up to the minutes
    typed above.
    """
    logged = logged_events if logged_events is not None else oi.normalize_events(None)
    rows_out = []
    for kind, total, loss_type, title, example in (
        ("down", float(down_time or 0), oi.LOSS_DOWNTIME, "Zastoji", "npr. zamena senzora na OP30"),
        ("org", float(org_loss or 0), oi.LOSS_ORGANISATIONAL, "Organizacioni gubici", "npr. čekanje materijala"),
    ):
        already = float(logged.loc[logged["Loss_Type"] == loss_type, "Minutes"].sum()) if not logged.empty else 0.0
        if total <= 0:
            continue
        with st.container(border=True):
            st.markdown(f"**{title} — {_sr_num(total)} min:** upiši svaki {'zastoj' if kind == 'down' else 'gubitak'} posebno")
            if already > 0:
                st.caption(f"Već prijavljeno u formi tehničara: {_sr_num(already)} min (uračunato).")
            row_ids = _oee_cause_rows(kind,prefix)
            entered = 0.0
            for index, row_id in enumerate(row_ids):
                min_key = f"oee_{kind}_min_{row_id}"
                if min_key not in st.session_state:
                    remaining = int(round(max(total - already - entered, 0.0)))
                    st.session_state[min_key] = remaining if index == 0 and remaining > 0 else None
                c_cause, c_min, c_add, c_del = st.columns([6, 3, 1, 1])
                with c_cause:
                    reason = st.text_input(
                        "Razlog", key=f"oee_{kind}_cause_{row_id}", placeholder=example,
                        label_visibility="visible" if index == 0 else "collapsed",
                    )
                with c_min:
                    minutes = st.number_input(
                        "Minuta", min_value=0, step=1, value=None, key=min_key, placeholder="0",
                        label_visibility="visible" if index == 0 else "collapsed",
                    )
                with c_add:
                    if index == 0:
                        st.markdown('<div style="height:1.9rem"></div>', unsafe_allow_html=True)
                    if index == len(row_ids) - 1:
                        st.button("➕", key=f"oee_{kind}_add_{row_id}", on_click=_oee_add_cause_row, args=(kind,prefix),
                                  help="Dodaj još jedan zastoj", use_container_width=True)
                with c_del:
                    if index == 0:
                        st.markdown('<div style="height:1.9rem"></div>', unsafe_allow_html=True)
                    if len(row_ids) > 1:
                        st.button("✖", key=f"oee_{kind}_del_{row_id}", on_click=_oee_remove_cause_row,
                                  args=(kind,row_id,prefix), help="Obriši ovaj red", use_container_width=True)
                entered += float(minutes or 0)
                rows_out.append({"Uzrok": reason or "", "Minuta": float(minutes or 0), "Vrsta": loss_type})
            covered = already + entered
            if abs(covered - total) < 0.01:
                st.markdown(f'<span style="color:#4ADE80;font-weight:700">✓ Raspoređeno {_sr_num(covered)} od {_sr_num(total)} min</span>',
                            unsafe_allow_html=True)
            elif covered < total:
                st.markdown(f'<span style="color:#FBBF24;font-weight:700">Nedostaje još {_sr_num(total - covered)} min '
                            f'(raspoređeno {_sr_num(covered)} od {_sr_num(total)})</span>', unsafe_allow_html=True)
            else:
                st.markdown(f'<span style="color:#F87171;font-weight:700">Previše: {_sr_num(covered - total)} min više nego upisano '
                            f'({_sr_num(covered)} od {_sr_num(total)})</span>', unsafe_allow_html=True)
    return pd.DataFrame(rows_out, columns=["Uzrok", "Minuta", "Vrsta"])



def add_oee_chart_label_column(df):
    df = df.copy()
    if "Project" in df.columns and "Process" in df.columns:
        df["Project_Process"] = df["Project"].astype(str) + " | " + df["Process"].astype(str)
    return df


def get_oee_display_columns(df):
    cols = [
        "Datum", "Godina", "Week", "Mesec", "Project", "Process", "Machine", "Shift", "Included_Shifts", "Submitted_By",
        "Open_Time", "Down_Time", "Organisational_Loss",
        "OK_pcs", "RW", "Scrap", "Physical_pcs", "Legacy_NOK", "Total_Pcs", "Target_pcs",
        "Machine_OEE_CT_%", "Plant_OEE_CT_%",
        "Machine_OEE_Target_%", "Plant_OEE_Target_%",
        "Machine_Availability_%", "Plant_Availability_%",
        "Machine_Performance_CT_%", "Plant_Performance_CT_%",
        "Quality_%", "Performance_Target_%", "Records",
    ]
    return [c for c in cols if c in df.columns]


def show_project_process_kpi_blocks(data, title_prefix, key_prefix, date_label=None):
    """Dashboard machine overview: one machine block with 4 OEE gauges.
    Values shown per machine:
    - Machine OEE CT
    - Plant OEE CT
    - Machine OEE Target
    - Plant OEE Target
    """
    if data.empty:
        st.warning("Nema OEE podataka za izabrani period.")
        return

    period_text = f" | {date_label}" if date_label else ""

    for project in sorted(data["Project"].dropna().unique().tolist()):
        project_df = data[data["Project"] == project].copy()
        for process in sorted(project_df["Process"].dropna().unique().tolist()):
            process_df = project_df[project_df["Process"] == process].copy()
            for machine in sorted(process_df["Machine"].dropna().unique().tolist()):
                block_df = process_df[process_df["Machine"] == machine].copy()
                if block_df.empty:
                    continue

                row = block_df.iloc[0]
                title = f"{project} | {process} | {machine}{period_text}"
                st.markdown(f"### {title}")
                show_gauge_row([
                    ("Machine OEE CT", row.get("Machine_OEE_CT_%", 0)),
                    ("Plant OEE CT", row.get("Plant_OEE_CT_%", 0)),
                    ("Machine OEE Target", row.get("Machine_OEE_Target_%", 0)),
                    ("Plant OEE Target", row.get("Plant_OEE_Target_%", 0)),
                ], f"{key_prefix}_{project}_{process}_{machine}_4oee")

                show_cols = get_oee_display_columns(block_df)
                display_df = block_df[show_cols].copy()
                if "Datum" in display_df.columns:
                    display_df["Datum"] = pd.to_datetime(display_df["Datum"], errors="coerce").dt.strftime("%d.%m.%Y")
                st.dataframe(format_oee_percent_columns(display_df), use_container_width=True)

def show_machine_oee_breakdown_blocks(data, key_prefix, date_label=None):
    """Show four gauge rows per machine:
    1) Machine OEE CT + machine availability + machine CT performance + quality
    2) Plant OEE CT + plant availability + plant CT performance + quality
    3) Machine OEE Target + machine availability + target performance + quality
    4) Plant OEE Target + plant availability + target performance + quality
    """
    if data.empty:
        st.warning("Nema OEE podataka za izabrani period.")
        return

    period_text = f" | {date_label}" if date_label else ""

    breakdown_specs = [
        ("Machine OEE CT", [
            ("OEE CT", "Machine_OEE_CT_%"),
            ("Availability", "Machine_Availability_%"),
            ("Performance CT", "Machine_Performance_CT_%"),
            ("Q-rate", "Quality_%"),
        ]),
        ("Plant OEE CT", [
            ("OEE CT", "Plant_OEE_CT_%"),
            ("Availability", "Plant_Availability_%"),
            ("Performance CT", "Plant_Performance_CT_%"),
            ("Q-rate", "Quality_%"),
        ]),
        ("Machine OEE Target", [
            ("OEE Target", "Machine_OEE_Target_%"),
            ("Availability", "Machine_Availability_%"),
            ("Performance Target", "Performance_Target_%"),
            ("Q-rate", "Quality_Pcs_%"),
        ]),
        ("Plant OEE Target", [
            ("OEE Target", "Plant_OEE_Target_%"),
            ("Availability", "Plant_Availability_%"),
            ("Performance Target", "Performance_Target_%"),
            ("Q-rate", "Quality_Pcs_%"),
        ]),
    ]

    for project in sorted(data["Project"].dropna().unique().tolist()):
        project_df = data[data["Project"] == project].copy()
        for process in sorted(project_df["Process"].dropna().unique().tolist()):
            process_df = project_df[project_df["Process"] == process].copy()
            for machine in sorted(process_df["Machine"].dropna().unique().tolist()):
                block_df = process_df[process_df["Machine"] == machine].copy()
                if block_df.empty:
                    continue
                row = block_df.iloc[0]
                machine_title = f"{project} | {process} | {machine}{period_text}"
                st.markdown(f"## {machine_title}")

                for chart_title, items in breakdown_specs:
                    st.markdown(f"#### {chart_title}")
                    gauge_items = [(label, float(row.get(col, 0) or 0)) for label, col in items]
                    show_gauge_row(gauge_items, f"{key_prefix}_{machine_title}_{chart_title}")

                show_cols = get_oee_display_columns(block_df)
                display_df = block_df[show_cols].copy()
                if "Datum" in display_df.columns:
                    display_df["Datum"] = pd.to_datetime(display_df["Datum"], errors="coerce").dt.strftime("%d.%m.%Y")
                st.dataframe(format_oee_percent_columns(display_df), use_container_width=True)

def show_project_summary_metrics(data, title, key_prefix):
    if data.empty:
        st.warning("Nema OEE podataka za izabrani period.")
        return
    st.markdown(f"### {title}")
    st.plotly_chart(
        create_grouped_bar(
            data,
            "Project",
            ["Machine_OEE_CT_%", "Machine_Availability_%", "Machine_Performance_CT_%", "Quality_%"],
            title,
            "%",
            2,
        ),
        use_container_width=True,
        key=f"{key_prefix}_project_metrics_chart",
    )
    show_cols = get_oee_display_columns(data)
    st.dataframe(format_oee_percent_columns(data[show_cols]), use_container_width=True)



# =====================================================
# WORK TICKETS / KANBAN MODULE
# =====================================================

TASK_REQUIRED_COLUMNS = [
    "Task_ID", "Assigned_Technician_ID", "Assigned_To", "Assigned_Email", "Process", "Task_Title", "Task_Priority", "Status",
    "Start_Date", "Start_Time", "End_Date", "End_Time", "Calculated_Duration", "Effective_Duration",
    "Created_By", "Created_By_Email", "Created_At", "Closed_By", "Closed_At",
]

TASK_ACTIVITY_REQUIRED_COLUMNS = [
    "Activity_ID", "Task_ID", "Assigned_Technician_ID", "Assigned_To", "Task_Title", "Start_Date", "Start_Time", "End_Date", "End_Time",
    "Calculated_Duration", "Effective_Duration",
]


def _norm_sheet_col(value):
    return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())


def _get_kpi_worksheet(sheet_name):
    client = get_client()
    return get_worksheet(KPI_SHEET_ID, sheet_name)


def _clean_header_cell(value):
    return str(value or "").replace("\ufeff", "").replace("\u200b", "").strip()


def _ensure_sheet_headers(ws, required_columns, header_row=None):
    """Make sure every required column exists; read only the header row.

    ``header_row`` can be passed when the caller already has the sheet values,
    so no extra Google request is made.
    """
    if header_row is None:
        header_row = ws.row_values(1)
    headers = [_clean_header_cell(h) for h in header_row]
    while headers and not headers[-1]:
        headers.pop()
    if not headers:
        ws.update("A1", [list(required_columns)])
        return list(required_columns)
    existing = {_norm_sheet_col(h) for h in headers if h}
    changed = False
    for col in required_columns:
        if _norm_sheet_col(col) not in existing:
            headers.append(col)
            existing.add(_norm_sheet_col(col))
            changed = True
    if changed:
        ws.update(f"A1:{_column_number_to_letter(len(headers))}1", [headers])
    return headers


def _canonical_header_map(headers, required_columns):
    """Map each sheet column index to the canonical column name used in code.

    "Assigned To", "assigned_to" and "Assigned_To" are the same column. Earlier
    such a spelling difference meant the value was silently written/read as
    empty, which made saved tasks look missing.
    """
    canonical = {_norm_sheet_col(c): c for c in required_columns}
    mapping = {}
    used = set()
    for index, header in enumerate(headers):
        clean = _clean_header_cell(header)
        if not clean:
            continue
        name = canonical.get(_norm_sheet_col(clean), clean)
        if name in used:
            continue  # first occurrence wins; never let a duplicate blank column overwrite data
        used.add(name)
        mapping[index] = name
    return mapping


def _records_frame_from_values(values, required_columns):
    """Build a DataFrame with canonical column names and the sheet row number."""
    if not values:
        return pd.DataFrame(columns=list(required_columns) + ["_row"])
    mapping = _canonical_header_map(values[0], required_columns)
    rows = []
    for row_number, row in enumerate(values[1:], start=2):
        if not any(str(cell).strip() for cell in row):
            continue
        item = {name: (row[index] if index < len(row) else "") for index, name in mapping.items()}
        item["_row"] = row_number
        rows.append(item)
    columns = list(dict.fromkeys(list(mapping.values()) + list(required_columns) + ["_row"]))
    df = pd.DataFrame(rows, columns=columns)
    for col in required_columns:
        df[col] = df[col].fillna("").astype(str)
    return df


def _load_ticket_sheet(sheet_name, required_columns):
    ws = _get_kpi_worksheet(sheet_name)
    values = ws.get_all_values()
    headers = _ensure_sheet_headers(ws, required_columns, header_row=values[0] if values else [])
    if values:
        values = [headers] + values[1:]
    return _records_frame_from_values(values, required_columns)


@st.cache_data(ttl=180)
def load_tasks_data():
    try:
        df = _load_ticket_sheet(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS)
        df["Status"] = df["Status"].astype(str).str.strip().replace({"": "Open"})
        return df, []
    except Exception as e:
        return pd.DataFrame(), [f"TASKS sheet error: {type(e).__name__}: {e}"]


@st.cache_data(ttl=180)
def load_task_activity_data():
    try:
        return _load_ticket_sheet(TASK_ACTIVITY_SHEET_NAME, TASK_ACTIVITY_REQUIRED_COLUMNS), []
    except Exception as e:
        return pd.DataFrame(), [f"TASK_ACTIVITY sheet error: {type(e).__name__}: {e}"]


def _downtime_clean(value):
    """Return a safe trimmed text value for the external downtime source."""
    if value is None:
        return ""
    if pd.api.types.is_scalar(value) and pd.isna(value):
        return ""
    text = str(value).replace("\ufeff", "").replace("​", "").strip()
    return "" if text.casefold() in {"nan", "none", "nat"} else text


def _downtime_header_key(value):
    """Normalize Serbian/English headers without relying on their capitalization."""
    text = _downtime_clean(value).replace("Đ", "Dj").replace("đ", "dj")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    return re.sub(r"[^a-z0-9]+", "", text)


def _downtime_name_key(value):
    """Canonical person key: case/diacritics/punctuation/order independent.

    Examples such as 'Nikolić Bojan', 'Bojan Nikolic' and 'BOJAN NIKOLIĆ'
    intentionally resolve to the same key. Fuzzy matching is not used because
    it could silently assign a stoppage to the wrong person.
    """
    text = _downtime_clean(value).replace("Đ", "Dj").replace("đ", "dj")
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).casefold()
    tokens = re.findall(r"[a-z0-9]+", text)
    return "|".join(sorted(tokens))


def _downtime_find_column(columns, aliases):
    normalized = {}
    for column in columns:
        normalized.setdefault(_downtime_header_key(column), column)
    for alias in aliases:
        match = normalized.get(_downtime_header_key(alias))
        if match is not None:
            return match
    return None


def _downtime_date_text(value):
    """Parse a Google Sheets date and return the ALL_ACTIVITIES date format."""
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        # Google Sheets/Excel serial date (1899-12-30 epoch).
        number = float(value)
        if 20_000 <= number <= 100_000:
            parsed = pd.Timestamp("1899-12-30") + pd.to_timedelta(number, unit="D")
            return parsed.strftime("%d.%m.%Y")
    parsed = parse_mixed_datetime(_downtime_clean(value))
    return "" if pd.isna(parsed) else parsed.strftime("%d.%m.%Y")


def _downtime_time_seconds(value):
    """Parse a time-of-day value from text, datetime or a Sheets day fraction."""
    if isinstance(value, (datetime, pd.Timestamp)):
        return value.hour * 3600 + value.minute * 60 + value.second
    if isinstance(value, time):
        return value.hour * 3600 + value.minute * 60 + value.second
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        fraction = number % 1
        return int(round(fraction * 86400)) % 86400

    text = _downtime_clean(value)
    if not text:
        return None
    numeric = text.replace(",", ".")
    if re.fullmatch(r"[-+]?\d+(?:\.\d+)?", numeric):
        try:
            number = float(numeric)
            return int(round((number % 1) * 86400)) % 86400
        except (TypeError, ValueError, OverflowError):
            return None
    match = re.search(r"(?<!\d)(\d{1,2})[:.](\d{1,2})(?:[:.](\d{1,2}))?", text)
    if match:
        hour, minute, second = int(match.group(1)), int(match.group(2)), int(match.group(3) or 0)
        if 0 <= hour < 24 and 0 <= minute < 60 and 0 <= second < 60:
            return hour * 3600 + minute * 60 + second
    parsed = parse_mixed_datetime(text)
    if pd.notna(parsed):
        return parsed.hour * 3600 + parsed.minute * 60 + parsed.second
    return None


def _downtime_time_text(seconds):
    if seconds is None:
        return ""
    seconds = int(round(seconds)) % 86400
    return f"{seconds // 3600:02d}:{(seconds % 3600) // 60:02d}:{seconds % 60:02d}"


def _downtime_duration_minutes(value):
    """Parse VREME ZASTOJA; Google Forms commonly returns H:MM:SS."""
    if isinstance(value, pd.Timedelta):
        return max(value.total_seconds() / 60, 0.0)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        number = float(value)
        if number <= 0:
            return 0.0
        # A decimal below one is normally a Google Sheets fraction of a day.
        return number * 1440 if number < 1 else number

    text = _downtime_clean(value)
    if not text:
        return 0.0
    match = re.fullmatch(r"\s*(\d+)\s*:\s*(\d{1,2})(?:\s*:\s*(\d{1,2}(?:[.,]\d+)?))?\s*", text)
    if match:
        hours = int(match.group(1))
        minutes = int(match.group(2))
        seconds = float((match.group(3) or "0").replace(",", "."))
        if minutes < 60 and seconds < 60:
            return max(hours * 60 + minutes + seconds / 60, 0.0)
    unit_match = re.fullmatch(
        r"\s*(?:(\d+(?:[.,]\d+)?)\s*h)?\s*(?:(\d+(?:[.,]\d+)?)\s*(?:m|min))?\s*",
        text.casefold(),
    )
    if unit_match and any(unit_match.groups()):
        hours = float((unit_match.group(1) or "0").replace(",", "."))
        minutes = float((unit_match.group(2) or "0").replace(",", "."))
        return max(hours * 60 + minutes, 0.0)
    try:
        number = float(text.replace(",", "."))
        return max(number * 1440 if 0 < number < 1 else number, 0.0)
    except Exception:
        return 0.0


def _downtime_technician_lookup(technicians):
    """Return only active, non-supervisor technicians registered in the app."""
    candidates = {}
    missing_ids = []
    if technicians is None or technicians.empty:
        return {}, [], []

    for _, row in technicians.iterrows():
        if not _yes_value(row.get("Active", "YES")) or _yes_value(row.get("Supervisor", "NO")):
            continue
        tech_id = _downtime_clean(row.get("Technician_ID", "")).upper()
        name = _downtime_clean(row.get("Technician_Name", ""))
        if not name:
            continue
        if not tech_id:
            missing_ids.append(name)
            continue
        key = _downtime_name_key(name)
        if key:
            candidates.setdefault(key, {})[tech_id] = name

    lookup, ambiguous = {}, []
    for key, people in candidates.items():
        if len(people) == 1:
            tech_id, name = next(iter(people.items()))
            lookup[key] = {"Technician_ID": tech_id, "Technician_Name": name}
        else:
            ambiguous.extend(sorted(set(people.values())))
    return lookup, sorted(set(ambiguous)), sorted(set(missing_ids))


def normalize_process_downtime_rows(source_df, technicians, imported_at):
    """Convert the external downtime form into ALL_ACTIVITIES rows.

    The source remains read-only. Rows belonging to people who are not active
    technicians in the app are intentionally ignored.
    """
    info = {
        "source_rows": 0,
        "valid_rows": 0,
        "ignored_rows": 0,
        "invalid_rows": 0,
        "ignored_names": [],
        "ambiguous_master_names": [],
        "missing_technician_ids": [],
        "errors": [],
    }
    if source_df is None or source_df.empty:
        return [], info

    df = source_df.copy()
    info["source_rows"] = len(df)
    columns = df.columns
    timestamp_col = _downtime_find_column(columns, ["Timestamp", "Vremenska oznaka", "Vreme unosa"])
    technician_col = _downtime_find_column(columns, ["IME", "Tehničar", "Tehnicar", "Technician"])
    project_col = _downtime_find_column(columns, ["Projekat", "Project"])
    date_col = _downtime_find_column(columns, ["DATUM PROBLEMA", "Datum problema", "Datum", "Date"])
    resolved_date_col = _downtime_find_column(columns, ["DATUM REŠENJA PROBLEMA", "Datum resenja problema"])
    start_col = _downtime_find_column(columns, ["POČETAK ZASTOJA", "Pocetak zastoja", "Start", "Start time"])
    end_col = _downtime_find_column(columns, ["ZAVRŠETAK ZASTOJA", "Zavrsetak zastoja", "End", "End time"])
    duration_col = _downtime_find_column(columns, ["VREME ZASTOJA", "Vrijeme zastoja", "Trajanje zastoja", "Duration"])
    cause_col = _downtime_find_column(columns, ["UZROK ZASTOJA", "Uzrok", "Cause"])
    downtime_type_col = _downtime_find_column(columns, ["TIP ZASTOJA", "Vrsta zastoja", "Downtime type"])
    error_type_col = _downtime_find_column(columns, ["TIP GREŠKE", "Tip greske", "Error type"])
    sector_col = _downtime_find_column(columns, ["SEKTOR", "Sector"])
    place_col = _downtime_find_column(columns, ["MESTO ZASTOJA", "Mjesto zastoja", "Lokacija", "Machine", "Mašina"])

    missing = []
    if technician_col is None:
        missing.append("IME")
    if date_col is None and timestamp_col is None:
        missing.append("DATUM PROBLEMA")
    if start_col is None:
        missing.append("POČETAK ZASTOJA")
    if duration_col is None and end_col is None:
        missing.append("VREME ZASTOJA/ZAVRŠETAK ZASTOJA")
    if missing:
        info["errors"].append("Downtime source missing columns: " + ", ".join(missing))
        return [], info

    technician_lookup, ambiguous, missing_ids = _downtime_technician_lookup(technicians)
    info["ambiguous_master_names"] = ambiguous
    info["missing_technician_ids"] = missing_ids
    if not technician_lookup:
        info["errors"].append("No active app technicians with Technician_ID are available for downtime matching.")
        return [], info

    rows, ignored_names = [], set()
    for _, source_row in df.iterrows():
        source_name = _downtime_clean(source_row.get(technician_col, ""))
        if not source_name:
            info["invalid_rows"] += 1
            continue
        technician = technician_lookup.get(_downtime_name_key(source_name))
        if technician is None:
            info["ignored_rows"] += 1
            ignored_names.add(source_name)
            continue

        timestamp_value = _downtime_clean(source_row.get(timestamp_col, "")) if timestamp_col else ""
        work_date = _downtime_date_text(source_row.get(date_col, "")) if date_col else ""
        if not work_date and timestamp_col:
            work_date = _downtime_date_text(source_row.get(timestamp_col, ""))
        if not work_date and resolved_date_col:
            work_date = _downtime_date_text(source_row.get(resolved_date_col, ""))

        start_seconds = _downtime_time_seconds(source_row.get(start_col, "")) if start_col else None
        end_seconds = _downtime_time_seconds(source_row.get(end_col, "")) if end_col else None
        duration_minutes = _downtime_duration_minutes(source_row.get(duration_col, "")) if duration_col else 0.0
        if duration_minutes <= 0 and start_seconds is not None and end_seconds is not None:
            elapsed_seconds = end_seconds - start_seconds
            if elapsed_seconds < 0:
                elapsed_seconds += 86400
            duration_minutes = elapsed_seconds / 60
        if start_seconds is None and end_seconds is not None and duration_minutes > 0:
            start_seconds = int(round(end_seconds - duration_minutes * 60)) % 86400
        if end_seconds is None and start_seconds is not None and duration_minutes > 0:
            end_seconds = int(round(start_seconds + duration_minutes * 60)) % 86400

        if not work_date or start_seconds is None or end_seconds is None or duration_minutes <= 0:
            info["invalid_rows"] += 1
            continue

        project = _downtime_clean(source_row.get(project_col, "")) if project_col else ""
        place = _downtime_clean(source_row.get(place_col, "")) if place_col else ""
        cause = _downtime_clean(source_row.get(cause_col, "")) if cause_col else ""
        error_type = _downtime_clean(source_row.get(error_type_col, "")) if error_type_col else ""
        downtime_type = _downtime_clean(source_row.get(downtime_type_col, "")) if downtime_type_col else ""
        sector = _downtime_clean(source_row.get(sector_col, "")) if sector_col else ""
        main_description = cause or error_type or downtime_type or "Intervencija na zastoju"
        context = [item for item in [project, place] if item]
        task_title = main_description + (" | " + " / ".join(context) if context else "")

        # Never use the mutable Google Sheet row number as an identity.  A timestamp
        # is preferred; the remaining immutable source fields make old rows stable
        # even if someone inserts or deletes rows above them.
        source_payload = "|".join([
            PROCESS_DOWNTIME_SHEET_ID,
            PROCESS_DOWNTIME_SHEET_NAME,
            timestamp_value,
            source_name,
            work_date,
            _downtime_time_text(start_seconds),
            _downtime_time_text(end_seconds),
            f"{duration_minutes:.6f}",
            project,
            place,
            cause,
            error_type,
            downtime_type,
            sector,
        ])
        source_id = f"DOWNTIME-{hashlib.sha1(source_payload.encode('utf-8')).hexdigest()[:20]}"
        activity_id = f"ACT-{hashlib.sha1(source_id.encode('utf-8')).hexdigest()[:20]}"
        task_context = " / ".join(item for item in [project, sector, place, downtime_type, error_type] if item)
        rows.append({
            "Activity_ID": activity_id,
            "Source": PROCESS_DOWNTIME_SOURCE,
            "Source_ID": source_id,
            "Technician_ID": technician["Technician_ID"],
            "Technician_Name": technician["Technician_Name"],
            "Work_Date": work_date,
            "Start_Time": _downtime_time_text(start_seconds),
            "End_Time": _downtime_time_text(end_seconds),
            "Calculated_Duration": round(duration_minutes, 2),
            "Effective_Duration": round(duration_minutes, 2),
            "Process": PROCESS_DOWNTIME_CATEGORY,
            "Task_Title": task_title[:500],
            "Task_ID": task_context[:250],
            "Imported_At": imported_at,
        })

    info["valid_rows"] = len(rows)
    info["ignored_names"] = sorted(ignored_names, key=str.casefold)
    return rows, info


@st.cache_data(ttl=180)
def get_all_activities_status():
    """Return persistent initialization status without importing any data."""
    try:
        ws = get_worksheet(ALL_ACTIVITIES_SHEET_ID, ALL_ACTIVITIES_SHEET_NAME)
        source_ids = [str(x).strip() for x in ws.col_values(3)[1:] if str(x).strip()]
        row_count = len(source_ids)
        return {"initialized": row_count > 0, "row_count": row_count, "error": ""}
    except Exception as exc:
        return {"initialized": False, "row_count": 0, "error": f"{type(exc).__name__}: {exc}"}


@st.cache_resource
def _activity_sync_state():
    """Process-wide synchronization state shared by every user session."""
    return {"lock": threading.Lock(), "last_run": 0.0, "dirty": True, "last_result": {}}


def mark_activity_sync_needed():
    """Called after any write that must appear in KPI (Work Ticket activity)."""
    try:
        _activity_sync_state()["dirty"] = True
    except Exception:
        pass


ACTIVITY_SYNC_MIN_INTERVAL_SEC = 120


def ensure_activities_synced(max_age_seconds=ACTIVITY_SYNC_MIN_INTERVAL_SEC):
    """Keep ALL_ACTIVITIES current without slowing every page view.

    KPI previously read ALL_ACTIVITIES only, while the import from Google Forms,
    Work Tickets and downtime ran only through the background automation (which
    never started without AUTOMATION_TOKEN). Entries therefore looked missing.
    Now the KPI page synchronizes when something new was saved or when the last
    synchronization is older than two minutes, at most once at a time for the
    whole server.
    """
    state = _activity_sync_state()
    age = time_module.time() - float(state.get("last_run", 0.0) or 0.0)
    if not state.get("dirty") and age < max_age_seconds:
        return state.get("last_result") or {"status": "fresh"}
    return sync_all_activities(force=True)


def _read_sheet_records_fresh(sheet_id, sheet_name):
    """Same output as :func:`load_worksheet` but always read from Google."""
    ws = get_worksheet(sheet_id, sheet_name)
    with fresh_reads():
        return pd.DataFrame(ws.get_all_records())


def _repair_form_dates(all_ws, form_rows, existing_records):
    """Correct Work_Date of FORM rows imported with a swapped day/month.

    Runs only when the Forms date column is detected as US month/day/year.
    Rows are matched by their stable Source_ID; nothing else is touched.
    """
    wanted = {row["Source_ID"]: row["Work_Date"] for row in form_rows}
    updates = []
    for row_number, source_id, work_date in existing_records:
        target = wanted.get(source_id)
        if target and target != work_date and _normalize_date_string(work_date) != target:
            updates.append({"range": f"F{row_number}", "values": [[target]]})
    if updates:
        for chunk_start in range(0, len(updates), 500):
            all_ws.batch_update(updates[chunk_start:chunk_start + 500], value_input_option="USER_ENTERED")
    return len(updates)


def sync_all_activities(force=False):
    """Synchronize Forms, Work Tickets and technician downtime into ALL_ACTIVITIES.

    Existing source sheets are read-only. Only new deterministic Source_ID values are appended,
    so reruns do not create duplicates. A single batch append is used to limit API requests.
    A process-wide lock guarantees that two users (or the automation and a user)
    never synchronize at the same time, which previously could append duplicates.
    """
    state = _activity_sync_state()
    session_key = "_all_activities_sync_done"
    if st.session_state.get(session_key) and not force:
        return st.session_state.get("_all_activities_sync_result", {"status": "session_cached"})

    acquired = state["lock"].acquire(timeout=90)
    if not acquired:
        return state.get("last_result") or {"status": "busy", "errors": ["Synchronization already running."]}
    try:
        # Another session may have finished a sync while we waited for the lock.
        if force and not state.get("dirty") and time_module.time() - float(state.get("last_run", 0.0)) < 15:
            return state.get("last_result") or {"status": "fresh"}
        result = _sync_all_activities_locked()
        if result.get("status") == "ok":
            state["dirty"] = False
            state["last_run"] = time_module.time()
            state["last_result"] = result
            # Only a successful sync is remembered for the session; a failed one
            # is retried on the next request instead of being hidden.
            st.session_state[session_key] = True
            st.session_state["_all_activities_sync_result"] = result
        return result
    finally:
        state["lock"].release()


def _sync_all_activities_locked():
    result = {
        "status": "ok",
        "forms_added": 0,
        "app_added": 0,
        "downtime_added": 0,
        "errors": [],
        "forms_total": 0,
        "forms_skipped_rows": 0,
        "forms_skipped_examples": [],
        "forms_date_order": "dmy",
        "forms_dates_repaired": 0,
        "app_total": 0,
        "downtime_total": 0,
        "downtime_source_rows": 0,
        "downtime_ignored_rows": 0,
        "downtime_invalid_rows": 0,
        "downtime_ignored_names": [],
        "duplicates_skipped": 0,
        "all_total_before": 0,
        "all_total_after": 0,
    }
    try:
        all_ws = get_worksheet(ALL_ACTIVITIES_SHEET_ID, ALL_ACTIVITIES_SHEET_NAME)
        with fresh_reads():
            header = [str(x).strip() for x in all_ws.row_values(1)]
            if header[:len(ALL_ACTIVITY_COLUMNS)] != ALL_ACTIVITY_COLUMNS:
                # Keep the user-created sheet, but standardize the first row exactly once.
                all_ws.update("A1:N1", [ALL_ACTIVITY_COLUMNS])
            id_columns = all_ws.get("C:F")
        existing_records = []
        for row_number, row in enumerate(id_columns[1:], start=2):
            source_id = str(row[0]).strip() if row else ""
            if source_id:
                work_date = str(row[3]).strip() if len(row) > 3 else ""
                existing_records.append((row_number, source_id, work_date))
        existing_ids = {source_id for _, source_id, _ in existing_records}
        result["all_total_before"] = len(existing_records)
        technicians, tech_errors = load_technicians_master()
        result["errors"].extend(tech_errors or [])
        imported_at = datetime.now(ZoneInfo("Europe/Belgrade")).strftime("%d.%m.%Y %H:%M:%S")

        forms_df = _read_sheet_records_fresh(KPI_SHEET_ID, KPI_SHEET_NAME)
        form_rows, form_errors, form_info = normalize_forms_rows_detailed(forms_df, technicians, imported_at)
        result["errors"].extend(form_errors)
        result["forms_total"] = len(form_rows)
        result["forms_skipped_rows"] = form_info.get("skipped_rows", 0)
        result["forms_skipped_examples"] = form_info.get("skipped_examples", [])
        result["forms_date_order"] = form_info.get("date_order", "dmy")
        if result["forms_date_order"] == "mdy":
            result["forms_dates_repaired"] = _repair_form_dates(all_ws, form_rows, existing_records)

        migrate_work_ticket_ids()
        load_task_activity_data.clear()
        load_tasks_data.clear()
        with fresh_reads():
            app_df, app_errors = load_task_activity_data()
            result["errors"].extend(app_errors or [])
            # TASK_ACTIVITY intentionally stays compact; enrich it from TASKS for KPI process/category.
            tasks_df, task_errors = load_tasks_data()
        result["errors"].extend(task_errors or [])
        if not app_df.empty and not tasks_df.empty:
            tasks_by_id = {}
            legacy_task_map = {}
            for _, task in tasks_df.iterrows():
                task_id = str(task.get("Task_ID", "") or "").strip()
                details = {
                    "Process": str(task.get("Process", "")).strip(),
                    "Task_ID": task_id,
                }
                if task_id:
                    tasks_by_id[task_id] = details
                legacy_task_map.setdefault(_task_link_key(task), []).append(details)
            app_df = app_df.copy()
            process_values, task_ids = [], []
            for _, activity in app_df.iterrows():
                activity_task_id = str(activity.get("Task_ID", "") or "").strip()
                matched = tasks_by_id.get(activity_task_id, {})
                if not matched:
                    legacy_candidates = legacy_task_map.get(_task_link_key(activity), [])
                    matched = legacy_candidates[0] if len(legacy_candidates) == 1 else {}
                process_values.append(matched.get("Process", ""))
                task_ids.append(matched.get("Task_ID", activity_task_id))
            app_df["Process"] = process_values
            app_df["Task_ID"] = task_ids
        app_rows, normalize_errors = normalize_app_rows(app_df, technicians, imported_at)
        result["errors"].extend(normalize_errors)
        result["app_total"] = len(app_rows)

        # External downtime form is optional and read-only. If access has not yet
        # been granted, the other KPI sources still synchronize normally.
        downtime_rows = []
        try:
            downtime_df = _read_sheet_records_fresh(PROCESS_DOWNTIME_SHEET_ID, PROCESS_DOWNTIME_SHEET_NAME)
            downtime_rows, downtime_info = normalize_process_downtime_rows(
                downtime_df, technicians, imported_at
            )
            result["downtime_total"] = len(downtime_rows)
            result["downtime_source_rows"] = downtime_info.get("source_rows", 0)
            result["downtime_ignored_rows"] = downtime_info.get("ignored_rows", 0)
            result["downtime_invalid_rows"] = downtime_info.get("invalid_rows", 0)
            result["downtime_ignored_names"] = downtime_info.get("ignored_names", [])
            result["downtime_ambiguous_master_names"] = downtime_info.get("ambiguous_master_names", [])
            result["downtime_missing_technician_ids"] = downtime_info.get("missing_technician_ids", [])
            result["errors"].extend(downtime_info.get("errors", []))
        except Exception as downtime_exc:
            result["downtime_status"] = "unavailable"
            result["errors"].append(
                "Downtime source could not be loaded: "
                f"{type(downtime_exc).__name__}: {downtime_exc}"
            )

        def only_new(candidates):
            fresh = []
            for row in candidates:
                if row["Source_ID"] in existing_ids:
                    continue
                existing_ids.add(row["Source_ID"])  # also removes duplicates inside one batch
                fresh.append(row)
            return fresh

        new_form_rows = only_new(form_rows)
        new_app_rows = only_new(app_rows)
        new_downtime_rows = only_new(downtime_rows)
        rows = new_form_rows + new_app_rows + new_downtime_rows
        if rows:
            for chunk_start in range(0, len(rows), 2000):
                chunk = rows[chunk_start:chunk_start + 2000]
                all_ws.append_rows([_safe_row(r) for r in rows_to_matrix(chunk)], value_input_option="USER_ENTERED", table_range="A1")
        load_all_activities.clear()
        build_kpi_dataset.clear()
        result["forms_added"] = len(new_form_rows)
        result["app_added"] = len(new_app_rows)
        result["downtime_added"] = len(new_downtime_rows)
        result["total_added"] = len(rows)
        result["duplicates_skipped"] = max(
            result["forms_total"] + result["app_total"] + result["downtime_total"]
            - result["total_added"],
            0,
        )
        result["all_total_after"] = result["all_total_before"] + result["total_added"]
        result["synced_at"] = imported_at
        get_all_activities_status.clear()
    except gspread.exceptions.APIError as exc:
        result.update({"status": "google_api_error", "errors": [str(exc)]})
    except Exception as exc:
        result.update({"status": "error", "errors": [f"{type(exc).__name__}: {exc}"]})
    return result


def clear_all_activity_sync_state():
    st.session_state.pop("_all_activities_sync_done", None)
    st.session_state.pop("_all_activities_sync_result", None)
    load_all_activities.clear()
    build_kpi_dataset.clear()
    get_all_activities_status.clear()


def _find_header_col(headers, column_name):
    wanted = _norm_sheet_col(column_name)
    for i, h in enumerate(headers, start=1):
        if _norm_sheet_col(h) == wanted:
            return i
    return None


def _gs_safe_value(value):
    """Convert pandas/numpy/date values into JSON-serializable values for gspread."""
    if pd.api.types.is_scalar(value) and pd.isna(value):
        return ""

    original_value = value
    try:
        if hasattr(value, "item") and not isinstance(value, (str, bytes)):
            value = value.item()
    except (TypeError, ValueError, AttributeError):
        value = original_value

    if isinstance(value, (pd.Timestamp, datetime)):
        return value.strftime("%d.%m.%Y %H:%M:%S")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, float):
        if not math.isfinite(value):
            return ""
        return round(float(value), 6)
    if isinstance(value, int):
        return int(value)
    if isinstance(value, str):
        return _sheet_safe_text(value)
    return value


_NUMBER_TEXT_RE = re.compile(r"^[+-]?\d+(?:[.,]\d+)?$")


def _sheet_safe_text(text):
    """Stop Google Sheets from treating free text as a formula.

    With USER_ENTERED, a task title such as "-podesiti senzor", "+5 min" or
    "=OK" is evaluated as a formula and saved as #ERROR!, so the entry looked
    lost. Such text gets a leading apostrophe, which Sheets hides.
    """
    if not text:
        return text
    if text[0] in "=+-@" and not _NUMBER_TEXT_RE.match(text.strip()):
        return "'" + text
    return text


def _safe_row(values):
    """Apply :func:`_gs_safe_value` to every cell of a row."""
    return [_gs_safe_value(value) for value in values]


def _append_dict_to_sheet(sheet_name, row_dict, required_columns):
    ws = _get_kpi_worksheet(sheet_name)
    headers = _ensure_sheet_headers(ws, required_columns)
    mapping = _canonical_header_map(headers, required_columns)
    by_norm = {_norm_sheet_col(k): v for k, v in row_dict.items()}
    row = []
    for index, header in enumerate(headers):
        name = mapping.get(index, header)
        value = row_dict.get(name, by_norm.get(_norm_sheet_col(header), ""))
        row.append(_gs_safe_value(value))
    # table_range="A1" anchors the append to column A; without it Google can
    # detect a different "table" and place the row in shifted columns.
    ws.append_row(row, value_input_option="USER_ENTERED", table_range="A1")
    if sheet_name == TASK_ACTIVITY_SHEET_NAME:
        clear_all_activity_sync_state()
        mark_activity_sync_needed()


def _new_task_id():
    return f"TASK-{uuid.uuid4().hex}"


def _new_activity_id():
    return f"ACT-{uuid.uuid4().hex}"


def _task_link_key(record):
    technician_id = str(record.get("Assigned_Technician_ID", "") or "").strip().upper()
    technician_name = _normalize_name_key(record.get("Assigned_To", ""))
    person_key = f"ID:{technician_id}" if technician_id else f"NAME:{technician_name}"
    title_key = str(record.get("Task_Title", "") or "").strip().casefold()
    return person_key, title_key


def _live_sheet_records(sheet_name, required_columns):
    """Read a mutation target live; cached row numbers are never trusted here."""
    ws = _get_kpi_worksheet(sheet_name)
    with fresh_reads():
        values = ws.get_all_values()
    headers = _ensure_sheet_headers(ws, required_columns, header_row=values[0] if values else [])
    mapping = _canonical_header_map(headers, required_columns)
    records = []
    for row_number, row in enumerate(values[1:], start=2):
        if not any(str(cell).strip() for cell in row):
            continue
        record = {name: (row[index] if index < len(row) else "") for index, name in mapping.items()}
        for col in required_columns:
            record.setdefault(col, "")
        record["_row"] = row_number
        records.append(record)
    return ws, headers, records


@st.cache_resource
def _ticket_migration_state():
    return {"lock": threading.Lock(), "last_run": 0.0, "result": {}}


def migrate_work_ticket_ids():
    """Add stable IDs to legacy tasks/activities without guessing ambiguous links.

    Runs at most once every 10 minutes for the whole server (previously two
    full live reads for every user session) and never twice at the same time.
    """
    if st.session_state.get("_work_ticket_id_migration_done"):
        return st.session_state.get("_work_ticket_id_migration_result", {})
    state = _ticket_migration_state()
    with state["lock"]:
        if time_module.time() - state["last_run"] < 600 and state["result"]:
            st.session_state["_work_ticket_id_migration_done"] = True
            st.session_state["_work_ticket_id_migration_result"] = state["result"]
            return state["result"]
        result = _migrate_work_ticket_ids_locked()
        state["last_run"] = time_module.time()
        state["result"] = result
        return result


def _migrate_work_ticket_ids_locked():
    task_ws, task_headers, tasks = _live_sheet_records(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS)
    task_id_col = _find_header_col(task_headers, "Task_ID")
    task_updates = []
    seen_task_ids = set()
    task_ids_by_link = {}
    for task in tasks:
        task_id = str(task.get("Task_ID", "") or "").strip()
        if not task_id or task_id in seen_task_ids:
            task_id = _new_task_id()
            task["Task_ID"] = task_id
            task_updates.append({
                "range": f"{_column_number_to_letter(task_id_col)}{task['_row']}",
                "values": [[task_id]],
            })
        seen_task_ids.add(task_id)
        task_ids_by_link.setdefault(_task_link_key(task), []).append(task_id)
    if task_updates:
        task_ws.batch_update(task_updates, value_input_option="RAW")

    activity_ws, activity_headers, activities = _live_sheet_records(
        TASK_ACTIVITY_SHEET_NAME, TASK_ACTIVITY_REQUIRED_COLUMNS
    )
    activity_id_col = _find_header_col(activity_headers, "Activity_ID")
    activity_task_id_col = _find_header_col(activity_headers, "Task_ID")
    activity_updates = []
    seen_activity_ids = set()
    ambiguous_links = 0
    linked_legacy = 0
    for activity in activities:
        activity_id = str(activity.get("Activity_ID", "") or "").strip()
        if not activity_id or activity_id in seen_activity_ids:
            activity_id = _new_activity_id()
            activity["Activity_ID"] = activity_id
            activity_updates.append({
                "range": f"{_column_number_to_letter(activity_id_col)}{activity['_row']}",
                "values": [[activity_id]],
            })
        seen_activity_ids.add(activity_id)

        if not str(activity.get("Task_ID", "") or "").strip():
            candidates = task_ids_by_link.get(_task_link_key(activity), [])
            if len(candidates) == 1:
                activity["Task_ID"] = candidates[0]
                linked_legacy += 1
                activity_updates.append({
                    "range": f"{_column_number_to_letter(activity_task_id_col)}{activity['_row']}",
                    "values": [[candidates[0]]],
                })
            elif len(candidates) > 1:
                ambiguous_links += 1
    if activity_updates:
        activity_ws.batch_update(activity_updates, value_input_option="RAW")

    if task_updates or activity_updates:
        clear_work_ticket_cache()
        clear_all_activity_sync_state()
    result = {
        "task_ids_added": len(task_updates),
        "activity_cells_updated": len(activity_updates),
        "legacy_activities_linked": linked_legacy,
        "ambiguous_legacy_activities": ambiguous_links,
    }
    st.session_state["_work_ticket_id_migration_done"] = True
    st.session_state["_work_ticket_id_migration_result"] = result
    return result



# =====================================================
# EMAIL NOTIFICATION MODULE
# =====================================================

EMAIL_LOG_COLUMNS = [
    "Timestamp", "Email_Type", "Recipient", "Subject", "Status", "Related_ID", "Error_Message"
]


def _get_secret_value(*keys, default=""):
    """Read Streamlit secrets from either root keys or [email]/[smtp] sections."""
    try:
        for key in keys:
            if isinstance(key, tuple) and len(key) == 2:
                section, item = key
                if section in st.secrets and item in st.secrets[section]:
                    return st.secrets[section][item]
            elif key in st.secrets:
                return st.secrets[key]
    except Exception:
        return default
    return default


def _email_settings():
    # Supports both old and new secret names so existing Streamlit secrets do not break.
    host = _get_secret_value(
        ("email", "SMTP_HOST"), ("email", "SMTP_SERVER"),
        ("smtp", "host"), ("smtp", "server"),
        "SMTP_HOST", "SMTP_SERVER", default=""
    )
    port = int(_get_secret_value(("email", "SMTP_PORT"), ("smtp", "port"), "SMTP_PORT", default=587) or 587)
    username = _get_secret_value(
        ("email", "SMTP_USER"), ("email", "SMTP_USERNAME"),
        ("smtp", "username"), ("smtp", "user"),
        "SMTP_USER", "SMTP_USERNAME", default=""
    )
    password = _get_secret_value(("email", "SMTP_PASSWORD"), ("smtp", "password"), "SMTP_PASSWORD", default="")
    sender = _get_secret_value(
        ("email", "EMAIL_SENDER"), ("email", "FROM_EMAIL"),
        ("smtp", "sender"), ("smtp", "from_email"),
        "EMAIL_SENDER", "FROM_EMAIL", default=username
    )
    sender_name = _get_secret_value(("email", "EMAIL_SENDER_NAME"), "EMAIL_SENDER_NAME", default="Lianbo Project Performance Hub")
    enabled = _yes_value(_get_secret_value(("email", "EMAIL_ENABLED"), "EMAIL_ENABLED", default="YES"))
    return {"host": host, "port": port, "username": username, "password": password, "sender": sender, "sender_name": sender_name, "enabled": enabled}


def _ensure_email_log_sheet():
    """Cached EMAIL_LOG handle; header check reads only row 1 (not the whole log)."""
    return _get_or_create_worksheet(KPI_SHEET_ID, EMAIL_LOG_SHEET_NAME, EMAIL_LOG_COLUMNS)


def _log_email_event(email_type, recipient, subject, status, related_id="", error_message=""):
    try:
        row = {
            "Timestamp": datetime.now().strftime("%d.%m.%Y %H:%M:%S"),
            "Email_Type": email_type,
            "Recipient": recipient,
            "Subject": subject,
            "Status": status,
            "Related_ID": related_id,
            "Error_Message": error_message,
        }
        ws = _ensure_email_log_sheet()
        # RAW keeps Related_ID (for example "23.10.2026") as text, so the
        # duplicate-alert check can match it regardless of the sheet locale.
        ws.append_row([_gs_safe_value(row.get(h, "")) for h in EMAIL_LOG_COLUMNS], value_input_option="RAW", table_range="A1")
    except Exception as exc:
        st.session_state["_email_log_error"] = f"{type(exc).__name__}: {exc}"


def get_notification_recipients(notification_column, include_names=False):
    """Return active recipients from Technicians plus per-user notification settings."""
    recipients = []
    tech_df, _ = load_technicians_master()
    if not tech_df.empty and notification_column in tech_df.columns:
        mask = tech_df["Active"].apply(_yes_value) & tech_df[notification_column].apply(_yes_value)
        rows = tech_df[mask].copy()
        for _, row in rows.iterrows():
            email = str(row.get("Email", "") or "").strip()
            if email:
                recipients.append({"Technician_Name": str(row.get("Technician_Name", "") or "").strip(), "Email": email})

    try:
        users_df, _ = load_admin_users_data()
        if not users_df.empty and notification_column in users_df.columns:
            mask = users_df["Active"].apply(_yes_value) & users_df[notification_column].apply(_yes_value)
            for _, row in users_df[mask].iterrows():
                email = str(row.get("Email", "") or "").strip()
                if email:
                    recipients.append({"Technician_Name": str(row.get("Full_Name", "") or "").strip(), "Email": email})
    except Exception as exc:
        st.session_state["_notification_recipient_warning"] = f"{type(exc).__name__}: {exc}"

    if not recipients:
        return []
    rows = pd.DataFrame(recipients).drop_duplicates(subset=["Email"])
    if include_names:
        return rows[["Technician_Name", "Email"]].to_dict("records")
    return sorted(rows["Email"].tolist())


def recipient_accepts_notification(email, notification_column):
    """Respect explicit per-user opt-out while preserving legacy direct task e-mails."""
    wanted = str(email or "").strip().casefold()
    if not wanted:
        return False
    try:
        users_df, _ = load_admin_users_data()
        if not users_df.empty and notification_column in users_df.columns:
            matches = users_df[
                users_df["Email"].astype(str).str.strip().str.casefold().eq(wanted)
                & users_df["Active"].apply(_yes_value)
            ]
            if not matches.empty:
                override = _parse_user_override(matches.iloc[0].get(notification_column, ""))
                if override is not None:
                    return override
        tech_df, _ = load_technicians_master()
        if not tech_df.empty and notification_column in tech_df.columns:
            matches = tech_df[
                tech_df["Email"].astype(str).str.strip().str.casefold().eq(wanted)
                & tech_df["Active"].apply(_yes_value)
            ]
            if not matches.empty:
                return _yes_value(matches.iloc[0].get(notification_column, "YES"))
    except Exception as exc:
        st.session_state["_notification_preference_warning"] = f"{type(exc).__name__}: {exc}"
        return False
    return True


def get_email_service():
    from email_service import EmailService

    kwargs = dict(
        get_client_func=get_client,
        sheet_id=KPI_SHEET_ID,
        log_sheet_name=EMAIL_LOG_SHEET_NAME,
        log_columns=EMAIL_LOG_COLUMNS,
    )
    try:
        return EmailService(log_worksheet_func=_ensure_email_log_sheet, **kwargs)
    except TypeError:
        # Older email_service.py still in the repository.
        return EmailService(**kwargs)


def send_email_notification(email_type, recipients, subject, body, related_id=""):
    """Central notification entry point used by all modules.

    Actual SMTP handling and EMAIL_LOG writing are isolated in email_service.py.
    This keeps Work Tickets, BN, KPI and future modules on one shared e-mail service.
    """
    return get_email_service().send_email(email_type, recipients, subject, body, related_id)


def send_task_created_email(task_row):
    recipient = str(task_row.get("Assigned_Email", "") or "").strip()
    if not recipient:
        email_map, _ = _get_technician_email_map()
        recipient = email_map.get(str(task_row.get("Assigned_To", "") or "").strip(), "")
    if not recipient:
        return {"sent": 0, "failed": 0, "skipped": "Assigned email missing"}
    if not recipient_accepts_notification(recipient, "Receive_Task_Email"):
        return {"sent": 0, "failed": 0, "skipped": "Task e-mail disabled for recipient"}
    subject = f"New task assigned: {task_row.get('Task_Title', '')}"
    body = (
        "A new task has been assigned to you.\n\n"
        f"Assigned to: {task_row.get('Assigned_To', '')}\n"
        f"Process: {task_row.get('Process', '')}\n"
        f"Task: {task_row.get('Task_Title', '')}\n"
        f"Priority: {task_row.get('Task_Priority', task_row.get('Task_Duration', ''))}\n"
        f"Status: {task_row.get('Status', '')}\n\n"
        "Please update the task status/activity in Lianbo Project Performance Hub."
    )
    return send_email_notification("TASK_CREATED", [recipient], subject, body, str(task_row.get("Task_Title", "")))




def send_task_completed_email(task_row, completed_by="", completed_at="", duration_min=""):
    """Notify creator and assignee only for a delegated task.

    A technician who created a task for himself/herself does not receive a redundant
    completion message. For a delegated task, both the creator and assignee are notified.
    """
    assigned_email = str(task_row.get("Assigned_Email", "") or "").strip().lower()
    created_email = str(task_row.get("Created_By_Email", "") or "").strip().lower()
    assigned_name = str(task_row.get("Assigned_To", "") or "").strip()
    created_name = str(task_row.get("Created_By", "") or "").strip()

    is_self_created = False
    if assigned_email and created_email:
        is_self_created = assigned_email == created_email
    elif assigned_name and created_name:
        is_self_created = _normalize_name_key(assigned_name) == _normalize_name_key(created_name)

    if is_self_created:
        return {"sent": 0, "failed": 0, "skipped": "Self-created task; completion e-mail suppressed", "errors": []}

    recipients = list(dict.fromkeys([
        r for r in [created_email, assigned_email]
        if r and recipient_accepts_notification(r, "Receive_Task_Email")
    ]))
    if not recipients:
        return {"sent": 0, "failed": 0, "skipped": "Completion recipients missing", "errors": []}

    subject = f"Task completed: {task_row.get('Task_Title', '')}"
    body = (
        "Task has been completed.\n\n"
        f"Task: {task_row.get('Task_Title', '')}\n"
        f"Process: {task_row.get('Process', '')}\n"
        f"Assigned to: {task_row.get('Assigned_To', '')}\n"
        f"Completed by: {completed_by or task_row.get('Closed_By', '')}\n"
        f"Completed at: {completed_at or task_row.get('Closed_At', '')}\n"
        f"Duration: {duration_min or task_row.get('Calculated_Duration', '')} min\n\n"
        "This is an automatic notification from Lianbo Project Performance Hub."
    )
    return send_email_notification("TASK_COMPLETED", recipients, subject, body, str(task_row.get("Task_Title", "")))


def _current_user_display_name():
    user = _session_user()
    return str(user.get("full_name") or user.get("username") or "").strip()


def _current_user_email():
    return str(_session_user().get("email", "") or "").strip()

def send_missing_time_email(missing_technicians, alert_day):
    """Send missing-time e-mail to each missing technician and responsible users.

    Recipients:
    - The technician's own e-mail from Technicians sheet.
    - All active users/technicians with Receive_Missing_Time_Email = YES.
    """
    if is_weekend_day(alert_day):
        return {"sent": 0, "failed": 0, "skipped": "Weekend"}

    supervisor_recipients = get_notification_recipients("Receive_Missing_Time_Email")
    day_txt = pd.to_datetime(alert_day).strftime("%d.%m.%Y")
    names = [str(x).strip() for x in missing_technicians if str(x).strip()]

    tech_df, _ = load_technicians_master()
    technician_recipients = []
    if not tech_df.empty:
        missing_set = set(names)
        for _, row in tech_df.iterrows():
            name = str(row.get("Technician_Name", "")).strip()
            email = str(row.get("Email", "")).strip()
            if name in missing_set and email and _yes_value(row.get("Active", "YES")):
                technician_recipients.append(email)

    recipients = list(dict.fromkeys([
        r for r in technician_recipients + supervisor_recipients
        if str(r).strip() and recipient_accepts_notification(r, "Receive_Missing_Time_Email")
    ]))
    if not recipients:
        return {"sent": 0, "failed": 0, "skipped": "No recipients"}

    subject = f"Missing work time alert: {day_txt}"
    body = (
        f"Missing work time / activity entry detected for {day_txt}.\n\n"
        "Technicians without entry:\n"
        + "\n".join([f"- {name}" for name in names])
        + "\n\nIf this absence is justified, admin should add a note in MISSING_WORK_TIME sheet."
    )
    return send_email_notification("MISSING_TIME", recipients, subject, body, day_txt)



def _canonicalize_bn_headers(df, expected_headers):
    """Map Google Sheet headers case-insensitively to canonical BN column names."""
    df = clean_columns(df)
    if df.empty and len(df.columns) == 0:
        return pd.DataFrame(columns=expected_headers)

    def header_key(value):
        return re.sub(r"[^a-z0-9]+", "", str(value or "").strip().lower())

    aliases = {
        "machineid": "Machine_ID",
        "project": "Project",
        "machine": "Machine",
        "active": "Active",
        "bnid": "BN_ID",
        "source": "Source",
        "sourceid": "Source_ID",
        "date": "Date",
        "bntime": "BN_Time",
        "station": "Station",
        "enteredby": "Entered_By",
        "enteredbyusername": "Entered_By_Username",
        "enteredbyemail": "Entered_By_Email",
        "createdat": "Created_At",
        "updatedat": "Updated_At",
    }

    rename_map = {}
    for column in df.columns:
        canonical = aliases.get(header_key(column))
        if canonical:
            rename_map[column] = canonical

    df = df.rename(columns=rename_map)

    for column in expected_headers:
        if column not in df.columns:
            df[column] = ""

    return df[expected_headers].copy()


@st.cache_data(ttl=60)
def load_bn_machines():
    ws = get_worksheet(BN_DATABASE_SHEET_ID, BN_MACHINES_SHEET_NAME)
    raw_df = pd.DataFrame(ws.get_all_records())
    df = _canonicalize_bn_headers(
        raw_df,
        ["Machine_ID", "Project", "Machine", "Active"],
    )

    # Normalize whitespace and active values without changing stored data.
    for column in ["Machine_ID", "Project", "Machine", "Active"]:
        df[column] = df[column].fillna("").astype(str).str.strip()

    return df

@st.cache_data(ttl=60)
def load_bn_records():
    ws = get_worksheet(BN_DATABASE_SHEET_ID, BN_RECORDS_SHEET_NAME)
    return _bn_values_to_frame(ws.get_all_values())


def _bn_values_to_frame(vals):
    """BN_RECORDS values -> frame; index i is sheet row i + 2 (blank rows kept)."""
    if not vals:
        return pd.DataFrame(columns=BN_RECORD_COLUMNS)
    headers = [str(x).strip() for x in vals[0]]
    width = len(headers)
    rows = [list(row[:width]) + [""] * max(0, width - len(row)) for row in vals[1:]]
    raw_df = pd.DataFrame(rows, columns=headers)
    raw_df = raw_df.loc[:, [bool(str(c).strip()) for c in raw_df.columns]]
    raw_df = raw_df.loc[:, ~raw_df.columns.duplicated()]
    return _canonicalize_bn_headers(raw_df, BN_RECORD_COLUMNS)

def _bn_norm(v):
    return re.sub(r"[^a-z0-9]+", "", unicodedata.normalize("NFKD", str(v or "")).encode("ascii","ignore").decode().lower())

def _bn_machine_lookup(master):
    return {(_bn_norm(r.Project),_bn_norm(r.Machine)):str(r.Machine_ID).strip() for r in master.itertuples()}

def _bn_id(prefix,*parts):
    import hashlib
    return prefix+"-"+hashlib.sha1("|".join(str(x) for x in parts).encode()).hexdigest()[:20]

def _bn_clear_cache():
    load_bn_machines.clear(); load_bn_records.clear()

@st.cache_resource
def _bn_sync_lock():
    return threading.Lock()


def _load_bn_records_fresh():
    ws = get_worksheet(BN_DATABASE_SHEET_ID, BN_RECORDS_SHEET_NAME)
    with fresh_reads():
        vals = ws.get_all_values()
    return ws, _bn_values_to_frame(vals)


def sync_bn_forms_to_records():
    """Import new BN Google Forms responses; never twice, never with swapped dates."""
    lock = _bn_sync_lock()
    if not lock.acquire(timeout=60):
        return {"imported": 0, "status": "busy"}
    try:
        master=load_bn_machines(); lookup=_bn_machine_lookup(master)
        bn_form_ws = get_worksheet(BOTTLENECK_SHEET_ID, BOTTLENECK_SHEET_NAME)
        with fresh_reads():
            raw = pd.DataFrame(bn_form_ws.get_all_records())
        form, missing=prepare_bottleneck_data(raw)
        if missing: return {"imported":0,"missing_columns":missing}
        ws, existing = _load_bn_records_fresh()
        existing_ids=set(existing["Source_ID"].astype(str)) if not existing.empty else set()
        existing_dates = {}
        if not existing.empty:
            for idx, rec in existing.iterrows():
                sid_value = str(rec.get("Source_ID", "")).strip()
                if sid_value:
                    existing_dates[sid_value] = (int(idx) + 2, str(rec.get("Date", "")).strip())
        now=datetime.now(ZoneInfo("Europe/Belgrade")).strftime("%d.%m.%Y %H:%M:%S")
        rows=[]; unmapped=[]; repairs=[]
        for i,r in form.iterrows():
            mid=lookup.get((_bn_norm(r["Project"]),_bn_norm(r["Machine"])),"")
            if not mid:
                unmapped.append(f'{r["Project"]} / {r["Machine"]}'); continue
            day=pd.Timestamp(r["Date"]).strftime("%d.%m.%Y")
            legacy = r.get("Legacy_Date")
            legacy_day = pd.Timestamp(legacy).strftime("%d.%m.%Y") if pd.notna(legacy) else ""
            sid=_bn_id("FORM",r.get("Timestamp",""),legacy_day,mid,r["BN_sec"],i)
            if sid in existing_ids:
                row_number, stored = existing_dates.get(sid, (None, ""))
                if row_number and _normalize_date_string(stored) != day:
                    repairs.append({"range": f"D{row_number}", "values": [[day]]})
                continue
            existing_ids.add(sid)
            rows.append([_bn_id("BN",sid),"FORM",sid,day,mid,r["Project"],r["Machine"],float(r["BN_sec"]),str(r.get("Station","")).strip(),"Google Forms","","",now,now])
        if repairs:
            ws.batch_update(repairs, value_input_option="USER_ENTERED")
        if rows:
            ws.append_rows([_safe_row(r) for r in rows],value_input_option="USER_ENTERED",table_range="A1")
        if rows or repairs:
            _bn_clear_cache()
        return {"imported":len(rows),"dates_repaired":len(repairs),"unmapped":sorted(set(unmapped))}
    finally:
        lock.release()

def maybe_sync_bn_forms(force=False):
    """Synchronize BN Forms at most once every 30 minutes per active session."""
    now = datetime.now(ZoneInfo("Europe/Belgrade"))
    last = st.session_state.get("_bn_forms_sync_at")

    should_run = force or not last
    if last and not force:
        try:
            should_run = (now - datetime.fromisoformat(last)).total_seconds() >= 1800
        except Exception:
            should_run = True

    if should_run:
        result = sync_bn_forms_to_records()
        st.session_state["_bn_forms_sync_result"] = result
        st.session_state["_bn_forms_sync_at"] = now.isoformat()

    return st.session_state.get("_bn_forms_sync_result", {"imported": 0})


def _bn_previous(machine_id, selected_date, exact_yesterday=False):
    df=load_bn_records()
    if df.empty: return None
    d=df.copy(); d["_date"]=parse_mixed_datetime_series(d["Date"])
    target=pd.Timestamp(selected_date).normalize()
    d=d[d["Machine_ID"].astype(str).eq(str(machine_id))]
    if exact_yesterday:
        d=d[d["_date"].dt.normalize().eq(target-pd.Timedelta(days=1))]
    else:
        d=d[d["_date"].dt.normalize().lt(target)]
    if d.empty:return None
    return d.sort_values(["_date","Updated_At"]).iloc[-1]

def save_bn_record(entry, update_existing=False):
    # Live read: the duplicate check and the row number must reflect the sheet
    # right now (another user or the Forms import may have just added rows).
    ws, df = _load_bn_records_fresh()
    day=pd.Timestamp(entry["Date"]).strftime("%d.%m.%Y")
    if not df.empty:
        # Compare real dates, not text: Sheets may display 05.06.2026 as 5.6.2026.
        record_days = parse_mixed_datetime_series(df["Date"]).dt.normalize()
        mask = record_days.eq(pd.Timestamp(entry["Date"]).normalize()) & df["Machine_ID"].astype(str).str.strip().eq(str(entry["Machine_ID"]).strip())
    else:
        mask = pd.Series(dtype=bool)
    now=datetime.now(ZoneInfo("Europe/Belgrade")).strftime("%d.%m.%Y %H:%M:%S")
    if not df.empty and mask.any():
        if not update_existing:return {"status":"duplicate"}
        idx=df[mask].index[-1]; rownum=int(idx)+2
        created=str(df.loc[idx,"Created_At"] or now)
        values=[str(df.loc[idx,"BN_ID"]),"APP",str(df.loc[idx,"Source_ID"] or _bn_id("APP",day,entry["Machine_ID"])),day,entry["Machine_ID"],entry["Project"],entry["Machine"],entry["BN_Time"],entry.get("Station",""),entry["Entered_By"],entry["Entered_By_Username"],entry["Entered_By_Email"],created,now]
        ws.update(f"A{rownum}:N{rownum}",[_safe_row(values)],value_input_option="USER_ENTERED")
        status="updated"
    else:
        sid=_bn_id("APP",day,entry["Machine_ID"])
        values=[_bn_id("BN",sid),"APP",sid,day,entry["Machine_ID"],entry["Project"],entry["Machine"],entry["BN_Time"],entry.get("Station",""),entry["Entered_By"],entry["Entered_By_Username"],entry["Entered_By_Email"],now,now]
        ws.append_row(_safe_row(values),value_input_option="USER_ENTERED",table_range="A1"); status="created"
    _bn_clear_cache()
    # Deviation e-mails are intentionally batched. The automatic scheduler sends
    # one summary 15 minutes after the latest BN entry, rather than one e-mail
    # for every saved machine.
    return {"status":status}

def add_bn_machine(project,machine,active="YES"):
    master=load_bn_machines(); key=(_bn_norm(project),_bn_norm(machine))
    if key in _bn_machine_lookup(master): return {"status":"exists"}
    nums=[]
    for x in master["Machine_ID"].astype(str):
        m=re.search(r"(\d+)$",x)
        if m: nums.append(int(m.group(1)))
    mid=f"BN-M-{max(nums+[0])+1:04d}"
    get_worksheet(BN_DATABASE_SHEET_ID, BN_MACHINES_SHEET_NAME).append_row(_safe_row([mid,project,machine,active]),value_input_option="USER_ENTERED",table_range="A1")
    _bn_clear_cache(); return {"status":"created","Machine_ID":mid}

def prepare_bn_records_data():
    df=load_bn_records()
    if df.empty:return pd.DataFrame()
    out=pd.DataFrame({"Timestamp":df["Created_At"],"Date":parse_mixed_datetime_series(df["Date"]),"Project":df["Project"],"Machine":df["Machine"],"BN_sec":pd.to_numeric(df["BN_Time"],errors="coerce"),"Station":df["Station"],"Entered_By":df["Entered_By"]})
    return out.dropna(subset=["Date","Project","Machine","BN_sec"])

def send_bn_change_email(change_info):
    recipients = get_notification_recipients("Receive_BN_Email")
    old_bn = normalize_float_value(change_info.get("Old_BN", 0), 0)
    new_bn = normalize_float_value(change_info.get("New_BN", 0), 0)
    diff = new_bn - old_bn
    diff_pct = (diff / old_bn * 100) if old_bn else 0
    subject = f"BN changed: {change_info.get('Project', '')} / {change_info.get('Machine', '')}"
    body = (
        "Existing BN / CT value has been changed.\n\n"
        f"Date: {change_info.get('Date', '')}\n"
        f"Project: {change_info.get('Project', '')}\n"
        f"Process: {change_info.get('Process', '')}\n"
        f"Machine: {change_info.get('Machine', '')}\n"
        f"Old BN: {old_bn:g} sec\n"
        f"New BN: {new_bn:g} sec\n"
        f"Difference: {diff:+.2f} sec / {diff_pct:+.2f}%\n"
        f"Changed by: {change_info.get('Changed_By', '')}\n"
        f"Changed at: {datetime.now().strftime('%d.%m.%Y %H:%M:%S')}\n"
    )
    related_id = f"{change_info.get('Date','')}|{change_info.get('Project','')}|{change_info.get('Process','')}|{change_info.get('Machine','')}"
    return send_email_notification("BN_CHANGED", recipients, subject, body, related_id)



def _parse_bn_datetime(value):
    return parse_mixed_datetime(value)


def send_bn_deviation_batch_email(changes, alert_day, latest_entry_at):
    recipients = get_notification_recipients("Receive_BN_Email")
    if not recipients:
        return {"sent": 0, "failed": 0, "skipped": "No BN recipients", "errors": []}

    day_txt = pd.Timestamp(alert_day).strftime("%d.%m.%Y")
    lines = []
    for change in changes:
        diff = float(change["New_BN"]) - float(change["Old_BN"])
        lines.append(
            f"- {change['Project']} / {change['Machine']} / {change.get('Station','')} | "
            f"Yesterday: {float(change['Old_BN']):g} s | Today: {float(change['New_BN']):g} s | "
            f"Difference: {diff:+.2f} s | Entered by: {change.get('Changed_By','')}"
        )

    subject = f"BN deviation summary: {day_txt}"
    body = (
        f"BN values with a deviation greater than +/- {BN_DEVIATION_LIMIT_SEC:g} seconds "
        f"compared with yesterday are listed below.\n\n"
        + "\n".join(lines)
        + f"\n\nLatest BN entry: {latest_entry_at.strftime('%d.%m.%Y %H:%M:%S')}"
        + "\nThis summary was generated 15 minutes after the latest BN entry."
    )
    related_id = f"{day_txt}|{latest_entry_at.strftime('%Y%m%d%H%M%S')}"
    return send_email_notification("BN_DEVIATION_BATCH", recipients, subject, body, related_id)


def run_bn_deviation_batch_check(force=False):
    """Send one BN deviation summary 15 minutes after the latest today's entry."""
    now = datetime.now(ZoneInfo("Europe/Belgrade"))
    today = pd.Timestamp(now.date())
    if today.weekday() >= 5:
        return {"status": "weekend"}

    try:
        records = load_bn_records()
    except Exception as exc:
        return {"status": "load_error", "error": str(exc)}
    if records.empty:
        return {"status": "no_records"}

    work = records.copy()
    work["_date"] = parse_mixed_datetime_series(work["Date"]).dt.normalize()
    work["_updated"] = work["Updated_At"].apply(_parse_bn_datetime)
    work["_created"] = work["Created_At"].apply(_parse_bn_datetime)
    work["_event_at"] = work["_updated"].fillna(work["_created"])
    today_rows = work[work["_date"].eq(today)].copy()
    if today_rows.empty:
        return {"status": "no_today_records"}

    latest_entry_at = today_rows["_event_at"].max()
    if pd.isna(latest_entry_at):
        return {"status": "missing_timestamp"}
    latest_entry_at = latest_entry_at.to_pydatetime()
    if latest_entry_at.tzinfo is None:
        latest_entry_at = latest_entry_at.replace(tzinfo=ZoneInfo("Europe/Belgrade"))

    elapsed = (now - latest_entry_at).total_seconds()
    if not force and elapsed < 15 * 60:
        return {"status": "waiting", "seconds_remaining": int(15 * 60 - elapsed)}

    related_id = f"{today.strftime('%d.%m.%Y')}|{latest_entry_at.strftime('%Y%m%d%H%M%S')}"
    already = _email_log_has_success("BN_DEVIATION_BATCH", related_id)
    if already is None:
        return {"status": "email_log_unavailable"}
    if already:
        return {"status": "already_sent", "related_id": related_id}

    changes = []
    for _, row in today_rows.iterrows():
        previous = _bn_previous(row.get("Machine_ID", ""), today, exact_yesterday=True)
        if previous is None:
            continue
        old_bn = normalize_float_value(previous.get("BN_Time", 0), 0)
        new_bn = normalize_float_value(row.get("BN_Time", 0), 0)
        if abs(new_bn - old_bn) > BN_DEVIATION_LIMIT_SEC:
            changes.append({
                "Project": str(row.get("Project", "")).strip(),
                "Machine": str(row.get("Machine", "")).strip(),
                "Station": str(row.get("Station", "")).strip(),
                "Old_BN": old_bn,
                "New_BN": new_bn,
                "Changed_By": str(row.get("Entered_By", "")).strip(),
            })

    if not changes:
        return {"status": "no_deviations", "date": today.strftime("%d.%m.%Y")}

    result = send_bn_deviation_batch_email(changes, today, latest_entry_at)
    return {
        "status": "sent" if result.get("sent", 0) else "not_sent",
        "date": today.strftime("%d.%m.%Y"),
        "changes": len(changes),
        "email": result,
    }


def send_task_reminder_email(open_tasks_df, alert_day):
    if open_tasks_df is None or open_tasks_df.empty:
        return {"sent": 0, "failed": 0, "skipped": "No open tasks"}
    recipients = get_notification_recipients("Receive_Task_Reminder")
    day_txt = pd.Timestamp(alert_day).strftime("%d.%m.%Y")
    subject = f"Open task reminder: {day_txt}"
    lines = []
    for _, row in open_tasks_df.iterrows():
        lines.append(
            f"- {row.get('Assigned_To','')} | {row.get('Task_Title','')} | "
            f"{row.get('Status','')} | Priority: {row.get('Task_Priority','')}"
        )
    body = (
        f"Open tasks requiring attention on {day_txt}:\n\n"
        + "\n".join(lines)
        + "\n\nPlease update or close these tasks in Lianbo Project Performance Hub."
    )
    return send_email_notification("TASK_REMINDER", recipients, subject, body, day_txt)



def _email_log_has_success(email_type, related_id):
    """Return True when EMAIL_LOG already contains a successful event for this key.

    Returns None when the log cannot be read. Callers then skip sending in this
    round; previously a read error returned False and the same alert was sent
    again on every automation run.
    """
    try:
        ws = _ensure_email_log_sheet()
        with fresh_reads():
            values = ws.get_all_values()
    except Exception:
        return None
    if not values:
        return False
    mapping = _canonical_header_map(values[0], EMAIL_LOG_COLUMNS)
    index_of = {name: index for index, name in mapping.items()}
    type_i, status_i, related_i = index_of.get("Email_Type"), index_of.get("Status"), index_of.get("Related_ID")
    if type_i is None or status_i is None or related_i is None:
        return False
    wanted_type = str(email_type).strip().upper()
    wanted_id = str(related_id).strip()
    wanted_date = _normalize_date_string(wanted_id) if re.fullmatch(r"[\d./\- ]+", wanted_id) else ""
    for row in values[1:]:
        def cell(i):
            return str(row[i]).strip() if i < len(row) else ""
        if cell(type_i).upper() != wanted_type or cell(status_i).upper() not in {"SENT", "SUCCESS", "OK"}:
            continue
        stored = cell(related_i)
        if stored == wanted_id:
            return True
        if wanted_date and _normalize_date_string(stored) == wanted_date:
            return True
    return False


def _previous_workday(value):
    day = pd.Timestamp(value).normalize() - pd.Timedelta(days=1)
    while day.weekday() >= 5:
        day -= pd.Timedelta(days=1)
    return day


def _safe_restore_login_session():
    """Never let a task save/rerun remove the authenticated mobile session."""
    user = _session_user()
    if user:
        st.session_state["authenticated"] = True
        st.session_state["user"] = user


def _combined_technicians_with_activity(target_day):
    """Collect technicians with activity from the single ALL_ACTIVITIES source."""
    target = pd.Timestamp(target_day).normalize()
    found_names, found_ids = set(), set()
    # Never report people as missing from incomplete data: the import of the
    # latest Forms / Work Ticket entries must succeed first.
    sync_result = sync_all_activities(force=True)
    if sync_result.get("status") not in ("ok", "fresh"):
        raise RuntimeError("ALL_ACTIVITIES sync failed: " + "; ".join(map(str, sync_result.get("errors", [])))[:300])
    load_all_activities.clear()
    acts = load_all_activities()
    if not acts.empty:
        dates = parse_mixed_datetime_series(acts["Work_Date"]).dt.normalize()
        rows = acts[dates == target]
        found_names.update(rows["Technician_Name"].dropna().astype(str).str.strip().tolist())
        found_ids.update(rows["Technician_ID"].dropna().astype(str).str.strip().str.upper().tolist())
    return {n for n in found_names if n}, {i for i in found_ids if i}


def run_missing_work_time_check(force=False):
    """Check the previous workday after 11:00 Belgrade time and send one alert only."""
    now = datetime.now(ZoneInfo("Europe/Belgrade"))
    if not force and now.hour < 11:
        return {"status": "before_11"}

    # Do not report every technician as missing until the unified activity
    # database has completed its controlled one-time initialization.
    try:
        activity_status = get_all_activities_status()
        if not activity_status.get("initialized"):
            return {"status": "activity_db_not_initialized"}
    except Exception as exc:
        return {"status": "activity_status_error", "error": str(exc)}

    target_day = _previous_workday(now.date())
    related_id = target_day.strftime("%d.%m.%Y")
    already = _email_log_has_success("MISSING_TIME", related_id)
    if already is None:
        return {"status": "email_log_unavailable", "date": related_id}
    if already:
        return {"status": "already_sent", "date": related_id}

    tech_df, _ = load_technicians_master()
    if tech_df.empty:
        return {"status": "no_technicians"}
    active = tech_df[
        tech_df["Active"].apply(_yes_value)
        & ~tech_df["Supervisor"].apply(_yes_value)
    ].copy()
    try:
        names_with_entry, ids_with_entry = _combined_technicians_with_activity(target_day)
    except Exception as exc:
        return {"status": "activity_load_error", "date": related_id, "error": str(exc)}
    normalized_names = {_normalize_name_key(x) for x in names_with_entry}

    missing_names = []
    for _, row in active.iterrows():
        tech_id = str(row.get("Technician_ID", "")).strip().upper()
        name = str(row.get("Technician_Name", "")).strip()
        if not name:
            continue
        has_entry = (tech_id and tech_id in ids_with_entry) or (_normalize_name_key(name) in normalized_names)
        if not has_entry:
            missing_names.append(name)

    if not missing_names:
        return {"status": "all_complete", "date": related_id}

    # Write first; e-mail is still sent if rows already existed from a manual check.
    log_missing_technician_dates(missing_names, target_day)
    result = send_missing_time_email(missing_names, target_day)
    return {"status": "sent" if result.get("sent", 0) else "not_sent", "date": related_id, "missing": missing_names, "email": result}


def send_bn_missing_email(missing_pairs, alert_day):
    recipients = get_notification_recipients("Receive_BN_Email")
    day_txt = pd.Timestamp(alert_day).strftime("%d.%m.%Y")
    if not recipients:
        return {"sent": 0, "failed": 0, "skipped": "No BN recipients", "errors": []}
    lines = [f"- {project} / {machine}" for project, machine in missing_pairs]
    subject = f"Missing BN alert: {day_txt}"
    body = (
        f"BN entry is missing for {day_txt}.\n\n"
        "Machines without BN entry:\n" + "\n".join(lines)
        + "\n\nThis is an automatic notification from Lianbo Project Performance Hub."
    )
    return send_email_notification("BN_MISSING", recipients, subject, body, day_txt)


def run_missing_bn_check(force=False):
    now=datetime.now(ZoneInfo("Europe/Belgrade")); today=pd.Timestamp(now.date())
    if today.weekday()>=5:return {"status":"weekend"}
    if not force and now.hour<11:return {"status":"before_11"}
    related_id=today.strftime("%d.%m.%Y")
    already = _email_log_has_success("BN_MISSING", related_id)
    if already is None:
        return {"status": "email_log_unavailable", "date": related_id}
    if already:
        return {"status":"already_sent","date":related_id}
    try: sync_bn_forms_to_records(); master=load_bn_machines(); rec=load_bn_records()
    except Exception as exc:return {"status":"load_error","error":str(exc)}
    active=master[master["Active"].apply(_yes_value)]
    expected={(str(r.Project).strip(),str(r.Machine).strip(),str(r.Machine_ID).strip()) for r in active.itertuples()}
    if rec.empty: completed=set()
    else:
        d=parse_mixed_datetime_series(rec["Date"]).dt.normalize()
        completed=set(rec.loc[d.eq(today),"Machine_ID"].astype(str))
    missing=sorted((p,m) for p,m,mid in expected if mid not in completed)
    if not missing:return {"status":"all_complete","date":related_id}
    result=send_bn_missing_email(missing,today)
    return {"status":"sent" if result.get("sent",0) else "not_sent","date":related_id,"missing":missing,"email":result}


def run_open_task_reminder_check(force=False):
    """Send one weekday reminder after 11:00 for every task that is not closed."""
    now = datetime.now(ZoneInfo("Europe/Belgrade"))
    today = pd.Timestamp(now.date())
    if today.weekday() >= 5:
        return {"status": "weekend"}
    if not force and now.hour < 11:
        return {"status": "before_11"}

    related_id = today.strftime("%d.%m.%Y")
    already = _email_log_has_success("TASK_REMINDER", related_id)
    if already is None:
        return {"status": "email_log_unavailable", "date": related_id}
    if already:
        return {"status": "already_sent", "date": related_id}

    tasks_df, errors = load_tasks_data()
    if errors:
        return {"status": "load_error", "errors": errors}
    if tasks_df.empty:
        return {"status": "no_tasks", "date": related_id}

    status = tasks_df["Status"].astype(str).str.strip().str.upper()
    open_tasks = tasks_df[~status.isin(["CLOSED", "COMPLETED"])].copy()
    if open_tasks.empty:
        return {"status": "all_closed", "date": related_id}

    result = send_task_reminder_email(open_tasks, today)
    return {
        "status": "sent" if result.get("sent", 0) else "not_sent",
        "date": related_id,
        "open_tasks": len(open_tasks),
        "email": result,
    }


def run_automatic_notification_checks():
    """Run lightweight checks once per session window; EMAIL_LOG prevents duplicates."""
    now = datetime.now(ZoneInfo("Europe/Belgrade"))
    last = st.session_state.get("automatic_checks_last_run")
    if last:
        try:
            if (now - last).total_seconds() < 600:
                return
        except Exception:
            last = None
    st.session_state["automatic_checks_last_run"] = now
    try:
        st.session_state["missing_work_time_check_result"] = run_missing_work_time_check()
    except Exception as exc:
        st.session_state["missing_work_time_check_result"] = {"status": "error", "error": str(exc)}
    try:
        st.session_state["missing_bn_check_result"] = run_missing_bn_check()
    except Exception as exc:
        st.session_state["missing_bn_check_result"] = {"status": "error", "error": str(exc)}
    try:
        st.session_state["open_task_reminder_result"] = run_open_task_reminder_check()
    except Exception as exc:
        st.session_state["open_task_reminder_result"] = {"status": "error", "error": str(exc)}
    try:
        st.session_state["bn_deviation_batch_result"] = run_bn_deviation_batch_check()
    except Exception as exc:
        st.session_state["bn_deviation_batch_result"] = {"status": "error", "error": str(exc)}
    try:
        st.session_state["weekly_management_email_result"] = run_weekly_management_email()
    except Exception as exc:
        st.session_state["weekly_management_email_result"] = {"status": "error", "error": str(exc)}


def _identity_value(column, value):
    text = str(value or "").strip()
    if column in {"Task_ID", "Activity_ID", "Assigned_Technician_ID"}:
        return text.upper()
    if column == "Assigned_To":
        return _normalize_name_key(text)
    return text.casefold()


def _task_identity(record):
    task_id = str(record.get("Task_ID", "") or "").strip()
    if task_id:
        return {"Task_ID": task_id}
    identity = {
        "Assigned_Technician_ID": record.get("Assigned_Technician_ID", ""),
        "Assigned_To": record.get("Assigned_To", ""),
        "Task_Title": record.get("Task_Title", ""),
    }
    if str(record.get("Created_At", "") or "").strip():
        identity["Created_At"] = record.get("Created_At", "")
    return {key: value for key, value in identity.items() if str(value or "").strip()}


def _activity_identity(record):
    activity_id = str(record.get("Activity_ID", "") or "").strip()
    if activity_id:
        return {"Activity_ID": activity_id}
    fields = [
        "Task_ID", "Assigned_Technician_ID", "Assigned_To", "Task_Title",
        "Start_Date", "Start_Time", "End_Date", "End_Time",
    ]
    return {
        column: record.get(column, "")
        for column in fields
        if str(record.get(column, "") or "").strip()
    }


def _resolve_live_record(records, identity, record_label):
    if not identity:
        raise ValueError(f"{record_label} nema stabilan identitet; upis je zaustavljen radi bezbednosti.")
    matches = [
        record for record in records
        if all(
            _identity_value(column, record.get(column, "")) == _identity_value(column, value)
            for column, value in identity.items()
        )
    ]
    if len(matches) != 1:
        raise ValueError(
            f"{record_label} nije jednoznačno pronađen u najnovijim podacima "
            f"({len(matches)} podudaranja). Osveži stranicu i pokušaj ponovo."
        )
    return matches[0]


def _batch_update_sheet_records(sheet_name, changes, required_columns, *, live_context=None):
    """Resolve stable identities live, then write all requested cells in one API call."""
    if live_context is None:
        live_context = _live_sheet_records(sheet_name, required_columns)
    ws, headers, records = live_context
    batch = []
    resolved_rows = []
    for change in changes:
        live_record = _resolve_live_record(records, change.get("identity", {}), sheet_name)
        resolved_row = int(live_record["_row"])
        resolved_rows.append(resolved_row)
        updates = change.get("updates", {})
        for col_name, value in updates.items():
            col_idx = _find_header_col(headers, col_name)
            if col_idx is not None:
                col_letter = _column_number_to_letter(col_idx)
                batch.append({"range": f"{col_letter}{resolved_row}", "values": [[_gs_safe_value(value)]]})
        live_record.update(updates)
    if batch:
        ws.batch_update(batch, value_input_option="USER_ENTERED")
    return resolved_rows


def _update_sheet_cells(sheet_name, row_number, updates, required_columns, *, identity, live_context=None):
    """Compatibility wrapper for a single identity-verified record update."""
    rows = _batch_update_sheet_records(
        sheet_name,
        [{"identity": identity, "updates": updates}],
        required_columns,
        live_context=live_context,
    )
    return rows[0] if rows else int(row_number)


def _delete_sheet_rows(sheet_name, row_numbers, ws=None):
    """Delete already live-resolved Google Sheet rows in one batch."""
    clean_rows = sorted({int(r) for r in row_numbers if str(r).strip()}, reverse=True)
    if not clean_rows:
        return 0
    ws = ws or _get_kpi_worksheet(sheet_name)
    return _delete_worksheet_rows_batch(ws, clean_rows)


def delete_work_ticket_and_related_activity(task_row):
    """Delete exactly one live-resolved task and only activities linked by Task_ID."""
    migrate_work_ticket_ids()
    task_context = _live_sheet_records(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS)
    task_ws, _, live_tasks = task_context
    live_task = _resolve_live_record(live_tasks, _task_identity(task_row), "TASKS task")
    task_id = str(live_task.get("Task_ID", "") or "").strip()

    activity_ws, _, live_activities = _live_sheet_records(
        TASK_ACTIVITY_SHEET_NAME, TASK_ACTIVITY_REQUIRED_COLUMNS
    )
    related = [
        activity for activity in live_activities
        if task_id and str(activity.get("Task_ID", "") or "").strip() == task_id
    ]
    link_key = _task_link_key(live_task)
    skipped_legacy = sum(
        1 for activity in live_activities
        if not str(activity.get("Task_ID", "") or "").strip()
        and _task_link_key(activity) == link_key
    )
    deleted_activities = _delete_sheet_rows(
        TASK_ACTIVITY_SHEET_NAME,
        [activity["_row"] for activity in related],
        ws=activity_ws,
    )
    deleted_tasks = _delete_sheet_rows(
        TASKS_SHEET_NAME, [live_task["_row"]], ws=task_ws
    )
    clear_work_ticket_cache()
    clear_all_activity_sync_state()
    return deleted_tasks, deleted_activities, skipped_legacy


def clear_work_ticket_cache():
    """Clear only Work Ticket caches; do not clear the whole application cache."""
    load_tasks_data.clear()
    load_task_activity_data.clear()


def _parse_task_datetime(start_date_value, time_value):
    d = parse_mixed_datetime(start_date_value)
    t = parse_time_value(time_value)
    if pd.isna(d) or t is None:
        return None
    return datetime.combine(d.date(), t)


def _valid_task_end(start_dt, end_dt):
    """Return a valid end datetime, treating an earlier same-day time as overnight."""
    if start_dt is None or end_dt is None:
        return None
    if end_dt < start_dt and end_dt.date() == start_dt.date():
        end_dt += timedelta(days=1)
    return end_dt if end_dt > start_dt else None


def _status_from_task_dates(task_row):
    """Derive the task master status from TASKS date/time fields.

    TASKS.Status remains the single source of truth for Kanban. This helper is used
    only to repair/normalize legacy rows where start/end fields exist but Status was
    not updated correctly. TASK_ACTIVITY is never used as a status source.
    """
    current_status = str(task_row.get("Status", "") or "").strip()
    current_upper = current_status.upper()
    if current_upper in ["CLOSED", "COMPLETED", "CANCELLED"]:
        return "Completed" if current_upper == "COMPLETED" else current_status

    start_dt = _parse_task_datetime(task_row.get("Start_Date", ""), task_row.get("Start_Time", ""))
    end_date_value = task_row.get("End_Date", "") or task_row.get("Start_Date", "")
    end_dt = _parse_task_datetime(end_date_value, task_row.get("End_Time", ""))

    if _valid_task_end(start_dt, end_dt) is not None:
        return "Completed"
    if start_dt is not None:
        return "In Progress"
    return "Open"


def sync_task_master_statuses(max_updates=50):
    """Repair TASKS.Status before Kanban rendering.

    Fixes cases where a task has start/end times in TASKS but still appears as
    In Progress/Open. This keeps Kanban aligned with TASKS while preserving the
    decision that TASK_ACTIVITY contains history only, not task status.
    """
    try:
        if st.session_state.get("_task_status_sync_done"):
            return 0
        tasks_df, errors = load_tasks_data()
        if errors or tasks_df.empty:
            return 0

        updates_done = 0
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        task_live_context = _live_sheet_records(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS)
        for _, task in tasks_df.iterrows():
            desired_status = _status_from_task_dates(task)
            current_status = str(task.get("Status", "") or "Open").strip() or "Open"
            if desired_status.upper() != current_status.upper():
                update_values = {"Status": desired_status}
                if desired_status.upper() == "COMPLETED":
                    if not str(task.get("Closed_By", "") or "").strip():
                        update_values["Closed_By"] = str(task.get("Assigned_To", "") or _current_user_display_name())
                    if not str(task.get("Closed_At", "") or "").strip():
                        # Prefer task end date/time as close timestamp where possible.
                        end_date_value = task.get("End_Date", "") or task.get("Start_Date", "")
                        end_dt = _parse_task_datetime(end_date_value, task.get("End_Time", ""))
                        update_values["Closed_At"] = end_dt.strftime("%Y-%m-%d %H:%M:%S") if end_dt else now_str
                _update_sheet_cells(
                    TASKS_SHEET_NAME,
                    int(task["_row"]),
                    update_values,
                    TASK_REQUIRED_COLUMNS,
                    identity=_task_identity(task),
                    live_context=task_live_context,
                )
                updates_done += 1
                if updates_done >= max_updates:
                    break
        if updates_done:
            clear_work_ticket_cache()
        st.session_state["_task_status_sync_done"] = True
        return updates_done
    except Exception:
        return 0


def _calc_minutes(start_date_value, start_time_value, end_time_value):
    start_dt = _parse_task_datetime(start_date_value, start_time_value)
    end_dt = _parse_task_datetime(start_date_value, end_time_value)
    end_dt = _valid_task_end(start_dt, end_dt)
    if start_dt is None or end_dt is None:
        return 0.0
    return round((end_dt - start_dt).total_seconds() / 60, 2)


def _parse_task_datetime_with_end_date(date_value, time_value):
    return _parse_task_datetime(date_value, time_value)


def _calc_minutes_with_dates(start_date_value, start_time_value, end_date_value, end_time_value):
    start_dt = _parse_task_datetime_with_end_date(start_date_value, start_time_value)
    end_dt = _parse_task_datetime_with_end_date(end_date_value, end_time_value)
    end_dt = _valid_task_end(start_dt, end_dt)
    if start_dt is None or end_dt is None:
        return 0.0
    return round((end_dt - start_dt).total_seconds() / 60, 2)


def _parse_required_date_text(value, field_name):
    """Accept every common way people type a date on a phone or PC.

    23.10.2026, 23.10.2026. (Serbian trailing dot), 23. 10. 2026., 23/10/2026,
    23-10-2026, 23.10.26, 2026-10-23. Earlier only three exact formats were
    accepted, so a trailing dot or a space silently rejected a correct entry.
    """
    txt = str(value or "").strip()
    if not txt:
        return None, f"{field_name} is required."
    parsed = parse_date_value(txt)
    if pd.isna(parsed):
        return None, f"{field_name}: datum '{txt}' nije prepoznat. Primer: 23.10.2026"
    parsed_date = parsed.date()
    if not (date(2020, 1, 1) <= parsed_date <= date.today() + timedelta(days=366)):
        return None, f"{field_name}: datum {parsed_date.strftime('%d.%m.%Y')} je van dozvoljenog opsega."
    return parsed_date, ""


def _parse_optional_date_text(value, field_name):
    txt = str(value or "").strip()
    if not txt:
        return None, ""
    return _parse_required_date_text(txt, field_name)


def _parse_required_time_text(value, field_name):
    """Accept 8:30, 08:30, 8.30, 8,30, 8h30, 830, 8 and 8:30:00."""
    txt = str(value or "").strip().replace(",", ":")
    if not txt:
        return None, f"{field_name} is required."
    parsed = parse_time_value(txt)
    if parsed is None:
        return None, f"{field_name}: vreme '{txt}' nije prepoznato. Primer: 08:30"
    return parsed.replace(second=0, microsecond=0), ""


def _parse_optional_time_text(value, field_name):
    txt = str(value or "").strip()
    if not txt:
        return None, ""
    return _parse_required_time_text(txt, field_name)


def _validate_task_time_input(start_date_text, start_time_text, end_date_text="", end_time_text=""):
    """Validate optional task time entry.

    Rules:
    - Start Time requires Start Date.
    - End Time requires End Date and Start Time.
    - End Date requires End Time and Start Date.
    - End datetime must be after Start datetime.
    """
    errors = []
    sd_txt = str(start_date_text or "").strip()
    st_txt = str(start_time_text or "").strip()
    ed_txt = str(end_date_text or "").strip()
    et_txt = str(end_time_text or "").strip()

    if not any([sd_txt, st_txt, ed_txt, et_txt]):
        return {"has_start": False, "has_end": False, "errors": [], "start_date": None, "start_time": None, "end_date": None, "end_time": None, "calc_min": 0}

    # Only a date without any time is not a work entry (the form pre-fills
    # today's date); treat it as "no time entered" instead of crashing later.
    if sd_txt and not st_txt and not et_txt and not ed_txt:
        return {"has_start": False, "has_end": False, "errors": [], "start_date": None, "start_time": None, "end_date": None, "end_time": None, "calc_min": 0}
    if sd_txt and ed_txt and not st_txt and not et_txt:
        return {"has_start": False, "has_end": False, "errors": [], "start_date": None, "start_time": None, "end_date": None, "end_time": None, "calc_min": 0}

    # People normally type only the end time for work finished the same day.
    # The end date defaults to the start date (the overnight rule below still
    # moves 22:00 -> 02:00 to the next day).
    if et_txt and not ed_txt and sd_txt:
        ed_txt = sd_txt

    if sd_txt and not st_txt:
        errors.append("Start Time is mandatory when Start Date is entered.")
    if st_txt and not sd_txt:
        errors.append("Start Date is mandatory when Start Time is entered.")
    if et_txt and not ed_txt:
        errors.append("End Date is mandatory when End Time is entered.")
    if et_txt and not st_txt:
        errors.append("Start Time is mandatory when End Time is entered.")
    if ed_txt and not et_txt:
        errors.append("End Time is mandatory when End Date is entered.")
    if ed_txt and not sd_txt:
        errors.append("Start Date is mandatory when End Date is entered.")

    start_date = start_time = end_date = end_time = None
    if sd_txt:
        start_date, err = _parse_required_date_text(sd_txt, "Start Date")
        if err: errors.append(err)
    if st_txt:
        start_time, err = _parse_required_time_text(st_txt, "Start Time")
        if err: errors.append(err)
    if ed_txt:
        end_date, err = _parse_required_date_text(ed_txt, "End Date")
        if err: errors.append(err)
    if et_txt:
        end_time, err = _parse_required_time_text(et_txt, "End Time")
        if err: errors.append(err)

    has_start = bool(sd_txt or st_txt)
    has_end = bool(ed_txt or et_txt)
    calc_min = 0
    if not errors and has_start and has_end:
        start_dt = datetime.combine(start_date, start_time)
        end_dt = datetime.combine(end_date, end_time)
        end_dt = _valid_task_end(start_dt, end_dt)
        if end_dt is None:
            errors.append("End Date/Time must be after Start Date/Time.")
        elif (end_dt - start_dt) > timedelta(hours=16):
            errors.append(
                f"Aktivnost traje {round((end_dt - start_dt).total_seconds() / 3600, 1)} h. "
                "Proveri početak i kraj (moguća zamena vremena)."
            )
        else:
            end_date = end_dt.date()
            end_time = end_dt.time().replace(second=0, microsecond=0)
            calc_min = round((end_dt - start_dt).total_seconds() / 60, 2)

    return {"has_start": has_start, "has_end": has_end, "errors": errors, "start_date": start_date, "start_time": start_time, "end_date": end_date, "end_time": end_time, "calc_min": calc_min}


def _task_priority_column(headers):
    for candidate in ["Task_Priority", "Priority", "Task_Duration"]:
        if any(_norm_sheet_col(h) == _norm_sheet_col(candidate) for h in headers):
            return candidate
    return "Task_Duration"


@st.cache_data(ttl=3600)
def get_task_process_options():
    """Return the same work categories used in KPI Process charts/forms.

    Work Tickets uses the KPI work-category list, not OEE process/machine
    process names. This keeps the task assignment dropdown aligned with
    the KPI Process donut chart categories such as Proizvodnja, Proces
    održavanje, Projekti, Kvalitet and Papirologija (Liste).
    """
    fallback = ["Proizvodnja", "Proces održavanje", "Projekti", "Kvalitet", "Papirologija (Liste)"]
    try:
        # Only reads the categories. A full synchronization here made the first
        # Work Tickets page load of every session wait for several Google reads.
        kpi_raw = load_all_activities()
        category_col = "Process" if "Process" in kpi_raw.columns else None
        if category_col is not None:
            opts = kpi_raw[category_col].dropna().astype(str).str.strip().unique().tolist()
            opts = [x for x in opts if x and x.lower() not in ["nan", "none"] and x != PROCESS_DOWNTIME_CATEGORY]
            merged = sorted(set(opts) | set(fallback), key=str.casefold)
            if merged:
                return merged
    except Exception as exc:
        st.session_state["_work_ticket_process_warning"] = f"{type(exc).__name__}: {exc}"
    return fallback


def _normalize_name_key(value):
    """Normalizes technician names for reliable lookup between selectbox and sheet rows.

    Case, diacritics (also đ -> dj), extra spaces and word order are ignored, so
    "Nikolić Bojan" and "bojan nikolic" are the same person.
    """
    return person_name_key(value)


def _get_technician_email_map():
    """Return email map and active technician display names.

    Kept for backwards compatibility with existing code. New code should use
    _get_technician_lookup().
    """
    tech_df, _ = load_technicians_master()
    if tech_df.empty:
        return {}, []
    active_mask = tech_df["Active"].apply(_yes_value)
    tech_df = tech_df[active_mask].copy()
    names = tech_df["Technician_Name"].astype(str).str.strip().tolist()
    email_map = {}
    for _, row in tech_df.iterrows():
        name = str(row.get("Technician_Name", "") or "").strip()
        email = str(row.get("Email", "") or "").strip()
        tech_id = str(row.get("Technician_ID", "") or "").strip().upper()
        if name:
            email_map[name] = email
            email_map[_normalize_name_key(name)] = email
        if tech_id:
            email_map[tech_id] = email
    return email_map, names


def _get_technician_lookup():
    """Build active technician lookup maps.

    Technician_ID is the primary link between Users and Work Tickets.
    Technician_Name remains only the user-visible label and fallback for old tasks.
    """
    tech_df, _ = load_technicians_master()
    empty = {
        "df": pd.DataFrame(),
        "id_to_name": {},
        "id_to_email": {},
        "name_to_id": {},
        "name_to_email": {},
        "options": [],
    }
    if tech_df.empty:
        return empty

    active_mask = tech_df["Active"].apply(_yes_value)
    tech_df = tech_df[active_mask].copy()

    id_to_name, id_to_email, name_to_id, name_to_email, options = {}, {}, {}, {}, []
    for _, row in tech_df.iterrows():
        tech_id = str(row.get("Technician_ID", "") or "").strip().upper()
        name = str(row.get("Technician_Name", "") or "").strip()
        email = str(row.get("Email", "") or "").strip()
        if not name:
            continue
        key = tech_id or name
        options.append(name)
        if tech_id:
            id_to_name[tech_id] = name
            id_to_email[tech_id] = email
        name_to_id[name] = tech_id
        name_to_id[_normalize_name_key(name)] = tech_id
        name_to_email[name] = email
        name_to_email[_normalize_name_key(name)] = email
    return {
        "df": tech_df,
        "id_to_name": id_to_name,
        "id_to_email": id_to_email,
        "name_to_id": name_to_id,
        "name_to_email": name_to_email,
        "options": options,
    }


def _get_current_user_technician_id():
    """Return Technician_ID assigned to the logged-in user in User&Password."""
    return str(_session_user().get("technician_id", "") or "").strip().upper()


def _get_current_user_technician_name():
    """Return current technician display name.

    Primary link: User&Password.Technician_ID -> Technicians.Technician_ID.
    Fallback remains Username/Full_Name for old user sheets.
    """
    try:
        lookup = _get_technician_lookup()
        tech_id = _get_current_user_technician_id()
        if tech_id and tech_id in lookup["id_to_name"]:
            return lookup["id_to_name"][tech_id]

        user = _session_user()
        username = str(user.get("username", "") or "").strip().casefold()
        full_name = str(user.get("full_name", "") or "").strip().casefold()
        tech_df = lookup["df"]
        if tech_df.empty:
            return ""

        if username and "Username" in tech_df.columns:
            match = tech_df[tech_df["Username"].astype(str).str.strip().str.casefold().eq(username)]
            if not match.empty:
                return str(match.iloc[0]["Technician_Name"]).strip()

        if full_name:
            match = tech_df[tech_df["Technician_Name"].astype(str).str.strip().str.casefold().eq(full_name)]
            if not match.empty:
                return str(match.iloc[0]["Technician_Name"]).strip()
    except Exception:
        return ""
    return ""


def _work_ticket_full_access():
    """True for roles that can see and manage all work tickets."""
    role = str(_session_user().get("role", "") or "").strip().lower()
    normalized = re.sub(r"[^a-z0-9]+", "", role)
    return normalized in [
        "admin",
        "administrator",
        "projectmanager",
        "manager",
        "processengineer",
        "engineer",
    ]


def _tasks_match_logged_technician(tasks_df):
    """Boolean mask for tasks assigned to the logged technician.

    Uses Assigned_Technician_ID as primary key. Assigned_To name is only a fallback
    so already-created legacy rows remain visible.
    """
    if tasks_df is None or tasks_df.empty:
        return pd.Series([], dtype=bool)
    mask = pd.Series(False, index=tasks_df.index)
    tech_id = _get_current_user_technician_id()
    tech_name = _get_current_user_technician_name()
    if tech_id and "Assigned_Technician_ID" in tasks_df.columns:
        mask = mask | tasks_df["Assigned_Technician_ID"].astype(str).str.strip().str.upper().eq(tech_id)
    if tech_name and "Assigned_To" in tasks_df.columns:
        wanted_name = _normalize_name_key(tech_name)
        mask = mask | tasks_df["Assigned_To"].astype(str).map(_normalize_name_key).eq(wanted_name)
    return mask


def _filter_tasks_for_logged_user(tasks_df):
    """Technicians see only their own tasks; full-access roles see all tasks."""
    if tasks_df is None or tasks_df.empty or _work_ticket_full_access():
        return tasks_df
    return tasks_df[_tasks_match_logged_technician(tasks_df)].copy()


def _can_current_user_modify_task(task_row):
    """User can update/close own task. Full-access roles can modify all tasks."""
    if _work_ticket_full_access():
        return True
    tech_id = _get_current_user_technician_id()
    tech_name = _get_current_user_technician_name()
    task_tech_id = str(task_row.get("Assigned_Technician_ID", "") or "").strip().upper()
    task_assigned = str(task_row.get("Assigned_To", "") or "").strip()
    if tech_id and task_tech_id and tech_id == task_tech_id:
        return True
    if tech_name and task_assigned and _normalize_name_key(tech_name) == _normalize_name_key(task_assigned):
        return True
    return False

# =====================================================
# ADMINISTRATION MODULE - USERS / PASSWORDS / PERMISSIONS
# =====================================================

USER_REQUIRED_COLUMNS = [
    "Username", "Password", "Full_Name", "Role", "Active", "Email", "Technician_ID",
    *USER_ACCESS_COLUMNS,
    *USER_NOTIFICATION_COLUMNS,
]
PERMISSION_DEFAULT_COLUMNS = [
    "Role",
    # Operational modules
    "My_Tasks", "Work_Tickets", "Task",
    "BN_Entry", "BN_Module", "Bottleneck",
    "KPI_Process", "OEE", "Line_Verification",
    # KPI sub-permissions
    "Alerts", "Exports", "Reports",
    # System administration
    "Admin_panel", "Administration", "Settings",
]

def _get_auth_worksheet(possible_names):
    client = get_client()
    ws, _ = open_first_existing_worksheet(client, AUTH_SHEET_ID, possible_names)
    return ws

def _ensure_generic_headers(ws, required_columns):
    values = ws.get_all_values()
    if not values:
        ws.update("A1", [required_columns])
        return required_columns
    headers = [str(h).replace("\ufeff", "").replace("​", "").strip() for h in values[0]]
    changed = False
    norm_headers = [_norm_sheet_col(h) for h in headers]
    for col in required_columns:
        if _norm_sheet_col(col) not in norm_headers:
            headers.append(col)
            norm_headers.append(_norm_sheet_col(col))
            changed = True
    if changed:
        ws.update("A1", [headers])
    return headers

@st.cache_data(ttl=30)
def load_admin_users_data():
    try:
        ws = _get_auth_worksheet(USER_SHEET_NAMES)
        headers = _ensure_generic_headers(ws, USER_REQUIRED_COLUMNS)
        values = ws.get_all_values()
        rows = []
        for idx, row in enumerate(values[1:], start=2):
            item = {headers[i]: (row[i] if i < len(row) else "") for i in range(len(headers))}
            item["_row"] = idx
            rows.append(item)
        df = pd.DataFrame(rows)
        if df.empty:
            df = pd.DataFrame(columns=headers + ["_row"])
        df = clean_columns(df)
        for col in USER_REQUIRED_COLUMNS:
            if col not in df.columns:
                df[col] = ""
        return df, []
    except Exception as e:
        return pd.DataFrame(columns=USER_REQUIRED_COLUMNS + ["_row"]), [f"User admin load error: {type(e).__name__}: {e}"]

@st.cache_data(ttl=30)
def load_admin_permissions_data():
    try:
        ws = _get_auth_worksheet(PERMISSION_SHEET_NAMES)
        headers = _ensure_generic_headers(ws, PERMISSION_DEFAULT_COLUMNS)
        values = ws.get_all_values()
        rows = []
        for idx, row in enumerate(values[1:], start=2):
            item = {headers[i]: (row[i] if i < len(row) else "") for i in range(len(headers))}
            item["_row"] = idx
            rows.append(item)
        df = pd.DataFrame(rows)
        if df.empty:
            df = pd.DataFrame(columns=headers + ["_row"])
        df = clean_columns(df)
        if "Role" not in df.columns:
            df["Role"] = ""
        return df, []
    except Exception as e:
        return pd.DataFrame(columns=PERMISSION_DEFAULT_COLUMNS + ["_row"]), [f"Permission admin load error: {type(e).__name__}: {e}"]

def _yes_no_from_bool(flag):
    return "YES" if bool(flag) else "NO"

def _normalise_yes_no(value):
    return "YES" if str(value).strip().upper() in ["YES", "Y", "DA", "TRUE", "1"] else "NO"

def _normalise_access_override(value):
    parsed = _parse_user_override(value)
    if parsed is None:
        return ""
    return "YES" if parsed else "NO"


@_live_reads
def save_admin_user(username, password, full_name, role, active, email, technician_id, existing_row=None, access_values=None, notification_values=None):
    username = str(username or "").strip()
    full_name = str(full_name or "").strip()
    if not username:
        raise ValueError("Username is required.")
    is_edit = existing_row is not None
    if not is_edit and not str(password or "").strip():
        raise ValueError("Password is required.")
    if not full_name:
        raise ValueError("Full name is required.")
    if not str(role or "").strip():
        raise ValueError("Role is required.")

    ws = _get_auth_worksheet(USER_SHEET_NAMES)
    headers = _ensure_generic_headers(ws, USER_REQUIRED_COLUMNS)
    values = ws.get_all_values()

    username_col = _find_header_col(headers, "Username") or 1
    full_name_col = _find_header_col(headers, "Full_Name") or 3

    target_username = username.casefold()
    target_full_name = full_name.casefold()

    # Resolve an edit against live data by immutable Username.  The cached row
    # number is only an edit-mode signal and is never trusted for writing.
    row_idx = None
    if is_edit:
        username_matches = []
        for idx, row in enumerate(values[1:], start=2):
            row_username = row[username_col - 1] if len(row) >= username_col else ""
            if str(row_username).strip().casefold() == target_username:
                username_matches.append(idx)
        if len(username_matches) != 1:
            raise ValueError(
                f"User '{username}' nije jednoznačno pronađen u najnovijim podacima. Osveži stranicu."
            )
        row_idx = username_matches[0]

    # Duplicate protection:
    # - Add mode: an existing Username or Full_Name is not allowed.
    # - Edit mode: the same row is allowed, but another row with the same Username/Full_Name is blocked.
    for idx, row in enumerate(values[1:], start=2):
        row_username = row[username_col - 1] if len(row) >= username_col else ""
        row_full_name = row[full_name_col - 1] if len(row) >= full_name_col else ""
        same_row = row_idx is not None and int(row_idx) == int(idx)
        if same_row:
            continue
        if str(row_username).strip().casefold() == target_username:
            raise ValueError(f"User with Username '{username}' already exists.")
        if str(row_full_name).strip().casefold() == target_full_name:
            raise ValueError(f"User with Full_Name '{full_name}' already exists.")

    if row_idx is None:
        row_idx = len(values) + 1

    technician_id = str(technician_id or "").strip().upper()
    if technician_id:
        tech_df, _ = load_technicians_master()
        if tech_df.empty or "Technician_ID" not in tech_df.columns:
            raise ValueError("Technicians sheet could not be loaded for Technician_ID validation.")
        valid_ids = set(tech_df["Technician_ID"].astype(str).str.strip().str.upper().tolist())
        if technician_id not in valid_ids:
            raise ValueError(f"Technician_ID '{technician_id}' does not exist in Technicians sheet.")

    row_values = {
        "Username": username,
        "Full_Name": full_name,
        "Role": str(role).strip(),
        "Active": _normalise_yes_no(active),
        "Email": str(email or "").strip(),
        "Technician_ID": technician_id,
    }
    if str(password or "").strip():
        row_values["Password"] = _hash_password(password)
    for col_name, value in (access_values or {}).items():
        if col_name in USER_ACCESS_COLUMNS:
            row_values[col_name] = _normalise_access_override(value)
    for col_name, value in (notification_values or {}).items():
        if col_name in USER_NOTIFICATION_COLUMNS:
            row_values[col_name] = _yes_no_from_bool(value)

    # One batch write instead of one Google API request for every user field.
    existing_values = values[row_idx - 1] if row_idx - 1 < len(values) else []
    output_row = [existing_values[i] if i < len(existing_values) else "" for i in range(len(headers))]
    for col_name, value in row_values.items():
        col_idx = _find_header_col(headers, col_name)
        if col_idx is not None:
            output_row[col_idx - 1] = _gs_safe_value(value)
    end_col = _column_number_to_letter(len(headers))
    ws.update(f"A{row_idx}:{end_col}{row_idx}", [output_row])
    return True

@_live_reads
def save_admin_role_permissions(role, permission_values, existing_row=None):
    role = str(role or "").strip()
    if not role:
        raise ValueError("Role is required.")
    ws = _get_auth_worksheet(PERMISSION_SHEET_NAMES)
    headers = _ensure_generic_headers(ws, PERMISSION_DEFAULT_COLUMNS)
    values = ws.get_all_values()
    wanted = role.casefold()
    row_idx = int(existing_row) if existing_row else None
    if row_idx is None:
        for idx, row in enumerate(values[1:], start=2):
            row_role = row[0] if len(row) >= 1 else ""
            if str(row_role).strip().casefold() == wanted:
                row_idx = idx
                break
    if row_idx is None:
        row_idx = len(values) + 1
    existing_values = values[row_idx - 1] if row_idx - 1 < len(values) else []
    output_row = [existing_values[i] if i < len(existing_values) else "" for i in range(len(headers))]
    role_col = _find_header_col(headers, "Role") or 1
    output_row[role_col - 1] = role
    for col_name, value in permission_values.items():
        col_idx = _find_header_col(headers, col_name)
        if col_idx is not None:
            output_row[col_idx - 1] = _yes_no_from_bool(value)
    end_col = _column_number_to_letter(len(headers))
    ws.update(f"A{row_idx}:{end_col}{row_idx}", [output_row])
    return True

def render_administration_module():
    require_module_access("Administration", ["Admin_panel", "Administration"])
    can_admin_edit = can_edit_module("Administration")
    if not can_admin_edit:
        st.info("Read-only access: možeš da vidiš korisnike i prava, ali ne možeš da ih menjaš.")
    tab_names = ["Users & Passwords", "Role Permissions", "OEE podešavanja", "Projekti", "Mašine"] + (["🔒 IWON"] if can_see_iwon() else [])
    admin_tabs = st.tabs(tab_names)
    user_tab, permission_tab, settings_tab = admin_tabs[0], admin_tabs[1], admin_tabs[2]
    with settings_tab:
        render_oee_settings_admin(can_admin_edit)
    with admin_tabs[3]:
        try:
            _ops_projects_admin(can_admin_edit)
        except Exception as exc:
            _ops_message(exc)
    with admin_tabs[4]:
        try:
            _ops_admin(can_admin_edit)
        except Exception as exc:
            _ops_message(exc)
    if len(admin_tabs) > 5:
        with admin_tabs[5]:
            render_iwon_admin()
    # IWON targets moved to the private IWON page (OEE module, IWON_USERS only).
    with user_tab:
        users_df, user_errors = load_admin_users_data()
        permissions_df, perm_errors = load_admin_permissions_data()
        if user_errors:
            st.error("; ".join(user_errors))
        if perm_errors:
            st.warning("; ".join(perm_errors))
        roles = sorted([r for r in permissions_df.get("Role", pd.Series(dtype=str)).astype(str).str.strip().unique().tolist() if r])
        if not roles:
            roles = ["admin", "User"]
        mode = st.radio("Mode", ["Edit existing user", "Add new user"], horizontal=True, key="admin_user_mode", label_visibility="collapsed")
        selected_user = ""
        current = pd.Series(dtype=object)
        if mode == "Edit existing user":
            user_options = sorted([u for u in users_df.get("Username", pd.Series(dtype=str)).astype(str).str.strip().tolist() if u])
            if user_options:
                selected_user = st.selectbox("Select user", user_options, key="admin_user_select")
                match = users_df[users_df["Username"].astype(str).str.strip() == selected_user]
                if not match.empty:
                    current = match.iloc[0]
            else:
                st.info("No users found.")
        form_suffix = re.sub(r"[^A-Za-z0-9_]+", "_", f"{mode}_{selected_user}").strip("_") or "new_user"
        with st.form(f"user_admin_form_{form_suffix}", clear_on_submit=False):
            c1, c2, c3 = st.columns(3)
            with c1:
                username = st.text_input("Username", value=str(current.get("Username", "") or ""), disabled=(mode == "Edit existing user"))
                password = st.text_input(
                    "Password",
                    value="",
                    type="password",
                    placeholder="Leave blank to keep current password" if mode == "Edit existing user" else "New password",
                    help="Existing passwords are never displayed. Leave blank during edit to keep the current password.",
                )
            with c2:
                full_name = st.text_input("Full_Name", value=str(current.get("Full_Name", "") or ""))
                current_role = str(current.get("Role", roles[0] if roles else "") or "")
                role_index = roles.index(current_role) if current_role in roles else 0
                role = st.selectbox("Role", roles, index=role_index)
            with c3:
                active_raw = str(current.get("Active", "YES") or "YES").strip().upper()
                active = st.selectbox("Active", ["YES", "NO"], index=0 if active_raw not in ["NO", "N", "NE", "FALSE", "0"] else 1)
                email = st.text_input("Email", value=str(current.get("Email", "") or ""))
                technician_id = st.text_input("Technician_ID", value=str(current.get("Technician_ID", "") or ""), help="Required for technician users who need to see, update and close their own Work Tickets.")

            st.markdown("### Individual tab access")
            st.caption("Role default koristi pravo role. Allowed/Blocked važi samo za ovog korisnika, bez obzira na rolu.")
            access_values = {}
            access_labels = ["Role default", "Allowed", "Blocked"]
            for module_key, module_label in USER_MODULE_ACCESS:
                view_col = f"View_{module_key}"
                edit_col = f"Edit_{module_key}"
                view_raw = str(current.get(view_col, "") or "").strip().upper()
                edit_raw = str(current.get(edit_col, "") or "").strip().upper()
                view_default = 1 if _parse_user_override(view_raw) is True else 2 if _parse_user_override(view_raw) is False else 0
                edit_default = 1 if _parse_user_override(edit_raw) is True else 2 if _parse_user_override(edit_raw) is False else 0
                label_col, view_ui_col, edit_ui_col = st.columns([2, 1, 1])
                with label_col:
                    st.markdown(f"**{module_label}**")
                with view_ui_col:
                    view_choice = st.selectbox("View", access_labels, index=view_default, key=f"user_{form_suffix}_{view_col}")
                with edit_ui_col:
                    edit_choice = st.selectbox("Edit / input", access_labels, index=edit_default, key=f"user_{form_suffix}_{edit_col}")
                access_values[view_col] = "" if view_choice == "Role default" else "YES" if view_choice == "Allowed" else "NO"
                access_values[edit_col] = "" if edit_choice == "Role default" else "YES" if edit_choice == "Allowed" else "NO"

            st.markdown("### Notifications")
            notification_values = {}
            notification_labels = {
                "Receive_Task_Email": "Task assignment/completion e-mails",
                "Receive_Task_Reminder": "Open task reminders",
                "Receive_Missing_Time_Email": "Missing work-time alerts",
                "Receive_BN_Email": "BN alerts and deviations",
            }
            notification_cols = st.columns(2)
            for i, (column_name, label) in enumerate(notification_labels.items()):
                current_flag = _parse_user_override(current.get(column_name, "")) is True
                with notification_cols[i % 2]:
                    notification_values[column_name] = st.checkbox(
                        label, value=current_flag, key=f"user_{form_suffix}_{column_name}"
                    )

            saved = st.form_submit_button("Save User", type="primary", use_container_width=True, disabled=not can_admin_edit)
        if saved:
            try:
                save_admin_user(
                    username, password, full_name, role, active, email, technician_id,
                    current.get("_row", None) if mode == "Edit existing user" and not current.empty else None,
                    access_values=access_values,
                    notification_values=notification_values,
                )
                load_admin_users_data.clear()
                load_users_and_permissions.clear()
                st.success("User saved successfully.")
            except Exception as e:
                st.error("User could not be saved.")
                st.write(e)
        st.markdown("### Current users")
        if not users_df.empty:
            display_users = users_df[[c for c in ["Username", "Full_Name", "Role", "Active", "Email", "Technician_ID", *USER_ACCESS_COLUMNS, *USER_NOTIFICATION_COLUMNS] if c in users_df.columns]].copy()
            st.dataframe(display_users, use_container_width=True)
    with permission_tab:
        permissions_df, perm_errors = load_admin_permissions_data()
        if perm_errors:
            st.error("; ".join(perm_errors))
        permission_headers = PERMISSION_DEFAULT_COLUMNS if permissions_df.empty else [c for c in permissions_df.columns if c not in ["_row", "Role_norm"]]
        permission_cols = [c for c in permission_headers if c != "Role"]
        mode = st.radio("Permission mode", ["Edit existing role", "Add new role"], horizontal=True, key="admin_perm_mode", label_visibility="collapsed")
        selected_role = ""
        current_perm = pd.Series(dtype=object)
        role_options = sorted([r for r in permissions_df.get("Role", pd.Series(dtype=str)).astype(str).str.strip().tolist() if r]) if not permissions_df.empty else []
        if mode == "Edit existing role":
            if role_options:
                selected_role = st.selectbox("Select role", role_options, key="admin_perm_role_select")
                match = permissions_df[permissions_df["Role"].astype(str).str.strip() == selected_role]
                if not match.empty:
                    current_perm = match.iloc[0]
            else:
                st.info("No roles found.")
        role_name_default = selected_role if mode == "Edit existing role" else ""
        st.markdown("### Permissions")
        role_name = st.text_input("Role", value=role_name_default, disabled=(mode == "Edit existing role"), key=f"admin_role_name_{mode}_{selected_role}")
        st.caption("YES = visible and available. NO = completely hidden and blocked for this role.")
        permission_values = {}
        cols = st.columns(3)
        for i, col_name in enumerate(permission_cols):
            current_value = str(current_perm.get(col_name, "NO") if not current_perm.empty else "NO").strip().upper()
            default_flag = current_value in ["YES", "Y", "DA", "TRUE", "1"]
            with cols[i % 3]:
                permission_values[col_name] = st.checkbox(col_name, value=default_flag, key=f"perm_{col_name}_{mode}_{selected_role}")
        if st.button("Save Role Permissions", type="primary", use_container_width=True, key="save_role_permissions", disabled=not can_admin_edit):
            try:
                save_admin_role_permissions(role_name, permission_values, current_perm.get("_row", None) if mode == "Edit existing role" and not current_perm.empty else None)
                load_admin_permissions_data.clear()
                load_users_and_permissions.clear()
                st.success("Role permissions saved successfully.")
            except Exception as e:
                st.error("Permissions could not be saved.")
                st.write(e)
        st.markdown("### Current role permissions")
        if not permissions_df.empty:
            display_perm = permissions_df[[c for c in permissions_df.columns if c != "_row"]].copy()
            st.dataframe(display_perm, use_container_width=True)




def _merge_overlap_segments(segments):
    """Return merged datetime segments so overlap minutes are subtracted once."""
    if not segments:
        return []
    merged = []
    for start_dt, end_dt in sorted(segments, key=lambda item: (item[0], item[1])):
        if not merged or start_dt > merged[-1][1]:
            merged.append([start_dt, end_dt])
        elif end_dt > merged[-1][1]:
            merged[-1][1] = end_dt
    return merged


def _apply_enva_overlap_rules(intervals):
    """Apply ENVA once per merged overlap segment and return copied records."""
    result = [dict(item) for item in intervals]
    result.sort(key=lambda item: (item["start"], item["end"], item.get("row", 0)))
    for current in result:
        overlaps = []
        for later in result:
            if later["start"] <= current["start"]:
                continue
            overlap_start = max(current["start"], later["start"])
            overlap_end = min(current["end"], later["end"])
            if overlap_end > overlap_start:
                overlaps.append((overlap_start, overlap_end))
        merged = _merge_overlap_segments(overlaps)
        overlap_minutes = sum(
            (end_dt - start_dt).total_seconds() / 60 for start_dt, end_dt in merged
        )
        enva_minutes = ENVA_MINUTES * len(merged)
        current["effective"] = max(current["calc"] - overlap_minutes - enva_minutes, 0)
    return result


def recalculate_enva_for_technician_day(assigned_to, start_date_value):
    """Recalculate effective minutes for all completed activities for one technician/day.

    Rule: when a later interval overlaps an earlier interval, reduce the earlier interval by
    overlap minutes + ENVA_MINUTES. The later interval keeps its calculated duration.
    """
    migrate_work_ticket_ids()
    activity_df, errors = load_task_activity_data()
    if errors or activity_df.empty:
        return

    date_norm = parse_mixed_datetime(start_date_value)
    if pd.isna(date_norm):
        return
    date_key = date_norm.strftime("%d.%m.%Y")

    df = activity_df.copy()
    df["_date_key"] = parse_mixed_datetime_series(df["Start_Date"]).dt.strftime("%d.%m.%Y")
    wanted_person = _normalize_name_key(assigned_to)
    mask = (
        df["Assigned_To"].astype(str).map(_normalize_name_key).eq(wanted_person)
        & df["_date_key"].eq(date_key)
    )
    day_df = df[mask].copy()
    if day_df.empty:
        return

    intervals = []
    for _, r in day_df.iterrows():
        end_date_value = r.get("End_Date", "") or r.get("Start_Date", "")
        st_dt = _parse_task_datetime(r.get("Start_Date", ""), r.get("Start_Time", ""))
        en_dt = _parse_task_datetime(end_date_value, r.get("End_Time", ""))
        en_dt = _valid_task_end(st_dt, en_dt)
        if st_dt is None or en_dt is None:
            continue
        calc = (en_dt - st_dt).total_seconds() / 60
        intervals.append({
            "row": int(r["_row"]),
            "record": r.to_dict(),
            "start": st_dt,
            "end": en_dt,
            "calc": calc,
            "effective": calc,
        })

    # Equal-start records have no objective "later" activity. Treating exact
    # duplicates as later previously zeroed an otherwise valid interval.
    intervals = _apply_enva_overlap_rules(intervals)

    activity_live_context = _live_sheet_records(
        TASK_ACTIVITY_SHEET_NAME, TASK_ACTIVITY_REQUIRED_COLUMNS
    )
    activity_changes = [
        {
            "identity": _activity_identity(item["record"]),
            "updates": {
                "Calculated_Duration": round(item["calc"], 2),
                "Effective_Duration": round(item["effective"], 2),
            },
        }
        for item in intervals
    ]
    if activity_changes:
        _batch_update_sheet_records(
            TASK_ACTIVITY_SHEET_NAME,
            activity_changes,
            TASK_ACTIVITY_REQUIRED_COLUMNS,
            live_context=activity_live_context,
        )

    # Refresh only Work Ticket data and update totals by stable Task_ID.
    clear_work_ticket_cache()
    activity_df, _ = load_task_activity_data()
    task_df, _ = load_tasks_data()
    if activity_df.empty or task_df.empty:
        return
    completed = activity_df[
        activity_df["Assigned_To"].astype(str).map(_normalize_name_key).eq(wanted_person)
    ].copy()
    relevant_tasks = task_df[
        task_df["Assigned_To"].astype(str).map(_normalize_name_key).eq(wanted_person)
    ].copy()
    task_changes = []
    for _, task in relevant_tasks.iterrows():
        task_id = str(task.get("Task_ID", "") or "").strip()
        if task_id:
            task_acts = completed[
                completed["Task_ID"].astype(str).str.strip().eq(task_id)
            ].copy()
        else:
            same_link_tasks = relevant_tasks[
                relevant_tasks.apply(lambda row: _task_link_key(row) == _task_link_key(task), axis=1)
            ]
            if len(same_link_tasks) != 1:
                continue
            task_acts = completed[
                completed.apply(lambda row: _task_link_key(row) == _task_link_key(task), axis=1)
            ].copy()
        if task_acts.empty:
            continue
        calc_total = pd.to_numeric(task_acts["Calculated_Duration"], errors="coerce").fillna(0).sum()
        eff_total = pd.to_numeric(task_acts["Effective_Duration"], errors="coerce").fillna(0).sum()
        task_changes.append({
            "identity": _task_identity(task),
            "updates": {
                "Calculated_Duration": round(calc_total, 2),
                "Effective_Duration": round(eff_total, 2),
            },
        })
    if task_changes:
        _batch_update_sheet_records(
            TASKS_SHEET_NAME,
            task_changes,
            TASK_REQUIRED_COLUMNS,
            live_context=_live_sheet_records(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS),
        )


def _task_activity_lookup_keys(row):
    """Return ID and name keys so legacy activities without Technician_ID still match."""
    task_id = str(row.get("Task_ID", "") or "").strip()
    tech_id = str(row.get("Assigned_Technician_ID", "") or "").strip().upper()
    assigned = _normalize_name_key(row.get("Assigned_To", ""))
    title = str(row.get("Task_Title", "") or "").strip().casefold()
    keys = []
    if task_id:
        keys.append(f"TASK:{task_id}")
    if tech_id:
        keys.append(f"ID:{tech_id}||{title}")
    if assigned:
        keys.append(f"NAME:{assigned}||{title}")
    return keys


def _build_task_activity_time_bounds(activity_df):
    """Build first-start / last-end lookup for closed-task card fallback.

    This makes historical completed tasks show timestamps immediately even if they
    were closed before v9.4.2, when TASKS did not persist the activity start/end.
    """
    bounds = {}
    if activity_df is None or activity_df.empty:
        return bounds
    for _, row in activity_df.iterrows():
        keys = _task_activity_lookup_keys(row)
        if not keys:
            continue
        start_dt = _parse_task_datetime(row.get("Start_Date", ""), row.get("Start_Time", ""))
        end_date_value = row.get("End_Date", "") or row.get("Start_Date", "")
        end_dt = _parse_task_datetime(end_date_value, row.get("End_Time", ""))
        for key in keys:
            current = bounds.setdefault(key, {"start": None, "end": None})
            if start_dt is not None and (current["start"] is None or start_dt < current["start"]):
                current["start"] = start_dt
            if end_dt is not None and (current["end"] is None or end_dt > current["end"]):
                current["end"] = end_dt
    return bounds


def _format_task_card_datetime(date_value, time_value):
    """Format a task timestamp for compact Kanban display."""
    date_text = ""
    parsed_date = parse_mixed_datetime(date_value)
    if not pd.isna(parsed_date):
        date_text = parsed_date.strftime("%d.%m.%Y")
    time_text = str(time_value or "").strip()
    if time_text:
        parsed_time = pd.to_datetime(time_text, errors="coerce")
        if not pd.isna(parsed_time):
            time_text = parsed_time.strftime("%H:%M")
    return " ".join(x for x in [date_text, time_text] if x).strip()


def render_task_card(task_row, idx_suffix, activity_bounds=None):
    """Display a Work Ticket card without Start/Stop buttons.

    Task card displays assignment and accumulated duration. Time entries are added later through Task Activity.
    Admin users can delete the task regardless of status.
    """
    status = str(task_row.get("Status", "Open") or "Open").strip()
    title = str(task_row.get("Task_Title", "") or "").strip()
    assigned = str(task_row.get("Assigned_To", "") or "").strip()
    assigned_tech_id = str(task_row.get("Assigned_Technician_ID", "") or "").strip()
    priority = str(task_row.get("Task_Duration", task_row.get("Task_Priority", task_row.get("Priority", ""))) or "").strip()
    process = str(task_row.get("Process", "") or "").strip()
    calc = task_row.get("Calculated_Duration", "")
    eff = task_row.get("Effective_Duration", "")
    completed = status.upper() in ["CLOSED", "COMPLETED"]
    started_at = _format_task_card_datetime(task_row.get("Start_Date", ""), task_row.get("Start_Time", ""))
    finished_at = _format_task_card_datetime(task_row.get("End_Date", ""), task_row.get("End_Time", ""))
    if completed and activity_bounds and (not started_at or not finished_at):
        fallback = {}
        for lookup_key in _task_activity_lookup_keys(task_row):
            if lookup_key in activity_bounds:
                fallback = activity_bounds[lookup_key]
                break
        if not started_at and fallback.get("start") is not None:
            started_at = fallback["start"].strftime("%d.%m.%Y %H:%M")
        if not finished_at and fallback.get("end") is not None:
            finished_at = fallback["end"].strftime("%d.%m.%Y %H:%M")
    time_line = ""
    if completed and (started_at or finished_at):
        time_line = (
            '<div class="ticket-line">'
            f'Started: {html.escape(started_at or "—")} · '
            f'Finished: {html.escape(finished_at or "—")}'
            '</div>'
        )
    elif started_at:
        time_line = f'<div class="ticket-line">Početak: <b>{html.escape(started_at)}</b></div>'

    prio_upper = priority.upper()
    prio_color = {"LOW": "#22C55E", "MEDIUM": "#F59E0B", "HIGH": "#F97316", "CRITICAL": "#EF4444"}.get(prio_upper, "#64748B")
    prio_status = {"LOW": "ok", "MEDIUM": "warn", "HIGH": "warn", "CRITICAL": "alarm"}.get(prio_upper, "")
    status_chip = {"OPEN": ("Otvoren", "info"), "IN PROGRESS": ("U toku", "warn"), "COMPLETED": ("Završen", "ok"),
                   "CLOSED": ("Završen", "ok")}.get(status.upper(), (status, ""))

    def _minutes_text(value):
        try:
            minutes = float(str(value).replace(",", "."))
        except (TypeError, ValueError):
            return "—"
        if minutes <= 0:
            return "—"
        return f"{int(minutes // 60)} h {int(round(minutes % 60)):02d} min" if minutes >= 60 else f"{int(round(minutes))} min"

    meta = ui.chip(status_chip[0], status_chip[1]) + (ui.chip(priority or "—", prio_status, dot=True) if priority else "") + (ui.chip(process) if process else "")
    st.markdown(
        f'<div class="ticket-card" style="--prio-color:{prio_color}">'
        f'<div class="ticket-title">{html.escape(title)}</div>'
        f'<div class="ticket-meta">{meta}</div>'
        f'<div class="ticket-line">👤 <b>{html.escape(assigned)}</b>{(" · " + html.escape(assigned_tech_id)) if assigned_tech_id else ""}</div>'
        f'<div class="ticket-line">⏱ Trajanje: <b>{_minutes_text(calc)}</b> · efektivno <b>{_minutes_text(eff)}</b></div>'
        f"{time_line}"
        "</div>",
        unsafe_allow_html=True,
    )

    is_admin = str(_session_user().get("role", "")).strip().lower() == "admin"
    if is_admin and can_edit_module("Work Tickets"):
        confirm_key = f"confirm_delete_task_{idx_suffix}"
        confirm_delete = st.checkbox("Confirm delete", key=confirm_key)
        if st.button("🗑️ Delete task", key=f"delete_task_btn_{idx_suffix}", disabled=not confirm_delete, use_container_width=True):
            deleted_tasks, deleted_activities, skipped_legacy = delete_work_ticket_and_related_activity(task_row)
            st.success(f"Task obrisan. Obrisano taskova: {deleted_tasks}, aktivnosti: {deleted_activities}.")
            if skipped_legacy:
                st.warning(
                    f"{skipped_legacy} starih aktivnosti bez jednoznačnog Task_ID nije obrisano radi zaštite podataka."
                )
            st.rerun()



def render_create_my_task_panel():
    """Allow a technician/user without full access to create a task only for himself/herself.

    Create My Task is available directly from Kanban. Assignment fields are hidden and
    resolved from the logged-in user's Technician_ID. Optional time entry controls the
    task master status:
    - no time -> Open
    - start date/time only -> In Progress
    - start + end date/time -> Completed
    """
    if _work_ticket_full_access() or not can_edit_module("Work Tickets"):
        return

    current_tech_id = _get_current_user_technician_id()
    current_tech_name = _get_current_user_technician_name()
    lookup = _get_technician_lookup()
    process_options = get_task_process_options()

    if not current_tech_id or not current_tech_name:
        st.error("Tvoj korisnik nije povezan sa Technician_ID. Admin mora da popuni Technician_ID u User&Password sheet-u.")
        return

    current_email = (
        lookup["id_to_email"].get(str(current_tech_id).strip().upper(), "")
        or str(_session_user().get("email", "") or "").strip()
    )

    st.markdown("### My Tasks")

    if "show_create_my_task_form" not in st.session_state:
        st.session_state["show_create_my_task_form"] = False

    if st.button("＋\nAdd task", key="create_my_task_toggle", help="Create a new task for yourself"):
        st.session_state["show_create_my_task_form"] = not st.session_state["show_create_my_task_form"]

    if st.session_state.get("show_create_my_task_form", False):
        st.caption("Kreiraš task samo za sebe. Assigned To, e-mail i Technician ID aplikacija popunjava automatski.")
        st.info(f"Assigned to: {current_tech_name} ({current_tech_id})")

        start_immediately = st.checkbox(
            "Start immediately / unesi vreme odmah",
            value=bool(st.session_state.get("self_task_start_now", False)),
            key="self_task_start_now",
        )

        _consume_form_reset("create_my_task", [
            "self_task_title", "self_task_description", "self_task_start_time_text",
            "self_task_end_date", "self_task_end_time_text",
        ])
        with st.form("create_my_task_form", clear_on_submit=False):
            process = st.selectbox("Process", process_options, key="self_task_process")
            title = st.text_input("Task Title", key="self_task_title")
            priority = st.selectbox("Priority", ["Low", "Medium", "High", "Critical"], index=1, key="self_task_priority")
            description = st.text_area("Description / Note", value="", key="self_task_description")

            if start_immediately:
                st.caption("Ako uneseš samo početak, task ide u In Progress. Ako uneseš početak i kraj, task se odmah zatvara kao Completed.")
                d1_col, t1_col = st.columns(2)
                with d1_col:
                    start_date_text = st.text_input("Start Date", value=date.today().strftime("%d.%m.%Y"), key="self_task_start_date")
                with t1_col:
                    start_time_text = st.text_input("Start Time", value="08:00", key="self_task_start_time_text", help="Format: HH:MM")
                d2_col, t2_col = st.columns(2)
                with d2_col:
                    end_date_text = st.text_input("End Date", value="", key="self_task_end_date", help="Format: DD.MM.YYYY")
                with t2_col:
                    end_time_text = st.text_input("End Time", value="", key="self_task_end_time_text", help="Format: HH:MM")
            else:
                start_date_text = start_time_text = end_date_text = end_time_text = ""

            submitted = st.form_submit_button("Create My Task", use_container_width=True)

        if submitted:
            if not str(title or "").strip():
                st.error("Task nije kreiran. Task Title je obavezan.")
                return

            time_info = _validate_task_time_input(start_date_text, start_time_text, end_date_text, end_time_text) if start_immediately else {"has_start": False, "has_end": False, "errors": [], "calc_min": 0}
            if time_info.get("errors"):
                st.error("Task nije kreiran. " + " ".join(time_info["errors"]))
                return

            task_title = str(title).strip()
            if str(description or "").strip():
                task_title = f"{task_title} - {str(description).strip()}"
            _create_task_entry(
                assigned_technician_id=current_tech_id,
                assigned_to=current_tech_name,
                assigned_email=current_email,
                process=process,
                task_title=task_title,
                priority=priority,
                time_info=time_info,
                form_name="create_my_task",
            )

def _recent_duplicate_task(assigned_to, task_title, window_seconds=180):
    """True when the same task for the same person was created a moment ago (double tap)."""
    try:
        _, _, live_tasks = _live_sheet_records(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS)
    except Exception:
        return False
    wanted_person = _normalize_name_key(assigned_to)
    wanted_title = str(task_title or "").strip().casefold()
    now_dt = datetime.now()
    for record in live_tasks:
        if _normalize_name_key(record.get("Assigned_To", "")) != wanted_person:
            continue
        if str(record.get("Task_Title", "")).strip().casefold() != wanted_title:
            continue
        created = parse_mixed_datetime(record.get("Created_At", ""))
        if pd.notna(created) and abs((now_dt - created.to_pydatetime()).total_seconds()) <= window_seconds:
            return True
    return False


def _create_task_entry(*, assigned_technician_id, assigned_to, assigned_email, process, task_title, priority, time_info, form_name, reset_keys=None):
    """Create a task (and its activity when an end time is given) for both flows.

    The task row is the critical write; any follow-up (activity, ENVA, e-mails)
    that fails is reported as a warning, never as if the task were not saved.
    """
    has_start = bool(time_info.get("has_start"))
    has_end = bool(time_info.get("has_end"))
    calc_min = float(time_info.get("calc_min", 0) or 0)
    start_date_str = time_info["start_date"].strftime("%d.%m.%Y") if has_start else ""
    start_time_str = time_info["start_time"].strftime("%H:%M") if has_start else ""
    end_date_str = time_info["end_date"].strftime("%d.%m.%Y") if has_end else ""
    end_time_str = time_info["end_time"].strftime("%H:%M") if has_end else ""
    task_status = "Completed" if has_end else "In Progress" if has_start else "Open"
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    if _recent_duplicate_task(assigned_to, task_title):
        st.info("Isti task je upravo kreiran (dvostruki klik). Nije upisan dva puta.")
        return False

    try:
        headers = _ensure_sheet_headers(_get_kpi_worksheet(TASKS_SHEET_NAME), TASK_REQUIRED_COLUMNS)
        pr_col = _task_priority_column(headers)
    except Exception:
        pr_col = "Task_Priority"

    task_row = {
        "Task_ID": _new_task_id(),
        "Assigned_Technician_ID": assigned_technician_id,
        "Assigned_To": assigned_to,
        "Assigned_Email": assigned_email,
        "Process": process,
        "Task_Title": task_title,
        pr_col: priority,
        "Task_Priority": priority,
        "Status": task_status,
        "Start_Date": start_date_str,
        "Start_Time": start_time_str,
        "End_Date": end_date_str,
        "End_Time": end_time_str,
        "Calculated_Duration": calc_min,
        "Effective_Duration": calc_min,
        "Created_By": _current_user_display_name(),
        "Created_By_Email": _current_user_email(),
        "Created_At": now_str,
        "Closed_By": _current_user_display_name() if task_status == "Completed" else "",
        "Closed_At": now_str if task_status == "Completed" else "",
    }
    try:
        _append_dict_to_sheet(TASKS_SHEET_NAME, task_row, TASK_REQUIRED_COLUMNS)
    except Exception as exc:
        st.error(f"Task NIJE kreiran (Google Sheets greška). Pokušaj ponovo za minut. Detalj: {type(exc).__name__}: {exc}")
        return False

    warnings_after_save = []
    if has_end:
        activity_row = {
            "Activity_ID": _new_activity_id(),
            "Task_ID": task_row["Task_ID"],
            "Assigned_Technician_ID": assigned_technician_id,
            "Assigned_To": assigned_to,
            "Task_Title": task_title,
            "Start_Date": start_date_str,
            "Start_Time": start_time_str,
            "End_Date": end_date_str,
            "End_Time": end_time_str,
            "Calculated_Duration": calc_min,
            "Effective_Duration": calc_min,
        }
        try:
            _append_dict_to_sheet(TASK_ACTIVITY_SHEET_NAME, activity_row, TASK_ACTIVITY_REQUIRED_COLUMNS)
        except Exception as exc:
            warnings_after_save.append(
                f"Vreme rada NIJE upisano ({type(exc).__name__}). Unesi ga u Task Activity za ovaj task."
            )
        else:
            clear_work_ticket_cache()
            try:
                recalculate_enva_for_technician_day(assigned_to, start_date_str)
            except Exception as exc:
                warnings_after_save.append(f"ENVA preračun će se ponoviti kasnije ({type(exc).__name__}).")

    try:
        email_result = send_task_created_email(task_row) or {}
        if task_status == "Completed":
            send_task_completed_email(task_row, completed_by=_current_user_display_name(), completed_at=now_str, duration_min=calc_min)
        if email_result.get("failed", 0) > 0:
            warnings_after_save.append("E-mail nije poslat: " + "; ".join(email_result.get("errors", []))[:300])
    except Exception as exc:
        warnings_after_save.append(f"E-mail nije poslat ({type(exc).__name__}).")

    clear_work_ticket_cache()
    _safe_restore_login_session()
    warning = ("Zadatak JE kreiran. " + " ".join(warnings_after_save)) if warnings_after_save else ""
    _request_form_reset(form_name, "Zadatak je uspešno kreiran.", warning)
    st.rerun()
    return True


def _consume_form_reset(form_name, widget_keys):
    """Clear widget values on the run AFTER a successful save.

    Forms used clear_on_submit=True, which also wiped everything when the entry
    was rejected, so people had to retype and often gave up. Now values are kept
    on error and cleared only after a confirmed save.
    """
    flag = f"_reset_form_{form_name}"
    if st.session_state.pop(flag, False):
        for key in widget_keys:
            st.session_state.pop(key, None)
    message = st.session_state.pop(f"_form_success_{form_name}", None)
    if message:
        st.success(message)
    warning = st.session_state.pop(f"_form_warning_{form_name}", None)
    if warning:
        st.warning(warning)


def _request_form_reset(form_name, success_message, warning_message=""):
    st.session_state[f"_reset_form_{form_name}"] = True
    st.session_state[f"_form_success_{form_name}"] = success_message
    if warning_message:
        st.session_state[f"_form_warning_{form_name}"] = warning_message


def _activity_already_saved(task_id, start_date_str, start_time_str, end_date_str, end_time_str):
    """Protect against a double tap on Save (two identical rows)."""
    try:
        _, _, live_activities = _live_sheet_records(TASK_ACTIVITY_SHEET_NAME, TASK_ACTIVITY_REQUIRED_COLUMNS)
    except Exception:
        return False
    for record in live_activities:
        if str(record.get("Task_ID", "")).strip() != str(task_id).strip():
            continue
        same_start = _parse_task_datetime(record.get("Start_Date", ""), record.get("Start_Time", "")) == _parse_task_datetime(start_date_str, start_time_str)
        end_date_value = record.get("End_Date", "") or record.get("Start_Date", "")
        same_end = _parse_task_datetime(end_date_value, record.get("End_Time", "")) == _parse_task_datetime(end_date_str, end_time_str)
        if same_start and same_end:
            return True
    return False


def _save_task_activity_entry(*, assigned_to, selected_task, selected_task_id, task_title, time_info, close_after, is_admin, technician_lookup):
    """Save one Task Activity row; follow-up steps can never hide a saved entry."""
    start_date_str = time_info["start_date"].strftime("%d.%m.%Y")
    start_time_str = time_info["start_time"].strftime("%H:%M")
    end_date_str = time_info["end_date"].strftime("%d.%m.%Y")
    end_time_str = time_info["end_time"].strftime("%H:%M")
    calc_min = float(time_info.get("calc_min", 0) or 0)
    activity_technician_id = (
        str(selected_task.get("Assigned_Technician_ID", "") or "").strip().upper()
        if selected_task is not None else ""
    ) or technician_lookup["name_to_id"].get(str(assigned_to).strip(), "") or technician_lookup["name_to_id"].get(_normalize_name_key(assigned_to), "") or _get_current_user_technician_id()

    if _activity_already_saved(selected_task_id, start_date_str, start_time_str, end_date_str, end_time_str):
        st.info("Ova aktivnost je već sačuvana (isti task, početak i kraj). Nije upisana dva puta.")
        return False

    activity_row = {
        "Activity_ID": _new_activity_id(),
        "Task_ID": selected_task_id,
        "Assigned_Technician_ID": activity_technician_id,
        "Assigned_To": assigned_to,
        "Task_Title": task_title.strip(),
        "Start_Date": start_date_str,
        "Start_Time": start_time_str,
        "End_Date": end_date_str,
        "End_Time": end_time_str,
        "Calculated_Duration": calc_min,
        "Effective_Duration": calc_min,
    }
    try:
        _append_dict_to_sheet(TASK_ACTIVITY_SHEET_NAME, activity_row, TASK_ACTIVITY_REQUIRED_COLUMNS)
    except Exception as exc:
        st.error(f"Aktivnost NIJE upisana (Google Sheets greška). Pokušaj ponovo za minut. Detalj: {type(exc).__name__}: {exc}")
        return False
    clear_work_ticket_cache()

    warnings_after_save = []
    try:
        recalculate_enva_for_technician_day(assigned_to, start_date_str)
    except Exception as exc:
        warnings_after_save.append(f"ENVA preračun će se ponoviti kasnije ({type(exc).__name__}).")
    clear_work_ticket_cache()

    # TASKS.Status is the single source of truth. TASK_ACTIVITY stores history only.
    try:
        tasks_df_latest, _ = load_tasks_data()
        matching_tasks = tasks_df_latest[tasks_df_latest["Task_ID"].astype(str).str.strip().eq(selected_task_id)]
        if not is_admin:
            matching_tasks = matching_tasks[_tasks_match_logged_technician(matching_tasks)]
        new_status = "Completed" if close_after else "In Progress"
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        activity_start_dt = datetime.combine(time_info["start_date"], time_info["start_time"])
        activity_end_dt = datetime.combine(time_info["end_date"], time_info["end_time"])
        task_live_context = _live_sheet_records(TASKS_SHEET_NAME, TASK_REQUIRED_COLUMNS)
        for _, tr in matching_tasks.iterrows():
            if not _can_current_user_modify_task(tr):
                continue
            update_values = {"Status": new_status}
            # Keep the task master start as the earliest recorded start.
            existing_start_dt = _parse_task_datetime(tr.get("Start_Date", ""), tr.get("Start_Time", ""))
            if existing_start_dt is None or activity_start_dt < existing_start_dt:
                update_values["Start_Date"] = activity_start_dt.strftime("%d.%m.%Y")
                update_values["Start_Time"] = activity_start_dt.strftime("%H:%M")
            if close_after:
                # Closing timestamp shown on the Kanban card comes from the actual work entry,
                # not from the moment the Save button happened to be clicked.
                existing_end_date = tr.get("End_Date", "") or tr.get("Start_Date", "")
                existing_end_dt = _parse_task_datetime(existing_end_date, tr.get("End_Time", ""))
                if existing_end_dt is None or activity_end_dt > existing_end_dt:
                    update_values["End_Date"] = activity_end_dt.strftime("%d.%m.%Y")
                    update_values["End_Time"] = activity_end_dt.strftime("%H:%M")
                update_values["Closed_By"] = _current_user_display_name()
                update_values["Closed_At"] = now_str
            _update_sheet_cells(
                TASKS_SHEET_NAME,
                int(tr["_row"]),
                update_values,
                TASK_REQUIRED_COLUMNS,
                identity=_task_identity(tr),
                live_context=task_live_context,
            )
            if close_after:
                tr_dict = tr.to_dict()
                tr_dict.update(update_values)
                try:
                    send_task_completed_email(tr_dict, completed_by=_current_user_display_name(), completed_at=now_str, duration_min=calc_min)
                except Exception as exc:
                    warnings_after_save.append(f"E-mail o završetku nije poslat ({type(exc).__name__}).")
    except Exception as exc:
        warnings_after_save.append(f"Status taska nije osvežen: {type(exc).__name__}: {exc}")
    clear_work_ticket_cache()
    _safe_restore_login_session()
    message = "Aktivnost je upisana. Trajanje i ENVA korekcija su preračunati."
    warning = ("Aktivnost JE sačuvana. " + " ".join(warnings_after_save)) if warnings_after_save else ""
    _request_form_reset("task_activity", message, warning)
    st.rerun()
    return True


def render_work_tickets_module():

    require_module_access("Work Tickets", ["My_Tasks", "Work_Tickets", "Task", "Tasks"])
    can_edit_tickets = can_edit_module("Work Tickets")
    try:
        id_migration = migrate_work_ticket_ids()
        if is_admin_user(_session_user()) and id_migration.get("ambiguous_legacy_activities", 0):
            st.warning(
                f"{id_migration['ambiguous_legacy_activities']} starih aktivnosti nije automatski povezano "
                "jer postoji više taskova istog tehničara sa istim naslovom. Podaci nisu menjani niti brisani."
            )
    except Exception as exc:
        can_edit_tickets = False
        st.error(
            "Zaštitna migracija Task_ID/Activity_ID trenutno nije uspela. Modul je prebačen u read-only "
            f"da ne bi došlo do upisa u pogrešan red: {type(exc).__name__}: {exc}"
        )
    if not can_edit_tickets:
        st.info("Read-only access: taskovi i istorija su vidljivi, ali kreiranje, unos vremena, promene i brisanje nisu dozvoljeni.")

    # Optimized navigation: Streamlit tabs render all tab contents, so they caused
    # unnecessary Google Sheets reads. Radio navigation renders only the selected view.
    can_manage_all_tickets = _work_ticket_full_access() and can_edit_tickets
    available_views = ["Kanban Board", "Task Activity"]
    if can_manage_all_tickets:
        available_views.insert(1, "New Task")
    if st.session_state.get("work_tickets_view") not in available_views:
        st.session_state["work_tickets_view"] = available_views[0]

    view_labels = {"Kanban Board": "🗂 Kanban tabla", "New Task": "➕ Novi zadatak", "Task Activity": "⏱ Unos vremena rada"}
    view = st.radio(
        "Work Tickets view",
        available_views,
        horizontal=True,
        label_visibility="collapsed",
        key="work_tickets_view",
        format_func=lambda option: view_labels.get(option, option),
    )

    if view == "New Task":
        if not can_manage_all_tickets:
            st.warning("New Task je dostupan samo za Admin / Manager / Engineer role.")
            st.stop()
        st.subheader("New Task")
        st.caption("Admin / ovlašćeni korisnik može da dodeli task. Ako se odmah unese vreme, status se automatski određuje.")
        email_map, technician_options = _get_technician_email_map()
        technician_lookup = _get_technician_lookup()
        process_options = get_task_process_options()

        assigned_options = technician_options if technician_options else [""]
        previous_assigned_to = st.session_state.get("new_task_previous_assigned_to", "")
        assigned_to = st.selectbox("Assigned To", assigned_options, key="new_task_assigned_to")
        assigned_technician_id = technician_lookup["name_to_id"].get(str(assigned_to).strip(), "") or technician_lookup["name_to_id"].get(_normalize_name_key(assigned_to), "")
        auto_assigned_email = (
            technician_lookup["id_to_email"].get(str(assigned_technician_id).strip().upper(), "")
            or email_map.get(str(assigned_to).strip(), "")
            or email_map.get(_normalize_name_key(assigned_to), "")
        )
        if (str(assigned_to) != str(previous_assigned_to)) or ("new_task_assigned_email" not in st.session_state):
            st.session_state["new_task_assigned_email"] = auto_assigned_email
            st.session_state["new_task_previous_assigned_to"] = str(assigned_to)

        assigned_email = st.text_input(
            "Assigned Email",
            value=st.session_state.get("new_task_assigned_email", auto_assigned_email),
            key="new_task_assigned_email",
            help="Auto-filled from Technicians sheet. You can type it manually if it is missing."
        ).strip()

        add_activity_now = st.checkbox(
            "Unesi vreme rada odmah",
            value=bool(st.session_state.get("new_task_add_activity_now", False)),
            key="new_task_add_activity_now",
            help="Ako uneseš samo početak, task ide u In Progress. Ako uneseš početak i kraj, task ide u Completed."
        )

        _consume_form_reset("new_task", [
            "new_task_title", "new_task_start_time_text", "new_task_end_date", "new_task_end_time_text",
        ])
        with st.form("new_task_form", clear_on_submit=False):
            process = st.selectbox("Process", process_options, key="new_task_process")
            title = st.text_input("Task Title", key="new_task_title")
            priority = st.selectbox("Priority", ["Low", "Medium", "High", "Critical"], index=1, key="new_task_priority")

            if add_activity_now:
                d1_col, t1_col = st.columns(2)
                with d1_col:
                    new_start_date_text = st.text_input("Start Date", value=date.today().strftime("%d.%m.%Y"), key="new_task_start_date")
                with t1_col:
                    new_start_time_text = st.text_input("Start Time", value="08:00", key="new_task_start_time_text", help="Format: HH:MM")
                d2_col, t2_col = st.columns(2)
                with d2_col:
                    new_end_date_text = st.text_input("End Date", value="", key="new_task_end_date", help="Format: DD.MM.YYYY")
                with t2_col:
                    new_end_time_text = st.text_input("End Time", value="", key="new_task_end_time_text", help="Format: HH:MM")
            else:
                new_start_date_text = new_start_time_text = new_end_date_text = new_end_time_text = ""

            submitted = st.form_submit_button("Create Task", use_container_width=True)

        if submitted:
            if not assigned_to or not str(title or "").strip():
                st.error("Task nije kreiran. Assigned To i Task Title su obavezni.")
            else:
                time_info = _validate_task_time_input(new_start_date_text, new_start_time_text, new_end_date_text, new_end_time_text) if add_activity_now else {"has_start": False, "has_end": False, "errors": [], "calc_min": 0}
                if time_info.get("errors"):
                    st.error("Task nije kreiran. " + " ".join(time_info["errors"]))
                    return

                if not assigned_email:
                    st.warning("Assigned Email je prazan. Task će biti kreiran, ali e-mail notifikacija neće biti poslata za ovaj task.")

                _create_task_entry(
                    assigned_technician_id=assigned_technician_id,
                    assigned_to=assigned_to,
                    assigned_email=assigned_email,
                    process=process,
                    task_title=str(title).strip(),
                    priority=priority,
                    time_info=time_info,
                    form_name="new_task",
                )

    elif view == "Kanban Board":
        st.subheader("Kanban Board")
        if not _work_ticket_full_access() and can_edit_tickets:
            render_create_my_task_panel()
        tasks_df, task_errors = load_tasks_data()
        if task_errors:
            st.error("Ne mogu da učitam TASKS sheet. Ako je Google limit privremeno dostignut, sačekaj oko minut; aplikacija sada automatski usporava i ponavlja zahtev.")
            st.write(task_errors)
            st.stop()

        tasks_df = _filter_tasks_for_logged_user(tasks_df)

        if tasks_df.empty:
            if _work_ticket_full_access():
                st.info("Nema taskova. Kreiraj prvi task u delu New Task.")
            else:
                st.info("Nema taskova dodeljenih tvom korisniku. Možeš da kreiraš svoj task kroz Create My Task na Kanbanu.")
        else:
            # One cached activity read lets historical completed cards show their
            # real first-start and last-end even when old TASKS rows have empty time fields.
            activity_bounds = {}
            try:
                activity_for_cards, _ = load_task_activity_data()
                activity_bounds = _build_task_activity_time_bounds(activity_for_cards)
            except Exception:
                activity_bounds = {}

            status_upper_all = tasks_df["Status"].astype(str).str.strip().str.upper()
            open_count = int(status_upper_all.eq("OPEN").sum())
            progress_count = int(status_upper_all.eq("IN PROGRESS").sum())
            closed_count = int(status_upper_all.isin(["CLOSED", "COMPLETED"]).sum())
            total_minutes = pd.to_numeric(tasks_df["Calculated_Duration"].astype(str).str.replace(",", ".", regex=False), errors="coerce").fillna(0).sum()
            st.markdown(ui.kpi_grid([
                ui.kpi_card("Otvoreni", str(open_count), "", "info", "čekaju početak"),
                ui.kpi_card("U toku", str(progress_count), "", "warn" if progress_count else "neutral", "započeti zadaci"),
                ui.kpi_card("Završeni", str(closed_count), "", "ok", "ukupno"),
                ui.kpi_card("Evidentirano", ui.format_number(total_minutes / 60, 1), "h", "neutral", "zbir trajanja taskova"),
            ]), unsafe_allow_html=True)

            c_open, c_prog, c_closed = st.columns(3)
            columns = [("Open", c_open), ("In Progress", c_prog), ("Closed", c_closed)]
            column_titles = {"Open": ("Otvoreno", "#22D3EE"), "In Progress": ("U toku", "#F59E0B"), "Closed": ("Završeno", "#22C55E")}
            for status_name, col in columns:
                with col:
                    status_upper = tasks_df["Status"].astype(str).str.strip().str.upper()
                    if status_name.upper() == "CLOSED":
                        status_tasks = tasks_df[status_upper.isin(["CLOSED", "COMPLETED"])].copy()
                        # Newest finished first; long history goes into an expander.
                        status_tasks["_sort"] = status_tasks["Closed_At"].map(parse_mixed_datetime)
                        status_tasks = status_tasks.sort_values("_sort", ascending=False, na_position="last")
                    else:
                        status_tasks = tasks_df[status_upper.eq(status_name.upper())].copy()
                    title_text, title_color = column_titles[status_name]
                    st.markdown(
                        f'<div class="kanban-head" style="--kanban-color:{title_color}">'
                        f'<span class="kanban-title">{title_text}</span>'
                        f'<span class="kanban-count">{len(status_tasks)}</span></div>',
                        unsafe_allow_html=True,
                    )
                    if status_tasks.empty:
                        st.caption("Nema zadataka")
                    visible_limit = 12 if status_name == "Closed" else len(status_tasks)
                    for position, (_, task) in enumerate(status_tasks.iterrows()):
                        if position == visible_limit:
                            break
                        render_task_card(task, f"{status_name}_{int(task['_row'])}", activity_bounds=activity_bounds)
                    if len(status_tasks) > visible_limit:
                        with st.expander(f"Starijih završenih: {len(status_tasks) - visible_limit}"):
                            for _, task in status_tasks.iloc[visible_limit:].iterrows():
                                render_task_card(task, f"{status_name}_{int(task['_row'])}", activity_bounds=activity_bounds)

    else:
        st.subheader("Task Activity")
        st.caption("Ovde tehničar unosi stvarno vreme rada na već kreiranom tasku. Jedan task može imati više aktivnosti.")

        tasks_df, task_errors = load_tasks_data()
        if task_errors:
            st.error("Ne mogu da učitam TASKS sheet. Ako je Google limit privremeno dostignut, sačekaj oko minut; aplikacija sada automatski usporava i ponavlja zahtev.")
            st.write(task_errors)
            st.stop()

        email_map, technician_options = _get_technician_email_map()
        technician_lookup = _get_technician_lookup()
        tasks_df = _filter_tasks_for_logged_user(tasks_df)
        if tasks_df.empty:
            if _work_ticket_full_access():
                st.info("Nema kreiranih taskova. Prvo kreiraj task u New Task.")
            else:
                st.info("Nema taskova dodeljenih tvom korisniku.")
        elif not can_edit_tickets:
            st.info("Unos aktivnosti je isključen za ovog korisnika. Istorija aktivnosti je dostupna ispod.")
        else:
            is_admin = _work_ticket_full_access()
            current_user_technician = _get_current_user_technician_name()
            current_user_technician_id = _get_current_user_technician_id()
            if is_admin:
                activity_assigned_options = technician_options if technician_options else sorted(tasks_df["Assigned_To"].dropna().astype(str).unique().tolist())
                activity_assigned_disabled = False
            else:
                activity_assigned_options = [current_user_technician] if current_user_technician else [""]
                activity_assigned_disabled = True
                if not current_user_technician or not current_user_technician_id:
                    st.error("Tvoj korisnik nije povezan sa Technician_ID u User&Password sheet-u. Popuni Technician_ID za ovog korisnika.")

            # Technician and task are chosen OUTSIDE the form. Inside a Streamlit
            # form the task list did not refresh after changing the technician,
            # so the saved activity could be rejected ("Task Title je obavezan")
            # or attached to the wrong task.
            _consume_form_reset("task_activity", ["activity_start_time_text", "activity_end_time_text", "activity_close_after"])
            assigned_to = st.selectbox("Assigned To", activity_assigned_options, key="activity_assigned_to", disabled=activity_assigned_disabled)
            if is_admin:
                wanted_assignee = _normalize_name_key(assigned_to)
                assigned_tasks = tasks_df[
                    tasks_df["Assigned_To"].astype(str).map(_normalize_name_key).eq(wanted_assignee)
                    & ~tasks_df["Status"].astype(str).str.strip().str.upper().isin(["CLOSED", "COMPLETED", "CANCELLED"])
                ].copy()
            else:
                assigned_tasks = tasks_df[
                    _tasks_match_logged_technician(tasks_df)
                    & ~tasks_df["Status"].astype(str).str.strip().str.upper().isin(["CLOSED", "COMPLETED", "CANCELLED"])
                ].copy()
            task_option_map = {
                str(row.get("Task_ID", "") or "").strip(): row
                for _, row in assigned_tasks.iterrows()
                if str(row.get("Task_ID", "") or "").strip()
            }
            task_options = list(task_option_map)
            if not task_options:
                st.info("Nema otvorenih taskova za izabranog tehničara. Kreiraj task ili izaberi drugog tehničara.")
            selected_task_id = st.selectbox(
                "Task Title",
                task_options if task_options else [""],
                key=f"activity_task_id_{_norm_key(assigned_to) or 'none'}",
                format_func=lambda task_id: (
                    f"{str(task_option_map[task_id].get('Task_Title', '')).strip()} "
                    f"· {task_id[-8:]}"
                ) if task_id in task_option_map else "",
            )
            selected_task = task_option_map.get(selected_task_id)
            task_title = str(selected_task.get("Task_Title", "") or "").strip() if selected_task is not None else ""

            with st.form("task_activity_form", clear_on_submit=False):
                d1_col, t1_col = st.columns(2)
                with d1_col:
                    start_date_text = st.text_input("Start Date", value=date.today().strftime("%d.%m.%Y"), key="activity_start_date", help="Npr. 23.10.2026")
                with t1_col:
                    start_time_text = st.text_input("Start Time", value="08:00", key="activity_start_time_text", help="Npr. 08:00 ili 8.00")
                d2_col, t2_col = st.columns(2)
                with d2_col:
                    end_date_text = st.text_input("End Date", value=date.today().strftime("%d.%m.%Y"), key="activity_end_date", help="Prazno = isti dan kao Start Date")
                with t2_col:
                    end_time_text = st.text_input("End Time", value="08:30", key="activity_end_time_text", help="Npr. 08:30")
                close_after = st.checkbox("Close task after this activity", value=False, key="activity_close_after")
                submitted_activity = st.form_submit_button("Save Activity", use_container_width=True)

            if submitted_activity:
                if not assigned_to or not task_title or not selected_task_id:
                    st.error("Aktivnost nije upisana: izaberi tehničara i task.")
                else:
                    time_info = _validate_task_time_input(start_date_text, start_time_text, end_date_text, end_time_text)
                    if time_info.get("errors") or not time_info.get("has_end"):
                        st.error("Aktivnost nije upisana. " + " ".join(time_info.get("errors", []) or ["Start and End Date/Time are mandatory for activity."]))
                    else:
                        _save_task_activity_entry(
                            assigned_to=assigned_to,
                            selected_task=selected_task,
                            selected_task_id=selected_task_id,
                            task_title=task_title,
                            time_info=time_info,
                            close_after=close_after,
                            is_admin=is_admin,
                            technician_lookup=technician_lookup,
                        )

        st.divider()
        st.markdown("### Activity History")
        activity_df, activity_errors = load_task_activity_data()
        if activity_errors:
            st.error("Ne mogu da učitam TASK_ACTIVITY sheet.")
            st.write(activity_errors)
            st.stop()
        if activity_df.empty:
            st.info("Nema aktivnosti.")
        else:
            show = activity_df.drop(columns=["_row"], errors="ignore").copy()
            st.dataframe(show, use_container_width=True)

MODULE_GROUPS = [
    ("Rad", ["Work_Tickets"]),
    ("Analitika", ["Uprava", "KPI_Process", "OEE", "Bottleneck", "Line_Verification"]),
    ("Sistem", ["Administration"]),
]


def render_app_header():
    user = st.session_state.get("user", {}) or {}
    now_text = datetime.now(ZoneInfo("Europe/Belgrade")).strftime("%d.%m.%Y %H:%M")
    chips = [
        ui.chip(f"👤 {user.get('full_name', '')}") if user.get("full_name") else "",
        ui.chip(now_text),
        ui.chip(APP_VERSION, "info"),
    ]
    st.markdown(
        '<div class="app-header">'
        f'<img class="app-logo" src="data:image/png;base64,{APP_LOGO_BASE64}" />'
        '<div class="app-title-wrap">'
        '<div class="app-title">Lianbo Project Performance Hub</div>'
        '<div class="app-subtitle">Project Technology Department · Work Tickets · KPI · OEE · BN · Line Verification</div>'
        "</div>"
        f'<div class="app-header-right">{"".join(chips)}</div>'
        "</div>",
        unsafe_allow_html=True,
    )


def render_page_header(module_name, extra_chips=()):
    """Consistent module title with icon, purpose and context chips."""
    module = get_module_config(module_name) or {}
    st.markdown(
        ui.page_header(module.get("icon", "📊"), "OEE & OLE" if module_name=="OEE" else module_name, module.get("description", ""), extra_chips),
        unsafe_allow_html=True,
    )

def _query_value(name, default=""):
    try:
        value = st.query_params.get(name, default)
        if isinstance(value, list):
            value = value[0] if value else default
        return str(value or default)
    except Exception:
        return default


def _automation_supplied_token():
    """Prefer a request header; keep the query token only for old schedulers."""
    try:
        headers = st.context.headers
        direct = str(headers.get("X-Automation-Token", "") or "").strip()
        if direct:
            return direct
        authorization = str(headers.get("Authorization", "") or "").strip()
        if authorization.lower().startswith("bearer "):
            return authorization[7:].strip()
    except Exception:
        return _query_value("token").strip()
    return _query_value("token").strip()


def is_automation_request():
    requested = _query_value("automation").strip().lower() in {"1", "true", "yes"}
    if not requested:
        return False
    configured_token = str(_get_secret_value("AUTOMATION_TOKEN", ("automation", "TOKEN"), default="") or "").strip()
    if not configured_token:
        # README: the token is optional. Previously a missing token silently
        # disabled ALL background work (Forms import, alerts), which is why
        # entries looked missing in KPI and alerts were never sent.
        return True
    supplied_token = _automation_supplied_token()
    return hmac.compare_digest(
        configured_token.encode("utf-8"), supplied_token.encode("utf-8")
    )


def _automation_token_configured():
    return bool(str(_get_secret_value("AUTOMATION_TOKEN", ("automation", "TOKEN"), default="") or "").strip())


@st.cache_resource
def _automation_run_state():
    return {"lock": threading.Lock(), "last_run": 0.0}


def _summarize_automation(result):
    """Short, name-free summary for the public automation page."""
    summary = {}
    for key, value in result.items():
        if isinstance(value, dict):
            summary[key] = {k: v for k, v in value.items() if k in {"status", "date", "total_added", "imported", "forms_added", "app_added", "downtime_added", "changes", "open_tasks", "initialized", "row_count"}}
            if "missing" in value:
                summary[key]["missing_count"] = len(value.get("missing") or [])
        else:
            summary[key] = value
    return summary


# Turbo separation: normal users never wait for database synchronization or four
# scheduled notification checks. GitHub Actions calls ?automation=1 in a dedicated session.
if is_automation_request():
    st.markdown("## Lianbo background automation")
    automation_result = {}
    run_state = _automation_run_state()
    # Protection against repeated/abusive calls: at most one run per 4 minutes.
    if time_module.time() - run_state["last_run"] < 240 or not run_state["lock"].acquire(blocking=False):
        st.info("Automation already ran in the last few minutes.")
        st.success("Automation checks completed.")
        st.stop()
    try:
        run_state["last_run"] = time_module.time()
        try:
            activity_status = get_all_activities_status()
            automation_result["activity_status"] = activity_status
            if activity_status.get("initialized"):
                automation_result["activity_sync"] = sync_all_activities(force=True)
        except Exception as exc:
            automation_result["activity_sync"] = {"status": "error", "error": str(exc)}
        try:
            automation_result["bn_forms_sync"] = sync_bn_forms_to_records()
        except Exception as exc:
            automation_result["bn_forms_sync"] = {"status": "error", "error": str(exc)}
        try:
            run_automatic_notification_checks()
            automation_result["missing_work_time"] = st.session_state.get("missing_work_time_check_result", {})
            automation_result["missing_bn"] = st.session_state.get("missing_bn_check_result", {})
            automation_result["open_task_reminder"] = st.session_state.get("open_task_reminder_result", {})
            automation_result["bn_deviation"] = st.session_state.get("bn_deviation_batch_result", {})
            automation_result["weekly_management_email"] = st.session_state.get("weekly_management_email_result", {})
        except Exception as exc:
            automation_result["notifications"] = {"status": "error", "error": str(exc)}
    finally:
        run_state["lock"].release()
    st.json(automation_result if _automation_token_configured() else _summarize_automation(automation_result))
    st.success("Automation checks completed.")
    st.stop()

try:
    _migrate_all_legacy_passwords()
except Exception as exc:
    st.error(
        "Bezbednosna migracija lozinki nije uspela; prijava je privremeno zaustavljena "
        "da lozinke ne bi ostale u običnom tekstu."
    )
    st.caption(f"{type(exc).__name__}: {exc}")
    st.stop()

require_login()
render_app_header()
if OUTDATED_SUPPORT_FILES and is_admin_user(st.session_state.get("user", {})):
    st.warning(
        "Neki pomoćni fajlovi u GitHub repozitorijumu su stari: "
        + ", ".join(OUTDATED_SUPPORT_FILES)
        + ". Aplikacija radi, ali zameni ih verzijom iz najnovijeg paketa (APP_VERSION) za pun izgled i zaštitu podataka."
    )
if getattr(GOOGLE_SHEETS_ENGINE, "recently_served_stale", lambda **_: False)(within_seconds=180):
    st.warning(
        "Google Sheets je trenutno preopterećen; deo prikaza može biti star do nekoliko minuta. "
        "Sačuvani unosi NISU izgubljeni — klikni 'Osveži sve module' za minut."
    )
current_user = st.session_state.get('user', {})
current_permissions = current_user.get('permissions', {})


# ===============================
# SIDEBAR / CONTROL PANEL TOGGLE
# ===============================
if "control_panel_visible" not in st.session_state:
    st.session_state["control_panel_visible"] = True

# Always calculate allowed modules, even when the control panel is hidden.
# A user sees only modules explicitly allowed in Authorisation/Permissions.
allowed_modules = user_allowed_modules(current_permissions, current_user)

if not allowed_modules:
    st.error("Korisnik nema dozvolu ni za jedan modul. Proveri Authorisation tab.")
    st.stop()

migration_report = st.session_state.pop("_all_activities_migration_report", None)
if migration_report:
    if migration_report.get("status") == "ok":
        st.success("ALL_ACTIVITIES je uspešno inicijalizovan.")
        r1, r2, r3, r4, r5 = st.columns(5)
        r1.metric("Forms imported", migration_report.get("forms_added", 0))
        r2.metric("App imported", migration_report.get("app_added", 0))
        r3.metric("Downtime imported", migration_report.get("downtime_added", 0))
        r4.metric("Duplicates skipped", migration_report.get("duplicates_skipped", 0))
        r5.metric("ALL_ACTIVITIES total", migration_report.get("all_total_after", 0))
        if migration_report.get("downtime_ignored_names"):
            st.info(
                "Downtime names outside active app technicians were ignored: "
                + ", ".join(migration_report["downtime_ignored_names"])
            )
        if migration_report.get("errors"):
            st.warning("Migracija je završena uz upozorenja:")
            st.write(migration_report["errors"])
    else:
        st.error("ALL_ACTIVITIES migracija nije uspela.")
        st.write(migration_report.get("errors", []))

if st.session_state.get("selected_module") not in allowed_modules:
    st.session_state["selected_module"] = allowed_modules[0]

# Mobile in-app menu. Hidden on desktop by CSS; visible on phone.
# Important: use buttons, not a hidden selectbox. A hidden selectbox keeps its old
# session value on desktop and can cancel normal sidebar clicks.
st.markdown('<div class="mobile-menu-title">☰ Menu</div>', unsafe_allow_html=True)
for module_name in allowed_modules:
    mobile_label = module_display_label(module_name)
    mobile_active = module_name == st.session_state.get("selected_module")
    if st.button(mobile_label, use_container_width=True, key=f"mobile_nav_{_norm_key(module_name)}",
                 type="primary" if mobile_active else "secondary"):
        st.session_state["selected_module"] = module_name
        st.rerun()

mobile_cols = st.columns(2)
with mobile_cols[0]:
    if st.button("🔄 Osveži", use_container_width=True, key="mobile_refresh_btn"):
        refresh_data()
with mobile_cols[1]:
    if st.button("Logout", use_container_width=True, key="mobile_logout_btn"):
        logout()

# Toggle button. When clicked, the control panel collapses/expands.
sidebar_visible = st.session_state.get("control_panel_visible", True)

if not sidebar_visible:
    st.markdown("""
    <style>
    section[data-testid="stSidebar"] {
        width: 92px !important;
        min-width: 92px !important;
        max-width: 92px !important;
    }
    section[data-testid="stSidebar"] > div:first-child {
        width: 92px !important;
        min-width: 92px !important;
        max-width: 92px !important;
        padding-left: 8px !important;
        padding-right: 8px !important;
    }
    section[data-testid="stSidebar"] button {
        min-width: 54px !important;
        width: 54px !important;
        padding-left: 0 !important;
        padding-right: 0 !important;
        border-radius: 16px !important;
        font-size: 20px !important;
    }
    section[data-testid="stSidebar"] .stButton {
        display: flex !important;
        justify-content: center !important;
    }
    </style>
    """, unsafe_allow_html=True)

if sidebar_visible:
    st.sidebar.markdown(
        '<div class="side-brand"><div class="side-brand-mark">PT</div>'
        '<div class="side-brand-text">Performance Hub<small>Project Technology</small></div></div>',
        unsafe_allow_html=True,
    )
control_button_label = "☰" if not sidebar_visible else "⇤ Sakrij meni"
control_button_help = "Prikaži meni" if not sidebar_visible else "Sakrij bočni meni"
if st.sidebar.button(control_button_label, use_container_width=True, key="toggle_control_panel_btn", help=control_button_help):
    st.session_state["control_panel_visible"] = not st.session_state["control_panel_visible"]
    st.rerun()

if sidebar_visible:
    st.sidebar.markdown(
        '<div class="user-badge">'
        f'<div class="user-avatar">{ui.esc(ui.initials(current_user.get("full_name", "")))}</div>'
        f'<div><div class="user-name">{ui.esc(current_user.get("full_name", ""))}</div>'
        f'<div class="user-role">{ui.esc(current_user.get("role", ""))}</div></div></div>',
        unsafe_allow_html=True,
    )

    # Grouped navigation; the active module is a highlighted (primary) button.
    remaining = list(allowed_modules)
    for group_label, access_keys in MODULE_GROUPS:
        group_modules = [
            m for m in allowed_modules
            if (get_module_config(m) or {}).get("access_key") in access_keys
        ]
        if not group_modules:
            continue
        st.sidebar.markdown(f'<div class="nav-group">{ui.esc(group_label)}</div>', unsafe_allow_html=True)
        for module_name in group_modules:
            remaining.remove(module_name)
            is_active = module_name == st.session_state.get("selected_module")
            if st.sidebar.button(
                module_display_label(module_name),
                use_container_width=True,
                key=f"btn_module_{module_name}",
                type="primary" if is_active else "secondary",
            ):
                st.session_state["selected_module"] = module_name
                st.rerun()
    for module_name in remaining:
        if st.sidebar.button(module_display_label(module_name), use_container_width=True, key=f"btn_module_{module_name}"):
            st.session_state["selected_module"] = module_name
            st.rerun()

    st.sidebar.markdown('<div class="nav-group">Alati</div>', unsafe_allow_html=True)
    if st.sidebar.button(
        "🔄 Osveži sve module",
        use_container_width=True,
        key="refresh_all",
        help="Briše sve data/resource cache-e i ponovo učitava podatke za KPI, Work Tickets, BN, OEE, Bottleneck, Line Verification i Administration.",
    ):
        refresh_data()
    if st.sidebar.button("↪ Odjava", use_container_width=True, key="logout_btn"):
        logout()
    if st.session_state.get("_global_refresh_at"):
        st.sidebar.markdown(
            f'<div class="side-foot">Osveženo: {ui.esc(st.session_state["_global_refresh_at"])}</div>',
            unsafe_allow_html=True,
        )
else:
    st.sidebar.markdown("<div style='height: 8px;'></div>", unsafe_allow_html=True)

if st.session_state.get("_global_refresh_notice"):
    st.toast(st.session_state.pop("_global_refresh_notice"), icon="✅")

selected_module = st.session_state["selected_module"]
current_module_config = get_module_config(selected_module)
if current_module_config:
    render_page_header(selected_module)

# Load KPI data only when KPI module is selected.
# This keeps OEE input fast and prevents unnecessary Google Sheets calls.
df_kpi = None
kpi_missing = []
kpi_load_error = None



# =========================
# OEE V18 CLEAN DASHBOARD HELPERS
# =========================
# v11: Serbian names; the main number first. IWON is private and is not offered here.
OEE_METRIC_OPTIONS = {
    "OEE mašine": "Machine_OEE_CT_%",
    "OEE fabrike (napredno)": "Plant_OEE_CT_%",
    "OEE mašine prema targetu (napredno)": "Machine_OEE_Target_%",
    "OEE fabrike prema targetu (napredno)": "Plant_OEE_Target_%",
}

OEE_METRIC_LABELS = {v: k.replace(" (napredno)", "") for k, v in OEE_METRIC_OPTIONS.items()}
OEE_METRIC_LABELS["IWON_OEE_%"] = "OEE IWON"


def get_oee_breakdown_cols(metric_col):
    if metric_col == "IWON_OEE_%":
        return [("Availability", "Availability"), ("Performance", "Performance"), ("Q-rate", "Quality")]
    if metric_col == "Machine_OEE_CT_%":
        return [
            ("Availability", "Machine_Availability_%"),
            ("Performance CT", "Machine_Performance_CT_%"),
            ("Quality", "Quality_%"),
        ]
    if metric_col == "Plant_OEE_CT_%":
        return [
            ("Availability", "Plant_Availability_%"),
            ("Performance CT", "Plant_Performance_CT_%"),
            ("Quality", "Quality_%"),
        ]
    if metric_col == "Machine_OEE_Target_%":
        return [
            ("Availability", "Machine_Availability_%"),
            ("Performance Target", "Performance_Target_%"),
            ("Quality", "Quality_Pcs_%"),
        ]
    return [
        ("Availability", "Plant_Availability_%"),
        ("Performance Target", "Performance_Target_%"),
        ("Quality", "Quality_Pcs_%"),
    ]


def get_oee_green_color(value):
    """Monochrome green scale for OEE KPI cards."""
    try:
        value = float(value)
    except Exception:
        value = 0.0
    if value < 70:
        return "#A8E6A3"
    if value < 80:
        return "#6FD36B"
    if value < 90:
        return "#34C759"
    return "#008F39"


def render_oee_progress_card(label, value, is_main=False, footer=None):
    """Return one compact HTML KPI card.

    Important: the returned HTML must not contain leading 4-space indentation,
    otherwise Streamlit/Markdown can render later cards as a code block.
    """
    try:
        value = float(value)
    except Exception:
        value = 0.0

    display_value = max(0, min(100, value))
    color = get_oee_green_color(display_value)
    main_class = " main" if is_main else ""
    footer_html = f'<div class="oee-card-footer">{footer}</div>' if footer else '<div class="oee-card-footer">&nbsp;</div>'

    return (
        f'<div class="oee-progress-card{main_class}">'
        f'<div class="oee-card-label">{label}</div>'
        f'<div class="oee-card-value">{display_value:.2f}%</div>'
        f'<div class="oee-progress-track">'
        f'<div class="oee-progress-fill" style="width:{display_value:.2f}%; background:{color};"></div>'
        f'</div>'
        f'{footer_html}'
        f'</div>'
    )


def show_oee_single_kpi_and_breakdown(summary_df, metric_col, key_prefix):
    if summary_df.empty:
        st.warning("Nema OEE podataka za izabrane filtere.")
        return

    row = summary_df.iloc[0]
    metric_label = OEE_METRIC_LABELS.get(metric_col, metric_col)
    breakdown = get_oee_breakdown_cols(metric_col)

    cards_html = '<div class="oee-card-row">'
    cards_html += render_oee_progress_card(metric_label, row.get(metric_col, 0), is_main=True, footer="Target: 85.00%")
    for label, col_name in breakdown:
        cards_html += render_oee_progress_card(label, row.get(col_name, 0))
    cards_html += '</div>'

    st.markdown(cards_html, unsafe_allow_html=True)

OEE_CHART_TARGET = 85.0


def get_oee_chart_status_color(value, target=OEE_CHART_TARGET):
    """Traffic-light color shared by every modern OEE chart."""
    try:
        value = float(value)
    except Exception:
        value = 0.0
    if value < 70:
        return "#EF4444"
    if value < float(target):
        return "#F59E0B"
    return "#22C55E"


def modern_oee_chart_title(title):
    """Turn legacy 'trend | period' titles into the cleaner dashboard format."""
    clean = str(title or "OEE chart").strip()
    clean = clean.replace(" trend | ", " Trend — ")
    clean = clean.replace(" Trend | ", " Trend — ")
    clean = clean.replace(" | ", " — ")
    return clean


def add_oee_target_line(fig, show_target=True):
    """Add the common 85% benchmark without covering the latest data point."""
    if not show_target:
        return fig
    fig.add_hline(
        y=OEE_CHART_TARGET,
        line_width=2,
        line_dash="dash",
        line_color="#FBBF24",
        annotation_text=f"TARGET {OEE_CHART_TARGET:.0f}%",
        annotation_position="top left",
        annotation_font=dict(color="#FBBF24", size=11, family="Segoe UI, Inter, Arial"),
        annotation_bgcolor="rgba(58,43,8,0.94)",
        annotation_bordercolor="#FBBF24",
        annotation_borderwidth=1,
        annotation_borderpad=4,
    )
    return fig


def plot_oee_bar(data, x_col, metric_col, title, key):
    if data.empty:
        st.warning("Nema podataka za chart.")
        return
    chart_df = data.copy()
    chart_df[metric_col] = pd.to_numeric(chart_df[metric_col], errors="coerce").fillna(0)
    values = chart_df[metric_col].tolist()
    colors = [get_oee_chart_status_color(value) for value in values]
    y_axis_range = calculate_dynamic_percent_axis(values + [OEE_CHART_TARGET], padding_down=10, hard_min=0, hard_max=100)

    fig = go.Figure(go.Bar(
        x=chart_df[x_col].astype(str).tolist(),
        y=values,
        marker=dict(color=colors, line=dict(color="rgba(255,255,255,0.72)", width=1.3)),
        hovertemplate=f"<b>%{{x}}</b><br>{OEE_METRIC_LABELS.get(metric_col, metric_col)}: %{{y:.2f}}%<extra></extra>",
    ))
    for category, value, color in zip(chart_df[x_col].astype(str).tolist(), values, colors):
        fig.add_annotation(
            x=category, y=value, text=f"<b>{value:.2f}%</b>", showarrow=False,
            yshift=17, bgcolor=color, bordercolor="#FFFFFF", borderwidth=1,
            borderpad=5, font=dict(color="#FFFFFF", size=11),
        )

    add_oee_target_line(
        fig,
        show_target=metric_col in OEE_METRIC_OPTIONS.values() and metric_col != "IWON_OEE_%",
    )
    fig.update_layout(
        title=modern_oee_chart_title(title),
        height=470,
        margin=dict(l=55, r=30, t=90, b=75),
        xaxis=dict(title=None, type="category", showgrid=False),
        yaxis=dict(title="OEE (%)", range=y_axis_range, ticksuffix="%", zeroline=False),
        showlegend=False,
        bargap=0.34,
    )
    fig = style_chart(fig)
    fig.update_layout(margin=dict(l=55, r=30, t=90, b=75))
    st.plotly_chart(fig, use_container_width=True, key=key)


def calculate_dynamic_percent_axis(values, padding_down=10, hard_min=0, hard_max=100):
    """Dynamic Y axis for percent KPI charts.

    Rule requested for OEE dashboard:
    - do not force 0-100 scale
    - start approximately 10 percentage points below the lowest shown value
    - allow raw CT values above 100% when capacity needs review
    """
    numeric = pd.to_numeric(pd.Series(values), errors="coerce").dropna()
    if numeric.empty:
        return [0, 100]

    min_val = float(numeric.min())
    y_min = max(hard_min, min_val - padding_down)
    y_max = hard_max if numeric.max() <= hard_max else float(numeric.max()) + 6

    # If the KPI is very low, keep a readable window.
    if y_max - y_min < 5:
        y_min = max(hard_min, y_max - 10)

    return [y_min, y_max]


def plot_oee_line(data, x_col, metric_col, title, key, x_axis_title="Dan / period"):
    if data.empty:
        st.warning("Nema podataka za chart.")
        return

    chart_df = data.copy()

    # Force chronological/order column before plotting.
    # Plotly categorical axes can otherwise follow sheet/input order.
    if "Chart_X_Order" in chart_df.columns:
        chart_df = chart_df.sort_values("Chart_X_Order").reset_index(drop=True)
    elif "Datum" in chart_df.columns:
        chart_df["Datum"] = parse_oee_date_series(chart_df["Datum"])
        chart_df = chart_df.sort_values("Datum").reset_index(drop=True)

    chart_df[metric_col] = pd.to_numeric(chart_df[metric_col], errors="coerce").fillna(0)
    category_order = chart_df[x_col].astype(str).tolist()
    y_values = chart_df[metric_col].tolist()
    is_oee_metric = metric_col in OEE_METRIC_OPTIONS.values()
    # IWON is itself a planned target and may change by CW, so a fixed 85% line would be misleading.
    show_target = is_oee_metric and metric_col != "IWON_OEE_%"
    axis_values = y_values + ([OEE_CHART_TARGET] if show_target else [])
    y_axis_range = calculate_dynamic_percent_axis(axis_values, padding_down=10, hard_min=0, hard_max=100)
    point_colors = [get_oee_chart_status_color(value) for value in y_values]
    line_color = "#38BDF8"

    fig = go.Figure()
    fig.add_trace(go.Scatter(
        x=category_order,
        y=y_values,
        mode="lines+markers",
        name=OEE_METRIC_LABELS.get(metric_col, metric_col),
        line=dict(color=line_color, width=4, shape="linear"),
        marker=dict(size=11, color=point_colors, line=dict(width=2, color="#FFFFFF")),
        fill="tozeroy",
        fillcolor="rgba(56,189,248,0.10)",
        hovertemplate=(
            f"<b>{x_axis_title}</b>: %{{x}}<br>"
            f"<b>{OEE_METRIC_LABELS.get(metric_col, metric_col)}</b>: %{{y:.2f}}%"
            "<extra></extra>"
        ),
    ))

    for category, value, color in zip(category_order, y_values, point_colors):
        fig.add_annotation(
            x=category, y=value, text=f"<b>{value:.2f}%</b>", showarrow=False,
            yshift=21, bgcolor=color, bordercolor="#FFFFFF", borderwidth=1,
            borderpad=5, font=dict(color="#FFFFFF", size=11),
        )

    add_oee_target_line(fig, show_target=show_target)

    if len(y_values) >= 2:
        delta = float(y_values[-1]) - float(y_values[0])
        delta_color = "#22C55E" if delta >= 0 else "#EF4444"
        fig.add_annotation(
            x=1, y=1.16, xref="paper", yref="paper", xanchor="right", yanchor="top",
            text=f"PERIOD CHANGE<br><b>{delta:+.2f} pp</b>", showarrow=False,
            align="right", bgcolor="rgba(9,21,37,0.92)", bordercolor=delta_color,
            borderwidth=1, borderpad=7, font=dict(color=delta_color, size=12),
        )

    for label, color in (
        ("Below 70%", "#EF4444"),
        ("70–84.99%", "#F59E0B"),
        ("Target achieved", "#22C55E"),
    ):
        fig.add_trace(go.Scatter(
            x=[None], y=[None], mode="markers", name=label,
            marker=dict(size=9, color=color, line=dict(width=1, color="#FFFFFF")),
            hoverinfo="skip",
        ))

    fig.update_layout(
        title=modern_oee_chart_title(title),
        height=500,
        margin=dict(l=55, r=30, t=105, b=90),
        xaxis=dict(
            title=None,
            type="category",
            categoryorder="array",
            categoryarray=category_order,
            showgrid=False,
        ),
        yaxis=dict(
            title="OEE (%)" if is_oee_metric else "%",
            range=y_axis_range,
            ticksuffix="%",
            zeroline=False,
        ),
        showlegend=True,
        legend=dict(
            orientation="h", yanchor="top", y=-0.18, xanchor="center", x=0.5,
            bgcolor="rgba(0,0,0,0)", font=dict(color="#CBD5E1", size=11),
        ),
    )

    fig = style_chart(fig)
    fig.update_layout(
        margin=dict(l=55, r=30, t=105, b=90),
        legend=dict(
            orientation="h", yanchor="top", y=-0.18, xanchor="center", x=0.5,
            bgcolor="rgba(0,0,0,0)", font=dict(color="#CBD5E1", size=11),
        ),
    )
    fig.update_xaxes(
        showline=True,
        linewidth=1,
        linecolor="rgba(148, 163, 184, 0.45)",
        tickfont=dict(color="#E5E7EB", size=13),
    )
    fig.update_yaxes(
        showline=True,
        linewidth=1,
        linecolor="rgba(148, 163, 184, 0.45)",
        tickfont=dict(color="#E5E7EB", size=13),
    )


    st.plotly_chart(fig, use_container_width=True, key=key)


def plot_oee_components_bar(metric_values, title, key, show_target=True, selectable=False):
    """Daily tab: one compact bar chart with OEE, Availability, Q-rate and Performance."""
    chart_df = pd.DataFrame(metric_values)
    if chart_df.empty:
        st.warning("Nema podataka za chart.")
        return

    chart_df["Value"] = pd.to_numeric(chart_df["Value"], errors="coerce").fillna(0)
    values = chart_df["Value"].tolist()
    y_axis_range = calculate_dynamic_percent_axis(values + [OEE_CHART_TARGET], padding_down=10, hard_min=0, hard_max=100)
    colors = [get_oee_chart_status_color(value) for value in values]

    fig = go.Figure()
    fig.add_trace(go.Bar(
        x=chart_df["Metric"].tolist(),
        y=chart_df["Value"].tolist(),
        marker=dict(color=colors, line=dict(color="rgba(255,255,255,0.45)", width=1)),
        hovertemplate="<b>%{x}</b><br>%{y:.2f}%<extra></extra>",
    ))

    for metric, value, color in zip(chart_df["Metric"].tolist(), values, colors):
        fig.add_annotation(
            x=metric,
            y=value,
            text=f"<b>{value:.2f}%</b>",
            showarrow=False,
            yshift=16,
            bgcolor=color,
            bordercolor="#FFFFFF",
            borderwidth=1,
            borderpad=3,
            font=dict(color="#FFFFFF", size=11),
        )

    add_oee_target_line(fig, show_target=show_target)

    fig.update_layout(
        title=modern_oee_chart_title(title),
        height=470,
        margin=dict(l=55, r=30, t=90, b=75),
        xaxis=dict(
            title=None,
            type="category",
            showgrid=False,
        ),
        yaxis=dict(
            title="KPI (%)",
            range=y_axis_range,
            ticksuffix="%",
            zeroline=False,
        ),
        showlegend=False,
    )

    fig = style_chart(fig)
    fig.update_layout(margin=dict(l=55, r=30, t=90, b=75))
    fig.update_xaxes(
        showline=True,
        linewidth=1,
        linecolor="rgba(148, 163, 184, 0.45)",
        tickfont=dict(color="#E5E7EB", size=13),
    )
    fig.update_yaxes(
        showline=True,
        linewidth=1,
        linecolor="rgba(148, 163, 184, 0.45)",
        tickfont=dict(color="#E5E7EB", size=13),
    )

    if selectable:
        fig.update_layout(clickmode="event+select")
        _plotly_selectable(fig, key)
    else:
        st.plotly_chart(fig, use_container_width=True, key=key)

def show_oee_daily_bar_view(period_base, metric_col, machine_filter, period_label, key_prefix, ctx=None):
    """Daily OEE view: KPI cards plus one bar chart with OEE, Availability, Q-rate and Performance."""
    if period_base.empty:
        _ops_coverage_notice(period_base, ctx, "empty_daily")
        st.warning(f"Nema OEE podataka za {period_label}.")
        return

    availability_col, performance_col = get_oee_component_columns(metric_col)
    metric_label = OEE_METRIC_LABELS.get(metric_col, metric_col)

    summary = aggregate_oee(period_base.assign(OEE_Total="Total"), ["OEE_Total"])
    if ctx:
        render_oee_manager_summary(period_base, metric_col, ctx)
    else:
        show_oee_single_kpi_and_breakdown(summary, metric_col, key_prefix)

    if summary.empty:
        st.warning("Nema podataka za dnevni chart.")
        return

    row = summary.iloc[0]
    metric_values = [
        {"Metric": "OEE", "Value": row.get(metric_col, 0)},
        {"Metric": "Dostupnost", "Value": row.get(availability_col, 0)},
        {"Metric": "Kvalitet", "Value": row.get(_oee_quality_field(metric_col), 0)},
        {"Metric": "Performanse", "Value": row.get(performance_col, 0)},
    ]

    metric_key = f"{key_prefix}_drill_metric"
    chart_key = f"{key_prefix}_daily_components_bar"
    points = _oee_chart_points(chart_key)
    signature = repr([(p.get("x"), p.get("point_index")) for p in points])
    if points and st.session_state.get(f"{chart_key}_seen") != signature:
        clicked = OEE_DRILL_FROM_COMPONENT.get(str(points[-1].get("x")))
        if clicked:
            st.session_state[metric_key] = clicked
    st.session_state[f"{chart_key}_seen"] = signature
    if st.session_state.get(metric_key) not in OEE_DRILL_METRICS:
        st.session_state[metric_key] = "oee"

    st.markdown("### Pregled dana")
    plot_oee_components_bar(
        metric_values,
        f"OEE / Dostupnost / Kvalitet / Performanse · {period_label}",
        chart_key,
        selectable=True,
    )
    st.caption("Klikni stubić (OEE, Dostupnost, Kvalitet, Performanse) ili izaberi ispod — detalji se otvaraju odmah.")
    drill_metric = st.radio(
        "Detalji za", OEE_DRILL_METRICS, horizontal=True, key=metric_key,
        format_func=lambda m: OEE_DRILL_LABELS.get(m, m), label_visibility="collapsed",
    )
    render_oee_detail_card(period_base, drill_metric, metric_col, period_label)

    loss_col, shift_col = st.columns(2)
    with loss_col:
        pareto = render_loss_pareto(period_base)
    with shift_col:
        render_oee_shift_compare(period_base, metric_col)
    if ctx and ctx.get("project"):
        render_oee_actions(ctx["project"], ctx["process"], machine_filter, pareto, key_prefix, can_edit_module("OEE"))

    if machine_filter == "Sve" and "Machine" in period_base.columns and period_base["Machine"].nunique() > 0:
        st.markdown("### Poređenje mašina")
        render_oee_machine_compare(period_base, metric_col, period_label, key_prefix)
        machine_oee = aggregate_oee(period_base, ["Project", "Process", "Machine"])
        compare_cols = ["Machine", metric_col, availability_col, performance_col, _oee_quality_field(metric_col), "OK_pcs", "RW", "Scrap", "Physical_pcs", "Legacy_NOK", "Total_Pcs",
                        "Open_Time", "Down_Time", "Organisational_Loss"]
        compare_cols = [c for c in compare_cols if c in machine_oee.columns]
        if not machine_oee.empty:
            st.dataframe(format_oee_percent_columns(machine_oee[compare_cols]), use_container_width=True, hide_index=True)


def _prepare_iwon_trend_labels(trend, trend_x_col):
    """Create chronological chart labels for an already aggregated IWON trend."""
    if trend.empty:
        return trend
    trend = trend.copy()
    if trend_x_col == "Datum" and "Datum" in trend.columns:
        trend["Datum"] = parse_oee_date_series(trend["Datum"])
        trend = trend.sort_values("Datum").reset_index(drop=True)
        trend["Chart_X"] = trend["Datum"].dt.day_name().str[:3] + " " + trend["Datum"].dt.strftime("%d.%m")
        trend["Chart_X_Order"] = trend["Datum"]
        trend["Chart_X_Title"] = "Dan"
    elif trend_x_col == "Week" and "Week" in trend.columns:
        sort_cols = [c for c in ["Godina", "Week"] if c in trend.columns]
        trend = trend.sort_values(sort_cols).reset_index(drop=True)
        trend["Chart_X"] = trend.apply(
            lambda r: f"{int(r['Godina'])}-CW{int(r['Week']):02d}"
            if "Godina" in trend.columns else f"CW{int(r['Week']):02d}",
            axis=1,
        )
        trend["Chart_X_Order"] = range(len(trend))
        trend["Chart_X_Title"] = "Calendar week"
    elif trend_x_col == "Mesec" and "Mesec" in trend.columns:
        year_col = "Calendar_Year" if "Calendar_Year" in trend.columns else "Godina"
        sort_cols = [c for c in [year_col, "Mesec"] if c in trend.columns]
        trend = trend.sort_values(sort_cols).reset_index(drop=True)
        month_map = {
            1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun",
            7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec",
        }
        trend["Chart_X"] = trend["Mesec"].astype(int).map(month_map).fillna(trend["Mesec"].astype(str))
        if year_col in trend.columns:
            trend["Chart_X"] = trend["Chart_X"] + " " + trend[year_col].astype(int).astype(str)
        trend["Chart_X_Order"] = range(len(trend))
        trend["Chart_X_Title"] = "Mesec"
    else:
        sort_cols = [c for c in [*trend.columns] if c in [trend_x_col]]
        if sort_cols:
            trend = trend.sort_values(sort_cols).reset_index(drop=True)
        trend["Chart_X"] = trend[trend_x_col].astype(str)
        trend["Chart_X_Order"] = range(len(trend))
        trend["Chart_X_Title"] = str(trend_x_col)
    return trend


def show_iwon_period_view(
    period_base,
    project,
    process,
    machine_filter,
    period_label,
    key_prefix,
    trend_group_cols=None,
    trend_x_col=None,
):
    """Render a daily/date-range/monthly/yearly IWON result from saved weekly scenarios."""
    if period_base.empty:
        st.warning(f"Nema OEE podataka za {period_label}.")
        return

    try:
        saved_iwon = load_oee_iwon_results()
    except Exception as exc:
        st.warning(f"IWON rezultati nisu dostupni: {exc}")
        return

    include_global = machine_filter == "Sve"
    summary, missing = aggregate_iwon_period(
        period_base,
        project,
        process,
        group_cols=[],
        include_global=include_global,
        iwon_data=saved_iwon,
    )
    selected_machine = "GLOBAL" if include_global else str(machine_filter).strip()
    selected_key = selected_machine.casefold()
    selected = summary[summary["Machine"].astype(str).str.strip().str.casefold().eq(selected_key)].copy()

    if selected.empty:
        st.warning(
            "Nema dovoljno sačuvanih weekly IWON rezultata za izabrani period. "
            "U tabu IWON → Plan i prognoza generiši odgovarajuće CW nedelje."
        )
        return

    row = selected.iloc[0]
    covered_cws = int(row.get("Covered_CWs", 0) or 0)
    expected_cws = int(row.get("Expected_CWs", 0) or 0)
    coverage = float(row.get("Coverage_%", 0) or 0)
    if coverage < 99.999:
        missing_selected = missing[
            missing.get("IWON_Machine", pd.Series(index=missing.index, dtype=object))
            .astype(str).str.strip().str.casefold().eq(selected_key)
        ].copy()
        missing_labels = []
        if not missing_selected.empty:
            missing_labels = sorted({
                f"{int(r.Godina)}-CW{int(r.Week):02d}"
                for r in missing_selected[["Godina", "Week"]].drop_duplicates().itertuples(index=False)
                if pd.notna(r.Godina) and pd.notna(r.Week)
            })
        missing_text = f" Nedostaje: {', '.join(missing_labels[:12])}." if missing_labels else ""
        st.warning(
            f"IWON rezultat je privremen: pokriveno je {covered_cws} od {expected_cws} CW perioda "
            f"sa stvarnim OEE unosima.{missing_text} Generiši nedostajuće nedelje u Administration."
        )

    st.caption(
        "Period IWON: weekly Availability je ponderisan Machine Available Time-om, "
        "Performance Machine Run Time-om, a Quality ukupnim komadima; zatim OEE = A × P × Q."
    )
    cards = '<div class="oee-card-row">'
    cards += render_oee_progress_card(
        "OEE IWON", row.get("IWON_OEE_%", 0), is_main=True,
        footer=f"CW coverage: {covered_cws}/{expected_cws}",
    )
    cards += render_oee_progress_card("Availability", row.get("Availability", 0))
    cards += render_oee_progress_card("Performance", row.get("Performance", 0))
    cards += render_oee_progress_card("Q-rate", row.get("Quality", 0))
    cards += '</div>'
    st.markdown(cards, unsafe_allow_html=True)

    st.markdown("### IWON target overview")
    plot_oee_components_bar(
        [
            {"Metric": "OEE", "Value": row.get("IWON_OEE_%", 0)},
            {"Metric": "Availability", "Value": row.get("Availability", 0)},
            {"Metric": "Q-rate", "Value": row.get("Quality", 0)},
            {"Metric": "Performance", "Value": row.get("Performance", 0)},
        ],
        f"OEE IWON | {period_label} | {project} | {process}",
        f"{key_prefix}_components",
        show_target=False,
    )

    if trend_group_cols and trend_x_col:
        trend_all, _ = aggregate_iwon_period(
            period_base,
            project,
            process,
            group_cols=trend_group_cols,
            include_global=include_global,
            iwon_data=saved_iwon,
        )
        trend = trend_all[
            trend_all["Machine"].astype(str).str.strip().str.casefold().eq(selected_key)
        ].copy()
        trend = _prepare_iwon_trend_labels(trend, trend_x_col)
        if not trend.empty:
            st.markdown("### IWON trend")
            chart_x_title = trend["Chart_X_Title"].iloc[0]
            plot_oee_line(
                trend,
                "Chart_X",
                "IWON_OEE_%",
                f"OEE IWON trend | {period_label}",
                f"{key_prefix}_trend",
                chart_x_title,
            )

    if include_global:
        machine_rows = summary[summary["Machine"].astype(str).str.upper().ne("GLOBAL")].copy()
        if not machine_rows.empty:
            st.markdown("### Target per machine")
            machine_rows["Machine_Label"] = machine_rows["Machine"].astype(str)
            if len(machine_rows) > 1:
                plot_oee_bar(
                    machine_rows.sort_values("IWON_OEE_%", ascending=False),
                    "Machine_Label",
                    "IWON_OEE_%",
                    f"OEE IWON per machine | {period_label}",
                    f"{key_prefix}_machine_bar",
                )
            display = machine_rows
        else:
            display = selected
    else:
        display = selected

    display_cols = [
        "Machine", "Availability", "Performance", "Quality", "IWON_OEE_%",
        "Covered_CWs", "Expected_CWs", "Coverage_%",
    ]
    display_cols = [c for c in display_cols if c in display.columns]
    display = display[display_cols].copy()
    for col in ["Availability", "Performance", "Quality", "IWON_OEE_%", "Coverage_%"]:
        if col in display.columns:
            display[col] = pd.to_numeric(display[col], errors="coerce").round(2)
    display = display.rename(columns={
        "IWON_OEE_%": "OEE IWON %",
        "Coverage_%": "CW Coverage %",
        "Covered_CWs": "Covered CWs",
        "Expected_CWs": "Expected CWs",
    })
    st.dataframe(display, use_container_width=True, hide_index=True)


def render_oee_inline_filters(base_df, key_prefix, roster=None):
    """Main-page OEE filters: Project, Process, Machine, OEE metric.
    OEE analysis is locked to ONE Project + ONE Process.
    Machine can stay "Sve" only to compare all machines inside the selected Project/Process.
    """
    work = base_df.copy()
    c_project, c_process, c_machine, c_metric = st.columns(4)
    options = work if roster is None else roster

    with c_project:
        project_options = sorted(options["Project"].dropna().astype(str).unique().tolist()) if "Project" in options.columns else []
        if not project_options:
            st.warning("Nema dostupnih projekata za izabrani period.")
            return work.iloc[0:0], None, None, "Sve", list(OEE_METRIC_OPTIONS.values())[0]
        selected_project = _ops_options("Projekat", project_options, key=f"{key_prefix}_project")

    if "Project" in work.columns:
        work = work[work["Project"].astype(str) == selected_project]

    options = options[options["Project"] == selected_project]
    with c_process:
        process_options = sorted(options["Process"].dropna().astype(str).unique().tolist()) if "Process" in options.columns else []
        if not process_options:
            st.warning("Nema dostupnih procesa za izabrani projekat/period.")
            return work.iloc[0:0], selected_project, None, "Sve", list(OEE_METRIC_OPTIONS.values())[0]
        selected_process = _ops_options("Proces", process_options, key=f"{key_prefix}_process")

    if "Process" in work.columns:
        work = work[work["Process"].astype(str) == selected_process]

    options = options[options["Process"] == selected_process]
    with c_machine:
        machine_options = ["Sve"] + sorted(options["Machine"].dropna().astype(str).unique().tolist()) if "Machine" in options.columns else ["Sve"]
        selected_machine = _ops_options("Mašina", machine_options, key=f"{key_prefix}_machine")

    if selected_machine != "Sve" and "Machine" in work.columns:
        work = work[work["Machine"].astype(str) == selected_machine]

    with c_metric:
        metric_labels = list(OEE_METRIC_OPTIONS.keys())
        if st.session_state.get(f"{key_prefix}_metric") not in metric_labels:
            st.session_state.pop(f"{key_prefix}_metric", None)
        selected_metric_label = st.selectbox(
            "OEE pokazatelj", metric_labels, key=f"{key_prefix}_metric",
            help="OEE mašine je glavni broj. Ostalo je za detaljnu analizu: „fabrike“ računa i organizacione gubitke kao "
                 "gubitak, „prema targetu“ meri performanse prema planiranom broju komada umesto prema CT-u.",
        )
        selected_metric_col = OEE_METRIC_OPTIONS[selected_metric_label]

    return work, selected_project, selected_process, selected_machine, selected_metric_col

def get_oee_component_columns(metric_col):
    """Return the Availability and Performance columns that belong to the selected OEE metric."""
    if metric_col == "IWON_OEE_%":
        return "Availability", "Performance"
    if metric_col == "Machine_OEE_CT_%":
        return "Machine_Availability_%", "Machine_Performance_CT_%"
    if metric_col == "Plant_OEE_CT_%":
        return "Plant_Availability_%", "Plant_Performance_CT_%"
    if metric_col == "Machine_OEE_Target_%":
        return "Machine_Availability_%", "Performance_Target_%"
    if metric_col == "Plant_OEE_Target_%":
        return "Plant_Availability_%", "Performance_Target_%"
    return "Machine_Availability_%", "Machine_Performance_CT_%"


def prepare_oee_trend_df(period_base, trend_group_cols, trend_x_col):
    """Aggregate OEE trend from raw data and prepare a clean chart x-axis.

    The trend is always sorted by real period order. This prevents charts from
    following Google Sheet input order when Monday is entered after Tuesday/Wednesday.
    """
    if period_base.empty:
        return pd.DataFrame()

    work = period_base.copy()
    if "Datum" in work.columns:
        work["Datum"] = parse_oee_date_series(work["Datum"])

    trend = aggregate_oee(work, trend_group_cols)
    if trend.empty:
        return trend

    trend = trend.copy()

    if trend_x_col == "Datum" and "Datum" in trend.columns:
        trend["Datum"] = parse_oee_date_series(trend["Datum"])
        trend = trend.sort_values("Datum").reset_index(drop=True)
        dt = pd.to_datetime(trend["Datum"], errors="coerce")
        trend["Chart_X"] = dt.dt.day_name().str[:3] + " " + dt.dt.strftime("%d.%m")
        trend["Chart_X"] = trend["Chart_X"].fillna(dt.dt.strftime("%d.%m.%Y"))
        trend["Chart_X_Order"] = dt
        trend["Chart_X_Title"] = "Dan"
    elif trend_x_col == "Week" and "Week" in trend.columns:
        sort_cols = [c for c in ["Godina", "Week"] if c in trend.columns]
        trend = trend.sort_values(sort_cols if sort_cols else ["Week"]).reset_index(drop=True)
        trend["Chart_X"] = trend.apply(
            lambda r: f"{int(r['Godina'])}-CW{int(r['Week']):02d}" if "Godina" in trend.columns else f"CW{int(r['Week']):02d}",
            axis=1,
        )
        trend["Chart_X_Order"] = range(len(trend))
        trend["Chart_X_Title"] = "Calendar week"
    elif trend_x_col == "Mesec" and "Mesec" in trend.columns:
        year_col = "Calendar_Year" if "Calendar_Year" in trend.columns else "Godina"
        sort_cols = [c for c in [year_col, "Mesec"] if c in trend.columns]
        trend = trend.sort_values(sort_cols if sort_cols else ["Mesec"]).reset_index(drop=True)
        month_map = {
            1: "Jan", 2: "Feb", 3: "Mar", 4: "Apr", 5: "May", 6: "Jun",
            7: "Jul", 8: "Aug", 9: "Sep", 10: "Oct", 11: "Nov", 12: "Dec"
        }
        trend["Chart_X"] = trend["Mesec"].astype(int).map(month_map).fillna(trend["Mesec"].astype(str))
        if year_col in trend.columns:
            trend["Chart_X"] = trend["Chart_X"] + " " + trend[year_col].astype(int).astype(str)
        trend["Chart_X_Order"] = range(len(trend))
        trend["Chart_X_Title"] = "Mesec"
    else:
        trend = trend.sort_values(trend_group_cols).reset_index(drop=True)
        trend["Chart_X"] = trend[trend_x_col].astype(str)
        trend["Chart_X_Order"] = range(len(trend))
        trend["Chart_X_Title"] = str(trend_x_col)

    return trend


# =========================
# v10.1 OEE DRILL-DOWN: klik na stubić -> detalji perioda
# =========================
OEE_DRILL_METRICS = ["oee", "a", "p", "q"]
OEE_DRILL_LABELS = {"oee": "OEE", "a": "Dostupnost", "p": "Performanse", "q": "Kvalitet"}
OEE_DRILL_FROM_COMPONENT = {"OEE": "oee", "Availability": "a", "Performance": "p", "Q-rate": "q",
                            "Dostupnost": "a", "Performanse": "p", "Kvalitet": "q"}
_SR_WEEKDAYS = ["Pon", "Uto", "Sre", "Čet", "Pet", "Sub", "Ned"]
_SR_MONTHS = ["Jan", "Feb", "Mar", "Apr", "Maj", "Jun", "Jul", "Avg", "Sep", "Okt", "Nov", "Dec"]
OEE_PAGE_FILTER_PREFIX = {
    "Dashboard": "oee_dashboard_inline", "Daily": "oee_daily_inline", "Weekly": "oee_weekly_inline",
    "Monthly": "oee_monthly_inline", "Yearly": "oee_yearly_inline",
}
OEE_PAGE_VIEW_PREFIX = {
    "Dashboard": "oee_dashboard_clean", "Daily": "oee_daily_clean", "Weekly": "oee_weekly_clean",
    "Monthly": "oee_monthly_clean", "Yearly": "oee_yearly_clean",
}
OEE_PAGE_PERIOD_KEY = {
    "Daily": "oee_daily_selected_date", "Weekly": "oee_weekly_selected_week",
    "Monthly": "oee_monthly_selected_month", "Yearly": "oee_yearly_selected_year",
}
OEE_LEVEL_TARGET_PAGE = {"day": "Daily", "week": "Weekly", "month": "Monthly"}
OEE_X_COL_LEVEL = {"Datum": "day", "Week": "week", "Mesec": "month"}
_OEE_COLOR_NEUTRAL = "#94A3B8"
_OEE_COLOR_RUN = "#22D3EE"


def _sr_pct(value, decimals=2):
    try:
        value = float(value)
    except Exception:
        value = 0.0
    return f"{value:.{decimals}f}".replace(".", ",") + " %"


def _sr_num(value):
    """Serbian number format: 1.234 or 1.234,5."""
    try:
        value = float(value)
    except Exception:
        value = 0.0
    if abs(value - round(value)) < 1e-9:
        return f"{int(round(value)):,}".replace(",", ".")
    return f"{value:,.1f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _share(part, whole):
    try:
        part, whole = float(part), float(whole)
    except Exception:
        return 0.0
    if whole <= 0:
        return 0.0
    return max(0.0, min(100.0, part / whole * 100.0))


def oee_drill_value_col(drill_metric, metric_col):
    availability_col, performance_col = get_oee_component_columns(metric_col)
    return {"oee": metric_col, "a": availability_col, "p": performance_col, "q": _oee_quality_field(metric_col)}.get(drill_metric, metric_col)


def oee_period_slots(period_base, level):
    """Calendar slots for a chart, including periods without entries.

    level = day   -> full Mon-Sun weeks for short ranges (so one entered day still
                     shows its whole week), every day for ranges up to ~3 months
            week  -> every ISO week between the first and last entry
            month -> all 12 months of the year (or every month between the ends)
    Returns (rows with a _pkey column, list of slot dicts).
    """
    work = period_base.copy()
    if work.empty or "Datum" not in work.columns:
        return work, []
    work["Datum"] = parse_oee_date_series(work["Datum"])
    work = work.dropna(subset=["Datum"])
    if work.empty:
        return work, []
    dates = work["Datum"].dt.normalize()
    if level == "week":
        iso = dates.dt.isocalendar()
        work["_pkey"] = iso["year"].astype(int).astype(str) + "-W" + iso["week"].astype(int).map(lambda w: f"{int(w):02d}")
    elif level == "month":
        work["_pkey"] = dates.dt.strftime("%Y-%m")
    else:
        work["_pkey"] = dates.dt.strftime("%Y-%m-%d")

    first, last = dates.min(), dates.max()
    slots = []
    if level == "week":
        if first.year == last.year and first.month == last.month:
            # Monthly view: show every week of the month, also the ones without entries.
            first = first.replace(day=1)
            last = first + pd.offsets.MonthEnd(0)
        monday = first - pd.Timedelta(days=int(first.weekday()))
        multi_year = int(first.isocalendar()[0]) != int(last.isocalendar()[0])
        while monday <= last:
            iso_year, iso_week = int(monday.isocalendar()[0]), int(monday.isocalendar()[1])
            sunday = monday + pd.Timedelta(days=6)
            slots.append({
                "key": f"{iso_year}-W{iso_week:02d}",
                "label": f"{iso_year}-CW{iso_week:02d}" if multi_year else f"CW{iso_week:02d}",
                "title": f"{iso_year}-CW{iso_week:02d} · {monday.strftime('%d.%m')}–{sunday.strftime('%d.%m.%Y')}",
                "period": (iso_year, iso_week),
            })
            monday += pd.Timedelta(days=7)
    elif level == "month":
        years = sorted(set(int(y) for y in dates.dt.year.tolist()))
        if len(years) == 1:
            months = [pd.Timestamp(years[0], m, 1) for m in range(1, 13)]
        else:
            months = list(pd.date_range(first.replace(day=1), last.replace(day=1), freq="MS"))
        for month in months:
            name = _SR_MONTHS[month.month - 1]
            slots.append({
                "key": month.strftime("%Y-%m"),
                "label": name if len(years) == 1 else f"{name} {month.year}",
                "title": f"{name} {month.year}",
                "period": (int(month.year), int(month.month)),
            })
    else:
        if (last - first).days <= 13:
            start = first - pd.Timedelta(days=int(first.weekday()))
            end = last + pd.Timedelta(days=6 - int(last.weekday()))
        else:
            start, end = first, last
        if (end - start).days <= 93:
            days = list(pd.date_range(start, end, freq="D"))
        else:
            days = [pd.Timestamp(d) for d in sorted(dates.unique())]
        for day in days:
            weekday = _SR_WEEKDAYS[int(day.weekday())]
            slots.append({
                "key": day.strftime("%Y-%m-%d"),
                "label": f"{weekday} {day.strftime('%d.%m')}",
                "title": f"{weekday} {day.strftime('%d.%m.%Y')}",
                "period": day.date(),
            })

    present = set(work["_pkey"].astype(str).unique().tolist())
    known = {slot["key"] for slot in slots}
    for key in sorted(present - known):  # safety net, never drop a period that has data
        slots.append({"key": key, "label": key, "title": key, "period": None})
    labels_seen = set()
    for slot in slots:
        slot["has"] = slot["key"] in present
        if slot["label"] in labels_seen:  # category labels must be unique on the axis
            slot["label"] = slot["title"]
        labels_seen.add(slot["label"])
    return work, slots


def _oee_y_axis(values, show_target):
    candidates = [float(v) for v in values if v is not None]
    if show_target:
        candidates.append(OEE_CHART_TARGET)
    if not candidates:
        return 0, [0, 25, 50, 75, 100]
    low = max(0.0, min(candidates) - 8.0)
    y_min = int(low // 5) * 5
    step = 5 if 100 - y_min <= 30 else (10 if 100 - y_min <= 60 else 20)
    step = max(step, int((max(candidates) - y_min) / 16))
    ticks = [v for v in range(((y_min + step - 1) // step) * step, max(101, int(max(candidates))+step), step) if v >= y_min]
    return y_min, ticks


def build_oee_drill_figure(slots, values, selected_key, title, value_label, show_target, height=380):
    """Trend chart with every calendar slot; one point -> bar, several -> line.

    A transparent full-height column sits behind every slot, so a click anywhere
    in the column selects that period (easier than hitting a small marker).
    """
    labels = [slot["label"] for slot in slots]
    data_values = [values.get(slot["key"]) if slot.get("has") else None for slot in slots]
    present = [v for v in data_values if v is not None]
    y_min, ticks = _oee_y_axis(present, show_target)
    y_top = max(107, max(present, default=0) + 7)

    fig = go.Figure()
    hover = [
        f"<b>{slot['title']}</b><br>{value_label}: {_sr_pct(v)}" if v is not None else f"<b>{slot['title']}</b><br>nema unosa"
        for slot, v in zip(slots, data_values)
    ]
    fig.add_trace(go.Bar(
        x=labels,
        y=[y_top - y_min] * len(labels),
        base=[y_min] * len(labels),
        width=0.9,
        marker=dict(
            color=["rgba(148,163,184,0.05)" if v is not None else "rgba(148,163,184,0.025)" for v in data_values],
            line=dict(width=0),
        ),
        customdata=[slot["key"] for slot in slots],
        hovertext=hover,
        hovertemplate="%{hovertext}<extra></extra>",
        selected=dict(marker=dict(opacity=1)),
        unselected=dict(marker=dict(opacity=1)),
        showlegend=False,
        name="period",
    ))
    colors = [get_oee_chart_status_color(v) if v is not None else "rgba(0,0,0,0)" for v in data_values]
    texts = [_sr_pct(v) if v is not None else "" for v in data_values]
    if len(present) >= 2:
        fig.add_trace(go.Scatter(
            x=labels,
            y=data_values,
            mode="lines+markers+text",
            connectgaps=False,
            line=dict(color="#38BDF8", width=3),
            marker=dict(size=13, color=colors, line=dict(width=2, color="#0A1120")),
            text=texts,
            textposition="top center",
            textfont=dict(size=11, color="#E6EDF7"),
            customdata=[slot["key"] for slot in slots],
            hoverinfo="skip",
            selected=dict(marker=dict(opacity=1)),
            unselected=dict(marker=dict(opacity=1)),
            showlegend=False,
            name=value_label,
        ))
    else:
        fig.add_trace(go.Bar(
            x=labels,
            y=data_values,
            width=0.5,
            marker=dict(color=colors, line=dict(width=0)),
            text=texts,
            textposition="outside",
            textfont=dict(size=12, color="#E6EDF7"),
            cliponaxis=False,
            customdata=[slot["key"] for slot in slots],
            hoverinfo="skip",
            selected=dict(marker=dict(opacity=1)),
            unselected=dict(marker=dict(opacity=1)),
            showlegend=False,
            name=value_label,
        ))

    keys = [slot["key"] for slot in slots]
    if selected_key in keys:
        index = keys.index(selected_key)
        fig.add_shape(
            type="rect", xref="x", yref="paper", x0=index - 0.47, x1=index + 0.47, y0=0, y1=1,
            fillcolor="rgba(244,63,94,0.10)", line=dict(color="rgba(244,63,94,0.85)", width=1.5), layer="below",
        )
    if show_target:
        fig.add_shape(
            type="line", xref="paper", yref="y", x0=0, x1=1, y0=OEE_CHART_TARGET, y1=OEE_CHART_TARGET,
            line=dict(color="#FBBF24", width=2, dash="dash"),
        )
        fig.add_annotation(
            xref="paper", yref="y", x=1, y=OEE_CHART_TARGET, xanchor="right", yanchor="bottom",
            text=f"cilj {OEE_CHART_TARGET:.0f} %", showarrow=False, font=dict(color="#FBBF24", size=11),
        )

    fig = style_chart(fig)
    fig.update_layout(
        title=dict(text=title),
        height=height,
        barmode="overlay",
        showlegend=False,
        clickmode="event+select",
        margin=dict(l=52, r=20, t=56, b=60 if len(labels) > 12 else 44),
    )
    fig.update_xaxes(type="category", categoryorder="array", categoryarray=labels,
                     tickangle=-45 if len(labels) > 12 else 0)
    fig.update_yaxes(range=[y_min, y_top], tickvals=ticks, ticksuffix=" %", title=None)
    return fig


def plot_oee_ranking(data, label_col, value_col, title, key, selectable=False, extra=None, flags=None):
    """Horizontal ranking: one row per machine, fixed bar thickness.

    The chart height grows with the number of machines (one machine = one
    compact row instead of one bar stretched across the whole screen).
    Returns the clicked label when selectable.
    """
    if data is None or data.empty or value_col not in data.columns:
        st.info("Nema podataka za rang.")
        return None
    chart_df = data.copy()
    chart_df[value_col] = pd.to_numeric(chart_df[value_col], errors="coerce").fillna(0).clip(lower=0)
    chart_df = chart_df.sort_values(value_col, ascending=False).reset_index(drop=True)
    raw_labels = chart_df[label_col].astype(str).tolist()
    ranked = [f"#{i + 1}  {label}" for i, label in enumerate(raw_labels)]
    values = chart_df[value_col].tolist()
    count = len(values)
    labels_rev, values_rev, raw_rev = ranked[::-1], values[::-1], raw_labels[::-1]

    fig = go.Figure(go.Bar(
        x=values_rev,
        y=labels_rev,
        orientation="h",
        width=0.62,
        marker=dict(color=[get_oee_chart_status_color(v) for v in values_rev], line=dict(width=0)),
        text=[_sr_pct(v) + (f" · {(extra or {}).get(l, '')}" if (extra or {}).get(l) else "")
              + (" · ⚠ malo podataka" if (flags or {}).get(l) else "") for v, l in zip(values_rev, raw_rev)],
        textposition="outside",
        textfont=dict(size=12, color="#E6EDF7"),
        cliponaxis=False,
        customdata=raw_rev,
        hovertemplate="<b>%{y}</b><br>%{x:.2f} %<extra></extra>",
        showlegend=False,
    ))
    fig.add_shape(
        type="line", xref="x", yref="paper", x0=OEE_CHART_TARGET, x1=OEE_CHART_TARGET, y0=0, y1=1,
        line=dict(color="#FBBF24", width=2, dash="dash"),
    )
    fig.add_annotation(
        xref="x", yref="paper", x=OEE_CHART_TARGET, y=1, yanchor="bottom",
        text=f"cilj {OEE_CHART_TARGET:.0f} %", showarrow=False, font=dict(color="#FBBF24", size=11),
    )
    fig = style_chart(fig)
    fig.update_layout(
        title=dict(text=title),
        height=max(150, 78 + 44 * count),
        margin=dict(l=10, r=230 if extra else 72, t=56, b=30),
        showlegend=False,
        clickmode="event+select",
    )
    fig.update_xaxes(range=[0, max(100, max(values, default=0) * 1.05)], dtick=25, ticksuffix=" %", showgrid=True,
                     gridcolor="rgba(148,163,184,0.12)", griddash="dot")
    fig.update_yaxes(type="category", automargin=True, tickfont=dict(size=12, color="#E6EDF7"))
    if not selectable:
        st.plotly_chart(fig, use_container_width=True, key=key)
        return None
    seen_key = f"{key}_seen"
    picked = None
    points = _oee_chart_points(key)
    signature = repr([(p.get("y"), p.get("customdata")) for p in points])
    if points and st.session_state.get(seen_key) != signature:
        point = points[-1]
        custom = point.get("customdata")
        if isinstance(custom, (list, tuple)):
            custom = custom[0] if custom else None
        if custom in raw_labels:
            picked = custom
        else:
            label = str(point.get("y") or "")
            picked = raw_labels[ranked.index(label)] if label in ranked else None
        st.session_state[f"{key}_picked"] = picked
    st.session_state[seen_key] = signature
    _plotly_selectable(fig, key)
    picked = st.session_state.get(f"{key}_picked")
    return picked if picked in raw_labels else None


def _oee_chart_points(chart_key):
    """Points clicked in a selectable plotly chart (works with Streamlit's PlotlyState)."""
    state = st.session_state.get(chart_key) if chart_key in st.session_state else None
    if state is None:
        return []
    try:
        selection = state.get("selection") if isinstance(state, dict) else getattr(state, "selection", None)
        if selection is None:
            return []
        points = selection.get("points") if isinstance(selection, dict) else getattr(selection, "points", None)
    except Exception:
        return []
    result = []
    for point in points or []:
        if isinstance(point, dict):
            result.append(point)
        else:
            result.append({name: getattr(point, name, None) for name in ("x", "y", "customdata", "point_index")})
    return result


def _plotly_selectable(fig, key):
    try:
        return st.plotly_chart(fig, use_container_width=True, key=key, on_select="rerun", selection_mode="points")
    except TypeError:  # very old Streamlit: chart without click
        return st.plotly_chart(fig, use_container_width=True, key=key)


def oee_detail_card_data(rows, drill_metric, metric_col):
    """Numbers for the detail card under a clicked bar (pure function, tested)."""
    if rows is None or rows.empty:
        return None
    agg = aggregate_oee(rows.assign(_OEE_T="T"), ["_OEE_T"])
    if agg.empty:
        return None
    r = agg.iloc[0]
    availability_col, performance_col = get_oee_component_columns(metric_col)
    machine_variant = str(availability_col).startswith("Machine")
    open_time = float(r.get("Open_Time", 0) or 0)
    down = float(r.get("Down_Time", 0) or 0)
    org = float(r.get("Organisational_Loss", 0) or 0)
    run_time = float(r.get("Machine_Run_Time" if machine_variant else "Plant_Run_Time", 0) or 0)
    available = max(open_time - org, 0.0) if machine_variant else open_time
    ok = float(r.get("OK_pcs", 0) or 0)
    nok = float(r.get("NOK_pcs", 0) or 0)
    total = float(r.get("Total_Pcs", 0) or 0)
    target = float(r.get("Target_pcs", 0) or 0)
    ideal = float(r.get("Ideal_Time_min", 0) or 0)
    value = float(r.get(oee_drill_value_col(drill_metric, metric_col), 0) or 0)
    a_val = float(r.get(availability_col, 0) or 0)
    p_val = float(r.get(performance_col, 0) or 0)
    q_val = float(r.get(_oee_quality_field(metric_col), 0) or 0)

    def tile(label, shown, progress, color, sub):
        return {"label": label, "value": shown, "pw": float(progress), "color": color, "sub": sub}

    segments, formula = [], ""
    if drill_metric == "a":
        tiles = [
            tile("Vreme zastoja", f"{_sr_num(down)} min", _share(down, open_time), ui.COLORS["alarm"],
                 f"{_sr_pct(_share(down, open_time), 1)} otvorenog vremena"),
            tile("Organizacioni gubici", f"{_sr_num(org)} min", _share(org, open_time), ui.COLORS["warn"],
                 f"{_sr_pct(_share(org, open_time), 1)} otvorenog vremena"),
            tile("Radno vreme", f"{_sr_num(run_time)} min", _share(run_time, open_time), _OEE_COLOR_RUN,
                 f"od {_sr_num(open_time)} min otvorenog vremena"),
        ]
        segments = [
            {"label": f"Radno {_sr_num(run_time)} min", "value": run_time, "color": _OEE_COLOR_RUN},
            {"label": f"Zastoj {_sr_num(down)} min", "value": down, "color": ui.COLORS["alarm"]},
            {"label": f"Org. gubici {_sr_num(org)} min", "value": org, "color": ui.COLORS["warn"]},
        ]
        if machine_variant:
            formula = (f"Dostupnost = (otvoreno − zastoj − org. gubici) / (otvoreno − org. gubici) = "
                       f"{_sr_num(run_time)} / {_sr_num(available)} min = {_sr_pct(value)}")
        else:
            formula = f"Dostupnost = (otvoreno − zastoj) / otvoreno = {_sr_num(run_time)} / {_sr_num(open_time)} min = {_sr_pct(value)}"
    elif drill_metric == "p":
        diff = ok - target
        tiles = [
            tile("OK komada", _sr_num(ok), _share(ok, target) if target > 0 else 100.0,
                 get_oee_chart_status_color(value), f"{_sr_num(total)} prolaza"),
            tile("Target komada", _sr_num(target) if target > 0 else "—", 100.0 if target > 0 else 0.0,
                 _OEE_COLOR_NEUTRAL, "plan iz OEE unosa (Target pcs.)"),
            tile("Razlika", (f"+{_sr_num(diff)}" if diff > 0 else _sr_num(diff)) + " kom" if target > 0 else "—",
                 _share(abs(diff), target), ui.COLORS["ok"] if diff >= 0 else ui.COLORS["alarm"],
                 ("target ostvaren" if diff >= 0 else "ispod targeta") if target > 0 else "target nije unet"),
        ]
        if target > 0:
            scale = max(ok, target)
            segments = [
                {"label": f"OK {_sr_num(ok)} kom", "value": min(ok, scale), "color": get_oee_chart_status_color(value)},
                {"label": f"Do targeta {_sr_num(max(target - ok, 0))} kom", "value": max(target - ok, 0.0),
                 "color": "rgba(148,163,184,0.35)"},
            ]
        if performance_col == "Performance_Target_%":
            formula = f"Performanse = OK / target = {_sr_num(ok)} / {_sr_num(target)} kom = {_sr_pct(value)}"
        else:
            possible = total * run_time / ideal if ideal > 0 else 0.0
            formula = (f"Performanse (CT) = idealno vreme / radno vreme = {_sr_num(round(ideal, 1))} / {_sr_num(run_time)} min "
                       f"= {_sr_pct(value)} · po CT-u moguće ≈ {_sr_num(round(possible))} prolaza")
    elif drill_metric == "q":
        rw = float(r.get("RW",0))
        scrap = float(r.get("Scrap",0))
        old = float(r.get("Legacy_NOK",0))
        detail = f"RW {_sr_num(rw)} · Scrap {_sr_num(scrap)}" if not old or rw+scrap else ""
        if old:
            detail += (" · " if detail else "")+f"Stari NOK bez podele {_sr_num(old)}"
        tiles = [
            tile("OK komada", _sr_num(ok), _share(ok, total), ui.COLORS["ok"], f"{_sr_pct(_share(ok, total))} od ukupno"),
            tile("NOK prolazi", _sr_num(nok), _share(nok, total), ui.COLORS["alarm"], detail),
            tile("Ukupno prolaza", _sr_num(total), 100.0 if total > 0 else 0.0, _OEE_COLOR_NEUTRAL,
                 f"Fizički komadi · {_sr_num(ok+scrap)}" if not old else "Uključuje stare NOK bez podele"),
        ]
        segments = [
            {"label": f"OK {_sr_num(ok)}", "value": ok, "color": ui.COLORS["ok"]},
            {"label": f"RW {_sr_num(rw)}", "value": rw, "color": ui.COLORS["warn"]},
            {"label": f"Scrap {_sr_num(scrap)}", "value": scrap, "color": ui.COLORS["alarm"]},
            *([{"label": f"Stari NOK {_sr_num(old)}", "value": old, "color": _OEE_COLOR_NEUTRAL}] if old else []),
        ]
        if str(metric_col).endswith("_CT_%"):
            good = float(r.get("Good_Time_min", 0))
            formula = f"Kvalitet po CT = {_sr_num(round(good, 2))} / {_sr_num(round(ideal, 2))} idealnih minuta = {_sr_pct(value)}"
        else:
            formula = f"Kvalitet = OK / ukupno = {_sr_num(ok)} / {_sr_num(total)} = {_sr_pct(value)}"
    else:
        tiles = [
            tile("Dostupnost", _sr_pct(a_val), a_val, get_oee_chart_status_color(a_val),
                 f"radno {_sr_num(run_time)} od {_sr_num(available)} min"),
            tile("Performanse", _sr_pct(p_val), p_val, get_oee_chart_status_color(p_val),
                 f"{_sr_num(total)} prolaza" + (f" · target {_sr_num(target)}" if target > 0 else "")),
            tile("Kvalitet", _sr_pct(q_val), q_val, get_oee_chart_status_color(q_val), f"{_sr_num(ok)} OK · {_sr_num(nok)} NOK prolaza"),
        ]
        formula = (f"OEE = Dostupnost × Performanse × Kvalitet = {_sr_pct(a_val)} × {_sr_pct(p_val)} × {_sr_pct(q_val)} "
                   f"= {_sr_pct(value)}")

    impact_title, impact = oee_impact_list(rows, drill_metric, metric_col)
    return {
        "value": value, "tiles": tiles, "segments": segments, "formula": formula,
        "impact_title": impact_title, "impact": impact,
        "raw": {"open": open_time, "down": down, "org": org, "run": run_time, "ok": ok, "nok": nok,
                "total": total, "target": target, "ideal": ideal, "a": a_val, "p": p_val, "q": q_val},
    }


def oee_impact_list(rows, drill_metric, metric_col, limit=3):
    """The machines that pulled the clicked period down the most."""
    if rows is None or rows.empty or "Machine" not in rows.columns or rows["Machine"].nunique() < 2:
        return "", []
    by_machine = aggregate_oee(rows, ["Machine"])
    if by_machine.empty:
        return "", []
    value_col = oee_drill_value_col(drill_metric, metric_col)
    items = []
    if drill_metric == "a":
        by_machine["_loss"] = by_machine["Down_Time"] + by_machine["Organisational_Loss"]
        for _, m in by_machine[by_machine["_loss"] > 0].sort_values("_loss", ascending=False).head(limit).iterrows():
            items.append((str(m["Machine"]), f"{_sr_num(m['Down_Time'])} min zastoja · {_sr_num(m['Organisational_Loss'])} min org. gubitaka",
                          ui.COLORS["alarm"]))
        return "Najviše izgubljenog vremena", items
    if drill_metric == "q":
        for _, m in by_machine[by_machine["NOK_pcs"] > 0].sort_values("NOK_pcs", ascending=False).head(limit).iterrows():
            items.append((str(m["Machine"]), f"{_sr_num(m['NOK_pcs'])} NOK ({_sr_pct(_share(m['NOK_pcs'], m['Total_Pcs']), 1)})",
                          ui.COLORS["alarm"]))
        return "Najviše NOK prolaza", items
    if drill_metric == "p" and float(by_machine["Target_pcs"].sum()) > 0:
        by_machine["_short"] = by_machine["Target_pcs"] - by_machine["OK_pcs"]
        for _, m in by_machine[by_machine["_short"] > 0].sort_values("_short", ascending=False).head(limit).iterrows():
            items.append((str(m["Machine"]), f"{_sr_num(m['_short'])} kom ispod targeta", ui.COLORS["warn"]))
        return "Najveći manjak komada", items
    for _, m in by_machine.sort_values(value_col, ascending=True).head(limit).iterrows():
        items.append((str(m["Machine"]), _sr_pct(m[value_col]), get_oee_chart_status_color(m[value_col])))
    return "Najslabije mašine", items


def render_oee_detail_card(rows, drill_metric, metric_col, title):
    data = oee_detail_card_data(rows, drill_metric, metric_col)
    if data is None:
        st.markdown(ui.drill_empty_html(title, "Nema unosa za ovaj period."), unsafe_allow_html=True)
        return None
    entries = len(rows)
    badge = f"{entries} {'unos' if entries == 1 else 'unosa'}"
    header = f"{title} · {OEE_DRILL_LABELS.get(drill_metric, 'OEE')} {_sr_pct(data['value'])}"
    st.markdown(ui.drill_card_html(header, badge, data), unsafe_allow_html=True)
    return data


def _oee_apply_chart_click(chart_key, selection_key, slots):
    """Turn a new click in the chart into the selected period (read before drawing)."""
    points = _oee_chart_points(chart_key)
    signature = repr([(p.get("x"), p.get("customdata")) for p in points])
    seen_key = f"{chart_key}_seen"
    if points and st.session_state.get(seen_key) != signature:
        point = points[-1]
        custom = point.get("customdata")
        if isinstance(custom, (list, tuple)):
            custom = custom[0] if custom else None
        keys = {slot["key"] for slot in slots}
        picked = custom if custom in keys else None
        if picked is None:
            by_label = {slot["label"]: slot["key"] for slot in slots}
            picked = by_label.get(str(point.get("x")))
        if picked:
            st.session_state[selection_key] = picked
    st.session_state[seen_key] = signature


def _oee_filter_values(prefix):
    if not prefix:
        return {}
    return {suffix: st.session_state[f"{prefix}_{suffix}"]
            for suffix in ("project", "process", "machine", "metric") if f"{prefix}_{suffix}" in st.session_state}


def _oee_drill_navigate(target_page, period_value, src_page, crumb_label, drill_metric):
    """Button callback (runs before the next script run, so widget keys may be set)."""
    state = st.session_state
    src_prefix = OEE_PAGE_FILTER_PREFIX.get(src_page)
    filters = _oee_filter_values(src_prefix)
    dst_prefix = OEE_PAGE_FILTER_PREFIX.get(target_page)
    if dst_prefix:
        for suffix, value in filters.items():
            state[f"{dst_prefix}_{suffix}"] = value
    trail = list(state.get("oee_drill_trail") or [])
    if state.get("oee_drill_leaf") != src_page:
        trail = []
    src_period_key = OEE_PAGE_PERIOD_KEY.get(src_page)
    trail.append({
        "label": crumb_label, "page": src_page, "filters": filters,
        "period": state.get(src_period_key) if src_period_key else None,
    })
    state["oee_drill_trail"] = trail[-4:]
    state["oee_drill_leaf"] = target_page
    period_key = OEE_PAGE_PERIOD_KEY.get(target_page)
    if period_key and period_value is not None:
        state[period_key] = period_value
    view_prefix = OEE_PAGE_VIEW_PREFIX.get(target_page)
    if view_prefix:
        state[f"{view_prefix}_drill_metric"] = drill_metric
        state.pop(f"{view_prefix}_drill_sel", None)
    state["oee_page_selector"] = target_page


def _oee_drill_back(index):
    state = st.session_state
    trail = list(state.get("oee_drill_trail") or [])
    if index < 0 or index >= len(trail):
        return
    crumb = trail[index]
    page = crumb.get("page")
    prefix = OEE_PAGE_FILTER_PREFIX.get(page)
    if prefix:
        for suffix, value in (crumb.get("filters") or {}).items():
            state[f"{prefix}_{suffix}"] = value
    period_key = OEE_PAGE_PERIOD_KEY.get(page)
    if period_key and crumb.get("period") is not None:
        state[period_key] = crumb["period"]
    state["oee_drill_trail"] = trail[:index]
    state["oee_drill_leaf"] = page
    state["oee_page_selector"] = page


def render_oee_drill_trail(current_page):
    """Breadcrumb after drilling down: 2026 › 2026-10 › 2026-CW43 › (this page)."""
    trail = st.session_state.get("oee_drill_trail") or []
    if not trail:
        return
    if st.session_state.get("oee_drill_leaf") != current_page:
        st.session_state["oee_drill_trail"] = []
        return
    columns = st.columns([1] * len(trail) + [max(1, 6 - len(trail))])
    for index, crumb in enumerate(trail):
        with columns[index]:
            st.button(f"← {crumb.get('label', '')}", key=f"oee_drill_crumb_{index}", on_click=_oee_drill_back,
                      args=(index,), use_container_width=True)


def _render_oee_sub_period(rows, level, drill_metric, metric_col, slot_title, key_prefix):
    """Inside the clicked period: its weeks (month), its days (week) or its machines (day)."""
    value_col = oee_drill_value_col(drill_metric, metric_col)
    label = OEE_DRILL_LABELS.get(drill_metric, "OEE")
    show_target = drill_metric == "oee"
    if level in ("month", "week"):
        child = "week" if level == "month" else "day"
        sub_work, sub_slots = oee_period_slots(rows, child)
        if not any(slot["has"] for slot in sub_slots):
            return
        sub = aggregate_oee(sub_work, ["_pkey"])
        values = dict(zip(sub["_pkey"].astype(str), pd.to_numeric(sub[value_col], errors="coerce").fillna(0).astype(float)))
        title = ("Nedelje u periodu" if child == "week" else "Dani u nedelji") + f" {slot_title} · {label}"
        fig = build_oee_drill_figure(sub_slots, values, None, title, label, show_target, height=280)
        st.plotly_chart(fig, use_container_width=True, key=f"{key_prefix}_drill_sub")
    elif "Machine" in rows.columns and rows["Machine"].nunique() > 1:
        by_machine = aggregate_oee(rows, ["Machine"])
        plot_oee_ranking(by_machine, "Machine", value_col, f"Mašine · {slot_title} · {label}", f"{key_prefix}_drill_sub")


def render_oee_drilldown(period_base, metric_col, machine_filter, period_label, level, key_prefix, page_name=None):
    """One trend chart with a metric switch; click a period -> detail card below."""
    work, slots = oee_period_slots(period_base, level)
    if not slots or not any(slot["has"] for slot in slots):
        st.warning("Nema podataka za trend.")
        return
    metric_key = f"{key_prefix}_drill_metric"
    if st.session_state.get(metric_key) not in OEE_DRILL_METRICS:
        st.session_state[metric_key] = "oee"
    drill_metric = st.radio(
        "Pokazatelj na grafikonu", OEE_DRILL_METRICS, horizontal=True, key=metric_key,
        format_func=lambda m: OEE_DRILL_LABELS.get(m, m), label_visibility="collapsed",
    )
    value_col = oee_drill_value_col(drill_metric, metric_col)
    label = OEE_DRILL_LABELS.get(drill_metric, "OEE")
    trend = aggregate_oee(work, ["_pkey"])
    values = dict(zip(trend["_pkey"].astype(str), pd.to_numeric(trend[value_col], errors="coerce").fillna(0).astype(float)))

    selection_key = f"{key_prefix}_drill_sel"
    chart_key = f"{key_prefix}_drill_chart_{drill_metric}"
    _oee_apply_chart_click(chart_key, selection_key, slots)
    keys = [slot["key"] for slot in slots]
    selected = st.session_state.get(selection_key)
    if selected not in keys:
        selected = [slot["key"] for slot in slots if slot["has"]][-1]
        st.session_state[selection_key] = selected
    slot = slots[keys.index(selected)]

    fig = build_oee_drill_figure(
        slots, values, selected, f"{label} · {period_label}", label,
        show_target=(drill_metric == "oee" and metric_col != "IWON_OEE_%"),
    )
    _plotly_selectable(fig, chart_key)
    st.caption("Klikni stubić ili tačku — ispod se otvaraju detalji tog perioda. Siva polja su periodi bez unosa.")

    rows = work[work["_pkey"].astype(str) == selected]
    render_oee_detail_card(rows, drill_metric, metric_col, slot["title"])
    if rows.empty:
        return
    if drill_metric == "a":
        render_loss_pareto(rows, title=f"Uzroci · {slot['title']}", compact=True)
    _render_oee_sub_period(rows, level, drill_metric, metric_col, slot["title"], key_prefix)

    target_page = OEE_LEVEL_TARGET_PAGE.get(level)
    current_page = page_name or st.session_state.get("oee_page_selector")
    if target_page and current_page and target_page != current_page and slot.get("period") is not None:
        crumb = "Dashboard" if current_page == "Dashboard" else period_label
        st.button(
            f"🔎 Otvori detaljnije: {slot['title']}",
            key=f"{key_prefix}_drill_open",
            on_click=_oee_drill_navigate,
            args=(target_page, slot["period"], current_page, crumb, drill_metric),
        )


def render_oee_machine_compare(period_base, metric_col, period_label, key_prefix):
    """Ranking of machines; click a machine -> its detail card."""
    machine_oee = aggregate_oee(period_base, ["Project", "Process", "Machine"])
    if machine_oee.empty:
        st.warning("Nema podataka za poređenje mašina.")
        return
    metric_label = OEE_METRIC_LABELS.get(metric_col, metric_col)
    extra = {str(r["Machine"]): f"{_sr_num(r['Total_Pcs'])} prolaza · {_sr_num(round(float(r['Machine_Run_Time']) / 60, 1))} h rada"
             for _, r in machine_oee.iterrows()}
    picked = plot_oee_ranking(machine_oee, "Machine", metric_col, f"{metric_label} · rang mašina · {period_label}",
                              f"{key_prefix}_machine_rank", selectable=True, extra=extra,
                              flags=oi.low_volume_flags(machine_oee))
    if picked:
        rows = period_base[period_base["Machine"].astype(str) == picked]
        render_oee_detail_card(rows, "oee", metric_col, f"{picked} · {period_label}")
    else:
        st.caption("Klikni mašinu za njen OEE, dostupnost, performanse i kvalitet.")


def _oee_index_kwargs(key, options):
    """Default to the newest period, but never pass index when the key is already
    set (drill-down navigation sets it) - Streamlit warns about both together."""
    if key in st.session_state and st.session_state.get(key) in list(options):
        return {}
    st.session_state.pop(key, None)
    return {"index": len(options) - 1 if options else 0}


# =========================
# v11: DOWNTIME CAUSES, OEE SETTINGS, PRIVATE IWON ACCESS
# =========================
OEE_EVENTS_SHEET_NAME = "DOWNTIME_EVENTS"
OEE_CAUSES_SHEET_NAME = "DOWNTIME_CAUSES"
OEE_SETTINGS_SHEET_NAME = "OEE_SETTINGS"
OEE_SETTINGS_COLUMNS = ["Setting", "Scope", "Value", "Updated_By", "Updated_At"]
IWON_COMPARE_SHEET_NAME = "IWON_COMPARE"
IWON_HISTORY_SHEET_NAME = "IWON_PLAN_HISTORY"
IWON_CAUSE_SHEET_NAME = "IWON_CAUSE_PLAN"
OEE_ACTION_PREFIX = "[OEE]"
OEE_ACTION_EXTRA_COLUMNS = ["Due_Date", "Source_Ref"]
SETTING_PRICE = "CENA_KOMADA"
SETTING_DESCRIPTION = "OPIS_PROCESA"
SETTING_MGMT_EMAIL = "UPRAVA_EMAIL"
SETTING_MGMT_EMAIL_ON = "UPRAVA_EMAIL_AKTIVNO"
OEE_REFERENCE = 85.0
OEE_GLOSSARY = {
    "OEE": "Ukupna efikasnost opreme: koliko je od vremena kad je linija trebalo da radi stvarno napravljeno dobrih "
           "komada punom brzinom. 100 % = bez zastoja, punom brzinom, bez RW i škarta. OEE = Dostupnost × Performanse × Kvalitet.",
    "Dostupnost": "Deo raspoloživog vremena u kom mašina zaista radi. Smanjuju je kvarovi, podešavanja i čekanje.",
    "Performanse": "Kod CT obračuna svaki dodatni pun prolaz (RW) vredi jedan ciklus. Target se prati po OK komadima.",
    "Kvalitet": "Idealno vreme OK komada podeljeno idealnim vremenom svih prolaza. Kod targeta se koristi OK / prolazi.",
    "RW i Scrap": "RW broji dodatne pune prolaze. Scrap broji konačno odbačene komade. Fizički komadi = OK + Scrap.",
    "Organizacioni gubici": "Vreme kad mašina može da radi, ali ne radi zbog organizacije: čeka materijal, nema operatera, sastanak.",
    "CT": "Vreme ciklusa: koliko sekundi treba za jedan komad kad sve radi kako treba.",
    "Referenca 85 %": "Svetski uobičajen nivo dobrog OEE-a za diskretnu proizvodnju; služi samo za poređenje.",
}


def _cell_raw(value):
    """Value for a RAW write: dates as dd.mm.yyyy text, numbers stay numbers."""
    if value is None:
        return ""
    if isinstance(value, float) and math.isnan(value):
        return ""
    if isinstance(value, (pd.Timestamp, datetime)):
        return value.strftime("%d.%m.%Y")
    if isinstance(value, date):
        return value.strftime("%d.%m.%Y")
    if hasattr(value, "item"):
        try:
            return value.item()
        except Exception:
            pass
    return value


def _open_or_create_tab(sheet_id, name, columns, seed_rows=None):
    """Open a tab; create it (with header and optional seed rows) when missing.

    Only new tabs are ever created - existing tabs are never renamed or deleted.
    """
    spreadsheet = get_spreadsheet(sheet_id)
    try:
        return spreadsheet.worksheet(name)
    except gspread.exceptions.WorksheetNotFound:
        ws = spreadsheet.add_worksheet(title=name, rows=1000, cols=max(len(columns), 12))
        ws.update("A1", [list(columns)] + [[_cell_raw(v) for v in row] for row in (seed_rows or [])],
                  value_input_option="RAW")
        return ws


def _tab_frame(sheet_id, name, columns, seed_rows=None, live=False):
    ws = _open_or_create_tab(sheet_id, name, columns, seed_rows)
    with (fresh_reads() if live else _contextlib.nullcontext()):
        values = ws.get_all_values()
    headers = _ensure_sheet_headers(ws, columns, header_row=values[0] if values else [])
    if values:
        values = [headers] + values[1:]
    return ws, headers, _records_frame_from_values(values, columns)


def _row_for_headers(headers, columns, record):
    mapping = _canonical_header_map(headers, columns)
    by_norm = {_norm_sheet_col(k): v for k, v in record.items()}
    return [_cell_raw(record.get(mapping.get(i, h), by_norm.get(_norm_sheet_col(h), ""))) for i, h in enumerate(headers)]


def _known_width(headers, columns):
    """Number of leading columns that belong to us (user columns to the right stay untouched)."""
    mapping = _canonical_header_map(headers, columns)
    known = set(columns)
    width = 0
    for index in range(len(headers)):
        if mapping.get(index) in known:
            width = index + 1
        else:
            break
    return max(width, 1)


def _append_tab_rows(ws, headers, columns, records):
    rows = [_row_for_headers(headers, columns, r) for r in records]
    if rows:
        ws.append_rows(rows, value_input_option="RAW", table_range="A1")


def _upsert_tab_rows(ws, headers, columns, existing, key_cols, records):
    """Update rows with the same key in place (one batch), append new ones."""
    width = _known_width(headers, columns)
    last_col = _column_number_to_letter(width)

    def key_of(item):
        return tuple(str(_cell_raw(item.get(k, ""))).strip().casefold() for k in key_cols)

    row_by_key = {}
    if existing is not None and not existing.empty:
        for _, row in existing.iterrows():
            row_by_key.setdefault(key_of(row), int(row["_row"]))
    updates, appends = [], []
    for record in records:
        values = _row_for_headers(headers, columns, record)[:width]
        target = row_by_key.get(key_of(record))
        if target:
            updates.append({"range": f"A{target}:{last_col}{target}", "values": [values]})
        else:
            appends.append(values)
    if updates:
        ws.batch_update(updates, value_input_option="RAW")
    if appends:
        ws.append_rows(appends, value_input_option="RAW", table_range="A1")
    return len(updates), len(appends)


# ---------------------------------------------------------------- settings
@st.cache_data(ttl=3600, show_spinner=False)
def load_oee_settings():
    try:
        _, _, df = _tab_frame(OEE_SHEET_ID, OEE_SETTINGS_SHEET_NAME, OEE_SETTINGS_COLUMNS)
    except Exception:
        return {}
    return {(str(r["Setting"]).strip().upper(), str(r["Scope"]).strip().casefold()): str(r["Value"]).strip()
            for _, r in df.iterrows() if str(r["Setting"]).strip()}


def oee_setting(setting, scope="", default=""):
    return load_oee_settings().get((str(setting).upper(), str(scope).strip().casefold()), default)


def save_oee_settings(records):
    """records: list of (setting, scope, value)."""
    ws, headers, df = _tab_frame(OEE_SHEET_ID, OEE_SETTINGS_SHEET_NAME, OEE_SETTINGS_COLUMNS, live=True)
    who = _current_user_display_name()
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    rows = [{"Setting": str(s).upper(), "Scope": str(sc).strip(), "Value": v, "Updated_By": who, "Updated_At": now}
            for s, sc, v in records]
    _upsert_tab_rows(ws, headers, OEE_SETTINGS_COLUMNS, df, ["Setting", "Scope"], rows)
    load_oee_settings.clear()


def price_per_piece(project):
    raw = str(oee_setting(SETTING_PRICE, project, "") or "").replace(",", ".").strip()
    try:
        value = float(raw)
        return value if value > 0 else None
    except ValueError:
        return None


def process_description(project, process):
    return oee_setting(SETTING_DESCRIPTION, f"{project}|{process}", "")


# ---------------------------------------------------------------- causes & events
@st.cache_data(ttl=3600, show_spinner=False)
def load_downtime_causes():
    seed = [[t, c, l, "YES", i + 1] for i, (t, c, l) in enumerate(oi.DEFAULT_CAUSES)]
    try:
        _, _, df = _tab_frame(OEE_SHEET_ID, OEE_CAUSES_SHEET_NAME, oi.DOWNTIME_CAUSE_COLUMNS, seed_rows=seed)
    except Exception:
        return oi.default_causes_frame()
    return oi.clean_causes(df.drop(columns=["_row"], errors="ignore"))


def save_downtime_causes(edited):
    """Upsert the catalogue; removed causes are switched off (Active = NO), never deleted."""
    ws, headers, df = _tab_frame(OEE_SHEET_ID, OEE_CAUSES_SHEET_NAME, oi.DOWNTIME_CAUSE_COLUMNS, live=True)
    rows = []
    keep = set()
    for index, row in enumerate(edited.to_dict("records")):
        cause = str(row.get("Cause", "") or "").strip()
        if not cause:
            continue
        loss = str(row.get("Loss_Type", "") or "").strip()
        loss = loss if loss in oi.LOSS_TYPES else oi.LOSS_DOWNTIME
        lever = str(row.get("Lever", "") or "").strip().lower()
        lever = lever if lever in (oi.LEVER_FREQUENCY, oi.LEVER_DURATION) else oi.LEVER_DURATION
        active = "NO" if str(row.get("Active", "YES")).strip().upper() in ("NO", "NE", "FALSE", "0") else "YES"
        rows.append({"Loss_Type": loss, "Cause": cause, "Lever": lever, "Active": active, "Sort": index + 1})
        keep.add((loss.casefold(), cause.casefold()))
    for _, row in df.iterrows():
        if (str(row["Loss_Type"]).strip().casefold(), str(row["Cause"]).strip().casefold()) not in keep and str(row["Cause"]).strip():
            rows.append({"Loss_Type": row["Loss_Type"], "Cause": row["Cause"], "Lever": row["Lever"], "Active": "NO",
                         "Sort": row["Sort"]})
    _upsert_tab_rows(ws, headers, oi.DOWNTIME_CAUSE_COLUMNS, df, ["Loss_Type", "Cause"], rows)
    load_downtime_causes.clear()


def cause_options(loss_type=None):
    causes = load_downtime_causes()
    if loss_type:
        causes = causes[causes["Loss_Type"] == loss_type]
    return causes["Cause"].tolist()


@st.cache_data(ttl=300, show_spinner=False)
def load_app_downtime_events():
    try:
        _, _, df = _tab_frame(OEE_SHEET_ID, OEE_EVENTS_SHEET_NAME, oi.DOWNTIME_EVENT_COLUMNS)
    except Exception:
        return oi.normalize_events(None)
    return oi.normalize_events(df)


@st.cache_data(ttl=600, show_spinner=False)
def load_form_downtime_events():
    """Technicians' Google Form for downtime, read-only, mapped to the catalogue."""
    try:
        ws = get_worksheet(PROCESS_DOWNTIME_SHEET_ID, PROCESS_DOWNTIME_SHEET_NAME)
        values = ws.get_all_values()
        if not values:
            return oi.normalize_events(None)
        headers = [str(h).strip() for h in values[0]]
        frame = pd.DataFrame([r + [""] * (len(headers) - len(r)) for r in values[1:]], columns=headers)
        master, _missing = load_oee_master()
        return oi.normalize_events(oi.form_rows_to_events(frame, master, load_downtime_causes()))
    except Exception:
        return oi.normalize_events(None)


def load_all_downtime_events():
    """Downtime reasons entered in the app (OEE input). Forms of other departments are
    not mixed into OEE - the maintenance form is only compared (OEE → Zastoji vs održavanje)."""
    frames = [f for f in (load_app_downtime_events(),) if f is not None and not f.empty]
    if not frames:
        return oi.normalize_events(None)
    events = pd.concat(frames, ignore_index=True)
    return events.drop_duplicates(subset=["Event_ID"], keep="first").reset_index(drop=True)


def _now_local():
    return datetime.now(ZoneInfo("Europe/Belgrade")).replace(tzinfo=None)


def _new_event_id(prefix="DT"):
    return f"{prefix}-{_now_local():%Y%m%d%H%M%S}-{uuid.uuid4().hex[:6]}"


def _shift_date(moment):
    """A night shift that runs past midnight belongs to the day it started."""
    return (moment - timedelta(days=1)).date() if moment.time() < time(6, 0) else moment.date()


def save_downtime_events(records):
    ws, headers, _df = _tab_frame(OEE_SHEET_ID, OEE_EVENTS_SHEET_NAME, oi.DOWNTIME_EVENT_COLUMNS, live=True)
    _append_tab_rows(ws, headers, oi.DOWNTIME_EVENT_COLUMNS, records)
    load_app_downtime_events.clear()


def start_downtime_event(project, process, machine, cause="", loss_type=oi.LOSS_DOWNTIME, note=""):
    now = _now_local()
    record = {
        "Event_ID": _new_event_id(), "Datum": _shift_date(now), "Shift": oi.shift_for_time(now.time()),
        "Project": project, "Process": process, "Machine": machine, "Loss_Type": loss_type, "Cause": cause,
        "Minutes": "", "Start_Time": now.strftime("%H:%M"), "End_Time": "", "Status": oi.STATUS_OPEN, "Note": note,
        "Source": oi.SOURCE_PHONE, "Entered_By": _current_user_display_name(),
        "Created_At": now.strftime("%Y-%m-%d %H:%M:%S"), "Updated_At": "",
    }
    save_downtime_events([record])
    return record


def finish_downtime_event(event_id, cause, note=""):
    """Close a running downtime: duration = now - start (across midnight too)."""
    ws, headers, df = _tab_frame(OEE_SHEET_ID, OEE_EVENTS_SHEET_NAME, oi.DOWNTIME_EVENT_COLUMNS, live=True)
    match = df[df["Event_ID"].astype(str).str.strip() == str(event_id).strip()]
    if match.empty:
        raise ValueError("Zastoj nije pronađen (možda ga je neko već završio).")
    row = match.iloc[0].to_dict()
    if str(row.get("Status", "")).strip() != oi.STATUS_OPEN:
        raise ValueError("Ovaj zastoj je već završen.")
    now = _now_local()
    day = oi._parse_date(row.get("Datum"))
    start_text = str(row.get("Start_Time", "") or "00:00")
    hours, minutes = (int(x) for x in re.match(r"^(\d{1,2})[:.](\d{2})", start_text).groups())
    started = datetime.combine(day.date(), time(hours % 24, minutes % 60))
    if started.time() < time(6, 0):
        started += timedelta(days=1)  # night shift: started after midnight of the shift date
    duration = max((now - started).total_seconds() / 60.0, 1.0)
    known = {c.Cause: c.Loss_Type for c in load_downtime_causes().itertuples(index=False)}
    row.update({
        "Cause": cause, "Loss_Type": known.get(cause, oi.LOSS_DOWNTIME), "Minutes": round(duration, 1),
        "End_Time": now.strftime("%H:%M"), "Status": oi.STATUS_DONE,
        "Note": note or row.get("Note", ""), "Updated_At": now.strftime("%Y-%m-%d %H:%M:%S"),
    })
    row.pop("_row", None)
    _upsert_tab_rows(ws, headers, oi.DOWNTIME_EVENT_COLUMNS, df, ["Event_ID"], [row])
    load_app_downtime_events.clear()
    return row


def replace_oee_allocation(day, project, process, machine, shift_label, allocation):
    """Causes typed in the OEE input replace earlier ones of the same shift entry."""
    ws, headers, df = _tab_frame(OEE_SHEET_ID, OEE_EVENTS_SHEET_NAME, oi.DOWNTIME_EVENT_COLUMNS, live=True)
    day = pd.Timestamp(day).normalize()
    code = oi.shift_code(shift_label)
    if not df.empty:
        dates = df["Datum"].map(oi._parse_date)
        old = df[
            (df["Source"].astype(str).str.strip() == oi.SOURCE_OEE) & (dates == day)
            & (df["Project"].astype(str).str.strip() == str(project).strip())
            & (df["Process"].astype(str).str.strip() == str(process).strip())
            & (df["Machine"].astype(str).str.strip() == str(machine).strip())
            & (df["Shift"].map(oi.shift_code) == code)
        ]
        if not old.empty:
            _delete_worksheet_rows_batch(ws, old["_row"].astype(int).tolist())
    now = _now_local().strftime("%Y-%m-%d %H:%M:%S")
    records = [{
        "Event_ID": _new_event_id("OEE"), "Datum": day, "Shift": code, "Project": project, "Process": process,
        "Machine": machine, "Loss_Type": item["Loss_Type"], "Cause": oi.clean_reason(item["Cause"]), "Minutes": item["Minutes"],
        "Start_Time": "", "End_Time": "", "Status": oi.STATUS_DONE, "Note": "", "Source": oi.SOURCE_OEE,
        "Entered_By": _current_user_display_name(), "Created_At": now, "Updated_At": "",
    } for item in allocation]
    if records:
        _append_tab_rows(ws, headers, oi.DOWNTIME_EVENT_COLUMNS, records)
    load_app_downtime_events.clear()


def allocation_editor_frame():
    return pd.DataFrame({"Uzrok": pd.Series([None, None, None], dtype="object"),
                         "Minuta": pd.Series([None, None, None], dtype="float")})


# ---------------------------------------------------------------- IWON access
def iwon_allowed_users():
    raw = _get_secret_value("IWON_USERS", ("iwon", "USERS"), default="")
    if isinstance(raw, (list, tuple)) or (hasattr(raw, "__iter__") and not isinstance(raw, (str, bytes, dict))):
        names = list(raw)
    else:
        names = re.split(r"[,;\s]+", str(raw or ""))
    # Tolerate any notation: ["Stefan"], 'Stefan', Stefan, stefan
    return {str(n).strip().strip("[]'\" ").casefold() for n in names if str(n).strip().strip("[]'\" ")}


def can_see_iwon(user=None):
    """IWON is private: only usernames listed in the IWON_USERS secret.

    The list lives in Streamlit secrets on purpose - nobody can grant himself
    access from inside the application (not even an administrator).
    """
    user = user or _session_user()
    username = str(user.get("username", "") or "").strip().casefold()
    return bool(username) and username in iwon_allowed_users()


# =========================
# v11: OEE FOR MANAGERS (clear without knowing the line)
# =========================
def _status_for_pct(value, reference=OEE_REFERENCE):
    try:
        value = float(value)
    except Exception:
        return "neutral"
    if value >= reference:
        return "ok"
    if value >= 70:
        return "warn"
    return "alarm"


def _oee_filter_scope(df, project=None, process=None, machine=None):
    if df is None or df.empty:
        return df
    out = df
    if project:
        out = out[out["Project"].astype(str) == str(project)]
    if process:
        out = out[out["Process"].astype(str) == str(process)]
    if machine and machine not in ("Sve", "ALL"):
        out = out[out["Machine"].astype(str) == str(machine)]
    return out


def _scope_machines(project, process, machine=None, start=None, end=None):
    if machine and machine not in ("Sve", "ALL"):
        return [str(machine)]
    try:
        master = _ops_state().master(_ops_day(start) if start is not None else None,
                                     _ops_day(end) if end is not None else None)
        scoped = master[(master["Project"].astype(str) == str(project)) & (master["Process"].astype(str) == str(process))]
        return sorted(scoped["Machine"].astype(str).str.strip().unique().tolist())
    except Exception:
        return []


def oee_period_context(oee_base, period_rows, kind, project, process, machine, start=None, end=None, label=""):
    """Everything the manager summary needs about the period and the one before it."""
    start = pd.Timestamp(start).normalize() if start is not None else None
    end = pd.Timestamp(end).normalize() if end is not None else None
    previous = None
    if oee_base is not None and not oee_base.empty and start is not None and end is not None:
        scope = _oee_filter_scope(oee_base, project, process, machine)
        if kind == "day":
            earlier = scope[scope["Datum"] < start]
            if not earlier.empty:
                last = earlier["Datum"].max().normalize()
                previous = earlier[earlier["Datum"].dt.normalize() == last]
        elif kind == "month":
            prev_end = start - pd.Timedelta(days=1)
            prev_start = prev_end.replace(day=1)
            previous = scope[(scope["Datum"] >= prev_start) & (scope["Datum"] <= prev_end)]
        elif kind == "year":
            previous = scope[scope["Datum"].dt.year == start.year - 1]
        else:
            length = (end - start).days + 1
            previous = scope[(scope["Datum"] >= start - pd.Timedelta(days=length)) & (scope["Datum"] < start)]
        if previous is not None and previous.empty:
            previous = None
    period_names = {"day": "ovog dana", "week": "ove nedelje", "month": "ovog meseca", "year": "ove godine"}
    return {
        "kind": kind, "start": start, "end": end, "label": label, "project": project, "process": process,
        "machine": machine, "previous": previous, "period_name": period_names.get(kind, "u izabranom periodu"),
        "machines": _scope_machines(project, process, machine, start, end),
    }


def _top_loss_text(pareto):
    if pareto is None or pareto.empty:
        return None
    named = pareto[pareto["Cause"] != oi.UNCAUSED]
    if named.empty:
        return None
    row = named.iloc[0]
    return f"{row['Cause']} ({_sr_num(row['Minutes'])} min)"


def render_oee_manager_summary(period_base, metric_col, ctx):
    """Sentence + KPI tiles with change + losses + data coverage, above every OEE chart."""
    if period_base is None or period_base.empty:
        return
    project, process = ctx.get("project"), ctx.get("process")
    description = process_description(project, process) if project and process else ""
    if description:
        st.caption(f"{project} · {process} — {description}")
    summary = aggregate_oee_as_weighted_daily(period_base)
    if summary.empty:
        return
    row = summary.iloc[0]
    previous_row = None
    if ctx.get("previous") is not None:
        prev = aggregate_oee_as_weighted_daily(ctx["previous"])
        previous_row = prev.iloc[0] if not prev.empty else None
    availability_col, performance_col = get_oee_component_columns(metric_col)
    value = float(row.get(metric_col, 0) or 0)
    previous_value = float(previous_row.get(metric_col, 0)) if previous_row is not None else None

    events = load_all_downtime_events()
    pareto = oi.loss_pareto(_events_for_rows(events, period_base), period_base)
    cov = None
    metric_label = OEE_METRIC_LABELS.get(metric_col, "OEE")
    sentence = oi.headline(metric_label, value, previous_value, OEE_REFERENCE, ctx.get("period_name", ""),
                           _top_loss_text(pareto), cov)
    st.markdown(ui.headline_html(sentence, _status_for_pct(value)), unsafe_allow_html=True)

    _ops_coverage_notice(period_base, ctx, "summary")

    def tile(label, column, glossary_key):
        current = float(row.get(column, 0) or 0)
        before = float(previous_row.get(column, 0)) if previous_row is not None else None
        foot, direction = oi.delta_text(current, before)
        return {"label": label, "value": _sr_pct(current, 1), "status": _status_for_pct(current),
                "foot": foot + (" od prethodnog perioda" if direction in ("up", "down") else ""),
                "foot_status": direction, "tooltip": OEE_GLOSSARY.get(glossary_key, "")}

    tiles = [
        tile(metric_label, metric_col, "OEE"),
        tile("Dostupnost", availability_col, "Dostupnost"),
        tile("Performanse", performance_col, "Performanse"),
        tile("Kvalitet", _oee_quality_field(metric_col), "Kvalitet"),
    ]
    st.markdown(ui.stat_tiles_html(tiles), unsafe_allow_html=True)

    totals = aggregate_oee(period_base.assign(_T="T"), ["_T"])
    lost = oi.lost_summary(totals.iloc[0] if not totals.empty else {}, price_per_piece(project) if project else None)
    lost_tiles = [
        {"label": "Manje komada od targeta", "value": f"{_sr_num(round(lost['lost_pieces']))} kom",
         "status": "warn" if lost["lost_pieces"] > 0 else "ok",
         "sub": f"{_sr_num(lost['ok'])} OK · target {_sr_num(lost['target'])}"},
        {"label": "Izgubljeno vreme", "value": f"{lost['lost_hours']:.1f} h".replace(".", ","),
         "status": "alarm" if lost["lost_hours"] > 0 else "ok",
         "sub": f"zastoji {lost['down_hours']:.1f} h · org. gubici {lost['org_hours']:.1f} h".replace(".", ","),
         "tooltip": OEE_GLOSSARY["Organizacioni gubici"]},
    ]
    if lost.get("value") is not None:
        lost_tiles.append({"label": "Vrednost gubitka", "value": f"≈ {_sr_num(round(lost['value']))} €", "status": "alarm",
                           "sub": f"{_sr_num(round(lost['lost_pieces']))} kom × {_sr_num(lost['price'])} €/kom"})
    st.markdown(ui.stat_tiles_html(lost_tiles), unsafe_allow_html=True)
    with st.expander("Šta znače pojmovi?"):
        st.markdown("\n".join(f"- **{name}** — {text}" for name, text in OEE_GLOSSARY.items()))


def render_loss_pareto(rows, title="Zašto smo gubili vreme", compact=False):
    events = load_all_downtime_events()
    pareto = oi.loss_pareto(_events_for_rows(events, rows), rows)
    if pareto.empty:
        if not compact:
            st.info("Za ovaj period nema zastoja ni organizacionih gubitaka.")
        return pareto
    named_minutes = float(pareto.loc[pareto["Cause"] != oi.UNCAUSED, "Minutes"].sum())
    if named_minutes <= 0 and not compact:
        st.info("Za ovaj period još nema unetih uzroka. Uzroci se unose u OEE unosu, ispod polja Zastoj i Organizacioni gubici.")
    top = pareto.head(6 if compact else 10)
    largest = float(top["Minutes"].max()) or 1.0
    colors = {oi.LOSS_DOWNTIME: "#EF4444", oi.LOSS_ORGANISATIONAL: "#F59E0B"}
    items = [{
        "label": r["Cause"], "pct": r["Minutes"] / largest * 100, "color": colors.get(r["Loss_Type"], "#64748B"),
        "value_html": f"<b>{_sr_num(round(r['Minutes'], 1))} min</b> · {_sr_num(round(r['Cum_%']))} %",
    } for _, r in top.iterrows()]
    total = float(pareto["Minutes"].sum())
    note = ("Crveno = zastoj mašine, žuto = organizacioni gubitak, sivo = stari unosi bez uzroka. "
            "Procenat je zbirni (Pareto).")
    st.markdown(ui.bar_rows_html(items, f"{title} · {_sr_num(round(total))} min", "" if compact else note), unsafe_allow_html=True)
    return pareto


def render_oee_shift_compare(period_base, metric_col):
    if period_base is None or period_base.empty or "Shift" not in period_base.columns:
        return
    by_shift = aggregate_oee(period_base.assign(_S=period_base["Shift"].astype(str).str.strip()), ["_S"])
    if by_shift.empty or len(by_shift) < 2 and str(by_shift.iloc[0]["_S"]).lower().startswith("all"):
        return
    order = {"1st": 0, "2nd": 1, "3rd": 2}
    by_shift["_o"] = by_shift["_S"].map(lambda s: order.get(oi.shift_code(s), 9))
    names = {"1st": "1. smena (06–14)", "2nd": "2. smena (14–22)", "3rd": "3. smena (22–06)", "ALL": "Sve smene (zbirni unos)"}
    items = [{
        "label": names.get(oi.shift_code(r["_S"]), r["_S"]), "pct": float(r[metric_col]),
        "color": get_oee_chart_status_color(r[metric_col]),
        "value_html": f"<b>{_sr_pct(r[metric_col], 1)}</b> · {_sr_num(r['Total_Pcs'])} prolaza",
    } for _, r in by_shift.sort_values("_o").iterrows()]
    st.markdown(ui.bar_rows_html(items, f"{OEE_METRIC_LABELS.get(metric_col, 'OEE')} po smenama"), unsafe_allow_html=True)


def load_oee_actions(project=None, process=None):
    tasks, errors = load_tasks_data()
    if errors or tasks is None or tasks.empty:
        return pd.DataFrame()
    title = tasks["Task_Title"].astype(str)
    ref = tasks["Source_Ref"].astype(str) if "Source_Ref" in tasks.columns else pd.Series("", index=tasks.index)
    actions = tasks[title.str.startswith(OEE_ACTION_PREFIX) | ref.str.startswith("OEE|")].copy()
    if actions.empty:
        return actions
    actions["_ref"] = ref.loc[actions.index]
    parts = actions["_ref"].str.split("|")
    actions["_project"] = parts.map(lambda p: p[1] if len(p) > 1 else "")
    actions["_process"] = parts.map(lambda p: p[2] if len(p) > 2 else "")
    actions["_machine"] = parts.map(lambda p: p[3] if len(p) > 3 else "")
    actions["_cause"] = parts.map(lambda p: p[4] if len(p) > 4 else "")
    if project:
        actions = actions[actions["_project"] == str(project)]
    if process:
        actions = actions[actions["_process"] == str(process)]
    due = actions["Due_Date"] if "Due_Date" in actions.columns else pd.Series("", index=actions.index)
    actions["_due"] = due.map(oi._parse_date)
    status = actions["Status"].astype(str).str.strip()
    actions["_open"] = ~status.str.casefold().isin(["completed", "closed", "done"])
    today = pd.Timestamp(_now_local().date())
    actions["_late"] = actions["_open"] & actions["_due"].notna() & (actions["_due"] < today)
    return actions


def create_oee_action(project, process, machine, cause, title, assigned_to, priority, due_date):
    lookup = _get_technician_lookup()
    tech_id = lookup["name_to_id"].get(str(assigned_to).strip(), "")
    email = lookup["id_to_email"].get(str(tech_id).strip().upper(), "") or lookup["name_to_email"].get(str(assigned_to).strip(), "")
    now = _now_local().strftime("%Y-%m-%d %H:%M:%S")
    clean_title = str(title).strip()
    if not clean_title.startswith(OEE_ACTION_PREFIX):
        clean_title = f"{OEE_ACTION_PREFIX} {clean_title}"
    row = {
        "Task_ID": _new_task_id(), "Assigned_Technician_ID": tech_id, "Assigned_To": assigned_to, "Assigned_Email": email,
        "Process": "Proces održavanje", "Task_Title": clean_title, "Task_Priority": priority, "Status": "Open",
        "Start_Date": "", "Start_Time": "", "End_Date": "", "End_Time": "", "Calculated_Duration": 0,
        "Effective_Duration": 0, "Created_By": _current_user_display_name(), "Created_By_Email": _current_user_email(),
        "Created_At": now, "Closed_By": "", "Closed_At": "",
        "Due_Date": due_date.strftime("%d.%m.%Y") if due_date else "",
        "Source_Ref": f"OEE|{project}|{process}|{machine}|{cause}",
    }
    _append_dict_to_sheet(TASKS_SHEET_NAME, row, list(TASK_REQUIRED_COLUMNS) + OEE_ACTION_EXTRA_COLUMNS)
    load_tasks_data.clear()
    try:
        send_task_created_email(row)
    except Exception:
        pass
    return row


def render_oee_actions(project, process, machine_filter, pareto, key_prefix, can_edit):
    st.markdown("### Akcije za ove gubitke")
    actions = load_oee_actions(project, process)
    if machine_filter not in (None, "Sve", "ALL") and not actions.empty:
        actions = actions[actions["_machine"].isin([str(machine_filter), ""])]
    if actions.empty:
        st.caption("Još nema akcija za ovaj proces.")
    else:
        table = pd.DataFrame({
            "Akcija": actions["Task_Title"].str.replace(OEE_ACTION_PREFIX, "", regex=False).str.strip(),
            "Mašina": actions["_machine"], "Uzrok": actions["_cause"], "Odgovoran": actions["Assigned_To"],
            "Rok": actions["_due"].map(lambda d: d.strftime("%d.%m.%Y") if pd.notna(d) else ""),
            "Status": ["kasni" if late else ("otvoreno" if is_open else "zatvoreno")
                       for late, is_open in zip(actions["_late"], actions["_open"])],
        })
        st.dataframe(table, use_container_width=True, hide_index=True)
    if not can_edit:
        return
    with st.expander("+ Napravi akciju iz gubitka"):
        causes = [c for c in (pareto["Cause"].tolist() if pareto is not None and not pareto.empty else []) if c != oi.UNCAUSED]
        causes = causes + [c for c in cause_options() if c not in causes]
        machines = _scope_machines(project, process, machine_filter)
        technicians = _get_technician_lookup().get("options", [])
        with st.form(f"{key_prefix}_action_form", clear_on_submit=True):
            c1, c2 = st.columns(2)
            with c1:
                cause = st.selectbox("Gubitak (uzrok)", causes or ["Ostalo (zastoj)"], key=f"{key_prefix}_action_cause")
            with c2:
                machine = st.selectbox("Mašina", (machines or ["—"]) + ["Cela linija"], key=f"{key_prefix}_action_machine")
            title = st.text_input("Šta treba uraditi", key=f"{key_prefix}_action_title",
                                  placeholder="npr. zameniti senzor prisustva na OP30")
            c3, c4, c5 = st.columns(3)
            with c3:
                assigned = st.selectbox("Odgovoran", technicians or [""], key=f"{key_prefix}_action_owner")
            with c4:
                priority = st.selectbox("Prioritet", ["Low", "Medium", "High", "Critical"], index=2, key=f"{key_prefix}_action_priority")
            with c5:
                due = st.date_input("Rok", value=_now_local().date() + timedelta(days=7), format="DD.MM.YYYY",
                                    key=f"{key_prefix}_action_due")
            submitted = st.form_submit_button("Sačuvaj akciju", use_container_width=True)
        if submitted:
            if not str(title or "").strip() or not assigned:
                st.error("Upiši šta treba uraditi i izaberi odgovornog.")
            else:
                try:
                    create_oee_action(project, process, machine, cause, f"{cause} – {machine}: {str(title).strip()}",
                                      assigned, priority, due)
                    st.success("Akcija je sačuvana u Work Tickets i dodeljena odgovornom.")
                except Exception as exc:
                    st.error(f"Akcija nije sačuvana (Google Sheets): {exc}")


# =========================
# v11: MANAGEMENT PAGE ("Uprava") + WEEKLY E-MAIL
# =========================
def _events_for_rows(events, rows):
    if events is None or events.empty or rows is None or rows.empty:
        return events.iloc[0:0] if events is not None else pd.DataFrame()
    keys = set(zip(pd.to_datetime(rows["Datum"], errors="coerce").dt.normalize(),
                   rows["Project"].astype(str), rows["Process"].astype(str), rows["Machine"].astype(str)))
    mask = [(d, str(p).strip(), str(q).strip(), str(m).strip()) in keys for d, p, q, m in zip(
        pd.to_datetime(events["Datum"], errors="coerce").dt.normalize(), events["Project"], events["Process"], events["Machine"])]
    return events.loc[mask].copy()


def _week_rows(df, start):
    dates = pd.to_datetime(df["Datum"], errors="coerce").dt.normalize()
    return df[(dates >= start) & (dates < start + pd.Timedelta(days=7))]


def build_management_summary(oee_df, year, cw, trend_weeks=13):
    """One structure for the management page and the weekly e-mail."""
    start = oi.week_start(year, cw)
    end = start + pd.Timedelta(days=6)
    master = _ops_catalog_period(_week_rows(oee_df, start), start, end)
    events = load_all_downtime_events()
    actions = load_oee_actions()
    cards, losses, missing = [], [], []
    scopes = master[["Project", "Process"]].drop_duplicates().sort_values(["Project", "Process"]) if not master.empty else []
    history_start = start - pd.Timedelta(weeks=trend_weeks - 1)
    for project, process in (scopes.itertuples(index=False) if len(scopes) else []):
        scope = _oee_filter_scope(oee_df, project, process)
        if scope is None:
            continue
        recent = scope[(scope["Datum"] >= history_start) & (scope["Datum"] <= end)]
        if recent.empty and not any(start.date() <= d <= end.date() for d in _ops_state().dates):
            continue
        week = _week_rows(scope, start)
        previous = _week_rows(scope, start - pd.Timedelta(days=7))
        value = None
        if not week.empty:
            agg = aggregate_oee_as_weighted_daily(week)
            value = float(agg.iloc[0]["Machine_OEE_CT_%"]) if not agg.empty else None
        prev_value = None
        if not previous.empty:
            agg = aggregate_oee_as_weighted_daily(previous)
            prev_value = float(agg.iloc[0]["Machine_OEE_CT_%"]) if not agg.empty else None
        trend = []
        for offset in range(trend_weeks - 1, -1, -1):
            ws_start = start - pd.Timedelta(weeks=offset)
            rows = _week_rows(scope, ws_start)
            if rows.empty:
                trend.append((f"CW{ws_start.isocalendar()[1]:02d}", None))
                continue
            agg = aggregate_oee_as_weighted_daily(rows)
            trend.append((f"CW{ws_start.isocalendar()[1]:02d}", float(agg.iloc[0]["Machine_OEE_CT_%"]) if not agg.empty else None))
        price = price_per_piece(project)
        totals = aggregate_oee(week.assign(_T="T"), ["_T"]) if not week.empty else pd.DataFrame()
        lost = oi.lost_summary(totals.iloc[0] if not totals.empty else {}, price)
        cov = _ops_coverage(week, start, end, project, process)
        pareto = oi.loss_pareto(_events_for_rows(events, week), week) if not week.empty else pd.DataFrame()
        rate = (lost["target"] / float(totals.iloc[0]["Open_Time"])) if not totals.empty and float(totals.iloc[0]["Open_Time"] or 0) > 0 else 0.0
        week_events = _events_for_rows(events, week)
        for _, loss in (pareto.iterrows() if not pareto.empty else []):
            if loss["Cause"] == oi.UNCAUSED:
                missing.append(f"{project} · {process}: {_sr_num(round(loss['Minutes']))} min gubitaka bez uzroka")
                continue
            by_machine = week_events[week_events["Cause"] == loss["Cause"]].groupby("Machine")["Minutes"].sum()
            machine = str(by_machine.idxmax()) if not by_machine.empty else ""
            losses.append({
                "project": project, "process": process, "cause": loss["Cause"], "machine": machine,
                "minutes": float(loss["Minutes"]), "loss_type": loss["Loss_Type"],
                "value": float(loss["Minutes"]) * rate * price if price and rate else None,
            })
        missing.extend(_ops_missing_lines(cov))
        if cov["unknown"]:
            missing.append(f"{project} · {process} — nepotvrđeno {len(cov['unknown'])} mašina-dana")
        cards.append({
            "project": project, "process": process, "description": process_description(project, process),
            "value": value, "previous": prev_value, "trend": trend, "lost": lost, "coverage": cov,
            "top_loss": _top_loss_text(pareto),
        })
    for loss in losses:
        related = actions[
            (actions["_project"] == str(loss["project"])) & (actions["_process"] == str(loss["process"]))
            & (actions["_cause"] == str(loss["cause"]))
        ] if actions is not None and not actions.empty else pd.DataFrame()
        if related.empty:
            loss["action"], loss["action_status"] = "nema akcije", "alarm"
        else:
            open_ones = related[related["_open"]]
            pick = (open_ones if not open_ones.empty else related).iloc[-1]
            due = pick["_due"].strftime("%d.%m") if pd.notna(pick["_due"]) else ""
            state = "kasni" if pick["_late"] else ("otvoreno" if pick["_open"] else "zatvoreno")
            loss["action"] = f"{state} · {pick['Assigned_To']}" + (f" · rok {due}" if due else "")
            loss["action_status"] = "alarm" if pick["_late"] else ("warn" if pick["_open"] else "ok")
    losses.sort(key=lambda item: item["minutes"], reverse=True)
    all_week = _week_rows(oee_df, start) if oee_df is not None and not oee_df.empty else pd.DataFrame()
    overall = None
    overall_prev = None
    if not all_week.empty:
        agg = aggregate_oee_as_weighted_daily(all_week)
        overall = float(agg.iloc[0]["Machine_OEE_CT_%"]) if not agg.empty else None
        prev_all = _week_rows(oee_df, start - pd.Timedelta(days=7))
        if not prev_all.empty:
            agg = aggregate_oee_as_weighted_daily(prev_all)
            overall_prev = float(agg.iloc[0]["Machine_OEE_CT_%"]) if not agg.empty else None
    action_counts = {"open": 0, "late": 0, "closed_week": 0}
    if actions is not None and not actions.empty:
        closed_at = actions["Closed_At"].map(oi._parse_date) if "Closed_At" in actions.columns else pd.Series(pd.NaT, index=actions.index)
        action_counts = {
            "open": int(actions["_open"].sum()), "late": int(actions["_late"].sum()),
            "closed_week": int(((~actions["_open"]) & closed_at.notna() & (closed_at >= start) & (closed_at <= end)).sum()),
        }
    lost_pieces = sum(card["lost"]["lost_pieces"] for card in cards)
    values = [card["lost"]["value"] for card in cards if card["lost"].get("value") is not None]
    return {
        "year": int(year), "cw": int(cw), "start": start, "end": end, "cards": cards, "losses": losses,
        "missing": missing, "overall": overall, "overall_prev": overall_prev, "actions": action_counts,
        "lost_pieces": lost_pieces, "lost_value": sum(values) if values else None,
        "losses_without_action": sum(1 for loss in losses[:5] if loss.get("action_status") == "alarm"),
    }


@st.cache_data(ttl=25, show_spinner="Pripremam pregled…")
def cached_management_summary(year, cw):
    """The management page is opened by many people; the numbers change only with new entries."""
    oee_df, _missing = load_oee_input()
    return build_management_summary(oee_df, year, cw)


def _summary_sentence(summary):
    if summary.get("overall") is None:
        return f"Za CW{summary['cw']:02d} još nema OEE unosa."
    text = f"Fabrika je u CW{summary['cw']:02d} radila sa OEE {summary['overall']:.1f} %".replace(".", ",")
    if summary.get("overall_prev") is not None:
        diff = summary["overall"] - summary["overall_prev"]
        text += (f", {abs(diff):.1f} pp {'bolje' if diff >= 0 else 'slabije'} nego prethodne nedelje").replace(".", ",")
    text += f". Izgubljeno je oko {_sr_num(round(summary['lost_pieces']))} komada"
    if summary.get("lost_value"):
        text += f" (≈ {_sr_num(round(summary['lost_value']))} €)"
    text += "."
    if summary["losses"]:
        top = summary["losses"][0]
        text += f" Najviše je koštalo: {top['cause']} na {top['project']}" + (f" {top['machine']}" if top["machine"] else "") + \
                f" ({_sr_num(round(top['minutes']))} min)."
    if summary.get("losses_without_action"):
        text += f" {summary['losses_without_action']} od 5 najvećih gubitaka nema akciju."
    return text


def _open_oee_week(project, process, year, cw):
    state = st.session_state
    state["selected_module"] = "OEE"
    state["ops_entry_view"] = "OEE"
    state["oee_page_selector"] = "Weekly"
    state["oee_weekly_selected_week"] = (int(year), int(cw))
    state["oee_weekly_inline_project"] = project
    state["oee_weekly_inline_process"] = process
    state["oee_weekly_inline_machine"] = "Sve"
    state["oee_drill_trail"] = []


def _sparkline(trend, key):
    labels = [label for label, _ in trend]
    values = [value for _, value in trend]
    fig = go.Figure(go.Scatter(x=labels, y=values, mode="lines+markers", connectgaps=False,
                               line=dict(color="#38BDF8", width=2.5), marker=dict(size=5, color="#38BDF8"),
                               hovertemplate="%{x}: %{y:.1f} %<extra></extra>", showlegend=False))
    fig.add_shape(type="line", xref="paper", yref="y", x0=0, x1=1, y0=OEE_REFERENCE, y1=OEE_REFERENCE,
                  line=dict(color="#FBBF24", width=1, dash="dot"))
    fig = style_chart(fig)
    fig.update_layout(height=110, margin=dict(l=8, r=8, t=6, b=6), showlegend=False)
    fig.update_xaxes(visible=False, type="category")
    fig.update_yaxes(visible=False, range=[40, 100])
    st.plotly_chart(fig, use_container_width=True, key=key)


def render_uprava_module():
    require_module_access("Uprava", ["Uprava", "Management", "Reports", "OEE"])
    try:
        oee_df, oee_missing = load_oee_input()
    except Exception as exc:
        st.error(f"OEE podaci nisu dostupni: {exc}")
        return
    if oee_df is None or (oee_df.empty and not _ops_state().dates):
        st.info("Još nema OEE unosa.")
        return
    weeks = list(reversed(_ops_week_choices(oee_df)))
    if st.session_state.get("uprava_week") not in weeks:
        st.session_state["uprava_week"] = weeks[0]
    week = st.selectbox("Nedelja", weeks, key="uprava_week",
                        format_func=lambda x: f"{x[0]}-CW{x[1]:02d} · {oi.week_start(*x):%d.%m}–{oi.week_start(*x) + pd.Timedelta(days=6):%d.%m.%Y}")
    summary = cached_management_summary(week[0], week[1])
    status = _status_for_pct(summary["overall"]) if summary.get("overall") is not None else "neutral"
    st.markdown(ui.headline_html(_summary_sentence(summary), status), unsafe_allow_html=True)

    cards = summary["cards"]
    for start_index in range(0, len(cards), 3):
        columns = st.columns(3)
        for column, card in zip(columns, cards[start_index:start_index + 3]):
            with column:
                value = card["value"]
                delta, direction = oi.delta_text(value, card["previous"]) if value is not None else ("nema unosa", "none")
                cov = card["coverage"]
                lines = []
                lost = card["lost"]
                lost_text = f"Izgubljeno: <b>{_sr_num(round(lost['lost_pieces']))} kom</b>"
                if lost.get("value"):
                    lost_text += f" · ≈ {_sr_num(round(lost['value']))} €"
                lines.append(lost_text)
                if card.get("top_loss"):
                    lines.append(f"Najveći gubitak: <b>{ui.esc(card['top_loss'])}</b>")
                if cov.get("days_expected"):
                    color = "#4ADE80" if cov["days_entered"] >= cov["days_expected"] else "#FBBF24"
                    lines.append(f'<span style="color:{color}">Kompletno {cov["days_entered"]} od {cov["days_expected"]} potvrđenih dana</span>')
                if cov.get("missing"):
                    lines.append(f"Nedostaje {len(cov['missing'])} unosa po mašinama")
                if cov.get("unknown"):
                    lines.append(f"Nepotvrđeno {len(cov['unknown'])} mašina-dana")
                st.markdown(ui.mgmt_card_html(
                    card["project"], card["description"] or card["process"],
                    _sr_pct(value, 1) if value is not None else "—", _status_for_pct(value) if value is not None else "",
                    delta + (" od prošle nedelje" if direction in ("up", "down") else ""), direction, lines,
                ), unsafe_allow_html=True)
                _sparkline(card["trend"], f"uprava_spark_{_norm_key(card['project'])}_{_norm_key(card['process'])}")
                st.button("Otvori nedelju →", key=f"uprava_open_{_norm_key(card['project'])}_{_norm_key(card['process'])}",
                          on_click=_open_oee_week, args=(card["project"], card["process"], week[0], week[1]),
                          use_container_width=True)
    if not cards:
        st.info("Za izabranu nedelju nema OEE unosa ni u jednom procesu.")

    st.markdown(f"### 5 najvećih gubitaka · CW{week[1]:02d}")
    if summary["losses"]:
        top = pd.DataFrame([{
            "Uzrok": loss["cause"], "Gde": f"{loss['project']} · {loss['process']}" + (f" · {loss['machine']}" if loss["machine"] else ""),
            "Vreme": f"{_sr_num(round(loss['minutes']))} min",
            "Vrednost": f"≈ {_sr_num(round(loss['value']))} €" if loss.get("value") else "—",
            "Akcija": loss.get("action", ""),
        } for loss in summary["losses"][:5]])
        st.dataframe(top, use_container_width=True, hide_index=True)
    else:
        st.caption("Za ovu nedelju još nema unetih uzroka gubitaka.")

    counts = summary["actions"]
    st.markdown(ui.stat_tiles_html([
        {"label": "Otvorene akcije", "value": str(counts["open"]), "status": "neutral"},
        {"label": "Kasne", "value": str(counts["late"]), "status": "alarm" if counts["late"] else "ok"},
        {"label": "Zatvoreno ove nedelje", "value": str(counts["closed_week"]), "status": "ok"},
    ]), unsafe_allow_html=True)
    if summary["missing"]:
        st.markdown("### Unosi i datumi za proveru")
        st.markdown("\n".join(f"- {line}" for line in summary["missing"]))
        st.caption("Brojevi iznad su tačni koliko i unosi, zato je pokrivenost uvek prikazana.")


def build_management_email(summary):
    subject = f"OEE CW{summary['cw']:02d}"
    if summary.get("overall") is not None:
        subject += f": {summary['overall']:.1f} %".replace(".", ",")
        if summary.get("overall_prev") is not None:
            diff = summary["overall"] - summary["overall_prev"]
            subject += f" ({'+' if diff >= 0 else '−'}{abs(diff):.1f} pp)".replace(".", ",")
    if summary.get("losses_without_action"):
        subject += f" · {summary['losses_without_action']} gubitka bez akcije"
    lines = [f"Nedelja CW{summary['cw']:02d} ({summary['start']:%d.%m} – {summary['end']:%d.%m.%Y})", "",
             _summary_sentence(summary), "", "PROJEKTI"]
    for card in summary["cards"]:
        value = _sr_pct(card["value"], 1) if card["value"] is not None else "nema unosa"
        delta, _direction = oi.delta_text(card["value"], card["previous"]) if card["value"] is not None else ("", "none")
        lost = card["lost"]
        extra = f"izgubljeno {_sr_num(round(lost['lost_pieces']))} kom" + (f" (≈ {_sr_num(round(lost['value']))} €)" if lost.get("value") else "")
        cov = card["coverage"]
        partial = f" · uneto {cov['days_entered']}/{cov['days_expected']} dana" if cov.get("days_expected") and cov["days_entered"] < cov["days_expected"] else ""
        lines.append(f"- {card['project']} · {card['process']}: {value} {delta} · {extra}{partial}")
    lines += ["", "NAJVEĆI GUBICI"]
    for index, loss in enumerate(summary["losses"][:3], start=1):
        lines.append(f"{index}. {loss['cause']} — {loss['project']} {loss['machine']}, {_sr_num(round(loss['minutes']))} min · {loss.get('action', '')}")
    if not summary["losses"]:
        lines.append("Nema unetih uzroka gubitaka.")
    if summary["missing"]:
        lines += ["", "PAŽNJA — UNOSI I DATUMI ZA PROVERU"] + [f"- {line}" for line in summary["missing"][:8]]
    url = str(_get_secret_value("APP_URL", "STREAMLIT_APP_URL", default="") or "").strip()
    if url:
        lines += ["", f"Pregled u aplikaciji: {url}"]
    lines += ["", "Automatska poruka · Lianbo Project Performance Hub"]
    return subject, "\n".join(lines)


def management_email_recipients():
    raw = oee_setting(SETTING_MGMT_EMAIL, "", "")
    return [r.strip() for r in re.split(r"[,;\s]+", str(raw or "")) if "@" in r]


def run_weekly_management_email(force=False, now=None):
    """Every Monday from 07:00: summary of the previous week, once (EMAIL_LOG)."""
    now = now or _now_local()
    if not force and (now.weekday() != 0 or now.hour < 7):
        return {"status": "not_due"}
    if not force and str(oee_setting(SETTING_MGMT_EMAIL_ON, "", "NO")).strip().upper() not in ("YES", "DA", "TRUE", "1"):
        return {"status": "disabled"}
    recipients = management_email_recipients()
    if not recipients:
        return {"status": "no_recipients"}
    last_week = (now - timedelta(days=7)).date().isocalendar()
    related_id = f"{last_week[0]}-CW{last_week[1]:02d}"
    if not force:
        already = _email_log_has_success("OEE_WEEKLY", related_id)
        if already is None:
            return {"status": "log_unreadable"}
        if already:
            return {"status": "already_sent", "week": related_id}
    oee_df, _missing = load_oee_input()
    if oee_df is None or oee_df.empty:
        return {"status": "no_data"}
    summary = build_management_summary(oee_df, last_week[0], last_week[1])
    subject, body = build_management_email(summary)
    result = send_email_notification("OEE_WEEKLY", recipients, subject, body, related_id)
    return {"status": "sent" if result.get("sent") else "not_sent", "week": related_id, "email": result}


# =========================
# v11: PRIVATE IWON (plan + forecast for any week, refresh actual, comparison)
# =========================
IWON_SCOPE_KEYS = ["Year", "CW", "Project", "Process"]


@st.cache_data(ttl=120, show_spinner=False)
def load_iwon_tab(name):
    columns = {IWON_COMPARE_SHEET_NAME: oi.IWON_COMPARE_COLUMNS, IWON_CAUSE_SHEET_NAME: oi.IWON_CAUSE_COLUMNS,
               IWON_HISTORY_SHEET_NAME: oi.IWON_HISTORY_COLUMNS}[name]
    _, _, df = _tab_frame(OEE_IWON_SHEET_ID, name, columns)
    return df


def _iwon_scope_mask(df, year, project, process, cws=None):
    if df is None or df.empty:
        return pd.Series(dtype=bool)
    mask = (
        (pd.to_numeric(df["Year"], errors="coerce") == int(year))
        & (df["Project"].astype(str).str.strip() == str(project).strip())
        & (df["Process"].astype(str).str.strip() == str(process).strip())
    )
    if cws is not None:
        mask &= pd.to_numeric(df["CW"], errors="coerce").isin([int(c) for c in cws])
    return mask


def _iwon_target_map(year, project, process):
    targets = load_oee_iwon_targets()
    # 'APP-350' in the sheet = 'APP350' in MASTER_DATA (case, spaces and dashes are ignored)
    scoped = targets[
        (targets["Year"] == int(year))
        & (targets["Project"].map(oi._alnum) == oi._alnum(project))
        & (targets["Process"].map(oi._alnum) == oi._alnum(process))
    ]
    return {int(r["CW"]): float(r["Target_OEE"]) for _, r in scoped.iterrows()
            if pd.notna(r.get("CW")) and pd.notna(r.get("Target_OEE")) and float(r["Target_OEE"]) > 0}


def iwon_generate(year, project, process, cws, weeks=10, replace=False, best_quantile=0.2):
    """Generate (or, when asked, replace) the plan for every selected week.

    A week that already has a plan is frozen: it is skipped unless `replace`
    is chosen; then the old plan goes to IWON_PLAN_HISTORY with its version.
    """
    if not can_see_iwon():
        raise PermissionError("IWON je privatan.")
    load_oee_input.clear()
    actual, missing_cols = load_oee_input()
    if missing_cols:
        raise ValueError(f"OEE_INPUT nedostaju kolone: {missing_cols}")
    events = _events_for_rows(load_all_downtime_events(), _oee_filter_scope(actual, project, process))
    causes = load_downtime_causes()
    targets = _iwon_target_map(year, project, process)
    now = _now_local().strftime("%Y-%m-%d %H:%M:%S")

    ws_c, headers_c, existing_c = _tab_frame(OEE_IWON_SHEET_ID, IWON_COMPARE_SHEET_NAME, oi.IWON_COMPARE_COLUMNS, live=True)
    ws_k, headers_k, existing_k = _tab_frame(OEE_IWON_SHEET_ID, IWON_CAUSE_SHEET_NAME, oi.IWON_CAUSE_COLUMNS, live=True)
    ws_h, headers_h, _history = _tab_frame(OEE_IWON_SHEET_ID, IWON_HISTORY_SHEET_NAME, oi.IWON_HISTORY_COLUMNS)
    ws_iwon, _ = open_first_existing_worksheet(get_client(), OEE_IWON_SHEET_ID, OEE_IWON_RESULT_SHEET_NAMES)

    report = {"generated": [], "frozen": [], "no_target": [], "notes": {}, "cause_summary": {}}
    delete_compare, delete_causes, new_compare, new_causes, history = [], [], [], [], []
    for cw in sorted({int(c) for c in cws}):
        target = targets.get(cw)
        if target is None:
            report["no_target"].append(cw)
            continue
        cw_start = date.fromisocalendar(int(year), int(cw), 1)
        machines = _scope_machines(project, process, start=cw_start, end=cw_start + timedelta(days=6))
        if not machines:
            report["notes"][cw] = "Nema aktivnih mašina za taj proces u ovoj nedelji."
            continue
        scope_mask = _iwon_scope_mask(existing_c, year, project, process, [cw])
        old_rows = existing_c[scope_mask] if len(scope_mask) else pd.DataFrame()
        if not old_rows.empty and not replace:
            report["frozen"].append(cw)
            continue
        version = 1
        if not old_rows.empty:
            version = int(pd.to_numeric(old_rows["Plan_Version"], errors="coerce").fillna(1).max()) + 1
            for _, old in old_rows.iterrows():
                record = {k: old.get(k, "") for k in oi.IWON_COMPARE_COLUMNS}
                record["Replaced_At"] = now
                history.append(record)
            delete_compare += old_rows["_row"].astype(int).tolist()
        cause_mask = _iwon_scope_mask(existing_k, year, project, process, [cw])
        if len(cause_mask) and cause_mask.any():
            delete_causes += existing_k[cause_mask]["_row"].astype(int).tolist()

        out = oi.plan_week(actual, machines, year, cw, project, process, target, aggregate_oee, weeks=weeks,
                           version=version, now=now)
        rows = oi.apply_actuals(out["compare_rows"], oi.actual_for_week(actual, year, cw, project, process, aggregate_oee), now)
        new_compare += rows
        _upsert_iwon_result_rows(ws_iwon, year, cw, project, process, out["iwon_rows"])
        global_row = rows[0]
        plan_causes = oi.cause_plan(events, out["baseline"], global_row["Plan_A"], causes, best_quantile=best_quantile,
                                    weeks=out["weeks_used"] or None)
        for item in plan_causes["items"]:
            new_causes.append({**{k: "" for k in oi.IWON_CAUSE_COLUMNS}, **{
                "Year": int(year), "CW": int(cw), "Project": project, "Process": process,
                **{k: (round(v, 3) if isinstance(v, float) else v) for k, v in item.items()},
                "Generated_At": now,
            }})
        report["generated"].append(cw)
        report["notes"][cw] = out["note"]
        report["cause_summary"][cw] = {
            "needed": plan_causes["needed_min_week"], "missing": plan_causes["missing_min_week"],
            "max_oee": oi.realistic_max_oee(plan_causes["realistic_max_a"], global_row["Forecast_P"], global_row["Forecast_Q"]),
            "items": len(plan_causes["items"]),
        }
    if history:
        _append_tab_rows(ws_h, headers_h, oi.IWON_HISTORY_COLUMNS, history)
    if delete_compare:
        _delete_worksheet_rows_batch(ws_c, delete_compare)
    if new_compare:
        _append_tab_rows(ws_c, headers_c, oi.IWON_COMPARE_COLUMNS, new_compare)
    if delete_causes:
        _delete_worksheet_rows_batch(ws_k, delete_causes)
    if new_causes:
        _append_tab_rows(ws_k, headers_k, oi.IWON_CAUSE_COLUMNS, new_causes)
    load_oee_iwon_results.clear()
    load_iwon_tab.clear()
    return report


def iwon_refresh(year, project, process, cws=None):
    """Pull the real OEE (and causes) into the saved plans; plans themselves never change."""
    if not can_see_iwon():
        raise PermissionError("IWON je privatan.")
    load_oee_input.clear()
    load_app_downtime_events.clear()
    actual, _missing = load_oee_input()
    events = _events_for_rows(load_all_downtime_events(), _oee_filter_scope(actual, project, process))
    now = _now_local().strftime("%Y-%m-%d %H:%M:%S")
    ws_c, headers_c, existing_c = _tab_frame(OEE_IWON_SHEET_ID, IWON_COMPARE_SHEET_NAME, oi.IWON_COMPARE_COLUMNS, live=True)
    mask = _iwon_scope_mask(existing_c, year, project, process, cws)
    scope = existing_c[mask] if len(mask) else pd.DataFrame()
    report = {"weeks": 0, "with_data": 0}
    if scope.empty:
        return report
    updated = []
    for cw, rows in scope.groupby(pd.to_numeric(scope["CW"], errors="coerce")):
        actuals = oi.actual_for_week(actual, year, int(cw), project, process, aggregate_oee)
        records = [{k: r.get(k, "") for k in oi.IWON_COMPARE_COLUMNS} for _, r in rows.iterrows()]
        updated += oi.apply_actuals(records, actuals, now)
        report["weeks"] += 1
        report["with_data"] += 1 if actuals else 0
    _upsert_tab_rows(ws_c, headers_c, oi.IWON_COMPARE_COLUMNS, existing_c, ["Year", "CW", "Project", "Process", "Machine"], updated)

    ws_k, headers_k, existing_k = _tab_frame(OEE_IWON_SHEET_ID, IWON_CAUSE_SHEET_NAME, oi.IWON_CAUSE_COLUMNS, live=True)
    mask = _iwon_scope_mask(existing_k, year, project, process, cws)
    cause_rows = existing_k[mask] if len(mask) else pd.DataFrame()
    if not cause_rows.empty:
        records = []
        for _, r in cause_rows.iterrows():
            count, average, total = oi.actual_cause_week(events, year, int(float(r["CW"])), r["Machine"], r["Cause"])
            record = {k: r.get(k, "") for k in oi.IWON_CAUSE_COLUMNS}
            record.update({"Actual_Per_Week": count, "Actual_Avg_Min": round(average, 2), "Actual_Min_Week": round(total, 1),
                           "Refreshed_At": now})
            records.append(record)
        _upsert_tab_rows(ws_k, headers_k, oi.IWON_CAUSE_COLUMNS, existing_k,
                         ["Year", "CW", "Project", "Process", "Machine", "Cause"], records)
    load_iwon_tab.clear()
    return report


def _iwon_scope_selectors(prefix, master):
    years = list(range(datetime.now().year - 2, datetime.now().year + 3))
    c1, c2, c3 = st.columns(3)
    with c1:
        if st.session_state.get(f"{prefix}_year") not in years:
            st.session_state[f"{prefix}_year"] = datetime.now().year
        year = st.selectbox("Godina", years, key=f"{prefix}_year")
    with c2:
        projects = sorted(master["Project"].astype(str).unique().tolist())
        project = st.selectbox("Projekat", projects, key=f"{prefix}_project")
    processes = sorted(master[master["Project"].astype(str) == str(project)]["Process"].astype(str).unique().tolist())
    with c3:
        process = st.selectbox("Proces", processes, key=f"{prefix}_process")
    return int(year), project, process


def _num_or_blank(value, decimals=2):
    number = pd.to_numeric(value, errors="coerce")
    return round(float(number), decimals) if pd.notna(number) else None


def render_iwon_admin():
    """Administration → 🔒 IWON: targets, generating plans and refreshing actual data."""
    if not can_see_iwon():
        st.error("Ova stranica nije dostupna.")
        return
    st.caption("🔒 Privatno: vidiš samo ti i korisnici iz IWON liste u secrets. Grafikoni su u OEE → 🔒 IWON.")
    master, master_missing = load_oee_master()
    if master_missing or master.empty:
        st.error("MASTER_DATA nije dostupan.")
        return
    tab_targets, tab_plan, tab_refresh = st.tabs(["Ciljevi", "Plan i prognoza", "Osveži stvarno"])

    with tab_targets:
        if st.button("🔄 Učitaj ciljeve ponovo iz sheet-a", key="iwon_reload_targets"):
            load_iwon_target_sources.clear()
        try:
            sources = load_iwon_target_sources()
        except Exception as exc:
            st.error(f"IWON sheet nije dostupan: {exc}")
            sources = []
        with st.expander("Odakle aplikacija čita ciljeve", expanded=not any(src["info"]["used"] for src in sources)):
            if not sources:
                st.warning("U IWON sheet-u nije pronađen tab sa ciljevima (ni tab iz linka, ni „Admin podešavanja“).")
            for src in sources:
                info = src["info"]
                st.markdown(f"**Tab „{src['title']}“** (gid {src['gid']}) · raspored: {info['format']} · "
                            f"zaglavlje u redu {info['header_row']} · pročitano {info['rows']} redova · "
                            f"**{info['used']} ciljeva**")
                if info["header"]:
                    st.caption("Kolone: " + ", ".join(info["header"][:20]))
                if not src["frame"].empty:
                    summary = src["frame"].groupby(["Year", "Project", "Process"])["CW"].agg(["min", "max", "count"]).reset_index()
                    st.dataframe(pd.DataFrame({
                        "Godina": summary["Year"], "Projekat": summary["Project"], "Proces": summary["Process"],
                        "Nedelje": [f"CW{a:02d}–CW{b:02d}" for a, b in zip(summary["min"], summary["max"])],
                        "Ciljeva": summary["count"],
                    }), use_container_width=True, hide_index=True)
                if info["skipped"]:
                    st.caption("Preskočeno: " + "; ".join(info["skipped"][:6]) + (" …" if len(info["skipped"]) > 6 else ""))
        year, project, process = _iwon_scope_selectors("iwon_t", master)
        existing = _iwon_target_map(year, project, process)
        weeks_count = oi.iso_weeks_in_year(year)
        grid = pd.DataFrame({"CW": list(range(1, weeks_count + 1)),
                             "Target_OEE": [existing.get(cw) for cw in range(1, weeks_count + 1)]})
        editable = iwon_targets_editable() if sources else True
        if not editable:
            st.info("Ciljevi se unose direktno u sheet (tab iz linka). Ovde se samo prikazuju; posle izmene u sheet-u "
                    "klikni „Učitaj ciljeve ponovo“.")
        edited = st.data_editor(
            grid, use_container_width=True, hide_index=True, disabled=["CW"] if editable else True,
            key=f"iwon_grid_{year}_{project}_{process}",
            column_config={"Target_OEE": st.column_config.NumberColumn("Ciljni OEE %", min_value=1.0, max_value=99.0,
                                                                        step=0.5, format="%.2f%%")},
        )
        if editable and st.button("Sačuvaj ciljeve", type="primary", key="iwon_save_targets"):
            who = _current_user_display_name()
            count = save_oee_iwon_target_grid(year, project, process, edited, who)
            st.success(f"Sačuvano: {count} nedeljnih ciljeva.")

    with tab_plan:
        year, project, process = _iwon_scope_selectors("iwon_p", master)
        targets = _iwon_target_map(year, project, process)
        if not targets:
            st.info("Za ovaj projekat i proces još nema ciljeva. Upiši ih u tabu „Ciljevi“.")
        else:
            defined = sorted(targets)
            c1, c2, c3 = st.columns(3)
            with c1:
                first = st.selectbox("Od CW", defined, key="iwon_p_from", format_func=lambda x: f"CW{x:02d}")
            with c2:
                last_options = [cw for cw in defined if cw >= first]
                last = st.selectbox("Do CW", last_options, key="iwon_p_to", format_func=lambda x: f"CW{x:02d}")
            with c3:
                weeks = st.selectbox("Osnova (nedelja sa podacima)", [4, 10, 13], index=1, key="iwon_p_weeks")
            replace = st.checkbox("Zameni već postojeće planove (stari idu u IWON_PLAN_HISTORY)", key="iwon_p_replace")
            st.caption("Plan se pravi i za nedelje bez podataka (i buduće): osnova su poslednje nedelje sa podacima "
                       "pre izabrane nedelje. Već napravljen plan je zamrznut i ne menja se osvežavanjem.")
            if st.button("Generiši plan", type="primary", key="iwon_generate_btn"):
                try:
                    with st.spinner("Pravim plan…"):
                        report = iwon_generate(year, project, process, [cw for cw in defined if first <= cw <= last],
                                               weeks=weeks, replace=replace)
                    if report["generated"]:
                        st.success("Plan napravljen za: " + ", ".join(f"CW{cw:02d}" for cw in report["generated"]))
                        st.dataframe(pd.DataFrame([
                            {"CW": f"CW{cw:02d}", "Osnova": report["notes"][cw],
                             "Potrebno manje zastoja (min/ned)": round(report["cause_summary"][cw]["needed"], 1),
                             "Najviši realan OEE": (round(report["cause_summary"][cw]["max_oee"], 1)
                                                    if report["cause_summary"][cw]["max_oee"] is not None else None),
                             "Uzroka u planu": report["cause_summary"][cw]["items"]}
                            for cw in report["generated"]
                        ]), use_container_width=True, hide_index=True)
                    if report["frozen"]:
                        st.info("Već postoji plan (zamrznut, nije menjan): " + ", ".join(f"CW{cw:02d}" for cw in report["frozen"])
                                + ". Štikliraj „Zameni…“ ako hoćeš novu verziju.")
                except Exception as exc:
                    st.error(f"Plan nije napravljen: {exc}")

    with tab_refresh:
        year, project, process = _iwon_scope_selectors("iwon_c", master)
        st.caption("Povuče stvarni OEE (i zastoje) za nedelje koje već imaju plan i upiše poređenje u tab "
                   f"{IWON_COMPARE_SHEET_NAME}. Sam plan se ne menja.")
        compare = load_iwon_tab(IWON_COMPARE_SHEET_NAME)
        mask = _iwon_scope_mask(compare, year, project, process)
        scope = compare[mask] if len(mask) else pd.DataFrame()
        if st.button("🔄 Osveži stvarno — sve nedelje", key="iwon_refresh_all", type="primary", use_container_width=True):
            try:
                report = iwon_refresh(year, project, process)
                st.success(f"Osveženo {report['weeks']} nedelja; stvarni podaci postoje za {report['with_data']}.")
            except Exception as exc:
                st.error(f"Osvežavanje nije uspelo: {exc}")
        if not scope.empty:
            cw_list = sorted(pd.to_numeric(scope["CW"], errors="coerce").dropna().astype(int).unique().tolist())
            one = st.selectbox("Samo jedna nedelja", cw_list, index=len(cw_list) - 1, key="iwon_c_week",
                               format_func=lambda x: f"CW{x:02d}")
            if st.button("🔄 Osveži izabranu nedelju", key="iwon_refresh_one", use_container_width=True):
                try:
                    iwon_refresh(year, project, process, [one])
                    st.success(f"CW{one:02d} osvežena.")
                except Exception as exc:
                    st.error(f"Osvežavanje nije uspelo: {exc}")
        else:
            st.info("Za ovaj projekat i proces još nema plana. Napravi ga u tabu „Plan i prognoza“.")


def _iwon_saved_scopes(year):
    """(project, process) -> weeks that have a saved plan (OEE_IWON or IWON_COMPARE)."""
    found = {}
    try:
        results = load_oee_iwon_results()
        for _, row in results[results["Year"] == int(year)].iterrows():
            found.setdefault((str(row["Project"]).strip(), str(row["Process"]).strip()), set()).add(int(row["CW"]))
    except Exception:
        pass
    try:
        compare = load_iwon_tab(IWON_COMPARE_SHEET_NAME)
        years = pd.to_numeric(compare["Year"], errors="coerce")
        for _, row in compare[years == int(year)].iterrows():
            cw = pd.to_numeric(row["CW"], errors="coerce")
            if pd.notna(cw):
                found.setdefault((str(row["Project"]).strip(), str(row["Process"]).strip()), set()).add(int(cw))
    except Exception:
        pass
    return found


def render_iwon_view():
    """OEE → 🔒 IWON: charts for the saved plans (only IWON users)."""
    if not can_see_iwon():
        st.error("Ova stranica nije dostupna.")
        st.stop()
    st.caption("🔒 Privatno. Ciljevi, generisanje plana i osvežavanje su u Administration → 🔒 IWON.")
    if st.button("🔄 Učitaj ponovo iz IWON sheet-a", key="iwon_view_reload"):
        load_iwon_target_sources.clear()
        load_oee_iwon_results.clear()
        load_iwon_tab.clear()
    master, master_missing = load_oee_master()
    if master_missing or master.empty:
        st.error("MASTER_DATA nije dostupan.")
        return
    year, project, process = _iwon_scope_selectors("iwon_v", master)
    saved = _iwon_saved_scopes(year)
    key = next((k for k in saved if oi._alnum(k[0]) == oi._alnum(project) and oi._alnum(k[1]) == oi._alnum(process)), None)
    planned_weeks = set(saved.get(key, set())) if key else set()
    try:
        targets = _iwon_target_map(year, project, process)
    except Exception as exc:
        st.error(f"Ciljevi iz IWON sheet-a nisu pročitani: {exc}")
        targets = {}
    weeks = sorted(planned_weeks | set(targets))
    if not weeks:
        st.info(f"Za {project} · {process} u {year}. nema ni cilja ni sačuvanog IWON plana.")
        all_targets = load_oee_iwon_targets()
        all_targets = all_targets[all_targets["Year"] == int(year)]
        if not all_targets.empty:
            summary = all_targets.groupby(["Project", "Process"])["CW"].agg(["min", "max", "count"]).reset_index()
            st.markdown("**Ciljevi u sheet-u postoje za:**\n" + "\n".join(
                f"- {r['Project']} · {r['Process']}: CW{r['min']:02d}–CW{r['max']:02d} ({r['count']} nedelja)"
                for _, r in summary.iterrows()))
            st.caption("Ako se naziv projekta ili procesa u sheet-u razlikuje od MASTER_DATA, ispravi ga u sheet-u.")
        elif saved:
            st.markdown("**Sačuvani planovi postoje za:**\n" + "\n".join(
                f"- {p} · {q}: CW{min(w):02d}–CW{max(w):02d} ({len(w)} nedelja)" for (p, q), w in sorted(saved.items())))
        else:
            st.caption("U ovoj godini aplikacija ne vidi nijedan cilj. Proveri Administration → 🔒 IWON → Ciljevi → "
                       "„Odakle aplikacija čita ciljeve“.")
        return
    missing_plans = sorted(set(targets) - planned_weeks)
    if missing_plans:
        st.info(f"{len(missing_plans)} nedelja ima cilj, ali plan (A/P/Q po mašini) još nije napravljen: "
                + ", ".join(f"CW{w:02d}" for w in missing_plans[:12]) + (" …" if len(missing_plans) > 12 else ""))
        if st.button(f"Napravi plan za tih {len(missing_plans)} nedelja", key="iwon_view_generate", type="primary"):
            try:
                with st.spinner("Pravim plan…"):
                    iwon_generate(year, project, process, missing_plans)
                load_oee_iwon_results.clear()
                st.rerun()
            except Exception as exc:
                st.error(f"Plan nije napravljen: {exc}")

    machines = ["Sve"] + _scope_machines(project, process)
    c1, c2 = st.columns([1, 2])
    with c1:
        if st.session_state.get("iwon_v_week") not in weeks:
            current = _now_local().isocalendar()[1]
            st.session_state["iwon_v_week"] = min(weeks, key=lambda w: (abs(w - current), -w))
        week = st.selectbox("Nedelja", weeks, key="iwon_v_week", format_func=lambda x: f"CW{x:02d}")
    with c2:
        machine = st.selectbox("Mašina", machines, key="iwon_v_machine")
    scope_machine = "GLOBAL" if machine == "Sve" else machine

    # Trend over all planned weeks: target vs forecast vs actual (actual always live from OEE_INPUT).
    actual_df, _missing = load_oee_input()
    results = load_oee_iwon_results()
    results = results[(results["Year"] == int(year))
                      & (results["Project"].map(oi._alnum) == oi._alnum(project))
                      & (results["Process"].map(oi._alnum) == oi._alnum(process))]
    compare = load_iwon_tab(IWON_COMPARE_SHEET_NAME)
    cmask = _iwon_scope_mask(compare, year, project, process)
    compare = compare[cmask] if len(cmask) else pd.DataFrame()
    rows = []
    for cw in weeks:
        target = forecast = None
        plan = results[(results["CW"] == cw) & (results["Machine"].str.casefold() == scope_machine.casefold())]
        if not plan.empty:
            target = float(plan.iloc[0]["OEE"]) if pd.notna(plan.iloc[0]["OEE"]) else None
        if target is None and scope_machine == "GLOBAL":
            target = targets.get(cw)
        if not compare.empty:
            match = compare[(pd.to_numeric(compare["CW"], errors="coerce") == cw)
                            & (compare["Machine"].astype(str).str.casefold() == scope_machine.casefold())]
            if not match.empty:
                forecast = _num_or_blank(match.iloc[0]["Forecast_OEE"])
                if target is None:
                    target = _num_or_blank(match.iloc[0]["Plan_OEE"])
        actual = oi.actual_for_week(actual_df, year, cw, project, process, aggregate_oee).get(scope_machine)
        rows.append({"CW": f"CW{cw:02d}", "Cilj": target, "Prognoza": forecast,
                     "Stvarno": round(actual[3], 2) if actual else None, "Uneto dana": actual[4] if actual else 0})
    trend = pd.DataFrame(rows)
    fig = go.Figure()
    for name, color, dash in (("Cilj", "#FBBF24", "dash"), ("Prognoza", "#A78BFA", "dot"), ("Stvarno", "#22D3EE", "solid")):
        fig.add_trace(go.Scatter(x=trend["CW"].tolist(), y=trend[name].tolist(), mode="lines+markers", name=name,
                                 connectgaps=False, line=dict(color=color, width=3, dash=dash), marker=dict(size=9)))
    fig = style_chart(fig)
    fig.update_layout(title=dict(text=f"IWON · {project} · {process} · {machine} · {year}"), height=380, showlegend=True)
    fig.update_xaxes(type="category")
    fig.update_yaxes(ticksuffix=" %")
    st.plotly_chart(fig, use_container_width=True, key="iwon_view_trend")
    shown = trend.copy()
    shown["Odstupanje (pp)"] = [round(a - t, 2) if a is not None and t is not None else None
                                for a, t in zip(shown["Stvarno"], shown["Cilj"])]
    st.dataframe(shown, use_container_width=True, hide_index=True)

    st.markdown(f"### CW{week:02d} · plan")
    if week in planned_weeks:
        try:
            show_iwon_week_view(year, int(week), project, process, machine)
        except Exception as exc:
            st.warning(str(exc))
    else:
        st.info(f"CW{week:02d} ima cilj {_sr_pct(targets.get(week, 0), 1)}, ali plan po mašini još nije napravljen "
                "(dugme iznad ili Administration → 🔒 IWON → Plan i prognoza).")

    actual_week = oi.actual_for_week(actual_df, year, week, project, process, aggregate_oee)
    week_plan = results[results["CW"] == week]
    if actual_week and not week_plan.empty:
        st.markdown(f"### CW{week:02d} · plan i stvarno po mašini")
        table = []
        for _, plan_row in week_plan.iterrows():
            got = actual_week.get(str(plan_row["Machine"]).strip())
            table.append({
                "Mašina": plan_row["Machine"],
                "Plan A/P/Q": f"{plan_row['Availability']:.1f} / {plan_row['Performance']:.1f} / {plan_row['Quality']:.1f}",
                "Stvarno A/P/Q": f"{got[0]:.1f} / {got[1]:.1f} / {got[2]:.1f}" if got else "—",
                "Cilj %": round(float(plan_row["OEE"]), 2), "Stvarno %": round(got[3], 2) if got else None,
                "Odstupanje (pp)": round(got[3] - float(plan_row["OEE"]), 2) if got else None,
            })
        st.dataframe(pd.DataFrame(table), use_container_width=True, hide_index=True)

    acc = oi.forecast_accuracy(compare) if not compare.empty else {"weeks": 0}
    if acc.get("weeks"):
        st.markdown(ui.stat_tiles_html([
            {"label": "Osveženih nedelja", "value": str(acc["weeks"]), "status": "neutral"},
            {"label": "Prosečna greška prognoze", "value": f"{acc['forecast_mae']:.1f} pp".replace(".", ","), "status": "neutral"},
            {"label": "Prosečno odstupanje od cilja", "value": f"{acc['plan_bias']:+.1f} pp".replace(".", ","),
             "status": "ok" if acc["plan_bias"] >= 0 else "warn",
             "foot": f"cilj dostignut u {acc['plan_hit_weeks']} od {acc['weeks']} nedelja", "foot_status": "flat"},
            {"label": "Najveća greška u", "value": acc["worst_component"], "status": "neutral"},
        ]), unsafe_allow_html=True)

    cause_df = load_iwon_tab(IWON_CAUSE_SHEET_NAME)
    kmask = _iwon_scope_mask(cause_df, year, project, process, [week])
    causes = cause_df[kmask] if len(kmask) else pd.DataFrame()
    if machine != "Sve" and not causes.empty:
        causes = causes[causes["Machine"].astype(str).str.casefold() == machine.casefold()]
    if not causes.empty:
        def fmt(value, decimals=1):
            number = _num_or_blank(value, decimals)
            return "" if number is None else f"{number}".replace(".", ",")

        st.markdown(f"### CW{week:02d} · šta mora da se promeni po uzroku")
        st.dataframe(pd.DataFrame({
            "Razlog": causes["Cause"], "Mašina": causes["Machine"], "Način": causes["Lever"],
            "Sada": [f"{fmt(f)}×/ned · Ø {fmt(a)} min" for f, a in zip(causes["Now_Per_Week"], causes["Now_Avg_Min"])],
            "Najbolje postignuto": [f"{fmt(f)}×/ned · Ø {fmt(a)} min" for f, a in zip(causes["Best_Per_Week"], causes["Best_Avg_Min"])],
            "Potrebno": [f"{fmt(f)}×/ned · Ø {fmt(a)} min" for f, a in zip(causes["Target_Per_Week"], causes["Target_Avg_Min"])],
            "Ocena": causes["Rating"],
            "Stvarno": [f"{fmt(f, 0)}× · Ø {fmt(a)} min" if str(r).strip() else "—"
                        for f, a, r in zip(causes["Actual_Per_Week"], causes["Actual_Avg_Min"], causes["Refreshed_At"])],
        }), use_container_width=True, hide_index=True)
        st.caption("Najbolje postignuto = najbržih 20 % slučajeva i najređa nedelja iz osnove. "
                   "Realno = već se često dešavalo; izazovno = retko; nerealno = brže/ređe nego ikad.")


# =========================
# v11: DOWNTIME REPORT DURING THE SHIFT (phone) + OEE SETTINGS (Administration)
# =========================
def render_oee_settings_admin(can_edit):
    st.markdown("### OEE podešavanja")
    st.caption("Cena komada (za prikaz gubitka u €), opisi procesa za ljude van linije, e-mail uprave i lista uzroka zastoja.")
    try:
        # A process can receive pricing/description settings before the first asset arrives.
        master = pd.DataFrame(list(_ops_scopes(_ops_state(), _ops_process_snapshot())),
                              columns=["Project", "Process"])
    except Exception as exc:
        st.error(f"Podaci o projektima nisu dostupni. {exc}")
        return
    settings = load_oee_settings()
    projects = sorted(master["Project"].astype(str).unique().tolist()) if not master.empty else []
    prices = pd.DataFrame({"Projekat": projects,
                           "Cena komada (€)": [pd.to_numeric(str(settings.get((SETTING_PRICE, p.casefold()), "")).replace(",", "."),
                                                             errors="coerce") for p in projects]})
    st.markdown("#### Cena komada po projektu")
    edited_prices = st.data_editor(prices, hide_index=True, use_container_width=True, disabled=["Projekat"],
                                   key="oee_settings_prices")
    scopes = master[["Project", "Process"]].drop_duplicates().sort_values(["Project", "Process"]) if not master.empty else pd.DataFrame()
    descriptions = pd.DataFrame({
        "Projekat": scopes["Project"].astype(str).tolist() if not scopes.empty else [],
        "Proces": scopes["Process"].astype(str).tolist() if not scopes.empty else [],
        "Opis (proizvod, kupac, šta linija radi)": [settings.get((SETTING_DESCRIPTION, f"{p}|{q}".casefold()), "")
                                                    for p, q in scopes.itertuples(index=False)] if not scopes.empty else [],
    })
    st.markdown("#### Opis procesa")
    edited_desc = st.data_editor(descriptions, hide_index=True, use_container_width=True, disabled=["Projekat", "Proces"],
                                 key="oee_settings_descriptions")
    st.markdown("#### Nedeljni e-mail upravi (ponedeljkom od 07:00)")
    emails = st.text_input("Primaoci (odvojeni zarezom)", value=settings.get((SETTING_MGMT_EMAIL, ""), ""), key="oee_settings_emails")
    active = st.checkbox("Šalji automatski", value=str(settings.get((SETTING_MGMT_EMAIL_ON, ""), "NO")).upper() == "YES",
                         key="oee_settings_email_on")
    if st.button("Sačuvaj podešavanja", type="primary", disabled=not can_edit, key="oee_settings_save"):
        records = []
        for _, row in edited_prices.iterrows():
            value = row["Cena komada (€)"]
            records.append((SETTING_PRICE, row["Projekat"], "" if pd.isna(value) else str(value)))
        for _, row in edited_desc.iterrows():
            records.append((SETTING_DESCRIPTION, f"{row['Projekat']}|{row['Proces']}",
                            str(row["Opis (proizvod, kupac, šta linija radi)"] or "")))
        records.append((SETTING_MGMT_EMAIL, "", emails))
        records.append((SETTING_MGMT_EMAIL_ON, "", "YES" if active else "NO"))
        try:
            save_oee_settings(records)
            st.success("Podešavanja su sačuvana.")
        except Exception as exc:
            st.error(f"Podešavanja nisu sačuvana: {exc}")
    if st.button("Pošalji probni e-mail upravi (prošla nedelja)", disabled=not can_edit, key="oee_settings_test_email"):
        result = run_weekly_management_email(force=True)
        if result.get("status") == "sent":
            st.success(f"Poslato za {result.get('week')}.")
        else:
            st.warning(f"E-mail nije poslat: {result}")

    render_machine_map_admin(can_edit)

    st.markdown("#### Uzroci zastoja")
    st.caption("„ređe“ = gubitak se smanjuje tako da se ređe dešava (kvarovi); „kraće“ = da kraće traje (zamene, podešavanja). "
               "Obrisan uzrok se samo isključuje, stari podaci ostaju.")
    causes = load_downtime_causes()[["Loss_Type", "Cause", "Lever", "Active"]]
    edited_causes = st.data_editor(
        causes, num_rows="dynamic", hide_index=True, use_container_width=True, key="oee_settings_causes",
        column_config={
            "Loss_Type": st.column_config.SelectboxColumn("Vrsta", options=oi.LOSS_TYPES, required=True),
            "Cause": st.column_config.TextColumn("Uzrok", required=True),
            "Lever": st.column_config.SelectboxColumn("Kako se smanjuje", options=[oi.LEVER_FREQUENCY, oi.LEVER_DURATION]),
            "Active": st.column_config.SelectboxColumn("Aktivan", options=["YES", "NO"]),
        },
    )
    if st.button("Sačuvaj uzroke", disabled=not can_edit, key="oee_settings_causes_save"):
        try:
            save_downtime_causes(edited_causes)
            st.success("Lista uzroka je sačuvana.")
        except Exception as exc:
            st.error(f"Uzroci nisu sačuvani: {exc}")


# =========================
# v11.3: MAINTENANCE FORM vs DOWNTIME IN OEE (comparison only; OEE is still calculated from the OEE input)
# =========================
MAINT_FORM_TAB_NAMES = ["Form_Responses", "Form Responses"]
MAINT_FORM_TAB_GID = 2121542464
MAINT_MAP_SHEET_NAME = "MAINT_MACHINE_MAP"


@st.cache_data(ttl=600, show_spinner=False)
def load_maintenance_values():
    """All rows of the maintenance downtime form (read-only; the app is a viewer)."""
    spreadsheet = get_spreadsheet(PROCESS_DOWNTIME_SHEET_ID)
    ws = None
    for name in MAINT_FORM_TAB_NAMES:
        try:
            ws = spreadsheet.worksheet(name)
            break
        except gspread.exceptions.WorksheetNotFound:
            continue
    if ws is None and hasattr(spreadsheet, "get_worksheet_by_id"):
        ws = spreadsheet.get_worksheet_by_id(MAINT_FORM_TAB_GID)
    if ws is None:
        raise gspread.exceptions.WorksheetNotFound("Form_Responses")
    return ws.get_all_values()


@st.cache_data(ttl=3600, show_spinner=False)
def load_machine_map():
    try:
        _, _, df = _tab_frame(OEE_SHEET_ID, MAINT_MAP_SHEET_NAME, oi.MAINT_MAP_COLUMNS)
        return df.drop(columns=["_row"], errors="ignore")
    except Exception:
        return pd.DataFrame(columns=oi.MAINT_MAP_COLUMNS)


def save_machine_map(records):
    ws, headers, df = _tab_frame(OEE_SHEET_ID, MAINT_MAP_SHEET_NAME, oi.MAINT_MAP_COLUMNS, live=True)
    who = _current_user_display_name()
    now = _now_local().strftime("%Y-%m-%d %H:%M:%S")
    rows = [{**r, "Updated_By": who, "Updated_At": now} for r in records]
    _upsert_tab_rows(ws, headers, oi.MAINT_MAP_COLUMNS, df, ["Form_Project", "Form_Machine"], rows)
    load_machine_map.clear()


def maintenance_events():
    """(events, mapping, error) - maintenance records mapped to OEE machines."""
    try:
        values = load_maintenance_values()
    except Exception as exc:
        return pd.DataFrame(columns=oi.MAINT_EVENT_COLUMNS), {}, f"{type(exc).__name__}: {exc}"
    master, _missing = load_oee_master()
    mapping = oi.auto_machine_map(oi.maintenance_machine_pairs(values), master, load_machine_map())
    return oi.maintenance_rows_to_events(values, mapping), mapping, None


def _period_bounds(view, value):
    if view == "Dan":
        start = pd.Timestamp(value).normalize()
        return start, start
    if view == "Nedelja":
        start = oi.week_start(*value)
        return start, start + pd.Timedelta(days=6)
    if view == "Mesec":
        start = pd.Timestamp(value[0], value[1], 1)
        return start, start + pd.offsets.MonthEnd(0)
    return pd.Timestamp(int(value), 1, 1), pd.Timestamp(int(value), 12, 31)


def render_downtime_compare_page():
    st.caption("OEE se i dalje računa samo iz OEE unosa. Ova strana poredi zastoje upisane u OEE sa zastojima "
               "koje je održavanje upisalo u svoju formu, za istu mašinu i isti dan (noćna smena posle ponoći "
               "pripada prethodnom danu, isto kao u OEE unosu).")
    events, mapping, error = maintenance_events()
    if error:
        st.error("Forma održavanja nije dostupna. Proveri da je aplikacija (service account) dodata kao Viewer "
                 f"i da tab „Form_Responses“ postoji. Detalj: {error}")
        return
    try:
        oee_df, _missing = load_oee_input()
    except Exception as exc:
        st.error(f"OEE unos nije dostupan: {exc}")
        return
    master, _missing = load_oee_master()

    dates = set()
    if oee_df is not None and not oee_df.empty:
        dates |= set(pd.to_datetime(oee_df["Datum"], errors="coerce").dt.normalize().dropna())
    if not events.empty:
        dates |= set(pd.to_datetime(events["Datum"], errors="coerce").dropna())
    if not dates:
        st.info("Još nema ni OEE unosa ni zapisa održavanja.")
        return
    dates = sorted(dates)

    c_view, c_period, c_planned = st.columns([2, 2, 2])
    with c_view:
        view = st.radio("Prikaz", ["Dan", "Nedelja", "Mesec", "Godina"], index=1, horizontal=True, key="mt_view")
    with c_period:
        if view == "Dan":
            options = [d.date() for d in dates]
            fmt = lambda d: pd.Timestamp(d).strftime("%d.%m.%Y")
        elif view == "Nedelja":
            options = sorted({(int(d.isocalendar()[0]), int(d.isocalendar()[1])) for d in dates})
            fmt = lambda x: f"{x[0]}-CW{x[1]:02d}"
        elif view == "Mesec":
            options = sorted({(d.year, d.month) for d in dates})
            fmt = lambda x: f"{_SR_MONTHS[x[1] - 1]} {x[0]}"
        else:
            options = sorted({d.year for d in dates})
            fmt = str
        key = f"mt_period_{view}"
        if st.session_state.get(key) not in options:
            st.session_state[key] = options[-1]
        period = st.selectbox("Period", options, key=key, format_func=fmt)
    with c_planned:
        st.write("")
        include_planned = st.checkbox("Uračunaj i planirane zastoje održavanja", key="mt_planned")
    start, end = _period_bounds(view, period)

    scopes = master[["Project", "Process", "Machine"]].drop_duplicates().astype(str) if not master.empty else pd.DataFrame()
    c_project, c_process, c_machine = st.columns(3)
    with c_project:
        project = st.selectbox("Projekat", ["Svi"] + sorted(scopes["Project"].unique().tolist()), key="mt_project")
    process_pool = scopes if project == "Svi" else scopes[scopes["Project"] == project]
    with c_process:
        process = st.selectbox("Proces", ["Svi"] + sorted(process_pool["Process"].unique().tolist()), key="mt_process")
    machine_pool = process_pool if process == "Svi" else process_pool[process_pool["Process"] == process]
    with c_machine:
        machine = st.selectbox("Mašina", ["Sve"] + sorted(machine_pool["Machine"].unique().tolist()), key="mt_machine")

    def scope_filter(df):
        if df is None or df.empty:
            return df
        out = df[(pd.to_datetime(df["Datum"], errors="coerce").dt.normalize() >= start)
                 & (pd.to_datetime(df["Datum"], errors="coerce").dt.normalize() <= end)]
        if project != "Svi":
            out = out[out["Project"].astype(str) == project]
        if process != "Svi":
            out = out[out["Process"].astype(str) == process]
        if machine != "Sve":
            out = out[out["Machine"].astype(str) == machine]
        return out

    oee_period = scope_filter(oee_df) if oee_df is not None and not oee_df.empty else pd.DataFrame()
    period_events = events[(events["Datum"] >= start) & (events["Datum"] <= end)] if not events.empty else events
    unmapped = period_events[period_events["Machine"] == ""] if not period_events.empty else period_events
    mapped = scope_filter(period_events[period_events["Machine"] != ""]) if not period_events.empty else period_events
    if unmapped is not None and not unmapped.empty:
        ignored = {k for k, v in mapping.items() if v is None}
        open_ones = unmapped[[(oi._alnum(p), oi._alnum(m)) not in ignored for p, m in zip(unmapped["Form_Project"], unmapped["Form_Machine"])]]
        if not open_ones.empty:
            names = sorted({f"{p} · {m}" for p, m in zip(open_ones["Form_Project"], open_ones["Form_Machine"])})
            st.warning(f"{len(open_ones)} zapisa održavanja ({_sr_num(round(open_ones['Minutes'].sum()))} min) nije povezano sa OEE mašinom: "
                       + ", ".join(names[:8]) + (" …" if len(names) > 8 else "")
                       + ". Poveži ih u Administration → OEE podešavanja → Mašine iz forme održavanja.")

    comparison = oi.compare_downtime(oee_period, mapped, include_planned=include_planned)
    if comparison.empty:
        st.info("Za izabrani period i filtere nema ni OEE zastoja ni zapisa održavanja.")
        return
    days = comparison[(comparison["OEE_Shifts"] > 0) | (comparison["Maint_Count"] > 0)]
    ok_days = int((days["Status"] == "slaže se").sum())
    oee_total, maint_total = float(comparison["OEE_Down"].sum()), float(comparison["Maint_Min"].sum())
    diff_total = oee_total - maint_total
    st.markdown(ui.stat_tiles_html([
        {"label": "Zastoj upisan u OEE", "value": f"{_sr_num(round(oee_total))} min", "status": "neutral",
         "sub": f"organizacioni gubici još {_sr_num(round(comparison['OEE_Org'].sum()))} min"},
        {"label": "Zastoj po formi održavanja", "value": f"{_sr_num(round(maint_total))} min", "status": "neutral",
         "sub": f"{int(comparison['Maint_Count'].sum())} intervencija"
                + ("" if include_planned else f" · planirani {_sr_num(round(comparison['Maint_Planned_Min'].sum()))} min nisu uračunati")},
        {"label": "Razlika (OEE − održavanje)", "value": f"{'+' if diff_total > 0 else ''}{_sr_num(round(diff_total))} min",
         "status": "ok" if abs(diff_total) <= max(5, 0.1 * max(oee_total, maint_total)) else "warn"},
        {"label": "Mašina-dana koja se slažu", "value": f"{ok_days} od {len(days)}",
         "status": "ok" if ok_days == len(days) else ("warn" if ok_days >= len(days) / 2 else "alarm"),
         "sub": "tolerancija 5 min ili 10 %"},
    ]), unsafe_allow_html=True)

    work = comparison.copy()
    if view == "Godina":
        work["_x"] = work["Datum"].dt.month.map(lambda m: _SR_MONTHS[m - 1])
        order = [_SR_MONTHS[m - 1] for m in sorted(work["Datum"].dt.month.unique())]
        x_title = "Mesec"
    elif view == "Dan":
        work["_x"] = work["Machine"].astype(str)
        order = sorted(work["_x"].unique())
        x_title = "Mašina"
    else:
        work["_x"] = work["Datum"].map(lambda d: f"{_SR_WEEKDAYS[d.weekday()]} {d:%d.%m}")
        order = [f"{_SR_WEEKDAYS[d.weekday()]} {d:%d.%m}" for d in sorted(work["Datum"].unique())]
        x_title = "Dan"
    by_x = oi.summarize_comparison(work, ["_x"]).set_index("_x").reindex(order).fillna(0).reset_index()
    fig = go.Figure()
    fig.add_trace(go.Bar(x=by_x["_x"].tolist(), y=by_x["OEE_Down"].tolist(), name="OEE unos", marker=dict(color="#22D3EE"),
                         text=[_sr_num(round(v)) for v in by_x["OEE_Down"]], textposition="outside"))
    fig.add_trace(go.Bar(x=by_x["_x"].tolist(), y=by_x["Maint_Min"].tolist(), name="Forma održavanja", marker=dict(color="#F59E0B"),
                         text=[_sr_num(round(v)) for v in by_x["Maint_Min"]], textposition="outside"))
    fig = style_chart(fig)
    fig.update_layout(title=dict(text=f"Zastoj (min): OEE unos naspram forme održavanja · {fmt(period)}"), barmode="group",
                      height=380, showlegend=True)
    fig.update_xaxes(type="category", title=x_title)
    fig.update_yaxes(title="min")
    st.plotly_chart(fig, use_container_width=True, key="mt_compare_chart")

    st.markdown("### Po mašini")
    per_machine = oi.summarize_comparison(comparison, ["Project", "Process", "Machine"])
    per_machine["Razlika"] = per_machine["Diff"]
    st.dataframe(pd.DataFrame({
        "Projekat": per_machine["Project"], "Proces": per_machine["Process"], "Mašina": per_machine["Machine"],
        "OEE zastoj (min)": per_machine["OEE_Down"].round(0), "Održavanje (min)": per_machine["Maint_Min"].round(0),
        "Razlika OEE − održ. (min)": per_machine["Diff"].round(0), "Intervencija": per_machine["Maint_Count"].astype(int),
        "Dana se slaže": [f"{int(o)} / {int(d)}" for o, d in zip(per_machine["Days_OK"], per_machine["Days"])],
    }).sort_values("Razlika OEE − održ. (min)", key=lambda s: s.abs(), ascending=False),
        use_container_width=True, hide_index=True)

    st.markdown("### Po mašini i danu")
    only_diff = st.checkbox("Prikaži samo dane sa razlikom", value=True, key="mt_only_diff")
    detail = comparison if not only_diff else comparison[comparison["Status"] != "slaže se"]
    st.dataframe(pd.DataFrame({
        "Datum": detail["Datum"].dt.strftime("%d.%m.%Y"), "Mašina": detail["Machine"], "Proces": detail["Process"],
        "OEE zastoj": detail["OEE_Down"].round(0), "Održavanje": detail["Maint_Min"].round(0),
        "Razlika": detail["Diff"].round(0), "Intervencija": detail["Maint_Count"].astype(int), "Status": detail["Status"],
    }), use_container_width=True, hide_index=True)

    choices = [(r["Datum"], r["Project"], r["Process"], r["Machine"]) for _, r in detail.iterrows()]
    if not choices:
        return
    st.markdown("### Detalj jednog dana")
    pick = st.selectbox("Mašina i dan", choices, key="mt_detail",
                        format_func=lambda c: f"{c[0]:%d.%m.%Y} · {c[3]} ({c[2]})")
    day, d_project, d_process, d_machine = pick
    left, right = st.columns(2)
    with left:
        st.markdown("**Upisano u OEE**")
        rows = oee_df[(pd.to_datetime(oee_df["Datum"]).dt.normalize() == day) & (oee_df["Machine"].astype(str) == d_machine)
                      & (oee_df["Process"].astype(str) == d_process)]
        if rows.empty:
            st.caption("Za ovaj dan nema OEE unosa.")
        else:
            st.dataframe(pd.DataFrame({"Smena": rows["Shift"], "Zastoj (min)": rows["Down time"],
                                       "Org. gubici (min)": rows["Organisational loss"], "Upisao": rows["Submitted_By"]}),
                         use_container_width=True, hide_index=True)
        reasons = load_all_downtime_events()
        if not reasons.empty:
            reasons = reasons[(reasons["Datum"] == day) & (reasons["Machine"] == d_machine) & (reasons["Process"] == d_process)]
        if reasons is not None and not reasons.empty:
            st.dataframe(pd.DataFrame({"Smena": reasons["Shift"], "Razlog": reasons["Cause"], "Min": reasons["Minutes"],
                                       "Vrsta": reasons["Loss_Type"]}), use_container_width=True, hide_index=True)
    with right:
        st.markdown("**Upisalo održavanje**")
        records = mapped[(mapped["Datum"] == day) & (mapped["Machine"] == d_machine) & (mapped["Process"] == d_process)]
        if records.empty:
            st.caption("Održavanje za ovaj dan nema zapis.")
        else:
            st.dataframe(pd.DataFrame({
                "Od–do": records["Start_Time"] + "–" + records["End_Time"], "Min": records["Minutes"],
                "Stanica": records["Station"], "Uzrok": records["Category"], "Tip": records["Type"],
                "Razlog": records["Reason"], "Rešenje": records["Solution"], "Upisao": records["Name"],
            }), use_container_width=True, hide_index=True)


def render_machine_map_admin(can_edit):
    st.markdown("#### Mašine iz forme održavanja")
    st.caption("Forma održavanja piše mašine drugačije (npr. „APP-350 · ROTOR L1“). Ovde se jednom poveže svaka "
               "mašina iz forme sa OEE mašinom. Gde je naziv jednoznačan, veza je već predložena.")
    try:
        values = load_maintenance_values()
    except Exception as exc:
        st.warning(f"Forma održavanja nije dostupna: {exc}")
        return
    master, _missing = load_oee_master()
    pairs = oi.maintenance_machine_pairs(values)
    if pairs.empty:
        st.info("U formi održavanja još nema zapisa sa mašinom.")
        return
    mapping = oi.auto_machine_map(pairs, master, load_machine_map())
    options = [oi.MAP_IGNORE] + [f"{p} · {q} · {m}" for p, q, m in
                                 master[["Project", "Process", "Machine"]].drop_duplicates().astype(str).itertuples(index=False)]
    current = []
    for pair in pairs.to_dict("records"):
        target = mapping.get((oi._alnum(pair["Form_Project"]), oi._alnum(pair["Form_Machine"])), "missing")
        if target == "missing":
            label = None
        elif target is None:
            label = oi.MAP_IGNORE
        else:
            label = f"{target[0]} · {target[1]} · {target[2]}"
        current.append({"Projekat u formi": pair["Form_Project"], "Mašina u formi": pair["Form_Machine"],
                        "Zapisa": int(pair["Records"]), "OEE mašina": label})
    edited = st.data_editor(
        pd.DataFrame(current), hide_index=True, use_container_width=True, key="maint_map_editor",
        disabled=["Projekat u formi", "Mašina u formi", "Zapisa"],
        column_config={"OEE mašina": st.column_config.SelectboxColumn("OEE mašina", options=options)},
    )
    missing = int(edited["OEE mašina"].isna().sum()) if "OEE mašina" in edited.columns else 0
    if missing:
        st.caption(f"Bez veze: {missing} mašina iz forme (njihovi zastoji se ne porede).")
    if st.button("Sačuvaj veze mašina", disabled=not can_edit, key="maint_map_save"):
        records = []
        for row in edited.to_dict("records"):
            label = row.get("OEE mašina")
            if not label:
                continue
            if label == oi.MAP_IGNORE:
                records.append({"Form_Project": row["Projekat u formi"], "Form_Machine": row["Mašina u formi"],
                                "OEE_Project": "", "OEE_Process": "", "OEE_Machine": oi.MAP_IGNORE})
            else:
                p, q, m = [part.strip() for part in str(label).split(" · ", 2)]
                records.append({"Form_Project": row["Projekat u formi"], "Form_Machine": row["Mašina u formi"],
                                "OEE_Project": p, "OEE_Process": q, "OEE_Machine": m})
        try:
            save_machine_map(records)
            st.success(f"Sačuvano {len(records)} veza.")
        except Exception as exc:
            st.error(f"Veze nisu sačuvane: {exc}")


def show_oee_clean_view(period_base, metric_col, machine_filter, period_label, trend_group_cols, trend_x_col, key_prefix, page_name=None, ctx=None):
    """Selected Project + selected Process OEE view.

    Machine = Sve:
        - summary is GLOBAL process OEE calculated from summed raw data
        - trend charts show daily/weekly/monthly global process OEE components
        - table shows each machine separately

    Machine = one machine:
        - summary and trend charts show only the selected machine
    """
    if period_base.empty:
        _ops_coverage_notice(period_base, ctx, "empty")
        st.warning(f"Nema OEE podataka za {period_label}.")
        return

    metric_label = OEE_METRIC_LABELS.get(metric_col, metric_col)
    availability_col, performance_col = get_oee_component_columns(metric_col)

    # CT uses the same ratio of summed times across all levels.
    if ctx:
        render_oee_manager_summary(period_base, metric_col, ctx)
    else:
        summary = aggregate_oee_as_weighted_daily(period_base)
        show_oee_single_kpi_and_breakdown(summary, metric_col, key_prefix)

    raw_performance_col = (
        "Machine_Performance_CT_Raw_%"
        if metric_col == "Machine_OEE_CT_%"
        else "Plant_Performance_CT_Raw_%"
    )
    if metric_col in ("Machine_OEE_CT_%", "Plant_OEE_CT_%") and raw_performance_col in period_base.columns:
        suspicious = period_base[pd.to_numeric(period_base[raw_performance_col], errors="coerce").fillna(0) > 100.0001]
        if not suspicious.empty:
            suspicious_days = sorted(parse_oee_date_series(suspicious["Datum"]).dropna().dt.strftime("%d.%m.%Y").unique().tolist())
            st.warning(
                "CT performanse prelaze 100% za datume " + ", ".join(suspicious_days) +
                ". Proveri da li je CT u registru mašina vreme za jedan komad ili za više komada po ciklusu."
            )

    if machine_filter == "Sve":
        st.caption("OEE po CT deli zbir idealnih minuta za OK komade ukupnim planiranim vremenom izabranih mašina."
                   if metric_col.endswith("_CT_%") else "Prikazan je obračun po targetu za sve izabrane mašine.")

    st.markdown("### Trend po periodu")
    render_oee_drilldown(
        period_base, metric_col, machine_filter, period_label,
        OEE_X_COL_LEVEL.get(trend_x_col, "day"), key_prefix, page_name,
    )

    loss_col, shift_col = st.columns(2)
    with loss_col:
        pareto = render_loss_pareto(period_base)
    with shift_col:
        render_oee_shift_compare(period_base, metric_col)

    if machine_filter == "Sve":
        st.markdown("### Poređenje mašina")
        render_oee_machine_compare(period_base, metric_col, period_label, key_prefix)

    if ctx and ctx.get("project"):
        render_oee_actions(ctx["project"], ctx["process"], machine_filter, pareto, key_prefix, can_edit_module("OEE"))

    table = aggregate_oee(period_base, ["Project", "Process", "Machine"])
    if not table.empty:
        st.markdown("### Tabela podataka")
        table_cols = [
            "Project", "Process", "Machine",
            metric_col,
            "Machine_Availability_%", "Plant_Availability_%",
            "Machine_Performance_CT_%", "Plant_Performance_CT_%",
            "Performance_Target_%", _oee_quality_field(metric_col),
            "Open_Time", "Down_Time", "Organisational_Loss",
            "OK_pcs", "RW", "Scrap", "Physical_pcs", "Legacy_NOK", "Total_Pcs", "Target_pcs", "Records",
        ]
        table_cols = [c for c in table_cols if c in table.columns]
        st.dataframe(format_oee_percent_columns(table[table_cols]), use_container_width=True)


# ===================== OEE / Excel Report Generator (v11.4.0) =====================
# Read-only. The approved report layout is embedded so deployment still needs one
# main file. No external template paths, temporary report files or cross-user caches.
from copy import deepcopy as _report_copy
from xml.etree import ElementTree as _report_xml
from zipfile import ZipFile as _ReportZip, ZIP_DEFLATED as _REPORT_DEFLATE
import calendar as _report_calendar

_REPORT_METRICS = {
    "Machine_OEE_CT_%": "Machine OEE CT",
    "Machine_OEE_Target_%": "Machine OEE Target",
    "Plant_OEE_CT_%": "Plant OEE CT",
    "Plant_OEE_Target_%": "Plant OEE Target",
    "IWON_OEE_%": "IWON plan",
}
_REPORT_IWON = "IWON_OEE_%"
_REPORT_PERIODS = {"Daily": "Dnevni", "Weekly": "Nedeljni", "Monthly": "Mesečni", "Yearly": "Godišnji"}
_REPORT_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")
_REPORT_KEY = "_oee_cache_report_download"


class _OEEReportIssue(ValueError):
    """A validation message safe for display to the signed-in report user."""


def _report_period(kind, reference):
    """An inclusive period and all of its slots, even those without production."""
    d = pd.Timestamp(reference).date()
    if kind == "Daily":
        start = end = d
        label, unit = d.strftime("%d.%m.%Y"), "day"
    elif kind == "Weekly":
        start = d - timedelta(days=d.weekday())
        end = start + timedelta(days=6)
        year, week, _ = start.isocalendar()
        label, unit = f"{year}-CW{week:02d}", "day"
    elif kind == "Monthly":
        start = d.replace(day=1)
        end = d.replace(day=_report_calendar.monthrange(d.year, d.month)[1])
        label, unit = d.strftime("%Y-%m"), "week"
    elif kind == "Yearly":
        start, end = date(d.year, 1, 1), date(d.year, 12, 31)
        label, unit = str(d.year), "month"
    else:
        raise _OEEReportIssue("Nepoznat period izveštaja.")
    slots = []
    cursor = start
    while cursor <= end:
        if unit == "day":
            name = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")[cursor.weekday()]
            name += cursor.strftime(" %d.%m")
            last = cursor
        elif unit == "week":
            year, week, _ = cursor.isocalendar()
            name = f"{year}-CW{week:02d}"
            last = min(end, cursor + timedelta(days=6 - cursor.weekday()))
        else:
            name = _REPORT_MONTHS[cursor.month - 1]
            last = cursor.replace(day=_report_calendar.monthrange(cursor.year, cursor.month)[1])
        slots.append((name, cursor, last))
        cursor = last + timedelta(days=1)
    return dict(kind=kind, start=start, end=end, label=label, unit=unit, slots=slots)


def _report_table_error(table, rows, what):
    indices = list(dict.fromkeys(int(i) + 2 for i in rows))
    nums = ", ".join(str(i) for i in indices[:10]) + (" …" if len(indices) > 10 else "")
    raise _OEEReportIssue(f"{table} — {what}. Proveri redove {nums}.")


def _report_actuals(raw, project, period, metric, table, process=None, machine=None):
    """Validate original cells before the dashboard's normal zero-filling step."""
    if not len(raw.columns):
        raise _OEEReportIssue(f"Tab {table} nema zaglavlje.")
    df, missing = _oee_input_columns(raw)
    if missing:
        raise _OEEReportIssue(f"U {table} nedostaju kolone " + ", ".join(missing))
    if not df.columns.is_unique:
        raise _OEEReportIssue(f"U {table} postoje kolone istog naziva.")
    for key in ("Project", "Process", "Machine", "Shift"):
        df[key] = df[key].fillna("").astype(str).str.strip()
    df = _oee_filter_scope(df, project, process).copy()
    if machine:
        df = df[df["Machine"].eq(machine)].copy()
    if df.empty:
        return df
    dates = parse_oee_date_series(df["Datum"])
    if dates.isna().any():
        _report_table_error(table, df.index[dates.isna()], "nedostaje datum ili ima neispravan format")
    df["Datum"] = dates
    df = df[dates.between(pd.Timestamp(period["start"]), pd.Timestamp(period["end"]))].copy()
    if df.empty:
        return df
    bad_key = df["Process"].eq("") | df["Machine"].eq("")
    if bad_key.any():
        _report_table_error(table, df.index[bad_key], "nedostaje proces ili mašina")
    quantities = ["OK pcs.", "NOK pcs.", "Total Pcs"]
    required = ["Open time", "Number of shifts", "Down time", "Organisational loss"] + quantities
    if metric.endswith("_CT_%"):
        required.append("CT_s")
    elif metric.endswith("_Target_%"):
        required.append("Target pcs.")
    for key in required:
        nums = pd.to_numeric(df[key], errors="coerce")
        bad = nums.isna() | ~np.isfinite(nums) | (nums < 0)
        if key in quantities:
            bad |= nums.mod(1).ne(0)
        if key in ("Open time", "Number of shifts", "CT_s"):
            bad |= nums.eq(0)
        if bad.any():
            _report_table_error(table, df.index[bad], f"neispravno ili prazno polje {key}")
        df[key] = nums
    mismatch = df["OK pcs."] + df["NOK pcs."] != df["Total Pcs"]
    if mismatch.any():
        _report_table_error(table, df.index[mismatch], "OK + NOK se razlikuje od Total Pcs")
    excess = df["Down time"] + df["Organisational loss"] > df["Open time"] + 1e-7
    if excess.any():
        _report_table_error(table, df.index[excess], "zbir gubitaka premašuje otvoreno vreme")
    # Same production date, project, process and machine can legitimately have three shifts.
    # Legacy blank Shift is an all-shifts entry, as on the OEE Input page.
    shift = df["Shift"].str.casefold().replace("", "all shifts")
    for prefix in ("1st", "2nd", "3rd"):
        shift = shift.mask(shift.str.startswith(prefix), prefix)
    keys = ["Datum", "Project", "Process", "Machine"]
    check = df[keys].assign(_shift=shift)
    repeated = check.duplicated(keys + ["_shift"], keep=False)
    combined = check["_shift"].eq("all shifts").groupby([check[k] for k in keys]).transform("any")
    conflict = repeated | (combined & check.duplicated(keys, keep=False))
    if conflict.any():
        _report_table_error(table, df.index[conflict], "duplirane smene ili preklapanje sa All shifts")
    prepared, missing = prepare_oee_input_data(df)
    if missing or len(prepared) != len(df):
        raise _OEEReportIssue(f"Nisu učitani svi izabrani redovi iz {table}.")
    by_day = {}
    for i, (_, first, last) in enumerate(period["slots"]):
        for n in range((last - first).days + 1):
            by_day[first + timedelta(days=n)] = i
    prepared["_report_slot"] = prepared["Datum"].dt.date.map(by_day)
    return prepared


def _report_saved_iwon(project, period, process=None, machine=None):
    """Use stored scenarios only. Never call planning / refresh / upsert paths."""
    if not can_see_iwon():
        raise _OEEReportIssue("Nemaš pristup IWON planu.")
    ws, table = open_first_existing_worksheet(get_client(), OEE_IWON_SHEET_ID, OEE_IWON_RESULT_SHEET_NAMES)
    data = clean_columns(_worksheet_range_to_dataframe(ws, "A:J"))
    required = ["Year", "CW", "Project", "Process", "Machine", "OEE"]
    if not data.columns.is_unique or not set(required).issubset(data.columns):
        raise _OEEReportIssue(f"Proveri zaglavlje {table}. Očekuju se Year, CW, Project, Process, Machine i OEE.")
    for key in ("Project", "Process", "Machine"):
        data[key] = data[key].fillna("").astype(str).str.strip()
    # Use the same spelling rules as the dedicated IWON screen (e.g. APP-550 / APP550).
    data = data[data["Project"].map(oi._alnum).eq(oi._alnum(project))].copy()
    data["Project"] = project
    if process:
        data = data[data["Process"].map(oi._alnum).eq(oi._alnum(process))].copy()
        data["Process"] = process
    if machine:
        data = data[data["Machine"].str.casefold().eq(machine.casefold())].copy()
    for key in ("Year", "CW"):
        data[key] = pd.to_numeric(data[key], errors="coerce")
        low, high = (1, 53) if key == "CW" else (1900, 9999)
        bad = data[key].isna() | data[key].mod(1).ne(0) | ~data[key].between(low, high)
        if bad.any():
            _report_table_error(table, data.index[bad], f"neispravan {key}")
        data[key] = data[key].astype(int)
    weeks = set()
    cursor = period["start"]
    while cursor <= period["end"]:
        weeks.add(cursor.isocalendar()[:2])
        cursor += timedelta(days=7 - cursor.weekday())
    data = data.loc[[(y, w) in weeks for y, w in zip(data["Year"], data["CW"])]].copy()
    if data.empty:
        return data
    for key in ("Availability", "Performance", "Quality", "OEE"):
        if key not in data:
            data[key] = np.nan
        empty = data[key].fillna("").astype(str).str.strip().eq("")
        data[key] = pd.to_numeric(data[key], errors="coerce")
        bad = ~data[key].between(0, 100)
        if key != "OEE":
            bad &= ~empty
        if bad.any():
            _report_table_error(table, data.index[bad], f"neispravan procenat {key}")
    bad = data["Process"].eq("") | data["Machine"].eq("")
    if bad.any():
        _report_table_error(table, data.index[bad], "nedostaje proces ili mašina IWON plana")
    check = data[["Year", "CW"]].assign(p=data["Process"].map(oi._alnum), m=data["Machine"].str.casefold())
    dup = check.duplicated(keep=False)
    if dup.any():
        _report_table_error(table, data.index[dup], "isti IWON plan je upisan više puta")
    return data


def _report_events(rows, warnings):
    """Read existing events without the create-tab / add-column side effects of _tab_frame."""
    if rows.empty or rows["Down time"].sum() + rows["Organisational loss"].sum() <= 0:
        return pd.DataFrame()
    try:
        values = get_worksheet(OEE_SHEET_ID, OEE_EVENTS_SHEET_NAME).get_all_values()
        needed = {"Datum", "Project", "Process", "Machine", "Shift", "Cause", "Loss_Type", "Minutes", "Status", "Event_ID"}
        headers = _canonical_header_map(values[0] if values else [], oi.DOWNTIME_EVENT_COLUMNS)
        if not needed.issubset(headers.values()):
            raise ValueError("event header")
        frame = _records_frame_from_values(values, oi.DOWNTIME_EVENT_COLUMNS)
        frame = frame[frame["Project"].str.strip() == rows["Project"].iloc[0]].copy()
        events = oi.normalize_events(frame)
        if events.empty:
            return events
        events = events.copy()
        events["Datum"] = pd.to_datetime(events["Datum"], errors="coerce").dt.normalize()
        if "Status" in events:
            events = events.loc[events["Status"].astype(str).str.strip().eq(oi.STATUS_DONE)].copy()
        # Do not rank an event logged for a shift whose production has not been submitted.
        allowed = set()
        for day, proc, mach, shift, included in rows[
            ["Datum", "Process", "Machine", "Shift", "Included_Shifts"]
        ].itertuples(index=False, name=None):
            code = oi.shift_code(shift)
            codes = {code}
            if code == "ALL":
                selected = {oi.shift_code(v.strip()) for v in re.split(r"[,|;]+", included) if v.strip()}
                codes.update(selected or {"1st", "2nd", "3rd"})
            allowed.update((day, proc, mach, s) for s in codes)
        keep = [(d, p, m, oi.shift_code(s)) in allowed for d, p, m, s in
                events[["Datum", "Process", "Machine", "Shift"]].itertuples(index=False, name=None)]
        events = events.loc[keep].copy()
        ids = events["Event_ID"].fillna("").astype(str).str.strip()
        duplicate = ids.ne("") & ids.duplicated(keep="first")
        if duplicate.any():
            warnings.append("Ponovljeni Event_ID je uračunat samo jednom.")
        return events.loc[~duplicate].copy()
    except Exception as exc:
        warnings.append(f"DOWNTIME_EVENTS nije dostupan ({type(exc).__name__}). Izveštaj sadrži ukupne gubitke bez rangiranja uzroka.")
        return None


def _report_losses(rows, events, machines, warnings):
    """Use only events for this process, date and machine, as on the OEE Pareto."""
    result = []
    groups = {m: g for m, g in rows.groupby("Machine", sort=False)} if not rows.empty else {}
    for name in machines:
        frame = groups.get(name)
        if frame is None:
            result.append((name, None, None, None, "No production records"))
            continue
        total = float(frame["Down time"].sum() + frame["Organisational loss"].sum())
        if total <= 0:
            result.append((name, None, None, None, "No reported losses"))
            continue
        if events is None:
            result.append((name, None, None, None, "Cause log unavailable"))
            continue
        ranked = []
        if not events.empty:
            matching = events[(events["Machine"] == name) & events["Datum"].isin(frame["Datum"])]
            if not matching.empty:
                try:
                    pareto = oi.loss_pareto(matching, frame)
                    if not pareto.empty:
                        causes = pareto["Cause"].fillna("").astype(str).str.strip()
                        named = pareto.loc[causes.ne("") & causes.ne(oi.UNCAUSED)].copy()
                        named["Minutes"] = pd.to_numeric(named["Minutes"], errors="coerce")
                        named = named[named["Minutes"].gt(0)].copy()
                        named["_cause"] = named["Cause"].astype(str).str.strip().str.casefold()
                        ranked = (named.groupby("_cause", sort=False)
                                  .agg(Cause=("Cause", "first"), Minutes=("Minutes", "sum"))
                                  .sort_values(["Minutes", "Cause"], ascending=[False, True])
                                  .to_dict("records"))
                except Exception as exc:
                    warnings.append(f"{frame['Process'].iloc[0]} / {name} — uzroci nisu obrađeni ({type(exc).__name__}).")
                    result.append((name, None, None, None, "Cause analysis unavailable"))
                    continue
        if not ranked:
            result.append((name, None, None, None, f"No causes recorded for {total:,.1f} min"))
            continue
        named_total = sum(x["Minutes"] for x in ranked)
        diff = total - named_total
        note = f"Assigned {named_total:,.1f} of {total:,.1f} min"
        if diff > 0.05:
            note += f" ({diff:,.1f} min unassigned)"
        elif diff < -0.05:
            note += " (check event durations)"
            warnings.append(f"{frame['Process'].iloc[0]} / {name} — minuti uzroka premašuju zbir prijavljenih gubitaka.")
        for rank, item in enumerate(ranked[:3], 1):
            result.append((name, rank, str(item["Cause"]), float(item["Minutes"]), note if rank == 1 else ""))
    return result


def _report_actual_rates(record, metric):
    # Zero with a valid denominator is real. Missing denominators are blank in Excel.
    if not record:
        return [None] * 4
    a, p = get_oee_component_columns(metric)
    is_plant = metric.startswith("Plant_")
    base = "Open_Time" if is_plant else "Machine_Available_Time"
    pbase = "Target_pcs" if metric.endswith("_Target_%") else (
        "Plant_Run_Time" if is_plant else "Machine_Run_Time")
    quality_den = "Total_Pcs" if metric.endswith("_Target_%") else "Ideal_Time_min"
    parts = [float(record[k]) / 100 if float(record[w]) > 0 else None
             for k, w in ((a, base), (p, pbase), (_oee_quality_field(metric), quality_den))]
    valid = float(record[base]) > 0 and (not metric.endswith("_Target_%") or float(record[pbase]) > 0)
    return [float(record[metric]) / 100 if valid else None] + parts


def _report_plan_rates(record, weekly=False):
    if not record:
        return [None] * 4
    fields = ("OEE" if weekly else _REPORT_IWON, "Availability", "Performance", "Quality")
    return [float(record[k]) / 100 if pd.notna(record[k]) else None for k in fields]


def _report_iwon_lookup(rows, saved, project, process, period, machine, warnings):
    """For single CW use its actual stored values, including future weekly plans.
    For longer periods reuse the app's roll-up with the selected dates' production weights.
    """
    scope = (machine or "GLOBAL").casefold()
    missing = set()
    if period["kind"] in ("Daily", "Weekly"):
        by_machine = {r["Machine"].casefold(): r for r in saved.to_dict("records")}
        by_slot = {int(k): by_machine[scope] for k in rows.get("_report_slot", pd.Series(dtype=int)).unique()
                   if scope in by_machine}
        if not rows.empty:
            for m in set(rows["Machine"].str.casefold()) | {scope}:
                if m not in by_machine:
                    missing.add(m)
        weekly = True
        coverage = "Weekly plan applies to each day with production records."
        if not saved.empty and saved[["Availability", "Performance", "Quality"]].isna().any().any():
            coverage += " Missing plan components are blank."
            warnings.append(f"{process} — neke A/P/Q vrednosti nedostaju u sačuvanom IWON planu.")
    elif not rows.empty:
        overall, missing_rows = aggregate_iwon_period(
            rows, project, process, include_global=machine is None, iwon_data=saved)
        timeline, _ = aggregate_iwon_period(
            rows, project, process, group_cols=["_report_slot"], include_global=machine is None, iwon_data=saved)
        by_machine = {r["Machine"].casefold(): r for r in overall.to_dict("records")}
        by_slot = {int(r["_report_slot"]): r for r in timeline.to_dict("records")
                   if r["Machine"].casefold() == scope}
        for item in missing_rows.to_dict("records"):
            missing.add(f"{item['IWON_Machine']} {int(item['Godina'])}-CW{int(item['Week']):02d}")
        global_row = by_machine.get(scope, {})
        covered = int(global_row.get("Covered_CWs", 0))
        expected = int(rows[["Godina", "Week"]].drop_duplicates().shape[0])
        coverage = f"Weighted IWON plan covers {covered} of {expected} weeks with production records."
        weekly = False
    else:
        by_machine, by_slot, weekly = {}, {}, False
        coverage = "No production records for weighting the weekly plan."
    if missing:
        warnings.append(f"{process} — nedostaju IWON planovi za " + ", ".join(sorted(missing)[:10])
                        + (" …" if len(missing) > 10 else "") + ". Prikazan je samo raspoloživi deo plana.")
    return (_report_plan_rates(by_machine.get(scope), weekly),
            {k: _report_plan_rates(v, weekly) for k, v in by_machine.items()},
            {k: _report_plan_rates(v, weekly) for k, v in by_slot.items()},
            coverage, bool(missing))


def _report_process(rows, saved, events, project, process, machines, machine, period, metric, ref, warnings):
    """Align the report with the manager card, machine table and time chart in v11.3.1."""
    planning = metric == _REPORT_IWON
    coverage = _ops_coverage(rows, period["start"], period["end"], project, process, machine)
    if not planning and coverage["off"]:
        off = {m for d, p, q, m, status in coverage["detail"] if status == _OP_OFF}
        keep = {m for d, p, q, m, status in coverage["detail"] if status != _OP_OFF}
        machines = [m for m in machines if m not in off or m in keep] or ["Not scheduled"]
    if rows.empty:
        total, machine_totals, time_totals = {}, {}, {}
        shifts, machine_shifts, time_shifts = None, {}, {}
    else:
        total = aggregate_oee_as_weighted_daily(rows).iloc[0].to_dict()

        def breakdown(key):
            aggregated = aggregate_oee(rows, [key])
            return (aggregated.set_index(key).to_dict("index"),
                    rows.groupby(key)["Number of shifts"].sum().to_dict())

        machine_totals, machine_shifts = breakdown("Machine")
        time_totals, time_shifts = breakdown("_report_slot")
        shifts = float(rows["Number of shifts"].sum())
        for sample in (machine_totals, time_totals):
            if sum(int(r["Records"]) for r in sample.values()) != len(rows):
                raise _OEEReportIssue(f"{process} — broj redova se ne slaže sa izvorom.")
    if planning:
        top, m_rates, t_rates, note, incomplete = _report_iwon_lookup(
            rows, saved, project, process, period, machine, warnings)
        status = "Partial plan" if incomplete else "IWON plan"
        if top[0] is None:
            status = "No overall plan" if not rows.empty else "No data"
    else:
        top = _report_actual_rates(total, metric)
        note = ("OEE = sum of good pieces × their CT / total planned time. Quality is weighted by ideal time."
                if metric.endswith("_CT_%") else "Target performance uses the targets in effect on each production date.")
        status = "No records" if rows.empty else ("No rate" if top[0] is None else "Actual")
        if not rows.empty and top[0] is None:
            warnings.append(f"{process} — nema osnovice za obračun ukupnog OEE. Nedefinisane stope su prazne.")

    def line(label, rates, shift_count, actual):
        value = rates[0]
        gap = (value - ref) * 100 if value is not None else None
        return [label, *rates, shift_count, ref, gap,
                actual.get("OK_pcs"), actual.get("NOK_pcs"), actual.get("Down_Time"),
                actual.get("Organisational_Loss"), int(actual.get("Records", 0))]

    summary = line("", top, shifts, total)[1:]
    summary.insert(7, total.get("Open_Time"))
    m_lines, t_lines = [], []
    for key in machines:
        raw = machine_totals.get(key, {})
        rates = m_rates.get(key.casefold(), [None] * 4) if planning else _report_actual_rates(raw, metric)
        out = line(key, rates, machine_shifts.get(key), raw)
        if key == "Not scheduled" and not raw:
            out[6] = None
        m_lines.append(out)
    for k, (label, _, _) in enumerate(period["slots"]):
        raw = time_totals.get(k, {})
        rates = t_rates.get(k, [None] * 4) if planning else _report_actual_rates(raw, metric)
        t_lines.append(line(label, rates, time_shifts.get(k), raw))
    reported = sum(int(x[-1] > 0) for x in m_lines)
    if not planning and top[0] is not None and any(x[-1] and x[1] is None for x in m_lines + t_lines):
        status = "Partial rates"
        warnings.append(f"{process} — neke stope nije moguće izračunati. Proveri osnovice za A/P/Q.")
    if not planning and rows.empty:
        note = "No production records in the selected period. Rates and quantities are blank."
    if planning:
        note += " A/P/Q and OEE are planned. Shifts, pieces, losses and records are actuals."
    missing, unknown = len(coverage["missing"]), len(coverage["unknown"])
    if missing:
        warnings.extend(_ops_missing_lines(coverage))
        if not planning:
            status = "Partial data"
    if unknown:
        warnings.append(f"{process} — nepotvrđen izbor za {unknown} mašina-dana. Otvori Kompletnost za detalje.")
        if not planning and not missing:
            status = "Check roster"
    if missing or unknown:
        note = f"Machine-days · missing {missing} · unconfirmed {unknown}. " + note
    elif not planning and not reported and coverage["off"]:
        status, note = "Not scheduled", "No production scheduled for this selection."
    scope = machine or "All machines"
    losses = _report_losses(rows, events, machines, warnings)
    if not planning:
        missing_by_machine = _ops_groups(list)
        for day, _, _, m in coverage["missing"]:
            missing_by_machine[m].append(day)
        def missing_note(m, note):
            dates = missing_by_machine.get(m, [])
            if not dates:
                return note
            info = "Missing " + ", ".join(d.strftime("%d.%m") for d in dates[:7])
            if len(dates) > 7:
                info += f" (+{len(dates)-7})"
            return info if not note or note == "No production records" else info + " · " + note
        losses = [(m, r, cause, mins, missing_note(m, note) if r in (1, None) else note)
                  for m, r, cause, mins, note in losses]
    def output(label,qty):
        if not qty:
            return [label]+[None]*6
        old = int(qty["Legacy_NOK"])
        show = not old or qty["RW"]+qty["Scrap"]>0
        return [label,int(qty["OK_pcs"]),int(qty["RW"]) if show else None,int(qty["Scrap"]) if show else None,old,
                None if old else int(qty["Physical_pcs"]),int(qty["Total_Pcs"])]
    split = output("Period totals",total)
    breakdown = [output(m,machine_totals.get(m)) for m in machines]
    slot_split = [output(label,time_totals.get(i)) for i,(label,_,_) in enumerate(period["slots"])]
    return dict(project=project, process=process, scope=scope, metric=metric, status=status, note=note,
                summary=summary, machines=m_lines, timeline=t_lines, period=period,
                losses=losses, split=split, split_m=breakdown, split_t=slot_split)


def _report_scopes(master, records, plans, project, process, machine, period, metric, events, ref, warnings):
    # Include historical equipment and active master-data equipment with zero entries.
    catalog = master[master["Project"].eq(project)].copy()
    if process:
        catalog = catalog[catalog["Process"].eq(process)]
    if machine:
        catalog = catalog[catalog["Machine"].eq(machine)]
    equipment = {}
    for source in (catalog, records):
        for proc, mach in source[["Process", "Machine"]].drop_duplicates().itertuples(index=False, name=None):
            equipment.setdefault(proc, set()).add(mach)
    if metric == _REPORT_IWON:
        # Match IWON's case-insensitive keys, but don't silently conflate actual machines.
        scope_index = {oi._alnum(p): p for p in equipment}
        if len(scope_index) != len(equipment):
            raise _OEEReportIssue("Više procesa odgovara istom IWON nazivu. Proveri nazive procesa u MASTER_DATA.")
        for proc, mach in plans[["Process", "Machine"]].drop_duplicates().itertuples(index=False, name=None):
            name = scope_index.setdefault(oi._alnum(proc), proc)
            names = equipment.setdefault(name, set())
            if mach.casefold() != "global" and not any(m.casefold() == mach.casefold() for m in names):
                names.add(mach)
        plans = plans.copy()
        plans["Process"] = plans["Process"].map(lambda v: scope_index[oi._alnum(v)])
        for proc, names in equipment.items():
            if len({m.casefold() for m in names}) < len(names) or "global" in {m.casefold() for m in names}:
                raise _OEEReportIssue(f"Proveri jedinstvenost naziva mašina u procesu {proc} za IWON.")
    output = []
    for proc in sorted(equipment, key=str.casefold):
        subset = records[records["Process"] == proc].copy()
        saved = plans if plans.empty else plans[plans["Process"].str.casefold() == proc.casefold()]
        log = events
        if events is not None and not events.empty:
            log = events[(events["Project"] == project) & (events["Process"] == proc)]
        machines = sorted(equipment[proc], key=str.casefold)
        if not machines:
            # A GLOBAL-only plan can still have a process KPI. No imaginary equipment.
            machines = ["No machines listed"]
        output.append(_report_process(subset, saved, log, project, proc, machines, machine, period,
                                      metric, ref, warnings))
    return output


def _report_authorize(metric):
    if not can_view_module("OEE") or metric not in _REPORT_METRICS:
        raise _OEEReportIssue("Nemaš pristup ovom izveštaju.")
    if metric == _REPORT_IWON and not can_see_iwon():
        raise _OEEReportIssue("Nemaš pristup IWON planu.")


def _report_fetch(project, period, metric, reference, process=None, machine=None):
    _report_authorize(metric)
    if not math.isfinite(reference) or not 0 <= reference <= 100:
        raise _OEEReportIssue("Referenca mora biti između 0 i 100%.")
    warnings = []
    if "google_sheets_engine.py" in OUTDATED_SUPPORT_FILES:
        clear_google_sheets_read_cache()
        warnings.append("Koristiš stariju verziju google_sheets_engine.py. Keš je obrisan pre čitanja.")
    with fresh_reads():
        state = _ops_state(live=True)
        master = state.master(period["start"], period["end"])
        raw, tab = _ops_raw()
        raw = _ops_project_rows(raw, state)
        rows = _report_actuals(raw, project, period, metric, tab, process, machine)
        plans = _report_saved_iwon(project, period, process, machine) if metric == _REPORT_IWON else pd.DataFrame()
        if metric == _REPORT_IWON and plans.empty:
            raise _OEEReportIssue("Nema sačuvanog IWON plana za ovaj izbor. Proveri Administration → IWON.")
        if metric == _REPORT_IWON and rows.empty and (plans.empty or period["kind"] not in ("Daily", "Weekly")):
            raise _OEEReportIssue(f"Za izabrani period i filtere nema proizvodnih zapisa u tabu {tab}.")
        events = _report_events(rows, warnings)
    timestamp = _now_local()
    items = _report_scopes(master, rows, plans, project, process, machine, period, metric, events,
                           reference / 100.0, warnings)
    if not items:
        raise _OEEReportIssue("Za izabrani projekat nema procesa za prikaz.")
    if metric == _REPORT_IWON and not any(
        item["summary"][0] is not None or any(x[1] is not None for x in item["machines"]) for item in items
    ):
        raise _OEEReportIssue("Nema odgovarajućeg sačuvanog IWON plana za izabrane procese i nedelje.")
    return items, timestamp, list(dict.fromkeys(warnings)), tab



# Only the sanitized blank layout is embedded. It contains three native chart
# definitions, drawing anchors, styled rows, styles and the approved theme.
_REPORT_LAYOUT = (
    "UEsDBBQAAAAIAOt0mF2imQvYswMAAGEmAAAKAAAAc3R5bGVzLnhtbO1aW2+bMBj9K4hqe9lW7pe0IdLSBGnSVk1qH/bQFwgmIBnMwOmS/v"
    "qZSwLpSrmEUKgWKcE2n885/nz5Ysw0wjsI7hwAMLX1oB9ptINxcMUw0coBnhFdogD45I6NQs/AJBuumSgIgWFFcSUPMjzLyoxnuD49m/ob"
    "T/dwRK3QxscaLR2KqPTyzdJoThZpKoW7QRbQaPaS/UAzL1pKx5YPn4jt9cOX+Jd8SyrJx5Us6+PvDcLXl+nF846yO/IpwVGa4lCOc+V5JW"
    "jqMdrF54uLrAlM5rXZ1EZ+7jyOp9OS2TR6oh4NSIq4BNzwQJq/MaBrhm4Cklo+s0/wVwiikArXpkbrOifxulgTxmTOAyX+CyUKc0k8uXES"
    "LyuKVA/GZTqDMnuDauKnCiiWVXVhcrLLb9iFsGA7UZR+uvGTrPLi1yqo5BJPOxfCw7RT6LRgNg0MjEHo6yRDZen7XUDmro98kMIkdhXW69"
    "DYcbxUv0KEoGvFKtY3xTYtZV1cqglMoeqJoPmA6hBUF3VVn3QMulR1abnoWqmkT3SlFDS5kAFiotAC4WGIiPS+aDaFwMakeuiunfiKUcDE"
    "NzFGHklYrrFGvgFjgn2NGjWpJCprNHaSqFoytJnU+Cwsk8V8MlfOzbJYLJXlpJIlS5COWAEI72K8X3YeJwnq1i7EWjaOtP4hSbowS6YwaW"
    "Y2JcvB2veAj6lHEGJ3Fa8RK5IFYSJoa5OfIl/KXiAWpVbM1NZuIKEMn6vGp4wggDsd7Z10AptQwsaVsaW5eWJ4Mjv3puxir56WemWTe2VT"
    "mrKlua97xkoB1J/QCO7BNrGsUjPpte1cYUEQGjQ+jkddOl4scvP1uJ9Pp4pucVDoPhGgYse06Coh18/n+qVXfXe78UwQ6sk+q9COV1pVqx"
    "VJXKNr+j3b345QOdtC95spLAsKQt2gcNbFpaBObqCu5YxrofVolNb2ZZ1R2mqdaD/Danu6+Qw7f0uE0faB8E56IHvGONJ5IL2bXqgRM0fR"
    "kh4jVK3/WcMKVF1L/h/5T9LKD9qT/Ig8Oaytbb8Ph9Scje97Z8u9Ibc0qD4f5R5/MKs65fpWVqnt88DBCR1SJGrn38HLzl42OCkGvPwvto"
    "Hg4lyMD2LKpCrjkSqN9tmf+h6Uj24frI53H8xkp4qFw82jo81DKRW/yqDRt7FgWGiMuXEhdv00xxQPLQmmtc3PK5O72DAhOGYhGBawjQ3E"
    "94ebGp2nfwDL3Xj8weqn+4hwZpWnv8ft5OREQf5S2ewvUEsDBBQAAAAIAOt0mF1BGq4OHwMAANINAAAJAAAAdGhlbWUueG1svVfbcpswEH"
    "3vTP+B4b0RF3PzxM4ksd0+pNNOnX6ADOKSCOGR5Dj++wqBQRhIkyYunrEl7dndw+5qJV9ePedYe0KUZQWZ6eaFoWuIhEWUkWSm/75fffF1"
    "jXFIIogLgmb6ATH9av750yWc8hTlSBP6hE3hTE85304BYKFYhuyi2CIiZHFBc8jFlCYgonAv7OYYWIbhghxmRNcIzIXZ2xTyrz/v9fnR7h"
    "KLL8JZuRBiug6lsz44ejTLH3Zgt5hqTxDPdOEjKvb36JnrGoaMC8FMN+Sjg/klaJQwH9FV9FbyqfVqhejRkno02TSKxtLyJ2Zj36rs93FL"
    "v/w09iQAhqF4VbOHNR3X8K0aq4Cq4YDtwDPtLl6xb/ftB+6NNeng7RY/6b/jKlgunA5+0uKdHv7asG4Cu4N3Wrzbw0+W15617OAlKMUZee"
    "yjXc/33RrdQOICfxuEB65reIsa3qKAUl6VPuGdYvsRx1mIZK3l8KGgKwGQyYU8Ixo/bFEMw7IoIc42NCsdwCmCfYl2lyUpr+Qhe0kOTlzl"
    "GXmH33GPR1+teaAGQIYj56NbL84wXvMDRndMMmMFzqKVWJQTqdVEf5uKYe2vg0sobMestpQwbVswUXD6qCnZKDLCqzXXqze3iM8u/15EdY"
    "GbRrPOIG/XDadtBo15OUuYSsCR+q8k4dnDJBpnpyTs15Ewjbew8M03sgheYgGUrIgNo8HyWHAmFSONhRCjqMxTpd9J5ockNpiMvI31vpi+"
    "IrEshRE6mjVGaIzUl2l8XGoVHp4/SCMIhllYxjlSC/o7H5PuTNuX3r3jm/1LX9hSxheQpRVMio6HJlGcBKKsz+3EKoNyLifgNHoojlHIR1"
    "baqZBVRgal7wSXk2LHEV2n0V7b4B39BUUtOJ4poq1FGePH0IsJbaumf2No1yHeprDu1uomreBy3LhUuEo2p8zBUJg2yeojDqS/K510qJG+"
    "6o1uvjOcf0F79CjtIvDf1jwd4wynokJCpTbWUO1havZ5Gqpr/+fOeVqkQLliyVnvz0+xeRCFvhA3tx3mrLrlPXMKb4+31mZzS9X5H1BLAw"
    "QUAAAACADrdJhdAgyci3cFAAA1HQAACQAAAHNoZWV0LnhtbN3Z23KiShQG4FehfIAgIIipmKqMHOVQqZl9uCYRlRoFN5DJzDz95tTSvX7j"
    "TnK5b2b0sxcNf7o59d1rUX6v9mlaSz+Ph7xaTvZ1fbqV5ep5nx6T6qY4pXnzy7Yoj0ndfC13cnUq02TTFR0PsjqdGvIxyfLJ/V1nj+X9XZ"
    "08rYpDUUrl7mk5cRzFMNXZw0S+vzslu/RbWv95eiylbVb/UTw2sJwo7W/yuX6THdO8yopcKtPtcvKg3Mam3jbpWvyVpa8V91mq9sWrW2ab"
    "MMvT5hCmE6k9rKei+N7+7G86+l0Ux2/PyaHprd+WDBtzuqNs9myTbpOXQ/21ePXSbLevmx2c3czaoufiUHX/Sscsb/dbOiY/u/9fs029X0"
    "7Um3nz5fmlqovj3z0pQ2Ffog4l6liiXi3QhgLtXKBoVwtmQ4E+FuhXC4yhwHhvwXwoMMeC68ewGAoW7z0GZcqSVd7bh8KSVdT3HofCslW4"
    "cI3rJSzd9gMrufgXl/ux0o0sK6mT+7uyeJXKbrBUp6SdbMpts5Vm460+tMx6a+ELhRUFi4JNwaHgUvAo+BTWFAIKIYWIQsyB3MRwzkIVs5"
    "C6uWaeM1FpJj2oYyY9aGMmFGwKDgWXgkfBp7CmEFAIKUQUYg6ETLTL40OjWfSgj1nQFhYFm4JDwaXgUfAprCkEFEIKEYVYe2N86Jez0GkW"
    "PRhjFj3MxyxoiU1LHFri0hKPlvg9qIsxjF606ZgGSEg3E8FmYr5ICMS4HIhBAzFoIAbtwzLojtm0yDFoJLQfj5b40M8a+glAQrqZaGjCDZ"
    "FBVIjEvHQOWdxMz+f+80X8HJfZbcsc4+ph3OkVBYuCTcGh4FLwKPgU1hQCCiGFiELMgZDT4kJOqnk1pwUdVgOMf7kViAVigzggLogH4oOs"
    "QQKQECQCiXkRQmtvRDA1/WpqXY14KR9E4y7mQBaSjeQw4i/qA6ncZR0KfSxcIwVIIVKEFAskZqhcnqGLaxni7VAvGp8hkIVkIzlILpKH5C"
    "OtkQKkEClCigUSM9Q/PnsVuEwy4eYvkoVkIzlILpKH5COtkQKkEClCigUSMzQujUPt+jiEKyuTGZfhcNFTuQyHVgaXIZCD5DIyuQyhlc96"
    "5DOEwgApRIqQYoHEDOefyHAOGQ7C3bwOJGQ4tJpzGQI5SC4j7tKLrXzWI38+hMIAKUSKkGKBxIee2cfnclcjPgrNYC4jWUg2koPkInlIPt"
    "IaKUAKkSKkWCAxQ/3j41CF8yETbi4PxI9D1oqby0gOksuIm8vYymc98hlCYYAUIkVIsUBihp84H6pwPmTCzWUVz4esFTeXkRwklxE3l7GV"
    "z3rk5jIWBkghUoQUCyRkOFc/Ppfn8FqDCTeXkayBtHG02kgOkovk4eZ9bLVGCpBCpAgpFkjMUPv4OJzD6xAm3FweSOXuDwfSdC5DIAfJRf"
    "JYjyaX4dDK4DIECpBCpAgpFkjMcPaJDOGawoSbywOpMy7DnjRuLiM5SC6Sx3rkHopZK5PLEChACpEipFgg8UXCJ55TTHhOMfE5BclCspEc"
    "JBfJQ/KR1kgBUogUIcUmPqfI3IvuY1ru0lV6OFTdq/N8k9VZkSeHfoGlzvKdVP3TLe00t863q+bK1zTbfn05pFL965QuJ8/t6lG3WjORTm"
    "VWlFn9a0j9/Etb8qMYCvKX40T6kRzapR75rV9u5vqbP7K3/OOilW05C/sL8INpGw8asK6u5uaUvfc/76LcH1anF2L4r3RU/XalKe9LR/0f"
    "ptMuF0ZJucvySjqk27rdzfZ+puynYf+lLk7s41NRN7OUfdunySYtu9W/bVHU/cdxEfLl1C9BskndNGuiTPM6aXdkOTkk+aZ6Tk5pt9/nld"
    "L7fwFQSwMEFAAAAAgA63SYXbSu5d2QAQAAvQkAAAsAAABkcmF3aW5nLnhtbO1W227CMAz9lSgfsHBHq2ilCdi0hw1+IUpTGqlJKidA9/dL"
    "aQJFQhogrdsDL5V97Nj1iY/aWZVCtDcLQJUslImcG+Pc2jIixLCcS2qedMmVi2YaJLXOhQ1Jge6F2siCDHq9CTElcJqanHO7aCLY16N3VJ"
    "NUKJzM6jezez3nRfGiWK6hgTLQsrGYLpL+jAQzYKssS3pHuPYOEdD7ZDhu8NoOYCvde41z6mP1qd/0pn7j/vX9QpcN0DIX7BWo5EhSBjrG"
    "ng21e2sF154Q9rlbAxJpjAcYKReI8QdluVAcrZZLTI5Z54eJ73u5aJWBm55GOstQFeMeRl/1k9QYryxiDcgCStqH/Agtc0EtRVsQd2wDyy"
    "lYRwCLDpbfK3Z3JV/gqjV30wvGF5ptJVe2qQK8oFZoZXJRGowgqpmH97R/oOFs4rbvKWrfrr+YQrjadXqg8cLS/6iDacc66I/+sxCGQQhr"
    "DkKnDx10qIPBn+rgtu/BeNCxDibPnepgFHQw17LUyvFrHjroSAfD39IBCb9syTdQSwMEFAAAAAgA63SYXdD6sCMwBAAABQ8AAAoAAABjaG"
    "FydDEueG1s7Vf/b+o2EP9Xokj7cXVg/UJRQaKhnZ5GX1Hp3qT95iSX4NWxI9tQeH/9zrEDCdCue9M2aZqQgn3nO58/9/HZvkmH6ZIqs6ho"
    "CsGm5EIP01G4NKYaEqLTJZRUn8kKBOpyqUpqsKsKkin6ykRRctKPoktSOwm9A/oNDkrKRDi+SYcZNdC7js6DNeWjMAqJFXIqCicA8f3PCy"
    "dUciUyyGKpBCjdGa/NloOT9J2kDtA2DDMc6samdsLS5fiGDhOZbeeK2CbXZmHt605lP6r+zFVg42hiCPTXUdiLoigMEmyEtSk1TARmW0GO"
    "eI7CmHKWKBbWroC+pUn1aQ2pZ7UjzPjx7i5Y4ziqCjBBsg1Kmi6ZADvIuKH1FwMmzbJIs0q5BsXptoURaSFBV0Y+284UOBjIOlBWXJqJAu"
    "rSsJUrU4sTquIGUmxPmXJW2HZ2BaanYk3aUr7SBhRkTrmmahtLLg/TBsr+sWzTEUuVgepI3KrW4wUGnNqIER27pHVrzbpy0GnJWXbPOK87"
    "qkhi7p31Lgf984kHujWMNMYYikDkzKf8MxSY2jV0oshmCde2IVblfWkCR+9YZpjF6Cz6DikiVyqFGRMvkO1X6QMT0k7nKCc6AtJIIM9xfT"
    "NtSCcqs3Ee3iWtnyWD/AmZa8k66Ed/xFLSGDguzduccrO6Zc+lzxzy4U74rOqlfJ1BASL7CbbdxKLmC+Ue9r0spuYzLeFo7ALUSfkcEE5h"
    "juS3qyThsGBfj01mQJE9mALQXfrvspdS42qGeoLctvJan3thjPsMPP5+CNkZoUdPgGNbFLZsmyHEG5Ed3Q9Z3ztifa/LelsKXB3485y/Hc"
    "RX8fTbOf9vg7XL2gfJFv1DZGsTqqDVLywzS6ceeFO6+eQr6/ng8iLq9fon5Ff9q8uB99cusYjgZPOeF53iJhaFIw7DsDF1UriRJRMPdOO9"
    "tgZmdbnvrI9udjubO8mJ2vYj4IFL+WF58ywt6W9SPbP05YGqF+dKSAFeycTbSoPydm0RsDHPsuF+u+QFVKRLqWKj/LQfLIAX0d90TB8WTX"
    "QjsjlV9Ong1kBOFNRUSa0nm2MSeFVTuew5/Ssoj4jtdcoDT/iEFz7nqVE76WOea/A8xguLz6t8WHHDZmuOkLf8kBbZUHqCda3wPsY6y4lu"
    "bUNdd+98mJXJm6x887z9n5B/lZCtOvMOIWvVLZhXAJ/dxHV8jj2byMGdsq7h+9YObOOPwaOr638Ze9IGxML0helHwbed3ZMxXd2inxc98V"
    "jhibM/n6b2HHpE2B46u460HkHNPYGL4HUUXl/0L8L3rw3Ta/s7vjZg9EqbKdX+sKtV4f4K27pWVIoJswCDaBf1Mbmsb2b3UuLDwD01aAG4"
    "DQsmtH1SRWdXF2HA60YYKP9vGoUzt70fQiwE1ovr7HzhZKvKrfxgctJ+9o5/B1BLAwQUAAAACADrdJhdFchJCkcEAACaDwAACgAAAGNoYX"
    "J0Mi54bWztV21v4zYM/iuGgX1c5WR9SYu2QOqkh8PSa9B0N2DfZIt2tCqSISlpcr/+KEtO7STtenfYBgxDgVQiRYoiHz6SL/OLfE61nVU0"
    "h2i9ENJc5Ffx3NrqghCTz2FBzZGqQKKuUHpBLU51SZimz1yWC0H6SXJKaidxcEC/w8GCchlfX+YXjFronSfH0YqKqziJiRMKKksvAPnzbz"
    "Mv1GopGbBUaQnadNYbuxHgJX0vqQN0A8utgHqwrp3wfH59SS8yxTZTTdxQGDtz9vWkcj+6/pnqyMXRxBCZL1dxL0mSOMpwENem1HIZ2U0F"
    "BebzKk6p4Jnmce0K6Gua3BzWkHpXt8Je34/H0QrXUV2CjbJNxOjGLbB+Wf2LwZLmSKQ5oVqBFnTTyg9pZYEurXp0kxEIsMA6aayEskMN1J"
    "dgo5a2FmdUp006cTzi2lvlSni7EktT8aZkuVgaCxqYV66o3qRKqN2SgXb/OFt3xEoz0B2JP9XqeoYB5y5izIw70qp1ZlP5tBklOLvlQtQT"
    "XWapCM56p4P+8TAkubWMNMYYisTM2Y/FJyixrCvoRMEmmTBuIJeL24WNPLRTxbCCyVHyE8JDLXUOEy6fgL2cMgQmldvOw012BKSRQFHg+S"
    "bGkk5Udu09vAnYsAuD4gFR64A66Cd/hVDSGHgsTduY8rv6Y09VqBziYSxDVc1cPU+gBMl+hU23sKj5TEVI+4sspfYTXcDe2hnog/IpYDql"
    "3ZPfLLNMwIx/2TeZAEX0YAnAdOG/rV5OrecL/QCFGxW1vgjClCKBhfyHJWRrhB4DAPZtUdiybZaQYES2cN9FfW8P9b0u6h0NeA74dszfDN"
    "KzdPT9mP+3k7Wt2jvBlvxDYGsDqqTV75zZuVefBVO6/hiY9XhwepL0ev0D8rP+2ekg+GtTLGZwuH7Li8mxiWXpgcMxbCydkn7lgss7ug5e"
    "WwtZTfed89H1trMzLznAbR8AL1sqduktoHRB/1T6kedPd1Q/eVdSSQhKLl9XWpS3uUXC2j6qBvttyouozOdKp1aHbd9JgCfJ33RF75Imup"
    "FsSjV92HkxkAOEmmtlzHC9D4KgapjL3dN/gA4ZcbMOPYhMDEUZap5bvZXeF4WBgGN8rIS6qrulsHyyEpjylh/SAhtKD6CuFd77UOcw0eU2"
    "1HV7592oFC2QfdCcCUfsbeoTMnq+is9P+ifx20w4HozT8XifCbE62tgRNaF/a1X8citvmZIcCuPQU+C1h8D/nfKjndIiwDc6pVbdgH0GCL"
    "DL/CSAL8Cc7Dx268vlZbRNtg33896b+r+ce9JOiEvTZ27updh02ppxU92gnyczDLnCq/Dl4hy5C/Ie03bXoQPS+jL75i4enbu/H+hiPI3m"
    "0s7AYrbLuofn9ZPxVin8YvHfQLQEbMOSS+O+85Kjs5M4EvUgjnT4bxuFN3ezX2IkAufFT7a+cLNl5U++szlpf4tffwVQSwMEFAAAAAgA63"
    "SYXZE035FjBAAAHxQAAAoAAABjaGFydDMueG1s7VhRT+M4EP4rUaR7u1unhUJBgFQCrFZXlh7l9qR7c5JJ6sO1c7Zbmv31O46dNmm7HNzq"
    "eDihSqk94xmPv/nGdnKWnqYzqsy0pCkEqzkX+jQ9D2fGlKeE6HQGc6o/yBIE6nKp5tRgVxUkU/SJiWLOST+KjkjtJPQO6L9wMKdMhBdn6W"
    "lGDfROosNgSfl5GIXECjkVhROA+OX3qRMquRAZZLFUApTujNem4uAkfSepA7QNwwyHurGqnbB0dnFGTxOZVRNFbJNrM7X2dae0D1U/Jiqw"
    "cTQxBPrrediLoigMEmyEtSk1TASmKiFHPM/DmHKWKBbWroB+T5Pq/RpSz2pHmIvRkjJOE8aZqX4OSlA1mAKzRkUW/L2gVhEkVZDRyhoaZ1"
    "4/cRGkWSppVi6XoDitWriRFjp0YeSD7VwBBwNZB96SSzNSQF1qKrkwtTihKm5gxvYVU84qldzZFZiykjWpTPlCG1CQOeWSqiqWXG6nEpT9"
    "Y9mqI5YqA9WRuFUtO0DZJS1ba9alg1NLzrIbxnndUUUSc+9sNLw+Gh148FvDSGOMoQhEznzKP0OB6V5CJ4psnHBtG2Ixv5mbwFE+lhlmNv"
    "oJSSMXKoUxE4+QbdbowxLSTuZIKDoC0kggzyE1Y21IJyazch6epbGfJYP8Hrls6TvsR//EW9IYOCZN2oxys2IUM/k0hgJE9itU3eyh5gvl"
    "TtbbyGJqPtM57IydgtornwCiJsyO/HKRJBym7OuuyRgoUgSRBt3l+DpFKTVus1D3kNtWXutzL4wp7l4eZj+ErI3Qo8/yri0KW7bNEOKNyJ"
    "rT29Tu7VC716X2ZFP1r2f2wWF8PDh5Z/Y7s9+e2f0dZve7zP7Nn18KT//XUzuKhjcH79R+p/YbUHsdyAvxi94IvzZGBS3/YJmZOfWJN6Wr"
    "T/4adzg8GkS9Xn+P/Lh/fDT0/tr3OURwtHrOi06RfqJwZc4wbGSnFG7knIlbuvJeWwOz+m7ZWR9dTaRPfeIke2ryI+CNn/LtwvRUndO/pH"
    "pg6eMtVY/OlZACvJKJ7ysNyhHDdQQCVuZBNjtVu1jx0p3OpIqN8tO+sHQH0X/0nrBd7uhGZBOq6P3WawvZsxWkSmo9Wu2SwKuaYrQvBX+C"
    "8ojYXmeP4Akf8cLnPDVqLb3Lcw2ex/jG5PMqbxfcsPGSI+QtP6RFNpTuYV0rvJexznKie8dCXbd2XsxK3iLZR8Uybveq9nnARfCERTfoD8"
    "LnT63r4XV8fb17amF2lDZXVPv6rVXh5jxZnyBkXxivOcLeK+VHK6W1AT5TKbXqEswTgKdd4jqefJ7mZOvNuj5cNq012MbfpnZe4P/P2JM2"
    "IBamL0zfCV51yjpjurxEP4965LHCo3BzcF7ZA/IOYbvtbAek9Xno1VV8dWJ/P1DFuBrFhJmCQbSLuoZn9S3oRkoDyn1woQVgGRZMaPuxKf"
    "pwPAgDXjfCQPl/0yicue0dhLgRWC+us/aFky1Kt/KtyUn7g+DFN1BLAQIUAxQAAAAIAOt0mF2imQvYswMAAGEmAAAKAAAAAAAAAAAAAACA"
    "AQAAAABzdHlsZXMueG1sUEsBAhQDFAAAAAgA63SYXUEarg4fAwAA0g0AAAkAAAAAAAAAAAAAAIAB2wMAAHRoZW1lLnhtbFBLAQIUAxQAAA"
    "AIAOt0mF0CDJyLdwUAADUdAAAJAAAAAAAAAAAAAACAASEHAABzaGVldC54bWxQSwECFAMUAAAACADrdJhdtK7l3ZABAAC9CQAACwAAAAAA"
    "AAAAAAAAgAG/DAAAZHJhd2luZy54bWxQSwECFAMUAAAACADrdJhd0PqwIzAEAAAFDwAACgAAAAAAAAAAAAAAgAF4DgAAY2hhcnQxLnhtbF"
    "BLAQIUAxQAAAAIAOt0mF0VyEkKRwQAAJoPAAAKAAAAAAAAAAAAAACAAdASAABjaGFydDIueG1sUEsBAhQDFAAAAAgA63SYXZE035FjBAAA"
    "HxQAAAoAAAAAAAAAAAAAAIABPxcAAGNoYXJ0My54bWxQSwUGAAAAAAcABwCHAQAAyhsAAAAA"
)

_REPORT_SS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REPORT_C = "{http://schemas.openxmlformats.org/drawingml/2006/chart}"
_REPORT_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
_REPORT_XMLNS = "http://schemas.openxmlformats.org/package/2006/"


def _report_bytes(element):
    return _report_xml.tostring(element, encoding="utf-8", xml_declaration=True)


def _report_text(value):
    # Cell strings from Sheets are always literal text, including leading '=' or '+'.
    return re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value))[:32767]


def _report_sheet_name(item, used):
    name = _report_text(item["project"] + "_" + item["process"])
    name = re.sub(r"[\x00-\x1f:\\/*?\[\]]", "_", name).strip(" '") or "OEE"
    suffix, counter = "", 1
    while True:
        part = name.encode("utf-16-le")[:2 * (31 - len(suffix))].decode("utf-16-le", errors="ignore")
        candidate = part.rstrip(" '") + suffix
        if candidate.casefold() not in used and candidate.casefold() != "history":
            used.add(candidate.casefold())
            return candidate
        counter += 1
        suffix = f"_{counter}"


def _report_number(value):
    number = float(value)
    if not math.isfinite(number):
        raise _OEEReportIssue("U obračunu postoji nevažeća vrednost. Proveri količine i trajanja.")
    return format(number, ".15g")


def _report_chart(layout, chart_id, item, name, first):
    c = _REPORT_C
    root = _report_xml.fromstring(layout[f"chart{chart_id}.xml"])
    lines = item["machines" if chart_id == 1 else "timeline"]
    plan = item["metric"] == _REPORT_IWON
    main, target = ("IWON plan", "Reference") if plan else ("OEE", "OEE target")
    unit = "machine" if chart_id == 1 else item["period"]["unit"]
    comparison = "IWON plan vs reference" if plan else "OEE vs target"
    components = "Planned availability" if plan else "Availability"
    title = (f"{comparison} by {unit}" if chart_id < 3
             else f"{components}, performance and quality by {unit}")
    root.find(".//{*}title//{*}t").text = title
    series = [(main, "C"), (target, "H")] if chart_id < 3 else [
        ("Availability", "D"), ("Performance", "E"), ("Quality", "F")]
    escaped = name.replace("'", "''")
    for node, (label, col) in zip(root.iter(c + "ser"), series):
        node.find("{*}tx/{*}v").text = label
        for source, kind, letter in (("cat", "str", "B"), ("val", "num", col)):
            ref = node.find(f"{{*}}{source}/{{*}}{kind}Ref")
            ref.find(c + "f").text = "'%s'!$%s$%d:$%s$%d" % (escaped, letter, first, letter, first + len(lines) - 1)
            cache = ref.find(c + kind + "Cache")
            if kind == "num":
                _report_xml.SubElement(cache, c + "formatCode").text = "0.0%"
            _report_xml.SubElement(cache, c + "ptCount", val=str(len(lines)))
            for i, row in enumerate(lines):
                value = row[ord(letter) - ord("B")]
                if value is not None:
                    point = _report_xml.SubElement(cache, c + "pt", idx=str(i))
                    _report_xml.SubElement(point, c + "v").text = (
                        _report_text(value) if kind == "str" else _report_number(value))
    high = max((float(r[i]) for r in lines for i in ([1, 6] if chart_id < 3 else [2, 3, 4])
                if r[i] is not None), default=0)
    if high > 1:
        for node in root.findall(".//{*}valAx/{*}scaling/{*}max"):
            node.set("val", str(math.ceil(high * 10 + 0.25) / 10))
    return _report_bytes(root)


def _report_sheet(layout, item, stamp):
    """Populate the approved row layouts, then move the charts below the period rows."""
    s, add = _REPORT_SS, _report_xml.SubElement
    root = _report_xml.fromstring(layout["sheet.xml"])
    data = root.find(s + "sheetData")
    rows = {int(r.get("r")): r for r in data}
    data.clear()
    merges = root.find(s + "mergeCells")
    period = item["period"]
    planning = item["metric"] == _REPORT_IWON
    rate = "IWON plan" if planning else "Selected OEE"
    target = "Reference" if planning else "OEE target"
    me = 15 + len(item["machines"])
    ts = me + 5
    te = ts + len(item["timeline"]) - 1
    extra = max(0, len(item["machines"]) - 6) * 2
    loss_band = te + 40 + extra
    split_start = loss_band + len(item["losses"]) + 3
    end = split_start + len(item["split_m"]) + len(item["split_t"]) + 5
    if end > 1_048_576:
        raise _OEEReportIssue("Previše redova za jedan Excel list. Suzi izbor mašina.")

    def row(src, pos, values, height, groups=(), styles=None, formulas=None):
        out = _report_copy(rows[src])
        out.attrib.update(r=str(pos), ht=str(height), customHeight="1")
        if not isinstance(values, dict):
            values = dict(zip("BCDEFGHIJKLMN", values))
        for cell in out:
            col = cell.get("r")[0]
            cell.set("r", f"{col}{pos}")
            if styles and col in styles:
                cell.set("s", str(styles[col]))
            value = values.get(col)
            if formulas and col in formulas:
                add(cell, s + "f").text = formulas[col]
            if value is None:
                continue
            if isinstance(value, str):
                cell.set("t", "inlineStr")
                add(add(cell, s + "is"), s + "t").text = _report_text(value)
            else:
                if isinstance(value, datetime):
                    value = (value.replace(tzinfo=None) - datetime(1899, 12, 30)).total_seconds() / 86400
                elif isinstance(value, date):
                    value = (value - date(1899, 12, 30)).days
                add(cell, s + "v").text = _report_number(value)
        data.append(out)
        for first, last in groups:
            add(merges, s + "mergeCell", ref=f"{first}{pos}:{last}{pos}")

    def band(pos, title):
        row(8, pos, [title], 21, ("BN",))

    def wrap_height(text, length, minimum):
        n = sum(max(1, math.ceil(len(x) / length)) for x in str(text).splitlines())
        return min(400, max(minimum, 14 * n + 4))

    def gap(r, a, b):
        return f"({a}{r}-{b}{r})*100"

    def decimals(vals, letters, idx):
        return {k: idx for k, v in zip("BCDEFGHIJKLMN", vals)
                if k in letters and v is not None and not float(v).is_integer()}

    def details(lines, first, src):
        for i, line in enumerate(lines):
            r = first + i
            formats = decimals(line, "GLM", 43 + i % 2)
            formulas = {"H": "$G$10"}
            if line[1] is not None:
                formulas["I"] = gap(r, "C", "H")
            row(src + i % 2, r, line, wrap_height(line[0], 19, 19), styles=formats, formulas=formulas)

    row(1, 1, {}, 6)
    row(2, 2, ["LIANBO    /    " + ("IWON Planning Report" if planning else "OEE Performance Report")], 29, ("BN",))
    row(3, 3, [f"{period['kind']}   /   {period['label']}      •      {item['project']}   /   "
               f"{item['process']}      •      {item['scope']}"], 20, ("BN",))
    row(5, 5, dict(B="Project", C=item["project"], E="Process", F=item["process"],
                   H="Metric", I=_REPORT_METRICS[item["metric"]], L="Generated", M=stamp),
        max(wrap_height(item["project"], 25, 22), wrap_height(item["process"], 23, 22)),
        ("CD", "FG", "IK", "MN"), {"M": 40})
    row(6, 6, dict(B="Report period", C=period["kind"] + "  " + period["label"], E="From", F=period["start"],
                   H="To", I=period["end"], L="Data status", M=item["status"]),
        22, ("CD", "FG", "IK", "MN"), {"F": 39, "I": 39})
    band(8, "01    Period summary")
    headers = [rate, "Availability", "Performance", "Quality rate", "Shifts", target, "Gap (pp)",
               "Open (min)", "OK (pcs)", "NOK cycles", "Downtime (min)", "Org. loss (min)", "Records"]
    row(9, 9, headers, 30)
    formats = dict(B=12, C=12, D=12, E=12, G=12, H=41)
    formats.update(decimals(item["summary"], "FILM", 42))
    row(10, 10, item["summary"], 26, styles=formats,
        formulas={"H": gap(10, "B", "G")} if item["summary"][0] is not None else {})
    row(11, 11, [item["note"]], wrap_height(item["note"], 135, 21), ("BN",))
    def quantities(pos,values=None,first="Output",index=0):
        cells = values if values is not None else [first,"Final OK","RW cycles","Scrap","Old NOK","Parts","Passes"]
        style = 18 + index%2
        row(9 if values is None else 16+index%2,pos,dict(zip("BEGIKMN",cells)),
            wrap_height(cells[0],42,23),("BD","EF","GH","IJ","KL"),
            {} if values is None else {k:style for k in "EFGHIJKLMN"})
    quantities(12)
    quantities(13,item["split"])
    band(14, "02    Results by machine")
    cols = headers[:7] + headers[8:]
    row(15, 15, ["Machine"] + cols, 30)
    details(item["machines"], 16, 16)
    unit = period["unit"]
    band(me + 3, f"03    Results by {unit}")
    row(24, ts - 1, [unit.title()] + cols, 30)
    details(item["timeline"], ts, 25)
    band(te + 3, f"04    Charts     /     {_REPORT_METRICS[item['metric']]}     /     {period['label']}")
    band(loss_band, "05    Top 3 recorded loss causes per machine     /     Actual minutes")
    row(72, loss_band + 1, dict(B="Machine", C="Rank", D="Loss cause", H="Time (min)", I="Coverage of reported losses"),
        25, ("DG", "IN"))
    for i, (mach, rank, reason, minutes, detail) in enumerate(item["losses"]):
        ht = max(wrap_height(x, n, 19) for x, n in ((mach, 19), (reason, 51), (detail, 76)))
        style = {"H": 43 + i % 2} if minutes is not None and not float(minutes).is_integer() else {}
        row(73 + i % 2, loss_band + 2 + i, dict(B=mach, C=rank, D=reason, H=minutes, I=detail),
            ht, ("DG", "IN"), style)
    band(split_start,"06    Output and full line passes     /     RW = additional passes     •     Scrap = final rejects")
    pos = split_start + 1
    for group,records in (("Machine",item["split_m"]),(unit.title(),item["split_t"])):
        quantities(pos,first=group)
        pos += 1
        for i,values in enumerate(records):
            quantities(pos,values,index=i)
            pos += 1
    row(81,pos,["Passes = final OK + RW + scrap + old NOK. Old NOK is unclassified. "
                "Parts = final OK + scrap, left blank if any old NOK is unclassified."],28,("BN",))
    row(81, end, ["Gap = selected rate minus the reference in percentage points. "
                  "Shifts are summed across machines. Blank rates indicate missing data or an undefined calculation."],
        32, ("BN",))
    merges.set("count", str(len(merges)))
    root.find(s + "dimension").set("ref", f"A1:N{end}")
    for rule, rng in zip(root.findall(s + "conditionalFormatting"), (f"C16:C{me}", f"C{ts}:C{te}")):
        rule.set("sqref", rng)
    root.find(s + "pageSetup").attrib.update(paperSize="8", orientation="portrait",
                                            fitToWidth="1", fitToHeight="1" if end <= 104 else "0")
    add(root, s + "drawing", {"{" + _REPORT_REL + "}id": "rId1"})
    drawing = _report_xml.fromstring(layout["drawing.xml"])
    for i, anchor in enumerate(drawing):
        for part in ("from", "to"):
            pos = anchor.find(f"{{*}}{part}/{{*}}row")
            pos.text = str(int(pos.text) + te - 31 + (extra if i == 2 or part == "to" else 0))
    return _report_bytes(root), _report_bytes(drawing), ts, end


def _report_relationships(entries):
    root = _report_xml.Element("Relationships", xmlns=_REPORT_XMLNS + "relationships")
    for i, (kind, part) in enumerate(entries, 1):
        _report_xml.SubElement(root, "Relationship", Id=f"rId{i}", Type=f"{_REPORT_REL}/{kind}", Target=part)
    return _report_bytes(root)


def _report_workbook(items, stamp):
    """One in-memory OOXML package. Each worksheet has its own charts and caches."""
    if not items:
        raise _OEEReportIssue("Nema podataka za izvoz.")
    for item in items:
        _report_authorize(item["metric"])
    with _ReportZip(BytesIO(base64.b64decode(_REPORT_LAYOUT))) as archive:
        layout = {key: archive.read(key) for key in archive.namelist()}
    add = _report_xml.SubElement
    book = _report_xml.Element("workbook", {"xmlns": _REPORT_SS[1:-1], "xmlns:r": _REPORT_REL})
    add(add(book, "bookViews"), "workbookView", activeTab="0")
    sheets, defined = add(book, "sheets"), add(book, "definedNames")
    add(book, "calcPr", calcId="191029", calcMode="autoNoTable", fullCalcOnLoad="1",
        iterate="1", iterateCount="100", iterateDelta="0.001")
    types = _report_xml.Element("Types", xmlns=_REPORT_XMLNS + "content-types")
    add(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    add(types, "Default", Extension="xml", ContentType="application/xml")
    links, used = [], set()
    buffer = BytesIO()
    with _ReportZip(buffer, "w", compression=_REPORT_DEFLATE) as out:
        def write(part, kind, data):
            out.writestr("xl/" + part, data)
            add(types, "Override", PartName="/xl/" + part,
                ContentType="application/vnd.openxmlformats-officedocument." + kind + "+xml")

        out.writestr("_rels/.rels", _report_relationships([("officeDocument", "xl/workbook.xml")]))
        write("styles.xml", "spreadsheetml.styles", layout["styles.xml"])
        write("theme/theme1.xml", "theme", layout["theme.xml"])
        for i, item in enumerate(items, 1):
            name = _report_sheet_name(item, used)
            add(sheets, "sheet", {"name": name, "sheetId": str(i), "r:id": f"rId{i}"})
            sheet, drawing, time_first, end = _report_sheet(layout, item, stamp)
            area = add(defined, "definedName", name="_xlnm.Print_Area", localSheetId=str(i - 1))
            area.text = "'%s'!$A$1:$N$%d" % (name.replace("'", "''"), end)
            path = f"worksheets/sheet{i}.xml"
            links.append(("worksheet", path))
            write(path, "spreadsheetml.worksheet", sheet)
            write(f"drawings/drawing{i}.xml", "drawing", drawing)
            out.writestr(f"xl/worksheets/_rels/sheet{i}.xml.rels",
                         _report_relationships([("drawing", f"../drawings/drawing{i}.xml")]))
            charts = []
            for j, first in enumerate((16, time_first, time_first), 1):
                path = f"charts/chart{(i - 1) * 3 + j}.xml"
                charts.append(("chart", "../" + path))
                write(path, "drawingml.chart", _report_chart(layout, j, item, name, first))
            out.writestr(f"xl/drawings/_rels/drawing{i}.xml.rels", _report_relationships(charts))
        links.extend([("styles", "styles.xml"), ("theme", "theme/theme1.xml")])
        write("workbook.xml", "spreadsheetml.sheet.main", _report_bytes(book))
        out.writestr("xl/_rels/workbook.xml.rels", _report_relationships(links))
        out.writestr("[Content_Types].xml", _report_bytes(types))
    return buffer.getvalue()


def _report_pick_period(kind, today):
    if kind == "Daily":
        selected = st.date_input("Datum proizvodnje", value=today, key="oee_report_day", format="DD.MM.YYYY")
    else:
        yearly = kind == "Yearly"
        left, right = (st, None) if yearly else st.columns(2)
        current = today.isocalendar()[0] if kind == "Weekly" else today.year
        year = int(left.number_input("ISO godina" if kind == "Weekly" else "Godina",
                                     min_value=1900, max_value=2200, value=current, step=1,
                                     key="oee_report_year_" + kind))
        if kind == "Weekly":
            max_cw = date(year, 12, 28).isocalendar()[1]
            week = right.selectbox("Kalendarska nedelja", list(range(1, max_cw + 1)),
                                   index=min(today.isocalendar()[1], max_cw) - 1,
                                   format_func=lambda w: f"CW{w:02d}", key=f"oee_report_cw_{year}")
            selected = date.fromisocalendar(year, week, 1)
        elif kind == "Monthly":
            months = ("Januar", "Februar", "Mart", "April", "Maj", "Jun",
                      "Jul", "Avgust", "Septembar", "Oktobar", "Novembar", "Decembar")
            month = right.selectbox("Mesec", list(range(1, 13)), index=today.month - 1,
                                    format_func=lambda m: months[m - 1], key="oee_report_month")
            selected = date(year, month, 1)
        else:
            selected = date(year, 1, 1)
    return _report_period(kind, selected) if selected else None


def render_oee_report_generator(master):
    st.subheader("📥 Report Generator")
    st.caption("Excel izveštaj za izabrani projekat. Svaki proces dobija zaseban list sa tabelama, grafikonima i uzrocima gubitaka.")
    authorized_plan = can_see_iwon()
    options = [key for key in _REPORT_METRICS if authorized_plan or key != _REPORT_IWON]
    if st.session_state.get("oee_report_metric") not in options:
        st.session_state.pop("oee_report_metric", None)
    left, middle, right = st.columns(3)
    projects = sorted(master["Project"].unique().tolist(), key=str.casefold)
    project = left.selectbox("Projekat", projects, key="oee_report_project")
    metric = middle.selectbox("Vrsta OEE", options, format_func=_REPORT_METRICS.get, key="oee_report_metric")
    kind = right.selectbox("Period", list(_REPORT_PERIODS), index=1,
                           format_func=_REPORT_PERIODS.get, key="oee_report_kind")
    period = _report_pick_period(kind, _now_local().date())
    if not period:
        st.session_state.pop(_REPORT_KEY, None)
        st.info("Izaberi datum proizvodnje.")
        return
    granularity = {"day": "po danima", "week": "po nedeljama unutar meseca", "month": "po mesecima"}
    detail = granularity[period["unit"]] if kind != "Daily" else "za izabrani dan"
    st.caption(f"{period['start']:%d.%m.%Y} – {period['end']:%d.%m.%Y}   ·   Pregled {detail}.")
    if metric == _REPORT_IWON:
        st.info("IWON je sačuvani nedeljni plan. Dnevni prikaz koristi plan iste nedelje. "
                "Mesečni i godišnji obračun koristi nedelje ponderisane stvarnim podacima. "
                "Smene, količine i gubici prikazuju ostvarenje.")
    with st.expander("Filteri i referentni OEE"):
        left, right = st.columns(2)
        project_master = master.loc[master["Project"] == project]
        processes = sorted(project_master["Process"].unique().tolist(), key=str.casefold)
        process = left.selectbox("Proces", [""] + processes, format_func=lambda x: x or "Svi procesi",
                                 key=f"oee_report_proc_{project}") or None
        machine = None
        if process:
            machines = project_master.loc[project_master["Process"] == process, "Machine"]
            machine = right.selectbox("Mašina", [""] + sorted(machines.unique().tolist(), key=str.casefold),
                                      format_func=lambda x: x or "Sve mašine",
                                      key=f"oee_report_mach_{project}_{process}") or None
        else:
            right.caption("Za izbor pojedinačne mašine prvo odaberi proces.")
        reference = float(st.number_input("Referentni OEE (%)", min_value=0.0, max_value=100.0,
                                          value=float(OEE_REFERENCE), step=0.5, key="oee_report_reference",
                                          help="Linija poređenja u izveštaju. Target pcs. za obračun učinka važi prema datumu proizvodnje."))

    st.button("Proveri kompletnost unosa", on_click=_ops_open_check, key="ops_from_report",
              args=(period["start"], period["end"], project, process, machine))
    key = (_session_user().get("username"), project, process, machine, metric,
           kind, period["start"], period["end"], reference)
    if st.session_state.get(_REPORT_KEY, {}).get("key") != key:
        st.session_state.pop(_REPORT_KEY, None)
    if st.button("Generiši Excel izveštaj", type="primary", key="oee_generate_report"):
        st.session_state.pop(_REPORT_KEY, None)
        try:
            with st.spinner("Učitavam sveže podatke i pripremam Excel…"):
                items, stamp, warnings, tab = _report_fetch(project, period, metric, reference, process, machine)
                data = _report_workbook(items, stamp)
                parts = ["OEE", project, process, machine, _REPORT_METRICS[metric], kind, period["label"]]
                filename = "_".join(re.sub(r"[^\w.-]+", "_", part)[:32] for part in parts if part) + ".xlsx"
                preview = []
                for item in items:
                    value = item["summary"][0]
                    preview.append({"Proces": item["process"], "Status": item["status"],
                                    "IWON plan" if metric == _REPORT_IWON else "OEE":
                                        "—" if value is None else f"{value:.1%}",
                                    "Smene": item["summary"][4], "OK": item["summary"][8],
                                    "RW":item["split"][2], "Scrap":item["split"][3],
                                    "Stari NOK bez podele":item["split"][4],"Fizički komadi":item["split"][5],
                                    "Prolazi":item["split"][6], "Broj unosa": item["summary"][-1]})
                st.session_state[_REPORT_KEY] = dict(key=key, data=data, filename=filename, preview=preview,
                                                     warnings=warnings, stamp=stamp, tab=tab)
        except (_OEEReportIssue, _OpsError) as exc:
            st.warning(str(exc))
        except Exception as exc:
            st.error(f"Izveštaj nije generisan ({type(exc).__name__}). Proveri pristup izvornim tabovima i pokušaj ponovo.")
    ready = st.session_state.get(_REPORT_KEY)
    if ready and ready["key"] == key:
        try:
            _report_authorize(metric)
        except _OEEReportIssue as exc:
            st.session_state.pop(_REPORT_KEY, None)
            st.warning(str(exc))
            return
        count = sum(x["Broj unosa"] for x in ready["preview"])
        st.success(f"Spremno za preuzimanje   ·   Listova {len(ready['preview'])}   ·   "
                   f"Unosa {count}   ·   {ready['tab']}   ·   {ready['stamp']:%d.%m.%Y. %H:%M:%S}")
        for warning in ready["warnings"]:
            st.warning(warning)
        st.download_button("Preuzmi Excel (.xlsx)", data=ready["data"], file_name=ready["filename"],
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                           key="oee_report_download")
        st.dataframe(pd.DataFrame(ready["preview"]), use_container_width=True, hide_index=True)
        st.caption("Za unose sačuvane nakon prikazanog vremena ponovo generiši izveštaj.")






# ========= v12. Production-date machine register and daily confirmations =========
# The legacy master and production rows are never rewritten by migration, planning
# or transfers. All operational changes are append-only, in the existing OEE book.
import threading as _ops_threading
from bisect import bisect_right as _ops_right
from collections import defaultdict as _ops_groups
import json as _ops_json

_OP_REG = "MACHINE_REGISTER"
_OP_HIST = "MACHINE_HISTORY"
_OP_DAY = "DAILY_MACHINE_STATUS"
_OP_LOG = "OEE_AUDIT_LOG"
_OP_TABLES = {
    _OP_REG: ["Machine_ID", "Initial_Name", "Initial_Project", "Initial_Process", "Created_At", "Created_By"],
    _OP_HIST: ["Machine_ID", "Valid_From", "Project", "Process", "Machine", "CT_s", "Target_Per_Shift",
               "Shift_Min", "Active", "Source", "Changed_At", "Changed_By", "Revision"],
    _OP_DAY: ["Production_Date", "Machine_ID", "Project", "Process", "Machine", "Running",
              "Changed_At", "Changed_By", "Revision"],
    _OP_LOG: ["Timestamp", "User", "Action", "Effective_Date", "Machine_ID", "Project", "Process",
              "Machine", "Before", "After", "Revision"],
}
_OP_MASTER = ["Project", "Process", "Machine", "CT", "Target", "Active", "1 shift"]
_OP_NAMES = ["Project", "Process", "Machine"]
_OP_SEED = date(1900, 1, 1)
_OP_PLAN = "Daily Machine Selection"
_OP_CHECK = "Data Completeness"
_OP_DONE, _OP_MISSING, _OP_OFF, _OP_UNKNOWN = "Uneto", "Nedostaje", "Nije radila", "Nepotvrđeno"
_OP_MARKS = {_OP_DONE: "🟢", _OP_MISSING: "🟠", _OP_OFF: "⚪", _OP_UNKNOWN: "🔵"}
_OP_RUN = {}


class _OpsError(ValueError):
    """Safe, actionable message for the operator."""


# v13.1: A:R retain v13 math. K = rejected cycles, L = all cycles.
# S = additional complete passes, T = final rejects. Old K is never guessed to be scrap.
def _rw_header(headers):
    aliases = {"projekat":"project","proces":"process","masina":"machine","maina":"machine",
               "ct":"cts","smena":"shift","createdby":"submittedby","unosnapravio":"submittedby",
               "unesenood":"submittedby","ukljuenesmene":"includedshifts","ukljucenesmene":"includedshifts"}
    for i,header in enumerate(headers[:20]):
        col = _norm_sheet_col(header)
        if aliases.get(col,col)!=_norm_sheet_col(OEE_INPUT_COLUMNS[i]):
            raise _OpsError(f"Proveri OEE_input, kolona {chr(65+i)} treba da bude {OEE_INPUT_COLUMNS[i]}. "
                            "Postojeći sadržaj nije prepisan.")


def _rw_range(ws):
    return "A:T" if getattr(ws,"col_count",20)>=20 else "A:R"


def _rw_int(value):
    if isinstance(value,bool) or not isinstance(value,(int,float,np.integer,np.floating)) or not math.isfinite(value) or value<0 or int(value)!=value:
        raise _OpsError("OK, RW i Scrap moraju biti nenegativni celi brojevi.")
    return int(value)


def _rw_pair(row, required=False):
    if len(row)<20 or (not str(row[18]).strip() and not str(row[19]).strip()):
        if required:
            raise _OpsError("Nedostaju RW i Scrap. Osveži unos smene.")
        return None
    try:
        rw,scrap = (_rw_int(float(str(x).replace(",","."))) for x in row[18:20])
        nok = float(str(row[10]).replace(",","."))
    except (TypeError,ValueError,OverflowError) as exc:
        raise _OpsError("Proveri RW i Scrap. Obe vrednosti moraju biti celi brojevi od nule naviše.") from exc
    if rw+scrap!=nok:
        raise _OpsError("Zbir RW i Scrap se razlikuje od broja NOK prolaza.")
    return rw,scrap


def _rw_numbers(row):
    if not row:
        return "—"
    pair = _rw_pair(row)
    if pair is None:
        return f"OK {row[9]} · stari NOK {row[10]} bez podele · prolaza {row[11]}"
    return f"OK {row[9]} · RW {pair[0]} · Scrap {pair[1]} · komada {int(float(row[9]))+pair[1]} · prolaza {row[11]}"


def _rw_frame(df):
    """Propagate the split without reclassifying any historical NOK or changing KPI denominators."""
    clean = {}
    missing = {}
    for col in ("RW","Scrap"):
        s = df[col] if col in df else pd.Series("",index=df.index,dtype=object)
        missing[col] = s.isna() | s.astype(str).str.strip().eq("")
        clean[col] = pd.to_numeric(s,errors="coerce")
    legacy = missing["RW"] & missing["Scrap"]
    rw,scrap = clean["RW"],clean["Scrap"]
    nok = pd.to_numeric(df["NOK pcs."],errors="coerce")
    invalid = ~legacy & (rw.isna() | scrap.isna() | (rw<0) | (scrap<0) |
              rw.mod(1).ne(0) | scrap.mod(1).ne(0) | (rw+scrap).ne(nok))
    if invalid.any():
        bad = ", ".join(str(int(i)+2) for i in df.index[invalid][:4] if isinstance(i,(int,np.integer)))
        raise _OpsError(f"Proveri RW i Scrap u OEE_input (red {bad}). Njihov zbir mora biti jednak NOK.")
    # Preserve blanks for positive legacy NOK counts. A zero NOK unambiguously means zero RW and scrap.
    legacy_unknown = legacy & nok.gt(0)
    df["RW"] = rw.mask(legacy & ~legacy_unknown,0)
    df["Scrap"] = scrap.mask(legacy & ~legacy_unknown,0)
    df["Legacy_NOK"] = nok.where(legacy_unknown,0)
    df["Physical_pcs"] = df["OK pcs."]+df["Scrap"]
    return df


def _rw_ole_parts(parts,total,runtime,people,pair,check_active):
    """Keep three-field v13 allocations readable. New operator splits carry RW and scrap too."""
    if not all(isinstance(r,(tuple,list)) and len(r) in (3,5) for r in parts):
        raise _OpsError("Proveri raspodelu prolaza po operaterima.")
    base = _ole_shares([x[:3] for x in parts],total,runtime,people,check_active)
    if pair is None:
        if any(len(x)>3 for x in parts):
            raise _OpsError("U OEE redu nedostaju sačuvani podaci za RW i Scrap.")
        return base
    rw,scrap = pair
    for dst,src in zip(base,parts):
        if len(src)==5:
            a,b = _rw_int(src[3]),_rw_int(src[4])
        elif len(parts)==1:
            a,b = rw,scrap
        elif not (rw or scrap):
            a,b = 0,0
        else:
            raise _OpsError("Raspodela RW i Scrap po operaterima nije uneta.")
        if a+b>dst[1]:
            raise _OpsError("RW i Scrap ne mogu biti veći od broja prolaza operatera.")
        dst.extend([a,b])
    if sum(x[3] for x in base)!=rw or sum(x[4] for x in base)!=scrap:
        raise _OpsError("Zbir RW i Scrap po operaterima mora odgovarati unosu mašine.")
    return base


def _rw_ole_payload(shift,parts):
    # Keep 'parts' backward compatible. All fields are written in the same production batch.
    return _ops_json_value({"shift":shift,"parts":[r[:3] for r in parts],
                            "rw_scrap":{r[0]:r[3:5] for r in parts if len(r)==5}})


def _rw_ole_totals(rows):
    if any(line.get("RW") is None or line.get("Scrap") is None for line in rows):
        return {"OK":None,"RW":None,"Scrap":None,"Fizički komadi":None}
    rw = sum(line["RW"] for line in rows)
    scrap = sum(line["Scrap"] for line in rows)
    qty = sum(line["Pieces"] for line in rows)
    return {"OK":qty-rw-scrap,"RW":rw,"Scrap":scrap,"Fizički komadi":qty-rw}


def _rw_ole_enrich(item,state):
    key = tuple(item[k] for k in ("Production_Date","Project","Process","Machine","Shift"))
    parts,rev,_ = state.ole_links.get(key,([],None,None))
    if rev==item["Revision"]:
        for part in parts:
            if len(part)==5 and part[0]==item["Operator_ID"] and part[1]==item["Pieces"]:
                item["RW"],item["Scrap"] = part[3:]
                return
    item["RW"] = item["Scrap"] = None


@st.cache_resource(show_spinner=False)
def _ops_lock():
    return _ops_threading.RLock()


def _ops_who():
    return str(_session_user().get("username") or get_current_oee_submitter()).strip()


def _ops_clock():
    return _now_local().isoformat(timespec="microseconds")


def _ops_day(value):
    if type(value) is date:
        return value
    if isinstance(value, (datetime, pd.Timestamp)) and not pd.isna(value):
        return value.date()
    if isinstance(value, (int, float, np.integer, np.floating)) and 1 <= value < 200000:
        return date(1899, 12, 30) + timedelta(days=int(value))
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        if re.fullmatch(r"\d{2}\.\d{2}\.\d{4}", str(value)):
            d = pd.to_datetime(value, format="%d.%m.%Y", errors="coerce")
        else:
            d = parse_date_value(value)
        if pd.isna(d):
            raise _OpsError("Neispravan datum u registru ili dnevnom izboru.")
        return pd.Timestamp(d).date()


def _ops_days(start, end):
    first, last = _ops_day(start), _ops_day(end)
    for offset in range((last - first).days + 1):
        yield first + timedelta(days=offset)


def _ops_num(x):
    try:
        x = float(str(x).strip().replace(",", "."))
    except (TypeError, ValueError):
        return 0.0
    return x if math.isfinite(x) else 0.0


def _ops_string(value):
    return "" if value is None else str(value).strip()


def _ops_key(row):
    return tuple(_ops_string(row[k]) for k in _OP_NAMES)


def _ops_norm(key):
    return tuple(v.casefold() for v in key)


def _ops_yes(value):
    return str(value).strip().upper() in {"1", "TRUE", "DA", "YES", "Y"}


def _ops_json_value(value):
    return _ops_json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _ops_batch_get(book, names):
    names = list(names)
    ranges = ["'" + name.replace("'", "''") + "'!A:" + chr(64 + len(_OP_TABLES[name])) for name in names]
    if hasattr(book, "values_batch_get"):
        blocks = book.values_batch_get(ranges, params={"valueRenderOption": "UNFORMATTED_VALUE"})["valueRanges"]
        if len(blocks) != len(names):
            raise _OpsError("Google Sheets nije vratio sve tražene tabove. Osveži podatke.")
        return {name: block.get("values", []) for name, block in zip(names, blocks)}
    return {name: book.worksheet(name).get(rng.split("!")[1], value_render_option="UNFORMATTED_VALUE")
            for name, rng in zip(names, ranges)}


def _ops_append(sheet_id, values):
    def cell(v):
        if isinstance(v, (float, int)) and not isinstance(v, bool):
            return {"userEnteredValue": {"numberValue": float(v)}}
        return {"userEnteredValue": {"stringValue": str(v if v is not None else "")}}
    return {"appendCells": {"sheetId": int(sheet_id), "fields": "userEnteredValue",
                            "rows": [{"values": [cell(x) for x in row]} for row in values]}}


def _ops_validate(tab, values):
    cols = _OP_PROC_HEADER if tab == _OP_PROC else _OP_TABLES[tab]
    if not values or list(values[0][:len(cols)]) != cols:
        raise _OpsError(f"{tab} ima neočekivano zaglavlje. Proveri nazive kolona. Podaci nisu promenjeni.")
    result = []
    for i, row in enumerate(values[1:], 2):
        if not any(_ops_string(x) for x in row):
            continue
        padded = list(row) + [""] * (len(cols) - len(row))
        if not _ops_string(padded[0]) or not _ops_string(padded[len(cols)-1]):
            raise _OpsError(f"{tab}, red {i} — nepotpun zapis. Proveri identifikator i reviziju.")
        result.append(dict(zip(cols, padded)))
    return result


def _ops_import(book, sheets):
    source = next((sheets[n] for n in OEE_MASTER_SHEET_NAMES if n in sheets), None)
    if source is None:
        raise _OpsError("Nedostaje MASTER_DATA za inicijalni prenos mašina.")
    raw = _worksheet_range_to_dataframe(source, "A:G")
    master, missing = normalise_oee_master(raw, include_inactive=True)
    if missing:
        raise _OpsError("Nedostaju kolone u MASTER_DATA — " + ", ".join(missing))
    # Read original numeric cells: some legacy files use a decimal comma.
    numeric = {"CT": ("ct", "ct_s", "ct sec", "ct_sec"), "Target": ("target",),
               "1 shift": ("1 shift", "shift_min", "shift min", "shift")}
    cells = clean_columns(raw)
    for target, names in numeric.items():
        col = next((k for k in cells if k.lower() in names), None)
        if col is not None:
            master[target] = cells.loc[master.index, col].map(_ops_num)
    now, who, rev = _ops_clock(), _ops_who(), uuid.uuid4().hex
    seen, reg, hist = {}, [], []
    for m in master.to_dict("records"):
        key = _ops_key(m)
        signature = (m["CT"], m["Target"], m["1 shift"], _ops_yes(m["Active"]))
        if _ops_norm(key) in seen:
            if seen[_ops_norm(key)] != signature:
                raise _OpsError("Različiti parametri za istu mašinu u MASTER_DATA — " + " / ".join(key))
            continue
        seen[_ops_norm(key)] = signature
        mid = "M-" + uuid.uuid4().hex[:14].upper()
        reg.append([mid, key[2], key[0], key[1], now, who])
        hist.append([mid, _OP_SEED.isoformat(), *key, *signature[:3], "YES" if signature[3] else "NO",
                     "MASTER_DATA", now, who, rev])
    return {_OP_REG: reg, _OP_HIST: hist,
            _OP_LOG: [[now, who, "IMPORT", now[:10], "", "", "", "", "MASTER_DATA", f"{len(reg)} mašina", rev]]}


@st.cache_resource(ttl=1800, show_spinner=False)
def _ops_tabs():
    """One atomic bootstrap. No additive migration on subsequent app restarts."""
    with fresh_reads():
        book = get_spreadsheet(OEE_SHEET_ID)
        existing = {w.title: w for w in book.worksheets()}
        have = [tab for tab in _OP_TABLES if tab in existing]
        if have and len(have) != len(_OP_TABLES):
            # Never resurrect missing selections or erase an existing history.
            raise _OpsError("Nepotpun skup tabova OEE v12. Proveri " +
                            ", ".join(t for t in _OP_TABLES if t not in have) + ". Postojeći podaci su sačuvani.")
        if have:
            with fresh_reads():
                header = existing[_OP_LOG].get("A1:K1")
            _ops_validate(_OP_LOG, header[:1])
            return {n: int(existing[n].id) for n in have}
        seed = _ops_import(book, existing)
        used = {int(w.id) for w in existing.values()}
        ids, requests = {}, []
        for tab, header in _OP_TABLES.items():
            sid = uuid.uuid4().int % 2000000000 + 1
            while sid in used:
                sid = uuid.uuid4().int % 2000000000 + 1
            used.add(sid)
            ids[tab] = sid
            rows = [header] + seed.get(tab, [])
            requests.append({"addSheet": {"properties": {"sheetId": sid, "title": tab,
                             "gridProperties": {"rowCount": max(1000, len(rows) + 50),
                                                "columnCount": len(header), "frozenRowCount": 1}}}})
            requests.append(_ops_append(sid, rows))
        try:
            book.batch_update({"requests": requests})
        except Exception:
            # Another process may have won the race or the HTTP reply was lost.
            found = {w.title: int(w.id) for w in book.worksheets() if w.title in _OP_TABLES}
            if len(found) != len(_OP_TABLES):
                raise _OpsError("Priprema OEE tabova nije uspela. Proveri da nalog aplikacije može da dodaje tabove u OEE dokumentu.")
            return found
        clear_google_sheets_read_cache()
        return ids


class _OpsState:
    """Effective intervals are [valid_from, next_valid_from). The last correction
    at a given date wins. Old revisions and the originally recorded data stay intact.
    """
    def __init__(self, tables):
        self.ole_policy = _ole_policy(tables.get(_OP_LOG,[]))
        self.ole_links = _ole_links(tables.get(_OP_LOG,[]))
        self.register = {}
        self.versions, self.starts, self.daily, self.by_key = {}, {}, {}, {}
        self.catalog_cache = {}
        for row in tables[_OP_REG]:
            mid = row["Machine_ID"]
            if mid in self.register:
                raise _OpsError(f"Dupli Machine ID u registru — {mid}.")
            self.register[mid] = row
        revisions = _ops_groups(dict)
        for row in tables[_OP_HIST]:
            mid, first = row["Machine_ID"], _ops_day(row["Valid_From"])
            if mid not in self.register or not all(_ops_key(row)):
                raise _OpsError(f"Nepoznat ID ili nepotpuna istorija mašine {mid}.")
            if str(row["Active"]).upper() not in ("YES", "NO"):
                raise _OpsError(f"Proveri Active u MACHINE_HISTORY za {mid}.")
            revisions[mid][first] = dict(Machine_ID=mid, Project=row["Project"], Process=row["Process"],
                Machine=row["Machine"], CT=_ops_num(row["CT_s"]), Target=_ops_num(row["Target_Per_Shift"]),
                Active=row["Active"], From=first, Source=row["Source"], Revision=row["Revision"],
                User=row["Changed_By"], Saved=row["Changed_At"], **{"1 shift": _ops_num(row["Shift_Min"])})
        if set(self.register) != set(revisions):
            raise _OpsError("Registru nedostaje istorija. Proveri MACHINE_HISTORY.")
        ranges = _ops_groups(list)
        for mid, mapped in revisions.items():
            days = sorted(mapped)
            self.starts[mid] = days
            self.versions[mid] = [mapped[d] for d in days]
            for idx, v in enumerate(self.versions[mid]):
                v["To"] = days[idx + 1] - timedelta(days=1) if idx + 1 < len(days) else date.max
                ranges[_ops_norm(_ops_key(v))].append((v["From"], v["To"], mid))
        for key, intervals in ranges.items():
            ordered = sorted(intervals)
            if any(prev[1] >= nxt[0] for prev, nxt in zip(ordered, ordered[1:])):
                raise _OpsError("Preklapanje mašina za isti projekat i proces — " + " / ".join(key))
        for row in tables[_OP_DAY]:
            mid, day = row["Machine_ID"], _ops_day(row["Production_Date"])
            if mid not in self.register or row["Running"] not in ("YES", "NO"):
                raise _OpsError("Neispravan ID ili status u DAILY_MACHINE_STATUS.")
            self.daily[(day, mid)] = row
            self.by_key[(day, *_ops_key(row))] = row
        self.dates = {day for day, _ in self.daily}

    def version(self, mid, day):
        i = _ops_right(self.starts.get(mid, []), day) - 1
        return self.versions[mid][i] if i >= 0 else None

    def catalog(self, day):
        if day not in self.catalog_cache:
            mapping = {}
            for mid in self.versions:
                v = self.version(mid, day)
                if v is not None:
                    mapping[_ops_key(v)] = v
            self.catalog_cache[day] = mapping
        return self.catalog_cache[day]

    def machine_status(self, day, key, v=None):
        if v is None:
            v = self.catalog(day).get(key)
        # A saved choice follows the physical machine across changes to its name or assignment.
        saved = self.daily.get((day, v["Machine_ID"])) if v else self.by_key.get((day, *key))
        return saved["Running"] if saved else None

    def master(self, first=None, last=None, include_inactive=False):
        result = {}
        for versions in self.versions.values():
            for v in versions:
                if first and v["To"] < first or last and v["From"] > last:
                    continue
                if _ops_yes(v["Active"]) or include_inactive:
                    result[_ops_key(v)] = v
        return pd.DataFrame(list(result.values()), columns=_OP_MASTER + ["Machine_ID", "From", "To"])

    def token(self, day, project, process):
        token = []
        for key, row in self.catalog(day).items():
            if key[:2] == (project, process) and _ops_yes(row["Active"]):
                saved = self.daily.get((day, row["Machine_ID"]), {})
                token.append((row["Machine_ID"], row["Revision"], saved.get("Revision"), saved.get("Running")))
        return tuple(sorted(token))


def _ops_read_tables(audit=False):
    _ops_tabs()
    names = list(_OP_TABLES)
    with fresh_reads():
        values = _ops_batch_get(get_spreadsheet(OEE_SHEET_ID), names)
    return {n: _ops_validate(n, values[n]) for n in names}


@st.cache_data(ttl=25, show_spinner=False)
def _ops_snapshot():
    return _ops_read_tables()


def _ops_state(live=False):
    if live or "state" not in _OP_RUN:
        _OP_RUN["state"] = _OpsState(_ops_read_tables() if live else _ops_snapshot())
    return _OP_RUN["state"]


def _ops_invalidate(only_production=False):
    if not only_production:
        _OP_RUN.clear()
        _ops_snapshot.clear()
        _ops_process_snapshot.clear()
        load_oee_master.clear()
    _ops_day_records.clear()
    load_oee_input.clear()
    cached_management_summary.clear()
    clear_google_sheets_read_cache()
    st.session_state.pop(_REPORT_KEY, None)


def _ops_commit(changes, prefix=()):
    ids = _ops_tabs()
    requests = list(prefix) + [_ops_append(ids[t], rows) for t, rows in changes.items() if rows]
    if not requests:
        return
    try:
        with fresh_reads():
            get_spreadsheet(OEE_SHEET_ID).batch_update({"requests": requests})
    finally:
        _ops_invalidate()


def _ops_raw():
    with fresh_reads():
        ws, tab = open_first_existing_worksheet(get_client(), OEE_SHEET_ID, OEE_INPUT_SHEET_NAMES)
        raw = _worksheet_range_to_dataframe(ws, _rw_range(ws))
    if raw.empty and not len(raw.columns):
        return pd.DataFrame(columns=OEE_INPUT_COLUMNS), tab
    return raw, tab


def _ops_canonical(raw):
    if raw.empty and not len(raw.columns):
        return pd.DataFrame(columns=OEE_INPUT_COLUMNS)
    df, missing = _oee_input_columns(raw)
    if missing or not df.columns.is_unique:
        raise _OpsError("Proveri kolone u OEE_input — " + (", ".join(missing) if missing else "dupla zaglavlja"))
    for key in _OP_NAMES:
        df[key] = df[key].fillna("").astype(str).str.strip()
    return df


def _ops_project_rows(raw, state):
    """Common filter for production reads, reports, rankings and IWON actuals.
    No confirmation yet -> keep real legacy data. A confirmed NO excludes even
    previously entered shifts. Imported CT/target are never imposed on old records.
    """
    df = _ops_canonical(raw)
    if df.empty:
        return df
    days = parse_oee_date_series(df["Datum"])
    keep, changed = [], []
    for i, d, p, q, m in zip(df.index, days, df["Project"], df["Process"], df["Machine"]):
        if pd.isna(d):
            keep.append(i)  # report validation can identify the source row
            continue
        day, key = d.date(), (p, q, m)
        v = state.catalog(day).get(key)
        if state.machine_status(day, key, v) == "NO":
            continue
        keep.append(i)
        if v and v["Source"] == "ADMIN" and _ops_yes(v["Active"]):
            changed.append((i, v["CT"], v["Target"], v["1 shift"]))
    df = df.loc[keep].copy()
    if changed:
        overrides = pd.DataFrame(changed, columns=["i", "ct", "target", "minutes"]).set_index("i")
        idx = overrides.index
        counts = pd.to_numeric(df.loc[idx, "Number of shifts"], errors="coerce")
        for col, series in (("CT_s", overrides["ct"]), ("Target pcs.", counts * overrides["target"]),
                            ("Open time", counts * overrides["minutes"])):
            df[col] = df[col].astype(object)
            df.loc[idx, col] = series
    return df


def _ops_records(live=False):
    state = _ops_state(live)
    raw, _ = _ops_raw()
    data = _ops_project_rows(raw, state)
    prepared, missing = prepare_oee_input_data(data)
    if missing:
        raise _OpsError("Proveri zaglavlje OEE_input.")
    return prepared if not prepared.empty else _ops_empty()


def _ops_empty():
    return pd.DataFrame({c: pd.Series(dtype="datetime64[ns]" if c == "Datum" else "object")
                         for c in OEE_INPUT_COLUMNS + ["Godina", "Week", "Calendar_Year", "Mesec", "Week_Start"]})



def _ops_versions_token(state, mid):
    return tuple((v["From"], v["Revision"]) for v in state.versions.get(mid, []))


def _ops_existing_rows(raw, key, start, end):
    df = _ops_canonical(raw)
    for c, val in zip(_OP_NAMES, key):
        df = df.loc[df[c].eq(val)]
    if df.empty:
        return df
    dates = parse_oee_date_series(df["Datum"])
    if dates.isna().any():
        numbers = ", ".join(str(j+2) for j in df.index[dates.isna()][:5])
        raise _OpsError(f"OEE_input ima nevažeći datum. Proveri redove {numbers}.")
    return df.loc[(dates.dt.date >= start) & (dates.dt.date <= end)].copy()


def _ops_stage_machine(tables, raw, mid, expected, day, key, ct, target, minutes, active,
                       confirmed=False, revision=None):
    """Prepare a history change in private staging tables. Only the caller commits it."""
    key = tuple(_ops_string(s) for s in key)
    ct, target, minutes = _ops_validate_terms(day, key, ct, target, minutes)
    state = _OpsState(tables)
    if mid and (mid not in state.register or _ops_versions_token(state, mid) != expected):
        raise _OpsError("Istorija je u međuvremenu izmenjena. Osveži stranicu i proveri datume.")
    new = mid is None
    mid = mid or ("M-" + uuid.uuid4().hex[:14].upper())
    old = state.version(mid, day)
    if not new and old is None:
        raise _OpsError("Datum prethodi prvom datumu važenja ove mašine.")
    if old and not confirmed:
        raise _OpsError("Potvrdi datum i novu verziju parametara.")
    now, who, rev = _ops_clock(), _ops_who(), revision or uuid.uuid4().hex
    changes = {}
    if new:
        changes[_OP_REG] = [[mid, key[2], key[0], key[1], now, who]]
    changes[_OP_HIST] = [[mid, day.isoformat(), *key, ct, target, minutes, "YES" if active else "NO",
                          "ADMIN", now, who, rev]]
    # Test prospective intervals, including scheduled versions beyond today.
    for tab, values in changes.items():
        tables[tab].extend(dict(zip(_OP_TABLES[tab], row)) for row in values)
    proposed = _OpsState(tables)
    after = proposed.version(mid, day)
    if old and all(old[k] == after[k] for k in _OP_MASTER) and old["Source"] == "ADMIN":
        raise _OpsError("Isti parametri već važe za taj datum.")
    end = after["To"]
    if old and (_ops_key(old) != key or not active):
        existing = _ops_existing_rows(raw, _ops_key(old), day, end)
        if not existing.empty:
            first = parse_oee_date_series(existing["Datum"]).min().date()
            raise _OpsError(f"Za stari raspored postoji {len(existing)} zapisa od {first:%d.%m.%Y}. "
                            "Proveri datum prelaska. Već upisanu proizvodnju ne premeštamo niti brišemo automatski.")
    if new or (old and _ops_key(old) != key):
        # Avoid associating unrelated historical production with a newly registered asset.
        if not _ops_existing_rows(raw, key, day, end).empty:
            raise _OpsError("Za novi naziv i period već postoji proizvodnja. Proveri identitet mašine i datum prelaska.")
    elif active:
        current = _ops_existing_rows(raw, key, day, end)
        if not current.empty:
            planned = pd.to_numeric(current["Number of shifts"], errors="coerce") * minutes
            lost = sum(pd.to_numeric(current[k], errors="coerce") for k in ("Down time", "Organisational loss"))
            if (lost > planned + 1e-7).any():
                raise _OpsError("Novo trajanje smene je kraće od upisanih gubitaka. Proveri trajanje i datum.")
    action = "ADD" if new else ("TRANSFER" if _ops_key(old)[:2] != key[:2] else
             "RENAME" if _ops_key(old)[2] != key[2] else "DEACTIVATE" if not active else "PARAMETERS")
    changes[_OP_LOG] = [[now, who, action, day.isoformat(), mid, *key,
                         _ops_json_value(old or {}), _ops_json_value(after), rev]]
    return mid, changes


def _ops_change(mid, expected, day, key, ct, target, minutes, active, confirmed=False):
    if not can_edit_module("Administration"):
        raise _OpsError("Potrebna je dozvola za izmenu administracije.")
    with _ops_lock():
        tables = _ops_read_tables()
        raw, _ = _ops_raw()
        saved, changes = _ops_stage_machine(tables, raw, mid, expected, day, key, ct, target, minutes,
                                            active, confirmed=confirmed)
        _ops_commit(changes)
        if (changes.get(_OP_HIST) or changes.get(_OP_REG)) and any(r["Action"]=="OLE_ASSIGN" for r in tables[_OP_LOG]):
            _ole_after_change(_ops_state(live=True))
        return saved


def _ops_in_scope(state, day, project, process):
    return {key[2]: v for key, v in state.catalog(day).items()
            if key[:2] == (project, process) and _ops_yes(v["Active"])}


def _ops_recorded(raw, day, project, process):
    df = _ops_canonical(raw)
    df = df[df["Project"].eq(project) & df["Process"].eq(process)]
    if df.empty:
        return set()
    return set(df.loc[parse_oee_date_series(df["Datum"]).dt.date.eq(day), "Machine"])


@st.cache_data(ttl=25, show_spinner=False, max_entries=80)
def _ops_day_records(day, project, process):
    return _ops_recorded(_ops_raw()[0], day, project, process)


def _ops_daily_save(day, project, process, expected, selection, confirmed=False):
    if not can_edit_module("OEE"):
        raise _OpsError("Nemaš dozvolu za izbor mašina.")
    if day > _now_local().date():
        raise _OpsError("Proizvodnja za budući datum još ne može da se potvrdi.")
    with _ops_lock():
        state = _ops_state(live=True)
        machines = _ops_in_scope(state, day, project, process)
        if not machines or expected != state.token(day, project, process):
            raise _OpsError("Izbor ili spisak se promenio. Osveži podatke i proveri sačuvano stanje.")
        if not selection or not set(selection).issubset(machines) or any(type(x) is not bool for x in selection.values()):
            raise _OpsError("Spisak nije kompletan. Ponovo učitaj izbor.")
        previous = {m: state.machine_status(day, (project, process, m), v) for m, v in machines.items()}
        if set(selection) != set(machines) and (not confirmed or any(not previous[m] for m in selection)):
            raise _OpsError("Potvrdi ceo prvi izbor za taj dan.")
        changed = [m for m in selection if previous[m] != ("YES" if selection[m] else "NO")]
        if not changed:
            return 0
        if not confirmed:
            if any(previous[m] is not None for m in changed):
                raise _OpsError("Promena već potvrđenog izbora zahteva potvrdu Da ili Ne.")
            if any(not selection[m] for m in changed):
                recorded = _ops_recorded(_ops_raw()[0], day, project, process)
                if any(m in recorded and not selection[m] for m in changed):
                    raise _OpsError("Postoji unos za isključenu mašinu. Osveži spisak i potvrdi isključenje.")
        now, who, rev = _ops_clock(), _ops_who(), uuid.uuid4().hex
        entries, logs = [], []
        for m in changed:
            mid = machines[m]["Machine_ID"]
            status = "YES" if selection[m] else "NO"
            entries.append([day.isoformat(), mid, project, process, m, status, now, who, rev])
            logs.append([now, who, "DAILY", day.isoformat(), mid, project, process, m,
                         previous[m] or "UNCONFIRMED", status, rev])
        _ops_commit({_OP_DAY: entries, _OP_LOG: logs})
        if any(k[0]==day and k[1:3]==(project,process) for k in state.ole_links):
            _ole_after_change(_ops_state(live=True))
        # The normal post-save reload provides the independent check of the daily selection.
        st.session_state["ops_saved_day_expected"] = (
            day, project, process, rev, tuple((r[1], r[5]) for r in entries))
        return len(entries)


def _ops_guard_input(row, state=None):
    if not can_edit_module("OEE"):
        raise _OpsError("Nemaš dozvolu za unos.")
    state = state or _ops_state(live=True)
    if row[16] not in OEE_SHIFT_OPTIONS or row[8]!=1:
        raise _OpsError("Izaberi I, II ili III smenu.")
    day, key = _ops_day(row[0]), tuple(str(s).strip() for s in row[3:6])
    effective = state.catalog(day).get(key)
    if (day > _now_local().date() or not effective or not _ops_yes(effective["Active"])
            or state.machine_status(day, key, effective) != "YES"):
        raise _OpsError(f"{key[2]} nije uključena za {day:%d.%m.%Y}. Proveri dnevni izbor mašina.")
    n = _ops_num(row[8])
    if n <= 0 or min(effective["CT"], effective["1 shift"]) <= 0:
        raise _OpsError("Neispravan CT ili trajanje smene. Proveri registar mašina.")
    expected = (effective["CT"], n * effective["1 shift"], n * effective["Target"])
    if any(not math.isclose(float(x), y, abs_tol=1e-7) for x, y in zip((row[6], row[7], row[14]), expected)):
        raise _OpsError("Parametri za taj datum su izmenjeni. Učitaj ponovo formu pre upisa.")


def _ops_proof_key(day, project, process, machine, shift):
    return (_ops_who(), str(OEE_SHEET_ID), _ops_day(day), *(_ops_string(v) for v in
            (project, process, machine, shift)))


def _ops_value_key(row):
    return _ops_proof_key(row[0], *row[3:6], row[16] or "All shifts")


def _ops_proofs():
    return st.session_state.setdefault("ops_sheet_checks", {})


def _ops_receipt(key, ws, result, message, row_id=None, saved=None, expected=None, note=""):
    receipts = _ops_proofs()
    receipts.pop(key, None)
    receipts[key] = {
        "result": result, "message": message, "checked": _now_local().strftime("%d.%m.%Y. %H:%M:%S"),
        "tab": str(ws.title) if ws is not None else "", "gid": getattr(ws, "id", None),
        "row": row_id, "saved": tuple(saved) if saved is not None else None,
        "expected": tuple(expected) if expected is not None else None, "note": note,
    }
    while len(receipts) > 24:
        receipts.pop(next(iter(receipts)))
    return receipts[key]


def _ops_differences(saved, values):
    if not saved or len(values)!=20 or len(saved)!=20:
        return ["nedostaje red ili deo zapisa"]
    different = []
    for i, (stored, requested) in enumerate(zip(saved, values)):
        try:
            if i == 0:
                same = _ops_day(stored) == _ops_day(requested)
            elif i == 1 or 6 <= i <= 14 or i in (18,19):
                actual = float(str(stored).strip().replace(",", "."))
                # _safe_row serializes floats with six decimal places.
                wanted = round(float(requested), 6)
                same = math.isfinite(actual) and any(math.isclose(actual,v,abs_tol=1e-7,rel_tol=1e-12) for v in (wanted,float(requested)))
            else:
                same = _ops_string(stored) == _ops_string(requested)
        except (ValueError, TypeError, OverflowError):
            same = False
        if not same:
            different.append(OEE_INPUT_COLUMNS[i])
    return different


def _ops_show_receipt(key):
    receipt = _ops_proofs().get(key)
    if not receipt or key[:2] != (_ops_who(), str(OEE_SHEET_ID)):
        return
    _, _, day, project, process, machine, shift = key
    message, row_id = receipt["message"], receipt["row"]
    where = f"{receipt['tab']} · red {row_id}" if row_id else receipt["tab"]
    title = "  ·  ".join(x for x in (message, "Google Sheets", where, receipt["checked"]) if x)
    # A previously verified row must not appear to confirm a newly typed draft.
    if receipt.get("shown") and receipt["result"] in ("verified", "found"):
        st.caption("Poslednja provera u Google Sheets  ·  " + where + "  ·  " + receipt["checked"])
    elif receipt["result"] == "verified":
        st.success("✓ " + title)
    elif receipt["result"] == "found":
        st.info(title)
    else:
        st.warning(title)
    receipt["shown"] = True
    st.caption(f"{day:%d.%m.%Y} · {project} / {process} · {machine} · {shift}")
    saved = receipt["saved"]
    if saved:
        st.caption(f"U bazi   ·   {_rw_numbers(saved)}   ·   Zastoj {saved[12]} min   ·   "
                   f"Org. gubici {saved[13]} min   ·   Uneo {saved[15] or '—'}")
        gid = receipt["gid"]
        if (row_id and gid is not None and can_view_module("Administration")
                and re.fullmatch(r"[A-Za-z0-9_-]+", str(OEE_SHEET_ID)) and str(gid).isdigit()):
            url = f"https://docs.google.com/spreadsheets/d/{OEE_SHEET_ID}/edit#gid={int(gid)}&range=A{row_id}:T{row_id}"
            st.markdown(f"[Otvori red {row_id} u Google Sheets ↗]({url})")
    if receipt["note"]:
        st.warning(receipt["note"])


def _ops_coverage(rows, first, last, project=None, process=None, machine=None, state=None):
    """Completeness is a set of machine-dates. Multiple shifts count exactly once.
    Confirmed days including weekends count. Unconfirmed Sundays are not presumed workdays.
    """
    state = state or _ops_state()
    start, end = _ops_day(first), min(_ops_day(last), _now_local().date())
    if machine in ("ALL", "Sve", ""):
        machine = None

    def selected(key):
        return ((not project or key[0] == project) and (not process or key[1] == process)
                and (not machine or key[2] == machine))

    actual = _ops_groups(set)
    if rows is not None and not rows.empty:
        group = rows[["Datum"] + _OP_NAMES].drop_duplicates()
        for d, p, q, m in group.itertuples(index=False, name=None):
            if pd.isna(d):
                continue
            day, key = _ops_day(d), (str(p), str(q), str(m))
            if start <= day <= end and selected(key) and state.machine_status(day, key) != "NO":
                actual[day].add(key)
    detail, missing, unknown, full, due, dates_with_data = [], [], [], set(), set(), set()
    for day in _ops_days(start, end):
        pool = {k for k, v in state.catalog(day).items() if selected(k) and _ops_yes(v["Active"])}
        for key in sorted(pool | actual[day]):
            planned = state.machine_status(day, key)
            if planned == "NO":
                status = _OP_OFF
            elif key in actual[day]:
                status = _OP_DONE
                dates_with_data.add(day)
                due.add(day)
            elif planned == "YES":
                status = _OP_MISSING
                missing.append((day, *key))
                due.add(day)
            else:
                if day.weekday() == 6:
                    continue
                status = _OP_UNKNOWN
                unknown.append((day, *key))
            detail.append((day, *key, status))
    missing_days = sorted({item[0] for item in missing})
    full = due.difference(missing_days)
    complete = sum(line[-1] == _OP_DONE for line in detail)
    expected = complete + len(missing)
    return dict(detail=detail, missing=missing, unknown=unknown, days_entered=len(full), days_expected=len(due),
                machine_days_entered=complete, machine_days_expected=expected, missing_days=missing_days,
                last_day=max(dates_with_data, default=None), ratio=complete / expected if expected else None,
                off=sum(line[-1] == _OP_OFF for line in detail))


def _ops_missing_lines(cov):
    groups = _ops_groups(list)
    for day, project, process, machine in cov["missing"]:
        groups[(day, project, process)].append(machine)
    return [f"{d:%d.%m.%Y} · {p} / {q} — {', '.join(names)}"
            for (d, p, q), names in sorted(groups.items())]


def _ops_catalog_period(rows, start, end, state=None):
    state = state or _ops_state()
    master = state.master(_ops_day(start), _ops_day(end))
    parts = [master[_OP_NAMES]]
    if rows is not None and not rows.empty:
        parts.append(rows[_OP_NAMES].drop_duplicates())
    return pd.concat(parts, ignore_index=True).drop_duplicates().reset_index(drop=True)


def _ops_week_choices(frame):
    result = set()
    if frame is not None and not frame.empty:
        result.update((int(a), int(b)) for a, b in zip(frame["Godina"], frame["Week"]))
    today = _now_local().date()
    result.update(day.isocalendar()[:2] for day in _ops_state().dates if day <= today)
    # Include a completely missed week between saved weeks, and the current CW.
    result.add(today.isocalendar()[:2])
    if result:
        first = min(result)
        start = date.fromisocalendar(*first, 1)
        for i in range(0, (today - start).days + 1, 7):
            result.add((start + timedelta(days=i)).isocalendar()[:2])
    return sorted(result)


def _ops_open_check(start, end, project, process, machine):
    st.session_state["ops_link"] = (start, end, project, process, machine)
    st.session_state["ops_entry_view"] = "OEE"
    st.session_state["oee_page_selector"] = _OP_CHECK


def _ops_coverage_notice(rows, ctx, widget_id):
    if not ctx or ctx.get("start") is None or ctx.get("end") is None:
        return
    first, last = _ops_day(ctx["start"]), _ops_day(ctx["end"])
    project, process, machine = ctx.get("project"), ctx.get("process"), ctx.get("machine")
    cov = _ops_coverage(rows, first, last, project, process, machine)
    done, total = cov["machine_days_entered"], cov["machine_days_expected"]
    label = f"Uneto {done} od {total} očekivanih unosa" if total else "Nema potvrđenih mašina za rad"
    if cov["missing"]:
        messages = _ops_missing_lines(cov)
        count = len(cov["missing"])
        suffix = "unos" if count % 10 == 1 and count % 100 != 11 else "unosa"
        st.warning(f"DELIMIČNI PODACI · {label}. Nedostaje {count} {suffix}. "
                   "OEE obuhvata samo sačuvane zapise.")
        for message in messages[:7]:
            st.write(message)
        if len(messages) > 7:
            st.caption(f"Još {len(messages)-7} datuma u pregledu kompletnosti.")
    else:
        st.caption(label)
    if cov["unknown"]:
        days = sorted({d for d, *_ in cov["unknown"]})
        sample = ", ".join(d.strftime("%d.%m.") for d in days[:7])
        st.info(f"Dnevni izbor nije potvrđen za {len(cov['unknown'])} mašina-dana. "
                f"Proveri {sample}{' …' if len(days)>7 else ''}")
    st.button("📋 Pregled unosa i datuma", key="ops_link_" + widget_id,
              on_click=_ops_open_check, args=(first, last, project, process, machine))



def _ops_message(exc):
    if isinstance(exc, _OpsError):
        st.warning(str(exc))
    else:
        st.error(f"Proveri vezu sa Google Sheets i dozvole naloga aplikacije ({type(exc).__name__}). "
                 "Osveži podatke i proveri stanje pre ponovnog čuvanja.")


def _ops_reload():
    _ole_reports.clear()
    _ole_people.clear()
    _ops_invalidate()
    _ops_tabs.clear()
    for k in list(st.session_state):
        if str(k).startswith(("ops_pick_", "ops_pending", "ops_editor_", "ops_check_file")):
            st.session_state.pop(k, None)


def _ops_refresh_button(where):
    st.button("↻ Osveži iz baze", key="ops_reload_" + where, on_click=_ops_reload)


def _ops_clear_pending():
    for key in ("oee_pending_row", "oee_pending_alloc", "oee_existing_row", "oee_existing_snapshot", "ops_pending",
                "ops_pending_inline", "ops_input_key", "ops_input_terms"):
        st.session_state.pop(key, None)


def _ops_entry_switch(view):
    """Keep both tabs on the same production date, project and process."""
    _ops_clear_pending()
    st.session_state["ops_entry_view"] = view
    if view == "OEE Input":
        st.session_state["ops_entry_live"] = True


def _ops_jump(page, day, project, process, machine=None):
    # Both completeness links open the one top-level Unos page.
    st.session_state["ops_entry_link"] = (page, day, project, process, machine)
    _ops_entry_switch(page)


def _ops_options(field, options, key, parent=None, **kwargs):
    if st.session_state.get(key) not in options:
        st.session_state.pop(key, None)
    return (parent if parent is not None else st).selectbox(field, options, key=key, **kwargs)


def _ops_entry():
    """A single set of scope controls for both steps. No form exists without a saved YES."""
    if not can_edit_module("OEE"):
        raise _OpsError("Nemaš dozvolu za OEE unos.")
    session = st.session_state
    link = session.pop("ops_entry_link", None)
    if link:
        target_view, day, p, q, m = link
        session["oee_selected_date"], session["oee_project_selector"] = day, p
        session["ops_entry_process"] = q
        session["ops_entry_view"] = target_view
        if m:
            session["ops_grid_focus"] = m
    state = _ops_state(live=bool(session.pop("ops_entry_live", False) or link))
    a, b, c = st.columns([1, 1.25, 1.5])
    today = _now_local().date()
    day = a.date_input("Datum proizvodnje", max_value=today, format="DD.MM.YYYY",
                       key="oee_selected_date", **({} if "oee_selected_date" in session else {"value": today}))
    if not day or day > today:
        st.info("Izaberi današnji ili raniji datum proizvodnje.")
        return
    master = state.master(day, day)
    pairs = set(master[["Project", "Process"]].itertuples(index=False, name=None))
    # A newly configured process is visible before its first asset is assigned.
    # Entry rights always come exclusively from the dated machine register.
    try:
        pairs.update((r["Project"], r["Process"]) for r in _ops_process_snapshot() if r["Valid_From"] <= day)
    except Exception:
        st.warning("Dodatni spisak procesa je nedostupan. Prikazani su procesi sa registrovanim mašinama.")
    if not pairs:
        st.info("Za izabrani datum nema procesa. Proveri Administration → Projekti.")
        return
    p = _ops_options("Projekat", sorted({p for p, _ in pairs}, key=str.casefold), "oee_project_selector", b)
    choices = sorted((q for project, q in pairs if project == p), key=str.casefold)
    q = _ops_options("Proces", choices, "ops_entry_process", c)
    scope = (day, p, q)
    session["ops_entry_scope"] = scope
    machines = _ops_in_scope(state, day, p, q)
    names = sorted((name for name, v in machines.items()
                    if state.machine_status(day, (p, q, name), v) == "YES"), key=str.casefold)
    view = session.get("ops_entry_view",_OP_PLAN)
    if view == _OP_PLAN:
        _ops_daily_page(state,day,p,q)
        return
    if not names:
        st.info("Prvo otvori Aktivne mašine i potvrdi izbor za ovaj datum i proces.")
        return
    focus = session.get("ops_grid_focus")
    if focus in names:
        names = [focus]+[m for m in names if m!=focus]
    if session.get("oee_shift_selector") not in OEE_SHIFT_OPTIONS:
        session.pop("oee_shift_selector",None)
    shift = st.selectbox("Smena",OEE_SHIFT_OPTIONS,key="oee_shift_selector")
    _ole_grid(state,day,p,q,names,machines,shift)


def _ops_id(value):
    return hashlib.sha256(repr(value).encode("utf-8")).hexdigest()[:16]


def _ops_toggle(widget, scope, name, old):
    # Revert the checkbox until an explicit Da is received, even when a modal is dismissed.
    st.session_state[widget] = old
    st.session_state.pop("ops_pending_inline", None)
    st.session_state["ops_pending"] = (scope, name, not old)


def _ops_confirm_day(day, project, process, token, proposed, names, affected):
    st.session_state.pop("ops_pending_inline", None)

    def body():
        st.write(f"{day:%d.%m.%Y} · {project} / {process}")
        for m in names:
            st.write(("Uključi " if proposed[m] else "Isključi ") + m)
        st.write("Da li si siguran da želiš da sačuvaš ovaj izbor?")
        if affected:
            st.warning("Postoje unosi za " + ", ".join(sorted(affected)) +
                       ". Isključenje ih uklanja iz OEE i izveštaja za taj dan. Zapisi ostaju u bazi. "
                       "Ponovnim uključivanjem vraćaš ih u obračun.")
        a, b = st.columns(2)
        if a.button("Da", type="primary", key="ops_yes", use_container_width=True):
            try:
                _ops_daily_save(day, project, process, token, proposed, confirmed=True)
                st.session_state["ops_saved_day"] = f"Sačuvane promene za {day:%d.%m.%Y}."
                st.session_state.pop("ops_pending", None)
                st.session_state.pop("ops_pending_inline", None)
                st.rerun()
            except Exception as exc:
                _ops_message(exc)
        if b.button("Ne", key="ops_no", use_container_width=True):
            st.session_state.pop("ops_pending", None)
            st.session_state.pop("ops_pending_inline", None)
            st.rerun()
    dialog = getattr(st, "dialog", None) or getattr(st, "experimental_dialog", None)
    if dialog:
        dialog("Potvrda promene")(body)()
    else:
        st.session_state["ops_pending_inline"] = (day, project, process, token, proposed, names, affected)
        with st.container(border=True):
            st.subheader("Potvrda promene")
            body()


def _ops_daily_page(state, day, p, q):
    if not can_edit_module("OEE"):
        raise _OpsError("Nemaš dozvolu za izmenu dnevnog izbora.")
    if st.session_state.pop("ops_saved_day", None):
        expected = st.session_state.pop("ops_saved_day_expected", None)
        if expected:
            saved_day, project, process, revision, pairs = expected
            confirmed = bool(pairs) and all(
                (state.daily.get((saved_day, mid)) or {}).get("Revision") == revision
                and state.daily[(saved_day, mid)]["Running"] == status for mid, status in pairs)
            label = f"{saved_day:%d.%m.%Y} · {project} / {process}"
            if confirmed:
                st.success(f"✓ Google Sheets · Dnevni izbor je potvrđen · {label}")
            else:
                st.warning(f"Dnevni izbor nije potvrđen · {label}. Osveži iz baze i proveri spisak.")
    machines = _ops_in_scope(state, day, p, q)
    if not machines:
        st.info("Za izabrani datum i proces nema aktivnih mašina u registru. Dodaj ih u Administration → Mašine.")
        return
    names = sorted(machines, key=str.casefold)
    token = state.token(day, p, q)
    scope = _ops_id((_ops_who(), day, p, q, token))
    past = {m: state.machine_status(day, (p, q, m), machines[m]) for m in names}
    recorded = _ops_day_records(day, p, q)
    current = {m: (past[m] == "YES" if past[m] else m in recorded) for m in names}
    keys = {m: "ops_pick_" + scope + machines[m]["Machine_ID"] for m in names}
    unknown = [m for m in names if past[m] is None]
    if unknown:
        st.info("Označi mašine za ceo dan, uključujući planirane mašine bez proizvodnje. "
                "Sačuvaj izbor da otključaš „Unos“. Neoznačene mašine dobijaju status „Nije radila“. "
                "Stari unosi su unapred označeni.")
        left, middle, right = st.columns(3)
        if left.button("Označi sve", key="ops_all", use_container_width=True):
            for m in unknown:
                st.session_state[keys[m]] = True
        if middle.button("Ukloni oznake", key="ops_none", use_container_width=True):
            for m in unknown:
                st.session_state[keys[m]] = False
        if right.button("Kopiraj prethodni dan", key="ops_copy", use_container_width=True):
            yesterday = day - timedelta(days=1)
            previous = {m: state.machine_status(yesterday, (p, q, m)) for m in unknown}
            if not any(previous.values()):
                st.info("Prethodni dan nema potvrđen izbor za te mašine.")
            for m, status in previous.items():
                if status:
                    st.session_state[keys[m]] = status == "YES"
    else:
        if any(current.values()):
            st.caption("Izbor je sačuvan. Za unos proizvodnje otvori „Unos“. Za izmenu klikni na mašinu i potvrdi izbor.")
        else:
            st.info("Nijedna mašina nije radila. Unos je zaključan. Za uključivanje klikni na mašinu i potvrdi izbor.")
    chosen = {}
    with st.container(border=True):
        columns = st.columns(min(3, len(names)))
        for i, m in enumerate(names):
            k = keys[m]
            old = current[m]
            if k not in st.session_state:
                st.session_state[k] = old
            opts = {}
            if past[m]:
                opts.update(on_change=_ops_toggle, args=(k, scope, m, old))
            with columns[i % len(columns)]:
                chosen[m] = st.checkbox(m, key=k, **opts)
                text = ("🟢 Uneto" if m in recorded else "🟠 Potreban unos") if chosen[m] else "⚪ Nije radila"
                if not chosen[m] and m in recorded:
                    text = "⚪ Postoji sačuvan unos"
                st.caption(text + (" · nepotvrđeno" if not past[m] else ""))
    st.caption(f"Označeno {sum(chosen.values())} od {len(names)}   ·   {day:%d.%m.%Y}")
    request = st.session_state.pop("ops_pending", None)
    inline = st.session_state.pop("ops_pending_inline", None)
    if inline and inline[:4] == (day, p, q, token) and not request:
        _ops_confirm_day(*inline)
        return
    if request and request[0] != scope:
        st.warning("Dnevni izbor se promenio. Proveri trenutno stanje pa ponovi izmenu.")
        return
    if request and request[0] == scope:
        _, name, new_value = request
        # A change to one confirmed machine must not confirm new machines implicitly.
        proposed = {m: val for m, val in current.items() if past[m] is not None}
        proposed[name] = new_value
        _ops_confirm_day(day, p, q, token, proposed, [name],
                         {name} if not new_value and name in recorded else set())
        if not hasattr(st, "dialog") and not hasattr(st, "experimental_dialog"):
            return
    if unknown:
        if st.button("Sačuvaj dnevni izbor", type="primary", key="ops_save_day_" + scope):
            affected = {m for m in unknown if m in recorded and not chosen[m]}
            if affected or not any(chosen.values()):
                _ops_confirm_day(day, p, q, token, chosen, unknown, affected)
            else:
                _ops_daily_save(day, p, q, token, chosen)
                st.session_state["ops_saved_day"] = f"Izbor za {day:%d.%m.%Y} je sačuvan."
                st.rerun()
    left, right = st.columns(2)
    with left:
        _ops_refresh_button("day")
    right.button("Pregledaj kompletnost nedelje", key="ops_day_week", on_click=_ops_open_check,
                 args=(day - timedelta(days=day.weekday()), day + timedelta(days=6-day.weekday()), p, q, None))



def _ops_span(v):
    first = "Početno stanje" if v["From"] == _OP_SEED else v["From"].strftime("%d.%m.%Y")
    last = "Dalje" if v["To"] == date.max else v["To"].strftime("%d.%m.%Y")
    return {"Od": first, "Do": last, "Projekat": v["Project"], "Proces": v["Process"],
            "Mašina": v["Machine"], "CT (s)": v["CT"], "Target / smena": v["Target"],
            "Min / smena": v["1 shift"], "Aktivna": "Da" if _ops_yes(v["Active"]) else "Ne",
            "Izmenio": v["User"], "Sačuvano": str(v["Saved"])[:19].replace("T", " ")}


# Project/process defaults have their own dated history. A process may exist before
# the first machine is assigned. Never insert a fictitious machine into production.
_OP_PROC = "OEE_PROJECT_PROCESSES"
_OP_PROC_HEADER = ["Project", "Process", "Valid_From", "CT_s", "Target_Per_Shift", "Shift_Min",
                   "Changed_At", "Changed_By", "Revision"]
_PROC_CREATE = "Novi projekat"
_PROC_EXTEND = "Dodaj procese"
_PROC_EDIT = "Pregled i izmena"


def _ops_read_processes():
    """Optional for v12.0 databases. It is created atomically on the first project save."""
    with fresh_reads():
        book = get_spreadsheet(OEE_SHEET_ID)
        tabs = {w.title: w for w in book.worksheets()}
        sheet = tabs.get(_OP_PROC)
        ids = {int(w.id) for w in tabs.values()}
        if sheet is None:
            return None, ids, []
        values = sheet.get("A:I", value_render_option="UNFORMATTED_VALUE")
    records = _ops_validate(_OP_PROC, values)
    for i, rec in enumerate(records, 2):
        rec["Project"] = _ops_string(rec["Project"])
        rec["Process"] = _ops_string(rec["Process"])
        rec["Valid_From"] = _ops_day(rec["Valid_From"])
        terms = tuple(_ops_num(rec[k]) for k in ("CT_s", "Target_Per_Shift", "Shift_Min"))
        if not rec["Process"] or min(terms) <= 0 or terms[2] > 1440:
            raise _OpsError(f"Proveri proces i parametre u {_OP_PROC}, red {i}.")
        rec["terms"] = terms
    return int(sheet.id), ids, records


@st.cache_data(ttl=25, show_spinner=False)
def _ops_process_snapshot():
    return _ops_read_processes()[2]


def _ops_scopes(state, records, asof=None):
    """Include existing and historical v12 scopes, even without a default row."""
    entries = [(v["Project"], v["Process"], v["From"]) for vs in state.versions.values() for v in vs]
    entries += [(r["Project"], r["Process"], r["Valid_From"]) for r in records]
    result = {}
    for p, q, start in entries:
        if asof is None or start <= asof:
            result[(p, q)] = min(result.get((p, q), start), start)
    return result


def _ops_process_terms(state, records, pair, day):
    last = None
    for rec in records:
        if (rec["Project"], rec["Process"]) != pair or rec["Valid_From"] > day:
            continue
        if last is None or last["Valid_From"] <= rec["Valid_From"]:
            last = rec
    if last:
        return last["terms"], last
    # A mixed-CT process has no implicit common CT. Infer each field only if unanimous.
    machines = list(_ops_in_scope(state, day, *pair).values())
    def common(k):
        values = {v[k] for v in machines}
        return next(iter(values)) if len(values) == 1 and min(values) > 0 else None
    return tuple(common(k) for k in ("CT", "Target", "1 shift")), None


def _ops_scope_revision(state, records, pair):
    proc = [(x["Valid_From"], x["Revision"]) for x in records if (x["Project"], x["Process"]) == pair]
    machine = [(v["Machine_ID"], v["From"], v["To"], v["Revision"]) for versions in state.versions.values()
               for v in versions if _ops_key(v)[:2] == pair]
    return _ops_id((pair, proc, sorted(machine)))


def _ops_validate_terms(day, key, ct, target, minutes):
    if not isinstance(day, date) or day <= _OP_SEED:
        raise _OpsError("Izaberi datum od kada važe parametri.")
    if any(not x or len(x) > 120 or x[0] in "=+-@" or "|" in x or any(ord(c) < 32 for c in x) for x in key):
        raise _OpsError("Proveri nazive projekta, procesa i mašina. Popuni nazive običnim tekstom bez znaka |.")
    if len(key) == 3 and key[2].casefold() in ("global", "all", "sve"):
        raise _OpsError("Naziv mašine je rezervisan za zbirni pregled.")
    ct, target, minutes = map(_ops_num, (ct, target, minutes))
    if min(ct, target, minutes) <= 0 or minutes > 1440:
        raise _OpsError("CT, target i Open time moraju biti veći od nule. Najduže vreme smene je 1.440 min.")
    return ct, target, minutes


def _ops_project_commit(sheet_id, ids, rows, changes):
    """One Sheets batch for defaults + all machines + audit. Never retry an uncertain write."""
    requests = []
    if sheet_id is None:
        sheet_id = uuid.uuid4().int % 2000000000 + 1
        while sheet_id in ids:
            sheet_id = uuid.uuid4().int % 2000000000 + 1
        requests.append({"addSheet": {"properties": {"title": _OP_PROC, "sheetId": sheet_id,
                         "gridProperties": {"rowCount": max(1000, len(rows)+2),
                                            "columnCount": len(_OP_PROC_HEADER), "frozenRowCount": 1}}}})
        payload = [_OP_PROC_HEADER, *rows]
    else:
        payload = rows
    requests.append(_ops_append(sheet_id, payload))
    rev = rows[0][-1]
    try:
        _ops_commit(changes, prefix=requests)
        # Confirm the new revision, including the records needed by daily selection.
        saved = [r for r in _ops_read_processes()[2] if r["Revision"] == rev]
        expected = {(r[0], r[1], _ops_day(r[2]), tuple(r[3:6])) for r in rows}
        seen = {(r["Project"], r["Process"], r["Valid_From"], r["terms"]) for r in saved}
        if expected != seen or len(saved) != len(rows):
            raise _OpsError("Nepotpun upis parametara.")
        if changes.get(_OP_HIST):
            with fresh_reads():
                blocks = _ops_batch_get(get_spreadsheet(OEE_SHEET_ID), [_OP_REG, _OP_HIST])
            registered = {v["Machine_ID"] for v in _ops_validate(_OP_REG, blocks[_OP_REG])}
            seen_machines = {(v["Machine_ID"], _ops_day(v["Valid_From"]), *_ops_key(v),
                              *(_ops_num(v[x]) for x in ("CT_s", "Target_Per_Shift", "Shift_Min")), v["Active"])
                             for v in _ops_validate(_OP_HIST, blocks[_OP_HIST]) if v["Revision"] == rev}
            expected_machines = {(v[0], _ops_day(v[1]), *v[2:9]) for v in changes[_OP_HIST]}
            if seen_machines != expected_machines or not all(v[0] in registered for v in expected_machines):
                raise _OpsError("Nepotpun upis mašina.")
    except Exception as exc:
        raise _OpsError("Google Sheets nije potvrdio čuvanje projekta. Osveži podatke i proveri „Pregled i izmena“ "
                        "pre ponovnog pokušaja.") from exc


def _ops_save_project(mode, project, day, specs, expected=None, confirmed=False):
    """Validate the whole project before making any production change."""
    if not can_edit_module("Administration"):
        raise _OpsError("Potrebna je dozvola za izmenu administracije.")
    if mode not in (_PROC_CREATE, _PROC_EXTEND, _PROC_EDIT) or not specs:
        raise _OpsError("Dodaj najmanje jedan proces.")
    project = _ops_string(project)
    if mode == _PROC_EDIT and (len(specs) != 1 or not confirmed):
        raise _OpsError("Potvrdi datum i izmene procesa.")
    with _ops_lock():
        tables = _ops_read_tables()
        state = _OpsState(tables)
        sheet_id, ids, records = _ops_read_processes()
        scopes = _ops_scopes(state, records)
        known = {_ops_norm(pair) for pair in scopes}
        if mode == _PROC_CREATE:
            if any(p == project.casefold() for p, _ in known):
                raise _OpsError("Projekat već postoji. Izaberi „Dodaj procese“ ili „Pregled i izmena“.")
        elif not any(p == project for p, q in scopes):
            raise _OpsError("Izabrani projekat nije pronađen. Osveži spisak projekata.")
        if mode == _PROC_EXTEND and (not day or day < min(v for k, v in scopes.items() if k[0] == project)):
            raise _OpsError("Proces ne može početi pre prvog datuma projekta.")
        normalized, entered = [], set()
        for idx, spec in enumerate(specs, 1):
            process = _ops_string(spec["process"])
            pair = (project, process)
            try:
                terms = _ops_validate_terms(day, pair, *spec["terms"])
            except _OpsError as exc:
                raise _OpsError(f"Proces {idx} · {exc}") from exc
            if _ops_norm(pair) in entered:
                raise _OpsError(f"Proces „{process}“ je naveden više puta.")
            entered.add(_ops_norm(pair))
            if mode == _PROC_EDIT:
                if pair not in scopes or day < scopes[pair]:
                    raise _OpsError("Proveri datum početka procesa.")
                if expected != _ops_scope_revision(state, records, pair):
                    raise _OpsError("Parametri ili mašine su se promenili. Osveži pregled pre ponovnog čuvanja.")
            elif _ops_norm(pair) in known:
                raise _OpsError(f"Proces „{process}“ već postoji na ovom projektu.")
            names = [_ops_string(n) for n in spec.get("machines", [])]
            if len({m.casefold() for m in names}) != len(names):
                raise _OpsError(f"Proces „{process}“ ima ponovljenu mašinu.")
            for m in names:
                _ops_validate_terms(day, (*pair, m), *terms)
            normalized.append((pair, terms, names, bool(spec.get("active", True))))

        raw = _ops_raw()[0] if any(r[2] for r in normalized) else None
        # Daily selections are unrelated to catalog edits and stay untouched.
        staging = {_OP_REG: list(tables[_OP_REG]), _OP_HIST: list(tables[_OP_HIST]), _OP_DAY: []}
        who, now, rev = _ops_who(), _ops_clock(), uuid.uuid4().hex
        rows, changes = [], _ops_groups(list)
        for pair, terms, names, active in normalized:
            p, q = pair
            previous = _ops_process_terms(state, records, pair, day)[1]
            rows.append([p, q, day.isoformat(), *terms, now, who, rev])
            action = "PROCESS_DEFAULTS" if mode == _PROC_EDIT else "NEW_PROJECT" if mode == _PROC_CREATE else "ADD_PROCESS"
            changes[_OP_LOG].append([now, who, action, day.isoformat(), "", p, q, "",
                                    _ops_json_value(previous or {}),
                                    _ops_json_value(dict(zip(_OP_PROC_HEADER, rows[-1]))), rev])
            for name in names:
                mid, token = None, ()
                if mode == _PROC_EDIT:
                    current = _ops_in_scope(state, day, p, q).get(name)
                    if current is None:
                        raise _OpsError(f"Mašina {name} nije aktivna u procesu {q} za izabrani datum.")
                    if all(current[k] == val for k, val in zip(("CT", "Target", "1 shift"), terms)):
                        continue
                    mid = current["Machine_ID"]
                    token = _ops_versions_token(state, mid)
                    active = True
                _, batch = _ops_stage_machine(staging, raw, mid, token, day, (p, q, name),
                                              *terms, active, confirmed=True, revision=rev)
                for tab, batch_rows in batch.items():
                    changes[tab].extend(batch_rows)
        if mode != _PROC_EDIT:
            if any(spec.get("ole",False) for spec in specs):
                _ole_tabs()
            for spec,(pair,terms,names,active) in zip(specs,normalized):
                changes[_OP_LOG].append(_ole_policy_event(day,pair,False,bool(spec.get("ole",False)),rev))
        _ops_project_commit(sheet_id, ids, rows, changes)
        if mode != _PROC_EDIT:
            live = _ops_state(live=True)
            for spec,(pair,terms,names,active) in zip(specs,normalized):
                if live.ole_policy.get(pair,{}).get(day)!=bool(spec.get("ole",False)):
                    raise _OpsError("Proveri status OLE pre ponovnog čuvanja projekta.")
        elif changes.get(_OP_HIST):
            _ole_after_change(_ops_state(live=True))
        return len(rows), len(changes.get(_OP_HIST, []))


def _ops_terms_editor(prefix, values=(None, None, None)):
    """Use the same units in project setup, process edits and machine administration."""
    cols = st.columns(3)
    result = []
    for col, (name, field, fmt, step), value in zip(cols, [
        ("Idealan CT (s/kom)", "ct", "%.4f", 0.1),
        ("Target (kom/smena)", "target", "%.2f", 1.0),
        ("Open time (min/smena)", "open", "%.2f", 1.0),
    ], values):
        val = max(0.0, float(value)) if value is not None else None
        result.append(col.number_input(name, min_value=0.0, value=val, step=step, format=fmt,
                                       key=prefix + "_" + field))
    return tuple(result)


def _ops_projects_admin(can_edit):
    st.subheader("Projekti i procesi")
    _ops_refresh_button("projects")
    s = st.session_state
    if s.get("ops_project_done"):
        st.success(s.pop("ops_project_done"))
    state, records = _ops_state(), _ops_process_snapshot()
    scopes = _ops_scopes(state, records)
    projects = sorted({p for p, q in scopes}, key=str.casefold)
    focus = s.pop("ops_project_focus", None)
    if focus and focus[:2] in scopes:
        s["ops_project_mode"] = _PROC_EDIT
        s["ops_project_existing"] = focus[0]
    else:
        focus = None
    today = _now_local().date()
    if can_edit:
        modes = [_PROC_CREATE] + ([_PROC_EXTEND, _PROC_EDIT] if projects else [])
        mode = st.radio("Rad sa projektima", modes, key="ops_project_mode", horizontal=True)
    else:
        mode = _PROC_EDIT
        if not projects:
            st.info("Još nema projekata.")
            return
    project = ""
    if mode != _PROC_CREATE:
        project = _ops_options("Projekat", projects, "ops_project_existing")
    prefix = "ops_pr_" + _ops_id((project, mode, s.get("ops_project_draft", 0)))
    if mode == _PROC_EDIT:
        if focus:
            s[prefix+"_process"] = focus[1]
            s[prefix+"_date"] = focus[2]
        day = st.date_input("Stanje i izmene od datuma", min_value=date(1900, 1, 2),
                            max_value=date(2200, 12, 31), key=prefix+"_date", format="DD.MM.YYYY",
                            **({} if prefix+"_date" in s else {"value": today}))
        if not day:
            return
        choices = sorted((q for p, q in scopes if p == project), key=str.casefold)
        overview = []
        for q in choices:
            pair = (project, q)
            values, rec = _ops_process_terms(state, records, pair, day)
            start = scopes[pair]
            label = ("Od " + start.strftime("%d.%m.%Y") if day < start else
                     "Parametri procesa" if rec else "Po mašinama")
            overview.append({"Proces": q, "CT (s/kom)": values[0], "Target / smena": values[1],
                             "Open time (min/smena)": values[2], "Aktivne u registru": len(_ops_in_scope(state, day, *pair)),
                             "OLE aktivan":"Da" if _ole_on(state.ole_policy,pair,day) else "Ne","Izvor": label})
        st.dataframe(pd.DataFrame(overview), use_container_width=True, hide_index=True)
        st.caption("Ako mašine imaju različite vrednosti, zajedničko polje ostaje prazno dok ne postaviš parametre procesa.")
        q = _ops_options("Proces", choices, prefix+"_process")
        pair = (project, q)
        history = sorted((r for r in records if (r["Project"], r["Process"]) == pair),
                         key=lambda r: (r["Valid_From"], str(r["Changed_At"])), reverse=True)
        if history:
            with st.expander("Istorija parametara procesa"):
                st.dataframe(pd.DataFrame([{"Važi od": r["Valid_From"], "CT": r["terms"][0],
                    "Target": r["terms"][1], "Open time": r["terms"][2],
                    "Izmenio": r["Changed_By"], "Sačuvano": str(r["Changed_At"])[:19]} for r in history]),
                    use_container_width=True, hide_index=True)
        if day < scopes[pair]:
            st.info(f"Proces {q} počinje {scopes[pair]:%d.%m.%Y}. Izaberi taj ili kasniji datum.")
            return
        machines = _ops_in_scope(state, day, *pair)
        if machines:
            st.dataframe(pd.DataFrame([_ops_span(machines[n]) for n in sorted(machines, key=str.casefold)]),
                         hide_index=True, use_container_width=True)
        if not can_edit:
            return
        timeline = state.ole_policy.get(pair,{})
        policy_key = "ops_ole_policy_"+_ops_id((pair,day,timeline))
        with st.container(border=True):
            st.markdown("#### OLE po procesu")
            st.caption(f"{project} / {q} · Važi od {day:%d.%m.%Y}. Izmena OLE ne menja CT ili target mašina.")
            a,b = st.columns([1,1])
            status = a.selectbox("OLE aktivan",["Ne","Da"],index=int(_ole_on(state.ole_policy,pair,day)),key=policy_key)
            if b.button("Sačuvaj OLE postavku",key=policy_key+"_save",use_container_width=True):
                _ole_set_policy(day,pair,status=="Da",timeline)
                s["ops_project_done"] = f"{project} · {q} · OLE aktivan — {status} od {day:%d.%m.%Y}."
                st.rerun()
            if timeline:
                st.caption("Istorija OLE · "+", ".join(f"{d:%d.%m.%Y} {'Da' if timeline[d] else 'Ne'}" for d in sorted(timeline)))
        values, rec = _ops_process_terms(state, records, pair, day)
        token = _ops_scope_revision(state, records, pair)
        key = prefix + _ops_id((day, token))
        with st.form(key + "_edit"):
            st.markdown("#### Parametri procesa")
            terms = _ops_terms_editor(key, values)
            apply_to = st.multiselect("Primeni nove parametre i na izabrane mašine", sorted(machines, key=str.casefold),
                                      key=key+"_apply") if machines else []
            st.caption("Bez izbora mašina, ove vrednosti se nude pri dodavanju nove mašine. "
                       "Za izabrane mašine promena važi od prikazanog datuma do sledeće njihove izmene. "
                       "Ovo može promeniti obračun za ranije unose.")
            confirmed = st.checkbox(f"Potvrđujem izmenu od {day:%d.%m.%Y}.", key=key+"_confirm")
            submit = st.form_submit_button("Sačuvaj parametre procesa", type="primary")
        if submit:
            _, changed = _ops_save_project(mode, project, day, [
                dict(process=q, terms=terms, machines=apply_to)], expected=token, confirmed=confirmed)
            s["ops_project_done"] = (f"{project} · {q} · parametri su sačuvani od {day:%d.%m.%Y}. "
                                     f"Broj izmenjenih mašina je {changed}.")
            st.rerun()
        return

    st.caption("Za svaki proces unesi CT, target i otvoreno vreme jedne smene. "
               "Mašine možeš uneti odmah ili ih naknadno dodati u tabu „Mašine“. "
               "Za već registrovanu mašinu koristi „Mašine → Izmena / transfer“.")
    count = s.get(prefix+"_count", 1)
    with st.form(prefix+"_builder"):
        if mode == _PROC_CREATE:
            project = st.text_input("Naziv projekta", key=prefix+"_project", max_chars=120, placeholder="APP550")
        day = st.date_input("Važi od", today, min_value=date(1900, 1, 2), max_value=date(2200, 12, 31),
                            key=prefix+"_from", format="DD.MM.YYYY")
        specs = []
        for i in range(count):
            key = prefix + "_p" + str(i)
            with st.container(border=True):
                st.markdown(f"#### Proces {i+1}")
                name = st.text_input("Naziv procesa", max_chars=120, key=key+"_name", placeholder="Inspection Rotor")
                terms = _ops_terms_editor(key)
                names = st.text_input("Nove mašine ovog procesa (odvoji zarezom)", key=key+"_machines",
                                      placeholder="RL1, RL2, RL3")
                active = st.checkbox("Nove mašine su aktivne u registru", value=True, key=key+"_active")
                ole = st.selectbox("OLE aktivan",["Ne","Da"],key=key+"_ole")=="Da"
                specs.append(dict(process=name, terms=terms, active=active, ole=ole,
                                  machines=[m.strip() for m in re.split(r"[,;\n]", names) if m.strip()]))
        left, middle, right = st.columns(3)
        with left:
            more = st.form_submit_button("＋ Dodaj proces", use_container_width=True)
        with middle:
            less = st.form_submit_button("Ukloni poslednji proces", disabled=count == 1, use_container_width=True)
        with right:
            submit = st.form_submit_button("Sačuvaj projekat" if mode == _PROC_CREATE else "Sačuvaj nove procese",
                                           type="primary", use_container_width=True)
    if more or less:
        s[prefix+"_count"] = max(1, count + (1 if more else -1))
        st.rerun()
    if submit:
        with st.spinner("Proveravam procese i čuvam projekat u Google Sheets…"):
            total, machines = _ops_save_project(mode, project, day, specs)
        s["ops_project_focus"] = (project.strip(), specs[0]["process"].strip(), day)
        s["ops_project_draft"] = s.get("ops_project_draft", 0) + 1
        hint = ("Dnevni izbor se potvrđuje u OEE & OLE → Aktivne mašine." if machines else
                "Dodaj mašine u Administration → Mašine da bi unos bio dostupan.")
        s["ops_project_done"] = (f"{project.strip()}   ·   Sačuvano u Google Sheets   ·   Procesa {total}   ·   "
                                 f"Novih mašina {machines}   ·   Važi od {day:%d.%m.%Y}. " + hint)
        st.rerun()


def _ops_machine_assignment(state, day, old, prefix):
    """Use saved process settings when adding or transferring an asset, never on an unrelated edit."""
    records = _ops_process_snapshot()
    scopes = _ops_scopes(state, records, day)
    p0, q0 = old.get("Project"), old.get("Process")
    projects = sorted({p for p, q in scopes}, key=str.casefold)
    if p0 in projects:
        projects = [p0] + [p for p in projects if p != p0]
    a, b = st.columns(2)
    p = _ops_options("Projekat", projects + [""], prefix+"_project", a,
                     format_func=lambda p: p or "Ručni unos projekta")
    choices = sorted((q for project, q in scopes if p == project), key=str.casefold)
    if p0 == p and q0 in choices:
        choices = [q0] + [q for q in choices if q != q0]
    q = _ops_options("Proces", choices + [""], prefix+"_process_"+_ops_id(p), b,
                     format_func=lambda q: q or "Ručni unos procesa")
    current = (p, q) == (p0, q0)
    inherited, record = _ops_process_terms(state, records, (p, q), day)
    if current or (old and not all(inherited)):
        initial = tuple(old[k] for k in ("CT", "Target", "1 shift"))
        if not current:
            st.info("Za odredište nema zajedničkih parametara. Proveri vrednosti prenete sa mašine.")
    else:
        initial = inherited
        if record:
            st.caption(f"Vrednosti su preuzete iz procesa {q} od {record['Valid_From']:%d.%m.%Y}. "
                       "Možeš ih prilagoditi ovoj mašini.")
        elif any(initial):
            st.caption("Ponuđene su zajedničke vrednosti aktivnih mašina. Proveri parametre pre upisa.")
    return p, q, initial



def _ops_admin(can_edit):
    st.subheader("Registar mašina")
    st.caption("Početne mašine su preuzete iz MASTER_DATA. Dalje izmene pravi ovde. "
               "Datum proizvodnje određuje projekat, CT, target i trajanje smene.")
    _ops_refresh_button("admin")
    if st.session_state.get("ops_admin_done"):
        st.success(st.session_state.pop("ops_admin_done"))
    state = _ops_state()
    today = _now_local().date()
    mode = st.radio("Opcija", ["Pregled", "Dodaj mašinu", "Izmena / transfer", "Dnevnik izmena"],
                    horizontal=True, key="ops_admin_mode")
    if mode == "Dnevnik izmena":
        if st.button("Učitaj dnevnik", key="ops_log_btn"):
            with fresh_reads():
                values = _ops_batch_get(get_spreadsheet(OEE_SHEET_ID), [_OP_LOG])
            logs = _ops_validate(_OP_LOG, values[_OP_LOG])
            st.dataframe(pd.DataFrame(logs[::-1]), hide_index=True, use_container_width=True)
        return
    if mode == "Pregled":
        day = st.date_input("Stanje na dan", today, format="DD.MM.YYYY", key="ops_asof")
        entries = [{"ID": v["Machine_ID"], **_ops_span(v)} for v in state.catalog(day).values()]
        if entries:
            data = pd.DataFrame(entries).sort_values(["Projekat", "Proces", "Mašina"])
            query = st.text_input("Pretraži ID, projekat, proces ili mašinu", key="ops_search")
            if query.strip():
                data = data.loc[data[["ID","Projekat","Proces","Mašina"]].astype(str).apply(
                    lambda s: s.str.contains(query.strip(), regex=False, case=False)).any(axis=1)]
            st.dataframe(data, hide_index=True, use_container_width=True)
        else:
            st.info("Nema registrovanih mašina za taj datum.")
        return
    if not can_edit:
        st.info("Samo korisnici sa dozvolom za izmenu administracije mogu sačuvati promene.")
        return
    mid, old, token = None, {}, ()
    if mode == "Izmena / transfer":
        if not state.versions:
            st.info("Prvo dodaj mašinu.")
            return
        labels = {}
        for key, versions in state.versions.items():
            v = state.version(key, today) or versions[0]
            labels[key] = f"{v['Machine']}   ·   {v['Project']} / {v['Process']}   ·   {key}"
        mid = _ops_options("Mašina", sorted(labels, key=labels.get), "ops_admin_id", format_func=labels.get)
        st.dataframe(pd.DataFrame([_ops_span(v) for v in state.versions[mid]]), hide_index=True, use_container_width=True)
        token = _ops_versions_token(state, mid)
    key = "ops_editor_" + _ops_id((mid, token, st.session_state.get("ops_form_revision", 0)))
    effective = st.date_input("Važi od (uključujući ovaj datum)", today, min_value=date(1900,1,2),
                              max_value=date(2200,12,31), format="DD.MM.YYYY", key=key+"_from")
    if not effective:
        return
    if mid:
        old = state.version(mid, effective)
        if old is None:
            st.warning("Mašina tada još nije bila registrovana.")
            return
        until = old["To"].strftime("%d.%m.%Y") if old["To"] != date.max else "sledeće promene"
        st.caption(f"Nova verzija važi od {effective:%d.%m.%Y} do {until}. Za transfer promeni projekat i proces. "
                   "Sačuvani dnevni izbor prati ID mašine. Naknadna ispravka parametara menja obračun "
                   "za taj interval. Izvorne redove čuvamo.")
    key += effective.isoformat()
    project, process, initial = _ops_machine_assignment(state, effective, old, key)
    key += "_" + _ops_id((project, process, initial))
    with st.form(key + "_form"):
        name = st.text_input("Mašina", value=old.get("Machine", ""), max_chars=120, key=key+"_machine")
        if not project:
            project = st.text_input("Naziv projekta", max_chars=120, key=key+"_manual_project")
        if not process:
            process = st.text_input("Naziv procesa", max_chars=120, key=key+"_manual_process")
        ct, target, minutes = _ops_terms_editor(key, initial)
        active = st.checkbox("Aktivna mašina", value=_ops_yes(old.get("Active", "YES")), key=key+"_active")
        confirmed = st.checkbox(f"Potvrđujem izmene od {effective:%d.%m.%Y}.", key=key+"_confirmed") if mid else True
        submitted = st.form_submit_button("Sačuvaj verziju" if mid else "Registruj mašinu", type="primary")
    if submitted:
        saved_id = _ops_change(mid, token, effective, (project, process, name), ct, target, minutes, active, confirmed)
        st.session_state["ops_admin_done"] = f"{name} · {saved_id} · sačuvano od {effective:%d.%m.%Y}."
        st.session_state["ops_form_revision"] = st.session_state.get("ops_form_revision", 0) + 1
        st.rerun()



def _ops_detail(cov):
    return pd.DataFrame(cov["detail"], columns=["Datum", "Projekat", "Proces", "Mašina", "Status"])


def _ops_export(cov, start, end, scope):
    """Use the same portable Excel styles and native package writer as the OEE export."""
    with _ReportZip(BytesIO(base64.b64decode(_REPORT_LAYOUT))) as layout:
        styles = _report_xml.fromstring(layout.read("styles.xml"))
        theme = layout.read("theme.xml")
    ns, add = _REPORT_SS, _report_xml.SubElement
    # Only add formats to this completeness workbook.
    fills = styles.find(ns+"fills")
    formats = styles.find(ns+"cellXfs")
    colors = {}
    for status, color in zip((_OP_DONE, _OP_MISSING, _OP_OFF, _OP_UNKNOWN),
                             ("DDF6E7", "FFE7AE", "E8EDF1", "DFEDFF")):
        fid = len(fills)
        pattern = add(add(fills, ns+"fill"), ns+"patternFill", patternType="solid")
        add(pattern, ns+"fgColor", rgb="FF"+color)
        add(pattern, ns+"bgColor", indexed="64")
        x = _report_copy(formats[14])
        x.attrib.update(fillId=str(fid), applyFill="1", fontId="2", applyFont="1")
        colors[status] = len(formats)
        formats.append(x)
    fills.set("count", str(len(fills)))
    formats.set("count", str(len(formats)))
    book = _report_xml.Element("workbook", {"xmlns": ns[1:-1], "xmlns:r": _REPORT_REL})
    sheets = add(book, "sheets")
    add(book, "calcPr", calcMode="autoNoTable", iterate="1", iterateCount="100", iterateDelta="0.001")
    types = _report_xml.Element("Types", xmlns=_REPORT_XMLNS + "content-types")
    add(types, "Default", Extension="rels", ContentType="application/vnd.openxmlformats-package.relationships+xml")
    add(types, "Default", Extension="xml", ContentType="application/xml")
    buf, links = BytesIO(), []
    with _ReportZip(buf, "w", compression=_REPORT_DEFLATE) as archive:
        def part(path, kind, data):
            archive.writestr("xl/"+path, data)
            add(types, "Override", PartName="/xl/"+path, ContentType="application/vnd.openxmlformats-officedocument."+kind+"+xml")

        def table(name, title, fields, widths, records):
            index = len(links) + 1
            path = f"worksheets/sheet{index}.xml"
            links.append(("worksheet", path))
            add(sheets, "sheet", {"name": name, "sheetId": str(index), "r:id": f"rId{index}"})
            root = _report_xml.Element(ns+"worksheet")
            pr = add(root, ns+"sheetPr")
            add(pr, ns+"tabColor", rgb="FF16824A" if index == 1 else "FF143B54")
            add(pr, ns+"pageSetUpPr", fitToPage="1")
            last = chr(65 + len(fields))
            if len(records) > 1048570:
                raise _OpsError("Previše podataka za Excel list. Suzi period ili proces.")
            add(root, ns+"dimension", ref=f"A1:{last}{len(records)+6}")
            view = add(add(root, ns+"sheetViews"), ns+"sheetView", workbookViewId="0", showGridLines="0", zoomScale="90")
            add(view, ns+"pane", ySplit="6", topLeftCell="A7", activePane="bottomLeft", state="frozen")
            add(root, ns+"sheetFormatPr", defaultRowHeight="16")
            cols = add(root, ns+"cols")
            for i, width in enumerate([2]+widths, 1):
                add(cols, ns+"col", min=str(i), max=str(i), width=str(width), customWidth="1")
            data = add(root, ns+"sheetData")

            def put(i, vals, height, base):
                row = add(data, ns+"row", r=str(i), ht=str(height), customHeight="1")
                for col, value in enumerate(vals, 1):
                    style = base
                    if i > 6:
                        style = colors.get(value, base)
                        if isinstance(value, int):
                            style = 18 + i % 2
                        if isinstance(value, date):
                            style = 39
                    cell = add(row, ns+"c", r=f"{chr(65+col)}{i}", s=str(style))
                    if isinstance(value, date):
                        add(cell, ns+"v").text = str((value - date(1899,12,30)).days)
                    elif isinstance(value, int):
                        add(cell, ns+"v").text = str(value)
                    elif value is not None:
                        cell.set("t", "inlineStr")
                        add(add(cell, ns+"is"), ns+"t").text = _report_text(value)
            put(2, ["LIANBO   /   " + title], 29, 2)
            put(3, [f"{start:%d.%m.%Y} – {end:%d.%m.%Y}   ·   {scope}"], 24, 33)
            put(4, [f"Uneto {cov['machine_days_entered']} od {cov['machine_days_expected']}   •   "
                    f"Nedostaje {len(cov['missing'])}   •   Nije radila {cov['off']}   •   "
                    f"Nepotvrđeno {len(cov['unknown'])}"], 23, 9)
            put(5, ["Svaka mašina se broji jednom dnevno. Nepotvrđeni dani i isključene mašine ne ulaze u očekivane unose."],
                23, 33)
            put(6, fields, 32, 10)
            for i, record in enumerate(records, 7):
                lines = max([1]+[math.ceil(len(str(t)) / max(1, w-4)) for t, w in zip(record, widths)])
                put(i, record, 16 * lines + 3, 14 + i%2)
            if records:
                add(root, ns+"autoFilter", ref=f"B6:{last}{6+len(records)}")
            merges = add(root, ns+"mergeCells", count="4")
            for i in range(2, 6):
                add(merges, ns+"mergeCell", ref=f"B{i}:{last}{i}")
            add(root, ns+"pageMargins", left=".28", right=".28", top=".4", bottom=".4", header=".18", footer=".18")
            add(root, ns+"pageSetup", orientation="landscape", paperSize="9", fitToWidth="1", fitToHeight="0")
            part(path, "spreadsheetml.worksheet", _report_bytes(root))

        totals = _ops_groups(lambda: _ops_groups(int))
        details = []
        for day, p, q, m, status in cov["detail"]:
            totals[(day, p, q)][status] += 1
            details.append((day, "CW%02d" % day.isocalendar()[1], p, q, m, status))
        summary = [(d, p, q, info[_OP_DONE] + info[_OP_MISSING], info[_OP_DONE], info[_OP_MISSING],
                    info[_OP_OFF], info[_OP_UNKNOWN]) for (d, p, q), info in totals.items()]
        table("Pregled", "Kompletnost OEE unosa", ["Datum", "Projekat", "Proces", "Očekivano", "Uneto",
              "Nedostaje", "Nije radila", "Nepotvrđeno"], [18, 22, 30, 16, 13, 16, 16, 20], summary)
        for label, status in [("Nedostaje", _OP_MISSING), ("Nepotvrđeno", _OP_UNKNOWN), ("Svi statusi", None)]:
            table(label, "OEE   /   " + label, ["Datum", "CW", "Projekat", "Proces", "Mašina", "Status"],
                  [18, 12, 23, 32, 29, 25], [r for r in details if status is None or r[-1] == status])
        archive.writestr("_rels/.rels", _report_relationships([("officeDocument", "xl/workbook.xml")]))
        part("workbook.xml", "spreadsheetml.sheet.main", _report_bytes(book))
        part("styles.xml", "spreadsheetml.styles", _report_bytes(styles))
        part("theme/theme1.xml", "theme", theme)
        links.extend([("styles", "styles.xml"), ("theme", "theme/theme1.xml")])
        archive.writestr("xl/_rels/workbook.xml.rels", _report_relationships(links))
        archive.writestr("[Content_Types].xml", _report_bytes(types))
    return buf.getvalue()


def _ops_check_page():
    if not can_view_module("OEE"):
        raise _OpsError("Nemaš dozvolu za OEE.")
    st.subheader("📋 Kompletnost OEE unosa")
    st.caption("Jedna mašina po datumu čini jedan očekivani unos, bez obzira na broj smena. "
               "Unos sa nulama se računa kao unet.")
    _ops_refresh_button("check")
    link = st.session_state.pop("ops_link", None)
    if link:
        first, last, project, process, machine = link
        st.session_state["ops_period"] = "Range"
        st.session_state.pop("ops_range", None)
        st.session_state["ops_range_default"] = (_ops_day(first), _ops_day(last))
        st.session_state["ops_cp"] = project or ""
        st.session_state["ops_cq"] = process or ""
        st.session_state["ops_cm"] = "" if machine in (None,"ALL","Sve") else machine
    labels = {**_REPORT_PERIODS, "Range": "Raspon"}
    kind = st.radio("Period", list(labels), horizontal=True, format_func=labels.get, key="ops_period",
                    **({} if "ops_period" in st.session_state else {"index": 1}))
    today = _now_local().date()
    if kind == "Range":
        default = st.session_state.get("ops_range_default", (today - timedelta(days=6), today))
        span = st.date_input("Od – do", value=default, format="DD.MM.YYYY", key="ops_range")
        if not isinstance(span, (list, tuple)) or len(span) != 2:
            return
        start, end = span
    else:
        period = _report_pick_period(kind, today)
        if period is None:
            return
        start, end = period["start"], period["end"]
    end = min(end, today)
    if start > end:
        st.info("Za izabrani period još nema završenih datuma.")
        return
    rows = _ops_records(live=True)
    rows = rows[rows["Datum"].dt.date.between(start, end)].copy()
    catalog = _ops_catalog_period(rows, start, end)
    a, b, c = st.columns(3)
    project = _ops_options("Projekat", [""]+sorted(catalog.Project.unique()), "ops_cp", a,
                           format_func=lambda x: x or "Svi projekti")
    if project:
        catalog = catalog[catalog.Project.eq(project)]
    process = _ops_options("Proces", [""]+sorted(catalog.Process.unique()), "ops_cq", b,
                           format_func=lambda x: x or "Svi procesi")
    if process:
        catalog = catalog[catalog.Process.eq(process)]
    machine = _ops_options("Mašina", [""]+sorted(catalog.Machine.unique()), "ops_cm", c,
                           format_func=lambda x: x or "Sve mašine")
    cov = _ops_coverage(rows, start, end, project, process, machine)
    scope = " / ".join(x for x in [project, process, machine] if x) or "Svi projekti"
    st.caption(f"{start:%d.%m.%Y} – {end:%d.%m.%Y}   ·   {scope}")
    if not cov["detail"]:
        st.info("Nema mašina za prikaz u izabranom periodu.")
        return
    kpis = st.columns(5)
    ratio = f"{cov['ratio']:.1%}".replace(".", ",") if cov["ratio"] is not None else "—"
    for col, label, val in zip(kpis, ["Očekivano", "Uneto", "Nedostaje", "Nepotvrđeno", "Kompletnost"],
                              [cov["machine_days_expected"], cov["machine_days_entered"], len(cov["missing"]),
                               len(cov["unknown"]), ratio]):
        col.metric(label, val)
    st.caption("Kompletnost se odnosi na potvrđene mašine i postojeće zapise. "
               "Bez potvrde se ne pretpostavlja rad nedeljom. Budući datumi su izostavljeni.")
    detail = _ops_detail(cov)
    if cov["missing"]:
        st.warning("Delimični podaci. Potrebno je dopuniti sledeće unose.")
        st.dataframe(detail.loc[detail.Status.eq(_OP_MISSING)], hide_index=True, use_container_width=True)
    if cov["unknown"]:
        st.info("Postoje dani bez potvrđenog izbora. Proveri spisak mašina za te datume.")
    if can_edit_module("OEE"):
        if cov["missing"]:
            pick = st.selectbox("Otvori nedostajući unos", cov["missing"], key="ops_missing_to_entry",
                                format_func=lambda x: f"{x[0]:%d.%m.%Y} · " + " / ".join(x[1:]))
            st.button("Otvori unos smene →", on_click=_ops_jump, args=("OEE Input", *pick), key="ops_go_missing")
        if cov["unknown"]:
            check = list(dict.fromkeys(x[:3] for x in cov["unknown"]))
            pick = st.selectbox("Potvrdi mašine za datum", check, key="ops_unknown_to_day",
                                format_func=lambda x: f"{x[0]:%d.%m.%Y} · " + " / ".join(x[1:]))
            st.button("Otvori dnevni izbor →", on_click=_ops_jump, args=(_OP_PLAN, *pick), key="ops_go_unknown")
    st.markdown("#### Mašine po datumima")
    st.caption("   ·   ".join(f"{mark} {status}" for status, mark in _OP_MARKS.items()) + "   ·   Prazno polje je van obuhvata.")
    dates = sorted(detail.Datum.unique())
    if len(dates) > 31:
        months = sorted({day.strftime("%Y-%m") for day in dates})
        month = st.selectbox("Mesec za matricu", months, index=len(months)-1, key="ops_slice")
        dates = [d for d in dates if d.strftime("%Y-%m") == month]
    matrix = detail[detail.Datum.isin(dates)].copy()
    matrix["Status"] = matrix["Status"].map(_OP_MARKS)
    matrix = matrix.pivot(index=["Projekat", "Proces", "Mašina"], columns="Datum", values="Status").fillna("")
    fmt = "%d.%m.%Y" if len({d.year for d in dates}) > 1 else "%d.%m."
    matrix.columns = [d.strftime(fmt) for d in matrix.columns]
    st.dataframe(matrix.reset_index(), hide_index=True, use_container_width=True)
    with st.expander("Evidencija za ceo period"):
        st.dataframe(detail, hide_index=True, use_container_width=True)
    if not can_view_module("OEE"):
        return
    fingerprint = _ops_id((start, end, scope, cov["detail"]))
    cached = st.session_state.get("ops_check_file")
    if not cached or cached[0] != fingerprint:
        st.session_state.pop("ops_check_file", None)
        if len(cov["detail"]) > 3000 and not st.button("Pripremi Excel za izabrani period", key="ops_make_file"):
            return
        cached = (fingerprint, _ops_export(cov, start, end, scope))
        st.session_state["ops_check_file"] = cached
    st.download_button("Preuzmi kompletnost (.xlsx)", data=cached[1],
                       file_name=f"OEE_Kompletnost_{start}_{end}.xlsx",
                       mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                       key="ops_export_check")

# v13.0 — OLE is opt-in. Only a v13 production transaction creates an operator assignment.
# No import of legacy OEE, Excel production rows or personnel lists.
_OLE_BOOK = "1SXvnC8-y1bVd7CK2eRDkv9OqMbJ1aACV9v7hBOqI4mI"
_OLE_PEOPLE, _OLE_ROWS, _OLE_WEEK = "OPERATORS", "OLE_INPUT", "OLE_WEEKLY"
_OLE_SCHEMA = {
    _OLE_PEOPLE: ["Operator_ID","Operator_Name","Active","Changed_At","Changed_By","Revision"],
    _OLE_ROWS: ["Record_ID","Production_Date","ISO_Year","CW","Project","Process","Machine","Shift",
                "Operator_ID","Operator_Name","Pieces","CT_s","Effective_min","Ideal_min","OLE",
                "Submitted_By","Revision"],
    _OLE_WEEK: ["ISO_Year","CW","Operator_ID","Operator_Name","Monday","Sunday","Days","Shifts",
                "Pieces","Effective_min","Ideal_min","OLE","Excel_Mon_Fri"],
}


def _ole_policy(log):
    policy = {}
    for row in log:
        if row["Action"] == "OLE_POLICY":
            if row["After"] not in ("YES","NO"):
                raise _OpsError("Neispravna OLE postavka u OEE_AUDIT_LOG.")
            scope = (row["Project"],row["Process"])
            policy.setdefault(scope, {})[_ops_day(row["Effective_Date"])] = row["After"] == "YES"
    return policy


def _ole_on(policy, pair, day):
    timeline = policy.get(pair, {})
    first = max((start for start in timeline if start <= day), default=None)
    return timeline.get(first, False)


def _ole_policy_event(day, pair, previous, active, revision):
    return [_ops_clock(), _ops_who(), "OLE_POLICY", day.isoformat(), "", *pair, "",
            "YES" if previous else "NO", "YES" if active else "NO", revision]


def _ole_set_policy(day, pair, active, expected):
    if not can_edit_module("Administration"):
        raise _OpsError("Nemaš dozvolu za podešavanje procesa.")
    with _ops_lock(), fresh_reads():
        state = _ops_state(live=True)
        scope = _ops_scopes(state, _ops_read_processes()[2])
        if pair not in scope or day < scope[pair] or state.ole_policy.get(pair, {}) != expected:
            raise _OpsError("Proces ili postavka su se promenili. Osveži pregled.")
        if active:
            _ole_tabs()
        rev = uuid.uuid4().hex
        _ops_commit({_OP_LOG: [_ole_policy_event(day, pair, _ole_on(state.ole_policy,pair,day), active,rev)]})
        live = _ops_state(live=True)
        if live.ole_policy.get(pair,{}).get(day) != active:
            raise _OpsError("Google Sheets nije potvrdio podešavanje OLE.")
        _ole_after_change(live)


def _ole_get(book, ranges):
    with fresh_reads():
        if "google_sheets_engine.py" in OUTDATED_SUPPORT_FILES:
            clear_google_sheets_read_cache()
        full = ["'" + name.replace("'","''") + "'!" + rg for name,rg in ranges]
        if not hasattr(book,"values_batch_get"):
            return [book.worksheet(name).get(rg,value_render_option="UNFORMATTED_VALUE") for name,rg in ranges]
        data = book.values_batch_get(full, params={"valueRenderOption":"UNFORMATTED_VALUE"})["valueRanges"]
        if len(data) != len(full):
            raise _OpsError("Nepotpun odgovor Google Sheets. Ponovi proveru.")
        return [block.get("values",[]) for block in data]


def _ole_update(sid, offset, rows):
    cells = _ops_append(sid,rows)["appendCells"]["rows"]
    return {"updateCells":{"start":{"sheetId":int(sid),"rowIndex":offset,"columnIndex":0},
                           "rows":cells,"fields":"userEnteredValue"}}


def _ole_request_style(sid, name):
    cols = _OLE_SCHEMA[name]
    band = {"sheetId":sid,"startRowIndex":0,"endRowIndex":1,"startColumnIndex":0,"endColumnIndex":len(cols)}
    style = {"backgroundColor":{"red":0.06,"green":0.25,"blue":0.29},
             "textFormat":{"bold":True,"foregroundColor":{"red":1,"blue":1,"green":1}},
             "verticalAlignment":"MIDDLE"}
    req = [{"repeatCell":{"range":band,"cell":{"userEnteredFormat":style},"fields":"userEnteredFormat"}},
           {"updateDimensionProperties":{"range":{"dimension":"ROWS","sheetId":sid,"startIndex":0,"endIndex":1},
                                         "properties":{"pixelSize":33},"fields":"pixelSize"}}]
    for i,col in enumerate(cols):
        width = 210 if col in ("Operator_Name","Changed_At","Process","Revision","Shift","Record_ID") else 144
        req.append({"updateDimensionProperties":{"range":{"dimension":"COLUMNS","sheetId":sid,
                    "startIndex":i,"endIndex":i+1},"properties":{"pixelSize":width},"fields":"pixelSize"}})
        if col in ("OLE","Excel_Mon_Fri","Effective_min","Ideal_min"):
            pct = col in ("OLE","Excel_Mon_Fri")
            req.append({"repeatCell":{"range":{"sheetId":sid,"startRowIndex":1,
                        "startColumnIndex":i,"endColumnIndex":i+1},
                        "cell":{"userEnteredFormat":{"numberFormat":{"type":"PERCENT" if pct else "NUMBER",
                        "pattern":"0.00%" if pct else "0.00"}}},"fields":"userEnteredFormat.numberFormat"}})
    return req


def _ole_check_headers(names, blocks):
    for name,rows in zip(names,blocks):
        if not rows or list(rows[0]) != _OLE_SCHEMA[name]:
            raise _OpsError(f"Tab {name} ima neočekivano zaglavlje. Proveri OLE dokument pre čuvanja.")


@st.cache_resource(ttl=600, show_spinner=False)
def _ole_tabs():
    """Add only missing, application-owned sheets. Never repurpose or delete a user's sheet."""
    # Streamlit already serializes this cache miss. Do not nest the global write lock here.
    with fresh_reads():
        if _OLE_BOOK == str(OEE_SHEET_ID):
            raise _OpsError("OLE mora koristiti zaseban dokument.")
        book = get_spreadsheet(_OLE_BOOK)
        existing = {ws.title:int(ws.id) for ws in book.worksheets()}
        known = [n for n in _OLE_SCHEMA if n in existing]
        if known:
            _ole_check_headers(known, _ole_get(book, [(n,"1:1") for n in known]))
        requests = []
        for name,cols in _OLE_SCHEMA.items():
            if name in existing:
                continue
            sid = uuid.uuid4().int % 1900000000 + 1
            while sid in existing.values():
                sid += 1
            existing[name] = sid
            requests.append({"addSheet":{"properties":{"sheetId":sid,"title":name,
                            "gridProperties":{"rowCount":2000,"columnCount":len(cols),"frozenRowCount":1}}}})
            requests.append(_ole_update(sid,0,[cols]))
            requests.extend(_ole_request_style(sid,name))
        if requests:
            if not (can_edit_module("OEE") or can_edit_module("Administration")):
                raise _OpsError("Prvo otvaranje OLE dokumenta zahteva korisnika sa pravom izmene.")
            book.batch_update({"requests":requests})
            _ole_check_headers(list(_OLE_SCHEMA),_ole_get(book,[(n,"1:1") for n in _OLE_SCHEMA]))
        return {n:existing[n] for n in _OLE_SCHEMA}


def _ole_read(*names):
    _ole_tabs()
    blocks = _ole_get(get_spreadsheet(_OLE_BOOK),[(n,"A:"+chr(64+len(_OLE_SCHEMA[n]))) for n in names])
    _ole_check_headers(names,blocks)
    return {name:[list(row)+[""]*(len(_OLE_SCHEMA[name])-len(row)) for row in block[1:]]
            for name,block in zip(names,blocks)}


def _ole_roster(rows):
    people = {}
    for idx,row in enumerate(rows,2):
        if not any(_ops_string(v) for v in row):
            continue
        uid,name,active,ts,user,rev = row
        uid = _ops_string(uid).upper()
        if not uid or not _ops_string(name) or active not in ("YES","NO") or not rev or uid in people:
            raise _OpsError(f"Proveri ID, ime i status u OPERATORS, red {idx}.")
        people[uid] = {"name":_ops_string(name),"active":active=="YES","rev":rev,"pos":idx-1}
    return people


@st.cache_data(ttl=40,show_spinner=False)
def _ole_people():
    return _ole_roster(_ole_read(_OLE_PEOPLE)[_OLE_PEOPLE])


def _ole_save_person(uid, name, active=True, expected=None):
    if not can_edit_module("OEE"):
        raise _OpsError("Nemaš dozvolu za unos operatera.")
    uid = _ops_string(uid).upper()
    name = " ".join(_ops_string(name).split())
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9._/-]{0,39}",uid) or not 2 <= len(name) <= 100:
        raise _OpsError("Unesi ID bez razmaka i puno ime operatera.")
    with _ops_lock(),fresh_reads():
        old = _ole_roster(_ole_read(_OLE_PEOPLE)[_OLE_PEOPLE]).get(uid)
        if old and expected is None:
            raise _OpsError("ID već postoji. Izaberi postojećeg operatera.")
        if expected is not None and (not old or old["rev"]!=expected):
            raise _OpsError("Podaci su izmenjeni. Osveži spisak.")
        rev = uuid.uuid4().hex
        row = [uid,name,"YES" if active else "NO",_ops_clock(),_ops_who(),rev]
        sid = _ole_tabs()[_OLE_PEOPLE]
        req = _ole_update(sid,old["pos"],[row]) if old else _ops_append(sid,[row])
        try:
            get_spreadsheet(_OLE_BOOK).batch_update({"requests":[req]})
        finally:
            _ole_people.clear()
            _ole_reports.clear()
            clear_google_sheets_read_cache()
        saved = _ole_people().get(uid)
        if not saved or (saved["rev"],saved["name"],saved["active"])!=(rev,name,active):
            raise _OpsError("Proveri spisak u OPERATORS pre novog pokušaja.")
        if old and old["name"] != name:
            _ole_after_change(_ops_state(live=True))


def _ole_people_ui():
    st.subheader("Operateri")
    if st.session_state.pop("ops_ole_registered",False):
        st.success("Google Sheets je potvrdio podatke operatera.")
    people = _ole_people()
    if can_edit_module("OEE"):
        tabs = _ole_tabs()
        st.markdown(f"[Spisak u Google Sheets ↗](https://docs.google.com/spreadsheets/d/{_OLE_BOOK}/edit#gid={tabs[_OLE_PEOPLE]})"
                    f"　·　[Nedeljni OLE ↗](https://docs.google.com/spreadsheets/d/{_OLE_BOOK}/edit#gid={tabs[_OLE_WEEK]})")
        opts = [""]+sorted(people)
        edit_id = st.selectbox("Novi operater ili izmena",opts,
                   format_func=lambda i: (i+" · "+people[i]["name"]) if i else "＋ Novi operater",key="ops_ole_edit_id")
        record = people.get(edit_id,{})
        sk = "ops_ole_reg_"+_ops_id((edit_id,record.get("rev"),st.session_state.get("ops_ole_reg_count",0)))
        with st.form(sk):
            a,b,c = st.columns([1,2,1])
            uid = a.text_input("ID operatera",value=edit_id,disabled=bool(edit_id),max_chars=40)
            name = b.text_input("Ime i prezime",value=record.get("name",""),max_chars=100)
            active = c.checkbox("Aktivan",value=record.get("active",True))
            if st.form_submit_button("Sačuvaj operatera",type="primary"):
                _ole_save_person(edit_id or uid,name,active,record.get("rev"))
                st.session_state["ops_ole_registered"] = True
                st.session_state["ops_ole_reg_count"] = st.session_state.get("ops_ole_reg_count",0)+1
                st.rerun()
    if people:
        st.dataframe(pd.DataFrame([{"ID":i,"Ime i prezime":p["name"],"Aktivan":"Da" if p["active"] else "Ne"}
                     for i,p in sorted(people.items())]),hide_index=True,use_container_width=True)
    else:
        st.info("Još nema registrovanih operatera.")


def _ole_shares(parts, total, runtime, people, check_active=True):
    """Each physical machine contributes its output/minutes exactly once."""
    if not parts:
        raise _OpsError("Izaberi operatera.")
    seen, shares = set(), []
    for uid, qty, minutes in parts:
        if uid not in people or (check_active and not people[uid]["active"]):
            raise _OpsError("Izaberi aktivnog operatera sa spiska.")
        if uid in seen:
            raise _OpsError("Spoji rad istog operatera na mašini u jedan red.")
        seen.add(uid)
        if len(parts)==1:
            qty,minutes = total,runtime
        if qty is None or minutes is None or int(qty)!=qty or qty<0 or minutes<0 or not math.isfinite(minutes):
            raise _OpsError("Proveri raspodelu prolaza i minuta.")
        if minutes==0 and (qty>0 or len(parts)>1):
            raise _OpsError("Bez efektivnog vremena ne može biti proizvodnje ili rotacije.")
        shares.append([uid,int(qty),float(minutes)])
    if sum(x[1] for x in shares)!=total or abs(sum(x[2] for x in shares)-runtime)>0.00001:
        raise _OpsError(f"Raspodela treba da iznosi {total} prolaza i {runtime:g} min efektivnog rada.")
    return shares


def _ole_summary(rows):
    # The weighted KPI is a ratio of sums. The second result is the legacy weekday mean.
    qty,real,ideal = 0,0.0,0.0
    days,shifts = {},set()
    for line in rows:
        minutes = line["Effective_min"]
        if minutes<=0:
            continue
        d = _ops_day(line["Production_Date"])
        shifts.add((d,line["Shift"]))
        qty += line["Pieces"]
        real += minutes
        ideal += line["Ideal_min"]
        bucket = days.setdefault(d,[0.0,0.0])
        bucket[0] += line["Ideal_min"]
        bucket[1] += minutes
    daily = [a/b for d,(a,b) in days.items() if d.weekday()<5 and b>0]
    return [len(days),len(shifts),qty,real,ideal,ideal/real if real>0 else "",sum(daily)/len(daily) if daily else ""]


def _ole_weekly(rows):
    bucket = _ops_groups(list)
    for line in rows:
        bucket[(line["ISO_Year"],line["CW"],line["Operator_ID"])].append(line)
    result = []
    for (year,cw,uid),block in sorted(bucket.items()):
        start = date.fromisocalendar(year,cw,1)
        result.append([year,cw,uid,block[-1]["Operator_Name"],start.isoformat(),
                       (start+timedelta(days=6)).isoformat(),*_ole_summary(block)])
    return result



def _ole_links(log):
    links = {}
    for event in log:
        if event["Action"] != "OLE_ASSIGN":
            continue
        payload = _ops_json.loads(event["After"])
        key = (_ops_day(event["Effective_Date"]),event["Project"],event["Process"],event["Machine"],payload["shift"])
        split = payload.get("rw_scrap",{})
        parts = [list(part)+split.get(part[0],[]) for part in payload["parts"]]
        links[key] = (parts,event["Revision"],event["User"])
    return links


def _ole_index(values):
    if not values or len(values[0])<17:
        raise _OpsError("Nisu učitane kolone u OEE_input.")
    _rw_header(values[0])
    rows = _ops_groups(list)
    dates = parse_oee_date_series(pd.Series([line[0] if line else "" for line in values[1:]],dtype=object))
    for pos,(d,line) in enumerate(zip(dates,values[1:]),2):
        if len(line)<6 or pd.isna(d):
            continue
        padded = list(line[:20])+[""]*max(0,20-len(line))
        key = (pd.Timestamp(d).date(),*map(_ops_string,padded[3:6]),_ops_string(padded[16]) or "All shifts")
        rows[key].append((pos,padded))
    return rows


def _ole_raw_index(ws=None, *, writing=False):
    if ws is None:
        ws,_ = open_first_existing_worksheet(get_client(),OEE_SHEET_ID,OEE_INPUT_SHEET_NAMES)
    values = _ole_get(get_spreadsheet(OEE_SHEET_ID),[(ws.title,"A:T" if writing else _rw_range(ws))])[0]
    return _ole_index(values)


def _ole_source_snapshot(ws):
    """One network round trip reads shift data, machine histories, daily flags and the assignment log."""
    _ops_tabs()
    names = list(_OP_TABLES)
    ranges = [(n,"A:"+chr(64+len(_OP_TABLES[n]))) for n in names]
    blocks = _ole_get(get_spreadsheet(OEE_SHEET_ID),ranges+[(ws.title,"A:T")])
    if not blocks[-1] or len(blocks[-1][0])<20:
        raise _OpsError("Google Sheets nije potvrdio kolone RW i Scrap. Osveži podatke i proveri zaglavlje.")
    state = _OpsState({n:_ops_validate(n,rows) for n,rows in zip(names,blocks)})
    return state,_ole_index(blocks[-1])


def _ole_build(state,index,people):
    """Join only signed-in v13 allocations. Exclude disabled days and disabled process periods."""
    rows,issues = [],[]
    for key,(parts,rev,who) in state.ole_links.items():
        d,p,q,m,shift = key
        if not parts or not _ole_on(state.ole_policy,(p,q),d):
            continue
        machine = state.catalog(d).get((p,q,m))
        if state.machine_status(d,(p,q,m),machine)=="NO":
            continue
        try:
            if len(index.get(key,[]))!=1:
                raise _OpsError("Nema jedinstvenog OEE reda.")
            row = index[key][0][1]
            ct,opened,count,ok,nok,total,down,org = [float(str(x).replace(",",".")) for x in row[6:14]]
            if machine and machine["Source"]=="ADMIN" and _ops_yes(machine["Active"]):
                ct,opened = machine["CT"],machine["1 shift"]
            run = round(opened-down-org,6)
            if (shift not in OEE_SHIFT_OPTIONS or count!=1 or min(ct,opened)<=0 or min(ok,nok,run,org,down)<0
                    or total!=ok+nok or not all(math.isfinite(x) for x in (ct,opened,total,down,org))):
                raise _OpsError("Proveri podatke smene.")
            shares = _rw_ole_parts(parts,total,run,people,_rw_pair(row),False)
        except (ValueError,TypeError,KeyError,OverflowError) as exc:
            issues.append([d.isoformat(),p,q,m,shift,str(exc) if isinstance(exc,_OpsError) else "Proveri podatke."])
            continue
        year,cw,_ = d.isocalendar()
        for uid,pcs,minutes,*_counts in shares:
            ideal = pcs*ct/60
            line = [_ops_id((*key,uid)),d.isoformat(),year,cw,p,q,m,shift,uid,people[uid]["name"],
                    pcs,ct,minutes,ideal,ideal/minutes if minutes>0 else "",who,rev]
            rows.append(dict(zip(_OLE_SCHEMA[_OLE_ROWS],line)))
    return rows,issues


def _ole_same(a,b):
    return len(a)==len(b) and all(
        math.isclose(x,y,rel_tol=1e-10,abs_tol=1e-9)
        if isinstance(x,(int,float)) and isinstance(y,(int,float)) else x==y for x,y in zip(a,b))


def _ole_patch(sid, width, old, new):
    """Only write changed runs in the two managed result tabs. Always preserve header and extra columns."""
    requests = []
    n = min(len(new),len(old))
    i = 0
    while i<n:
        if _ole_same(old[i],new[i]):
            i+=1
            continue
        start = i
        while i<n and not _ole_same(old[i],new[i]):
            i+=1
        requests.append(_ole_update(sid,1+start,new[start:i]))
    if len(new)>len(old):
        requests.append(_ops_append(sid,new[n:]))
    elif len(old)>len(new):
        requests.append({"updateCells":{"range":{"sheetId":sid,"startRowIndex":len(new)+1,
            "endRowIndex":len(old)+1,"startColumnIndex":0,"endColumnIndex":width},"rows":[],"fields":"userEnteredValue"}})
    return requests


def _ole_materialize(state,index,old,people):
    rows,issues = _ole_build(state,index,people)
    if issues:
        raise _OpsError(f"Potrebna je provera {len(issues)} OLE veza. Prva je " + " · ".join(issues[0]))
    ids = _ole_tabs()
    tables = {_OLE_ROWS:[[r[k] for k in _OLE_SCHEMA[_OLE_ROWS]] for r in rows],_OLE_WEEK:_ole_weekly(rows)}
    requests = []
    for name,desired in tables.items():
        requests.extend(_ole_patch(ids[name],len(_OLE_SCHEMA[name]),old[name],desired))
    if requests:
        try:
            get_spreadsheet(_OLE_BOOK).batch_update({"requests":requests})
        finally:
            _ole_reports.clear()
            clear_google_sheets_read_cache()
        check = _ole_read(_OLE_ROWS,_OLE_WEEK)
        for name,data in tables.items():
            if len(data)!=len(check[name]) or any(not _ole_same(a,b) for a,b in zip(data,check[name])):
                raise _OpsError(f"Tab {name} nije potvrđen. Pokreni usklađivanje OLE.")
    return len(rows),len(tables[_OLE_WEEK])


def _ole_sync():
    if not (can_edit_module("OEE") or can_edit_module("Administration")):
        raise _OpsError("Potrebna je dozvola za izmenu.")
    with _ops_lock(),fresh_reads():
        state = _ops_state(live=True)
        current = _ole_read(*_OLE_SCHEMA)
        people = _ole_roster(current[_OLE_PEOPLE])
        if not state.ole_links and (current[_OLE_ROWS] or current[_OLE_WEEK]):
            raise _OpsError("OLE sadrži podatke, ali u ovoj OEE bazi nema dodela. Proveri izvor.")
        index = _ole_raw_index() if state.ole_links else {}
        return _ole_materialize(state,index,current,people)


def _ole_after_change(state):
    """The two spreadsheets cannot share a transaction. The OEE audit holds the recoverable assignment."""
    _ole_reports.clear()
    if not state.ole_links:
        return
    try:
        _ole_sync()
        st.session_state.pop("ops_ole_delayed",None)
    except Exception:
        st.session_state["ops_ole_delayed"] = True
        st.session_state["ops_ole_notice"] = True


def _ole_reconcile_ui():
    if st.session_state.get("ops_ole_delayed"):
        st.warning("OLE čeka usklađivanje. Proveri OEE redove pre daljih izmena. Ne unosi smenu ponovo.")
    if can_edit_module("OEE") or can_edit_module("Administration"):
        if st.button("Uskladi OLE iz potvrđenih smena",key="ops_ole_sync"):
            n,w = _ole_sync()
            st.session_state.pop("ops_ole_delayed",None)
            st.success(f"Potvrđeno u Google Sheets · zapisi rada {n} · nedeljni rezultati {w}.")


def _ole_check_inputs(rows, old, state, people, enabled):
    """Validate the entire shift including activation/assignment changes before any write."""
    seen = set()
    for item in rows:
        line,parts = item["line"],item["parts"]
        key = _ops_value_key(line)[2:]
        d,p,q,m,shift = key
        if key in seen or shift not in OEE_SHIFT_OPTIONS or int(line[8])!=1:
            raise _OpsError("Dozvoljena je samo jedna konkretna smena po mašini.")
        seen.add(key)
        if _ole_on(state.ole_policy,(p,q),d)!=enabled:
            raise _OpsError("OLE postavka je promenjena. Osveži podatke pre čuvanja.")
        if len(line)!=20:
            raise _OpsError("Nedostaju kolone RW i Scrap. Ponovo otvori unos.")
        for at in (9,10,11,18,19):
            _rw_int(line[at])
        pair = _rw_pair(line,True)
        _ops_guard_input(line,state)
        if min(line[9:14])<0 or line[9]+line[10]!=line[11] or line[12]+line[13]>line[7]:
            raise _OpsError(f"{m} · Proveri količine i vreme rada.")
        if enabled:
            try:
                item["parts"] = _rw_ole_parts(parts,line[11],round(line[7]-line[12]-line[13],6),people,pair,True)
            except _OpsError as e:
                raise _OpsError(f"{m} · {e}") from e
        elif parts:
            raise _OpsError("OLE je isključen za izabrani datum i proces.")
        if old.get((*key[:4],"All shifts")):
            raise _OpsError(f"{m} već ima istorijski zbirni unos. Ne možeš da dodaš smenu za isti dan.")
        if len(old.get(key,[]))>1:
            raise _OpsError(f"{m} · više postojećih redova za istu smenu.")
        existing = old.get(key,[])
        item["previous"] = (existing[0][0],tuple(existing[0][1]),state.ole_links.get(key)) if existing else None
    if not rows:
        raise _OpsError("Unesi podatke za najmanje jednu mašinu.")


def _ole_fingerprint(rows):
    return hashlib.sha256(repr([(i["line"],i["parts"],i["previous"],i["allocation"]) for i in rows]).encode()).hexdigest()


def _ole_save_batch(rows,enabled,confirmation=None):
    """Single atomic OEE write including operator references, then verified, repeatable OLE projection."""
    if not can_edit_module("OEE"):
        raise _OpsError("Nemaš dozvolu za unos.")
    with _ops_lock(),fresh_reads():
        if not rows or any(i["line"][16] not in OEE_SHIFT_OPTIONS for i in rows):
            raise _OpsError("Izaberi smenu i popuni bar jedan red.")
        if enabled and any(not i["parts"] for i in rows):
            raise _OpsError("Izaberi operatera za svaku popunjenu mašinu.")
        old_ole = _ole_read(*_OLE_SCHEMA) if enabled else {}
        people = _ole_roster(old_ole[_OLE_PEOPLE]) if enabled else {}
        ws = get_oee_input_ws()
        state,index = _ole_source_snapshot(ws)
        if enabled and not state.ole_links and (old_ole[_OLE_ROWS] or old_ole[_OLE_WEEK]):
            raise _OpsError("OLE sadrži podatke bez odgovarajućih dodela. Proveri OEE izvor pre prvog upisa.")
        _ole_check_inputs(rows,index,state,people,enabled)
        rev = uuid.uuid4().hex
        dup = [it for it in rows if it["previous"]]
        stamp = _ole_fingerprint(rows)
        if confirmation is not None and confirmation!=stamp:
            raise _OpsError("Unos ili sačuvani red se promenio. Ponovi proveru pre izmene.")
        if dup and not confirmation:
            return {"confirm":stamp,"duplicates":[(it["line"][5],it["previous"][0],
                      _rw_numbers(it["previous"][1]),_rw_numbers(it["line"])) for it in dup]}
        requests,addition,audit = [],[],[]
        for it in rows:
            line = it["line"]
            k = _ops_value_key(line)[2:]
            if it["previous"]:
                requests.append(_ole_update(ws.id,it["previous"][0]-1,[line]))
            else:
                addition.append(line)
            if enabled or k in state.ole_links:
                audit.append([_ops_clock(),_ops_who(),"OLE_ASSIGN",k[0].isoformat(),
                    state.catalog(k[0])[k[1:4]]["Machine_ID"],*k[1:4],"",
                    _rw_ole_payload(k[4],it["parts"]),rev])
        if addition:
            requests.append(_ops_append(ws.id,addition))
        if audit:
            requests.append(_ops_append(_ops_tabs()[_OP_LOG],audit))
        try:
            try:
                get_spreadsheet(OEE_SHEET_ID).batch_update({"requests":requests})
            finally:
                _ops_invalidate(only_production=not bool(audit))
            if audit:
                after,verify = _ole_source_snapshot(ws)
                _OP_RUN["state"] = after
            else:
                after,verify = state,_ole_raw_index(ws,writing=True)
            for it in rows:
                key = _ops_value_key(it["line"])
                matches = verify.get(key[2:],[])
                if len(matches)!=1 or _ops_differences(matches[0][1],it["line"]):
                    raise _OpsError("Nepotvrđen OEE red.")
                if audit and (enabled or key[2:] in state.ole_links):
                    link = after.ole_links.get(key[2:])
                    if not link or link[1]!=rev or link[0]!=it["parts"]:
                        raise _OpsError("Nepotvrđena dodela operatera.")
        except Exception as exc:
            st.session_state["ops_ole_delayed"] = bool(audit)
            for it in rows:
                _ops_receipt(_ops_value_key(it["line"]),ws,"uncertain",
                    "Upis nije potvrđen. Proveri stanje pre ponovnog čuvanja.",expected=it["line"])
            raise _OpsError("Provera upisa nije uspela. Polja su zadržana. Izaberi „Proveri u Google Sheets“. "
                            "Proveri i uzroke zastoja. Ako red postoji, nemoj ponovo upisivati proizvodnju.") from exc
        notes = []
        if audit:
            _ole_reports.clear()
            try:
                if not enabled:
                    old_ole = _ole_read(*_OLE_SCHEMA)
                    people = _ole_roster(old_ole[_OLE_PEOPLE])
                _ole_materialize(after,verify,old_ole,people)
                st.session_state.pop("ops_ole_delayed",None)
            except Exception:
                st.session_state["ops_ole_delayed"] = True
                notes.append("OEE je potvrđen. OLE čeka usklađivanje. Ne ponavljaj unos smene.")
        for it in rows:
            line = it["line"]
            key = _ops_value_key(line)
            pos,actual = verify[key[2:]][0]
            _ops_receipt(key,ws,"verified","Izmena potvrđena" if it["previous"] else "Novi unos potvrđen",
                         pos,actual,line)
            if it["previous"]:
                old_ct = normalize_float_value(it["previous"][1][6],None)
                if old_ct is not None and abs(old_ct-line[6])>1e-9:
                    try:
                        send_bn_change_email(dict(Date=line[0],Project=line[3],Process=line[4],Machine=line[5],
                                            Old_BN=old_ct,New_BN=line[6],Changed_By=line[15]))
                    except Exception:
                        notes.append(f"{line[5]} · Proveri obaveštenje o izmeni CT-a.")
            if it["previous"] or len(it["allocation"]):
                try:
                    replace_oee_allocation(*key[2:],it["allocation"])
                except Exception:
                    notes.append(f"{line[5]} · Upis pojedinačnih uzroka zastoja nije potvrđen.")
        return {"saved":len(rows),"notes":notes,"ole":bool(enabled and not st.session_state.get("ops_ole_delayed"))}




@st.cache_data(ttl=30,show_spinner=False)
def _ole_reports():
    data = _ole_read(_OLE_ROWS,_OLE_WEEK)
    records = []
    state = _ops_state()
    for idx,row in enumerate(data[_OLE_ROWS],2):
        if not row[0] or not row[-1]:
            raise _OpsError(f"Proveri OLE_INPUT, red {idx}.")
        item = dict(zip(_OLE_SCHEMA[_OLE_ROWS],row))
        item["Production_Date"] = _ops_day(item["Production_Date"])
        _rw_ole_enrich(item,state)
        records.append(item)
    return records,data[_OLE_WEEK]


def _ole_pct(x):
    return "—" if x is None or x=="" else f"{100*x:.2f}%".replace(".",",")


def _ole_period(view,today,rows):
    if view in ("Dashboard","Rang operatera","Report Generator","Podaci","Kompletnost"):
        view = st.radio("Period OLE",["Dnevno","Nedeljno","Mesečno","Godišnje"],index=1,
                        key="ops_ole_span",horizontal=True)
    if view=="Dnevno":
        start = st.date_input("Datum proizvodnje",today,format="DD.MM.YYYY",key="ops_ole_date")
        return start,start,view
    iso = view=="Nedeljno"
    years = {today.year,today.isocalendar()[0],today.year-1}
    for r in rows:
        d = r["Production_Date"]
        years.update([d.year,d.isocalendar()[0]])
    years = sorted(years,reverse=True)
    target = today.isocalendar()[0] if iso else today.year
    a,b = st.columns(2)
    year = a.selectbox("ISO godina" if iso else "Godina",years,index=years.index(target),key="ops_ole_year_"+view)
    if iso:
        w = date(year,12,28).isocalendar()[1]
        cw = b.selectbox("Nedelja",list(range(1,w+1)),index=min(today.isocalendar()[1],w)-1,
                         format_func=lambda c:f"CW{c:02d}",key=f"ops_ole_cw_{year}")
        start = date.fromisocalendar(year,cw,1)
        return start,start+timedelta(days=6),view
    if view=="Mesečno":
        months = "Januar Februar Mart April Maj Jun Jul Avgust Septembar Oktobar Novembar Decembar".split()
        month = b.selectbox("Mesec",list(range(1,13)),index=today.month-1,
                           format_func=lambda m:months[m-1],key="ops_ole_month")
        return date(year,month,1),date(year+int(month==12),1 if month==12 else month+1,1)-timedelta(days=1),view
    return date(year,1,1),date(year,12,31),view


def _ole_group(rows,key):
    groups = _ops_groups(list)
    for r in rows:
        groups[key(r)].append(r)
    return groups


def _ole_ranking(rows):
    result = []
    for uid,block in _ole_group(rows,lambda r:r["Operator_ID"]).items():
        n,shifts,qty,mins,ideal,ole,avg = _ole_summary(block)
        result.append({"ID":uid,"Operater":block[-1]["Operator_Name"],"OLE":ole,"Prosek pon–pet":avg,
                       "Dana":n,"Smena":shifts,"Prolazi":qty,**_rw_ole_totals(block),"Efektivno min":round(mins,2),"Idealno min":round(ideal,2)})
    return sorted(result,key=lambda r:r["OLE"] if r["OLE"]!="" else -1,reverse=True)


def _ole_matrix(rows):
    result = []
    for (y,cw,uid),block in sorted(_ole_group(rows,lambda r:(r["ISO_Year"],r["CW"],r["Operator_ID"])).items()):
        days = _ole_group(block,lambda r:_ops_day(r["Production_Date"]).weekday())
        rec = {"Godina":y,"CW":cw,"ID":uid,"Operater":block[-1]["Operator_Name"]}
        for i,label in enumerate(["Pon","Uto","Sre","Čet","Pet","Sub","Ned"]):
            rec[label] = _ole_summary(days.get(i,[]))[5]
        rec["Prosek pon–pet"],rec["OLE"] = _ole_summary(block)[6],_ole_summary(block)[5]
        rec.update({"Prolazi":sum(line["Pieces"] for line in block),**_rw_ole_totals(block)})
        result.append(rec)
    return result


def _ole_detail(rows):
    return [{"Datum":_ops_day(r["Production_Date"]).strftime("%d.%m.%Y"),"ID":r["Operator_ID"],
             "Operater":r["Operator_Name"],"Projekat":r["Project"],"Proces":r["Process"],"Mašina":r["Machine"],
             "Smena":r["Shift"],"Prolazi":r["Pieces"],**_rw_ole_totals([r]),"CT (s)":r["CT_s"],"Efektivno min":r["Effective_min"],
             "Idealno min":round(r["Ideal_min"],3),"OLE":r["OLE"]} for r in rows]


_OLE_PCT_COLUMNS = {"OLE","Prosek pon–pet","Pon","Uto","Sre","Čet","Pet","Sub","Ned"}


def _ole_table(records):
    frame = pd.DataFrame(records)
    for col in set(frame.columns)&_OLE_PCT_COLUMNS:
        frame[col] = frame[col].map(_ole_pct)
    st.dataframe(frame,hide_index=True,use_container_width=True)


def _ole_xlsx(rows,start,finish):
    import xlsxwriter
    output = BytesIO()
    with xlsxwriter.Workbook(output,{"in_memory":True,"strings_to_formulas":False,"strings_to_urls":False}) as book:
        head = book.add_format({"bold":True,"bg_color":"#123648","font_color":"white","valign":"vcenter"})
        pct = book.add_format({"num_format":"0.00%","font_color":"#126450"})
        for title,records in [("Po operateru",_ole_ranking(rows)),("Po nedeljama",_ole_matrix(rows)),
                              ("Rad po smenama",_ole_detail(rows))]:
            sh = book.add_worksheet(title)
            sh.hide_gridlines(2)
            sh.set_landscape()
            sh.fit_to_pages(1,0)
            sh.freeze_panes(3,2)
            sh.repeat_rows(0,2)
            cols = list(records[0])
            sh.merge_range(0,0,0,len(cols)-1,f"LIANBO   /   OLE      {start:%d.%m.%Y} – {finish:%d.%m.%Y}",head)
            sh.set_row(0,30)
            sh.merge_range(1,0,1,len(cols)-1,"Prolazi = OK + RW + Scrap. Fizički komadi = OK + Scrap. Prazna podela označava period sa ranijim unosima bez podele.")
            sh.write_row(2,0,cols,head)
            sh.set_row(2,23)
            sh.autofilter(2,0,len(records)+2,len(cols)-1)
            for j,col in enumerate(cols):
                sh.set_column(j,j,max(12,min(42,max(len(col)+4,max(len(str(r[col]))+2 for r in records)))))
            for i,rec in enumerate(records,3):
                for j,col in enumerate(cols):
                    sh.write(i,j,rec[col],pct if col in _OLE_PCT_COLUMNS else None)
    return output.getvalue()


def _ole_completeness(start,finish):
    state = _ops_state(live=True)
    index = _ole_raw_index()
    source = _ole_read(*_OLE_SCHEMA)
    people = _ole_roster(source[_OLE_PEOPLE])
    expected,issues = _ole_build(state,index,people)
    receipts = {}
    for row in source[_OLE_ROWS]:
        if row[0] in receipts:
            issues.append([row[1],*row[4:8],"Dupli OLE red"])
        receipts[row[0]] = row
    for r in expected:
        rec = [r[k] for k in _OLE_SCHEMA[_OLE_ROWS]]
        if not _ole_same(receipts.pop(rec[0],[]),rec):
            issues.append([r["Production_Date"],r["Project"],r["Process"],r["Machine"],r["Shift"],"Nedostaje ili se razlikuje OLE red"])
    for rec in receipts.values():
        issues.append([rec[1],*rec[4:8],"Zastareo OLE red"])
    recorded = {k[:4] for k in index}
    for (day,mid),event in state.daily.items():
        p,q,m = _ops_key(event)
        if (start<=day<=finish and event["Running"]=="YES" and _ole_on(state.ole_policy,(p,q),day)
                and (day,p,q,m) not in recorded):
            issues.append([day.isoformat(),p,q,m,"—","Aktivna mašina bez unosa za dan"])
    found = [r for r in issues if start<=_ops_day(r[0])<=finish]
    if found:
        st.warning(f"Za proveru u periodu · {len(found)}")
        st.dataframe(pd.DataFrame(found,columns=["Datum","Projekat","Proces","Mašina","Smena","Razlog"]),
                     use_container_width=True,hide_index=True)
    else:
        st.info("Za ovaj period nema neslaganja između sačuvanih dodela i OLE redova.")
    actual = source[_OLE_WEEK]
    weeks = _ole_weekly(expected)
    if len(weeks)!=len(actual) or any(not _ole_same(a,b) for a,b in zip(weeks,actual)):
        st.warning("Nedeljni list nije usklađen sa svim potvrđenim smenama.")
    _ole_reconcile_ui()


def _ole_pending(state,rows,weekly):
    # Detect an interrupted export even after another user signs in. No extra network request.
    expected = {}
    for key,(shares,rev,_) in state.ole_links.items():
        d,p,q,m,shift = key
        if not shares or not _ole_on(state.ole_policy,(p,q),d) or state.machine_status(d,(p,q,m))=="NO":
            continue
        for uid,_,_minutes,*_counts in shares:
            expected[_ops_id((*key,uid))] = rev
    if len(rows)!=len(expected) or any(expected.pop(r["Record_ID"],None)!=r["Revision"] for r in rows):
        return True
    check = _ole_weekly(rows)
    return len(check)!=len(weekly) or any(not _ole_same(x,y) for x,y in zip(check,weekly))


def _ole_long_shifts(rows):
    groups = _ole_group(rows,lambda r:(r["Operator_ID"],r["Production_Date"],r["Shift"]))
    return [(uid,d,shift,sum(r["Effective_min"] for r in block))
            for (uid,d,shift),block in groups.items()
            if len(block)>1 and sum(r["Effective_min"] for r in block)>480.00001]


def _ole_page():
    if not can_view_module("OEE"):
        raise _OpsError("Nemaš pristup OLE.")
    choices = ["Dashboard","Dnevno","Nedeljno","Mesečno","Godišnje","Rang operatera","Kompletnost",
               "Report Generator","Podaci","Operateri"]
    view = st.radio("OLE pregledi",choices,horizontal=True,label_visibility="collapsed",key="ops_ole_view")
    if st.button("↻ Osveži OLE",key="ops_ole_reload"):
        _ole_people.clear()
        _ole_reports.clear()
        _ole_tabs.clear()
        _ops_reload()
        st.rerun()
    if can_edit_module("OEE"):
        _ole_tabs()
    if view=="Operateri":
        _ole_people_ui()
        return
    rows,weekly = _ole_reports()
    if view!="Kompletnost" and (st.session_state.get("ops_ole_delayed") or _ole_pending(_ops_state(),rows,weekly)):
        st.warning("OLE podaci mogu biti nepotpuni. Osveži OLE i otvori Kompletnost pre korišćenja izveštaja.")
    if not rows and view!="Kompletnost":
        st.info("Još nema OLE rezultata. Operatere dodaj kroz OLE → Operateri. OLE se uključuje u Administration → Projekti → Pregled i izmena.")
        return
    today = _now_local().date()
    start,end,period = _ole_period(view,today,rows)
    if view=="Kompletnost":
        _ole_completeness(start,end)
        return
    people = {u:p["name"] for u,p in _ole_people().items()}
    people.update({r["Operator_ID"]:r["Operator_Name"] for r in rows})
    a,b,c = st.columns([1.3,1,1])
    uid = _ops_options("Operater",[""]+sorted(people,key=lambda u:people[u].casefold()),"ops_ole_pick",a,
                       format_func=lambda u:(u+" · "+people[u]) if u else "Svi operateri")
    chosen = [r for r in rows if not uid or r["Operator_ID"]==uid]
    p = _ops_options("Projekat",[""]+sorted({r["Project"] for r in chosen}),"ops_ole_proj",b,
                     format_func=lambda n:n or "Svi projekti")
    chosen = [r for r in chosen if not p or r["Project"]==p]
    q = _ops_options("Proces",[""]+sorted({r["Process"] for r in chosen}),"ops_ole_proc",c,
                     format_func=lambda n:n or "Svi procesi")
    chosen = sorted([r for r in chosen if (not q or r["Process"]==q) and start<=r["Production_Date"]<=end],
                    key=lambda r:(r["Production_Date"],r["Shift"],r["Machine"]))
    st.caption(f"{start:%d.%m.%Y} – {end:%d.%m.%Y} · OLE koristi sve pune prolaze (OK + RW + Scrap) i CT svake mašine. "
               "Od otvorenog vremena oduzimaju se svi zastoji i organizacioni gubici.")
    if not chosen:
        st.info("Za izabrani period i filtere nema OLE zapisa.")
        return
    days,shifts,pcs,mins,ideal,ole,avg = _ole_summary(chosen)
    metrics = st.columns(4)
    for col,title,value in zip(metrics,["OLE po vremenu","Prolazi","Efektivni sati","Idealni sati"],
                               [_ole_pct(ole),f"{pcs:g}",_sr_num(mins/60),_sr_num(ideal/60)]):
        col.metric(title,value)
    counts = _rw_ole_totals(chosen)
    if counts["RW"] is None:
        st.caption("Period sadrži unose bez podele. Broj prolaza i OLE su dostupni. Podela je prikazana po smenama gde postoji.")
    else:
        st.caption(" · ".join(f"{k} {_sr_num(v)}" for k,v in counts.items()))
    long_shifts = _ole_long_shifts(chosen)
    if long_shifts:
        first = long_shifts[0]
        st.warning(f"Proveri raspodelu vremena na više mašina. Broj smena sa preko 480 minuta po operateru je {len(long_shifts)}. "
                   f"Prva je {first[0]} · {first[1]:%d.%m.%Y} · {first[2]} · {_sr_num(first[3])} min.")
    if any(r["OLE"]!="" and r["OLE"]>1 for r in chosen):
        st.caption("Rezultati iznad 100% ostaju vidljivi. Proveri CT, minute i količine.")
    if any(not r["Effective_min"] for r in chosen):
        st.caption("Smene bez efektivnih minuta ostaju u detaljima i izostavljaju se iz proseka.")
    if view=="Report Generator":
        st.download_button("Preuzmi OLE Excel",_ole_xlsx(chosen,start,end),
                           file_name=f"OLE_{start:%Y%m%d}_{end:%Y%m%d}.xlsx",
                           mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
    if view in ("Podaci","Dnevno"):
        _ole_table(_ole_detail(chosen))
        if view=="Podaci":
            return
    if view!="Rang operatera" and period!="Dnevno":
        key = (lambda r:r["Production_Date"].strftime("%Y-%m")) if period=="Godišnje" else (
            lambda r:r["Production_Date"].isoformat())
        groups = _ole_group(chosen,key)
        values = [_ole_summary(block)[5] for block in groups.values()]
        if any(v!="" for v in values):
            fig = go.Figure(go.Bar(x=list(groups),y=[100*v if v!="" else None for v in values],
                            marker_color="#53C995",text=[_ole_pct(v) for v in values],textposition="outside"))
            fig.update_layout(height=300,margin=dict(l=12,r=12,t=20,b=20),yaxis_ticksuffix="%",
                              yaxis_rangemode="tozero",xaxis_type="category")
            st.plotly_chart(fig,use_container_width=True,key="ops_ole_trend")
    if period=="Nedeljno" and view!="Rang operatera":
        st.markdown("#### OLE po danima")
        _ole_table(_ole_matrix(chosen))
        st.caption("Prosek pon–pet je prosta sredina dnevnih rezultata kao u Excelu. OLE za period uključuje sve radne dane.")
    if view=="Rang operatera" or not uid:
        st.markdown("#### Rezultati operatera")
        _ole_table(_ole_ranking(chosen))
    mixed = _ole_group(chosen,lambda r:(r["Project"],r["Process"]))
    if len(mixed)>1 or uid:
        st.markdown("#### Po projektima i procesima")
        _ole_table([{"Projekat":scope[0],"Proces":scope[1],"Efektivno min":round(vals[3],2),
                    "Prolazi":vals[2],**_rw_ole_totals(block),"OLE":vals[5]} for scope,block in mixed.items() for vals in [_ole_summary(block)]])



def _ole_nav():
    s = st.session_state
    edit = can_edit_module("OEE")
    pages = ([(_OP_PLAN,"Aktivne mašine"),("OEE Input","Unos")] if edit else []) + [("OEE","OEE"),("OLE","OLE")]
    if s.get("ops_entry_view") not in dict(pages):
        s["ops_entry_view"] = pages[0][0]
    active = s["ops_entry_view"]
    st.markdown("""<style>
    div[class*="st-key-ops_main_"] button {min-height:40px;border-radius:8px}
    div[class*="st-key-ops_main_"] button[kind="primary"] {
    background:#123932!important;color:#D9FFF0!important;border:1px solid #29896F!important;
    border-bottom:3px solid #67E9B6!important;box-shadow:none!important}
    </style>""",unsafe_allow_html=True)
    for i,(column,(page,label)) in enumerate(zip(st.columns(len(pages)),pages)):
        column.button(label,key="ops_main_"+str(i),type="primary" if active==page else "secondary",
                      on_click=_ole_go,args=(page,),use_container_width=True)
    if s.pop("ops_ole_notice",False):
        st.warning("OLE čeka usklađivanje. Otvori OLE → Kompletnost.")
    return active


def _ole_go(view):
    s = st.session_state
    last = s.get("ops_entry_scope")
    if last and view in (_OP_PLAN,"OEE Input") and not s.get("ops_entry_link"):
        s["ops_entry_link"] = (view,*last,None)
    _ops_entry_switch(view)


def _ole_template(state,day,p,q,shift,names,people):
    template = {}
    for (d,pr,proc,m,ss),(split,rev,user) in state.ole_links.items():
        if (pr,proc,ss)!=(p,q,shift) or m not in names or d>=day or not split:
            continue
        if not _ole_on(state.ole_policy,(pr,proc),d) or state.machine_status(d,(pr,proc,m))=="NO":
            continue
        if m not in template or template[m][0]<d:
            template[m] = (d,[uid for uid,_,_,*_counts in split if people.get(uid,{}).get("active")])
    return template


def _ole_inspect(day,p,q,names,shift,enabled):
    ws,_ = open_first_existing_worksheet(get_client(),OEE_SHEET_ID,OEE_INPUT_SHEET_NAMES)
    index = _ole_raw_index(ws)
    details = {}
    unavailable = False
    if enabled:
        try:
            data = _ole_read(*_OLE_SCHEMA)
            state = _ops_state(live=True)
            expected,issues = _ole_build(state,index,_ole_roster(data[_OLE_PEOPLE]))
            actual = {row[0]:row for row in data[_OLE_ROWS]}
            actual_week = {tuple(row[:3]):row for row in data[_OLE_WEEK]}
            wanted_week = {tuple(row[:3]):row for row in _ole_weekly(expected)}
            targets = _ole_group(expected,lambda r:(r["Production_Date"],r["Project"],r["Process"],r["Machine"],r["Shift"]))
            for m in names:
                key = (day.isoformat(),p,q,m,shift)
                rows = targets.get(key,[])
                n = sum(1 for row in data[_OLE_ROWS] if (row[1],*row[4:8])==key)
                if not rows or n!=len(rows):
                    continue
                ok = True
                for row in rows:
                    wk = (row["ISO_Year"],row["CW"],row["Operator_ID"])
                    if not _ole_same(actual.get(row["Record_ID"],[]),[row[k] for k in _OLE_SCHEMA[_OLE_ROWS]]) or not _ole_same(
                            actual_week.get(wk,[]),wanted_week[wk]):
                        ok = False
                        break
                if ok:
                    details[m] = [r["Operator_ID"]+" · "+r["Operator_Name"] for r in rows]
        except Exception:
            unavailable = True
    for m in names:
        proof = _ops_proof_key(day,p,q,m,shift)
        matches = index.get(proof[2:],[])
        last = _ops_proofs().get(proof,{})
        target = last.get("expected")
        note = ""
        if enabled and matches:
            note = ("OLE i nedelja potvrđeni · " + ", ".join(details[m])) if details.get(m) else (
                "OLE dokument trenutno ne mogu da proverim." if unavailable else
                "OLE red ili nedeljni rezultat nije potvrđen. Proveri OLE → Kompletnost.")
        if index.get((day,p,q,m,"All shifts")) or len(matches)>1:
            _ops_receipt(proof,ws,"uncertain","Proveri istorijski zbirni unos ili duple smene.",expected=target)
        elif not matches:
            _ops_receipt(proof,ws,"missing","Za izabranu smenu nema unosa.",expected=target)
        else:
            num,stored = matches[0]
            dif = _ops_differences(stored,target) if target else []
            result = "changed" if dif else "verified" if target else "found"
            status = "Promenjena polja · "+", ".join(dif) if dif else "Pronađen OEE red"
            if note and details.get(m):
                status += " · "+note
                note = ""
            _ops_receipt(proof,ws,result,status,num,stored,target,note)


def _ole_rotation(prefix,operators,people,total,effective,rw=0,scrap=0):
    if len(operators)<=1:
        return [[u,total,effective,rw,scrap] for u in operators]
    parts = []
    st.caption(f"Rotacija · {total} prolaza, od toga RW {rw} i Scrap {scrap} · {effective:g} min. Poslednji dobija ostatak.")
    for u in operators[:-1]:
        cols = st.columns([2,1,1]+([1] if rw else [])+([1] if scrap else []))
        cols[0].write(u+" · "+people[u]["name"])
        n = cols[1].number_input("Svi prolazi",min_value=0,value=0,step=1,key=prefix+"_qty_"+u)
        mins = cols[2].number_input("Efektivno min",min_value=0.0,value=0.0,step=1.0,key=prefix+"_minutes_"+u)
        a = cols[3].number_input("Od toga RW",min_value=0,value=0,step=1,key=prefix+"_rw_"+u) if rw else 0
        b = cols[-1].number_input("Od toga Scrap",min_value=0,value=0,step=1,key=prefix+"_scrap_"+u) if scrap else 0
        parts.append([u,n,mins,a,b])
    qty,remaining,r,s = [round(val-sum(item[k] for item in parts),6) for k,val in enumerate((total,effective,rw,scrap),1)]
    last = operators[-1]
    st.caption(f"{last} · {people[last]['name']} · {qty} prolaza · OK {qty-r-s} · RW {r} · Scrap {s} · {remaining:g} min")
    return parts+[[last,qty,remaining,r,s]]


def _ole_grid(state,day,p,q,names,machines,shift):
    s = st.session_state
    enabled = _ole_on(state.ole_policy,(p,q),day)
    people,roster_unavailable = {},False
    if enabled:
        try:
            people = _ole_people()
        except Exception:
            roster_unavailable = True
            st.warning("Spisak operatera nije dostupan. Ponovi čitanje preko OLE → Osveži OLE. Možeš proveriti OEE redove.")
    ids = sorted((u for u,e in people.items() if e["active"]),key=lambda u:people[u]["name"].casefold())
    scope = _ops_id((_ops_who(),day,p,q,shift,state.token(day,p,q),enabled,s.get("ops_grid_n",0)))
    if s.get("ops_dupe_scope")!=scope:
        s.pop("ops_dup_current",None)
        s["ops_dupe_scope"] = scope
    prefixes = {m:"ops_grid_"+scope+"_"+_ops_id(m) for m in names}
    receipt = s.pop("ops_grid_feedback",None)
    if receipt:
        status = " · OLE i nedeljni rezultati potvrđeni" if receipt["ole"] else ""
        st.success(f"Google Sheets · Potvrđeno OEE redova {receipt['saved']}{status}.")
        for msg in receipt["notes"]:
            st.warning(msg)
    if s.get("ops_ole_delayed"):
        _ole_reconcile_ui()
    if enabled:
        left,right = st.columns([2,1])
        left.caption("OLE je uključen. Za rotaciju izaberi više operatera na istoj mašini.")
        if not ids and not roster_unavailable:
            st.warning("Nema aktivnih operatera. Otvori OLE → Operateri i dodaj ID i ime.")
        if right.button("Preuzmi raspored",disabled=not ids,key="ops_copy_staff_"+scope,use_container_width=True):
            copied = []
            for m,(dt,who) in _ole_template(state,day,p,q,shift,names,people).items():
                key = prefixes[m]+"_who"
                if who and not s.get(key):
                    s[key] = who
                    copied.append(f"{m} ({dt:%d.%m.})")
            st.info("Preuzeti operateri · "+", ".join(copied) if copied else "Nema prethodnog rasporeda za dopunu.")
    else:
        st.caption("OLE je isključen za ovaj proces i datum. Čuva se samo OEE.")
    st.caption("OK i Scrap su konačni ishodi. U RW upiši svaki dodatni pun prolaz kroz liniju. "
               "Ako komad prođe iz drugog pokušaja, unesi OK 1, RW 1, Scrap 0.")
    st.caption("Prazne mašine se preskaču. Za smenu bez proizvodnje unesi 0 u OK. Vreme je u minutima.")
    try:
        events = load_all_downtime_events()
    except Exception:
        events = None
        st.warning("Prijave zastoja nisu dostupne. Proveri vezu pre čuvanja.")
    drafts = []
    for m in names:
        config = machines[m]
        ct,opened,target = [float(config[k]) for k in ("CT","1 shift","Target")]
        pref = prefixes[m]
        logged = oi.events_for_shift(events,day,p,q,m,shift) if events is not None else oi.normalize_events(None)
        with st.container(border=True):
            head,who = st.columns([1.35,1]) if enabled else (st,None)
            head.markdown(f"**{m}**")
            head.caption(f"CT {ct:g} s · Target {target:g} · Otvoreno {opened:g} min")
            operators = []
            if enabled and not roster_unavailable:
                operators = who.multiselect("Operater",ids,format_func=lambda i:i+" · "+people[i]["name"],
                                           key=pref+"_who",placeholder="ID ili ime")
            cols = st.columns([1,1,1,1,1.15,1.2]+([1.2] if enabled else []))
            vals = [cols[i].number_input(label,min_value=0,step=1,value=None,key=pref+"_"+k,placeholder="—")
                    for i,(k,label) in enumerate((("ok","OK"),("rw","RW"),("scrap","Scrap"),("down","Zastoj"),("org","Org. gubici")))]
            touched = any(x is not None for x in vals)
            ok,rw,scrap,down,org = [int(x or 0) for x in vals]
            passes = ok+rw+scrap
            run = round(opened-down-org,6)
            oee = ok*ct/60/(opened-org) if opened>org else None
            ole = passes*ct/60/run if run>0 else None
            cols[5].metric("OEE mašine",_ole_pct(oee) if touched and run>=0 else "—")
            if enabled:
                cols[6].metric("OLE smene",_ole_pct(ole) if touched else "—")
            if touched:
                st.caption(f"Fizički komadi {ok+scrap} · Ukupno prolaza {passes} · RW {rw} · Scrap {scrap}")
            if logged is not None and not logged.empty:
                st.caption(f"Prijave tehničara · {float(logged['Minutes'].sum()):g} min. Uključi ih u ukupne minute.")
                with st.expander(f"Prijave · {m}"):
                    st.dataframe(logged[[k for k in ("Loss_Type","Cause","Minutes","Start_Time","End_Time") if k in logged]],
                                 hide_index=True,use_container_width=True)
            if touched:
                if enabled and not operators and not roster_unavailable:
                    st.warning(f"{m} · Izaberi operatera.")
                if run<0 or (enabled and not run and passes):
                    st.warning("Proveri ukupno trajanje gubitaka i količine.")
                elif enabled and run==0:
                    st.caption("Bez efektivnih minuta. OLE se izostavlja iz proseka.")
                elif enabled and ole is not None and ole>1:
                    st.caption("OLE je iznad 100%. Proveri CT, količine i gubitke.")
                parts = _ole_rotation(pref,operators,people,passes,run,rw,scrap)
                alloc = render_oee_cause_rows(down,org,logged,pref)
                line = build_oee_row(day,p,q,m,ct,target,opened,1,ok,scrap,down,org,
                            rw=rw,submitted_by=get_current_oee_submitter(),shift=shift,included_shifts=[_oee_included_shifts_text(shift)])
                drafts.append(dict(line=line,parts=parts,logged=logged,causes=alloc))
    install_select_on_focus()
    save,check = st.columns([2,1])
    blocked = not drafts or events is None or (enabled and any(not r["parts"] for r in drafts))
    submitted = save.button("Sačuvaj smenu",key="ops_grid_save",type="primary",use_container_width=True,
                            disabled=blocked)
    inspect = check.button("Proveri u Google Sheets",key="ops_grid_check",use_container_width=True)
    if submitted or inspect:
        s.pop("ops_dup_current",None)
    if inspect:
        _ole_inspect(day,p,q,names,shift,enabled)
    pending = s.get("ops_dup_current")
    yes = False
    if pending:
        st.warning("Sledeće smene već postoje. Proveri vrednosti pre zamene. Ostali popunjeni redovi će se dodati.")
        st.dataframe(pd.DataFrame(pending["duplicates"],columns=["Mašina","Red","Postojeći unos","Novi unos"]),
                     hide_index=True,use_container_width=True)
        a,b = st.columns(2)
        yes = a.button("Potvrdi izmene i sačuvaj",key="ops_confirm_batch",disabled=blocked)
        if b.button("Odustani",key="ops_cancel_batch"):
            s.pop("ops_dup_current",None)
            st.rerun()
    if submitted or yes:
        s.pop("ops_dup_current",None)
        causes = load_downtime_causes()
        errors = []
        for item in drafts:
            row = item["line"]
            _ops_proofs().pop(_ops_value_key(row),None)
            if enabled and not item["parts"]:
                errors.append(f"{row[5]} · Izaberi operatera.")
            check = oi.check_allocation(row[12],row[13],item["logged"],item["causes"],causes)
            errors.extend(f"{row[5]} · {msg}" for msg in check["errors"])
            item["allocation"] = check.get("allocation",[])
        if errors:
            for msg in errors:
                st.warning(msg)
        else:
            outcome = _ole_save_batch(drafts,enabled,pending["confirm"] if yes else None)
            if "confirm" in outcome:
                s["ops_dup_current"] = outcome
            else:
                s["ops_grid_feedback"] = outcome
                s["ops_grid_n"] = s.get("ops_grid_n",0)+1
            st.rerun()
    for m in names:
        key = _ops_proof_key(day,p,q,m,shift)
        if key in _ops_proofs():
            _ops_show_receipt(key)




if selected_module == "Administration":
    render_administration_module()
    st.stop()

if selected_module in ["Work Tickets", "My Tasks"]:
    render_work_tickets_module()

if selected_module == "Uprava":
    render_uprava_module()
    st.stop()

if selected_module == "OEE":
    if not can_view_module("OEE"):
        st.error("Nemaš dozvolu za OEE modul.")
        st.stop()
    can_edit_oee = can_edit_module("OEE")
    if not can_edit_oee:
        st.info("Imaš pristup pregledima OEE i OLE. Za unos je potrebna dozvola za izmenu.")

    try:
        oee_master = _ops_state().master()
    except Exception as exc:
        _ops_message(exc)
        _ops_refresh_button("init")
        st.stop()
    if oee_master.empty and not can_edit_oee:
        st.warning("Registar nema aktivnih mašina. Otvori Administration → Mašine.")
        st.stop()

    # OEE input must stay fast. Do not load full OEE_INPUT/dashboard data unless user opens an analysis page.
    oee_df, oee_missing = pd.DataFrame(), []
    st.markdown("""
    <style>
    div[data-testid="stRadio"] > label { display: none !important; }
    div[data-testid="stRadio"] div[role="radiogroup"] {
        display: flex !important;
        flex-direction: row !important;
        flex-wrap: wrap !important;
        gap: 0.35rem 0.75rem !important;
        width: 100% !important;
    }
    div[data-testid="stRadio"] div[role="radiogroup"] label {
        width: auto !important;
        min-width: max-content !important;
        white-space: nowrap !important;
        writing-mode: horizontal-tb !important;
        word-break: normal !important;
    }

    </style>
    """, unsafe_allow_html=True)
    oee_pages = ["Dashboard", "Daily", "Weekly", "Monthly", "Yearly", "Machine Ranking", "Raw Data"]
    if can_edit_oee and not st.session_state.get("ops_ole_boot"):
        try:
            _ole_tabs()
            st.session_state["ops_ole_boot"] = True
        except Exception:
            st.session_state["ops_ole_boot"] = "failed"
            st.warning("Proveri pristup OLE dokumentu u OLE → Operateri. Procesi bez OLE ostaju dostupni.")
    hub = _ole_nav()
    if hub!="OEE":
        try:
            if hub=="OLE":
                _ole_page()
            else:
                _ops_entry()
        except Exception as exc:
            _ops_message(exc)
            _ops_refresh_button("hub")
        st.stop()
    oee_pages.insert(oee_pages.index("Raw Data"), "Maintenance")
    oee_pages.insert(oee_pages.index("Machine Ranking"), "Report Generator")
    oee_pages.insert(oee_pages.index("Report Generator"), _OP_CHECK)
    if can_see_iwon():
        oee_pages.append("IWON")
    if st.session_state.get("oee_page_selector") not in oee_pages:
        st.session_state["oee_page_selector"] = oee_pages[0]
    oee_page_labels = {
        "Dashboard": "📊 Dashboard", "Daily": "Dnevno", "Weekly": "Nedeljno",
        "Monthly": "Mesečno", "Yearly": "Godišnje", "Machine Ranking": "🏆 Rang mašina", "Raw Data": "🗂 Podaci",
        "IWON": "🔒 IWON", "Maintenance": "🔧 Zastoji vs održavanje",
        _OP_CHECK: "✅ Kompletnost",
        "Report Generator": "📥 Report Generator",
    }
    oee_page = st.radio("OEE page", oee_pages, horizontal=True, label_visibility="collapsed", key="oee_page_selector",
                        format_func=lambda page: oee_page_labels.get(page, page))
    render_oee_drill_trail(oee_page)

    _ops_clear_pending()
    if oee_page == _OP_CHECK:
        try:
            _ops_check_page()
        except Exception as exc:
            _ops_message(exc)
        st.stop()
    if oee_master.empty:
        st.info("Dodaj mašine u Administration → Mašine da bi izveštaji bili dostupni.")
        st.stop()
    if oee_page == "Report Generator":
        render_oee_report_generator(oee_master)
        st.stop()

    if oee_page == "IWON":
        render_iwon_view()
        st.stop()
    if oee_page == "Maintenance":
        st.subheader("Zastoji: OEE unos naspram forme održavanja")
        render_downtime_compare_page()
        st.stop()

    try:
        oee_df, oee_missing = load_oee_input()
    except Exception as exc:
        _ops_message(exc)
        _ops_refresh_button("analysis_error")
        st.stop()

    planned_dates = {d for d in _ops_state().dates if d <= _now_local().date()}
    period_page = oee_page in ("Weekly", "Dashboard") or (planned_dates and oee_page in ("Daily", "Monthly", "Yearly"))
    if oee_df.empty and not period_page:
        if oee_page == "Dashboard":
            st.info("Još nema OEE podataka u OEE_INPUT.")
        if oee_page == "Daily": st.info("Još nema OEE podataka.")
        if oee_page == "Weekly": st.info("Još nema OEE podataka.")
        if oee_page == "Monthly": st.info("Još nema OEE podataka.")
        if oee_page == "Yearly": st.info("Još nema OEE podataka.")
        if oee_page == "Machine Ranking": st.info("Još nema OEE podataka.")
        if oee_page == "Raw Data": st.info("Još nema OEE podataka.")
    else:
        # Cached OEE data is treated as read-only; avoid duplicating the complete history on every rerun.
        oee_base = oee_df
        if sidebar_visible:
            st.sidebar.header("OEE filteri")
            st.sidebar.caption("OEE filteri su pomereni na samu OEE stranicu, pored datuma/CW/meseca/godine.")

        if oee_base.empty and not period_page:
            st.warning("Nema OEE podataka za izabrane filtere.")
        else:
            if oee_page == "Dashboard":
                st.subheader("OEE — izabrani period")
                st.caption("OEE se računa za jedan projekat i jedan proces. „Mašina = Sve“ daje OEE celog procesa i poređenje mašina.")
                range_dates = [_now_local().date(), *planned_dates]
                if not oee_base.empty:
                    range_dates.extend([oee_base["Datum"].min().date(), oee_base["Datum"].max().date()])
                oee_min, oee_max = min(range_dates), max(range_dates)
                dashboard_range = st.date_input(
                    "Raspon datuma",
                    value=(oee_min, oee_max),
                    min_value=oee_min,
                    max_value=oee_max,
                    format="DD.MM.YYYY",
                    key="oee_dashboard_date_range_inline",
                )
                dashboard_base = oee_base.copy()
                if isinstance(dashboard_range, tuple) and len(dashboard_range) == 2:
                    dashboard_base = dashboard_base[(dashboard_base["Datum"] >= pd.to_datetime(dashboard_range[0])) & (dashboard_base["Datum"] <= pd.to_datetime(dashboard_range[1]))]
                dashboard_base, dashboard_project, dashboard_process, dashboard_machine_filter, dashboard_metric_col = render_oee_inline_filters(
                    dashboard_base, "oee_dashboard_inline", _ops_catalog_period(dashboard_base, *dashboard_range)
                    if isinstance(dashboard_range, tuple) and len(dashboard_range) == 2 else oee_master)
                if dashboard_metric_col == "IWON_OEE_%":
                    show_iwon_period_view(
                        dashboard_base,
                        dashboard_project,
                        dashboard_process,
                        dashboard_machine_filter,
                        "Selected period",
                        "iwon_dashboard",
                        ["Godina", "Week"],
                        "Week",
                    )
                else:
                    show_oee_clean_view(
                        dashboard_base,
                        dashboard_metric_col,
                        dashboard_machine_filter,
                        "Selected period",
                        ["Datum"],
                        "Datum",
                        "oee_dashboard_clean",
                        page_name="Dashboard",
                        ctx=oee_period_context(
                            oee_base, dashboard_base, "range", dashboard_project, dashboard_process, dashboard_machine_filter,
                            dashboard_range[0] if isinstance(dashboard_range, tuple) and len(dashboard_range) == 2 else oee_min,
                            dashboard_range[1] if isinstance(dashboard_range, tuple) and len(dashboard_range) == 2 else oee_max,
                            "izabrani period",
                        ),
                    )

            if oee_page == "Daily":
                st.subheader("OEE — dnevno")
                st.caption("OEE se računa za jedan projekat i jedan proces. „Mašina = Sve“ daje OEE celog procesa i poređenje mašina.")

                available_daily_dates = sorted(set(oee_base["Datum"].dropna().dt.date.tolist()) | planned_dates)
                col_date, col_rest = st.columns([1, 4])
                with col_date:
                    selected_daily_date = st.selectbox(
                        "Izaberi datum",
                        options=available_daily_dates,
                        **_oee_index_kwargs("oee_daily_selected_date", available_daily_dates),
                        format_func=lambda d: pd.to_datetime(d).strftime("%d.%m.%Y"),
                        key="oee_daily_selected_date",
                    )
                day_oee_base = oee_base[oee_base["Datum"].dt.date == selected_daily_date].copy()
                with col_rest:
                    day_oee_base, daily_project, daily_process, daily_machine_filter, daily_metric_col = render_oee_inline_filters(
                        day_oee_base, "oee_daily_inline", _ops_catalog_period(day_oee_base, selected_daily_date, selected_daily_date))
                date_label = pd.to_datetime(selected_daily_date).strftime("%d.%m.%Y")
                if daily_metric_col == "IWON_OEE_%":
                    show_iwon_period_view(
                        day_oee_base,
                        daily_project,
                        daily_process,
                        daily_machine_filter,
                        date_label,
                        "iwon_daily",
                    )
                else:
                    show_oee_daily_bar_view(
                        day_oee_base,
                        daily_metric_col,
                        daily_machine_filter,
                        date_label,
                        "oee_daily_clean",
                        ctx=oee_period_context(oee_base, day_oee_base, "day", daily_project, daily_process,
                                               daily_machine_filter, selected_daily_date, selected_daily_date, date_label),
                    )

            if oee_page == "Weekly":
                st.subheader("OEE — nedeljno")
                st.caption("OEE se računa za jedan projekat i jedan proces. „Mašina = Sve“ daje OEE celog procesa i poređenje mašina.")

                _ops_refresh_button("weekly")
                week_options = _ops_week_choices(oee_base)
                col_week, col_rest = st.columns([1, 4])
                with col_week:
                    selected_week = st.selectbox(
                        "Izaberi CW",
                        options=week_options,
                        **_oee_index_kwargs("oee_weekly_selected_week", week_options),
                        format_func=lambda x: f"{x[0]}-CW{str(x[1]).zfill(2)}",
                        key="oee_weekly_selected_week",
                    )
                week_base = oee_base[(oee_base["Godina"] == selected_week[0]) & (oee_base["Week"] == selected_week[1])].copy()
                with col_rest:
                    week_base, weekly_project, weekly_process, weekly_machine_filter, weekly_metric_col = render_oee_inline_filters(
                        week_base, "oee_weekly_inline", _ops_catalog_period(
                            week_base, date.fromisocalendar(*selected_week, 1), date.fromisocalendar(*selected_week, 7)))
                week_label = f"{selected_week[0]}-CW{str(selected_week[1]).zfill(2)}"
                if weekly_metric_col == "IWON_OEE_%":
                    _ops_coverage_notice(week_base, dict(project=weekly_project, process=weekly_process, machine=weekly_machine_filter,
                        start=date.fromisocalendar(*selected_week, 1), end=date.fromisocalendar(*selected_week, 7)), "weekly_iwon")
                    st.caption(
                        "OEE IWON = sačuvani management target scenario. "
                        "Prikazuju se samo Target OEE / Availability / Performance / Q-rate; "
                        "Actual i Improvement nisu prikazani."
                    )
                    try:
                        # IMPORTANT: Weekly IWON is read-only. It always reads the saved OEE_IWON sheet.
                        # Generation/refresh is performed only from Administration.
                        show_iwon_week_view(
                            selected_week[0], selected_week[1],
                            weekly_project, weekly_process,
                            weekly_machine_filter,
                        )
                    except Exception as e:
                        st.warning(str(e))
                else:
                    show_oee_clean_view(
                        week_base,
                        weekly_metric_col,
                        weekly_machine_filter,
                        week_label,
                        ["Datum"],
                        "Datum",
                        "oee_weekly_clean",
                        page_name="Weekly",
                        ctx=oee_period_context(
                            oee_base, week_base, "week", weekly_project, weekly_process, weekly_machine_filter,
                            oi.week_start(*selected_week), oi.week_start(*selected_week) + pd.Timedelta(days=6), week_label,
                        ),
                    )

            if oee_page == "Monthly":
                st.subheader("OEE — mesečno")
                st.caption("OEE se računa za jedan projekat i jedan proces. „Mašina = Sve“ daje OEE celog procesa i poređenje mašina.")

                month_options_df = oee_base[["Calendar_Year", "Mesec"]].drop_duplicates().sort_values(["Calendar_Year", "Mesec"])
                month_options = [(int(r.Calendar_Year), int(r.Mesec)) for r in month_options_df.itertuples(index=False)]
                month_options = sorted(set(month_options) | {(d.year, d.month) for d in planned_dates})
                col_month, col_rest = st.columns([1, 4])
                with col_month:
                    selected_month_oee = st.selectbox(
                        "Izaberi mesec",
                        options=month_options,
                        **_oee_index_kwargs("oee_monthly_selected_month", month_options),
                        format_func=lambda x: f"{x[0]}-{str(x[1]).zfill(2)}",
                        key="oee_monthly_selected_month",
                    )
                month_base = oee_base[(oee_base["Calendar_Year"] == selected_month_oee[0]) & (oee_base["Mesec"] == selected_month_oee[1])].copy()
                with col_rest:
                    month_start = pd.Timestamp(*selected_month_oee, 1)
                    month_base, monthly_project, monthly_process, monthly_machine_filter, monthly_metric_col = render_oee_inline_filters(
                        month_base, "oee_monthly_inline", _ops_catalog_period(month_base, month_start, month_start + pd.offsets.MonthEnd(0)))
                month_label = f"{selected_month_oee[0]}-{str(selected_month_oee[1]).zfill(2)}"
                if monthly_metric_col == "IWON_OEE_%":
                    show_iwon_period_view(
                        month_base,
                        monthly_project,
                        monthly_process,
                        monthly_machine_filter,
                        month_label,
                        "iwon_monthly",
                        ["Godina", "Week"],
                        "Week",
                    )
                else:
                    show_oee_clean_view(
                        month_base,
                        monthly_metric_col,
                        monthly_machine_filter,
                        month_label,
                        ["Godina", "Week"],
                        "Week",
                        "oee_monthly_clean",
                        page_name="Monthly",
                        ctx=oee_period_context(
                            oee_base, month_base, "month", monthly_project, monthly_process, monthly_machine_filter,
                            pd.Timestamp(selected_month_oee[0], selected_month_oee[1], 1),
                            pd.Timestamp(selected_month_oee[0], selected_month_oee[1], 1) + pd.offsets.MonthEnd(0), month_label,
                        ),
                    )

            if oee_page == "Yearly":
                st.subheader("OEE — godišnje")
                st.caption("OEE se računa za jedan projekat i jedan proces. „Mašina = Sve“ daje OEE celog procesa i poređenje mašina.")

                year_options = sorted(oee_base["Calendar_Year"].dropna().astype(int).unique().tolist())
                year_options = sorted(set(year_options) | {d.year for d in planned_dates})
                col_year, col_rest = st.columns([1, 4])
                with col_year:
                    selected_year_oee = st.selectbox(
                        "Izaberi godinu",
                        options=year_options,
                        **_oee_index_kwargs("oee_yearly_selected_year", year_options),
                        key="oee_yearly_selected_year",
                    )
                year_base = oee_base[oee_base["Calendar_Year"] == selected_year_oee].copy()
                with col_rest:
                    year_base, yearly_project, yearly_process, yearly_machine_filter, yearly_metric_col = render_oee_inline_filters(
                        year_base, "oee_yearly_inline", _ops_catalog_period(
                            year_base, date(selected_year_oee, 1, 1), date(selected_year_oee, 12, 31)))
                year_label = str(selected_year_oee)
                if yearly_metric_col == "IWON_OEE_%":
                    show_iwon_period_view(
                        year_base,
                        yearly_project,
                        yearly_process,
                        yearly_machine_filter,
                        year_label,
                        "iwon_yearly",
                        ["Calendar_Year", "Mesec"],
                        "Mesec",
                    )
                else:
                    show_oee_clean_view(
                        year_base,
                        yearly_metric_col,
                        yearly_machine_filter,
                        year_label,
                        ["Calendar_Year", "Mesec"],
                        "Mesec",
                        "oee_yearly_clean",
                        page_name="Yearly",
                        ctx=oee_period_context(
                            oee_base, year_base, "year", yearly_project, yearly_process, yearly_machine_filter,
                            pd.Timestamp(int(selected_year_oee), 1, 1), pd.Timestamp(int(selected_year_oee), 12, 31), year_label,
                        ),
                    )

            if oee_page == "Machine Ranking":
                st.subheader("Rang mašina")
                st.caption("Filteri: Datum → Project → Process → Machine. Ako je Machine = ALL, prikazuje ranking. Ako izabereš jednu mašinu, prikazuje detalj te mašine.")

                ranking_dates = sorted(oee_base["Datum"].dropna().dt.date.unique().tolist())
                selected_ranking_date = st.selectbox(
                    "Datum",
                    options=ranking_dates,
                    index=len(ranking_dates) - 1 if ranking_dates else 0,
                    format_func=lambda d: pd.to_datetime(d).strftime("%d.%m.%Y"),
                    key="oee_ranking_date_filter",
                )

                ranking_base = oee_base[oee_base["Datum"].dt.date == selected_ranking_date].copy()

                col_rank_project, col_rank_process, col_rank_machine, col_rank_by = st.columns(4)

                with col_rank_project:
                    rank_project_options = ["ALL"] + sorted(ranking_base["Project"].dropna().unique().tolist())
                    selected_rank_project = st.selectbox("Project", rank_project_options, key="oee_ranking_project_filter")

                if selected_rank_project != "ALL":
                    ranking_base = ranking_base[ranking_base["Project"] == selected_rank_project]

                with col_rank_process:
                    rank_process_options = ["ALL"] + sorted(ranking_base["Process"].dropna().unique().tolist())
                    selected_rank_process = st.selectbox("Process", rank_process_options, key="oee_ranking_process_filter")

                if selected_rank_process != "ALL":
                    ranking_base = ranking_base[ranking_base["Process"] == selected_rank_process]

                with col_rank_machine:
                    rank_machine_options = ["ALL"] + sorted(ranking_base["Machine"].dropna().unique().tolist())
                    selected_rank_machine = st.selectbox("Machine", rank_machine_options, key="oee_ranking_machine_filter")

                if selected_rank_machine != "ALL":
                    ranking_base = ranking_base[ranking_base["Machine"] == selected_rank_machine]

                rank_by_map = {
                    "Machine OEE CT": "Machine_OEE_CT_%",
                    "Plant OEE CT": "Plant_OEE_CT_%",
                    "Machine OEE Target": "Machine_OEE_Target_%",
                    "Plant OEE Target": "Plant_OEE_Target_%",
                    "Availability": "Machine_Availability_%",
                    "Performance": "Machine_Performance_CT_%",
                    "Q-rate": "Quality_%",
                }
                with col_rank_by:
                    selected_rank_by_label = st.selectbox("Rank by", list(rank_by_map.keys()), key="oee_ranking_rank_by_filter")
                selected_rank_by_col = rank_by_map[selected_rank_by_label]

                date_label = pd.to_datetime(selected_ranking_date).strftime("%d.%m.%Y")

                if ranking_base.empty:
                    st.warning("Nema OEE podataka za izabrane Machine Ranking filtere.")
                elif selected_rank_machine == "ALL":
                    ranking_oee = aggregate_oee(ranking_base, ["Project", "Process", "Machine"])
                    ranking_oee = ranking_oee.sort_values(selected_rank_by_col, ascending=False).reset_index(drop=True)
                    ranking_oee["Rank"] = range(1, len(ranking_oee) + 1)
                    ranking_oee["Project_Process_Machine"] = (
                        ranking_oee["Project"].astype(str) + " | " +
                        ranking_oee["Process"].astype(str) + " | " +
                        ranking_oee["Machine"].astype(str)
                    )

                    st.markdown(f"### Rang · {selected_rank_by_label} · {date_label}")
                    ranking_oee["Rank_Label"] = (
                        ranking_oee["Project"].astype(str) + " · " + ranking_oee["Process"].astype(str) + " · " + ranking_oee["Machine"].astype(str)
                    )
                    picked_rank = plot_oee_ranking(
                        ranking_oee, "Rank_Label", selected_rank_by_col,
                        f"Rang mašina po {selected_rank_by_label} · {date_label}",
                        "oee_machine_ranking_filtered_chart", selectable=True,
                    )
                    rank_drill_metric = {"Availability": "a", "Performance": "p", "Q-rate": "q"}.get(selected_rank_by_label, "oee")
                    rank_metric_col = selected_rank_by_col if rank_drill_metric == "oee" else "Machine_OEE_CT_%"
                    if picked_rank:
                        picked_row = ranking_oee[ranking_oee["Rank_Label"] == picked_rank].iloc[0]
                        picked_rows = ranking_base[
                            (ranking_base["Project"].astype(str) == str(picked_row["Project"]))
                            & (ranking_base["Process"].astype(str) == str(picked_row["Process"]))
                            & (ranking_base["Machine"].astype(str) == str(picked_row["Machine"]))
                        ]
                        render_oee_detail_card(picked_rows, rank_drill_metric, rank_metric_col, f"{picked_rank} · {date_label}")
                    else:
                        st.caption("Klikni mašinu u rangu — ispod se otvaraju njeni detalji.")

                    table_cols = [
                        "Rank", "Project", "Process", "Machine",
                        "Machine_OEE_CT_%", "Plant_OEE_CT_%",
                        "Machine_OEE_Target_%", "Plant_OEE_Target_%",
                        "Machine_Availability_%", "Machine_Performance_CT_%", "Quality_%",
                        "Open_Time", "Down_Time", "Organisational_Loss",
                        "OK_pcs", "RW", "Scrap", "Physical_pcs", "Legacy_NOK", "Total_Pcs", "Records",
                    ]
                    table_cols = [c for c in table_cols if c in ranking_oee.columns]
                    st.dataframe(format_oee_percent_columns(ranking_oee[table_cols]), use_container_width=True)

                else:
                    machine_detail = aggregate_oee(ranking_base, ["Project", "Process", "Machine"])
                    detail_row = machine_detail.iloc[0]
                    title = f"{detail_row['Project']} | {detail_row['Process']} | {detail_row['Machine']} | {date_label}"

                    st.markdown(f"### Machine Detail | {title}")
                    d1, d2, d3, d4 = st.columns(4)
                    d1.metric("Machine OEE CT %", round(float(detail_row["Machine_OEE_CT_%"]), 2))
                    d2.metric("Plant OEE CT %", round(float(detail_row["Plant_OEE_CT_%"]), 2))
                    d3.metric("Machine OEE Target %", round(float(detail_row["Machine_OEE_Target_%"]), 2))
                    d4.metric("Plant OEE Target %", round(float(detail_row["Plant_OEE_Target_%"]), 2))

                    show_gauge_row([
                        ("Machine OEE CT", detail_row["Machine_OEE_CT_%"]),
                        ("Plant OEE CT", detail_row["Plant_OEE_CT_%"]),
                        ("Machine OEE Target", detail_row["Machine_OEE_Target_%"]),
                        ("Plant OEE Target", detail_row["Plant_OEE_Target_%"]),
                    ], "oee_machine_detail_filtered_chart")

                    raw_machine_rows = ranking_base.copy()
                    raw_machine_rows["Datum"] = raw_machine_rows["Datum"].dt.strftime("%d.%m.%Y")
                    st.dataframe(format_oee_percent_columns(raw_machine_rows), use_container_width=True)

            if oee_page == "Raw Data":
                st.caption("Prolazi = OK + RW + Scrap. Stari NOK bez podele se ne pripisuje škartu. Broj fizičkih komada je tada nepoznat.")
                st.subheader("Svi OEE unosi")
                raw_show = oee_base.copy()
                raw_show["Datum"] = raw_show["Datum"].dt.strftime("%d.%m.%Y")
                st.dataframe(format_oee_percent_columns(raw_show), use_container_width=True)

if selected_module == "KPI Process":
    can_edit_kpi = can_edit_module("KPI Process")
    try:
        if can_edit_kpi and st.sidebar.button("Sync latest KPI activity", key="kpi_manual_activity_sync"):
            clear_all_activity_sync_state()
            manual_sync = sync_all_activities(force=True)
            if manual_sync.get("status") == "ok":
                st.sidebar.success(
                    "KPI sync završen: "
                    f"{manual_sync.get('total_added', 0)} novih zapisa "
                    f"({manual_sync.get('downtime_added', 0)} zastoja)."
                )
                ignored_names = manual_sync.get("downtime_ignored_names", [])
                if ignored_names:
                    with st.sidebar.expander(
                        f"Ignorisana imena van aplikacije ({len(ignored_names)})"
                    ):
                        st.write(ignored_names)
                if manual_sync.get("errors"):
                    with st.sidebar.expander("Sync upozorenja"):
                        st.write(manual_sync["errors"])
            else:
                st.sidebar.error("KPI sync nije uspeo.")
                st.sidebar.write(manual_sync.get("errors", []))
        activity_status = get_all_activities_status()
        if activity_status.get("initialized"):
            # Entries saved in Forms / Work Tickets / downtime appear in KPI
            # within ~2 minutes (immediately after a Work Ticket save).
            with st.spinner("Osvežavam nove unose..."):
                auto_sync = ensure_activities_synced()
            if auto_sync.get("status") not in (None, "ok", "fresh", "session_cached"):
                st.warning("Automatsko osvežavanje KPI unosa trenutno nije uspelo; prikazani su poslednji sačuvani podaci.")
                if is_admin_user(current_user):
                    with st.expander("Detalji sinhronizacije"):
                        st.write(auto_sync.get("errors", []))
        all_activities_df, df_kpi, kpi_missing = build_kpi_dataset()
        if all_activities_df.empty:
            st.warning("ALL_ACTIVITIES mora prvo da bude inicijalizovan od strane administratora.")
            if is_admin_user(current_user) and can_edit_kpi:
                if st.button("Initialize ALL_ACTIVITIES", key="initialize_all_activities_from_kpi", use_container_width=True):
                    clear_all_activity_sync_state()
                    migration = sync_all_activities(force=True)
                    st.session_state["_all_activities_migration_report"] = migration
                    st.rerun()
            st.stop()
        if df_kpi is not None and int(df_kpi.attrs.get("dropped_rows", 0) or 0) > 0 and is_admin_user(current_user):
            st.caption(f"Napomena: {int(df_kpi.attrs.get('dropped_rows', 0))} zapisa u ALL_ACTIVITIES nema čitljiv datum ili vreme i nisu uračunati.")
    except Exception as e:
        df_kpi = None
        kpi_missing = ["Google API / KPI load error"]
        kpi_load_error = e

    if df_kpi is None:
        st.error("Ne mogu da učitam KPI podatke. Ako je Google limit privremeno dostignut, sačekaj oko minut; aplikacija sada automatski usporava i ponavlja zahtev.")
        if "kpi_load_error" in locals():
            st.write(kpi_load_error)
        st.stop()
    if kpi_missing:
        st.error(f"Nedostaju KPI kolone: {kpi_missing}")
        st.stop()

    df_base = df_kpi.copy()
    st.sidebar.header("KPI filteri")
    min_date = df_base["Radni_dan"].min().date()
    max_date = df_base["Radni_dan"].max().date()
    use_date_range = st.sidebar.checkbox("Koristi raspon datuma", value=False, key="kpi_use_date_range")
    if use_date_range:
        date_range = st.sidebar.date_input("Raspon datuma", value=(min_date, max_date), min_value=min_date, max_value=max_date, format="DD.MM.YYYY", key="kpi_date_range")
        if isinstance(date_range, tuple) and len(date_range) == 2:
            start_date = pd.to_datetime(date_range[0])
            end_date = pd.to_datetime(date_range[1])
        else:
            start_date = pd.to_datetime(min_date)
            end_date = pd.to_datetime(max_date)
        df_base = df_base[(df_base["Radni_dan"] >= start_date) & (df_base["Radni_dan"] <= end_date)]

    izvori = ["Svi"] + sorted(df_base["Izvor"].dropna().astype(str).unique().tolist())
    selected_source = st.sidebar.selectbox("Izvor podataka", izvori, key="kpi_source")
    df_for_options = df_base.copy()
    if selected_source != "Svi":
        df_for_options = df_for_options[df_for_options["Izvor"] == selected_source]

    godine = ["Sve"] + sorted(df_for_options["Godina"].dropna().astype(int).unique().tolist())
    selected_year = st.sidebar.selectbox("Godina", godine, key="kpi_year")
    if selected_year != "Sve":
        df_for_options = df_for_options[df_for_options["Godina"] == selected_year]
    meseci = ["Svi"] + sorted(df_for_options["Mesec"].dropna().astype(int).unique().tolist())
    selected_month = st.sidebar.selectbox("Mesec", meseci, key="kpi_month")
    if selected_month != "Svi":
        df_for_options = df_for_options[df_for_options["Mesec"] == selected_month]
    tehnicari = ["Svi"] + sorted(df_for_options["Tehničar/Inženjer"].dropna().unique().tolist())
    selected_tech = st.sidebar.selectbox("Tehničar", tehnicari, key="kpi_tech")
    kategorije = ["Sve"] + sorted(df_for_options["Kategorija rada"].dropna().unique().tolist())
    selected_category = st.sidebar.selectbox("Kategorija rada", kategorije, key="kpi_category")

    df = df_base.copy()
    if selected_source != "Svi": df = df[df["Izvor"] == selected_source]
    if selected_year != "Sve": df = df[df["Godina"] == selected_year]
    if selected_month != "Svi": df = df[df["Mesec"] == selected_month]
    if selected_tech != "Svi": df = df[df["Tehničar/Inženjer"] == selected_tech]
    if selected_category != "Sve": df = df[df["Kategorija rada"] == selected_category]

    df_compare = df_base.copy()
    if selected_source != "Svi": df_compare = df_compare[df_compare["Izvor"] == selected_source]
    if selected_year != "Sve": df_compare = df_compare[df_compare["Godina"] == selected_year]
    if selected_month != "Svi": df_compare = df_compare[df_compare["Mesec"] == selected_month]
    if selected_category != "Sve": df_compare = df_compare[df_compare["Kategorija rada"] == selected_category]

    if df.empty:
        st.warning("Nema KPI podataka za izabrane filtere.")
        st.stop()

    effective_hours = df["Duration_Hours"].sum()
    active_days = df[["Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
    work_hours = len(active_days) * 8
    activities = len(df)
    utilization = effective_hours / work_hours * 100 if work_hours > 0 else 0
    activities_per_hour = activities / work_hours if work_hours > 0 else 0
    undocumented_time = max(work_hours - effective_hours, 0)
    expected_activities = max(len(active_days) * TARGET_ACTIVITIES_PER_DAY, 1)
    activity_factor = min(activities / expected_activities, 1) * 100
    efficiency = activities_per_hour

    period_min = df["Radni_dan"].min()
    period_max = df["Radni_dan"].max()
    scope_text = f"{period_min.strftime('%d.%m.%Y')} – {period_max.strftime('%d.%m.%Y')}"
    scope_parts = [selected_tech if selected_tech != "Svi" else "svi tehničari"]
    if selected_category != "Sve":
        scope_parts.append(selected_category)
    if selected_source != "Svi":
        scope_parts.append(selected_source)
    target_aph = TARGET_ACTIVITIES_PER_DAY / 8.0
    undocumented_share = (undocumented_time / work_hours * 100) if work_hours > 0 else 0
    kpi_tiles_html = ui.section("Ključni pokazatelji", f"{scope_text} · {', '.join(scope_parts)}") + ui.kpi_grid([
        ui.kpi_card("Efektivni sati", ui.format_number(effective_hours, 1), "h", "info",
                    f"{len(active_days)} radnih dana · {df['Tehničar/Inženjer'].nunique()} tehn."),
        ui.kpi_card("Radni sati", ui.format_number(work_hours, 0), "h", "neutral", "8 h po radnom danu"),
        ui.kpi_card("Iskorišćenost", ui.format_number(utilization, 1), "%", ui.status_for(utilization, 85),
                    "cilj 85 %", progress=utilization),
        ui.kpi_card("Aktivnosti", ui.format_number(activities, 0), "", "info",
                    f"očekivano ≥ {ui.format_number(expected_activities, 0)}"),
        ui.kpi_card("Aktivnosti / sat", ui.format_number(activities_per_hour, 2), "", ui.status_for(activities_per_hour, target_aph),
                    f"cilj {ui.format_number(target_aph, 2)}"),
        ui.kpi_card("Nedokumentovano", ui.format_number(undocumented_time, 1), "h",
                    "ok" if undocumented_share <= 15 else ("warn" if undocumented_share <= 30 else "alarm"),
                    f"{ui.format_number(undocumented_share, 0)} % radnog vremena", progress=undocumented_share),
    ])

    daily = df.groupby("Radni_dan").agg(Effective_Hours=("Duration_Hours", "sum"), Activities=("Duration_Hours", "count"), Technicians=("Tehničar/Inženjer", "nunique")).reset_index()
    daily["Work_Hours"] = daily["Technicians"] * 8
    daily["Utilization_%"] = daily["Effective_Hours"] / daily["Work_Hours"] * 100
    daily["Activities_Per_Hour"] = (daily["Activities"] / daily["Work_Hours"]).fillna(0)
    daily["Efficiency_%"] = daily["Activities_Per_Hour"]
    daily["Undocumented_Time"] = (daily["Work_Hours"] - daily["Effective_Hours"]).clip(lower=0)

    monthly = df.groupby(["Godina", "Mesec"]).agg(Effective_Hours=("Duration_Hours", "sum"), Activities=("Duration_Hours", "count")).reset_index()
    monthly_days = df[["Godina", "Mesec", "Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
    monthly_work = monthly_days.groupby(["Godina", "Mesec"]).size().reset_index(name="Active_Days")
    monthly = monthly.merge(monthly_work, on=["Godina", "Mesec"], how="left")
    monthly["Work_Hours"] = monthly["Active_Days"] * 8
    monthly["Utilization_%"] = monthly["Effective_Hours"] / monthly["Work_Hours"] * 100
    monthly["Activities_Per_Hour"] = (monthly["Activities"] / monthly["Work_Hours"]).fillna(0)
    monthly["Efficiency_%"] = monthly["Activities_Per_Hour"]
    monthly["Undocumented_Time"] = (monthly["Work_Hours"] - monthly["Effective_Hours"]).clip(lower=0)

    yearly = df.groupby("Godina").agg(Effective_Hours=("Duration_Hours", "sum"), Activities=("Duration_Hours", "count")).reset_index()
    yearly_days = df[["Godina", "Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
    yearly_work = yearly_days.groupby("Godina").size().reset_index(name="Active_Days")
    yearly = yearly.merge(yearly_work, on="Godina", how="left")
    yearly["Work_Hours"] = yearly["Active_Days"] * 8
    yearly["Utilization_%"] = yearly["Effective_Hours"] / yearly["Work_Hours"] * 100
    yearly["Activities_Per_Hour"] = (yearly["Activities"] / yearly["Work_Hours"]).fillna(0)
    yearly["Efficiency_%"] = yearly["Activities_Per_Hour"]
    yearly["Undocumented_Time"] = (yearly["Work_Hours"] - yearly["Effective_Hours"]).clip(lower=0)

    category = df.groupby("Kategorija rada").agg(Effective_Hours=("Duration_Hours", "sum"), Activities=("Duration_Hours", "count")).reset_index()

    tech_all = df_compare.groupby("Tehničar/Inženjer").agg(Effective_Hours=("Duration_Hours", "sum"), Activities=("Duration_Hours", "count")).reset_index()
    tech_days = df_compare[["Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
    tech_work = tech_days.groupby("Tehničar/Inženjer").size().reset_index(name="Active_Days")
    tech_all = tech_all.merge(tech_work, on="Tehničar/Inženjer", how="left")
    tech_all["Work_Hours"] = tech_all["Active_Days"] * 8
    tech_all["Utilization_%"] = tech_all["Effective_Hours"] / tech_all["Work_Hours"] * 100
    tech_all["Activities_Per_Hour"] = (tech_all["Activities"] / tech_all["Work_Hours"]).fillna(0)
    tech_all["Efficiency_%"] = tech_all["Activities_Per_Hour"]
    tech_all["Undocumented_Time"] = (tech_all["Work_Hours"] - tech_all["Effective_Hours"]).clip(lower=0)

    pareto = df.groupby("Opis aktivnosti").agg(Total_Hours=("Duration_Hours", "sum"), Count=("Duration_Hours", "count")).reset_index().sort_values("Total_Hours", ascending=False)
    pareto["Cumulative_%"] = pareto["Total_Hours"].cumsum() / pareto["Total_Hours"].sum() * 100 if pareto["Total_Hours"].sum() > 0 else 0

    active_technicians = load_active_technicians()
    default_alert_day = df_base["Radni_dan"].max().date()
    daily_tech_all_base = df_base.groupby(["Radni_dan", "Tehničar/Inženjer"]).agg(Total_Hours=("Duration_Hours", "sum"), Activities=("Duration_Hours", "count")).reset_index()

    # =====================================================
    # DETAIL VIEW DATASET FOR DAILY / MONTHLY / YEARLY TABS
    # =====================================================
    # This base keeps the same year / month / category filters, but lets each overview tab
    # choose "Svi" or one specific technician directly inside the tab.
    df_overview_base = df_base.copy()
    if selected_year != "Sve":
        df_overview_base = df_overview_base[df_overview_base["Godina"] == selected_year]
    if selected_month != "Svi":
        df_overview_base = df_overview_base[df_overview_base["Mesec"] == selected_month]
    if selected_category != "Sve":
        df_overview_base = df_overview_base[df_overview_base["Kategorija rada"] == selected_category]

    overview_tech_options = ["Svi"] + sorted(df_overview_base["Tehničar/Inženjer"].dropna().unique().tolist())
    overview_default_index = overview_tech_options.index(selected_tech) if selected_tech in overview_tech_options else 0

    def filter_overview_by_technician(source_df, technician):
        result = source_df.copy()
        if technician != "Svi":
            result = result[result["Tehničar/Inženjer"] == technician]
        return result

    def build_daily_summary(source_df):
        if source_df.empty:
            return pd.DataFrame(columns=["Radni_dan", "Effective_Hours", "Activities", "Technicians", "Work_Hours", "Utilization_%", "Activity_Factor_%", "Efficiency_%", "Undocumented_Time"])
        result = source_df.groupby("Radni_dan").agg(
            Effective_Hours=("Duration_Hours", "sum"),
            Activities=("Duration_Hours", "count"),
            Technicians=("Tehničar/Inženjer", "nunique"),
        ).reset_index()
        result["Work_Hours"] = result["Technicians"] * 8
        result["Utilization_%"] = result["Effective_Hours"] / result["Work_Hours"] * 100
        result["Activities_Per_Hour"] = (result["Activities"] / result["Work_Hours"]).fillna(0)
        result["Efficiency_%"] = result["Activities_Per_Hour"]
        result["Undocumented_Time"] = (result["Work_Hours"] - result["Effective_Hours"]).clip(lower=0)
        return result

    def build_monthly_summary(source_df):
        if source_df.empty:
            return pd.DataFrame(columns=["Godina", "Mesec", "Effective_Hours", "Activities", "Active_Days", "Work_Hours", "Utilization_%", "Activity_Factor_%", "Efficiency_%", "Undocumented_Time"])
        result = source_df.groupby(["Godina", "Mesec"]).agg(
            Effective_Hours=("Duration_Hours", "sum"),
            Activities=("Duration_Hours", "count"),
        ).reset_index()
        work_days = source_df[["Godina", "Mesec", "Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
        work = work_days.groupby(["Godina", "Mesec"]).size().reset_index(name="Active_Days")
        result = result.merge(work, on=["Godina", "Mesec"], how="left")
        result["Work_Hours"] = result["Active_Days"] * 8
        result["Utilization_%"] = result["Effective_Hours"] / result["Work_Hours"] * 100
        result["Activities_Per_Hour"] = (result["Activities"] / result["Work_Hours"]).fillna(0)
        result["Efficiency_%"] = result["Activities_Per_Hour"]
        result["Undocumented_Time"] = (result["Work_Hours"] - result["Effective_Hours"]).clip(lower=0)
        return result

    def build_yearly_summary(source_df):
        if source_df.empty:
            return pd.DataFrame(columns=["Godina", "Effective_Hours", "Activities", "Active_Days", "Work_Hours", "Utilization_%", "Activity_Factor_%", "Efficiency_%", "Undocumented_Time"])
        result = source_df.groupby("Godina").agg(
            Effective_Hours=("Duration_Hours", "sum"),
            Activities=("Duration_Hours", "count"),
        ).reset_index()
        work_days = source_df[["Godina", "Tehničar/Inženjer", "Radni_dan"]].drop_duplicates()
        work = work_days.groupby("Godina").size().reset_index(name="Active_Days")
        result = result.merge(work, on="Godina", how="left")
        result["Work_Hours"] = result["Active_Days"] * 8
        result["Utilization_%"] = result["Effective_Hours"] / result["Work_Hours"] * 100
        result["Activities_Per_Hour"] = (result["Activities"] / result["Work_Hours"]).fillna(0)
        result["Efficiency_%"] = result["Activities_Per_Hour"]
        result["Undocumented_Time"] = (result["Work_Hours"] - result["Effective_Hours"]).clip(lower=0)
        return result

    # KPI navigation fix: Streamlit st.tabs renders all tab bodies in the DOM, which became slow and visually stacked with the custom CSS.
    # Use a single persistent radio navigation and render only the selected KPI panel.
    kpi_tab_names = ["Dashboard", "Dnevni pregled", "Mesečni pregled", "Godišnji pregled", "Poređenje tehničara", "Kategorije", "Pareto", "Ranking", "Data Quality", "Technician Evaluation", "Alerts", "Export"]
    if can_edit_kpi:
        kpi_tab_names.insert(9, "Admin Panel")
    if "kpi_selected_tab" not in st.session_state or st.session_state["kpi_selected_tab"] not in kpi_tab_names:
        st.session_state["kpi_selected_tab"] = "Dashboard"

    # Two-level navigation: a few clear sections, then the page inside the
    # section (12 flat buttons were hard to scan, especially on phones).
    KPI_PAGE_LABELS = {
        "Dashboard": "Pregled", "Dnevni pregled": "Dnevno", "Mesečni pregled": "Mesečno", "Godišnji pregled": "Godišnje",
        "Poređenje tehničara": "Poređenje tehničara", "Kategorije": "Kategorije", "Pareto": "Pareto", "Ranking": "Rang lista",
        "Technician Evaluation": "Ocena tehničara", "Alerts": "Alarmi", "Admin Panel": "Tehničari i ciljevi",
        "Data Quality": "Kvalitet podataka", "Export": "Izvoz",
    }
    KPI_SECTIONS = [
        ("📈 Pregled", ["Dashboard", "Dnevni pregled", "Mesečni pregled", "Godišnji pregled"]),
        ("🔍 Analiza", ["Poređenje tehničara", "Kategorije", "Pareto", "Ranking"]),
        ("🧑‍🔧 Tehničari", ["Technician Evaluation", "Alerts", "Admin Panel"]),
        ("🗂 Podaci", ["Data Quality", "Export"]),
    ]
    KPI_SECTIONS = [(label, [p for p in pages if p in kpi_tab_names]) for label, pages in KPI_SECTIONS]
    KPI_SECTIONS = [(label, pages) for label, pages in KPI_SECTIONS if pages]
    section_labels = [label for label, _ in KPI_SECTIONS]
    current_page = st.session_state["kpi_selected_tab"]
    current_section = next((label for label, pages in KPI_SECTIONS if current_page in pages), section_labels[0])
    if st.session_state.get("kpi_section_radio") not in section_labels:
        st.session_state["kpi_section_radio"] = current_section
    chosen_section = st.radio(
        "KPI sekcija", section_labels,
        horizontal=True, label_visibility="collapsed", key="kpi_section_radio",
    )
    section_pages = dict(KPI_SECTIONS)[chosen_section]
    page_key = "kpi_page_radio_" + re.sub(r"[^a-z0-9]+", "_", chosen_section.lower())
    default_page = current_page if current_page in section_pages else section_pages[0]
    if st.session_state.get(page_key) not in section_pages:
        st.session_state[page_key] = default_page
    if len(section_pages) > 1:
        selected_kpi_tab = st.radio(
            "KPI stranica", section_pages,
            format_func=lambda page: KPI_PAGE_LABELS.get(page, page),
            horizontal=True, label_visibility="collapsed", key=page_key,
        )
    else:
        selected_kpi_tab = section_pages[0]
    st.session_state["kpi_selected_tab"] = selected_kpi_tab
    if chosen_section in ("📈 Pregled", "🔍 Analiza"):
        st.markdown(kpi_tiles_html, unsafe_allow_html=True)

    if selected_kpi_tab == 'Dashboard':
        st.markdown(ui.section("Iskorišćenost po danima", "efektivno vs. raspoloživo vreme"), unsafe_allow_html=True)
        fig_dashboard_util = create_line_chart(daily, "Radni_dan", "Utilization_%", "Iskorišćenost po danu", "%", 1, target=85)
        st.plotly_chart(fig_dashboard_util, use_container_width=True, key="kpi_dashboard_utilization")
        fig_dashboard_hours = create_grouped_bar(daily, "Radni_dan", ["Effective_Hours", "Work_Hours", "Undocumented_Time"], "Sati po danu", "h", 1)
        st.plotly_chart(fig_dashboard_hours, use_container_width=True, key="kpi_dashboard_hours")
        st.markdown(ui.section("Struktura rada"), unsafe_allow_html=True)
        col1, col2 = st.columns(2)
        with col1:
            fig_dashboard_category = create_pie_chart(category)
            st.plotly_chart(fig_dashboard_category, use_container_width=True, key="kpi_dashboard_category")
        with col2:
            fig_dashboard_activities = create_grouped_bar(daily, "Radni_dan", ["Activities"], "Broj aktivnosti po danu", "aktivnosti", 0, target=TARGET_ACTIVITIES_PER_DAY * max(int(daily["Technicians"].median()) if not daily.empty else 1, 1))
            st.plotly_chart(fig_dashboard_activities, use_container_width=True, key="kpi_dashboard_activities")

    if selected_kpi_tab == 'Dnevni pregled':
        st.subheader("Dnevni pregled")
        daily_tech_view = st.selectbox(
            "Prikaži dnevni pregled za tehničara",
            options=overview_tech_options,
            index=overview_default_index,
            key="daily_technician_view",
        )
        daily_view_df = filter_overview_by_technician(df_overview_base, daily_tech_view)
        daily_view = build_daily_summary(daily_view_df)
        if daily_view.empty:
            st.warning("Nema dnevnih podataka za izabranog tehničara i filtere.")
        else:
            st.caption(f"Prikaz: {'svi tehničari' if daily_tech_view == 'Svi' else daily_tech_view}")
            fig_daily_efficiency = create_line_chart(daily_view, "Radni_dan", "Efficiency_%", "Aktivnosti po satu – po danu", "aktivnosti/h", 2, target=TARGET_ACTIVITIES_PER_DAY / 8.0)
            st.plotly_chart(fig_daily_efficiency, use_container_width=True, key="kpi_daily_efficiency")
            fig_daily_utilization = create_line_chart(daily_view, "Radni_dan", "Utilization_%", "Iskorišćenost po danu", "%", 1, target=85)
            st.plotly_chart(fig_daily_utilization, use_container_width=True, key="kpi_daily_utilization")
            fig_daily_activities = create_grouped_bar(daily_view, "Radni_dan", ["Activities"], "Broj aktivnosti po danu", "aktivnosti", 0)
            st.plotly_chart(fig_daily_activities, use_container_width=True, key="kpi_daily_activities")
            fig_daily_hours = create_grouped_bar(daily_view, "Radni_dan", ["Effective_Hours", "Work_Hours", "Undocumented_Time"], "Sati po danu", "h", 1)
            st.plotly_chart(fig_daily_hours, use_container_width=True, key="kpi_daily_hours")
            st.dataframe(daily_view, use_container_width=True)

    if selected_kpi_tab == 'Mesečni pregled':
        st.subheader("Mesečni pregled")
        monthly_tech_view = st.selectbox(
            "Prikaži mesečni pregled za tehničara",
            options=overview_tech_options,
            index=overview_default_index,
            key="monthly_technician_view",
        )
        monthly_view_df = filter_overview_by_technician(df_overview_base, monthly_tech_view)
        monthly_view = build_monthly_summary(monthly_view_df)
        if monthly_view.empty:
            st.warning("Nema mesečnih podataka za izabranog tehničara i filtere.")
        else:
            st.caption(f"Prikaz: {'svi tehničari' if monthly_tech_view == 'Svi' else monthly_tech_view}")
            fig_monthly_efficiency = create_line_chart(monthly_view, "Mesec", "Efficiency_%", "Aktivnosti po satu – po mesecu", "aktivnosti/h", 2, target=TARGET_ACTIVITIES_PER_DAY / 8.0)
            st.plotly_chart(fig_monthly_efficiency, use_container_width=True, key="kpi_monthly_efficiency")
            fig_monthly_activities = create_grouped_bar(monthly_view, "Mesec", ["Activities"], "Broj aktivnosti po mesecu", "aktivnosti", 0)
            st.plotly_chart(fig_monthly_activities, use_container_width=True, key="kpi_monthly_activities")
            fig_monthly_hours = create_grouped_bar(monthly_view, "Mesec", ["Effective_Hours", "Work_Hours", "Undocumented_Time"], "Sati po mesecu", "h", 1)
            st.plotly_chart(fig_monthly_hours, use_container_width=True, key="kpi_monthly_hours")
            fig_monthly_utilization = create_line_chart(monthly_view, "Mesec", "Utilization_%", "Iskorišćenost po mesecu", "%", 1, target=85)
            st.plotly_chart(fig_monthly_utilization, use_container_width=True, key="kpi_monthly_utilization")
            st.dataframe(monthly_view, use_container_width=True)

    if selected_kpi_tab == 'Godišnji pregled':
        st.subheader("Godišnji pregled")
        yearly_tech_view = st.selectbox(
            "Prikaži godišnji pregled za tehničara",
            options=overview_tech_options,
            index=overview_default_index,
            key="yearly_technician_view",
        )
        yearly_view_df = filter_overview_by_technician(df_overview_base, yearly_tech_view)
        yearly_view = build_yearly_summary(yearly_view_df)
        if yearly_view.empty:
            st.warning("Nema godišnjih podataka za izabranog tehničara i filtere.")
        else:
            st.caption(f"Prikaz: {'svi tehničari' if yearly_tech_view == 'Svi' else yearly_tech_view}")
            fig_yearly_efficiency = create_line_chart(yearly_view, "Godina", "Efficiency_%", "Aktivnosti po satu – po godini", "aktivnosti/h", 2, target=TARGET_ACTIVITIES_PER_DAY / 8.0)
            st.plotly_chart(fig_yearly_efficiency, use_container_width=True, key="kpi_yearly_efficiency")
            fig_yearly_activities = create_grouped_bar(yearly_view, "Godina", ["Activities"], "Broj aktivnosti po godini", "aktivnosti", 0)
            st.plotly_chart(fig_yearly_activities, use_container_width=True, key="kpi_yearly_activities")
            fig_yearly_hours = create_grouped_bar(yearly_view, "Godina", ["Effective_Hours", "Work_Hours", "Undocumented_Time"], "Sati po godini", "h", 1)
            st.plotly_chart(fig_yearly_hours, use_container_width=True, key="kpi_yearly_hours")
            fig_yearly_utilization = create_line_chart(yearly_view, "Godina", "Utilization_%", "Iskorišćenost po godini", "%", 1, target=85)
            st.plotly_chart(fig_yearly_utilization, use_container_width=True, key="kpi_yearly_utilization")
            st.dataframe(yearly_view, use_container_width=True)

    if selected_kpi_tab == 'Poređenje tehničara':
        st.subheader("Poređenje tehničara")
        available_compare_techs = sorted(tech_all["Tehničar/Inženjer"].dropna().unique().tolist())
        selected_compare_techs = st.multiselect("Tehničari za poređenje", options=available_compare_techs, default=[], key="kpi_selected_compare_techs")
        if selected_compare_techs:
            tech = tech_all[tech_all["Tehničar/Inženjer"].isin(selected_compare_techs)].copy()
            fig_tech_efficiency = create_grouped_bar(tech, "Tehničar/Inženjer", ["Efficiency_%"], "Aktivnosti po satu – po tehničaru", "aktivnosti/h", 2, target=TARGET_ACTIVITIES_PER_DAY / 8.0)
            st.plotly_chart(fig_tech_efficiency, use_container_width=True, key="kpi_tech_efficiency")
            fig_tech_utilization = create_grouped_bar(tech, "Tehničar/Inženjer", ["Utilization_%"], "Iskorišćenost po tehničaru", "%", 1, target=85)
            st.plotly_chart(fig_tech_utilization, use_container_width=True, key="kpi_tech_utilization")
            fig_tech_hours = create_grouped_bar(tech, "Tehničar/Inženjer", ["Effective_Hours", "Work_Hours", "Undocumented_Time"], "Sati po tehničaru", "h", 1)
            st.plotly_chart(fig_tech_hours, use_container_width=True, key="kpi_tech_hours")
            fig_tech_activities = create_grouped_bar(tech, "Tehničar/Inženjer", ["Activities"], "Broj aktivnosti po tehničaru", "aktivnosti", 0)
            st.plotly_chart(fig_tech_activities, use_container_width=True, key="kpi_tech_activities")
            st.dataframe(tech, use_container_width=True)
        else:
            st.warning("Nije izabran nijedan tehničar za poređenje.")

    if selected_kpi_tab == 'Kategorije':
        st.subheader("Kategorije")
        fig_category_pie = create_pie_chart(category)
        st.plotly_chart(fig_category_pie, use_container_width=True, key="kpi_category_pie")
        fig_category_bar = create_grouped_bar(category, "Kategorija rada", ["Effective_Hours"], "Efektivni sati po kategoriji", "h", 1)
        st.plotly_chart(fig_category_bar, use_container_width=True, key="kpi_category_bar")
        st.dataframe(category, use_container_width=True)

    if selected_kpi_tab == 'Pareto':
        st.subheader("Pareto aktivnosti")
        pareto_top = pareto.head(15).copy()
        fig_pareto = create_pareto_chart(pareto_top, "Opis aktivnosti", "Total_Hours", "Cumulative_%", "Pareto: aktivnosti po utrošenom vremenu")
        st.plotly_chart(fig_pareto, use_container_width=True, key="kpi_pareto_hours")
        st.dataframe(pareto, use_container_width=True)

    if selected_kpi_tab == 'Ranking':
        st.subheader("Ranking")
        ranking = tech_all.copy().sort_values("Activities_Per_Hour", ascending=False).reset_index(drop=True)
        ranking["Rank"] = range(1, len(ranking) + 1)
        ranking = ranking.drop(columns=["Efficiency_%"], errors="ignore")
        st.dataframe(ranking, use_container_width=True, hide_index=True)

    if selected_kpi_tab == 'Data Quality':
        st.subheader("Data Quality")
        bad_duration = df[df["Duration_Hours"] > 12]
        zero_duration = df[df["Duration_Hours"] == 0]
        q1, q2, q3 = st.columns(3)
        q1.metric("Broj zapisa", len(df))
        q2.metric("Trajanje > 12h", len(bad_duration))
        q3.metric("Trajanje = 0", len(zero_duration))
        if len(bad_duration) > 0:
            st.warning("Postoje zapisi sa trajanjem većim od 12h.")
            st.dataframe(bad_duration[["Timestamp", "Tehničar/Inženjer", "Kategorija rada", "Opis aktivnosti", "Datum", "Vreme početka", "Vreme završetka aktivnosti", "Duration_Hours"]], use_container_width=True)
        if len(zero_duration) > 0:
            st.warning("Postoje zapisi sa trajanjem 0h.")
            st.dataframe(zero_duration[["Timestamp", "Tehničar/Inženjer", "Kategorija rada", "Opis aktivnosti", "Datum", "Vreme početka", "Vreme završetka aktivnosti", "Duration_Hours"]], use_container_width=True)

    if selected_kpi_tab == 'Admin Panel':
        st.subheader("Admin Panel")
        st.caption("Manage technicians, targets, status, email and photos. The new master source is the Technicians sheet.")

        targets_admin_df, targets_admin_errors = load_technician_targets()
        technicians_admin_df, technicians_admin_errors = load_technicians_master()
        master_admin_techs = sorted(technicians_admin_df["Technician_Name"].dropna().astype(str).str.strip().unique().tolist()) if not technicians_admin_df.empty else []
        target_admin_techs = sorted(targets_admin_df["Technician"].dropna().astype(str).str.strip().unique().tolist()) if not targets_admin_df.empty else []
        all_admin_techs = sorted(list(dict.fromkeys(master_admin_techs + target_admin_techs)))

        st.info("Photo storage: Google Sheet / Technicians / Picture. TECHNICIAN_TARGETS is still updated for Technician Evaluation compatibility.")

        mode = st.radio("Mode", ["Edit existing technician", "Add new technician"], horizontal=True, key="admin_technician_mode")
        selected_admin_technician = ""
        current_row = pd.Series(dtype=object)

        if mode == "Edit existing technician":
            if not all_admin_techs:
                st.warning("No technician found in Technicians or TECHNICIAN_TARGETS.")
            selected_admin_technician = st.selectbox("Select technician", all_admin_techs, key="admin_select_existing_technician") if all_admin_techs else ""
            if selected_admin_technician:
                combined_row = {}
                if not targets_admin_df.empty:
                    target_match = targets_admin_df[targets_admin_df["Technician"].astype(str).str.strip() == str(selected_admin_technician).strip()]
                    if not target_match.empty:
                        combined_row.update(target_match.iloc[0].to_dict())
                if not technicians_admin_df.empty:
                    master_match = technicians_admin_df[technicians_admin_df["Technician_Name"].astype(str).str.strip() == str(selected_admin_technician).strip()]
                    if not master_match.empty:
                        mrow = master_match.iloc[0].to_dict()
                        combined_row.update({
                            "Technician_ID": mrow.get("Technician_ID", ""),
                            "Username": mrow.get("Username", ""),
                            "Department": mrow.get("Department", combined_row.get("Department", "")),
                            "Position": mrow.get("Position", combined_row.get("Position", "")),
                            "Email": mrow.get("Email", ""),
                            "Active": mrow.get("Active", combined_row.get("Active", "YES")),
                            "Picture": mrow.get("Picture", ""),
                            "Receive_Task_Email": mrow.get("Receive_Task_Email", "YES"),
                            "Receive_Task_Reminder": mrow.get("Receive_Task_Reminder", "YES"),
                            "Receive_Missing_Time_Email": mrow.get("Receive_Missing_Time_Email", "YES"),
                            "Receive_BN_Email": mrow.get("Receive_BN_Email", "YES"),
                        })
                current_row = pd.Series(combined_row, dtype=object)
            technician_name_default = selected_admin_technician
        else:
            technician_name_default = ""

        # Important: Streamlit keeps widget state by key. If the same keys are reused,
        # the form can show values from the previously selected technician.
        # This suffix forces a clean widget state whenever technician/mode changes.
        admin_form_key = re.sub(r"[^A-Za-z0-9_]+", "_", f"{mode}_{technician_name_default}").strip("_") or "new"

        st.markdown("### Technician Data")
        a_col, b_col, c_col = st.columns(3)
        with a_col:
            technician_name = st.text_input("Technician", value=technician_name_default, key=f"admin_technician_name_{admin_form_key}", disabled=(mode == "Edit existing technician"))
            username = st.text_input("Username", value=str(current_row.get("Username", "") or ""), key=f"admin_username_{admin_form_key}")
            active_value = st.selectbox(
                "Active",
                ["Yes", "No"],
                index=0 if str(current_row.get("Active", "Yes")).strip().upper() not in ["NO", "N", "NE", "FALSE", "0"] else 1,
                key=f"admin_active_{admin_form_key}",
            )
            period_default = str(current_row.get("Period Type", current_row.get("Period_Type", "Monthly")) or "Monthly").title()
            if period_default not in ["Daily", "Monthly", "Yearly"]:
                period_default = "Monthly"
            period_type = st.selectbox("Period Type", ["Daily", "Monthly", "Yearly"], index=["Daily", "Monthly", "Yearly"].index(period_default), key=f"admin_period_type_{admin_form_key}")
        with b_col:
            target_aph = st.number_input("Target Activities/Hour", min_value=0.0, value=normalize_float_value(current_row.get("Target Activities/Hour", 4), 4.0), step=0.1, key=f"admin_target_aph_{admin_form_key}")
            target_activities = st.number_input("Target Activities", min_value=0.0, value=normalize_float_value(current_row.get("Target Activities", 250), 250.0), step=1.0, key=f"admin_target_activities_{admin_form_key}")
            target_utilization = st.number_input("Target Utilization (%)", min_value=0.0, max_value=100.0, value=normalize_percent_value(current_row.get("Target Utilization", 85), 85.0), step=1.0, key=f"admin_target_utilization_{admin_form_key}")
            receive_task_email = st.selectbox(
                "Receive Task Email",
                ["Yes", "No"],
                index=0 if str(current_row.get("Receive_Task_Email", "Yes")).strip().upper() not in ["NO", "N", "NE", "FALSE", "0"] else 1,
                key=f"admin_receive_task_email_{admin_form_key}",
            )
            receive_task_reminder = st.selectbox(
                "Receive Task Reminder",
                ["Yes", "No"],
                index=0 if str(current_row.get("Receive_Task_Reminder", "Yes")).strip().upper() not in ["NO", "N", "NE", "FALSE", "0"] else 1,
                key=f"admin_receive_task_reminder_{admin_form_key}",
            )
            receive_missing_time_email = st.selectbox(
                "Receive Missing Time Email",
                ["Yes", "No"],
                index=0 if str(current_row.get("Receive_Missing_Time_Email", "Yes")).strip().upper() not in ["NO", "N", "NE", "FALSE", "0"] else 1,
                key=f"admin_receive_missing_time_email_{admin_form_key}",
            )
            receive_bn_email = st.selectbox(
                "Receive BN Email",
                ["Yes", "No"],
                index=0 if str(current_row.get("Receive_BN_Email", "Yes")).strip().upper() not in ["NO", "N", "NE", "FALSE", "0"] else 1,
                key=f"admin_receive_bn_email_{admin_form_key}",
            )
            supervisor = st.selectbox(
                "Supervisor / Alert only",
                ["No", "Yes"],
                index=1 if _yes_value(current_row.get("Supervisor", "No")) else 0,
                key=f"admin_supervisor_{admin_form_key}",
                help="YES: receives selected alerts, but is excluded from missing-time checks and evaluation penalties.",
            )
        with c_col:
            department = st.text_input("Department", value=str(current_row.get("Department", "") or ""), key=f"admin_department_{admin_form_key}")
            position = st.text_input("Position", value=str(current_row.get("Position", "") or ""), key=f"admin_position_{admin_form_key}")
            email = st.text_input("Email", value=str(current_row.get("Email", "") or ""), key=f"admin_email_{admin_form_key}")

        st.markdown("### Technician Picture")
        photo_base64_existing = str(current_row.get("Picture", current_row.get("Photo_Base64", "")) or "").strip()
        if photo_base64_existing:
            show_base64_image(photo_base64_existing, width=160, caption="Current photo")
        st.caption("Picture")
        photo_upload = st.file_uploader(
            "technician_picture_file",
            type=["png", "jpg", "jpeg", "webp"],
            key=f"admin_photo_upload_{admin_form_key}",
            label_visibility="collapsed",
            help="Select a PNG, JPG or WEBP picture",
        )

        if st.button("Save Technician", type="primary", key="admin_save_technician"):
            try:
                if not technician_name.strip():
                    st.error("Technician name is required.")
                else:
                    photo_file_id = ""
                    photo_file_name = ""
                    photo_base64 = ""
                    if photo_upload is not None:
                        photo_base64, photo_file_name = photo_to_base64(photo_upload)
                        photo_file_id = "SHEET_BASE64"

                    save_technician_admin_record(
                        technician=technician_name,
                        active=active_value,
                        period_type=period_type,
                        target_aph=target_aph,
                        target_activities=target_activities,
                        target_utilization=target_utilization,
                        department=department,
                        position=position,
                        username=username,
                        email=email,
                        receive_task_email=receive_task_email,
                        receive_task_reminder=receive_task_reminder,
                        receive_missing_time_email=receive_missing_time_email,
                        receive_bn_email=receive_bn_email,
                        supervisor=supervisor,
                        photo_file_id=photo_file_id,
                        photo_file_name=photo_file_name,
                        photo_base64=photo_base64,
                    )
                    load_technicians_master.clear()
                    load_active_technicians.clear()
                    load_technician_targets.clear()
                    st.success("Technician saved successfully.")
                    if photo_base64:
                        st.info(f"Photo saved in Technicians and TECHNICIAN_TARGETS: {photo_file_name}")
            except Exception as e:
                st.error("Technician could not be saved.")
                st.write(e)

        st.markdown("### Current TECHNICIAN_TARGETS")
        targets_admin_df, targets_admin_errors = load_technician_targets()
        if not targets_admin_df.empty:
            display_targets = targets_admin_df.copy()
            if "Photo_Base64" in display_targets.columns:
                display_targets["Photo_Base64"] = display_targets["Photo_Base64"].apply(lambda x: "Yes" if str(x).strip() else "")
            st.dataframe(display_targets, use_container_width=True)
        elif targets_admin_errors:
            st.warning("; ".join(targets_admin_errors))

    if selected_kpi_tab == 'Technician Evaluation':
        st.subheader("Technician Evaluation")
        st.caption("Individual monthly technician evaluation. One technician must be selected; there is no 'All' option.")

        targets_df, targets_missing = load_technician_targets()
        if targets_missing:
            st.error("Unable to load evaluation targets.")
            st.write(targets_missing)
            st.info("Check that the TECHNICIAN_TARGETS tab exists with these columns: Technician, Active, Period Type, Target Activities/Hour, Target Activities, Target Utilization.")
        else:
            target_techs = sorted(targets_df["Technician"].dropna().unique().tolist())
            eval_tech = st.selectbox(
                "Select technician",
                options=[""] + target_techs,
                format_func=lambda x: "Please select technician" if x == "" else x,
                key="kpi_eval_technician",
            )

            if not eval_tech:
                st.warning("Please select technician.")
            else:
                tech_targets = targets_df[targets_df["Technician"] == eval_tech].copy()
                monthly_targets = tech_targets[tech_targets["Period Type"].str.upper() == "MONTHLY"]
                target_row = monthly_targets.iloc[0] if not monthly_targets.empty else tech_targets.iloc[0]

                required_target_values = ["Target Activities/Hour", "Target Activities", "Target Utilization"]
                if target_row[required_target_values].isna().any():
                    st.error("The selected technician has incomplete targets. Fill Target Activities/Hour, Target Activities, and Target Utilization.")
                else:
                    load_missing_work_time_log.clear()
                    penalty_df = load_missing_entry_penalty_log(eval_tech)
                    eval_monthly_all = build_monthly_evaluation_data(df_compare, eval_tech, target_row, penalty_df)
                    if eval_monthly_all.empty:
                        st.warning("No data is available for the selected technician with the current filters.")
                    else:
                        st.markdown("### Evaluation Filters")
                        filter_col1, filter_col2, filter_col3 = st.columns(3)
                        available_years = sorted(eval_monthly_all["Godina"].dropna().astype(int).unique().tolist())
                        with filter_col1:
                            selected_eval_year = st.selectbox(
                                "Year",
                                options=["All"] + available_years,
                                key="kpi_eval_year_filter",
                            )
                        min_month_date = eval_monthly_all["Month Date"].min().date()
                        max_month_date = eval_monthly_all["Month Date"].max().date()
                        with filter_col2:
                            eval_date_from = st.date_input("From", value=min_month_date, key="kpi_eval_date_from")
                        with filter_col3:
                            eval_date_to = st.date_input("To", value=max_month_date, key="kpi_eval_date_to")

                        eval_monthly = eval_monthly_all.copy()
                        if selected_eval_year != "All":
                            eval_monthly = eval_monthly[eval_monthly["Godina"].astype(int) == int(selected_eval_year)]
                        eval_monthly = eval_monthly[
                            (eval_monthly["Month Date"].dt.date >= eval_date_from)
                            & (eval_monthly["Month Date"].dt.date <= eval_date_to)
                        ].copy()

                        if eval_monthly.empty:
                            st.warning("No evaluation data is available for the selected filter range.")
                        else:
                            latest = eval_monthly.iloc[-1]
                            overall_grade, overall_text = grade_from_score(latest["Overall Score"])

                            profile_photo_base64 = str(target_row.get("Photo_Base64", "") or "").strip()
                            profile_department = str(target_row.get("Department", "") or "").strip()
                            profile_position = str(target_row.get("Position", "") or "").strip()
                            if profile_photo_base64 or profile_department or profile_position:
                                p_col1, p_col2 = st.columns([1, 4])
                                with p_col1:
                                    if profile_photo_base64:
                                        show_base64_image(profile_photo_base64, width=150)
                                with p_col2:
                                    st.markdown(f"### {eval_tech}")
                                    if profile_position:
                                        st.markdown(f"**Position:** {profile_position}")
                                    if profile_department:
                                        st.markdown(f"**Department:** {profile_department}")

                            top1, top2, top3, top4 = st.columns(4)
                            top1.metric("Overall Score", f"{latest['Overall Score']:.1f}/100")
                            top2.metric("Grade", f"{overall_grade} - {overall_text}")
                            top3.metric("Latest Month", latest["Month"])
                            top4.metric("Penalty", f"{(-float(latest['Penalty Points'])) if float(latest['Penalty Points']) else 0.0:.1f}")

                            st.markdown("### Missing Entry Penalty")
                            p1, p2, p3, p4 = st.columns(4)
                            p1.metric("Missing Entries", int(latest["Missing Entries"]))
                            p2.metric("Justified", int(latest["Justified Missing Entries"]))
                            p3.metric("Unjustified", int(latest["Unjustified Missing Entries"]))
                            p4.metric("Penalty Points", f"{(-float(latest['Penalty Points'])) if float(latest['Penalty Points']) else 0.0:.1f}")
                            st.caption("Penalty rule: the first 5 unjustified missing entries per month reduce the score by 0.5 points each; every additional unjustified missing entry reduces it by 1.0 point. Missing entries with a Google Sheets note are treated as justified and ignored.")
                            if str(current_user.get("role", "")).strip().lower() == "admin":
                                with st.expander("Missing penalty diagnostics"):
                                    st.write(st.session_state.get("_missing_penalty_debug", {}))
                                    if st.session_state.get("_missing_penalty_error"):
                                        st.error(st.session_state["_missing_penalty_error"])

                            st.markdown("### Category Evaluation")
                            c_eval_1, c_eval_2, c_eval_3 = st.columns(3)
                            with c_eval_1:
                                show_evaluation_card("Utilization", latest["Utilization Score"])
                            with c_eval_2:
                                show_evaluation_card("Activities/Hour", latest["Activities/Hour Score"])
                            with c_eval_3:
                                show_evaluation_card("Activities Count", latest["Activities Count Score"])

                            st.markdown("### Monthly Overall Trend")
                            overall_chart = eval_monthly.copy()
                            overall_chart["Month Label"] = overall_chart["Month"]
                            fig_overall = create_line_chart(overall_chart, "Month Label", "Overall Score", "Ukupna ocena po mesecu", "poeni", 1, target=80)
                            fig_overall.update_xaxes(type="category", title_text="Month")
                            st.plotly_chart(fig_overall, use_container_width=True, key="kpi_eval_overall_trend")

                            st.markdown("### Category Trend")
                            category_trend = eval_monthly[["Month", "Utilization Score", "Activities/Hour Score", "Activities Count Score"]].copy()
                            category_trend_long = category_trend.melt(id_vars="Month", var_name="Category", value_name="Score")
                            fig_category_trend = px.bar(
                                category_trend_long,
                                x="Month",
                                y="Score",
                                color="Category",
                                barmode="group",
                                text=category_trend_long["Score"].map(lambda x: f"{x:.1f}"),
                                title="Monthly Category Scores",
                            )
                            fig_category_trend.update_traces(textposition="outside", cliponaxis=False)
                            fig_category_trend.update_layout(yaxis_title="Score", xaxis_title="Month", bargap=0.25)
                            fig_category_trend.update_xaxes(type="category", tickangle=0)
                            st.plotly_chart(style_chart(fig_category_trend), use_container_width=True, key="kpi_eval_category_trend")

                            st.markdown("### Strengths / Needs Improvement")
                            category_scores = {
                                "Utilization": latest["Utilization Score"],
                                "Activities/Hour": latest["Activities/Hour Score"],
                                "Activities Count": latest["Activities Count Score"],
                            }
                            strengths = [name for name, score in category_scores.items() if score >= 90]
                            weaknesses = [name for name, score in category_scores.items() if score < 70]
                            s_col, w_col = st.columns(2)
                            with s_col:
                                st.markdown("#### Strengths")
                                if strengths:
                                    for item in strengths:
                                        st.success(item)
                                else:
                                    st.info("No category reached grade A in the latest selected month.")
                            with w_col:
                                st.markdown("#### Needs Improvement")
                                if weaknesses:
                                    for item in weaknesses:
                                        st.warning(item)
                                else:
                                    st.success("No critical category is below 70/100.")

                            show_cols = [
                                "Month", "Raw Overall Score", "Penalty Points", "Overall Score", "Overall Grade",
                                "Missing Entries", "Justified Missing Entries", "Unjustified Missing Entries",
                                "Utilization Score", "Activities/Hour Score", "Activities Count Score", "Activities",
                                "Activities_Per_Hour", "Utilization_%", "Undocumented_Time"
                            ]
                            st.markdown("### Evaluation Data")
                            st.dataframe(eval_monthly[show_cols].round(2), use_container_width=True)

    if selected_kpi_tab == 'Alerts':
        st.subheader("Alerts")
        if not has_permission(current_permissions, "Alerts"):
            st.error("Nemaš dozvolu za Alerts modul.")
            st.stop()
        st.caption("Alert proverava aktivne tehničare iz taba 'Technicians' i upisuje missing datume u 'MISSING_WORK_TIME'. Aktivnosti od 00:00 do 05:59 računaju se za prethodni radni dan.")
        auto_col1, auto_col2, auto_col3 = st.columns(3)
        with auto_col1:
            if st.button("Run missing work-time check now", key="force_missing_work_check", disabled=not can_edit_kpi):
                st.write(run_missing_work_time_check(force=True))
        with auto_col2:
            if st.button("Run missing BN check now", key="force_missing_bn_check", disabled=not can_edit_kpi):
                st.write(run_missing_bn_check(force=True))
        with auto_col3:
            if st.button("Run open-task reminder now", key="force_open_task_reminder", disabled=not can_edit_kpi):
                st.write(run_open_task_reminder_check(force=True))
        alert_day = st.date_input("Izaberi radni dan za proveru", value=default_alert_day, min_value=df_base["Radni_dan"].min().date(), max_value=df_base["Radni_dan"].max().date(), format="DD.MM.YYYY", key="alerts_selected_day")
        alert_day_ts = pd.to_datetime(alert_day)
        if alert_day_ts.weekday() >= 5:
            st.info("Subota i nedelja se ne računaju za missing-entry alert. Datum nije upisan u MISSING_WORK_TIME.")
            missing_alert_df = pd.DataFrame()
        elif not active_technicians:
            st.markdown('<div class="alert-yellow">⚠️ Nije pronađena lista aktivnih tehničara. Proveri tab <b>Technicians</b> u KPI Google Sheet-u.</div>', unsafe_allow_html=True)
            missing_alert_df = pd.DataFrame()
        else:
            day_data = daily_tech_all_base[daily_tech_all_base["Radni_dan"] == alert_day_ts].copy()
            techs_with_input = sorted(day_data["Tehničar/Inženjer"].dropna().astype(str).str.strip().unique().tolist())
            input_keys = {_normalize_name_key(t) for t in techs_with_input}
            missing_technicians = sorted([t for t in active_technicians if _normalize_name_key(t) not in input_keys])
            missing_alert_df = pd.DataFrame({"Radni_dan": [alert_day_ts.strftime("%d.%m.%Y")] * len(missing_technicians), "Tehničar": missing_technicians, "Alert": ["Nema nijedan unos za izabrani dan"] * len(missing_technicians)})
            if missing_technicians:
                st.markdown(f'<div class="alert-red">🚨 <b>Tehničari bez unosa za {alert_day_ts.strftime("%d.%m.%Y")}:</b><br>' + '<br>'.join(['- ' + t for t in missing_technicians]) + '</div>', unsafe_allow_html=True)
                st.dataframe(missing_alert_df, use_container_width=True)
                if st.button("Send alert and log selected date", key="send_selected_missing_alert", disabled=not can_edit_kpi):
                    send_missing_time_email(missing_technicians, alert_day_ts)
                    try:
                        updated_count, skipped_existing = log_missing_technician_dates(missing_technicians, alert_day_ts)
                        if updated_count > 0:
                            st.success(f"Upisano u tab '{MISSING_WORK_TIME_SHEET_NAME}': {updated_count} missing date zapis/a.")
                        elif skipped_existing:
                            st.info("Datum je već ranije upisan za ove tehničare, nema dupliranja.")
                    except Exception as e:
                        st.error("Nije uspeo upis u tab 'MISSING_WORK_TIME'. Proveri permission service account-a i Google Sheet access.")
                        st.write(e)
            else:
                st.markdown(f'<div class="alert-green">✅ Svi aktivni tehničari imaju bar jedan unos za {alert_day_ts.strftime("%d.%m.%Y")}.</div>', unsafe_allow_html=True)
        over_8h_df = daily_tech_all_base[(daily_tech_all_base["Radni_dan"] == alert_day_ts) & (daily_tech_all_base["Total_Hours"] > 8)].copy()
        if not over_8h_df.empty:
            over_8h_show = over_8h_df.copy()
            over_8h_show["Radni_dan"] = over_8h_show["Radni_dan"].dt.strftime("%d.%m.%Y")
            over_8h_show = over_8h_show.rename(columns={"Tehničar/Inženjer": "Tehničar", "Total_Hours": "Ukupno sati", "Activities": "Broj aktivnosti"})
            over_8h_show["Alert"] = "Ukupno vreme unosa je preko 8h"
            st.markdown('<div class="alert-yellow">⚠️ <b>Postoje tehničari sa više od 8h ukupnog unosa za izabrani dan.</b></div>', unsafe_allow_html=True)
            st.dataframe(over_8h_show, use_container_width=True)
        else:
            st.markdown('<div class="alert-green">✅ Nema tehničara sa više od 8h ukupnog unosa za izabrani dan.</div>', unsafe_allow_html=True)
        st.markdown("### Dnevni zbir po tehničaru")
        day_summary = daily_tech_all_base[daily_tech_all_base["Radni_dan"] == alert_day_ts].copy()
        if not day_summary.empty:
            day_summary["Radni_dan"] = day_summary["Radni_dan"].dt.strftime("%d.%m.%Y")
            st.dataframe(day_summary, use_container_width=True)
        else:
            st.warning("Nema nijednog unosa za izabrani radni dan.")

    if selected_kpi_tab == 'Export':
        st.subheader("Export")
        if not has_permission(current_permissions, "Exports"):
            st.error("Nemaš dozvolu za Export.")
            st.stop()
        excel_file = create_excel_report(df, daily, monthly, yearly, category, tech_all, pareto)
        st.download_button(label="📥 Download Excel Report", data=excel_file, file_name="kpi_process_report.xlsx", mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", key="kpi_download_excel_report")
        st.info("PDF export je privremeno izostavljen iz ove stabilne Alerts verzije. Ako treba, vraćamo ga u sledećem koraku.")

if selected_module == "Line Verification / Dummy":
    require_module_access("Line Verification / Dummy", ["Line_Verification", "Line Verification", "Dummy", "Line_Verification_Dummy"])
    render_line_verification_module()

if selected_module == "Bottleneck":
    require_module_access("Bottleneck", ["BN_Entry", "BN_Module", "Bottleneck", "BN"])
    can_edit_bn = can_edit_module("Bottleneck")
    try:
        sync_result = {"status": "background_managed"}
        if can_edit_bn and st.sidebar.button("Sync latest BN Forms", key="bn_manual_forms_sync"):
            sync_result = maybe_sync_bn_forms(force=True)
        master=load_bn_machines(); df_bn=prepare_bn_records_data()
    except Exception as e:
        st.error("Ne mogu da učitam BN bazu."); st.write(e); st.stop()

    tabs=st.tabs(["BN Entry","BN Dashboard","BN Machines"])
    with tabs[0]:
        if not can_edit_bn:
            st.info("Read-only access: BN Entry je vidljiv, ali unos i update nisu dozvoljeni.")
        active=master[master["Active"].apply(_yes_value)].copy()
        if active.empty:
            st.warning("Nema aktivnih BN mašina u BN_MACHINES.")
            if not master.empty:
                st.caption(
                    "Učitani redovi postoje, ali nijedan nema Active = YES. "
                    "Proveri vrednosti u koloni Active."
                )
                st.dataframe(master, use_container_width=True)
        else:
            projects=sorted(active["Project"].astype(str).unique())
            c1,c2=st.columns(2)
            with c1: entry_date=st.date_input("Date",value=date.today(),format="DD.MM.YYYY",key="bn_entry_date",disabled=not can_edit_bn)
            with c2: project=st.selectbox("Project",projects,key="bn_entry_project",disabled=not can_edit_bn)
            subset=active[active["Project"].astype(str).eq(project)]
            machine=st.selectbox("Machine",sorted(subset["Machine"].astype(str).tolist()),key="bn_entry_machine",disabled=not can_edit_bn)
            row=subset[subset["Machine"].astype(str).eq(machine)].iloc[0]; mid=str(row["Machine_ID"])
            prev=_bn_previous(mid,entry_date,False)
            default=float(prev["BN_Time"]) if prev is not None else 0.0
            if prev is not None: st.info(f'Last BN: {float(prev["BN_Time"]):g} sec | {prev["Date"]}')
            default_station=str(prev["Station"]).strip() if prev is not None and "Station" in prev.index else ""
            station=st.text_input(
                "Station",
                value=default_station,
                placeholder="OP100, OP200...",
                key=f"bn_station_{mid}_{entry_date}",
                disabled=not can_edit_bn,
            )
            bn_time=st.number_input("BN Time (sec)",min_value=0.0,value=default,step=0.1,key=f"bn_value_{mid}_{entry_date}",disabled=not can_edit_bn)
            if st.button("Save BN",key="save_bn_entry",disabled=not can_edit_bn):
                if not station.strip():
                    st.error("Station is mandatory.")
                    st.stop()
                entry={"Date":entry_date,"Machine_ID":mid,"Project":project,"Machine":machine,"BN_Time":bn_time,"Station":station.strip(),"Entered_By":_current_user_display_name(),"Entered_By_Username":str(current_user.get("username", "")),"Entered_By_Email":_current_user_email()}
                res=save_bn_record(entry,False)
                if res["status"]=="duplicate": st.session_state["bn_pending_update"]=entry
                else: st.success("BN successfully saved.")
            if st.session_state.get("bn_pending_update"):
                st.warning("BN already exists for this date and machine.")
                choice=st.radio("Existing entry",["Error / Cancel","Update existing BN"],key="bn_duplicate_choice")
                if st.button("Confirm",key="bn_duplicate_confirm",disabled=not can_edit_bn):
                    if choice.startswith("Update"):
                        save_bn_record(st.session_state["bn_pending_update"],True); st.success("BN successfully updated.")
                    st.session_state.pop("bn_pending_update",None); st.rerun()

    with tabs[1]:
        if df_bn.empty: st.info("No BN records yet.")
        else:
            projects=["All"]+sorted(df_bn["Project"].astype(str).unique())
            project_filter=st.selectbox("Project filter",projects,key="bn_dash_project")
            show=df_bn if project_filter=="All" else df_bn[df_bn["Project"].eq(project_filter)]
            machine_opts=["All"]+sorted(show["Machine"].astype(str).unique())
            machine_filter=st.selectbox("Machine filter",machine_opts,key="bn_dash_machine")
            if machine_filter!="All": show=show[show["Machine"].eq(machine_filter)]
            m1,m2,m3=st.columns(3); m1.metric("Records",len(show)); m2.metric("Average BN",round(show["BN_sec"].mean(),2)); m3.metric("Max BN",round(show["BN_sec"].max(),2))
            trend=show.groupby(["Date","Machine"],as_index=False)["BN_sec"].mean()
            fig=px.line(trend,x="Date",y="BN_sec",color="Machine",markers=True,title="BN Trend")
            st.plotly_chart(style_chart(fig),use_container_width=True)
            display=show[["Date","Project","Machine","Station","BN_sec","Entered_By"]].sort_values("Date",ascending=False).copy(); display["Date"]=display["Date"].dt.strftime("%d.%m.%Y")
            st.dataframe(display,use_container_width=True)

    with tabs[2]:
        st.dataframe(master,use_container_width=True)
        if is_admin_user(current_user) and can_edit_bn:
            st.markdown("### Add BN Machine")
            pcol,mcol=st.columns(2)
            with pcol: new_project=st.text_input("Project",key="bn_new_project")
            with mcol: new_machine=st.text_input("Machine",key="bn_new_machine")
            if st.button("Add machine",key="bn_add_machine"):
                if not new_project.strip() or not new_machine.strip(): st.error("Project and Machine are required.")
                else:
                    res=add_bn_machine(new_project.strip(),new_machine.strip())
                    if res["status"]=="exists": st.warning("Machine already exists.")
                    else: st.success(f'Machine created: {res["Machine_ID"]}'); st.rerun()
        st.caption(f'Forms sync: {sync_result}')
