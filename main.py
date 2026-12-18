"""湫言平台适配器 · 用户版 v0.2.2（2026-12-18）

让 AstrBot 把「湫言」当成一个正式的消息平台：不用再手工跑 ab桥2.py。
一个插件自带轮询与发送。

在 AstrBot 的「平台适配器」里新增一个「湫言」：
    server      湫言服务器（默认 https://sixstarsworks.com）
    token       湫言号的令牌
    self_name   这个湫言号的名字（例如 用户A）
    peer_name   对话对象的名字（例如 用户B）
    poll_seconds 轮询秒数（默认 3）

进出消息都走湫言服务器 API，图片会下载给 AstrBot；AstrBot 发出的图片会传回湫言。
"""
from __future__ import annotations

import asyncio
import base64
import json
import os
import re
import time
from pathlib import Path
from urllib.parse import quote

from aiohttp import ClientSession, ClientTimeout

from astrbot.api import logger
from astrbot.api.star import Context, Star, StarTools
from astrbot.api.platform import (
    AstrBotMessage,
    AstrMessageEvent,
    MessageMember,
    MessageType,
    Platform,
    PlatformMetadata,
    register_platform_adapter,
)
from astrbot.core.message.components import File, Image, Plain, Record

默认服务器 = "https://sixstarsworks.com"


def _取纯文本(chain) -> str:
    """把消息链里的文字拼在一起；图片先写 [[图:file]] 记号。"""
    列表 = getattr(chain, "chain", None)
    if not isinstance(列表, (list, tuple)):
        列表 = []
    段们 = []
    for c in 列表:
        if isinstance(c, Plain):
            段们.append(getattr(c, "text", "") or "")
        elif isinstance(c, Image):
            段们.append("[[图:%s]]" % (getattr(c, "file", "") or ""))
        else:
            t = getattr(c, "text", None)
            if t:
                段们.append(str(t))
    return "".join(段们).strip()


class 湫言事件(AstrMessageEvent):
    """AstrBot 回话时 → 直接发到湫言服务器。"""

    async def send(self, message) -> None:
        await super().send(message)
        fn = getattr(self, "_湫言发送", None)
        if fn is not None:
            await fn(message)


@register_platform_adapter(
    "qiuxun",
    "湫言（手机 / 电脑）",
    default_config_tmpl={
        "id": "湫言",
        "server": 默认服务器,
        "token": "",
        "self_name": "",
        "peer_name": "",
        "poll_seconds": 3,
    },
    adapter_display_name="湫言",
    support_streaming_message=False,
)
class 湫言适配器(Platform):
    def __init__(self, platform_config: dict, platform_settings: dict, event_queue: asyncio.Queue) -> None:
        super().__init__(platform_config, event_queue)
        self.settings = platform_settings
        self.服务器 = str(platform_config.get("server") or 默认服务器).rstrip("/")
        self.令牌 = str(platform_config.get("token") or "").strip()
        self.我的名 = str(platform_config.get("self_name") or "").strip()
        self.对方名 = str(platform_config.get("peer_name") or "").strip()
        try:
            self.轮询秒 = max(1.0, float(platform_config.get("poll_seconds") or 3))
        except Exception:
            self.轮询秒 = 3.0
        self.metadata = PlatformMetadata(
            name="qiuxun",
            description="湫言（手机/电脑）",
            id=str(platform_config.get("id") or "湫言"),
            support_proactive_message=True,
        )
        self._停 = asyncio.Event()
        self._http: ClientSession | None = None
        self._水位 = 0
        安全名 = re.sub(r"[^0-9A-Za-z_\u4e00-\u9fff-]", "_", str(self.metadata.id))
        插件数据目录 = StarTools.get_data_dir("astrbot_plugin_qiuxun_platform")
        self._水位文件 = 插件数据目录 / ("state_%s.json" % 安全名)
        self._图目录 = 插件数据目录 / "runtime_media"

    # ── 元信息 ──
    def meta(self) -> PlatformMetadata:
        return self.metadata

    # ── 水位（不追旧账） ──
    def _读水位(self) -> int:
        try:
            return int(json.loads(self._水位文件.read_text(encoding="utf-8")).get("last", 0))
        except Exception:
            return 0

    def _存水位(self) -> None:
        try:
            self._水位文件.write_text(json.dumps({"last": int(self._水位)}), encoding="utf-8")
        except Exception as e:
            logger.warning("[湫言平台] 存水位失败：%s" % e)

    async def _云(self, method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
        if self._http is None:
            return {"ok": False, "error": "http 未启动"}
        headers = {"Authorization": "Bearer " + self.令牌}
        try:
            async with self._http.request(method, self.服务器 + path, params=params, json=body, headers=headers) as r:
                try:
                    j = await r.json(content_type=None)
                except Exception:
                    return {"ok": False, "error": "HTTP %s %s" % (r.status, (await r.text())[:80])}
                if not isinstance(j, dict):
                    return {"ok": False, "error": "返回不是 JSON 对象"}
                return j
        except Exception as e:
            return {"ok": False, "error": str(e)}

    async def _下载图(self, 名: str) -> str:
        """[[图:名]] → 本地图片路径（给 AstrBot 的 Image 组件）。"""
        try:
            基名 = os.path.basename(str(名).strip())
            if not 基名:
                return ""
            self._图目录.mkdir(parents=True, exist_ok=True)
            本地 = self._图目录 / 基名
            if 本地.exists() and 本地.stat().st_size > 0:
                return str(本地)
            async with self._http.get(self.服务器 + "/images/" + quote(基名)) as r:
                if r.status != 200:
                    return ""
                data = await r.read()
            本地.write_bytes(data)
            return str(本地)
        except Exception as e:
            logger.warning("[湫言平台] 下图失败 %s：%s" % (名, e))
            return ""

    async def _下载贴纸(self, 名: str) -> str:
        """[[贴纸:名]] → 本地 png 路径（手机 /手机/表情包/...，男表情兜底）。"""
        try:
            名 = str(名).strip()
            if not 名:
                return ""
            self._图目录.mkdir(parents=True, exist_ok=True)
            本地 = self._图目录 / ("贴纸_" + 名.replace("/", "_").replace("\\", "_") + ".png")
            if 本地.exists() and 本地.stat().st_size > 0:
                return str(本地)
            段 = "/".join(quote(x, safe="") for x in 名.split("/"))
            根 = self.服务器 + "/" + quote("手机") + "/" + quote("表情包")
            if re.match(r"^(男|女|双星)/", 名):
                地址们 = [根 + "/" + 段 + ".png"]
            else:
                地址们 = [根 + "/" + 段 + ".png", 根 + "/" + quote("男") + "/" + 段 + ".png"]
            for 地址 in 地址们:
                async with self._http.get(地址) as r:
                    if r.status != 200:
                        continue
                    ct = str(r.headers.get("Content-Type") or "")
                    if not ct.startswith("image/"):
                        continue
                    本地.write_bytes(await r.read())
                    return str(本地)
            return ""
        except Exception as e:
            logger.warning("[湫言平台] 下贴纸失败 %s：%s" % (名, e))
            return ""

    async def _投递(self, 文: str, mid: int) -> None:
        文2 = re.sub(r"\[\[[^\]]+\]\]", "", 文).strip()
        组件 = []
        if 文2:
            组件.append(Plain(文2))

        for 段 in re.findall(r"\[\[([^\]]+)\]\]", 文):
            if 段.startswith("图:"):
                名 = 段[2:].strip()
                本地 = await self._下载图(名)
                if 本地:
                    组件.append(Image(file=本地))
            elif 段.startswith("贴纸:"):
                名 = 段[3:].strip()
                本地 = await self._下载贴纸(名)
                if 本地:
                    组件.append(Image(file=本地))
            elif 段.startswith("文件:"):
                名 = 段[3:].split("|", 1)[0].strip()
                本地 = await self._下载图(名)
                if 本地:
                    组件.append(File(name=名, file=本地))
            elif 段.startswith("语音:"):
                名 = 段[3:].split("|", 1)[0].strip()
                本地 = await self._下载图(名)
                if 本地:
                    组件.append(Record(file=本地))

        if not 文2:
            文2 = "（对方发来一条消息）"
        消息 = AstrBotMessage()
        消息.self_id = self.metadata.id or "qiuxun"
        消息.sender = MessageMember(user_id=self.对方名, nickname=self.对方名)
        消息.type = MessageType.FRIEND_MESSAGE
        消息.session_id = self.对方名
        消息.message_id = "qx-%d-%d" % (int(time.time() * 1000), mid)
        消息.message = 组件
        消息.message_str = 文2
        消息.raw_message = {"text": 文}
        消息.timestamp = int(time.time())
        await self.handle_msg(消息)
        logger.info("[湫言平台] 收到 %s：%s" % (self.对方名, 文2[:40].replace("\n", " ")))

    async def _一轮(self) -> None:
        j = await self._云("GET", "/api/messages", {"peer": self.对方名, "since": self._水位, "limit": 20})
        if not j.get("ok"):
            return
        新 = [m for m in (j.get("messages") or [])
              if (m.get("sender") or "") == self.对方名 and (m.get("receiver") or "") == self.我的名]
        新.sort(key=lambda m: int(m.get("id") or 0))
        for m in 新:
            try:
                mid = int(m.get("id") or 0)
            except Exception:
                continue
            if mid <= self._水位:
                continue
            self._水位 = mid
            self._存水位()
            文 = (m.get("body") or "").strip()
            if not 文:
                continue
            await self._投递(文, mid)

    # ── 收：自带的轮询（不靠 ab桥2） ──
    async def run(self) -> None:
        缺 = [n for n in ("令牌", "我的名", "对方名") if not getattr(self, n)]
        if 缺:
            logger.error("[湫言平台] 没配全：server / token / self_name / peer_name（%s）" % "、".join(缺))
            await self._停.wait()
            return
        self._http = ClientSession(timeout=ClientTimeout(total=30))
        try:
            self._水位 = self._读水位()
            if not self._水位:
                # 第一次跑：把当下最新一条当水位，不把旧账再演一遍
                j = await self._云("GET", "/api/messages", {"peer": self.对方名, "since": 0, "limit": 1})
                最新 = j.get("messages") or []
                if 最新:
                    self._水位 = max(int(m.get("id") or 0) for m in 最新)
                    self._存水位()
            logger.info("[湫言平台] 启动：%s <=> %s（%s，%s 秒一问）" % (self.我的名, self.对方名, self.服务器, self.轮询秒))
            while not self._停.is_set():
                try:
                    await self._一轮()
                except Exception as e:
                    logger.warning("[湫言平台] 轮询出错：%s" % e)
                try:
                    await asyncio.wait_for(self._停.wait(), timeout=self.轮询秒)
                except asyncio.TimeoutError:
                    pass
        finally:
            try:
                await self._http.close()
            except Exception:
                pass

    async def handle_msg(self, message: AstrBotMessage) -> None:
        ev = self.create_event(message)
        try:
            ev.is_wake = True
            ev.is_at_or_wake_command = True
        except Exception:
            pass
        self.commit_event(ev)

    def create_event(self, message: AstrBotMessage):
        ev = 湫言事件(
            message_str=message.message_str,
            message_obj=message,
            platform_meta=self.meta(),
            session_id=message.session_id,
        )
        ev._湫言发送 = self._发消息
        return ev

    # ── 发：AB → 湫言（直接 HTTP，不走输出文件） ──
    async def _回图(self, 段: str) -> str:
        """段里若有 [[图:local路径或URL]] → 上传到湫言，返回 [[图:云端名]]；失败返回空。"""
        m = re.search(r"\[\[图:([^\]]+)\]\]", 段 or "")
        if not m:
            return ""
        地址 = m.group(1).strip()
        data = None
        try:
            if 地址.startswith("http://") or 地址.startswith("https://"):
                async with self._http.get(地址) as r:
                    if r.status == 200:
                        data = await r.read()
            elif os.path.exists(地址):
                data = Path(地址).read_bytes()
        except Exception as e:
            logger.warning("[湫言平台] 回图读取失败：%s" % e)
            return ""
        if not data:
            return ""
        后缀 = os.path.splitext(地址)[1] or ".jpg"
        名 = "ab_%s%s" % (time.strftime("%Y%m%d_%H%M%S"), 后缀)
        j = await self._云("POST", "/api/upload", body={"name": 名, "data": base64.b64encode(data).decode("ascii")})
        if j.get("ok") and j.get("name"):
            return "[[图:%s]]" % j["name"]
        logger.warning("[湫言平台] 回图上传失败：%s" % (j.get("error") or ""))
        return ""

    async def _发一段(self, 段: str) -> bool:
        """发一段；遇到“发得太快了”就退避重试，不把正文丢了。"""
        for 次 in range(1, 6):
            j = await self._云("POST", "/api/send", body={"from": self.我的名, "to": self.对方名, "text": 段})
            if j.get("ok"):
                logger.info("[湫言平台] 发出：%s" % 段[:40].replace("\n", " "))
                return True
            错 = str(j.get("error") or "")
            logger.warning("[湫言平台] 发送失败（第 %d/5 次）：%s" % (次, 错))
            if 次 < 5:
                await asyncio.sleep(min(2.0 * 次, 6.0))
        logger.error("[湫言平台] 这一段 5 次都没发出，放弃：%s" % 段[:60])
        return False

    async def _发消息(self, message) -> None:
        文 = _取纯文本(message)
        if not 文:
            return
        段们 = [s.strip() for s in 文.split("\n") if s.strip()]
        for 段 in 段们:
            if "[[图:" in 段:
                替 = await self._回图(段)
                if 替:
                    段 = 替
                else:
                    continue
            await self._发一段(段)
            await asyncio.sleep(1.0)

    async def send_by_session(self, session, message_chain) -> None:
        await self._发消息(message_chain)

    async def terminate(self) -> None:
        self._停.set()


class 湫言平台插件(Star):
    """只为让 AstrBot 认这个插件；适配器注册在模块顶层。"""

    def __init__(self, context: Context, config: dict | None = None):
        super().__init__(context, config)

    async def initialize(self) -> None:
        logger.info("[湫言平台] 用户版 0.2.2 已就位（自带轮询，不用 ab桥2）")

    async def terminate(self) -> None:
        pass
