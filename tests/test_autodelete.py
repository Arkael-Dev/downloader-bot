"""Harness fokus: hapus otomatis pesan bot + pengecualian pembayaran (downloader-bot)."""
import asyncio
import json
import sys
import tempfile
import types
from pathlib import Path

TMP = Path(tempfile.mkdtemp(prefix="test_dl_ad_"))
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


class FakePhoto:
    def __init__(self, file_id="photo1"):
        self.file_id = file_id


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

    async def answer(self, text=None, **k):
        self.answered = text

    async def edit_message_text(self, text, **k):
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

# file QRIS palsu untuk tes qris_callback
qris_file = TMP / "qris-gopay.jpg"
qris_file.write_bytes(b"fake-qr")
bot.QRIS_IMAGES = {"gopay": qris_file, "shopeepay": qris_file}


async def run_tests():
    dev = FakeUser(8575335581, "Dev")
    user = FakeUser(444, "Pembeli", username="pembeli", first_name="Pembeli")

    # --- mesin hapus otomatis (salinan downloader) ---
    check("auto-delete default 5 menit", bot.AUTO_DELETE_SECONDS == 300)
    fb = _RichFakeBot()
    bot._install_autodelete(types.SimpleNamespace(bot=fb))
    recorded = []
    orig_schedule = bot._schedule_delete

    def _rec(b, c, m, delay=bot.AUTO_DELETE_SECONDS):
        recorded.append((c, m, delay))

    bot._schedule_delete = _rec
    await fb.send_message(1, "halo")
    check("wrap send jadwalkan hapus 300s", recorded == [(1, 201, 300)])
    recorded.clear()
    with bot._keep_message():
        await fb.send_message(1, "penting")
    check("keep_message lewati jadwal", recorded == [])
    bot._schedule_delete = orig_schedule

    fb2 = _RichFakeBot()
    bot._schedule_delete(fb2, 7, 55, delay=0.01)
    await asyncio.sleep(0.05)
    check("delete_message dipanggil setelah delay", (7, 55) in fb2.deleted)

    # --- pengecualian pembayaran ---
    fb3 = _RichFakeBot()
    bot._install_autodelete(types.SimpleNamespace(bot=fb3))
    bot._DATA = bot._fresh_data()

    # 1. foto QRIS tidak ikut hapus, tapi edit menu tetap ikut hapus
    q_msg = FakeMsg(user, fb3)
    q = FakeQuery("qris:gopay:7", user, q_msg, fb3)
    await bot.qris_callback(FakeUpdate(callback_query=q), FakeCtx(bot=fb3))
    qris_ids = [mid for kind, _, mid, _ in fb3.sent if kind == "photo"]
    check("foto QRIS terkirim", len(qris_ids) == 1)
    check("foto QRIS tidak dijadwalkan hapus",
          all((1, mid) not in bot._DELETE_TASKS for mid in qris_ids))
    check("edit menu QRIS tetap dijadwalkan hapus", (1, 1) in bot._DELETE_TASKS)

    # 2. bukti bayar ke Dev tidak ikut hapus, balasan ke pembeli ikut hapus
    bot._DATA = bot._fresh_data()
    bot._DATA["picks"]["444"] = {"days": 7, "amount": 35000}
    bot._save_data()
    m_p = FakeMsg(user, fb3, photo=[FakePhoto("p1")])
    await bot.handle_photo(FakeUpdate(message=m_p), FakeCtx(bot=fb3))
    admin_photos = [mid for kind, cid, mid, _ in fb3.sent
                    if kind == "photo" and cid == 8575335581]
    check("bukti diteruskan ke Dev", len(admin_photos) == 1)
    check("bukti ke Dev tidak dijadwalkan hapus",
          all((8575335581, mid) not in bot._DELETE_TASKS for mid in admin_photos))

    # 3. persetujuan bayar: DM ke pembeli + edit caption tidak ikut hapus
    pay_id = "abcd1234"
    bot._DATA["payments"][pay_id] = {"buyer": 444, "days": 7, "amount": 35000}
    bot._save_data()
    before = set(bot._DELETE_TASKS)
    q_pay = FakeQuery(f"pay:ok:{pay_id}", dev, FakeMsg(dev, fb3), fb3)
    q_pay.message.caption = "Bukti bayar dari Pembeli"
    await bot.pay_callback(FakeUpdate(callback_query=q_pay), FakeCtx(bot=fb3))
    check("DM setuju terkirim ke pembeli",
          any(kind == "message" and cid == 444 for kind, cid, _, _ in fb3.sent))
    check("pay_callback tidak jadwalkan hapus baru",
          set(bot._DELETE_TASKS) == before)

    # 4. notifikasi /give tidak ikut hapus, balasan ke Dev ikut hapus
    sent_before = len(fb3.sent)
    m_g = FakeMsg(dev, fb3, text="/give 444 30")
    await bot.cmd_give(FakeUpdate(message=m_g), FakeCtx(bot=fb3, args=["444", "30"]))
    give_dms = [mid for kind, cid, mid, _ in fb3.sent[sent_before:]
                if kind == "message" and cid == 444]
    check("DM /give terkirim", len(give_dms) == 1)
    check("DM /give tidak dijadwalkan hapus",
          all((444, mid) not in bot._DELETE_TASKS for mid in give_dms))

    for _, (_, task) in list(bot._DELETE_TASKS.items()):
        task.cancel()


asyncio.run(run_tests())
print(f"\n{passed}/{passed + failed} lolos")
