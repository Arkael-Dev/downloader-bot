"""Tes resolve link Facebook share/r dan fb.watch (mock redirect, tanpa jaringan)."""
import sys
import types
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# stub telegram & yt_dlp bila tidak terpasang di sandbox
for name in ("telegram", "telegram.constants", "telegram.error", "telegram.ext"):
    sys.modules.setdefault(name, types.ModuleType(name))
tg = sys.modules["telegram"]
for attr in ("Bot", "InlineKeyboardButton", "InlineKeyboardMarkup", "Update"):
    setattr(tg, attr, getattr(tg, attr, object))
sys.modules["telegram.constants"].ChatAction = types.SimpleNamespace(
    UPLOAD_VIDEO="uv", UPLOAD_DOCUMENT="ud")
sys.modules["telegram.error"].BadRequest = type("BadRequest", (Exception,), {})
ext = sys.modules["telegram.ext"]
for attr in ("Application", "CallbackQueryHandler", "CommandHandler",
             "MessageHandler"):
    setattr(ext, attr, getattr(ext, attr, object))
ext.ContextTypes = types.SimpleNamespace(DEFAULT_TYPE=object)
ext.filters = types.SimpleNamespace()
sys.modules.setdefault("yt_dlp", types.ModuleType("yt_dlp"))

import bot  # noqa: E402

passed = failed = 0


def check(name, ok):
    global passed, failed
    if ok:
        passed += 1
        print("PASS", name)
    else:
        failed += 1
        print("FAIL", name)


class FakeResp:
    def __init__(self, final):
        self._final = final

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def geturl(self):
        return self._final


def mock_redirect(final):
    bot.urllib.request.urlopen = lambda req, timeout=0: FakeResp(final)


# share/r -> reel kanonis, tracking dibuang
mock_redirect("https://www.facebook.com/reel/1234567890?mibextid=abc&s=share")
check("share/r jadi reel",
      bot._resolve_facebook_url("https://www.facebook.com/share/r/1A53vGwQgG/")
      == "https://www.facebook.com/reel/1234567890")

# fb.watch -> watch/?v=
mock_redirect("https://www.facebook.com/somepage/videos/987654321/?ref=share")
check("fb.watch jadi watch",
      bot._resolve_facebook_url("https://fb.watch/abcXYZ/")
      == "https://www.facebook.com/watch/?v=987654321")

# share/v -> watch
mock_redirect("https://www.facebook.com/watch/?v=555&rdid=xyz")
check("share/v jadi watch",
      bot._resolve_facebook_url("https://www.facebook.com/share/v/xyz/")
      == "https://www.facebook.com/watch/?v=555")

# URL reel langsung tidak perlu resolve jaringan
def boom(req, timeout=0):
    raise AssertionError("tidak boleh jaringan")
bot.urllib.request.urlopen = boom
check("reel langsung kanonis tanpa jaringan",
      bot._resolve_facebook_url("https://www.facebook.com/reel/42?x=1")
      == "https://www.facebook.com/reel/42")

# non-Facebook tidak disentuh
check("youtube tidak disentuh",
      bot._resolve_facebook_url("https://youtu.be/abc")
      == "https://youtu.be/abc")

# gagal resolve -> URL asal
def fail(req, timeout=0):
    raise OSError("network")
bot.urllib.request.urlopen = fail
check("gagal resolve kembalikan asal",
      bot._resolve_facebook_url("https://www.facebook.com/share/r/xyz/")
      == "https://www.facebook.com/share/r/xyz/")

# opts Facebook ada UA browser, non-FB tidak
import tempfile
opts = bot._ydl_opts(Path(tempfile.mkdtemp()), "auto",
                     "https://www.facebook.com/reel/42")
check("opts FB ada UA", "Mozilla" in opts.get("http_headers", {}).get("User-Agent", ""))
opts2 = bot._ydl_opts(Path(tempfile.mkdtemp()), "auto", "https://youtu.be/abc")
check("opts non-FB tanpa header FB", "http_headers" not in opts2)

print(f"\n{passed}/{passed + failed} lolos")
sys.exit(1 if failed else 0)
