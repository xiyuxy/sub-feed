#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
抓取 weiwei 的两个节点页面, 合并生成混合订阅 (Shadowsocks + VMess).

用法:  python build_sub.py
输出 (sub/ 目录):
  mixed-links.txt        每行一条 ss:// 或 vmess:// 链接
  mixed-subscription.txt 全部链接拼接后的 Base64 (v2rayN / Shadowrocket 等订阅内容)
  mixed-clash.yaml       Clash (Mihomo) 可直接加载的配置文件
  status.json            上次生成时间 / 节点数 / 来源状态
"""
import base64
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE = Path(__file__).resolve().parent
# 本地运行默认写到 <脚本目录>/sub; GitHub Actions 里用环境变量 SUB_OUT 指定仓库根目录
OUT = Path(os.environ.get("SUB_OUT") or (BASE / "sub"))
TZ = timezone(timedelta(hours=8))  # 统一用北京时间记录更新时间

SOURCES = [
    ("ss", "https://4.weiwei.in/2020.html"),
    ("vmess", "https://4.weiwei.in/2023.html"),
]
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0 Safari/537.36"
)


def b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def fetch(url: str, retries: int = 3, timeout: int = 25) -> str:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": UA, "Cache-Control": "no-cache"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="ignore")
        except Exception as exc:  # noqa: BLE001
            last = exc
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"抓取失败 {url}: {last}")


def strip_comments(html: str) -> str:
    """去掉 HTML 注释, 注释里的节点卡片都是已下线的, 不参与生成."""
    return re.sub(r"<!--.*?-->", "", html, flags=re.S)


def split_cards(html: str):
    return re.split(r'<div class="server-card"', html)[1:]


def field(chunk: str, cls: str):
    m = re.search(r'class="' + re.escape(cls) + r'"[^>]*value="([^"]*)"', chunk)
    return m.group(1).strip() if m else None


def location(chunk: str) -> str:
    m = re.search(r'class="server-location".*?<span>([^<]+)</span>', chunk, re.S)
    if not m:
        return "node"
    loc = re.sub(r"\s+", " ", m.group(1)).strip().replace("( ", "(")
    return loc


def parse_ss(html: str):
    nodes = []
    for chunk in split_cards(strip_comments(html)):
        ip = field(chunk, "server-ip")
        port = field(chunk, "server-port")
        method = field(chunk, "server-method")
        password = field(chunk, "server-password")
        if not (ip and port and method and password):
            continue
        name = "SS-" + location(chunk)
        # SIP002 格式: ss://BASE64(method:password)@host:port#名称
        link = "ss://" + b64(f"{method}:{password}") + f"@{ip}:{port}#" + urllib.parse.quote(name)
        nodes.append({"name": name, "link": link, "type": "ss"})
    return nodes


def parse_vmess(html: str):
    nodes = []
    for chunk in split_cards(strip_comments(html)):
        add = field(chunk, "server-add")
        port = field(chunk, "server-port")
        uid = field(chunk, "server-id")
        net = field(chunk, "server-net")
        typ = field(chunk, "server-type")
        host = field(chunk, "server-host")
        path = field(chunk, "server-path")
        tls = field(chunk, "server-tls")
        if not (add and port and uid):
            continue
        name = "VMess-" + location(chunk)
        cfg = {
            "v": "2",
            "ps": name,
            "add": add,
            "port": str(port),
            "id": uid,
            "aid": "0",
            "net": net or "tcp",
            "type": typ or "none",
            "host": host or add,
            "path": path or "",
            "tls": tls or "",
        }
        link = "vmess://" + b64(json.dumps(cfg, ensure_ascii=False, separators=(",", ":")))
        nodes.append({"name": name, "link": link, "type": "vmess", "cfg": cfg})
    return nodes


def clash_yaml(ss_nodes, vmess_nodes) -> str:
    """生成可直接给 Clash/Mihomo 用的最小完整配置."""
    q = lambda s: json.dumps(s, ensure_ascii=False)  # JSON 字符串即合法 YAML 双引号标量

    proxies, names = [], []
    for n in ss_nodes:
        ip, port_rest = n["link"][5:].split("@")
        # ss 链接: ss://b64@host:port#tag ; 重新用解析好的字段更稳, 这里从链接反解 host:port
        hostport = port_rest.split("#")[0]
        host, port = hostport.rsplit(":", 1)
        method, pwd = base64.b64decode(ip).decode().split(":", 1)
        proxies.append(
            "  - {name: %s, type: ss, server: %s, port: %s, cipher: %s, password: %s}"
            % (q(n["name"]), q(host), port, q(method), q(pwd))
        )
        names.append(n["name"])

    for n in vmess_nodes:
        c = n["cfg"]
        ws_opts = ""
        if c["net"] == "ws":
            ws_opts = ", ws-opts: {path: %s, headers: {Host: %s}}" % (q(c["path"]), q(c["host"]))
        tls_part = " tls: true, servername: %s," % q(c["host"]) if c["tls"] == "tls" else ""
        proxies.append(
            "  - {name: %s, type: vmess, server: %s, port: %s, uuid: %s, alterId: 0, cipher: auto,%s network: %s%s}"
            % (q(n["name"]), q(c["add"]), c["port"], q(c["id"]), tls_part, q(c["net"]), ws_opts)
        )
        names.append(n["name"])

    lines = [
        "mixed-port: 7890",
        "allow-lan: false",
        "mode: rule",
        "log-level: info",
        "proxies:",
        *proxies,
        "proxy-groups:",
        "  - name: PROXY",
        "    type: select",
        "    proxies:",
        "      - AUTO",
        *["      - " + q(n) for n in names],
        "  - name: AUTO",
        "    type: url-test",
        "    url: http://www.gstatic.com/generate_204",
        "    interval: 300",
        "    proxies:",
        *["      - " + q(n) for n in names],
        "rules:",
        "  - GEOIP,CN,DIRECT",
        "  - MATCH,PROXY",
        "",
    ]
    return "\n".join(lines)


def split_ss_link(link: str):
    """拆解 SIP002 的 ss:// 链接, 返回 (method, password, host, port)."""
    userinfo, rest = link[5:].split("@", 1)
    host, port = rest.split("#")[0].rsplit(":", 1)
    method, pwd = base64.b64decode(userinfo).decode().split(":", 1)
    return method, pwd, host, port


def valid_uuid(value: str) -> bool:
    """标准 VMess UUID 必须是 8-4-4-4-12 位十六进制字符."""
    return bool(re.fullmatch(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}", value or ""))


def qx_subscription(ss_nodes, vmess_nodes) -> str:
    """Quantumult X 原生节点格式: 纯节点行, 不写注释/非 ASCII 字符, 跳过非法 UUID."""
    lines = []
    for n in ss_nodes:
        method, pwd, host, port = split_ss_link(n["link"])
        tag = re.sub(r"[^A-Za-z0-9_-]+", "", n["name"]) or "SS"
        lines.append(
            f"shadowsocks={host}:{port}, method={method}, password={pwd}, "
            f"fast-open=false, udp-relay=false, tag={tag}"
        )
    for n in vmess_nodes:
        c = n["cfg"]
        if not valid_uuid(c["id"]):
            continue  # 源站 UUID 不合规时跳过, 避免 QX 判为 Response invalid
        tag = re.sub(r"[^A-Za-z0-9_-]+", "", n["name"]) or "VMess"
        # QX 的 vmess method 不接受 auto, 用解析器对 auto 的标准映射 aes-128-gcm
        parts = [f"vmess={c['add']}:{c['port']}, method=aes-128-gcm, password={c['id']}"]
        if c["net"] == "ws":
            parts.append("obfs=wss" if c["tls"] == "tls" else "obfs=ws")
        if c["path"]:
            parts.append(f"obfs-uri={c['path']}")
        if c["host"]:
            parts.append(f"obfs-host={c['host']}")
        if c["tls"] == "tls":
            parts.append("tls-verification=true")
        parts.extend(["fast-open=false", "udp-relay=false", f"tag={tag}"])
        lines.append(", ".join(parts))
    return "\n".join(lines) + "\n"


def ss_only_subscription(ss_nodes) -> str:
    """仅 SS 的订阅 (legacy ss:// 链接 Base64), Quantumult X 原生支持."""
    lines = []
    for n in ss_nodes:
        method, pwd, host, port = split_ss_link(n["link"])
        lines.append("ss://" + b64(f"{method}:{pwd}@{host}:{port}"))
    return b64("\n".join(lines))


def main() -> int:
    ss_nodes, vmess_nodes, source_status = [], [], {}
    for kind, url in SOURCES:
        try:
            html = fetch(url)
            if kind == "ss":
                got = parse_ss(html)
                ss_nodes.extend(got)
            else:
                got = parse_vmess(html)
                vmess_nodes.extend(got)
            source_status[url] = {"ok": True, "nodes": len(got)}
        except Exception as exc:  # noqa: BLE001
            source_status[url] = {"ok": False, "error": str(exc)}
            print(f"[WARN] {url}: {exc}", file=sys.stderr)

    all_nodes = ss_nodes + vmess_nodes
    if not all_nodes:
        # 两个来源都失败: 不覆盖旧结果, 退出码 1 让定时任务知道出错了
        print("[ERROR] 没有解析到任何节点, 保留上次生成结果", file=sys.stderr)
        return 1

    # 同一节点去重 (按链接)
    seen, dedup = set(), []
    for n in all_nodes:
        if n["link"] not in seen:
            seen.add(n["link"])
            dedup.append(n)
    all_nodes = dedup

    OUT.mkdir(parents=True, exist_ok=True)
    links = [n["link"] for n in all_nodes]
    (OUT / "mixed-links.txt").write_text("\n".join(links) + "\n", encoding="utf-8")
    (OUT / "mixed-subscription.txt").write_text(b64("\n".join(links)), encoding="utf-8")
    (OUT / "mixed-clash.yaml").write_text(clash_yaml(ss_nodes, vmess_nodes), encoding="utf-8")
    qx_text = qx_subscription(ss_nodes, vmess_nodes)
    (OUT / "qx-subscription.txt").write_text(qx_text, encoding="utf-8")
    (OUT / "qx.txt").write_text(qx_text, encoding="utf-8")  # 短路径, 便于 QX 直接订阅
    (OUT / "ss-only-subscription.txt").write_text(ss_only_subscription(ss_nodes), encoding="utf-8")

    status = {
        "updated_at": datetime.now(TZ).isoformat(timespec="seconds"),
        "total": len(all_nodes),
        "ss": len(ss_nodes),
        "vmess": len(vmess_nodes),
        "names": [n["name"] for n in all_nodes],
        "sources": source_status,
    }
    (OUT / "status.json").write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"[OK] {status['updated_at']}  共 {status['total']} 个节点 (SS {status['ss']} / VMess {status['vmess']})")
    for n in all_nodes:
        print("  -", n["name"])
    failed = [u for u, s in source_status.items() if not s["ok"]]
    if failed:
        print("[WARN] 部分来源失败:", ", ".join(failed), file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
