# vpnsci

学术论文全文获取工具，支持 100+ 中国高校。通过 MCP 协议接入 AI Agent，用自然语言搜索和获取论文。

> 本仓库 fork 自 [Rimagination/vpnsci](https://github.com/Rimagination/vpnsci)，新增易安联（EnLink）全隧道、钥匙环自动续期、CARSI、FlareSolverr，以及 Wiley/IEEE/Elsevier 的无头下载（以南京邮电大学为例实测）。

**获取原理**：
1. 先找免费来源（Unpaywall、arXiv）
2. 找不到则通过学校代理访问机构订阅资源（支持 WebVPN、EZproxy、EasyConnect、aTrust 四种方式）
3. 都不行则返回元数据（标题、摘要、引用数）

## 使用方式

### 通过 AI Agent（推荐）

vpnsci 通过 [MCP](https://modelcontextprotocol.io/) 协议接入 AI Agent，直接用自然语言交互即可。

**安装**：

对你的 AI Agent 说：

> 帮我安装这个 MCP 包：https://github.com/IoriAkatsuki/vpnsci

**使用示例**：

> 帮我搜几篇钙钛矿太阳能电池的最新论文

> 这篇论文的全文是什么？DOI: 10.1038/s41566-024-01234-5

> 帮我找 2023 年以后关于有机光伏的高引论文，下载 PDF

首次使用时 Agent 会询问你的学校，告诉它即可自动配置。

### 通过命令行

```bash
# 安装
pip install git+https://github.com/IoriAkatsuki/vpnsci

# 配置学校
vpnsci config-cmd --school 你的学校

# 搜索论文
vpnsci search "perovskite solar cells"

# 获取论文全文
vpnsci fetch "10.1038/s41566-024-01234-5"

# 批量获取
vpnsci batch dois.txt --output ./papers

# 查看支持的学校
vpnsci schools
```

## 支持的学校

内置 100+ 高校配置，包括清华、北大、复旦、浙大、上海交大等。大部分学校可直接使用。

少数学校需要额外配置 VPN 代理，首次使用时 Agent 会自动提示。支持 WebVPN、EZproxy、EasyConnect、aTrust 四种接入方式。

## 自动续期登录与 CARSI（以南京邮电大学 EnLink 为例）

- **自动续期**：运行一次 `vpnsci save-credentials`，账号密码存入系统钥匙环（libsecret / `secret-tool`），不写入明文文件。WebVPN 会话或统一认证票据过期时，会用无头浏览器自动重新登录。自动登录每次只尝试一次，失败（例如出现验证码）时返回 `needs_login`，并附上处理建议。
- **MCP 全程无头**：MCP 后台不会弹出浏览器窗口，需要人工介入时会在结果里返回状态和处理建议。
- **CARSI**：在 `~/.vpnsci/config.json` 中设置 `carsi_idp_entity_id`（南邮为 `https://idp.njupt.edu.cn/idp/shibboleth`）之后，WebVPN 反代过不了 Cloudflare 的出版商会改走「机构登录 + 无头浏览器」（目前只有 Wiley）。IdP 的使用条款页会被自动勾选同意，属性发布会按出版商记住。
- **FlareSolverr**：直连出版商（OA 页面、PDF）遇到 Cloudflare 挑战时，由 FlareSolverr 求解，再把 cookie 交给 requests 下载（实测 ACS 可以）。要求：服务与 vpnsci 出口相同（host 网络），且 Chromium 禁用 QUIC（策略 `QuicAllowed: false`）。
- 浏览器统一使用 `--disable-quic`：HTTP/3 会绕过透明代理（如 OpenClash），导致出口 IP 跳变，Cloudflare 会因此反复挑战。

## 易安联隧道（EnLink 全隧道，推荐）

WebVPN 反代出去时，Cloudflare 看到的是网关的 TLS 指纹（HTTP/1.1），很多出版商会因此一直弹挑战。隧道模式用 [openenlink](https://github.com/Snowflyt/openenlink) 建立和客户端（SwordAgent）一样的全隧道，在本机开一个 SOCKS5 代理（`127.0.0.1:1088`）。这样出网是学校 IP，TLS 指纹是本机浏览器自己的，CF 不再拦截。

- 隧道 token 由 vpnsci 自动获取：先用钥匙环里的账号无头登录 WebVPN，再调用 `/enlink/api/client/user/terminal/rules/<userId>`。token 只通过子进程的 stdin 传给 openenlink，不会出现在 argv、日志或文件里。
- 需要带 `connect` 子命令的 openenlink：用 [IoriAkatsuki/openenlink](https://github.com/IoriAkatsuki/openenlink/tree/njupt) 的 `njupt` 分支（这个补丁还没合入上游）。

  ```bash
  git clone -b njupt https://github.com/IoriAkatsuki/openenlink.git
  ```
- 配置（`~/.vpnsci/config.json`）：

  ```json
  {
    "tunnel_enabled": true,
    "tunnel_proxy_url": "socks5h://127.0.0.1:1088",
    "tunnel_command": "node /path/to/openenlink/src/cli.ts"
  }
  ```

- 管理命令：`vpnsci tunnel up | down | status`（`run` 在前台运行监管进程，供 systemd 调用）。监管进程掉线后会按退避重启。
- 开机自启：把 `contrib/vpnsci-tunnel.service` 复制到 `~/.config/systemd/user/`，然后执行 `systemctl --user enable --now vpnsci-tunnel`。
- 隧道健康时，出版商流量直接走代理，不做 WebVPN URL 转换；隧道不健康时，本次抓取自动回退 WebVPN → CARSI → FlareSolverr。
- ScienceDirect（Elsevier）走隧道时用 CloakBrowser 无头浏览器：文章页和 `pdf.sciencedirectassets.com` 各有一道 Cloudflare Turnstile，会自动点击复选框；按 PII 找本文的 `pdfft` 链接，跳到 PDF 域后在页内 fetch。直接 fetch pdfft 或用 requests 请求都会被判为机器人（403）。
- 南邮实测：IEEE、Wiley、Elsevier 走隧道都能下载 PDF（Elsevier 冷启动 15–60 秒，不需要 API key）；T&F 只能拿到摘要；RSC 的 id.rsc.org 无法访问。

FlareSolverr 的 podman quadlet 和 Chromium 禁用 QUIC 的策略见 `contrib/flaresolverr.container` 和 `contrib/flaresolverr-policies/`。

## 环境要求

- Python >= 3.10
- CloakBrowser（自动安装，用于 CAS 登录和 Cloudflare 绕过）
- Docker（仅部分学校需要，Agent 会自动提示）

## 免责声明

本项目是学术论文获取工具，帮助高校师生合法访问机构已订阅的学术资源。不包含任何 VPN 协议实现，不提供 VPN 连接功能。使用者应遵守相关法律法规和学校网络使用规范。

## 致谢

- [webvpn-converter](https://github.com/lcandy2/webvpn-converter) — 学校配置数据
- [Tuna-Erha-Bot](https://github.com/Konano/Tuna-Erha-Bot) — WebVPN 加密算法
- [ZJUWebVPN](https://github.com/eWloYW8/ZJUWebVPN) — 动态密钥方案
- [CASPaperTunneling](https://github.com/qiyang-ustc/CASPaperTunneling) — CAS 认证流程

## License

[MIT](LICENSE)
