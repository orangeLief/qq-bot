# -*- coding: utf-8 -*-
"""OneBot 11 适配：NapCat 反向 WebSocket 收事件，HTTP API 发消息。"""

import asyncio
import json
import sys
import time

import requests
import websockets

import core

API = core.CFG.get("onebot_api") or "http://127.0.0.1:3000"
TOKEN = core.CFG.get("onebot_token") or ""
WS_HOST = core.CFG.get("ws_host") or "127.0.0.1"
WS_PORT = int(core.CFG.get("ws_port") or 8081)
HEADERS = {"Authorization": "Bearer " + TOKEN} if TOKEN else {}
SESSION = requests.Session()


def call_api(action, payload):
    url = "%s/%s" % (API.rstrip("/"), action)
    last = None
    for attempt in range(2):
        try:
            r = SESSION.post(url, json=payload, headers=HEADERS, timeout=15)
            r.raise_for_status()
            return r.json()
        except Exception as e:
            last = e
            if attempt == 0:
                time.sleep(0.5)
    raise last


def send_onebot(chat_id, text, is_group):
    if is_group:
        call_api("send_group_msg", {"group_id": int(chat_id), "message": text})
    else:
        call_api("send_private_msg", {"user_id": int(chat_id), "message": text})


def to_text(message, self_id):
    """OneBot 消息段 -> (文本, 是否@我, 图片, 引用, 合并转发, 视频)"""
    if isinstance(message, str):
        return message, ("@" in message), [], [], [], []
    parts, at_me, images, replies, forwards, videos = [], False, [], [], [], []
    for seg in message or []:
        t = seg.get("type")
        data = seg.get("data") or {}
        if t == "text":
            parts.append(data.get("text") or "")
        elif t == "at":
            qq = str(data.get("qq") or "")
            if qq == str(self_id):
                at_me = True
                parts.append("@我 ")
            else:
                parts.append("@" + (data.get("name") or qq) + " ")
        elif t == "reply":
            mid = data.get("id")
            if mid:
                replies.append(mid)
            else:
                parts.append("（引用）")
        elif t == "forward":
            fid = data.get("id") or data.get("message_id")
            if fid:
                forwards.append(str(fid))
            parts.append("[合并转发]")
        elif t == "face":
            parts.append("[表情]")
        elif t == "image":
            images.append(data.get("url") or data.get("file") or "")
            parts.append("[图片]")
        elif t == "video":
            src = data.get("url") or data.get("file") or ""
            if src:
                videos.append(src)
            parts.append("[视频]")
        else:
            parts.append("")
    return "".join(parts), at_me, images, replies, forwards, videos


def fetch_forward(fid):
    for payload in ({"id": fid}, {"message_id": fid}):
        try:
            data = call_api("get_forward_msg", payload).get("data") or {}
        except Exception as e:
            core.log("取合并转发失败: %s" % e)
            continue
        nodes = data.get("messages") or data.get("message") or []
        if nodes:
            return nodes
    return []


def flatten_forward(nodes, self_id, depth=0):
    """把合并转发展成 [昵称：内容] 行，顺手收图片。"""
    lines, images, videos = [], [], []
    for node in (nodes or [])[:50]:
        if isinstance(node, str):
            continue
        sender = node.get("sender") or {}
        who = sender.get("card") or sender.get("nickname") or str(sender.get("user_id") or "")
        text, _, imgs, _replies, forwards, vids = to_text(node.get("message"), self_id)
        text = " ".join((text or "").split())
        images.extend([u for u in imgs if u])
        videos.extend([u for u in vids if u])
        if forwards and depth < 2:
            for fid in forwards[:1]:
                sub_text, sub_imgs, sub_vids = flatten_forward(fetch_forward(fid), self_id, depth + 1)
                images.extend(sub_imgs)
                videos.extend(sub_vids)
                if sub_text:
                    text = (text + " [里面还有一层合并转发]\n" + sub_text).strip()
        if text or imgs:
            lines.append("%s：%s" % (who or "某人", text or "[图片]"))
    return "\n".join(lines), images, videos


def quote_info(msg_id):
    """取被引用消息的 (发送者, 文本, 是否是我发的, 图片url列表, 视频url列表)。"""
    try:
        data = call_api("get_msg", {"message_id": msg_id}).get("data") or {}
    except Exception as e:
        core.log("取引用消息失败: %s" % e)
        return "", "", False, [], []
    sender = data.get("sender") or {}
    who = sender.get("card") or sender.get("nickname") or str(sender.get("user_id") or "")
    from_self = str(sender.get("user_id") or "") == str(core.SELF_ID)
    text, _, images, _r, _f, videos = to_text(data.get("message"), core.SELF_ID)
    text = (text or "").strip()
    return who, text, from_self, [u for u in images[:2] if u], [u for u in videos[:2] if u]


def with_images(text, images):
    """把 [图片] 占位替换成模型看到的描述。"""
    if not images:
        return text
    limit = max(0, int(core.CFG.get("vision_max") or 3))
    out, used = [], 0
    for chunk in text.split("[图片]"):
        out.append(chunk)
        if used < len(images):
            url = images[used]
            used += 1
            desc = core.describe_image(url) if used <= limit else ""
            out.append("[图片：%s]" % desc if desc else "[图片]")
    return "".join(out)


def with_videos(text, videos):
    """把 [视频] 占位替换成模型看到的描述。"""
    if not videos:
        return text
    limit = max(0, int(core.CFG.get("video_max") or 3))
    out, used = [], 0
    for chunk in text.split("[视频]"):
        out.append(chunk)
        if used < len(videos):
            url = videos[used]
            used += 1
            desc = core.describe_video(url) if used <= limit else ""
            out.append("[视频：%s]" % desc if desc else "[视频]")
    return "".join(out)


def build_event(data):
    mtype = data.get("message_type")
    self_id = data.get("self_id") or core.SELF_ID
    text, at_me, images, replies, forwards, videos = to_text(data.get("message"), self_id)
    if forwards:
        blocks = []
        for fid in forwards[:2]:
            sub, sub_imgs, sub_vids = flatten_forward(fetch_forward(fid), self_id)
            if sub:
                blocks.append("[合并转发开始]\n" + sub + "\n[合并转发结束]")
            images.extend([u for u in sub_imgs if u])
            videos.extend([u for u in sub_vids if u])
        if blocks:
            text = text.replace("[合并转发]", "\n" + "\n".join(blocks) + "\n", 1).replace("[合并转发]", "")
        core.log("合并转发：%d 个节点，%d 张图，%d 个视频" % (len(forwards), len(images), len(videos)))
    if mtype == "private":
        text = with_images(text, images)
        text = with_videos(text, videos)
    if replies:
        prefix = []
        for mid in replies[:2]:
            who, body, from_self, qimgs, qvids = quote_info(mid)
            if from_self:
                at_me = True
                core.log("引用的是 bot 的消息，按 @ 处理")
            descs = []
            if mtype == "private" or at_me:
                for url in qimgs:
                    desc = core.describe_image(url)
                    if desc:
                        descs.append(" ".join(desc.split()))
                for url in qvids:
                    desc = core.describe_video(url)
                    if desc:
                        descs.append(" ".join(desc.split()))
            full = " ".join([body] + ["[媒体：%s]" % d for d in descs]).strip()
            if full or who:
                prefix.append("（引用 %s：%s）" % (who or "某人", full or "（空）"))
        if prefix:
            text = " ".join(prefix) + " " + text
    text = (text or "").strip()
    if len(text) > 12000:
        text = text[:12000] + "…（太长截断）"
    sender = data.get("sender") or {}
    if mtype == "group":
        return {
            "kind": "group",
            "chat_id": data.get("group_id"),
            "sender_id": data.get("user_id"),
            "sender_name": sender.get("card") or sender.get("nickname") or str(data.get("user_id")),
            "text": text,
            "at_me": at_me,
            "images": images,
            "videos": videos,
            "forward": bool(forwards),
            "msg_id": data.get("message_id"),
        }
    if mtype == "private":
        return {
            "kind": "private",
            "chat_id": data.get("user_id"),
            "sender_id": data.get("user_id"),
            "sender_name": sender.get("nickname") or str(data.get("user_id")),
            "text": text,
            "at_me": True,
            "images": images,
            "videos": videos,
            "forward": bool(forwards),
            "msg_id": data.get("message_id"),
        }
    return None


async def handler(ws):
    peer = getattr(ws, "remote_address", None)
    core.log("NapCat 已连接: %s" % (peer,))
    try:
        async for raw in ws:
            try:
                data = json.loads(raw)
            except Exception:
                continue
            if data.get("post_type") != "message":
                continue
            try:
                ev = await asyncio.to_thread(build_event, data)
                if not ev:
                    continue
                await asyncio.to_thread(core.handle_event, ev)
            except Exception as e:
                core.log("事件处理失败: %s" % e)
    except Exception as e:
        core.log("WS 异常: %s" % e)
    finally:
        core.log("NapCat 断开")


async def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    core.set_sender(send_onebot)
    core.load_sessions()
    if core.CFG.get("reset_on_start"):
        core.clear_all_sessions()
    import threading
    if core.CFG.get("group_chime"):
        threading.Thread(target=core.chime_loop, daemon=True).start()
    if core.CFG.get("video"):
        threading.Thread(target=core.video_cleanup_loop, daemon=True).start()
    core.log("桥接启动：WS %s:%d，API %s" % (WS_HOST, WS_PORT, API))
    async with websockets.serve(handler, WS_HOST, WS_PORT, max_size=None):
        await asyncio.Future()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
