#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
极简 Alertmanager webhook 接收器（端口 5001）

- 只依赖标准库
- 收到告警后：打印到 stdout，并追加到 alert.log（同目录）
- 用于演练：压测触发告警 → 这里能看到 firing / resolved

启动：
    python webhook_receiver.py
"""
import json
import os
import time
from http.server import BaseHTTPRequestHandler, HTTPServer

LOG = os.path.join(os.path.dirname(os.path.abspath(__file__)), "alert.log")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        if self.path != "/alert":
            self.send_response(404)
            self.end_headers()
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            data = json.loads(body.decode("utf-8"))
        except Exception as e:  # noqa: BLE001
            self.send_response(400)
            self.end_headers()
            return
        status = data.get("status", "?")
        alerts = data.get("alerts", [])
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        lines = [f"[{ts}] status={status} alerts={len(alerts)}"]
        for a in alerts:
            labels = a.get("labels", {})
            ann = a.get("annotations", {})
            name = labels.get("alertname", "?")
            state = a.get("status", "?")
            summary = ann.get("summary", "")
            lines.append(f"  - {name} [{state}] {summary}")
        msg = "\n".join(lines)
        print(msg, flush=True)
        try:
            with open(LOG, "a", encoding="utf-8") as f:
                f.write(msg + "\n")
        except OSError:
            pass
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"ok")

    def log_message(self, fmt, *args):  # 静默访问日志
        return


if __name__ == "__main__":
    print("webhook receiver listening on :5001 (POST /alert)", flush=True)
    HTTPServer(("0.0.0.0", 5001), Handler).serve_forever()
