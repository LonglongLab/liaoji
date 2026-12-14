<div align="center">

<img src="docs/assets/liaoji.svg" width="88" height="88" alt="聊册标志" />

# 聊册 · Liaoji

### 让重要的对话，随时找得到。

把电脑上的聊天记录，变成自己的可搜索档案。<br />在自己的服务器保存，在浏览器里重读，把想分享的部分单独留下。

*Local-first WeChat chat archive, full-text search, offline HTML export, self-hosted web archive, and **scoped MCP Server (Streamable HTTP + OAuth)** for Claude Code, Cursor, and Codex.*

[![官方网站](https://img.shields.io/badge/官网-liaoji.gcdev.dev-245b3f)](https://liaoji.gcdev.dev/) [![MCP](https://img.shields.io/badge/MCP-Streamable%20HTTP%20%2B%20OAuth-1f6feb)](#mcp-server-claude-code--cursor--codex) [![部署方式](https://img.shields.io/badge/部署-自托管-137a3d)](#快速开始) [![运行时](https://img.shields.io/badge/运行时-Python-3178c6)](#选择运行时) [![授权](https://img.shields.io/badge/授权-源码可查看与自构建-6b7280)](SOURCE-LICENSE.txt)

[官方网站](https://liaoji.gcdev.dev/) · [下载桌面端（Windows / Mac）](https://liaoji.gcdev.dev/download/) · [完整操作手册](https://liaoji.gcdev.dev/docs/) · [微信记录接入 MCP](https://liaoji.gcdev.dev/docs/wechat-mcp/) · [Docker 一键部署](https://liaoji.gcdev.dev/docs/wechat-self-hosted/) · [English Guide](https://liaoji.gcdev.dev/docs/en/)

[为什么用聊册](#为什么用聊册) · [功能亮点](#功能亮点) · [MCP Server](#mcp-server-claude-code--cursor--codex) · [快速开始](#快速开始) · [构建指南](BUILD.md)

</div>

---

## 为什么用聊册

一段值得回看的讨论、一张当时随手发出的照片、一句多年后还想找到的话。

**聊天记录的价值，往往在聊完之后。** 聊册把已在本地整理好的记录接到你自己的归档服务上，让它们可以被查找、阅读、导出和分享。

- **找回一句话**：用关键词和筛选缩小范围，再回到会话里读上下文。
- **换个设备继续看**：电脑负责采集与同步，手机和其他电脑通过远程网页访问已归档内容。
- **留下一段完整讨论**：按范围导出离线 HTML 网页包，或制作可撤销的分享链接。
- **按会话授权给 AI 检索（MCP）**：通过远程 OAuth `/mcp` 只读端点或桌面本机 MCP，按指定聊天范围安全连接 Claude Code、Cursor、Codex 等 AI 工具。
- **把历史留在自己手里**：自己选择服务器、对象存储和备份位置。

> 本仓库是聊册（Liaoji）的**远程端**，接收本地端同步的已解析记录。它不能单独读取或解密微信数据库；首次建立档案需要配合 [Windows x64 / Apple Silicon Mac 本地客户端](https://liaoji.gcdev.dev/download/)。

### 常用文档入口

- [聊册官网首页](https://liaoji.gcdev.dev/) · [下载 Windows / Mac 安装包](https://liaoji.gcdev.dev/download/) · [English Overview](https://liaoji.gcdev.dev/docs/en/)
- [Windows 微信 4.x 聊天记录导出与备份指南](https://liaoji.gcdev.dev/docs/windows-wechat-export/)
- [Mac（Apple Silicon）微信 4.x 免费导出与备份指南](https://liaoji.gcdev.dev/docs/mac-wechat-export/)
- [微信语音批量导出 MP3 与离线永久保存](https://liaoji.gcdev.dev/docs/wechat-voice-export/)
- [微信聊天记录接入 MCP（Claude Code / Cursor / Codex）](https://liaoji.gcdev.dev/docs/wechat-mcp/)
- [Docker 自托管微信聊天记录归档与手机浏览器回看](https://liaoji.gcdev.dev/docs/wechat-self-hosted/)
- [微信聊天记录备份与导出方案对比](https://liaoji.gcdev.dev/docs/compare/)

## 功能亮点

以下完整网页能力以 **Python 自托管 + SQLite** 为准（见[选择运行时](#选择运行时)）。

| 🔎 从关键词找到上下文 | 💬 像读聊天一样重温历史 |
| --- | --- |
| 中文检索与会话、日期等筛选，帮助你从一段模糊的记忆回到具体记录。 | 按会话浏览文字与已同步的图片、语音、视频、文件，保留阅读时的上下文。 |
| **🔗 分享选中的片段** | **📦 导出一份可带走的记录** |
| 生成独立分享快照，预览脱敏结果，设置有效期或撤销链接；公开分享支持 HTML / Markdown 读取。 | 选择会话、时间范围和媒体类型，生成离线 HTML 网页包；也可查看群聊发言统计。 |
| **🛡️ 管好访问与设备** | **🤖 精细授权 AI 工具（远程 MCP）** |
| 浏览器登录与设备同步分开授权，支持 TOTP 两步验证、应用锁和设备撤销。 | 通过 OAuth 接入 `/mcp` 纯读端点，按指定微信号与聊天范围授权检索与附件元数据，可随时撤销。 |
| **🗄️ 为长期保存做准备** | **⚡ 单向追加、互不误删** |
| 管理腾讯云 COS / S3 兼容附件存储与定期自动备份，支持空数据卷隔离恢复。 | 远程是只增不减的历史全集，清理本机缓存或旧文件不会反向删除远程档案。 |

媒体浏览取决于本地解析和附件同步是否完成；语音播放不等于自动转写。备份仍需按自己的环境验证恢复流程。

## 一台电脑归档，多个设备阅读

```mermaid
flowchart LR
    A["自己的微信数据"] --> B["本地客户端\n采集 · 解密 · 解析"]
    B -->|"已解析记录与附件 · 增量同步"| C["自己的远程归档\n保存 · 检索 · 备份"]
    C --> D["电脑 / 手机浏览器\n阅读 · 搜索 · 导出"]
    C --> E["选定内容的分享快照\n可到期 · 可撤销"]
```

**原始微信数据的解析留在本地。** 远程保存已解析档案；本地状态变化不会通过同步触发远程删除。分享只读取选定内容的快照，每个链接都有独立的访问边界。

## MCP Server (Claude Code / Cursor / Codex)

**Liaoji (聊册)** ships a built-in **Streamable HTTP MCP Server** with **per-chat scoped authorization** (up to 500 selected chats per grant, revocable and rotatable anytime) instead of exposing an entire chat database to an LLM:

- **Local Desktop MCP** (Windows x64 & Apple Silicon macOS): `http://127.0.0.1:8000/mcp` with Bearer token authentication — exposes 6 read-only tools + 1 local on-demand sync tool.
- **Self-Hosted Remote MCP** (this repository, SQLite mode): `https://<your-domain>/mcp` with standard **OAuth** — exposes 6 strictly read-only tools over HTTPS for cross-device AI clients.
- **Full MCP Setup Guide**: [https://liaoji.gcdev.dev/docs/wechat-mcp/](https://liaoji.gcdev.dev/docs/wechat-mcp/)

### Exposed MCP Tools

| Tool | Scope | Description |
| --- | --- | --- |
| `liaoji_get_access_context` | Local & Remote | Inspect currently authorized WeChat chats, capabilities, and archive sync freshness. |
| `liaoji_search` | Local & Remote | Search authorized messages (including voice transcripts), conversations, contacts, or filenames. |
| `liaoji_get_context` | Local & Remote | Read a bounded chronological window before and after an anchor message ID or timestamp. |
| `liaoji_get_messages` | Local & Remote | Paginate messages within a specific authorized conversation. |
| `liaoji_read_file` | Local & Remote | Read authorized attachment text content or file metadata. |
| `liaoji_get_downloads` | Local & Remote | Retrieve download index metadata for authorized chat attachments. |
| `liaoji_sync_conversation` | Local Only | Trigger incremental sync for one authorized conversation on the local desktop app. |

### Client Configuration Examples

**Cursor (`~/.cursor/mcp.json`) — Local Desktop MCP (Bearer Token):**

```json
{
  "mcpServers": {
    "liaoji_local": {
      "url": "http://127.0.0.1:8000/mcp",
      "headers": {
        "Authorization": "Bearer YOUR_GRANT_TOKEN"
      }
    }
  }
}
```

**Cursor (`~/.cursor/mcp.json`) — Self-Hosted Remote MCP (OAuth):**

```json
{
  "mcpServers": {
    "liaoji_remote": {
      "url": "https://archive.example.com/mcp",
      "auth": {
        "CLIENT_ID": "cursor"
      }
    }
  }
}
```

**Claude Code CLI:**

```sh
# Local Desktop MCP
claude mcp add --transport http --scope user liaoji_local "http://127.0.0.1:8000/mcp" --header "Authorization: Bearer YOUR_GRANT_TOKEN"

# Self-Hosted Remote MCP (OAuth)
claude mcp add --transport http --scope user --client-id claude-code --callback-port 43120 liaoji_remote "https://archive.example.com/mcp"
```

## 快速开始

### 1. 准备环境

自托管源码构建需要 **Python 3.12+、uv、Git、Node.js 22.13+、Corepack**，以及 Linux Docker / Buildx。Windows 可用 Docker Desktop 的 Linux 容器。

建议使用 Node.js 24 LTS；pnpm 版本由仓库的 `packageManager` 固定。构建过程需要联网下载依赖。

### 2. 拉取并构建

```sh
git clone https://github.com/LonglongLab/liaoji.git
cd liaoji
python build.py --verify-only
python build.py
```

第一条 Python 命令核对源码清单；第二条构建远程网页与本机 Docker 镜像。**构建不会自动部署或上传镜像。**

### 3. 配置自己的服务

在 `chat-archive/deploy/self-hosted-distribution/` 中，把 `configuration.example` 复制为 `.env`，填写自己的域名、端口等配置，并将两条第一方镜像引用设为刚构建的本机标签。

接着按 [BUILD.md 的自构建部署步骤](BUILD.md)启动服务、获取首次设置令牌并打开自己的 HTTPS 站点。源码自构建使用 Compose 模板；`install.sh` 下载官方发行镜像的流程不适用于这一步。

### 4. 连接电脑，开始归档

在网页中设置登录口令、按需启用两步验证，配置附件存储与备份，再将本地客户端配对到自己的服务。首批同步完成后，即可从远程网页阅读与搜索。

首次设置令牌和配对材料只交给自己的设备。服务器接收的档案包含可读的聊天内容，部署在你信任和管理的环境中。

## 选择运行时

**想使用完整的聊天档案网页，使用 Python 自托管 + SQLite。**

| 能力 | Python 自托管 + SQLite |
| --- | --- |
| 接收同步 | 当前富记录模型 |
| 元数据 / 附件 | SQLite / S3 兼容对象存储 |
| 浏览器登录与站点设置 | 支持 |
| 中文索引搜索、统计与 HTML 导出 | 支持 |
| 分享快照与 HTML / Markdown 直读 | 支持 |
| 远程只读 MCP（OAuth `/mcp` 按会话授权） | 支持 |
| 服务器定期备份与长任务 | 支持，需配置 |
| 微信数据库解密 / 本地采集 | 无 |

Python 的 PostgreSQL 存储分支也保留在源码中，但其记录模型目前停留在 v1，不等同于上述 SQLite 完整体验。客户端按服务端实际声明的能力启用功能。

## 给开发者

| 路径 | 内容 |
| --- | --- |
| `chat-archive/backend/src/chat_archive/server/` | Python 自托管 API、认证、分享与后台任务 |
| `chat-archive/frontend/` | Vue 3 + TypeScript 远程网页 |
| `chat-archive/contracts/openapi.yaml` | OpenAPI 接口契约 |
| `chat-archive/deploy/self-hosted-distribution/` | Docker / Compose 自托管模板 |
| `source-release.json` | 来源快照与逐文件 SHA-256 |

<details>
<summary>只检查或构建某一部分</summary>

在仓库根目录执行：

```sh
python build.py --frontend-only
python build.py --backend-only
```

分别构建网页或 Python wheel。

修改源码后，先审阅差异，再用 `python build.py --allow-modified` 构建。此源码导出不附带原 monorepo 的测试、开发环境或 Git 历史，完整构建说明见 [BUILD.md](BUILD.md)。

</details>

## 常见问题

<details>
<summary>只部署这个仓库，就能导入微信历史吗？</summary>

不能。微信采集、数据库解密、原始消息解析和媒体解码在本地客户端进行。远程端只接收整理后的领域记录与附件，不包含这些本地实现或其运行依赖。

</details>

<details>
<summary>聊天内容会传到谁那里？这是端到端加密吗？</summary>

同步目标是你配对的服务器及其配置的对象存储。服务端需要读取已解析内容来提供检索和网页阅读，因此这里不声称端到端加密；服务器、存储和备份的访问权限都需要由部署者管理。项目保留登录、TOTP、备份及存储凭据保护所需的通用加密。

</details>

<details>
<summary>撤销分享后，对方已经保存的内容会消失吗？</summary>

撤销会停止链接后续访问，但不能收回对方已下载、复制或截图的内容。发布前请检查分享范围与脱敏预览；分享链接本身也属于访问凭证。

</details>

## 反馈与参与

欢迎通过 [Issues](https://github.com/LonglongLab/liaoji/issues) 描述问题或提出想法。复现材料请用合成数据，并附版本、运行时和操作步骤；不要上传真实聊天、联系人、数据库、日志原件或访问令牌。

如果聊册对你有帮助，欢迎点一颗 ⭐，也欢迎告诉我们：你最想找回怎样的一段对话？

## 授权

本仓库公开可见，第一方源码适用 [源码自构建使用授权](SOURCE-LICENSE.txt)：允许审阅、研究、修改并在自己的设备或服务器上构建运行；**未采用 OSI 开源许可证，未授予向第三方再分发或转许可的权限。** 第三方代码、依赖和资源保留各自许可证，见 `chat-archive/third_party/`。

请仅处理自己的数据或已获得合法授权的数据；本项目与微信 / 腾讯无隶属关系。
