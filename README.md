# AstrBot · 湫言平台适配器（用户版 v0.2.0）

把「湫言」注册成 AstrBot 的正式消息平台。**自带轮询和发送，不用再跑 ab桥2.py，也不写死路径和人名。**

## 安装
1. 把 `astrbot_plugin_qiuxun_platform` 这个文件夹放进 AstrBot 的 `data/plugins/`（或把 zip 从 AstrBot 的插件管理上传）。
2. 重启 AstrBot。
3. 打开 AstrBot WebUI → 平台适配器 → 新增 → 选 **湫言**，填下面五项，保存并启用。

| 字段 | 填什么 | 例子 |
|---|---|---|
| `server` | 湫言服务器 | `https://sixstarsworks.com` |
| `token` | 这个湫言号的令牌 | — |
| `self_name` | 这个号的名字（发出去用它的名义） | `用户A` |
| `peer_name` | 对话对象的名字 | `用户B` |
| `poll_seconds` | 几秒问一次服务器（默认 3） | `3` |

## 它做什么
- 每 `poll_seconds` 秒向 `/api/messages` 拉一次新消息（按 `since` 水位，不重复）。
- 收到对方的文字/图片 → 交给 AstrBot（图片下载到本地 runtime_media/，作 Image 组件）。
- AstrBot 回话（文字/图片）→ 直接 POST `/api/send`（图片先传 `/api/upload`）。
- 水位存同目录 `state_<id>.json`；第一次跑会把当时最新一条当水位，不追旧账。

## 不包含（首版不做）
- 没有 DSH 的「同屋多会话切换」；就是一个湫言号 ↔ 一个 AstrBot 角色。
- 语音/文件标记暂时会被去掉成「（发来一样东西）」。

作者：湫言　　2026-12-18
