# -*- coding: utf-8 -*-
"""QQ 机器人核心：配置、DSH 调用、会话、管理员指令、群聊活跃度插话。

传输层由 bridge.py 提供（OneBot 11），本模块只依赖一个 send(chat_id, text, is_group)。
"""

import base64
import hashlib
import json
import os
import queue
import random
import re
import shutil
import sqlite3
import subprocess
import threading
import time
import urllib.error
import urllib.request
from collections import deque
from concurrent.futures import ThreadPoolExecutor

BASE = os.path.dirname(os.path.abspath(__file__))

DEFAULTS = {
    "self_id": 0,
    "admins": [],
    "allowed_private": [],
    "groups": [],
    "group_deny": [],
    "at_names": ["山田凉"],
    "group_require_at": True,
    "prefix": "",
    "max_concurrent": 1,
    "timeout": 300,
    "reset_on_start": False,
    "reset_daily": False,
    "session_idle_minutes": 0,
    "group_chime": True,
    "group_chime_tick_seconds": 30,
    "group_chime_half_life_minutes": 6,
    "group_chime_p_min": 0.0,
    "group_chime_p_max": 0.15,
    "group_chime_k": 8,
    "group_chime_active_minutes": 3,
    "group_chime_cooldown_minutes": 8,
    "group_chime_max_per_hour": 2,
    "group_chime_interval_hours": 0.0,
    "group_chime_decay_after": 0.7,
    "group_buf_keep_hours": 3,
    "dsh_exe": r"C:\Users\Administrator\AppData\Local\Programs\DeepSeek Harness\DeepSeek Harness.exe",
    "dsh_bin": r"C:\Users\Administrator\AppData\Local\Programs\DeepSeek Harness\resources\app.asar\dsh\node_modules\@deepseek-ai\dsh\lib\bin.js",
    "workdir": "workspace",
    "env_file": ".env",
    "vision": True,
    "vision_model": "gpt-6.3-astra",
    "vision_max": 3,
    "vision_max_tokens": 600,
    "vision_recent_minutes": 10,
    "vision_recent_max": 3,
    "vision_base": "https://api.openai.com/v1",
    "vision_key_env": "OPENAI_API_KEY",
    "vision_fallback_key_env": "",
    "video": True,
    "video_model": "",
    "video_max_frames": 4,
    "video_max_tokens": 700,
    "video_max": 3,
    "video_recent_minutes": 10,
    "video_recent_max": 3,
    "video_max_mb": 60,
    "video_cache_dir": "video_cache",
}


def _load_config():
    cfg = dict(DEFAULTS)
    path = os.path.join(BASE, "bot.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                cfg.update(json.load(f))
        except Exception as e:
            print("bot.json 读取失败: %s" % e)
    if not os.path.isabs(cfg.get("workdir") or ""):
        cfg["workdir"] = os.path.join(BASE, cfg["workdir"])
    return cfg


CFG = _load_config()
SELF_ID = int(CFG.get("self_id") or 0)


def save_config_keys(*keys):
    """把运行时改过的配置写回 bot.json，重启后还在。"""
    path = os.path.join(BASE, "bot.json")
    try:
        data = {}
        if os.path.exists(path):
            with open(path, encoding="utf-8-sig") as f:
                data = json.load(f)
        for k in keys:
            data[k] = CFG.get(k)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
        return True
    except Exception as e:
        log("保存配置失败: %s" % e)
        return False

SEM = threading.Semaphore(max(1, int(CFG.get("max_concurrent") or 1)))
BUF_LOCK = threading.RLock()

group_buf = {}
group_activity = {}
group_last_reply = {}
at_times = {}
at_last_nag = {}
recent_bot = {}

sessions = {}
LOCKS = {}
SESS_LOCK = threading.Lock()

SEND = None
LOG_LOCK = threading.Lock()


def set_sender(fn):
    global SEND
    SEND = fn


def send(chat_id, text, is_group):
    if SEND is None:
        log("SEND 未绑定，丢弃消息: %s" % text[:40])
        return
    if is_group and text and not (text or "").startswith("（"):
        with BUF_LOCK:
            recent_bot.setdefault(chat_id, deque(maxlen=8)).append(text[:120])
    log("发出 [%s] %s: %s" % ("群" if is_group else "私聊", chat_id,
                             text[:120].replace("\n", " ")))
    for i in range(0, len(text), 1500):
        chunk = text[i:i + 1500]
        for attempt in range(2):
            try:
                SEND(chat_id, chunk, is_group)
                break
            except Exception as e:
                if attempt == 0:
                    time.sleep(1.0)
                else:
                    log("发送失败: %s" % e)


def log(msg):
    line = "[%s] %s" % (time.strftime("%Y-%m-%d %H:%M:%S"), msg)
    with LOG_LOCK:
        try:
            print(line, flush=True)
            path = os.path.join(BASE, "bot.log")
            if os.path.exists(path) and os.path.getsize(path) > 5 * 1024 * 1024:
                os.replace(path, path + ".1")
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
        except Exception:
            pass


# ---------------- 消息记录 ----------------
DB_PATH = os.path.join(BASE, "messages.db")
DB_LOCK = threading.Lock()
_DB = None
_INSERTS = 0


def db():
    global _DB
    with DB_LOCK:
        if _DB is None:
            _DB = sqlite3.connect(DB_PATH, check_same_thread=False, timeout=10)
            _DB.execute("PRAGMA journal_mode=WAL")
            _DB.execute(
                "CREATE TABLE IF NOT EXISTS msgs("
                "id INTEGER PRIMARY KEY AUTOINCREMENT,"
                "ts REAL NOT NULL, chat_id TEXT NOT NULL, kind TEXT NOT NULL,"
                "sender_id TEXT, sender_name TEXT, text TEXT, msg_id TEXT,"
                "quote TEXT, forward INTEGER DEFAULT 0)"
            )
            _DB.execute("CREATE INDEX IF NOT EXISTS idx_chat_ts ON msgs(chat_id, ts)")
            _DB.execute("CREATE INDEX IF NOT EXISTS idx_sender ON msgs(sender_id, ts)")
            _DB.commit()
        return _DB


def record(ev):
    global _INSERTS
    if not CFG.get("record", True):
        return
    if ev.get("kind") not in ("group", "private"):
        return
    text = (ev.get("text") or "").strip()
    if not text:
        return
    try:
        d = db()
        with DB_LOCK:
            d.execute(
                "INSERT INTO msgs(ts,chat_id,kind,sender_id,sender_name,text,msg_id,quote,forward)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (time.time(), str(ev.get("chat_id")), ev.get("kind"),
                 str(ev.get("sender_id") or ""), ev.get("sender_name") or "",
                 text[:4000], str(ev.get("msg_id") or ""),
                 (ev.get("quote") or "")[:500], 1 if ev.get("forward") else 0),
            )
            d.commit()
            _INSERTS += 1
            if _INSERTS % 200 == 0:
                d.execute("PRAGMA wal_checkpoint(PASSIVE)")
    except Exception as e:
        log("记录失败: %s" % e)


# ---------------- 会话 ----------------
def get_session(key):
    with SESS_LOCK:
        ent = sessions.get(key)
        if isinstance(ent, dict):
            return ent.get("sid")
        return None


def set_session(key, sid):
    with SESS_LOCK:
        sessions[key] = {"sid": sid, "ts": time.time()}
    save_sessions()


def clear_session(key):
    with SESS_LOCK:
        sessions.pop(key, None)
        LOCKS.pop(key, None)
    save_sessions()


def clear_all_sessions():
    with SESS_LOCK:
        sessions.clear()
        LOCKS.clear()
    save_sessions()


def save_sessions():
    path = os.path.join(BASE, "sessions.json")
    try:
        with SESS_LOCK:
            data = dict(sessions)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=1)
        os.replace(tmp, path)
    except Exception as e:
        log("sessions 保存失败: %s" % e)


def load_sessions():
    path = os.path.join(BASE, "sessions.json")
    if os.path.exists(path):
        try:
            with open(path, encoding="utf-8-sig") as f:
                sessions.update(json.load(f))
        except Exception:
            pass


def purge_sessions():
    idle = float(CFG.get("session_idle_minutes") or 0) * 60
    if not idle:
        return
    now = time.time()
    dead = []
    with SESS_LOCK:
        for key, ent in list(sessions.items()):
            if isinstance(ent, dict) and now - float(ent.get("ts") or 0) > idle:
                dead.append(key)
        for key in dead:
            sessions.pop(key, None)
    if dead:
        save_sessions()
        log("清理了 %d 个过期会话" % len(dead))


def get_lock(key):
    with SESS_LOCK:
        lk = LOCKS.get(key)
        if lk is None:
            lk = threading.Lock()
            LOCKS[key] = lk
        return lk


# ---------------- DSH ----------------
def load_env():
    env = {}
    path = CFG.get("env_file") or ".env"
    if not os.path.isabs(path):
        path = os.path.join(BASE, path)
    if not os.path.exists(path):
        return env
    try:
        for line in open(path, encoding="utf-8-sig"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    except Exception:
        pass
    return env


def con(line):
    """控制台窗口里的过程输出（同时进 bot.log）。"""
    log(line)


def _brief(value, limit=160):
    if isinstance(value, str):
        s = value
    else:
        try:
            s = json.dumps(value, ensure_ascii=False)
        except Exception:
            s = str(value)
    s = s.replace("\n", " ")
    return s if len(s) <= limit else s[:limit] + "…"


# ---------------- 看图 ----------------
VISION_CACHE = {}
VISION_LOCK = threading.Lock()
VISION_PROMPT = ("用中文客观描述这张图片：先逐字抄出图中所有可见文字，再说明画面内容。"
                 "不要寒暄，不要猜测用途，直接给结果。")

def _post_json(url, payload, headers, timeout=90):
    req = urllib.request.Request(url, data=json.dumps(payload).encode("utf-8"),
                                 headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def _env_value(name):
    if not name:
        return ""
    return (os.environ.get(name) or load_env().get(name) or "").strip()


VISION_ACTIVE_KEY = ""
_VISION_FAIL_LOGGED = set()


def _vision_key_names():
    names = []
    for key in (CFG.get("vision_key_env"), CFG.get("vision_fallback_key_env")):
        if key and key not in names:
            names.append(key)
    if VISION_ACTIVE_KEY in names:
        names.remove(VISION_ACTIVE_KEY)
        names.insert(0, VISION_ACTIVE_KEY)
    return names


def _message_text(msg):
    content = msg.get("content") if isinstance(msg, dict) else msg
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict):
                out.append(str(part.get("text") or part.get("content") or ""))
            elif isinstance(part, str):
                out.append(part)
        return "".join(out)
    return str(content or "")


def chat_completion(model, content, max_tokens=600):
    """OpenAI 兼容多模态请求；先试 vision_key_env，失败再试 fallback key。"""
    global VISION_ACTIVE_KEY
    names = _vision_key_names()
    keys = [(n, _env_value(n)) for n in names]
    keys = [(n, k) for n, k in keys if k]
    if not keys:
        raise RuntimeError("没有可用的识图 key（%s / %s）" % tuple(names[:2]))
    base = (CFG.get("vision_base") or "https://api.openai.com/v1").rstrip("/")
    last = None
    for name, key in keys:
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": content}],
            "max_completion_tokens": int(max_tokens or 600),
        }
        try:
            data = _post_json(base + "/chat/completions", payload,
                              {"Authorization": "Bearer " + key,
                               "Content-Type": "application/json"}, timeout=120)
            msg = ((data.get("choices") or [{}])[0] or {}).get("message") or {}
            text = (msg.get("content") or "").strip() if isinstance(msg.get("content"), str) else _message_text(msg).strip()
            VISION_ACTIVE_KEY = name
            return text
        except Exception as e:
            last = e
            tag = (name, str(e)[:60])
            if tag not in _VISION_FAIL_LOGGED:
                _VISION_FAIL_LOGGED.add(tag)
                con("  ├ 识图 key %s 失败：%s" % (name, _brief(str(e), 100)))
            continue
    raise last or RuntimeError("识图请求失败")

def describe_image(src):
    """src: 图片 URL 或本地路径。返回中文描述，失败返回空串。"""
    if not CFG.get("vision") or not src:
        return ""
    with VISION_LOCK:
        hit = VISION_CACHE.get(src)
    if hit:
        return hit
    if src.startswith("http"):
        image_url = src
    else:
        try:
            with open(src, "rb") as f:
                raw = f.read()
        except Exception as e:
            con("  ├ 看图失败：读不到文件 %s" % e)
            return ""
        ext = os.path.splitext(src)[1].lower().lstrip(".") or "png"
        if ext == "jpg":
            ext = "jpeg"
        image_url = "data:image/%s;base64,%s" % (ext, base64.b64encode(raw).decode())
    content = [
        {"type": "image_url", "image_url": {"url": image_url}},
        {"type": "text", "text": VISION_PROMPT},
    ]
    try:
        text = chat_completion(CFG.get("vision_model") or "gpt-6.3-astra",
                               content, CFG.get("vision_max_tokens") or 600)
    except Exception as e:
        con("  ├ 看图失败：%s" % e)
        return ""
    if len(text) > 1500:
        text = text[:1500] + "…"
    with VISION_LOCK:
        if len(VISION_CACHE) > 200:
            VISION_CACHE.clear()
        VISION_CACHE[src] = text
    con("  ├ 看图：%s" % _brief(text, 80))
    return text


# ---------------- 看视频 ----------------
VIDEO_CACHE = {}
VIDEO_LOCK = threading.Lock()
VIDEO_PROMPT = ("这是从一段视频里等间隔抽出的关键帧。用中文客观描述视频内容："
                "有哪些人/物、发生了什么动作、画面上的字幕或文字逐字抄出。"
                "不要寒暄，不要猜看不到的内容，150 字以内。")


def video_cache_dir():
    path = CFG.get("video_cache_dir") or "video_cache"
    if not os.path.isabs(path):
        path = os.path.join(BASE, path)
    os.makedirs(path, exist_ok=True)
    return path


def _ffmpeg_exe():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"


def _download_video(src):
    """把视频源落到 video_cache，返回本地路径；失败返回空串。"""
    if not src:
        return ""
    if os.path.isfile(src):
        return src
    if src.startswith("file://"):
        p = src[7:]
        return p if os.path.isfile(p) else ""
    if not src.startswith("http"):
        return ""
    name = "v_" + hashlib.sha1(src.encode("utf-8", "replace")).hexdigest()[:16] + ".mp4"
    path = os.path.join(video_cache_dir(), name)
    if os.path.isfile(path) and os.path.getsize(path) > 0:
        return path
    limit = int(float(CFG.get("video_max_mb") or 60) * 1024 * 1024)
    req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0",
                                              "Referer": "https://qzone.qq.com/"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r, open(path + ".part", "wb") as f:
            got = 0
            while True:
                chunk = r.read(1024 * 256)
                if not chunk:
                    break
                got += len(chunk)
                if got > limit:
                    raise RuntimeError("视频超过 %s MB" % CFG.get("video_max_mb"))
                f.write(chunk)
        os.replace(path + ".part", path)
        return path
    except Exception as e:
        try:
            os.remove(path + ".part")
        except Exception:
            pass
        con("  ├ 看视频失败：下载 %s" % _brief(str(e), 100))
        return ""


def _extract_frames(path, count):
    """用 ffmpeg 等间隔抽帧，返回 jpeg 文件路径列表。"""
    exe = _ffmpeg_exe()
    probe = subprocess.run([exe, "-hide_banner", "-i", path],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           timeout=60)
    err = probe.stderr.decode("utf-8", "replace")
    m = re.search(r"Duration: (\d+):(\d+):(\d+\.?\d*)", err)
    dur = (int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))) if m else 10.0
    if dur <= 0.2:
        dur = 1.0
    outdir = os.path.join(video_cache_dir(), "frames_" + str(int(time.time() * 1000)))
    os.makedirs(outdir, exist_ok=True)
    paths = []
    for i in range(max(1, int(count or 4))):
        t = dur * (i + 0.5) / max(1, int(count or 4))
        fp = os.path.join(outdir, "f%d.jpg" % i)
        r = subprocess.run([exe, "-y", "-loglevel", "error", "-ss", "%.2f" % t,
                            "-i", path, "-frames:v", "1", "-vf", "scale='min(720,iw)':-2",
                            "-q:v", "4", fp],
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        if os.path.isfile(fp) and os.path.getsize(fp) > 0:
            paths.append(fp)
    return paths, outdir


def describe_video(src):
    """src: 视频 URL 或本地路径。返回中文描述，失败返回空串。"""
    if not CFG.get("video") or not src:
        return ""
    with VIDEO_LOCK:
        hit = VIDEO_CACHE.get(src)
    if hit:
        return hit
    path = _download_video(src)
    if not path:
        return ""
    outdir = ""
    try:
        frames, outdir = _extract_frames(path, int(CFG.get("video_max_frames") or 4))
        if not frames:
            con("  ├ 看视频失败：抽不出帧")
            return ""
        content = [{"type": "text", "text": VIDEO_PROMPT}]
        for fp in frames:
            with open(fp, "rb") as f:
                b64 = base64.b64encode(f.read()).decode()
            content.append({"type": "image_url",
                            "image_url": {"url": "data:image/jpeg;base64," + b64}})
        model = CFG.get("video_model") or CFG.get("vision_model") or "gpt-6.3-astra"
        text = chat_completion(model, content, CFG.get("video_max_tokens") or 700)
        text = (text or "").strip()
        if not text:
            con("  ├ 看视频失败：空返回")
            return ""
        if len(text) > 1500:
            text = text[:1500] + "…"
        with VIDEO_LOCK:
            if len(VIDEO_CACHE) > 100:
                VIDEO_CACHE.clear()
            VIDEO_CACHE[src] = text
        con("  ├ 看视频：%s" % _brief(text, 80))
        return text
    except Exception as e:
        con("  ├ 看视频失败：%s" % e)
        return ""
    finally:
        if outdir:
            try:
                shutil.rmtree(outdir, ignore_errors=True)
            except Exception:
                pass


def purge_video_cache():
    """清空视频缓存目录（每天一次）。"""
    try:
        path = video_cache_dir()
        for name in os.listdir(path):
            full = os.path.join(path, name)
            try:
                if os.path.isdir(full):
                    shutil.rmtree(full, ignore_errors=True)
                else:
                    os.remove(full)
            except Exception:
                pass
        with VIDEO_LOCK:
            VIDEO_CACHE.clear()
        log("视频缓存已清空")
    except Exception as e:
        log("清视频缓存失败: %s" % e)


def video_cleanup_loop():
    purge_video_cache()
    day = time.strftime("%Y-%m-%d")
    while True:
        time.sleep(60)
        now_day = time.strftime("%Y-%m-%d")
        if now_day != day:
            day = now_day
            purge_video_cache()


# ---------------- 按需看图 ----------------
def recent_images(chat_id, minutes=10, limit=3):
    """从聊天缓冲里挑出最近的图，返回 [(ts, sender, src)]，新到旧去重。"""
    cutoff = time.time() - max(1.0, float(minutes)) * 60
    with BUF_LOCK:
        lines = list(group_buf.get(chat_id) or [])
    picked, seen = [], set()
    for ts, name, _content, imgs, _videos in reversed(lines):
        if ts < cutoff:
            break
        for src in imgs or []:
            if src and src not in seen:
                seen.add(src)
                picked.append((ts, name, src))
            if len(picked) >= limit:
                return picked
    return picked


def image_context(chat_id, minutes=10, limit=3):
    """把最近的图读成文字，给模型当参考。只在有人叫它、或决定插话时调。"""
    if not CFG.get("vision"):
        return ""
    picked = recent_images(chat_id, minutes, limit)
    if not picked:
        return ""
    rows = []
    for ts, name, src in picked:
        desc = " ".join((describe_image(src) or "").split())
        if desc:
            rows.append("- %s %s：%s" % (time.strftime("%H:%M", time.localtime(ts)), name, desc))
    if not rows:
        return ""
    return ("[群里最近的图，问到图就照这些内容回答]\n" + "\n".join(rows) + "\n\n")


def recent_videos(chat_id, minutes=10, limit=3):
    """从聊天缓冲里挑出最近的视频，返回 [(ts, sender, src)]，新到旧去重。"""
    cutoff = time.time() - max(1.0, float(minutes)) * 60
    with BUF_LOCK:
        lines = list(group_buf.get(chat_id) or [])
    picked, seen = [], set()
    for ts, name, _content, _imgs, videos in reversed(lines):
        if ts < cutoff:
            break
        for src in videos or []:
            if src and src not in seen:
                seen.add(src)
                picked.append((ts, name, src))
            if len(picked) >= limit:
                return picked
    return picked


def video_context(chat_id, minutes=10, limit=3):
    """把最近的视频读成文字，给模型当参考。触发条件和看图一样。"""
    if not CFG.get("video"):
        return ""
    picked = recent_videos(chat_id, minutes, limit)
    if not picked:
        return ""
    rows = []
    for ts, name, src in picked:
        desc = " ".join((describe_video(src) or "").split())
        if desc:
            rows.append("- %s %s：%s" % (time.strftime("%H:%M", time.localtime(ts)), name, desc))
    if not rows:
        return ""
    return ("[群里最近的视频，问到视频就照这些内容回答]\n" + "\n".join(rows) + "\n\n")


def _kill_tree(proc):
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                           timeout=3)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=2)
    except Exception:
        pass


def _pump_stdout(proc, q):
    try:
        for line in proc.stdout:
            q.put(line)
    except Exception:
        pass
    finally:
        q.put(None)


def ask_dsh(chat_key, prompt, blocking=True):
    if not SEM.acquire(blocking=blocking):
        log("DSH 正忙，本次跳过")
        return "", None
    try:
        return _ask_dsh_locked(chat_key, prompt)
    finally:
        SEM.release()


def _ask_dsh_locked(chat_key, prompt):
    child_env = dict(os.environ)
    child_env["ELECTRON_RUN_AS_NODE"] = "1"
    child_env.update(load_env())

    args = [CFG["dsh_exe"], CFG["dsh_bin"], "--profile", "headless", "--json",
            "--permission-mode", "workspace-write", "--approval-policy", "never"]
    sid = get_session(chat_key)
    if sid:
        args += ["--session-id", sid]
    args.append(prompt)

    log("DSH <- %s" % prompt[:60].replace("\n", " "))
    answer, new_sid, err = "", None, ""
    deadline = time.time() + float(CFG.get("timeout") or 300)
    timed_out = False
    proc = subprocess.Popen(args, cwd=CFG["workdir"], env=child_env,
                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            text=True, encoding="utf-8", errors="replace",
                            bufsize=1)
    q = queue.Queue()
    threading.Thread(target=_pump_stdout, args=(proc, q), daemon=True).start()
    try:
        while True:
            remain = deadline - time.time()
            if remain <= 0:
                timed_out = True
                _kill_tree(proc)
                break
            try:
                line = q.get(timeout=min(remain, 1.0))
            except queue.Empty:
                continue
            if line is None:
                break
            line = line.strip()
            if not line.startswith("{"):
                continue
            try:
                ev = json.loads(line)
            except Exception:
                continue
            t = ev.get("type")
            if t == "session":
                new_sid = ev.get("sessionId")
            elif t == "tool_call":
                con("  ├ 工具 %s  %s" % (ev.get("tool") or "?", _brief(ev.get("input"))))
            elif t == "tool_result":
                res = ev.get("result") or ""
                con("  ├ 结果 %s  %s  %d 字" % (ev.get("status") or "?",
                                            _brief(str(res), 80).rstrip("…"),
                                            len(str(res))))
            elif t == "text":
                txt = ev.get("text") or ""
                if txt:
                    answer = txt
                    con("  ├ 输出 %s" % _brief(txt, 200))
            elif t == "final":
                answer = ev.get("text") or answer
                reason = ev.get("reason") or {}
                if reason.get("kind") == "error":
                    err = (reason.get("error") or {}).get("message", "error")
        if not timed_out:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                timed_out = True
                _kill_tree(proc)
    finally:
        if proc.poll() is None:
            _kill_tree(proc)
    if timed_out:
        return "（处理超时，说短点）", new_sid or sid
    if new_sid:
        set_session(chat_key, new_sid)
    if err and not answer:
        log("DSH 报错: %s" % err)
        if any(k in err.lower() for k in ("credential", "api key", "auth")):
            return "（模型凭证没配好，检查 .env）", new_sid or sid
        return "（出错了：%s）" % err[:120], new_sid or sid
    return (answer or "（没有生成内容）"), new_sid or sid


# ---------------- @ 与刷屏 ----------------
AT_WINDOW = 60
AT_LIMIT = 3
AT_NAG_COOLDOWN = 120
IMPATIENT_LINES = ["别刷了", "烦不烦 一次说完", "催什么", "说一句就够", "急什么", "停 慢慢说"]


def at_flood(chat_id):
    now = time.time()
    with BUF_LOCK:
        dq = at_times.setdefault(chat_id, deque())
        while dq and now - dq[0] > AT_WINDOW:
            dq.popleft()
        dq.append(now)
        n = len(dq)
        if n <= AT_LIMIT:
            return n, False
        if now - at_last_nag.get(chat_id, 0) < AT_NAG_COOLDOWN:
            return n, False
        at_last_nag[chat_id] = now
        return n, True


DENIED_LOG_TS = {}


def _log_denied(chat_id):
    now = time.time()
    with BUF_LOCK:
        if now - DENIED_LOG_TS.get(chat_id, 0) < 600:
            return
        DENIED_LOG_TS[chat_id] = now
    log("群 %s 在禁言名单，忽略" % chat_id)


# ---------------- 活跃度插话 ----------------
def group_denied(chat_id):
    try:
        return int(chat_id) in [int(x) for x in (CFG.get("group_deny") or [])]
    except Exception:
        return False


def add_activity(chat_id, now):
    half = max(0.1, float(CFG.get("group_chime_half_life_minutes") or 6)) * 60
    act = activity_now(chat_id, now, half)
    group_activity[chat_id] = (act + 1.0, now)


def activity_now(chat_id, now, half):
    ent = group_activity.get(chat_id)
    if not ent:
        return 0.0
    act, ts = float(ent[0]), float(ent[1])
    if act <= 0:
        return 0.0
    return act * (0.5 ** (max(0.0, now - ts) / max(1.0, half)))


def buf_push(chat_id, sender_name, content, images=None, videos=None, count_activity=True):
    now = time.time()
    keep = float(CFG.get("group_buf_keep_hours") or 3) * 3600
    with BUF_LOCK:
        dq = group_buf.setdefault(chat_id, deque(maxlen=200))
        dq.append((now, sender_name, content, list(images or []), list(videos or [])))
        while dq and now - dq[0][0] > keep:
            dq.popleft()
        if count_activity:
            add_activity(chat_id, now)


def chime_params():
    return {
        "tick": max(5.0, float(CFG.get("group_chime_tick_seconds") or 30)),
        "half": max(0.1, float(CFG.get("group_chime_half_life_minutes") or 6)) * 60,
        "p_min": min(1.0, max(0.0, float(CFG.get("group_chime_p_min") or 0))),
        "p_max": min(1.0, max(0.0, float(CFG.get("group_chime_p_max") or 0.15))),
        "k": max(0.1, float(CFG.get("group_chime_k") or 8)),
        "active": max(1.0, float(CFG.get("group_chime_active_minutes") or 3)) * 60,
        "cooldown": max(0.0, float(CFG.get("group_chime_cooldown_minutes") or 8)) * 60,
        "max_hour": max(0, int(CFG.get("group_chime_max_per_hour") or 2)),
        "decay_after": min(1.0, max(0.0, float(CFG.get("group_chime_decay_after") or 0.7))),
        "interval": max(0.0, float(CFG.get("group_chime_interval_hours") or 0)) * 3600,
    }


def chime_p(act, p):
    if p["p_max"] <= p["p_min"]:
        return p["p_max"]
    return p["p_min"] + (p["p_max"] - p["p_min"]) * act / (act + p["k"])


def mark_replied(chat_id):
    with BUF_LOCK:
        group_last_reply[chat_id] = time.time()


def own_recent(chat_id, n=5):
    with BUF_LOCK:
        return list(recent_bot.get(chat_id) or [])[-n:]


def own_recent_hint(chat_id, n=5):
    rec = own_recent(chat_id, n)
    if not rec:
        return ""
    return ("[你最近在这个群说过的话，别重复这些开头、结尾和句式，"
            "尤其别再用「X 这 Y」的点评框]\n" + "\n".join("- " + r for r in rec) + "\n\n")


def own_repeat(chat_id, answer):
    """刚生成的答句是不是在和最近发过的重复。"""
    rec = own_recent(chat_id, 5)
    if not rec:
        return False
    strip = lambda s: re.sub(r"\s+|[，。？！,.?!、]", "", s or "")
    a = strip(answer)
    if not a:
        return True
    if any(strip(r) == a for r in rec):
        return True
    if "这" in a and sum(1 for r in rec[-4:] if "这" in r) >= 2:
        return True
    heads = [strip(r)[:2] for r in rec[-4:] if len(strip(r)) >= 2]
    if len(a) >= 2 and a[:2] in heads:
        return True
    return False


CHIME_HINTS = [
    "只回两到六个字，像顺口接的一声",
    "用一句短吐槽，句子里别出现「这」字",
    "直接接他们的话茬，不带主语不评价",
    "只丢一个网络反应词或者 6 / 行 / 是吧 这种",
    "阴阳一句，别超过十二个字",
    "说一句冷的自嘲或吐槽，别用「X 这 Y」的结构",
    "这次可以只回一个符号或者 SKIP",
]


def chime_prompt(lines):
    rows = []
    for ts, name, content, imgs, videos in lines[-20:]:
        tag = (" [图]" if imgs else "") + (" [视频]" if videos else "")
        rows.append("- %s %s：%s%s" % (time.strftime("%H:%M", time.localtime(ts)),
                                       name, content, tag))
    body = "\n".join(rows)
    return ("这是 QQ 群里的聊天记录，你也在群里，刚才没人叫你：\n" + body +
            "\n\n随口插一句，像群里普通人接话，不要像在写点评：\n"
             "- 不要复述上面任何一句话，不要总结，不要先描述再评价\n"
             "- 禁止用「X 这 Y」「这……挺……」「X 倒是……」「还算」「怕是」「多半」「未免」这类句式\n"
             "- 通常 2 到 25 字，最多两小句，句末不加句号，不列清单\n"
             "- 用群里的口语（我操 离谱 难绷 对味了 6 这种），短句之间用空格断，不用逗号堆\n"
             "- 可以直接接自己的话，也可以是「6」「行」「绝了」「？」这种极短反应\n"
             "- 这次换个句式：" + random.choice(CHIME_HINTS) + "\n"
             "- 实在没话可说就只回 SKIP")


def chime_loop():
    p = chime_params()
    if p["interval"]:
        log("群聊插话已开：每个群每隔 %.1f 小时插一次" % (p["interval"] / 3600.0))
    else:
        log("群聊插话已开：冷却 %d 分钟，每小时最多 %d 次" %
            (p["cooldown"] // 60, p["max_hour"]))
    tick = p["tick"]
    hour_stamp = int(time.time() // 3600)
    counter = {}
    purge_ticks = 0
    while True:
        time.sleep(max(5.0, tick))
        p = chime_params()
        tick = p["tick"]
        now = time.time()
        if int(now // 3600) != hour_stamp:
            hour_stamp = int(now // 3600)
            counter = {}
        purge_ticks += 1
        if purge_ticks % 20 == 0:
            keep = float(CFG.get("group_buf_keep_hours") or 3) * 3600
            with BUF_LOCK:
                for room in list(group_buf):
                    dq = group_buf[room]
                    while dq and now - dq[0][0] > keep:
                        dq.popleft()
                    if not dq:
                        group_buf.pop(room, None)
                for room in list(group_activity):
                    if activity_now(room, now, p["half"]) < 0.001:
                        group_activity.pop(room, None)
                for room in list(group_last_reply):
                    if now - group_last_reply[room] > 86400:
                        group_last_reply.pop(room, None)
                for room in list(at_times):
                    dq = at_times.get(room)
                    if room not in group_buf and (not dq or now - dq[-1] > 3600):
                        at_times.pop(room, None)
                for room in list(DENIED_LOG_TS):
                    if now - DENIED_LOG_TS[room] > 86400:
                        DENIED_LOG_TS.pop(room, None)
        if not CFG.get("group_chime"):
            continue
        with BUF_LOCK:
            rooms = list(group_buf.keys())
        for room in rooms:
            if group_denied(room):
                continue
            with BUF_LOCK:
                lines = list(group_buf.get(room) or [])
                act = activity_now(room, now, p["half"])
                last = group_last_reply.get(room, 0)
            if not lines or now - lines[-1][0] > p["active"]:
                continue
            if p["interval"]:
                if not last:
                    with BUF_LOCK:
                        group_last_reply[room] = now
                    continue
                if now - last < p["interval"]:
                    continue
                log("到点插话：%s（距上次 %.0f 分钟）" % (room, (now - last) / 60.0))
                with BUF_LOCK:
                    group_last_reply[room] = now
                threading.Thread(target=chime_once, args=(room, lines), daemon=True).start()
                continue
            if p["max_hour"] and counter.get(room, 0) >= p["max_hour"]:
                continue
            if p["cooldown"] and now - last < p["cooldown"]:
                continue
            prob = chime_p(act, p)
            p_tick = 1 - (1 - min(0.999, prob)) ** (tick / 60.0)
            if random.random() >= p_tick:
                continue
            log("插话掷中：%s act=%.1f p=%.3f" % (room, act, prob))
            counter[room] = counter.get(room, 0) + 1
            with BUF_LOCK:
                group_activity[room] = (act * p["decay_after"], now)
            threading.Thread(target=chime_once, args=(room, lines), daemon=True).start()


def chime_once(chat_id, lines):
    lock = get_lock(chat_id)
    if not lock.acquire(blocking=False):
        return
    try:
        prompt = (video_context(chat_id, minutes=5, limit=1)
                  + image_context(chat_id, minutes=5, limit=2)
                  + own_recent_hint(chat_id)
                  + chime_prompt(lines))
        answer, _ = ask_dsh(str(chat_id) + "|chime", prompt, blocking=False)
        answer = (answer or "").strip()
        if not answer or "SKIP" in answer.upper()[:12]:
            log("插话放弃（忙 / SKIP / 空）")
            return
        if own_repeat(chat_id, answer):
            log("插话句式和最近重复，重写一次")
            prompt2 = (prompt + "\n\n刚才写的那句跟最近说过的太像或者又用了重复句式，"
                       "换一种完全不同的说法和句式重写，别用「这」字点评，短一点。")
            answer2, _ = ask_dsh(str(chat_id) + "|chime", prompt2, blocking=False)
            answer2 = (answer2 or "").strip()
            if not answer2 or "SKIP" in answer2.upper()[:12]:
                log("重写也没写出新句子，放弃")
                return
            answer = answer2
        send(chat_id, answer, True)
        mark_replied(chat_id)
    except Exception as e:
        log("插话失败: %s" % e)
    finally:
        lock.release()


# ---------------- 管理员 ----------------
ADMIN_PREFIX = "/"


def admin_help():
    return ("指令：\n"
            "/status —— 运行状态\n"
            "/clear —— 清当前聊天记忆\n"
            "/clear all —— 清全部记忆\n"
            "/chime on|off —— 开关群插话\n"
            "/chime N —— 每 N 小时插一次话（0=关）\n"
            "/allow QQ号 —— 加私聊白名单\n"
            "/deny 群号 —— 该群不回复不说话（再发一次解除）\n"
            "/restart —— 重启桥接")


def run_admin(cmdline, sender_id):
    body = cmdline.strip()
    if body.startswith("/"):
        body = body.lstrip("/").strip()
    parts = body.split()
    if parts and parts[0].lower() == "admin":
        parts = parts[1:]
    sub = parts[0].lower() if parts else "help"
    if sub in ("help", "", "?"):
        return admin_help()
    if sub == "status":
        up = int(time.time() - START_TS)
        chime_txt = "关"
        if CFG.get("group_chime"):
            iv = float(CFG.get("group_chime_interval_hours") or 0)
            chime_txt = ("开，每 %.1f 小时一次" % iv) if iv else "开，按活跃度"
        return ("运行 %d 小时 %d 分\n群缓冲 %d 个\n私聊白名单 %s\n@名字 %s\n插话 %s"
                % (up // 3600, up % 3600 // 60, len(group_buf),
                   ",".join(str(x) for x in CFG.get("allowed_private") or []) or "无",
                   ",".join(CFG.get("at_names") or []),
                   chime_txt))
    if sub == "clear":
        if len(parts) > 1 and parts[1].lower() == "all":
            clear_all_sessions()
            return "已清空全部记忆"
        clear_session(str(sender_id))
        return "已清空当前记忆"
    if sub == "chime":
        if len(parts) < 2:
            return "用法：/chime on|off|N（N=小时，0=关）"
        val = parts[1].lower()
        if val in ("on", "off"):
            CFG["group_chime"] = (val == "on")
            save_config_keys("group_chime")
            return "插话已%s" % ("开" if CFG["group_chime"] else "关")
        try:
            n = float(val)
        except ValueError:
            return "数字不对"
        if n <= 0:
            CFG["group_chime"] = False
            CFG["group_chime_interval_hours"] = 0.0
            save_config_keys("group_chime", "group_chime_interval_hours")
            return "插话已关"
        CFG["group_chime"] = True
        CFG["group_chime_interval_hours"] = n
        save_config_keys("group_chime", "group_chime_interval_hours")
        return "每 %.1f 小时最多插一次" % n
    if sub == "allow":
        if len(parts) < 2:
            return "用法：/allow QQ号"
        lst = CFG.setdefault("allowed_private", [])
        qq = int(parts[1])
        if qq not in lst:
            lst.append(qq)
        save_config_keys("allowed_private")
        return "白名单：%s" % ",".join(str(x) for x in lst)
    if sub == "deny":
        if len(parts) < 2:
            return "用法：/deny 群号"
        lst = CFG.setdefault("group_deny", [])
        try:
            gid = int(parts[1])
        except ValueError:
            return "群号不对"
        if gid in [int(x) for x in lst]:
            lst = [x for x in lst if int(x) != gid]
            CFG["group_deny"] = lst
            save_config_keys("group_deny")
            return "已解除 %d，群里会正常回" % gid
        lst.append(gid)
        CFG["group_deny"] = lst
        save_config_keys("group_deny")
        return "已拉黑 %d，这个群不再说话" % gid
    if sub == "restart":
        log("管理员要求重启")
        os._exit(3)
    return "没这条指令\n" + admin_help()


def admin_worker(sender_id, cmdline):
    try:
        text, _ = run_admin(cmdline, sender_id), None
    except Exception as e:
        text = "执行出错：%s" % e
    send(sender_id, text, False)


# ---------------- 事件入口 ----------------
START_TS = time.time()


def handle_event(ev):
    """ev: kind=group|private, chat_id, sender_id, sender_name, text, at_me, msg_id"""
    kind = ev.get("kind")
    chat_id = ev.get("chat_id")
    sender_id = ev.get("sender_id")
    text = (ev.get("text") or "").strip()
    if not text or chat_id is None or sender_id is None:
        return
    if SELF_ID and int(sender_id) == SELF_ID:
        return

    if kind == "private" and text.startswith("/"):
        if int(sender_id) in [int(x) for x in (CFG.get("admins") or [])]:
            threading.Thread(target=admin_worker, args=(sender_id, text), daemon=True).start()
        else:
            log("非管理员发来 / 指令: %s" % sender_id)
        return

    if kind == "group" and group_denied(chat_id):
        _log_denied(chat_id)
        return

    if kind == "private":
        allowed = CFG.get("allowed_private") or []
        if allowed and int(sender_id) not in [int(x) for x in allowed]:
            log("非白名单私聊，不回: %s" % sender_id)
            return

    record(ev)

    if kind == "group":
        imgs = [s for s in (ev.get("images") or []) if s]
        vids = [s for s in (ev.get("videos") or []) if s]
        buf_push(chat_id, ev.get("sender_name") or str(sender_id), text[:200], imgs, vids,
                 count_activity=not ev.get("forward"))
        if CFG.get("group_require_at") and not ev.get("at_me"):
            return
        if ev.get("at_me"):
            names = [n for n in (CFG.get("at_names") or []) if n]
            for n in names:
                text = text.replace("@" + n, "")
            text = text.strip() or "（只是叫了你一声）"
        n, nag = at_flood(chat_id)
        if nag:
            line = random.choice(IMPATIENT_LINES)
            log("1 分钟内第 %d 次 @，回怼：%s" % (n, line))
            send(chat_id, line, True)
            return

    log("收到 [%s] %s: %s" % ("群" if kind == "group" else "私聊",
                             chat_id, text[:80].replace("\n", " ")))
    target = chat_id if kind == "group" else sender_id
    is_group = kind == "group"
    key = str(chat_id) if is_group else str(sender_id)

    def worker():
        lock = get_lock(key)
        if not lock.acquire(blocking=False):
            send(target, "（上一条还在处理）", is_group)
            return
        try:
            log("思考中…")
            if is_group:
                prompt = (video_context(chat_id, minutes=float(CFG.get("video_recent_minutes") or 10),
                                        limit=int(CFG.get("video_recent_max") or 3))
                          + image_context(chat_id, minutes=float(CFG.get("vision_recent_minutes") or 10),
                                          limit=int(CFG.get("vision_recent_max") or 3))
                          + own_recent_hint(chat_id) + text)
            else:
                prompt = text
            answer, _ = ask_dsh(key, prompt)
            answer = (CFG.get("prefix") + answer).strip()
            send(target, answer, is_group)
            if is_group:
                mark_replied(chat_id)
        except Exception as e:
            log("处理失败: %s" % e)
        finally:
            lock.release()

    threading.Thread(target=worker, daemon=True).start()
