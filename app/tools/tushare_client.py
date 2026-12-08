"""Tushare Pro 客户端。Token 从环境变量或本机 .env 的 TUSHARE_TOKEN 读取。"""

from __future__ import annotations

import os
from pathlib import Path

import tushare as ts

from app import config

_pro = None


def get_pro():
    global _pro
    if _pro is not None:
        return _pro
    if not config.TUSHARE_TOKEN:
        raise RuntimeError("未配置 TUSHARE_TOKEN")
    ts.set_token(config.TUSHARE_TOKEN)
    _pro = ts.pro_api()
    return _pro


def env_file() -> Path:
    """和启动时读 .env 的位置一致：有数据目录就写到那里，否则写到仓库旁。"""
    data = (os.environ.get("STOCK_DATA_DIR") or "").strip()
    if data:
        return Path(data) / ".env"
    return Path(config.__file__).resolve().parents[1] / ".env"


def mask_token(token: str) -> str:
    token = token.strip()
    if not token:
        return ""
    if len(token) <= 8:
        return "已配置"
    return token[:4] + "…" + token[-4:]


def status() -> dict:
    token = (config.TUSHARE_TOKEN or "").strip()
    return {"configured": bool(token), "hint": mask_token(token), "path": str(env_file())}


def write_token_file(path: Path, token: str) -> None:
    token = token.strip()
    if "\n" in token or "\r" in token:
        raise ValueError("Token 不能换行")
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out = [line for line in lines if not line.strip().startswith("TUSHARE_TOKEN=")]
    if token:
        out.append(f"TUSHARE_TOKEN={token}")
    text = "\n".join(out)
    path.write_text((text + "\n") if text else "", encoding="utf-8")


def apply_token(token: str) -> dict:
    """写入 .env，并让当前进程立刻改用这个 Token。空字符串表示清除。"""
    global _pro
    token = token.strip()
    write_token_file(env_file(), token)
    config.TUSHARE_TOKEN = token
    if token:
        os.environ["TUSHARE_TOKEN"] = token
    else:
        os.environ.pop("TUSHARE_TOKEN", None)
    _pro = None
    return status()


def test_token(token: str = "") -> dict:
    """用一个便宜的交易日历请求确认 Token 能用。不改已保存的客户端。"""
    use = (token or config.TUSHARE_TOKEN or "").strip()
    if not use:
        raise RuntimeError("还没有填写 Tushare Token")
    api = ts.pro_api(use)
    frame = api.trade_cal(exchange="SSE", start_date="20260102", end_date="20260106", fields="cal_date,is_open")
    if frame is None or getattr(frame, "empty", True):
        raise RuntimeError("Token 无效，或没有交易日历权限")
    return {"ok": True, "rows": int(len(frame))}
