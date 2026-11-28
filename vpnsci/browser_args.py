"""所有 CloakBrowser 实例共用的启动参数。"""

# --disable-quic: Chrome 升级到 HTTP/3(UDP) 后会绕过透明代理(如 OpenClash), 出口 IP 在代理/直连间跳变,
# cf_clearance 绑定 IP, 于是 Cloudflare 反复重新挑战(2026-11-27 实测: 禁用后 12 次请求出口一致)。
BROWSER_ARGS = ["--disable-features=CrossOriginOpenerPolicy", "--disable-quic"]
