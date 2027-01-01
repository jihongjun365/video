"""运行期可改的应用设置（积分规则、定价等 key-value）。"""
import time

from .core import get_conn


def get_settings(prefix: str = "") -> dict[str, str]:
    with get_conn() as conn:
        if prefix:
            rows = conn.execute(
                "SELECT key, value FROM app_settings WHERE key LIKE ?", (f"{prefix}%",)
            ).fetchall()
        else:
            rows = conn.execute("SELECT key, value FROM app_settings").fetchall()
    return {r["key"]: r["value"] for r in rows}


def set_setting(key: str, value: str) -> None:
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO app_settings (key, value, updated_at) VALUES (?, ?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value, updated_at = excluded.updated_at",
            (key, str(value), time.time()),
        )


def delete_setting(key: str) -> None:
    with get_conn() as conn:
        conn.execute("DELETE FROM app_settings WHERE key = ?", (key,))
