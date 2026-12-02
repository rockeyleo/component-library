#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""元件库同步客户端（小电脑 / 开发板使用）

仅使用 Python 标准库。默认通过长轮询 /api/watch 等待服务端数据变更，
有变化时才下载 CSV；不支持长轮询时可退回定时轮询。

用法:
    # 常驻运行：长轮询等待变更，有更新才下载
    python3 elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv

    # 只同步一次（适合 cron / systemd timer）
    python3 elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv --once

    # 网络受限时改为定时轮询
    python3 elf_client.py --server http://192.168.1.10:8000 --out /opt/parts/components.csv --poll --interval 60
"""

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

USER_AGENT = "elf-component-sync/1.1"


def log(message):
    print("[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), message), flush=True)


def load_state(state_file):
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state_file, data):
    state_file.parent.mkdir(parents=True, exist_ok=True)
    state_file.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def parse_version(etag, header_value):
    if header_value:
        try:
            return int(header_value)
        except ValueError:
            pass
    if isinstance(etag, str) and etag.startswith('"v') and etag.endswith('"'):
        try:
            return int(etag[2:-1])
        except ValueError:
            pass
    return None


def sync_once(server, out_file, state_file, timeout=15):
    """下载一次 CSV，返回 True 表示已更新，False 表示无变化。"""
    url = server.rstrip("/") + "/api/export.csv"
    state_data = load_state(state_file)
    etag = state_data.get("etag")

    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    if etag:
        request.add_header("If-None-Match", etag)

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
            new_etag = response.headers.get("ETag", "")
            version = parse_version(new_etag, response.headers.get("X-Data-Version"))
    except urllib.error.HTTPError as exc:
        if exc.code == 304:
            log("数据无变化（304），跳过下载")
            return False
        raise RuntimeError("服务器返回 HTTP %d: %s" % (exc.code, exc.reason)) from exc

    text = body.decode("utf-8-sig", errors="replace")
    first_line = text.splitlines()[0].strip() if text else ""
    if "料号" not in first_line:
        raise RuntimeError("返回内容不是有效 CSV，首行: %s" % first_line[:60])

    out_file.parent.mkdir(parents=True, exist_ok=True)
    temp_file = out_file.with_name(out_file.name + ".tmp")
    temp_file.write_bytes(body)
    os.replace(temp_file, out_file)

    save_state(state_file, {
        "etag": new_etag,
        "version": version,
        "saved_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "bytes": len(body),
    })
    log("已更新 %s（%d 字节，版本 %s）" % (out_file, len(body), version if version is not None else "-"))
    return True


def wait_change(server, version, timeout):
    """长轮询等待数据变更，返回 True 表示版本已变化。"""
    url = "%s/api/watch?version=%d&timeout=%d" % (server.rstrip("/"), version, timeout)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=timeout + 15) as response:
        payload = json.loads(response.read().decode("utf-8"))
    data = payload.get("data") or {}
    return bool(data.get("changed"))


def main():
    parser = argparse.ArgumentParser(description="元件库 CSV 同步客户端")
    parser.add_argument("--server", required=True, help="服务器地址，如 http://192.168.1.10:8000")
    parser.add_argument("--out", default="components.csv", help="CSV 保存路径，默认 ./components.csv")
    parser.add_argument("--timeout", type=int, default=25, help="长轮询超时秒数，默认 25")
    parser.add_argument("--interval", type=int, default=60, help="轮询模式间隔秒数，默认 60")
    parser.add_argument("--poll", action="store_true", help="禁用长轮询，改为定时轮询")
    parser.add_argument("--once", action="store_true", help="只同步一次后退出")
    args = parser.parse_args()

    out_file = Path(args.out).expanduser().resolve()
    state_file = out_file.with_name(out_file.name + ".meta.json")

    log("服务器: %s" % args.server)
    log("保存到: %s" % out_file)

    if args.once:
        try:
            sync_once(args.server, out_file, state_file)
            return 0
        except Exception as exc:  # noqa: BLE001
            log("同步失败: %s" % exc)
            return 1

    state = load_state(state_file)
    current_version = state.get("version")
    if not isinstance(current_version, int):
        try:
            sync_once(args.server, out_file, state_file)
            state = load_state(state_file)
            current_version = state.get("version")
        except Exception as exc:  # noqa: BLE001
            log("首次同步失败: %s" % exc)
        current_version = current_version if isinstance(current_version, int) else -1

    watch_ok = not args.poll
    log("开始监听数据变更（%s）" % ("长轮询" if watch_ok else "定时轮询"))

    while True:
        try:
            if watch_ok:
                if wait_change(args.server, current_version, args.timeout):
                    log("检测到数据变更，开始同步")
                    sync_once(args.server, out_file, state_file)
            else:
                time.sleep(max(1, args.interval))
                sync_once(args.server, out_file, state_file)

            state = load_state(state_file)
            version = state.get("version")
            if isinstance(version, int):
                current_version = version
        except KeyboardInterrupt:
            log("已退出")
            return 0
        except urllib.error.HTTPError as exc:
            if exc.code == 404 and watch_ok:
                log("服务端不支持长轮询，切换为定时轮询")
                watch_ok = False
                continue
            log("同步失败: HTTP %d（5 秒后重试）" % exc.code)
            time.sleep(5)
        except Exception as exc:  # noqa: BLE001
            log("同步失败: %s（5 秒后重试）" % exc)
            time.sleep(5)


if __name__ == "__main__":
    sys.exit(main())
