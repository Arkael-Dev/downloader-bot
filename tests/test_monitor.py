"""Harness fokus: monitor VPS di dalam downloader-bot (Dev-only)."""
import asyncio
import sys
import tempfile
import types
import urllib.error
import urllib.request
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="test_dl_mon_"))
passed = 0
failed = 0


def check(name, ok):
    global passed, failed
    if ok:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name)


class FakeButton:
    def __init__(self, text, callback_data=None):
        self.text = text
        self.callback_data = callback_data


class FakeMarkup:
    def __init__(self, inline_keyboard):
        self.inline_keyboard = inline_keyboard


class ChatAction:
    UPLOAD_DOCUMENT = "upload_document"
    UPLOAD_VIDEO = "upload_video"
    UPLOAD_PHOTO = "upload_photo"
    TYPING = "typing"


class _SentMsg:
    def __init__(self, chat_id, message_id):
        self.chat_id = chat_id
        self.message_id = message_id


class _RichFakeBot:
    def __init__(self):
        self.deleted = []
        self.sent = []
        self._next = 200

    async def send_message(self, chat_id, text, **k):
        self._next += 1
        self.sent.append(("message", chat_id, self._next, text))
        return _SentMsg(chat_id, self._next)

    async def send_photo(self, chat_id, photo, **k):
        self._next += 1
        self.sent.append(("photo", chat_id, self._next, k.get("caption", "")))
        return _SentMsg(chat_id, self._next)

    async def send_document(self, chat_id, document, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def send_video(self, chat_id, video, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def send_audio(self, chat_id, audio, **k):
        self._next += 1
        return _SentMsg(chat_id, self._next)

    async def edit_message_text(self, text, chat_id=None, message_id=None, **k):
        return _SentMsg(chat_id, message_id)

    async def edit_message_caption(self, chat_id=None, message_id=None, **k):
        return True

    async def delete_message(self, chat_id, message_id):
        self.deleted.append((chat_id, message_id))


class FakeChat:
    def __init__(self, type="private", title=""):
        self.id = 1
        self.type = type
        self.title = title

    async def send_action(self, *a, **k):
        pass


class FakeUser:
    def __init__(self, uid, full_name="User", username=None, first_name=None):
        self.id = uid
        self.full_name = full_name
        self.first_name = first_name or full_name
        self.username = username


class FakeMsg:
    def __init__(self, user, bot, text=None, chat_type="private",
                 reply_to_message=None, photo=None, caption=""):
        self.from_user = user
        self.text = text
        self.photo = photo
        self.caption = caption
        self.reply_to_message = reply_to_message
        self.chat = FakeChat(chat_type)
        self.chat_id = 1
        self._bot = bot
        self.replies = []

    async def reply_text(self, text, **k):
        self.replies.append(text)
        return await self._bot.send_message(self.chat_id, text, **k)

    async def reply_photo(self, photo, caption=None, **k):
        return await self._bot.send_photo(self.chat_id, photo, caption=caption, **k)

    async def edit_text(self, text, **k):
        return await self._bot.edit_message_text(text, chat_id=self.chat_id,
                                                 message_id=1, **k)

    async def delete(self):
        pass


class FakeQuery:
    def __init__(self, data, user, message, bot):
        self.data = data
        self.from_user = user
        self.message = message
        self._bot = bot
        self.answered = None
        self.edits = []

    async def answer(self, text=None, **k):
        self.answered = text

    async def edit_message_text(self, text, **k):
        self.edits.append(text)
        return await self._bot.edit_message_text(
            text, chat_id=self.message.chat_id, message_id=1, **k)

    async def edit_message_caption(self, caption=None, **k):
        return await self._bot.edit_message_caption(
            chat_id=self.message.chat_id, message_id=1, caption=caption, **k)


class FakeCtx:
    def __init__(self, bot=None, args=None):
        self.bot = bot or _RichFakeBot()
        self.args = args or []


class FakeUpdate:
    def __init__(self, message=None, callback_query=None):
        self.message = message
        self.callback_query = callback_query


class FakeBadRequest(Exception):
    pass


# --- stub modul telegram + yt_dlp ---
telegram = types.ModuleType("telegram")
telegram.InlineKeyboardButton = FakeButton
telegram.InlineKeyboardMarkup = FakeMarkup
telegram.Update = FakeUpdate
telegram.Bot = _RichFakeBot
sys.modules["telegram"] = telegram

telegram_constants = types.ModuleType("telegram.constants")
telegram_constants.ChatAction = ChatAction
sys.modules["telegram.constants"] = telegram_constants

telegram_error = types.ModuleType("telegram.error")
telegram_error.BadRequest = FakeBadRequest
sys.modules["telegram.error"] = telegram_error


class _Filters:
    TEXT = "text"
    COMMAND = "command"
    PHOTO = "photo"

    class Document:
        ALL = "document"

    def __and__(self, other):
        return self

    def __invert__(self):
        return self


telegram_ext = types.ModuleType("telegram.ext")
telegram_ext.Application = object
telegram_ext.CallbackQueryHandler = object
telegram_ext.CommandHandler = object
telegram_ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)
telegram_ext.MessageHandler = object
telegram_ext.filters = _Filters()
sys.modules["telegram.ext"] = telegram_ext

yt_dlp = types.ModuleType("yt_dlp")
yt_dlp.YoutubeDL = object
yt_dlp.utils = types.SimpleNamespace(DownloadError=type("DownloadError", (Exception,), {}))
sys.modules["yt_dlp"] = yt_dlp

sys.path.insert(0, "/home/hatch/workspace/downloader-bot")
import os
os.environ["ADMIN_ID"] = "8575335581"
os.environ["TELEGRAM_BOT_TOKEN"] = "test-token"
import bot

bot.DATA_FILE = TMP / "usage.json"
bot._DATA = bot._fresh_data()
bot.ADMIN_ID = 8575335581

_SERVICE_FAKE = {"keyboxer": "active", "downloader": "active"}


class _FakeRun:
    def __init__(self, out):
        self.stdout = out
        self.returncode = 0 if out.strip() == "active" else 3


def _fake_run(cmd, capture_output=None, text=None, timeout=None):
    return _FakeRun(_SERVICE_FAKE.get(cmd[-1], "active"))


bot.subprocess.run = _fake_run


class _FakeResp:
    def __init__(self, status=200):
        self.status = status

    def read(self, n=-1):
        return b"x"

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


_URL_FAKE = {
    "https://arkaelcliper.us.ci/": 200,
    "https://arkaelai.us.ci/": 200,
}


def _fake_urlopen(req, timeout=None):
    url = req.full_url if hasattr(req, "full_url") else str(req)
    code = _URL_FAKE.get(url, 200)
    if code == "error":
        raise urllib.error.URLError("no route to host")
    if code != 200:
        raise urllib.error.HTTPError(url, code, "err", None, None)
    return _FakeResp(code)


bot.urllib.request.urlopen = _fake_urlopen


def _stats_low():
    return {
        "ram_total_kb": 4000000, "ram_used_kb": 100000, "ram_pct": 3,
        "load1": 0.1, "load5": 0.1, "load15": 0.1,
        "disk_total": 30 * 1024 ** 3, "disk_used": 2 * 1024 ** 3,
        "disk_free": 28 * 1024 ** 3, "disk_pct": 7,
        "uptime_days": 1, "uptime_hours": 2,
    }


async def run_tests():
    dev = FakeUser(8575335581, "Dev")
    user = FakeUser(444, "Pembeli", username="pembeli", first_name="Pembeli")
    fb = _RichFakeBot()

    # --- statistik VPS lokal ---
    s = bot._vps_stats()
    check("vps stats ram total > 0", s["ram_total_kb"] > 0)
    check("vps stats pct 0-100", 0 <= s["ram_pct"] <= 100 and 0 <= s["disk_pct"] <= 100)
    check("vps stats load angka", s["load1"] >= 0 and s["load5"] >= 0)
    t = bot._vps_text()
    check("vps text ada RAM/Disk/Uptime",
          "RAM:" in t and "Disk:" in t and "Uptime:" in t)
    check("fmt size GB", bot._fmt_size(2 * 1024 * 1024) == "2.0 GB")
    check("fmt size MB", bot._fmt_size(512 * 1024) == "512 MB")

    # --- status service ---
    states = bot._service_states()
    check("service states keyboxer+downloader",
          states.get("keyboxer") == "active" and states.get("downloader") == "active")
    st = bot._services_text(states)
    check("services text hijau aktif", "🟢 keyboxer: active" in st)
    _SERVICE_FAKE["keyboxer"] = "failed"
    st2 = bot._services_text()
    check("services text merah mati", "🔴 keyboxer: failed" in st2)
    _SERVICE_FAKE["keyboxer"] = "active"

    # --- alert hanya saat transisi ---
    bot._MONITOR_STATE = {"services": {}, "disk_alert": False, "ram_alert": False}
    orig_stats = bot._vps_stats
    bot._vps_stats = _stats_low
    check("cek pertama tanpa alert", bot._monitor_check() == [])
    _SERVICE_FAKE["downloader"] = "failed"
    alerts = bot._monitor_check()
    check("service mati alert sekali", len(alerts) == 1 and "downloader" in alerts[0]
          and "MATI" in alerts[0])
    check("service masih mati tanpa alert ulang", bot._monitor_check() == [])
    _SERVICE_FAKE["downloader"] = "active"
    alerts = bot._monitor_check()
    check("service pulih kabari", len(alerts) == 1 and "aktif lagi" in alerts[0])

    def _stats_disk_full():
        d = _stats_low()
        d["disk_pct"] = 95
        d["disk_free"] = 1 * 1024 ** 3
        return d

    bot._vps_stats = _stats_disk_full
    alerts = bot._monitor_check()
    check("disk penuh alert", len(alerts) == 1 and "Disk" in alerts[0])
    check("disk masih penuh tanpa alert ulang", bot._monitor_check() == [])
    bot._vps_stats = _stats_low
    alerts = bot._monitor_check()
    check("disk lega kabari", len(alerts) == 1 and "lega lagi" in alerts[0])

    def _stats_ram_full():
        d = _stats_low()
        d["ram_pct"] = 96
        return d

    bot._vps_stats = _stats_ram_full
    alerts = bot._monitor_check()
    check("ram penuh alert", len(alerts) == 1 and "RAM" in alerts[0])
    bot._vps_stats = orig_stats

    # --- pantau website ---
    bot._MONITOR_STATE = {"services": {}, "websites": {},
                          "disk_alert": False, "ram_alert": False}
    bot._vps_stats = _stats_low
    ws = bot._website_states()
    check("website states up",
          ws.get("https://arkaelcliper.us.ci/") == "up"
          and ws.get("https://arkaelai.us.ci/") == "up")
    wt = bot._websites_text(ws)
    check("websites text hijau",
          "🟢 Arkael Clipper: up" in wt and "🟢 Arkael AI: up" in wt)
    check("cek pertama website tanpa alert", bot._monitor_check() == [])
    _URL_FAKE["https://arkaelcliper.us.ci/"] = 530
    alerts = bot._monitor_check()
    check("website down alert sekali",
          len(alerts) == 1 and "Arkael Clipper" in alerts[0] and "DOWN" in alerts[0])
    check("website masih down tanpa alert ulang", bot._monitor_check() == [])
    wt2 = bot._websites_text()
    check("websites text merah down", "🔴 Arkael Clipper: down (530)" in wt2)
    _URL_FAKE["https://arkaelcliper.us.ci/"] = "error"
    bot._MONITOR_STATE["websites"]["https://arkaelcliper.us.ci/"] = "up"
    alerts = bot._monitor_check()
    check("website error jaringan alert",
          len(alerts) == 1 and "Arkael Clipper" in alerts[0])
    _URL_FAKE["https://arkaelcliper.us.ci/"] = 200
    alerts = bot._monitor_check()
    check("website pulih kabari",
          len(alerts) == 1 and "hidup lagi" in alerts[0])
    bot._vps_stats = orig_stats

    # --- /vps khusus Dev ---
    m_u = FakeMsg(user, fb, text="/vps")
    await bot.cmd_vps(FakeUpdate(message=m_u), FakeCtx(bot=fb))
    check("vps non-dev ditolak", any("khusus Dev" in r for r in m_u.replies))
    m_d = FakeMsg(dev, fb, text="/vps")
    await bot.cmd_vps(FakeUpdate(message=m_d), FakeCtx(bot=fb))
    check("vps Dev tampilkan status",
          any("Status VPS" in r and "Service di VPS" in r and "Website:" in r
              for r in m_d.replies))
    btns = [b.text for row in bot._menu_keyboard(8575335581).inline_keyboard for b in row]
    check("menu Dev ada Status VPS", "Status VPS" in btns)
    btns_u = [b.text for row in bot._menu_keyboard(444).inline_keyboard for b in row]
    check("menu user tanpa Status VPS", "Status VPS" not in btns_u)
    q = FakeQuery("menu:vps", dev, FakeMsg(dev, fb), fb)
    await bot.menu_callback(FakeUpdate(callback_query=q), FakeCtx(bot=fb))
    check("menu vps tampilkan status",
          any("Status VPS" in e and "Service di VPS" in e and "Website:" in e
              for e in q.edits))


asyncio.run(run_tests())
print(f"\n{passed}/{passed + failed} lolos")
