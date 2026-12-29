"""Test battery for the torrent monitor. Run with: python3 test_monitor.py

The monitor is the part of the bot nobody looks at: it runs in the background
and its only output is a message that arrives or does not. A bug there shows up
as silence, or as the same notification every 30 seconds, and both look like
"it works" until it is too late. One of them was already there and only came out
when the external add detection was tested: a torrent that dropped out of the
list for a poll was announced as completed again when it came back.

The bot is loaded against a fake torrent client whose torrents change between
polls (they progress, fail, vanish, get renamed...), so every case is a short
story told poll by poll. Unlike test_callbacks.py, this fake client is mutable
on purpose: what is under test here is how the bot reacts to change."""

import copy
import importlib.util
import itertools
import os
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)

os.environ.setdefault("TELEGRAM_TOKEN", "0:fake")
os.environ.setdefault("TELEGRAM_ADMIN", "1")
os.environ.setdefault("LOCALE_PATH", os.path.join(REPO, "locale"))

import config
config.CONFIG_PATH = tempfile.mkdtemp()  # Never touch the real /config

import rich_fake
import torrent_clients
from torrent_clients import TorrentClientError, TorrentStatus
from torrent_clients.base import TorrentInfo

FAILED = []
CHECKS = [0]


def check(description, actual, expected):
	CHECKS[0] += 1
	if actual != expected:
		FAILED.append(f"{description}\n  expected: {expected!r}\n  actual:   {actual!r}")


# ---------------------------------------------------------------------------
# FAKE TORRENT CLIENT (mutable: the torrents change between polls)
# ---------------------------------------------------------------------------

class FakeClient:
	supports_alt_speed = True
	supports_ratio_limit = False  # Turned on only by the ratio limit tests
	supports_torrent_speed_limit = False
	ratio_limit_copied_on_add = False
	supports_reannounce = False
	reports_last_activity = True
	skipped_files_in_size = False
	file_priority_levels = ()
	supports_rename = supports_new_folders = True
	supports_verify = True
	supports_categories = False

	def __init__(self):
		self.reset()

	def reset(self):
		self.torrents = {}  # id -> TorrentInfo, in insertion order
		self.calls = []
		self.fail_list = None  # Exception raised by get_torrents
		self.fail_get = None  # Exception raised by get_torrent
		self.fail_rename = None  # Exception raised by every rename
		self.hide_from_get = set()  # Ids get_torrent answers None for
		self.on_add = None  # Replaces add_torrent
		self.removed = {}  # Removed id -> torrent, still answered by get_torrent while lingering
		self.linger = 0  # get_torrent calls a removed torrent is still answered for (removal in background)
		self.fail_remove = None  # Exception raised by remove_torrents
		self.fail_rename_times = 0  # Renames that fail before they work (old files still on disk)
		self.fail_limits = None  # Exception raised by set_torrent_speed_limit

	def put(self, torrent):
		self.torrents[torrent.id] = torrent
		return torrent

	def test_connection(self):
		return "Fake 1.0"

	def get_torrents(self, status=None, query=None):
		if self.fail_list:
			raise self.fail_list
		# Real managers list torrents without their files: the bot has to ask
		# for the full torrent before renaming anything
		light = []
		for torrent in self.torrents.values():
			item = copy.copy(torrent)
			item.files = []
			light.append(item)
		return light

	def get_torrent(self, torrent_id):
		self.calls.append(("get_torrent", torrent_id))
		if self.fail_get:
			raise self.fail_get
		if torrent_id in self.hide_from_get:
			return None
		if torrent_id in self.removed and self.removed[torrent_id][0] > 0:
			self.removed[torrent_id][0] -= 1
			return copy.deepcopy(self.removed[torrent_id][1])
		torrent = self.torrents.get(torrent_id)
		return copy.deepcopy(torrent) if torrent else None

	def add_torrent(self, magnet=None, torrent_data=None, download_dir=None, category=None):
		self.calls.append(("add_torrent", magnet, download_dir, category))
		if self.on_add:
			return self.on_add()
		raise AssertionError("add_torrent called without on_add")

	def get_free_space(self, path):
		return 1024 ** 4

	def get_default_download_dir(self):
		return "/downloads"

	def get_download_dirs(self):
		return ["/downloads"]

	def get_categories(self):
		return []

	def get_settings(self):
		return {"version": "Fake 1.0", "alt_speed_enabled": False, "alt_speed_down": 0, "alt_speed_up": 0,
				"speed_limit_down": 0, "speed_limit_down_enabled": False,
				"speed_limit_up": 0, "speed_limit_up_enabled": False, "download_dir": "/downloads"}

	def remove_torrents(self, torrent_ids, delete_data=False):
		self.calls.append(("remove_torrents", sorted(torrent_ids), delete_data))
		if self.fail_remove:
			raise self.fail_remove
		for torrent_id in torrent_ids:
			self.removed[torrent_id] = [self.linger, self.torrents.pop(torrent_id)]

	def _renamed(self):
		if self.fail_rename:
			raise self.fail_rename
		if self.fail_rename_times:
			self.fail_rename_times -= 1
			raise TorrentClientError("File already exists")

	def set_ratio_limit(self, torrent_ids, limit):
		self.calls.append(("set_ratio_limit", list(torrent_ids), limit))
		for torrent_id in torrent_ids:
			self.torrents[torrent_id].ratio_limit = limit

	def get_global_ratio_limit(self):
		return -1

	def set_torrent_speed_limit(self, torrent_ids, direction, kbps):
		self.calls.append(("set_torrent_speed_limit", list(torrent_ids), direction, kbps))
		if self.fail_limits:
			raise self.fail_limits
		for torrent_id in torrent_ids:
			setattr(self.torrents[torrent_id], "download_limit" if direction == "down" else "upload_limit", kbps if kbps > 0 else -1)

	def resume_torrents(self, torrent_ids):
		self.calls.append(("resume_torrents", list(torrent_ids)))
		for torrent_id in torrent_ids:
			self.torrents[torrent_id].status = TorrentStatus.SEEDING

	def rename_torrent(self, torrent_id, new_name):
		self.calls.append(("rename_torrent", torrent_id, new_name))
		self._renamed()
		torrent = self.torrents[torrent_id]
		old = torrent.name
		torrent.name = new_name
		# The top folder (or the single file) follows the torrent name
		torrent.files = [((new_name + p[len(old):]) if p == old or p.startswith(old + "/") else p, s, c)
						for p, s, c in torrent.files]

	def rename_file(self, torrent_id, old_path, new_name):
		self.calls.append(("rename_file", torrent_id, old_path, new_name))
		self._renamed()
		torrent = self.torrents[torrent_id]
		folder = old_path.rsplit("/", 1)[0] + "/" if "/" in old_path else ""
		torrent.files = [(folder + new_name if p == old_path else p, s, c) for p, s, c in torrent.files]

	def rename_folder(self, torrent_id, old_path, new_name):
		self.calls.append(("rename_folder", torrent_id, old_path, new_name))
		self._renamed()
		torrent = self.torrents[torrent_id]
		parent = old_path.rsplit("/", 1)[0] + "/" if "/" in old_path else ""
		new_path = parent + new_name
		torrent.files = [(new_path + p[len(old_path):] if p.startswith(old_path + "/") else p, s, c)
						for p, s, c in torrent.files]


CLIENT = FakeClient()
torrent_clients.create_client = lambda config_module: CLIENT

_spec = importlib.util.spec_from_file_location("tcbot", os.path.join(REPO, "torrent-controller-bot.py"))
bot = importlib.util.module_from_spec(_spec)
sys.modules["tcbot"] = bot
_spec.loader.exec_module(bot)
bot_settings = bot.bot_settings

real_sleep = time.sleep
time.sleep = lambda seconds: None  # The deferred rename waits between checks

NOTIFIED = []  # (text, chat_id, thread_id)
MARKUPS = []  # The reply_markup of every notification, in the same order
bot.notify = lambda text, chat_id=None, thread_id=None, reply_markup=None: (
	NOTIFIED.append((text, chat_id, thread_id)), MARKUPS.append(reply_markup))
WARNINGS = []
_real_warning = bot.warning
bot.warning = lambda message: WARNINGS.append(message)
EDITS = []
bot.bot.edit_message_text = lambda text, chat_id, message_id, **kw: EDITS.append((text, kw.get("reply_markup"))) or True
bot.bot.send_message = lambda chat_id, text, **kw: EDITS.append((text, kw.get("reply_markup")))
rich_fake.install(bot)
# The dates as text: the moment they are for changes from one line to the next
real_moment = bot.moment
bot.moment = lambda timestamp, text=None, lasting=False: text or "date"
DEFERRED = []  # Deferred renames started: (torrent_id, original_name, chat_id, thread_id)
_real_deferred = bot.deferred_auto_rename


def _record_deferred(torrent_id, original_name, chat_id=None, thread_id=None):
	DEFERRED.append((torrent_id, original_name, chat_id, thread_id))


PENDING = []  # Real deferred renames started by the bot, run by flush()


class _InlineThread(threading.Thread):
	"""The bot starts the deferred rename in a thread. Recording it is run
	inline; the real one is held until flush(), the way it really runs: in
	the background, after the poll that started it has told what it had to"""
	def start(self):
		if self._target is _record_deferred:
			self._target(*self._args)
		elif self._target is _real_deferred:
			PENDING.append((self._target, self._args))
		else:
			super().start()


def flush():
	while PENDING:
		target, args = PENDING.pop(0)
		target(*args)


bot.threading = type("ThreadingProxy", (), {"Thread": _InlineThread, "Lock": threading.Lock})


# ---------------------------------------------------------------------------
# HELPERS
# ---------------------------------------------------------------------------

_ids = itertools.count(1)
MOVIE_NAME = "Some.Movie.2030.1080p.BluRay.x264.mkv"
MOVIE_RENAMED = "Some Movie (2030) - 1080p.mkv"
SERIES_NAME = "Show.Name.S02.1080p.WEB-DL"
SERIES_RENAMED = "T2 - Show Name - 1080p"
MAGNET_NAME = "Magnet.Movie.2012.1080p"
MAGNET_RENAMED = "Magnet Movie (2012) - 1080p"
PLAIN_NAME = "xyzzy"  # Nothing to suggest for it


def new_id():
	return f"{next(_ids):040x}"


SIZES = {}  # name -> size of the last torrent made with it


def movie(name=MOVIE_NAME, progress=10.0, error="", size=1000, torrent_id=None):
	SIZES[name] = size
	return TorrentInfo(id=torrent_id or new_id(), name=name, status=TorrentStatus.DOWNLOADING, progress=progress,
					total_size=size, download_dir="/downloads", error_message=error,
					files=[(name, size, progress >= 100)])


def series(name=SERIES_NAME, progress=10.0, error="", torrent_id=None):
	SIZES[name] = 801
	files = [(f"{name}/Show.Name.S02E01.1080p.mkv", 400, False),
			(f"{name}/Show.Name.S02E01.1080p.es.srt", 1, False),
			(f"{name}/Show.Name.S02E02.1080p.mkv", 400, False)]
	return TorrentInfo(id=torrent_id or new_id(), name=name, status=TorrentStatus.DOWNLOADING, progress=progress,
					total_size=801, download_dir="/downloads", error_message=error, files=files)


def magnet(name=MAGNET_NAME, torrent_id=None):
	# qBittorrent reports -1 as the size of a magnet still without metadata
	return TorrentInfo(id=torrent_id or new_id(), name=name, status=TorrentStatus.DOWNLOADING, progress=0.0,
					total_size=-1, download_dir="/downloads", files=[])


def plain(torrent_id=None):
	return movie(name=PLAIN_NAME, torrent_id=torrent_id)


KINDS = {"movie": movie, "series": series, "magnet": magnet, "plain": plain}


def configure(notify_completed=True, notify_errors=True, notify_external=False, auto_rename=False,
			rename_files=False, rename_external=False, supports_rename=True, auto_replace=False):
	bot_settings.set("auto_replace", auto_replace)
	bot_settings.set("notify_completed", notify_completed)
	bot_settings.set("notify_errors", notify_errors)
	bot_settings.set("notify_external_added", notify_external)
	bot_settings.set("auto_rename", auto_rename)
	bot_settings.set("auto_rename_files", rename_files)
	bot_settings.set("auto_rename_external", rename_external)
	FakeClient.supports_rename = supports_rename


def fresh(**settings):
	"""A clean client, no notifications, no registered adds and the given settings"""
	CLIENT.reset()
	configure(**settings)
	NOTIFIED.clear()
	MARKUPS.clear()
	WARNINGS.clear()
	DEFERRED.clear()
	PENDING.clear()
	bot._bot_added_ids.clear()
	bot._late_adds.clear()
	bot.deferred_auto_rename = _record_deferred
	# No scheduled replacement left from another story, nor a minimum to wait for
	bot_settings.set("replace_enabled", True)
	bot_settings.set("replace_suggest", True)
	bot_settings.set("replace_min_seed_days", 0)
	for new_id in bot.pending_replaces.entries():
		bot.pending_replaces.cancel(new_id)
	bot._pending_misses.clear()
	bot._pending_failed.clear()
	bot._pending_recheck.clear()
	bot.PENDING_RECHECK_MAX = 0  # The stories jump days between two polls: every poll looks


def texts():
	return [text for text, _, _ in NOTIFIED]


def external_header(torrent):
	return f'{bot.get_text("NOTIFY_EXTERNAL_ADDED", bot.html.escape(torrent.name))}\n<table>\n{told_folder(torrent.download_dir)}'


def told_folder(directory):
	"""The row of a notice that tells where a torrent is"""
	return rich_fake.table_row(bot.get_text("INFO_DIR"), bot.rich_text.copyable(directory))


def told_rename(name):
	return rich_fake.table_row(bot.get_text("ADD_AUTO_RENAMED"), f"<b>{name}</b>")


def renamed_table(name):
	return f"<table>\n{told_rename(name)}\n</table>"


def told_add(name, directory="/downloads"):
	"""How the message of an add starts"""
	return f'{bot.get_text("ADD_OK", bot.html.escape(name))}\n<table>\n{told_folder(directory)}'


def completed_text(name, directory="/downloads", renamed=None):
	"""The completion notice of a torrent made by movie() or series(). renamed
	is the name it has taken from the one it has replaced"""
	size = rich_fake.table_row(bot.get_text("INFO_SIZE"), bot.sizeof_fmt(SIZES.get(name, 1000)))
	rename = f"\n{told_rename(renamed)}" if renamed else ""
	return f"{bot.get_text('NOTIFY_COMPLETED', bot.html.escape(name))}\n<table>\n{told_folder(directory)}\n{size}{rename}\n</table>"


def error_text(name, message):
	return bot.get_text("NOTIFY_TORRENT_ERROR", bot.html.escape(name), bot.html.escape(message))


def count_external():
	header = bot.get_text("NOTIFY_EXTERNAL_ADDED", "", "").split("\n")[0]
	return sum(header in t for t in texts())


def renames():
	return [c for c in CLIENT.calls if c[0].startswith("rename")]


def bot_add(torrent):
	"""Adds a torrent the way the bot does, registering it"""
	CLIENT.on_add = lambda: CLIENT.put(torrent)
	return bot.add_torrent_from_bot(magnet="magnet:?xt=urn:btih:x")


def poll(states):
	return bot.poll_torrents(states)


# ---------------------------------------------------------------------------
# 1. BASELINE: the first poll only learns what is there
# ---------------------------------------------------------------------------

fresh(notify_external=True, auto_rename=True, rename_files=True, rename_external=True)
done = CLIENT.put(movie(progress=100.0))
broken = CLIENT.put(movie(name="Broken.Movie.2001.mkv", error="Tracker gave HTTP 404"))
CLIENT.put(series())
CLIENT.put(magnet())
states = poll(None)
check("the first poll notifies nothing, whatever there is", NOTIFIED, [])
check("the first poll renames nothing", renames(), [])
check("the first poll starts no deferred rename", DEFERRED, [])
check("the first poll learns every torrent", sorted(states), sorted(CLIENT.torrents))
check("the first poll never asks for a full torrent", [c for c in CLIENT.calls if c[0] == "get_torrent"], [])
states = poll(states)
check("a second poll with nothing new notifies nothing", NOTIFIED, [])

fresh(notify_external=True)
states = poll(None)
check("a manager with no torrents is a valid baseline", states, {})
CLIENT.put(movie())
states = poll(states)
check("the first torrent after an empty baseline is external", count_external(), 1)

# ---------------------------------------------------------------------------
# 2. COMPLETION
# ---------------------------------------------------------------------------

fresh()
t = CLIENT.put(movie())
states = poll(None)
t.progress = 50.0
states = poll(states)
check("a download in progress notifies nothing", NOTIFIED, [])
t.progress = 100.0
states = poll(states)
check("a download that finishes is notified", texts(), [completed_text(t.name)])
states = poll(states)
states = poll(states)
check("a finished download is notified only once", texts(), [completed_text(t.name)])

NOTIFIED.clear()
t.progress = 99.0  # A recheck that found missing pieces
states = poll(states)
check("going back from finished notifies nothing", NOTIFIED, [])
t.progress = 100.0
states = poll(states)
check("finishing again after a recheck is notified again", texts(), [completed_text(t.name)])

fresh(notify_completed=False)
t = CLIENT.put(movie())
states = poll(None)
t.progress = 100.0
states = poll(states)
check("with the completion setting off nothing is told", NOTIFIED, [])
bot_settings.set("notify_completed", True)
states = poll(states)
check("turning it on later does not tell what already finished", NOTIFIED, [])

fresh()
states = poll(None)
t = bot_add(movie(progress=100.0))
states = poll(states)
check("a torrent added by the bot that finished between polls is told as completed",
	texts(), [completed_text(t.name)])

fresh(notify_external=True)
states = poll(None)
t = CLIENT.put(movie(progress=100.0))
states = poll(states)
check("an external torrent already finished is told as added and as completed", len(NOTIFIED), 2)
check("and the add goes before the completion",
	[external_header(t) in NOTIFIED[0][0], NOTIFIED[1][0]], [True, completed_text(t.name)])

fresh()
states = poll(None)
CLIENT.put(movie(progress=100.0))
states = poll(states)
check("with the external setting off a finished external torrent is only told as completed",
	count_external(), 0)
check("but its completion is still told", len(NOTIFIED), 1)

# Several finishing in the same poll
fresh()
many = [CLIENT.put(movie(name=f"Movie.{n}.2000.mkv")) for n in range(5)]
states = poll(None)
for torrent in many:
	torrent.progress = 100.0
states = poll(states)
check("several downloads finishing at once are each told once",
	sorted(texts()), sorted(completed_text(t.name) for t in many))

# ---------------------------------------------------------------------------
# 3. ERRORS
# ---------------------------------------------------------------------------

fresh()
t = CLIENT.put(movie())
states = poll(None)
t.error_message = "No space left on device"
states = poll(states)
check("a new error is told", texts(), [error_text(t.name, "No space left on device")])
states = poll(states)
check("the same error is told only once", len(NOTIFIED), 1)
t.error_message = "Tracker gave HTTP 404"
states = poll(states)
check("a different error is told again", texts()[-1], error_text(t.name, "Tracker gave HTTP 404"))
t.error_message = ""
states = poll(states)
check("an error that clears tells nothing", len(NOTIFIED), 2)
t.error_message = "Tracker gave HTTP 404"
states = poll(states)
check("an error that comes back after clearing is told again", len(NOTIFIED), 3)

fresh(notify_errors=False)
t = CLIENT.put(movie())
states = poll(None)
t.error_message = "boom"
states = poll(states)
check("with the error setting off nothing is told", NOTIFIED, [])

fresh()
t = CLIENT.put(movie(error="Already broken"))
states = poll(None)
states = poll(states)
check("an error already there at startup is not told", NOTIFIED, [])

fresh(notify_external=True)
states = poll(None)
t = CLIENT.put(movie(error="Bad torrent"))
states = poll(states)
check("an external torrent that comes broken is told as added and as broken",
	[external_header(t) in NOTIFIED[0][0], NOTIFIED[1][0]], [True, error_text(t.name, "Bad torrent")])

fresh()
t = CLIENT.put(movie())
states = poll(None)
t.progress = 100.0
t.error_message = "Unregistered torrent"
states = poll(states)
check("finishing and failing in the same poll tells both",
	texts(), [completed_text(t.name), error_text(t.name, "Unregistered torrent")])

# ---------------------------------------------------------------------------
# 4. TORRENTS THAT DROP OUT OF THE LIST AND COME BACK
# ---------------------------------------------------------------------------

# A manager restarting (or a list request that returns early) can leave out
# torrents for a poll. None of them is new, and none of them finished again.

fresh(notify_external=True, auto_rename=True, rename_external=True)
everything = [CLIENT.put(movie(name=f"Old.Movie.{n}.2000.mkv", progress=100.0 if n % 2 else 30.0)) for n in range(6)]
states = poll(None)
saved = dict(CLIENT.torrents)
CLIENT.torrents = {k: v for k, v in list(saved.items())[:2]}
states = poll(states)
check("torrents leaving the list tell nothing", NOTIFIED, [])
CLIENT.torrents = saved
states = poll(states)
check("torrents coming back are neither external nor completed again", NOTIFIED, [])
check("torrents coming back are never renamed", renames(), [])

CLIENT.torrents = {}
states = poll(states)
CLIENT.torrents = saved
states = poll(states)
check("a manager that lists nothing for a poll tells nothing when it comes back", NOTIFIED, [])

# But what happened while it was out of sight still counts
fresh()
t = CLIENT.put(movie(progress=40.0))
states = poll(None)
hidden = CLIENT.torrents.pop(t.id)
states = poll(states)
hidden.progress = 100.0
CLIENT.put(hidden)
states = poll(states)
check("a torrent that finished while out of the list is told as completed", texts(), [completed_text(t.name)])

fresh()
t = CLIENT.put(movie())
states = poll(None)
hidden = CLIENT.torrents.pop(t.id)
states = poll(states)
hidden.error_message = "Missing files"
CLIENT.put(hidden)
states = poll(states)
check("a torrent that broke while out of the list is told as broken", texts(), [error_text(t.name, "Missing files")])

# ---------------------------------------------------------------------------
# 5. EXTERNAL ADDS: every combination of settings and kind of torrent
# ---------------------------------------------------------------------------

# Five switches and four kinds of torrent: 128 situations, each one checked
# against what it should do, worked out independently of the bot's own code.

EXPECTED_NAME = {"movie": MOVIE_RENAMED, "series": SERIES_RENAMED, "magnet": None, "plain": None}

combinations = 0
for notify_external, auto_rename, rename_files, rename_external, supports_rename in itertools.product((False, True), repeat=5):
	for kind, factory in KINDS.items():
		combinations += 1
		label = (f"[notify={notify_external} rename={auto_rename} files={rename_files} "
				f"external={rename_external} supported={supports_rename} {kind}]")
		fresh(notify_external=notify_external, auto_rename=auto_rename, rename_files=rename_files,
			rename_external=rename_external, supports_rename=supports_rename)
		states = poll(None)
		t = CLIENT.put(factory())
		original = t.name
		states = poll(states)

		renaming = supports_rename and auto_rename and rename_external
		expected_name = EXPECTED_NAME[kind] if renaming else None
		files_renamed = renaming and rename_files and kind == "series"
		deferred = renaming and kind == "magnet"
		told = notify_external or bool(expected_name) or files_renamed

		check(f"{label} it is told only when asked or renamed", count_external(), 1 if told else 0)
		check(f"{label} nothing else is told", len(NOTIFIED), 1 if told else 0)
		check(f"{label} the torrent name", CLIENT.torrents[t.id].name, expected_name or original)
		check(f"{label} the files are renamed only with both scopes on",
			any(c[0] == "rename_file" for c in renames()), files_renamed)
		check(f"{label} the deferred rename waits for the metadata", [d[0] for d in DEFERRED], [t.id] if deferred else [])
		if deferred:
			check(f"{label} the deferred rename tells the default destination", DEFERRED[0][2:], (None, None))
		if told:
			text, chat_id, thread_id = NOTIFIED[0]
			check(f"{label} it goes to the configured destination", (chat_id, thread_id), (None, None))
			check(f"{label} it names the torrent as it was added", external_header(movie(name=original)) in text, True)
			check(f"{label} it tells the new name",
				told_rename(expected_name) in text if expected_name else "✏️" not in text, True)
			check(f"{label} it tells the pending rename only for a magnet being renamed",
				bot.get_text("ADD_AUTO_RENAME_PENDING") in text, deferred)
			check(f"{label} a magnet has no size to tell", "💾" in text, kind != "magnet")
			check(f"{label} it tells the renamed contents only when renamed",
				"🪄" in text, files_renamed)
		states = poll(states)
		check(f"{label} a later poll repeats nothing", count_external(), 1 if told else 0)
		check(f"{label} a later poll renames nothing more",
			len(renames()), len([c for c in CLIENT.calls if c[0].startswith("rename")]))

check("every combination was exercised", combinations, 128)

# The contents of a series end up where they should
fresh(auto_rename=True, rename_files=True, rename_external=True)
states = poll(None)
t = CLIENT.put(series())
states = poll(states)
check("the episodes of an external series are renamed",
	sorted(p for p, _, _ in CLIENT.torrents[t.id].files),
	sorted([f"{SERIES_RENAMED}/2x01 - Show Name - 1080p.mkv", f"{SERIES_RENAMED}/2x01 - Show Name - 1080p.es.srt",
			f"{SERIES_RENAMED}/2x02 - Show Name - 1080p.mkv"]))
check("the contents go before the torrent", renames()[-1][0], "rename_torrent")

# ---------------------------------------------------------------------------
# 6. BOT ADDS ARE NEVER EXTERNAL
# ---------------------------------------------------------------------------

for kind, factory in KINDS.items():
	fresh(notify_external=True, auto_rename=True, rename_files=True, rename_external=True)
	states = poll(None)
	t = bot_add(factory())
	states = poll(states)
	check(f"a {kind} added by the bot is never told as external", count_external(), 0)
	check(f"a {kind} added by the bot is not renamed by the monitor", renames(), [])
	check(f"a {kind} added by the bot is not given a deferred rename by the monitor", DEFERRED, [])
	check(f"the bot forgets a {kind} once the monitor has seen it", t.id in bot._bot_added_ids, False)

fresh()
states = poll(None)
t = bot_add(movie())
states = poll(states)
check("with every setting off the bot still forgets what the monitor saw", bot._bot_added_ids, {})

fresh(notify_external=True)
states = poll(None)
mine = [bot_add(movie(name=f"Mine.{n}.2000.mkv")) for n in range(3)]
theirs = [CLIENT.put(movie(name=f"Theirs.{n}.2000.mkv")) for n in range(4)]
states = poll(states)
check("in a mixed poll only the external ones are told", count_external(), 4)
check("each external one is told by name",
	sorted(t.name for t in theirs if any(external_header(t) in x for x in texts())), sorted(t.name for t in theirs))

fresh(notify_external=True)
states = poll(None)
burst = [CLIENT.put(movie(name=f"Burst.{n}.2000.mkv")) for n in range(40)]
states = poll(states)
check("a burst of external adds is told one by one", count_external(), 40)
states = poll(states)
check("a burst of external adds is told only once", count_external(), 40)

# An id that comes back as a number: the registry and the monitor must agree
fresh(notify_external=True)
states = poll(None)
numeric = movie(torrent_id=None)
numeric.id = 4242
bot_add(numeric)
states = poll(states)
check("a numeric id added by the bot is not external", count_external(), 0)

# Ids nobody ever sees again do not pile up forever
fresh()
bot._bot_added_ids["stale"] = time.time() - bot.BOT_ADDED_TTL - 1
bot._bot_added_ids["recent"] = time.time()
CLIENT.on_add = lambda: CLIENT.put(movie())
bot.add_torrent_from_bot(magnet="m")
check("a registered id older than the TTL is dropped", "stale" in bot._bot_added_ids, False)
check("a recent registered id is kept", "recent" in bot._bot_added_ids, True)

# A failed add registers nothing and never leaves the lock taken
fresh(notify_external=True)
states = poll(None)
def _failing_add():
	raise TorrentClientError("duplicate")
CLIENT.on_add = _failing_add
try:
	bot.add_torrent_from_bot(magnet="m")
	check("a failed add raises", False, True)
except TorrentClientError:
	pass
check("a failed add registers nothing", bot._bot_added_ids, {})
check("a failed add releases the lock", bot._bot_adds_lock.acquire(timeout=1), True)
bot._bot_adds_lock.release()

# The add through the bot still says what it said before
fresh(auto_rename=True, rename_files=True)
CLIENT.on_add = lambda: CLIENT.put(series())
text, _markup = bot.perform_add_torrent({"magnet": "m", "data": None}, "/downloads")
lines = text.split("\n")
check("the bot add tells the rename", told_rename(SERIES_RENAMED) in lines, True)
check("the bot add tells the rename before the contents",
	lines.index(told_rename(SERIES_RENAMED)) < next(i for i, l in enumerate(lines) if "🪄" in l), True)
check("which are folded, to open them by hand", next(l for l in lines if "🪄" in l).startswith("<details><summary>🪄"), True)
check("the bot add tells the size", rich_fake.table_row(bot.get_text("INFO_SIZE"), bot.sizeof_fmt(801)) in lines, True)

for size in (0, -1, None):
	fresh()
	CLIENT.on_add = lambda: CLIENT.put(magnet())
	torrent_size = size
	def _add_sized():
		t = CLIENT.put(magnet())
		t.total_size = torrent_size
		return t
	CLIENT.on_add = _add_sized
	text, _markup = bot.perform_add_torrent({"magnet": "m", "data": None}, "/downloads")
	check(f"a bot add with size {size!r} tells no size", "💾" in text, False)

fresh(auto_rename=True)
CLIENT.on_add = lambda: CLIENT.put(magnet())
text, _markup = bot.perform_add_torrent({"magnet": "m", "data": None}, "/downloads", chat_id=55, thread_id=7)
check("a magnet added by the bot waits for its metadata", len(DEFERRED), 1)
check("and answers in the conversation it came from", DEFERRED[0][2:], (55, 7))
check("and says so", bot.get_text("ADD_AUTO_RENAME_PENDING") in text, True)

# ---------------------------------------------------------------------------
# 7. THE RACE: the manager lists a torrent before the bot's add returns
# ---------------------------------------------------------------------------

# qBittorrent does not answer an add with the new torrent: the bot looks for it
# by a temporary tag, so for a moment the torrent is in the list and the bot
# does not know its id yet. A poll right then must not take it for external.

fresh(notify_external=True)
states = poll(None)
listed = threading.Event()
release = threading.Event()
racing = movie(name="Racing.Movie.2020.mkv")


def _slow_add():
	CLIENT.put(racing)
	listed.set()
	release.wait(5)
	return racing


CLIENT.on_add = _slow_add
adder = threading.Thread(target=bot.add_torrent_from_bot, kwargs={"magnet": "m"})
adder.start()
listed.wait(5)
result = {}
poller = threading.Thread(target=lambda: result.setdefault("states", poll(states)))
poller.start()
real_sleep(0.3)
check("a poll that sees a torrent being added waits for the add", poller.is_alive(), True)
release.set()
adder.join(5)
poller.join(5)
check("the poll finishes once the add is done", poller.is_alive(), False)
check("the torrent being added is not taken for external", count_external(), 0)
states = poll(result["states"])
check("nor later", count_external(), 0)

# Download Station answers a duplicate with a task in error that the bot then
# deletes: a poll can list it in between, and it must not be announced
fresh(notify_external=True)
states = poll(None)
listed.clear()
release.clear()
ghost = movie(name="Ghost.Movie.2020.mkv")


def _duplicate_add():
	CLIENT.put(ghost)
	listed.set()
	release.wait(5)
	del CLIENT.torrents[ghost.id]
	raise TorrentClientError("duplicate")


CLIENT.on_add = _duplicate_add


def _add_ignoring_errors():
	try:
		bot.add_torrent_from_bot(magnet="m")
	except TorrentClientError:
		pass


adder = threading.Thread(target=_add_ignoring_errors)
adder.start()
listed.wait(5)
poller = threading.Thread(target=lambda: result.update(states=poll(states)))
poller.start()
real_sleep(0.3)
release.set()
adder.join(5)
poller.join(5)
check("a task the bot deleted after a failed add is not announced", NOTIFIED, [])

# ---------------------------------------------------------------------------
# 7b. THE LATE ADD: the manager takes the torrent after the add timed out
# ---------------------------------------------------------------------------

# A busy Transmission does not answer in time, the bot reports the error, and
# the torrent shows up anyway a poll later. It is the bot's add, not an
# external one: it is told with the add message, in the conversation it came from

LATE_HASH = "c12fe1c06bba254a9dc9f519b335aa7c1367a88a"
fresh(notify_external=True, auto_rename=True)
states = poll(None)
def _timeout_add():
	raise TorrentClientError("Error adding torrent: timeout when connection to transmission daemon")
CLIENT.on_add = _timeout_add
try:
	bot.perform_add_torrent({"magnet": f"magnet:?xt=urn:btih:{LATE_HASH.upper()}&dn=x", "data": None}, "/downloads",
						chat_id=55, thread_id=7)
	check("the timed out add raises", False, True)
except TorrentClientError:
	pass
check("the timed out add is watched for by its info hash", list(bot._late_adds), [LATE_HASH])
late = CLIENT.put(movie(torrent_id=LATE_HASH))
states = poll(states)
check("the late torrent is not taken for external", count_external(), 0)
check("it is told once", len(NOTIFIED), 1)
check("as a late add", NOTIFIED[0][0].startswith(bot.get_text("ADD_LATE")), True)
check("with the add message", told_add(MOVIE_NAME) in NOTIFIED[0][0], True)
check("and the rename of an add", told_rename(MOVIE_RENAMED) in NOTIFIED[0][0], True)
check("in the conversation it came from", NOTIFIED[0][1:], (55, 7))
check("and no longer watched for", bot._late_adds, {})
states = poll(states)
check("nor told again", len(NOTIFIED), 1)

# A manager whose ids are its own (Download Station: dbid_N) and does not
# report the info hash: the late add is told by what the manager keeps of the link
fresh(notify_external=True)
FakeClient.add_keys = staticmethod(lambda magnet=None, torrent_data=None: [LATE_HASH, "title:late.movie"])
FakeClient.torrent_keys = lambda self, torrent_id: (CLIENT.calls.append(("torrent_keys", torrent_id)), [torrent_id, "title:late.movie"])[1]
states = poll(None)
CLIENT.put(movie(torrent_id="dbid_7"))
states = poll(states)
check("with no add waited for, the manager is not asked what a new torrent goes by",
	(count_external(), [c for c in CLIENT.calls if c[0] == "torrent_keys"]), (1, []))
NOTIFIED.clear()
CLIENT.on_add = _timeout_add
try:
	bot.perform_add_torrent({"magnet": f"magnet:?xt=urn:btih:{LATE_HASH}&dn=Late.Movie", "data": None}, "/downloads", chat_id=55, thread_id=7)
except TorrentClientError:
	pass
check("the timed out add is watched for by every key the manager gives", sorted(bot._late_adds), sorted([LATE_HASH, "title:late.movie"]))
CLIENT.put(movie(torrent_id="dbid_8"))
states = poll(states)
check("the late task is the bot's add, not an external one", (count_external(), len(NOTIFIED), NOTIFIED[0][0].startswith(bot.get_text("ADD_LATE"))), (0, 1, True))
check("and none of its keys is left waiting", bot._late_adds, {})
del FakeClient.add_keys, FakeClient.torrent_keys

# Without anything to tell the info hash by, a failed add watches for nothing
fresh(notify_external=True)
states = poll(None)
CLIENT.on_add = _timeout_add
try:
	bot.perform_add_torrent({"magnet": "magnet:?dn=x", "data": None}, "/downloads")
except TorrentClientError:
	pass
check("a magnet without info hash is not watched for", bot._late_adds, {})
CLIENT.put(movie())
states = poll(states)
check("so whatever shows up is still external", count_external(), 1)

# A late add that never lands is forgotten with the TTL
fresh()
bot._late_adds["0" * 40] = {"ts": time.time() - bot.BOT_ADDED_TTL - 1}
CLIENT.on_add = lambda: CLIENT.put(movie())
bot.add_torrent_from_bot(magnet="m")
check("a late add older than the TTL is dropped", bot._late_adds, {})

# The info hash, from a magnet in hex or base32 and from a .torrent file
import base64
import hashlib
check("a hex magnet", bot.magnet_hash(f"magnet:?xt=urn:btih:{LATE_HASH.upper()}&dn=x"), LATE_HASH)
check("a base32 magnet", bot.magnet_hash("magnet:?xt=urn:btih:" + base64.b32encode(bytes.fromhex(LATE_HASH)).decode()), LATE_HASH)
check("a magnet without hash", bot.magnet_hash("magnet:?dn=x"), None)
info = b"d6:lengthi12345e4:name8:Film.mkv12:piece lengthi16384e6:pieces20:" + b"x" * 20 + b"e"
torrent_file = b"d8:announce18:http://tr/announce7:commentd1:ai1ee13:creation datei1700000000e" + b"4:info" + info + b"e"
check("a .torrent file", bot.torrent_data_hash(torrent_file), hashlib.sha1(info).hexdigest())
check("an info nested in another key does not count", bot.torrent_data_hash(b"d1:xd4:infod1:ai1eee4:info" + info + b"e"),
	hashlib.sha1(info).hexdigest())
for broken in (b"", b"not a torrent", b"d4:info", b"d4:infod1:ai1e", b"d99999:x"):
	check(f"a broken .torrent {broken!r} has no hash", bot.torrent_data_hash(broken), None)

# ---------------------------------------------------------------------------
# 7c. THE ADD QUEUE: the manager does not answer, the add waits and goes later
# ---------------------------------------------------------------------------

# A Transmission busy moving terabytes times out every add. The add must not be
# lost: it waits in CONFIG_PATH/add_queue (which survives a restart) and is sent
# again until the manager takes it, and the message that said it was queued is
# the one that tells how it ended. What the manager refuses is not queued.

from add_queue import AddQueue, RETRY_DELAYS

QUEUE = bot.queued_adds
QUEUE_DIR = QUEUE.path
QUEUED_TEXT = bot.get_text("ADD_QUEUED", "", 0).split("<b>")[0]
QUEUE_HASH = "d22fe1c06bba254a9dc9f519b335aa7c1367a88b"
QUEUE_MAGNET = f"magnet:?xt=urn:btih:{QUEUE_HASH}&dn=Queued.Movie"
SENT = []  # (chat_id, text, markup) of the messages the add flows send
_message_ids = itertools.count(500)


class _Sent:
	def __init__(self):
		self.message_id = next(_message_ids)


def _send(chat_id, text, reply_markup=None, thread_id=None):
	SENT.append((chat_id, text, reply_markup))
	return _Sent()


_real_send = bot.send_message
bot.send_message = _send


def empty_queue():
	for item in QUEUE.items():
		QUEUE.take(item["id"])
	QUEUE.succeeded()
	QUEUE._busy.clear()
	SENT.clear()
	EDITS.clear()


def queue_files():
	return sorted(os.listdir(QUEUE_DIR)) if os.path.isdir(QUEUE_DIR) else []


def _timeout():
	raise TorrentClientError("Error adding torrent: timeout when connection to transmission daemon")


def _refused():
	raise TorrentClientError("Error adding torrent: invalid or corrupt torrent file")


def pending(magnet_link=QUEUE_MAGNET, data=None, name="Queued.Movie"):
	return {"name": name, "magnet": magnet_link, "data": data}


def ready():
	"""The pause after a failure is over: the next look at the queue tries"""
	QUEUE._next_try = 0.0


def button_calls(markup):
	return [b.callback_data for row in (markup.keyboard if markup else []) for b in row]


# A timeout queues it, with the cancel button, and leaves it on disk
fresh()
empty_queue()
CLIENT.on_add = _timeout
text, markup, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, thread_id=7)
check("a timed out add is queued", item is not None, True)
check("and says so", text.startswith(QUEUED_TEXT), True)
check("naming the torrent", "<b>Queued.Movie</b>" in text, True)
check("with a button to drop it", button_calls(markup), [f"addQCancel|{item['id']}"])
check("it is kept on disk", queue_files(), [f"{item['id']}.json"])
check("with what it is for", (item["context"]["chat_id"], item["context"]["thread_id"], item["context"]["download_dir"]),
	(55, 7, "/downloads"))
check("and the info hash to recognise it by", item["ids"], [QUEUE_HASH])
check("and is not tried again straight away", QUEUE.wait_time() > RETRY_DELAYS[0] - 5, True)
CLIENT.calls.clear()
bot.process_add_queue()
check("while the manager is left alone nothing is tried", [c for c in CLIENT.calls if c[0] == "add_torrent"], [])

# A second one says how many wait
text2, _m, item2 = bot.add_or_queue(pending(magnet_link="magnet:?xt=urn:btih:" + "e" * 40, name="Second"), "/downloads", chat_id=55)
check("a second queued add says how many wait", bot.get_text("ADD_QUEUE_COUNT", 2) in text2, True)
check("and the first one does not", bot.get_text("ADD_QUEUE_COUNT", 1) in text, False)

# A restart reads them back, oldest first, the .torrent content included
torrent_bytes = b"d4:infod6:lengthi5e4:name4:File12:piece lengthi16384e6:pieces20:" + b"y" * 20 + b"ee"
text3, _m, item3 = bot.add_or_queue(pending(magnet_link=None, data=torrent_bytes, name="File"), "/downloads", chat_id=55)
check("a .torrent is kept with its content", f"{item3['id']}.torrent" in queue_files(), True)
with open(os.path.join(QUEUE_DIR, "orphan.torrent"), "wb") as orphan:
	orphan.write(b"x")
with open(os.path.join(QUEUE_DIR, "broken.json"), "w") as broken_file:
	broken_file.write("{not json")
restarted = AddQueue(QUEUE_DIR)
check("after a restart the queue is still there, oldest first", [i["name"] for i in restarted.items()],
	["Queued.Movie", "Second", "File"])
check("with the content of the .torrent", restarted.data(item3["id"]), torrent_bytes)
check("a .torrent left without its .json is cleaned up", "orphan.torrent" in os.listdir(QUEUE_DIR), False)
os.remove(os.path.join(QUEUE_DIR, "broken.json"))
check("a broken file does not take the rest down", len(restarted), 3)

# The manager still does not answer: it waits longer each time
ready()
CLIENT.calls.clear()
bot.process_add_queue()
check("a retry is made once the pause is over", [c[0] for c in CLIENT.calls if c[0] == "add_torrent"], ["add_torrent"])
check("only for the oldest: the manager is still not answering", len(QUEUE), 3)
first_wait = QUEUE.wait_time()
ready()
bot.process_add_queue()
check("each failure in a row waits longer", QUEUE.wait_time() > first_wait + 10, True)
check("nothing was told meanwhile", (EDITS, NOTIFIED), ([], []))

# It answers again: everything goes, in order, and each message tells its add
added = {}


def _add_from_calls():
	call = CLIENT.calls[-1]
	torrent = movie(name=f"Added.{len(added)}.mkv")
	added[call[1] or "data"] = torrent
	return CLIENT.put(torrent)


CLIENT.on_add = _add_from_calls
QUEUE.set_message(item["id"], 900)
ready()
CLIENT.calls.clear()
bot.process_add_queue()
check("once the manager answers, all of them go, oldest first",
	[c[1] for c in CLIENT.calls if c[0] == "add_torrent"], [QUEUE_MAGNET, "magnet:?xt=urn:btih:" + "e" * 40, None])
check("the queue is left empty", (len(QUEUE), queue_files()), (0, []))
check("each one to where it was going", {c[2] for c in CLIENT.calls if c[0] == "add_torrent"}, {"/downloads"})
check("the queued message turns into the add message", EDITS[0][0].startswith(told_add("Added.0.mkv")), True)
check("the ones without a message are told in a new one", [n[1] for n in NOTIFIED], [55, 55])
check("and the manager is not left alone any more", QUEUE.wait_time(), 0)

# What the manager refuses is final, not queued
fresh()
empty_queue()
CLIENT.on_add = _refused
text, markup, item = bot.add_or_queue(pending(), "/downloads", chat_id=55)
check("a refused add is not queued", (item, len(QUEUE)), (None, 0))
check("and tells the error as before", text, bot.get_text("ADD_ERROR", bot.html.escape("Error adding torrent: invalid or corrupt torrent file")))


def _duplicate():
	raise bot.DuplicateTorrentError("already there", torrent_id=QUEUE_HASH)


CLIENT.on_add = _duplicate
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55)
check("a duplicate is not queued", (item, len(QUEUE)), (None, 0))

# An error that does not say: the manager is asked something simple
CLIENT.on_add = lambda: (_ for _ in ()).throw(TorrentClientError("Error adding torrent: something odd"))
_real_test_connection = CLIENT.test_connection
CLIENT.test_connection = lambda: (_ for _ in ()).throw(TorrentClientError("Cannot connect"))
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55)
check("an unclear error with the manager not answering is queued", item is not None, True)
CLIENT.test_connection = _real_test_connection
empty_queue()
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55)
check("an unclear error with the manager answering is final", item, None)
check("and told as an error", text.startswith(bot.get_text("ADD_ERROR", "").split("<code>")[0]), True)

# The try that timed out had in fact added it, and the monitor sees it land
fresh(notify_external=True, auto_rename=True)
empty_queue()
states = poll(None)
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, thread_id=7, message_id=901)
landed = CLIENT.put(movie(torrent_id=QUEUE_HASH))
states = poll(states)
check("a queued torrent that lands is not taken for external", count_external(), 0)
check("it leaves the queue", (len(QUEUE), queue_files()), (0, []))
check("the queued message tells the add", EDITS[-1][0].startswith(told_add(MOVIE_NAME)), True)
check("with the rename of an add", told_rename(MOVIE_RENAMED) in EDITS[-1][0], True)
check("and nothing else is sent", NOTIFIED, [])
ready()
CLIENT.calls.clear()
bot.process_add_queue()
check("nor sent again", [c for c in CLIENT.calls if c[0] == "add_torrent"], [])

# The same, after a restart: no late add in memory, only the queue knows it
fresh(notify_external=True)
empty_queue()
states = poll(None)
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=902)
bot._late_adds.clear()
CLIENT.put(movie(torrent_id=QUEUE_HASH))
states = poll(states)
check("after a restart the landed one is still the queued add", (count_external(), len(QUEUE)), (0, 0))
check("told on its message", EDITS[-1][0].startswith(told_add(MOVIE_NAME)), True)

# A retry answered with "already there": the earlier try had added it
fresh()
empty_queue()
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=903)
bot._late_adds.clear()  # As after a restart
CLIENT.put(movie(torrent_id=QUEUE_HASH)).added_date = time.time()
CLIENT.on_add = _duplicate
ready()
bot.process_add_queue()
check("a retry that finds it added since the first try tells the add", EDITS[-1][0].startswith(told_add(MOVIE_NAME)), True)
check("and the queue is empty", len(QUEUE), 0)

# ...but one that was there before the first try is a duplicate
fresh()
empty_queue()
CLIENT.put(movie(torrent_id=QUEUE_HASH)).added_date = time.time() - 3600
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=904)
bot._late_adds.clear()
CLIENT.on_add = _duplicate
ready()
bot.process_add_queue()
check("a torrent that was there before is told as a duplicate", EDITS[-1][0], bot.get_text("ADD_DUPLICATE", bot.html.escape(MOVIE_NAME)))

# Too long waiting: given up, told, and its files deleted
fresh()
empty_queue()
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=905)
QUEUE._items[item["id"]]["created"] -= bot.ADD_QUEUE_MAX_AGE + 1
CLIENT.calls.clear()
bot.process_add_queue()
check("an add waiting too long is given up", (len(QUEUE), queue_files()), (0, []))
check("and told on its message", EDITS[-1][0], bot.get_text("ADD_QUEUE_GAVE_UP", "Queued.Movie", bot.ADD_QUEUE_MAX_AGE // 3600))
check("without trying it once more", [c for c in CLIENT.calls if c[0] == "add_torrent"], [])

# The message cannot be changed any more: told in a new one
fresh()
empty_queue()
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, thread_id=7, message_id=906)
_real_edit = bot.bot.edit_message_text
bot.bot.edit_message_text = lambda *a, **k: (_ for _ in ()).throw(Exception("message to edit not found"))
CLIENT.on_add = lambda: CLIENT.put(movie())
ready()
bot.process_add_queue()
bot.bot.edit_message_text = _real_edit
check("a result that cannot go on its message goes in a new one", [n[1:] for n in NOTIFIED], [(55, 7)])

# Cancelled from its button, unless it is being sent right now
fresh()
empty_queue()
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=907)
QUEUE.begin(item["id"])
check("an add being sent cannot be dropped", QUEUE.cancel(item["id"]), "busy")
QUEUE.end(item["id"])
check("otherwise it is", QUEUE.cancel(item["id"])["id"], item["id"])
check("and its files go", queue_files(), [])
check("dropping it twice does nothing", QUEUE.cancel(item["id"]), None)
check("a dropped add is never sent", QUEUE.begin(item["id"]), False)

# The user drops it from its button: a try that timed out may still land,
# and it is no longer the bot's add to tell
fresh(notify_external=True)
empty_queue()
states = poll(None)
CLIENT.on_add = _timeout
text, markup, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=908)
call = type("Call", (), {})()
call.id, call.data = "x", f"addQCancel|{item['id']}"
call.from_user = type("U", (), {"id": int(bot.ADMIN_IDS[0])})()
call.message = type("M", (), {"chat": type("C", (), {"id": 55})(), "message_id": 908, "message_thread_id": None, "is_topic_message": False})()
bot.bot.answer_callback_query = lambda *a, **k: None
bot.handle_callback(call)
check("the message says it was cancelled", EDITS[-1][0], bot.get_text("ADD_QUEUE_CANCELLED", "Queued.Movie"))
check("and nothing is watched for any more", bot._late_adds, {})
CLIENT.put(movie(torrent_id=QUEUE_HASH))
states = poll(states)
check("so if it lands it is not told as the bot's add", [t for t in texts() if t.startswith(bot.get_text("ADD_LATE"))], [])

# A retry that finds the earlier try landed tells it once, not again as external
fresh(notify_external=True)
empty_queue()
states = poll(None)
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=909)
CLIENT.put(movie(torrent_id=QUEUE_HASH)).added_date = time.time()
CLIENT.on_add = _duplicate
ready()
bot.process_add_queue()
states = poll(states)
check("the landed one is told once, as the add", (count_external(), EDITS[-1][0].startswith(told_add(MOVIE_NAME))), (0, True))

# A final error after waiting says which torrent it was
fresh()
empty_queue()
CLIENT.on_add = _timeout
text, _m, item = bot.add_or_queue(pending(), "/downloads", chat_id=55, message_id=910)
CLIENT.on_add = _refused
ready()
bot.process_add_queue()
check("a queued add refused later names the torrent", EDITS[-1][0],
	bot.get_text("ADD_QUEUE_FAILED", "Queued.Movie", bot.html.escape("Error adding torrent: invalid or corrupt torrent file")))

# Sent while the manager has just failed: queued without keeping the
# conversation waiting for another timeout, behind the ones already waiting
fresh()
empty_queue()
CLIENT.on_add = _timeout
bot.add_or_queue(pending(), "/downloads", chat_id=55)
CLIENT.on_add = lambda: CLIENT.put(movie())
CLIENT.calls.clear()
text, _m, item = bot.add_or_queue(pending(magnet_link="magnet:?xt=urn:btih:" + "f" * 40, name="Behind"), "/downloads", chat_id=55)
check("an add sent while the queue waits is queued without trying", ([c for c in CLIENT.calls if c[0] == "add_torrent"], item is not None), ([], True))
check("behind the others", [i["name"] for i in QUEUE.items()], ["Queued.Movie", "Behind"])
QUEUE._next_try = time.time() + 500
bot.add_or_queue(pending(magnet_link="magnet:?xt=urn:btih:" + "a" * 40, name="Third"), "/downloads", chat_id=55)
check("and it brings a long wait forward", QUEUE.wait_time() <= RETRY_DELAYS[0], True)

# Once the wait is over, a direct add that works makes the queue go now
ready()
QUEUE._failures = 3
text, _m, item = bot.add_or_queue(pending(magnet_link="magnet:?xt=urn:btih:" + "b" * 40), "/downloads", chat_id=55)
check("a direct add that works is told as usual", item, None)
check("and the queue does not wait any more", (QUEUE.wait_time(), QUEUE._failures), (0, 0))
ready()
bot.process_add_queue()
check("the ones queued without trying go with their context worked out then", len(QUEUE), 0)

# The wait is for what is queued: once the last one is cancelled, the next add is tried at once
only = bot.add_or_queue(pending(magnet_link="magnet:?xt=urn:btih:" + "c" * 40, name="Only"), "/downloads", chat_id=55)[2]
check("an add is tried directly with nothing queued and no wait", (only, len(QUEUE)), (None, 0))
QUEUE.put("Cancelled", "magnet:?xt=urn:btih:" + "e" * 40, None, ["e" * 40], {})
QUEUE._failures, QUEUE._next_try = 4, time.time() + 500
QUEUE.cancel(QUEUE.items()[0]["id"])
CLIENT.calls.clear()
text, _m, item = bot.add_or_queue(pending(magnet_link="magnet:?xt=urn:btih:" + "9" * 40, name="After"), "/downloads", chat_id=55)
check("after the last queued add is cancelled the next one is not queued unasked",
	(item, len([c for c in CLIENT.calls if c[0] == "add_torrent"]), QUEUE.wait_time()), (None, 1, 0))
empty_queue()

# Automatic adds: the default folder is not worth losing the add over
fresh()
empty_queue()
bot_settings.set("auto_download", True)
bot_settings.set("auto_download_dir", "")
_real_default_dir = CLIENT.get_default_download_dir
CLIENT.get_default_download_dir = lambda: (_ for _ in ()).throw(TorrentClientError("Error getting default download dir: odd answer"))
CLIENT.on_add = lambda: CLIENT.put(movie())
CLIENT.calls.clear()
bot.start_add_flow(55, "Queued.Movie", magnet=QUEUE_MAGNET)
check("without the default folder the add goes on, to the manager's own",
	[c[2] for c in CLIENT.calls if c[0] == "add_torrent"], [None])
check("and is told", SENT[-1][1].startswith(told_add(MOVIE_NAME)), True)
CLIENT.get_default_download_dir = lambda: (_ for _ in ()).throw(TorrentClientError("Error getting default download dir: timeout when connection to transmission daemon"))
CLIENT.calls.clear()
bot.start_add_flow(55, "Queued.Movie", magnet=QUEUE_MAGNET)
check("a manager that times out on the folder is not asked the add too", [c for c in CLIENT.calls if c[0] == "add_torrent"], [])
check("the automatic add is queued", len(QUEUE), 1)
check("its message is the one that will tell it", QUEUE.items()[0]["message_id"] is not None, True)
check("and says it is queued", SENT[-1][1].startswith(QUEUED_TEXT), True)
CLIENT.get_default_download_dir = _real_default_dir
ready()
bot.process_add_queue()
check("when sent, it goes to the manager's own folder", [c[2] for c in CLIENT.calls if c[0] == "add_torrent"], [None])
check("and its message tells the add", EDITS[-1][0].startswith(told_add(MOVIE_NAME)), True)
CLIENT.get_default_download_dir = _real_default_dir
bot_settings.set("auto_download", False)
empty_queue()
bot.send_message = _real_send

# ---------------------------------------------------------------------------
# 8. FAILURES ON THE WAY
# ---------------------------------------------------------------------------

fresh(notify_external=True)
t = CLIENT.put(movie())
states = poll(None)
CLIENT.fail_list = TorrentClientError("connection refused")
before = copy.deepcopy(states)
try:
	poll(states)
	check("a manager that cannot be reached raises", False, True)
except TorrentClientError:
	pass
check("a failed poll keeps what was known", states, before)
CLIENT.fail_list = None
t.progress = 100.0
states = poll(states)
check("after a failed poll the next one carries on, not a new baseline", texts(), [completed_text(t.name)])

fresh(notify_external=True)
states = poll(None)
t = CLIENT.put(movie())
CLIENT.fail_get = TorrentClientError("timeout")
states = poll(states)
check("an external torrent that cannot be read is not told", NOTIFIED, [])
check("and the failure is logged", any("externally added" in w for w in WARNINGS), True)
CLIENT.fail_get = None
states = poll(states)
check("and it is not retried on every poll", NOTIFIED, [])

fresh(notify_external=True)
states = poll(None)
t = CLIENT.put(movie())
CLIENT.hide_from_get.add(t.id)
states = poll(states)
check("an external torrent gone before it is read is not told", NOTIFIED, [])

fresh(notify_external=True, auto_rename=True, rename_files=True, rename_external=True)
states = poll(None)
t = CLIENT.put(series())
CLIENT.fail_rename = TorrentClientError("rename refused")
states = poll(states)
check("an external torrent that cannot be renamed is still told", count_external(), 1)
check("without claiming a rename", "✏️" in texts()[0], False)
check("and the failure is logged", any("Auto-rename failed" in w for w in WARNINGS), True)

fresh(notify_external=False, auto_rename=True, rename_external=True)
states = poll(None)
t = CLIENT.put(movie())
CLIENT.fail_rename = TorrentClientError("rename refused")
states = poll(states)
check("with only the rename on, a failed rename tells nothing", NOTIFIED, [])

# Something nobody expected inside the external handling must not take the
# rest of the poll down with it, nor make it handle that torrent again forever
fresh(notify_external=True, auto_rename=True, rename_external=True)
other = CLIENT.put(movie(name="Other.Movie.2010.mkv"))
states = poll(None)
t = CLIENT.put(movie())
other.progress = 100.0
CLIENT.fail_rename = RuntimeError("unexpected")
states = poll(states)
check("an unexpected failure is logged", any("Cannot handle the externally added torrent" in w for w in WARNINGS), True)
check("the rest of the poll goes on", completed_text(other.name) in texts(), True)
CLIENT.fail_rename = None
NOTIFIED.clear()
states = poll(states)
check("the torrent that failed is not handled again", NOTIFIED, [])

# A name already taken
fresh(notify_external=False, auto_rename=True, rename_external=True)
CLIENT.put(movie(name=MOVIE_RENAMED, progress=100.0))
states = poll(None)
t = CLIENT.put(movie())
states = poll(states)
check("an external torrent whose new name is taken keeps its name", CLIENT.torrents[t.id].name, MOVIE_NAME)
check("and that is told even with the add notification off",
	bot.get_text("REPLACE_HINT_ASK", bot.html.escape(MOVIE_RENAMED)) in "".join(texts()), True)

# Names and paths are HTML in the message
fresh(notify_external=True)
states = poll(None)
t = CLIENT.put(movie(name="<b>Evil & Co</b>.2020.mkv"))
t.download_dir = "/data/<i>"
states = poll(states)
check("the name is escaped", "&lt;b&gt;Evil &amp; Co&lt;/b&gt;" in texts()[0], True)
check("the folder is escaped", "/data/&lt;i&gt;" in texts()[0], True)
check("nothing raw slips through", "<i>" in texts()[0] or "Evil & Co" in texts()[0], False)

fresh(notify_external=True)
states = poll(None)
t = CLIENT.put(movie())
t.download_dir = ""
states = poll(states)
check("a torrent with no folder is still told", count_external(), 1)

for size, shown in ((0, False), (-1, False), (None, False), (1, True), (5 * 1024 ** 3, True)):
	fresh(notify_external=True)
	states = poll(None)
	t = CLIENT.put(movie())
	t.total_size = size
	states = poll(states)
	check(f"an external torrent of size {size!r} tells its size: {shown}", "💾" in texts()[0], shown)

# ---------------------------------------------------------------------------
# 9. THE DEFERRED RENAME OF AN EXTERNAL MAGNET
# ---------------------------------------------------------------------------

bot.deferred_auto_rename = _real_deferred


class MetadataLater:
	"""get_torrent answers without files a few times, then with them"""

	def __init__(self, after, full):
		self.after, self.full, self.asked = after, full, 0

	def __call__(self, torrent_id):
		self.asked += 1
		CLIENT.calls.append(("get_torrent", torrent_id))
		if self.asked <= self.after:
			return magnet(torrent_id=torrent_id)
		CLIENT.torrents[torrent_id] = self.full
		return copy.deepcopy(self.full)


_real_get = FakeClient.get_torrent

for rename_files in (False, True):
	fresh(auto_rename=True, rename_files=rename_files, rename_external=True)
	bot.deferred_auto_rename = _real_deferred
	m = magnet()
	full = series(torrent_id=m.id)
	CLIENT.put(m)
	CLIENT.get_torrent = MetadataLater(3, full)
	_real_deferred(m.id, m.name)
	CLIENT.get_torrent = _real_get.__get__(CLIENT)
	names = texts()
	check(f"[files={rename_files}] the magnet is renamed once its metadata arrives", CLIENT.torrents[m.id].name, SERIES_RENAMED)
	check(f"[files={rename_files}] and that is told", f"{bot.get_text('NOTIFY_AUTO_RENAMED', MAGNET_NAME)}\n{renamed_table(SERIES_RENAMED)}" in names, True)
	check(f"[files={rename_files}] the contents follow the setting", any(c[0] == "rename_file" for c in CLIENT.calls), rename_files)
	check(f"[files={rename_files}] it goes to the configured destination", {(c, th) for _, c, th in NOTIFIED}, {(None, None)})

fresh(auto_rename=True, rename_external=True)
m = CLIENT.put(magnet())
CLIENT.get_torrent = lambda torrent_id: None
_real_deferred(m.id, m.name)
CLIENT.get_torrent = _real_get.__get__(CLIENT)
check("a magnet deleted while waiting is left alone", (NOTIFIED, renames()), ([], []))

fresh(auto_rename=True, rename_external=True)
m = CLIENT.put(magnet())
_real_deferred(m.id, m.name)
check("a magnet whose metadata never arrives is not renamed", renames(), [])
check("and giving up is logged", any("gave up" in w for w in WARNINGS), True)
check("and told: the add promised the rename", texts(), [bot.get_text("NOTIFY_AUTO_RENAME_GAVE_UP", MAGNET_NAME)])
check("it asked as many times as configured",
	len([c for c in CLIENT.calls if c[0] == "get_torrent"]), bot.AUTO_RENAME_WAIT_ATTEMPTS)

fresh(auto_rename=True, rename_external=True)
m = CLIENT.put(magnet())
full = series(torrent_id=m.id)
later = MetadataLater(2, full)


def failing_once(torrent_id):
	if later.asked == 1 and not later.__dict__.setdefault("failed", False):
		later.failed = True
		CLIENT.calls.append(("get_torrent", torrent_id))
		raise TorrentClientError("timeout")
	return later(torrent_id)


CLIENT.get_torrent = failing_once
_real_deferred(m.id, m.name)
CLIENT.get_torrent = _real_get.__get__(CLIENT)
check("a manager failing once while waiting is asked again, and the magnet renamed", CLIENT.torrents[m.id].name, SERIES_RENAMED)

fresh(auto_rename=True, rename_external=True)
m = CLIENT.put(magnet())
CLIENT.get_torrent = MetadataLater(1, series(torrent_id=m.id))
CLIENT.fail_rename = TorrentClientError("disk busy")
_real_deferred(m.id, m.name)
CLIENT.get_torrent = _real_get.__get__(CLIENT)
CLIENT.fail_rename = None
check("a rename the manager fails is told, with a way to do it by hand",
	texts(), [bot.get_text("NOTIFY_AUTO_RENAME_FAILED", MAGNET_NAME, "disk busy")])

# The whole chain: the monitor finds a magnet and the real deferred rename finishes it
fresh(notify_external=True, auto_rename=True, rename_external=True)
bot.deferred_auto_rename = _real_deferred
states = poll(None)
m = CLIENT.put(magnet())
full = movie(name=MAGNET_NAME, torrent_id=m.id)
CLIENT.get_torrent = MetadataLater(2, full)
states = poll(states)
check("monitor and deferred rename together: the poll does not wait for the metadata", len(PENDING), 1)
flush()
CLIENT.get_torrent = _real_get.__get__(CLIENT)
check("monitor and deferred rename together: told as added", count_external(), 1)
check("monitor and deferred rename together: renamed in the end", CLIENT.torrents[m.id].name, MAGNET_RENAMED)
check("monitor and deferred rename together: the rename told after the add",
	[external_header(m) in texts()[0], texts()[-1]], [True, f"{bot.get_text('NOTIFY_AUTO_RENAMED', MAGNET_NAME)}\n{renamed_table(MAGNET_RENAMED)}"])

# ---------------------------------------------------------------------------
# 10. REPLACE: a finished download takes the name of the one it supersedes
# ---------------------------------------------------------------------------

def finish(torrent, states):
	"""The torrent completes between this poll and the previous one"""
	torrent.progress = 100.0
	torrent.files = [(p, s, True) for p, s, _ in torrent.files]
	return poll(states)


def buttons(markup):
	return [b.callback_data for row in markup.keyboard for b in row] if markup else []


def removals():
	return [c for c in CLIENT.calls if c[0] == "remove_torrents"]


def replaced_text(olds):
	"""What tells a replacement done: where each deleted torrent was and its
	size, the name being the one the new torrent takes"""
	return "\n".join(bot.get_text("REPLACED", old.download_dir, bot.sizeof_fmt(old.total_size)) for old in olds)


def stays_text(new, name=None):
	"""The end of what a confirmed replacement asks: the torrent that stays,
	with the name it will have, or keeping its own"""
	rows = bot.where_rows(new.download_dir, new.total_size) + ([[bot.get_text("REPLACE_NEW_NAME"), f"<b>{bot.html.escape(name)}</b>"]] if name else [])
	return f"{bot.get_text('REPLACE_STAYS' if name else 'REPLACE_STAYS_NAMED')}\n<b>{bot.html.escape(new.name)}</b>\n{bot.rich_text.table(rows)}"


def completed_replacing_text(old):
	"""The completion notice of movie(), which has replaced old"""
	return f"{completed_text(MOVIE_NAME, renamed=MOVIE_RENAMED)}\n\n{replaced_text(old)}"


def offer_text(name, suggested):
	return f"{completed_text(name)}\n{bot.get_text('REPLACE_OFFER', bot.html.escape(suggested))}"


def named_offer_text(name, olds):
	"""The offer of a replacement whose old copy is called something else"""
	return f"{completed_text(name)}\n{bot.get_text('REPLACE_OFFER_NAMED', bot.names_text(olds))}"


def old_copy(name=MOVIE_RENAMED, directory="/media/old"):
	"""The torrent already in the manager with the name the new one should take"""
	old = movie(name=name, progress=100.0)
	old.download_dir = directory
	return CLIENT.put(old)


# Offered: the completion notice carries the button, nothing is deleted
fresh(auto_rename=True)
old = old_copy()
new = CLIENT.put(movie())
states = finish(new, poll(None))
check("a download that can replace another is offered to", texts(), [offer_text(new.name, MOVIE_RENAMED)])
check("with the buttons to replace it or not", buttons(MARKUPS[0]), [f"replace|{new.id}", f"replaceSkip|{new.id}"])
check("side by side", [len(row) for row in MARKUPS[0].keyboard], [2])
check("the button fits in callback_data", all(len(b.encode()) <= bot.MAX_CALLBACK_DATA_BYTES for b in buttons(MARKUPS[0])), True)
check("offering deletes nothing", removals(), [])
check("offering renames nothing", renames(), [])
states = poll(states)
check("it is offered only once", len(NOTIFIED), 1)

# The offer does not depend on the automatic rename: the name is still taken
fresh()
old = old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("without automatic rename it is offered too", texts(), [offer_text(new.name, MOVIE_RENAMED)])

# Automatic: deleted with its data, renamed, and told
for notify_completed in (True, False):
	label = f"[notify={notify_completed}]"
	fresh(auto_rename=True, auto_replace=True, notify_completed=notify_completed)
	old = old_copy()
	new = CLIENT.put(movie())
	finish(new, poll(None))
	check(f"{label} the previous one is deleted with its data", removals(), [("remove_torrents", [old.id], True)])
	check(f"{label} the new one takes the name", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
	check(f"{label} only the new one is left", list(CLIENT.torrents), [new.id])
	check(f"{label} it is always told, data was deleted",
		texts(), [completed_replacing_text([old])])
	check(f"{label} with no button", MARKUPS, [None])

# Capitals do not tell two names apart: "El Lobo de..." is "El lobo de..."
OTHER_CASE = MOVIE_RENAMED.swapcase()
fresh(auto_rename=True)
old = old_copy(name=OTHER_CASE)
new = CLIENT.put(movie())
finish(new, poll(None))
check("a name that differs only in its capitals is offered to replace too", (texts(), removals(), renames()),
	([offer_text(new.name, MOVIE_RENAMED)], [], []))
fresh(auto_rename=True, auto_replace=True)
old = old_copy(name=OTHER_CASE)
new = CLIENT.put(movie())
finish(new, poll(None))
check("and replaced when it is automatic, the new one with its own capitals",
	(removals(), CLIENT.torrents[new.id].name, list(CLIENT.torrents)), ([("remove_torrents", [old.id], True)], MOVIE_RENAMED, [new.id]))
fresh(notify_external=False, auto_rename=True, rename_external=True)
CLIENT.put(movie(name=OTHER_CASE, progress=100.0))
states = poll(None)
t = CLIENT.put(movie())
states = poll(states)
check("the automatic rename does not take a name another has in other capitals",
	(CLIENT.torrents[t.id].name, bot.get_text("REPLACE_HINT_ASK", bot.html.escape(MOVIE_RENAMED)) in "".join(texts())), (MOVIE_NAME, True))
check("nor do accents written in another way make a name new",
	bot.name_key("Am\u00e9lie") == bot.name_key("AME\u0301LIE"), True)

# The automatic setting depends on the automatic rename
fresh(auto_rename=False, auto_replace=True)
old = old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("without the automatic rename it only offers", (texts(), removals()), ([offer_text(new.name, MOVIE_RENAMED)], []))

# Nothing told and nothing done with the notice and the automatic one off
fresh(notify_completed=False)
old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("with everything off nothing is told", NOTIFIED, [])
check("nor done", (removals(), renames()), ([], []))

# Never with a manager that cannot rename
fresh(auto_rename=True, auto_replace=True, supports_rename=False)
old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("a manager that cannot rename only tells the completion", texts(), [completed_text(new.name)])
check("and deletes nothing", removals(), [])
FakeClient.supports_rename = True

# Never a torrent sharing files with it: its data is this download's data
fresh(auto_rename=True, auto_replace=True)
new = CLIENT.put(movie())
twin = movie(name=MOVIE_RENAMED, progress=100.0)
twin.files = list(new.files)
CLIENT.put(twin)
finish(new, poll(None))
check("a torrent sharing the files is never replaced", removals(), [])
check("and it is not offered", texts(), [completed_text(new.name)])
# The same file name in another folder is another file
fresh(auto_rename=True)
old = movie(name=MOVIE_RENAMED, progress=100.0)
old.files = [(MOVIE_NAME, 1000, True)]
old.download_dir = "/media/old"
CLIENT.put(old)
new = CLIENT.put(movie())
finish(new, poll(None))
check("the same file name in another folder can be replaced", texts(), [offer_text(new.name, MOVIE_RENAMED)])
# Nor one whose files are still unknown (a magnet without metadata)
fresh(auto_rename=True, auto_replace=True)
pending = magnet(name=MOVIE_RENAMED)
CLIENT.put(pending)
new = CLIENT.put(movie())
finish(new, poll(None))
check("a magnet without metadata is never replaced", (removals(), texts()), ([], [completed_text(new.name)]))

# Every torrent with the name goes
fresh(auto_rename=True, auto_replace=True)
first = old_copy(directory="/media/a")
second = old_copy(directory="/media/b")
new = CLIENT.put(movie())
finish(new, poll(None))
check("every torrent with the name is replaced", removals(), [("remove_torrents", sorted([first.id, second.id]), True)])
check("and told", texts(), [completed_replacing_text([first, second])])

# The manager deletes in the background: the rename waits and retries
fresh(auto_rename=True, auto_replace=True)
CLIENT.linger = 3
CLIENT.fail_rename_times = 2
old = old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("the rename waits for the deletion and retries", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
check("three attempts were needed", len([c for c in renames() if c[0] == "rename_torrent"]), 3)
check("and it is told as done", texts(), [completed_replacing_text([old])])

# A rename that never works is told, the deletion already happened
fresh(auto_rename=True, auto_replace=True)
CLIENT.fail_rename = TorrentClientError("Permission denied")
old = old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("a rename that never works gives up", len([c for c in renames() if c[0] == "rename_torrent"]), bot.REPLACE_WAIT_ATTEMPTS)
check("and tells the half done replace", texts(), [f"{completed_text(new.name)}\n\n{replaced_text([old])}\n"
	+ bot.get_text("REPLACED_NOT_RENAMED", MOVIE_RENAMED, "Permission denied")])
check("the new one keeps its name", CLIENT.torrents[new.id].name, MOVIE_NAME)

# A deletion that fails touches nothing else
fresh(auto_rename=True, auto_replace=True)
CLIENT.fail_remove = TorrentClientError("Manager busy")
old = old_copy()
new = CLIENT.put(movie())
finish(new, poll(None))
check("a failed deletion renames nothing", renames(), [])
check("and is told", texts(), [f"{completed_text(new.name)}\n\n{bot.get_text('REPLACE_FAILED', 'Manager busy')}"])
check("both are still there", sorted(CLIENT.torrents), sorted([old.id, new.id]))

# A folder torrent: its contents are renamed too when the rename includes them
for rename_files in (False, True):
	label = f"[files={rename_files}]"
	fresh(auto_rename=True, rename_files=rename_files, auto_replace=True)
	old = series(name=SERIES_RENAMED, progress=100.0)
	old.files = [(f"{SERIES_RENAMED}/2x01 - Show Name - 1080p.mkv", 400, True)]
	CLIENT.put(old)
	new = CLIENT.put(series())
	finish(new, poll(None))
	check(f"{label} a folder torrent replaces the previous one", removals(), [("remove_torrents", [old.id], True)])
	check(f"{label} and takes its name", CLIENT.torrents[new.id].name, SERIES_RENAMED)
	files = sorted(p for p, _, _ in CLIENT.torrents[new.id].files)
	check(f"{label} its files follow the rename setting", f"{SERIES_RENAMED}/2x01 - Show Name - 1080p.mkv" in files, rename_files)
	if rename_files:
		kinds = [c[0] for c in renames()]
		check(f"{label} the contents go before the torrent", kinds.index("rename_torrent"), len(kinds) - 1)

# The same film under another name: a library renamed by a media manager (or a
# name written with another quality, as the template does) carries no "1080p".
# Such a copy is offered, never replaced on its own, even with the automatic
# replacement on: two editions of the same film share a title and a year
def confirm(markup):
	"""Pressing the button that confirms the replacement shown"""
	ok = [b for b in buttons(markup) if b.startswith("replaceOk|")][0]
	EDITS.clear()
	bot.dispatch_callback(1, 100, 1, ok)
	return EDITS[-1]


fresh(auto_rename=True, auto_replace=True)
old = old_copy(name="Some Movie (2030) - mHD.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("a copy named with another quality is offered to", texts(), [named_offer_text(MOVIE_NAME, [old.name])])
check("and is not replaced on its own", (removals(), CLIENT.torrents[new.id].name), ([], MOVIE_NAME))
check("with the buttons to replace it or not", buttons(MARKUPS[0]), [f"replace|{new.id}", f"replaceSkip|{new.id}"])
EDITS.clear()
bot.dispatch_callback(1, 100, 1, bot.build_call("replace", new.id))
text, markup = EDITS[-1]
check("its confirmation names the copy it would delete", bot.html.escape(old.name) in text and old.download_dir in text, True)
check("asking deletes nothing yet", removals(), [])
text, markup = confirm(markup)
check("confirming deletes it with its data", removals(), [("remove_torrents", [old.id], True)])
check("the new one takes the suggested name", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
check("and the notice names the copy that went, since its name said something else", text,
	f"{completed_text(MOVIE_NAME, renamed=MOVIE_RENAMED)}\n\n"
	+ bot.get_text("REPLACED_NAMED", bot.html.escape(old.name), bot.html.escape(old.download_dir), bot.sizeof_fmt(old.total_size)))

# The same film is not the same year, nor the same name with another resolution,
# nor the same film when not even the year can be read
fresh(auto_rename=True, auto_replace=True)
old_copy(name="Some Movie (2029) - 1080p.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("another year is another film", (removals(), texts()), ([], [completed_text(new.name)]))
fresh(auto_rename=True, auto_replace=True)
old_copy(name="Some Movie (2030) - 2160p.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("a better copy under another name is not given up for a worse one", (removals(), texts()), ([], [completed_text(new.name)]))
fresh(auto_rename=True, auto_replace=True)
old_copy(name="Some Movie (2030) - 720p.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("a worse one under another name is offered to", texts(), [named_offer_text(MOVIE_NAME, ["Some Movie (2030) - 720p.mkv"])])
check("still not replaced on its own", removals(), [])
fresh(auto_rename=True, auto_replace=True)
old_copy(name="Some Movie - mHD.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("a film with no year in its name is not paired by what it is", (removals(), texts()), ([], [completed_text(new.name)]))

# What a series is told apart by: its title, its season and, when it is one, its episode
check("a film name and a series name are never the same thing", bot.replace_key("Some Movie (2030)") != bot.replace_key(SERIES_NAME), True)
check("a series keeps its title and its season, not the year the library gave it",
	bot.replace_key("Show Name S02 (2030)") == bot.replace_key(SERIES_NAME), True)
check("another season is another series", bot.replace_key("Show Name S02 (2030)") != bot.replace_key("Show.Name.S01.1080p.WEB-DL"), True)
check("an episode is told apart by its number", bot.replace_key("Show.Name.S02E01.1080p.WEB-DL") != bot.replace_key("Show.Name.S02E02.1080p.WEB-DL"), True)
check("the same episode of another season is another episode",
	bot.replace_key("Show.Name.S02E01.1080p.WEB-DL") != bot.replace_key("Show.Name.S01E01.1080p.WEB-DL"), True)
check("and a season pack is not one of its episodes",
	bot.replace_key(SERIES_NAME) != bot.replace_key("Show.Name.S02E01.1080p.WEB-DL"), True)
check("a number written with a leading zero is the same episode",
	bot.replace_key("Show.Name.S02E01.1080p.WEB-DL") == bot.replace_key("Show.Name.S02E1.1080p.WEB-DL"), True)

fresh(auto_rename=True, auto_replace=True)
old = series(name="Show.Name.S02E01.1080p.WEB-DL", progress=100.0)
old.files = [("Show.Name.S02E01.1080p.WEB-DL/Show.Name.S02E01.1080p.mkv", 400, True)]
CLIENT.put(old)
new = CLIENT.put(series(name="Show.Name.S02E02.1080p.WEB-DL"))
new.files = [("Show.Name.S02E02.1080p.WEB-DL/Show.Name.S02E02.1080p.mkv", 400, False)]
CLIENT.put(new)
finish(new, poll(None))
check("another episode of the same season never replaces the one before it", (removals(), texts()), ([], [completed_text(new.name)]))

# A series held under the name a media manager gave it: offered, not replaced
fresh(auto_rename=True, auto_replace=True)
old = series(name="Show Name S02 (2030)", progress=100.0)
CLIENT.put(old)
new = CLIENT.put(series())
finish(new, poll(None))
check("the season pack is offered the one named after its library", texts(), [named_offer_text(SERIES_NAME, [old.name])])
check("and is not replaced on its own either", removals(), [])
EDITS.clear()
bot.dispatch_callback(1, 100, 1, bot.build_call("replace", new.id))
text, markup = EDITS[-1]
text, markup = confirm(markup)
check("confirming replaces the pack named after its library", removals(), [("remove_torrents", [old.id], True)])
check("and it takes the suggested name", CLIENT.torrents[new.id].name, SERIES_RENAMED)

# A torrent already renamed when it was added, and how good a copy is
fresh(auto_rename=True, auto_replace=True)
old = old_copy(name="Some Movie (2030) - mHD.mkv")
new = CLIENT.put(movie(name=MOVIE_RENAMED))
finish(new, poll(None))
check("a torrent the bot already renamed still offers the copy under another name", texts(),
	[named_offer_text(MOVIE_RENAMED, [old.name])])
check("and deletes nothing on its own", removals(), [])

check("a 2160p BDRemux is still a 2160p", bot.resolution_range("Some Movie (2030) - 2160p BDRemux.mkv"), (2160, 2160))
check("8K is above 4K", bot.resolution_range("Some Movie (2030) - 8K.mkv") > bot.resolution_range("Some Movie (2030) - 2160p.mkv"), True)
check("a 1080p Remux states 1080p", bot.resolution_range("Some Movie (2030) - 1080p Remux.mkv"), (1080, 1080))
fresh(auto_rename=True, auto_replace=True)
old_copy(name="Some Movie (2030) - 2160p BDRemux.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("a 2160p BDRemux is not given up for a 1080p", (removals(), texts()), ([], [completed_text(new.name)]))

check("two series of one title far apart in years are two series",
	bot.same_series_year("Show.Name.2005.S01E01.1080p.WEB-DL", "Show Name (1963) - S01E01 - 1080p"), False)
check("the year a library puts on a season is not another series",
	bot.same_series_year("Loki 2021 S02 1080p MAX WEB-DL", "Loki S02 (2023)"), True)
fresh(auto_rename=True, auto_replace=True)
old = series(name="Show Name (1963) - S01E01 - 1080p", progress=100.0)
old.files = [("Show Name (1963) - S01E01 - 1080p/Show.Name.S01E01.1080p.mkv", 400, True)]
CLIENT.put(old)
new = series(name="Show.Name.2005.S01E01.1080p.WEB-DL")
new.files = [("Show.Name.2005.S01E01.1080p.WEB-DL/Show.Name.2005.S01E01.1080p.mkv", 400, False)]
CLIENT.put(new)
finish(new, poll(None))
check("an episode is not offered the namesake series of another year", (removals(), texts()), ([], [completed_text(new.name)]))

check("a special is a season like any other", bot.replace_key("Show.Name.S00E01.1080p.WEB-DL"), ("series", "show name", 0, "01"))
check("and pairs with the one the library named", bot.replace_key("Show.Name.S00E01.1080p.WEB-DL") == bot.replace_key("Show Name (2030) - S00E01 - 1080p.mkv"), True)
check("no copies at all is not a replacement by name", bot.replace_by_name([], MOVIE_RENAMED), False)

# The copy with the exact name goes away between looking for it and deleting it
fresh(auto_rename=True, auto_replace=True)
exact = old_copy(name=MOVIE_RENAMED)
other = old_copy(name="Some Movie (2030) - mHD.mkv")
new = CLIENT.put(movie())
seen = {}
real_previous = bot.replace_previous
def spy(torrent_id, rows, only=None):
	seen["only"] = only
	return real_previous(torrent_id, rows, only=only)
bot.replace_previous = spy
finish(new, poll(None))
bot.replace_previous = real_previous
check("the automatic replacement is told which copies it compared", seen.get("only"), [str(exact.id)])
check("so it deletes that one and the other stays", (removals(), other.id in CLIENT.torrents),
	([("remove_torrents", [exact.id], True)], True))

fresh(auto_rename=True, auto_replace=True)
exact = old_copy(name=MOVIE_RENAMED)
other = old_copy(name="Some Movie (2030) - mHD.mkv")
new = CLIENT.put(movie())
suggested, previous = bot.replace_targets(CLIENT.torrents[new.id])
check("before the race the exact copy is the one to replace", [t.name for t in previous], [exact.name])
CLIENT.torrents.pop(exact.id)
bot.replace_previous(new.id, [], only=[str(t.id) for t in previous])
check("a copy that only shares what it is does not take the place of one that is gone", removals(), [])
check("and it is still there", other.id in CLIENT.torrents, True)


# --- What is not the same thing, however alike the parser reads it ---
def pairs(new_name, old_name, old_files=None, new_files=None, progress=100.0, **settings):
	"""The story of new_name finishing with old_name in the manager, in another
	folder: the names it offers to replace, checking nothing goes on its own"""
	fresh(**dict(dict(auto_rename=True, auto_replace=True), **settings))
	old = movie(name=old_name, progress=progress)
	old.download_dir = "/media/old"
	if old_files:
		old.files = [(f"{old_name}/{path}", 400, True) for path in old_files]
	CLIENT.put(old)
	new = movie(name=new_name)
	if new_files:
		new.files = [(f"{new_name}/{path}", 400, False) for path in new_files]
	CLIENT.put(new)
	finish(new, poll(None))
	check(f"nothing is deleted on its own: {new_name} / {old_name}", removals(), [])
	if texts() == [named_offer_text(new_name, [old_name])]:
		return True
	check(f"without an offer it is a plain notice: {new_name} / {old_name}", texts(), [completed_text(new_name)])
	return False


for name in (MOVIE_RENAMED, "Show.S04.Vol.1.1080p.NF.WEB-DL", MOVIE_NAME):
	check(f"the same release in another folder is no older copy: {name}", pairs(name, name), False)

for new_name, old_name in (
		("Show.S04.Vol.2.1080p.NF.WEB-DL", "Show.S04.Vol.1.1080p.NF.WEB-DL"),
		("Show.S01E05.Part.2.1080p.mkv", "Show.S01E05.Part.1.720p.mkv"),
		("Movie.2000.CD2.DVDRip.avi", "Movie.2000.CD1.DVDRip.avi"),
		("The.Late.Show.2024.01.15.1080p.mkv", "The.Late.Show.2024.01.16.1080p.mkv"),
		("Formula.1.2024.Monaco.Grand.Prix.1080p.mkv", "Formula.1.2024.Spain.Grand.Prix.1080p.mkv"),
		("Some.Movie.2030.1080p.BluRay.mkv", "Some Movie (2030) Extras 1080p.mkv"),
		("Кин.2.2018.1080p.mkv", "Война 2 2018 720p.mkv")):
	check(f"{old_name} is not an older {new_name}", pairs(new_name, old_name), False)
check("a title in another alphabet still pairs with itself", pairs("Кин.2.2018.1080p.mkv", "Кин 2 (2018) - 720p.mkv"), True)
check("the soundtrack of a film is not a copy of it", pairs(MOVIE_NAME, "Some Movie (2030) FLAC", ["01.flac", "02.flac"]), False)
check("nor is a copy still downloading", pairs(MOVIE_NAME, "Some Movie (2030) - 720p.mkv", progress=40.0), False)
check("what a media manager writes of its own does not hide the film",
	[pairs(MOVIE_NAME, f"Some Movie (2030) {tag} - 720p.mkv") for tag in ("{imdb-tt1375666}", "[tmdbid-27205]")], [True, True])

# --- How good each copy is ---
for name, expected in (("Movie.2020.4K.Remastered.1080p.BluRay.mkv", (1080, 1080)), ("Movie.2020.UHD.BluRay.1080p.mkv", (1080, 1080)),
		("Movie.2020.4K.Remastered.BluRay.mkv", None), ("Movie.2020.UHD.BluRay.mkv", (2160, 2160)), ("Movie (2020) - 4K.mkv", (2160, 2160)),
		("Movie (2020) - BDRemux.mkv", (1080, 2160)), ("Movie 2020 UHDRemux.mkv", (2160, 2160)), ("Movie 2020 3840x2160.mkv", (2160, 2160)),
		("Movie 2020 1920x800.mkv", (1080, 1080)), ("Movie 2020 1440p.mkv", (1440, 1440)), ("Movie 2020 m1080p.mkv", (1080, 1080)),
		("Movie (2020) - mHD.mkv", None), ("Movie (2020).mkv", None), (None, None)):
	check(f"the resolution of {name}", bot.resolution_range(name), expected)
for new_name, old_name, expected in (
		("Some.Movie.2030.4K.Remastered.1080p.mkv", "Some Movie (2030) - 2160p.mkv", False),
		("Some.Movie.2030.720p.WEB.mkv", "Some Movie (2030) - BDRemux.mkv", False),
		("Some Movie (2030) - BDRemux.mkv", "Some Movie (2030) - 720p.mkv", True),
		(MOVIE_NAME, "Some Movie 2030 3840x2160.mkv", False), (MOVIE_NAME, "Some Movie 2030 1440p.mkv", False)):
	check(f"{new_name} is offered to replace {old_name}", pairs(new_name, old_name), expected)
check("a library that does not write the resolution is told by its files",
	[pairs("Loki.2021.S02.1080p.WEB-DL", "Loki S02 (2023)", [f"Loki - S02E01 - {height}.mkv"], ["Loki.S02E01.1080p.mkv"])
		for height in ("2160p", "720p")], [False, True])

# --- The names the default templates of a series give, the season in front ---
for raw, library in (("Loki.2021.S02.1080p.WEB-DL", "Loki S02 (2023)"), ("Loki.2021.S02E03.1080p.WEB-DL", "Loki (2021) - S02E03 - 720p")):
	renamed = bot.parse_name(raw)
	check(f"{renamed} is what {raw} is", bot.replace_key(renamed), bot.replace_key(raw))
	check(f"renamed on being added, it is still offered: {renamed}", pairs(renamed, library, ["a.mkv"], ["a.mkv"]), True)
	check("and so is the copy that was", pairs(raw.replace("1080p", "2160p"), renamed, ["a.mkv"], ["a.mkv"]), True)

# --- Telling it ---
fresh(auto_rename=True, auto_replace=True, notify_completed=False)
old_copy(name="Some Movie (2030) - 720p.mkv")
new = CLIENT.put(movie())
finish(new, poll(None))
check("with the completion notice off there is no offer either", (texts(), removals()), ([], []))

fresh(auto_rename=True)
old = old_copy(name="Some Movie (2030) - 720p.mkv")
new = CLIENT.put(movie(name=MOVIE_RENAMED))
finish(new, poll(None))
EDITS.clear()
bot.dispatch_callback(1, 100, 1, bot.build_call("replace", new.id))
text, markup = EDITS[-1]
check("one that has its name already is not said to change it", text.endswith(stays_text(new)), True)
text, markup = confirm(markup)
check("nor renamed", (removals(), renames()), ([("remove_torrents", [old.id], True)], []))
check("nor told so", bot.get_text("ADD_AUTO_RENAMED") in text, False)

fresh(auto_rename=True)
nameless = old_copy(name="x")
nameless.name = None
new = CLIENT.put(movie())
finish(new, poll(None))
check("a torrent with no name does not take the notice away", texts(), [completed_text(new.name)])

fresh(auto_rename=True)
olds = [old_copy(name=f"Some Movie (2030) - {height}.mkv") for height in ("720p", "480p", "mHD")]
new = CLIENT.put(movie())
finish(new, poll(None))
check("several copies are told in one line", texts(), [f"{completed_text(new.name)}\n" + bot.get_text("REPLACE_OFFER_NAMED", bot.names_text([t.name for t in olds]))])


# The add tells what will happen once it finishes
for auto_replace, notify_completed, expected in ((False, True, "REPLACE_HINT_ASK"), (True, True, "REPLACE_HINT_AUTO"),
												(True, False, "REPLACE_HINT_AUTO"), (False, False, None)):
	label = f"[replace={auto_replace} notify={notify_completed}]"
	fresh(auto_rename=True, auto_replace=auto_replace, notify_completed=notify_completed)
	old_copy()
	_, lines = bot.auto_rename_lines(CLIENT.put(movie()))
	check(f"{label} the add tells in one line what will happen when it finishes, or that it keeps its name", lines,
		[bot.get_text(expected or "ADD_AUTO_RENAME_DUPLICATE", MOVIE_RENAMED)])
	check(f"{label} which is no warning", "⚠️" in "".join(lines), False)

# The buttons under the notice
def press(*parts):
	return press_call(bot.build_call(*parts))


def press_call(call):
	EDITS.clear()
	bot.dispatch_callback(1, 100, 1, call)
	return EDITS[-1] if EDITS else (None, None)


fresh(auto_rename=True)
old = old_copy()
new = CLIENT.put(movie())
text, markup = press("replace", new.id)
check("the confirmation names what is deleted", bot.html.escape(old.name) in text and old.download_dir in text, True)
check("and where each one is and how big, to compare them", [bot.with_table(f"<b>{bot.html.escape(t.name)}</b>", bot.where_rows(t.download_dir, t.total_size)).rsplit("\n", 1)[0] in text for t in (old, new)], [True, True])
check("and the name the new one takes", text.endswith(stays_text(new, MOVIE_RENAMED)), True)
check("that it will be now is said of the one deleted, before the one that stays",
	text.index(old.download_dir) < text.index(bot.get_text("REPLACE_PICK_WHEN_NOW")) < text.index(bot.get_text("REPLACE_STAYS")), True)
check("it confirms or goes back", [buttons(markup)[0][:len("replaceOk|r")], buttons(markup)[1]], ["replaceOk|r", f"replaceNo|{new.id}"])
check("in green only the one that confirms", [b.style for row in markup.keyboard for b in row], ["success", None, None])
ok_call = buttons(markup)[0]
check("the confirmation buttons fit in callback_data", all(len(b.encode()) <= bot.MAX_CALLBACK_DATA_BYTES for b in buttons(markup)), True)
check("asking deletes nothing", removals(), [])
text, markup = press("replaceNo", new.id)
check("going back shows the notice again", (text, buttons(markup)),
	(offer_text(new.name, MOVIE_RENAMED), [f"replace|{new.id}", f"replaceSkip|{new.id}"]))
text, markup = press_call(ok_call)
check("confirming deletes the previous one with its data", removals(), [("remove_torrents", [old.id], True)])
check("and renames the new one", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
check("the notice tells it", text, completed_replacing_text([old]))
check("with no buttons left", markup, None)
text, _ = press("replace", new.id)
check("pressing again finds nothing to replace", bot.get_text("REPLACE_NOTHING") in text, True)
text, _ = press_call(ok_call)
check("confirming again deletes nothing else", len(removals()), 1)
check("and says so", bot.get_text("REPLACE_NOTHING") in text, True)
text, _ = press("replace", "f" * 40)
check("a torrent that is gone", text, bot.get_text("TORRENT_NOT_FOUND"))
text, _ = press("replaceOk", "f" * 40)
check("is never replaced", (text, len(removals())), (bot.get_text("TORRENT_NOT_FOUND"), 1))
# Not replacing leaves a plain completion notice with no buttons, and both torrents
fresh()
old = old_copy()
new = CLIENT.put(movie())
text, markup = press("replaceSkip", new.id)
check("not replacing leaves the plain completion notice", (text, markup), (completed_text(new.name), None))
check("and touches nothing", (removals(), renames(), sorted(CLIENT.torrents)), ([], [], sorted([old.id, new.id])))
text, markup = press("replace", new.id)
check("pressed again later it still offers to replace", [buttons(markup)[0][:len("replaceOk|r")], buttons(markup)[1]],
	["replaceOk|r", f"replaceNo|{new.id}"])
# The torrent is gone: the name in the notice is kept
del CLIENT.torrents[new.id]
EDITS.clear()
bot.dispatch_callback(1, 100, 1, bot.build_call("replaceSkip", new.id), message_html=offer_text(MOVIE_NAME, MOVIE_RENAMED))
check("a torrent gone keeps its name in the notice, and where it was", EDITS[-1], (completed_text(MOVIE_NAME), None))
EDITS.clear()
bot.dispatch_callback(1, 100, 1, bot.build_call("replaceSkip", new.id), message_html=f"✅ <b>Done</b>\n🧲 <b>{MOVIE_NAME}</b>\n♻️ offer")
check("and in a notice of before, which did not tell where", EDITS[-1], (f"✅ <b>Done</b>\n🧲 <b>{MOVIE_NAME}</b>", None))
bot.dispatch_callback(1, 100, 1, bot.build_call("replaceSkip", new.id), message_html=f"✅ <b>Done</b>\n🧲 <b>{MOVIE_NAME}</b>\n📂 <code>/x</code> · 💾 1B\n♻️ offer")
check("nor in one that told it in a line", EDITS[-1], (f"✅ <b>Done</b>\n🧲 <b>{MOVIE_NAME}</b>\n📂 <code>/x</code> · 💾 1B", None))
bot.dispatch_callback(1, 100, 1, bot.build_call("replaceSkip", new.id), message_html=rich_fake.read_back(offer_text(MOVIE_NAME, MOVIE_RENAMED)))
check("and as Telegram hands it over", EDITS[-1], (rich_fake.read_back(completed_text(MOVIE_NAME)), None))
# The previous one went away in between: confirming does nothing
fresh()
old = old_copy()
new = CLIENT.put(movie())
_, markup = press("replace", new.id)
del CLIENT.torrents[old.id]
text, _ = press_call(buttons(markup)[0])
check("a previous one deleted meanwhile is not deleted again", (removals(), renames()), ([], []))
# The confirmation deletes what it listed, never what has turned up since
fresh()
old = old_copy()
new = CLIENT.put(movie())
_, markup = press("replace", new.id)
newer_old = old_copy(directory="/media/older")
text, _ = press_call(buttons(markup)[0])
check("a confirmation only deletes the torrents it listed", removals(), [("remove_torrents", [old.id], True)])
check("and leaves the one that turned up after it", newer_old.id in CLIENT.torrents, True)
# A confirm button from before the confirmation kept what it listed only asks again
fresh()
old = old_copy()
new = CLIENT.put(movie())
text, markup = press("replaceOk", new.id)
check("an old confirm button deletes nothing", removals(), [])
check("and shows the confirmation again, listed now", buttons(markup)[0][:len("replaceOk|r")], "replaceOk|r")
text, _ = press("replaceOk", "r000000")
check("an expired confirmation says so and deletes nothing", (text, removals()), (bot.get_text("REPLACE_EXPIRED"), []))
# A torrent that shares the files is not offered from the button either
fresh()
new = CLIENT.put(movie())
twin = movie(name=MOVIE_RENAMED, progress=100.0)
twin.files = list(new.files)
CLIENT.put(twin)
text, _ = press("replaceOk", new.id)
check("the button never replaces a torrent sharing the files", (removals(), bot.get_text("REPLACE_NOTHING") in text), ([], True))

# ---------------------------------------------------------------------------
# 10b. SCHEDULED REPLACEMENTS: the old one goes once it has seeded long enough
# ---------------------------------------------------------------------------

DAY = bot.pending_replaces.DAY
RENDERED = []  # Torrent screens asked for: (torrent id, filter, page)
_real_render_detail = bot.render_detail
bot.render_detail = lambda chat_id, message_id, torrent_id, filter_key, page, thread_id=None: RENDERED.append((torrent_id, filter_key, page))


def seeded_old(days, name=MOVIE_RENAMED, directory="/media/old", status=TorrentStatus.SEEDING):
	"""The torrent to replace, having seeded for that many days"""
	old = old_copy(name=name, directory=directory)
	old.status, old.seeding_time = status, int(days * DAY)
	return old


def minimum(days):
	bot_settings.set("replace_min_seed_days", days)


def when_in(days_left, of=7):
	return bot.get_text("REPLACE_WHEN_IN_WHY", bot.get_text("REPLACE_WHEN_IN", bot.format_eta(int(days_left * DAY))), bot.days_text(of))


def scheduled_text(names, when, stalled=False):
	hint = bot.get_text("REPLACE_SCHEDULED_HINT_STALLED" if stalled else "REPLACE_SCHEDULED_HINT")
	return f"{bot.get_text('REPLACE_SCHEDULED', bot.names_text(names), when)}\n{hint}"


def replacing_text(key, name, told, renamed):
	"""A replacement done, told under another title with the same table as the completion notice"""
	name = bot.html.escape(name)
	return completed_text(name, renamed=renamed).replace(bot.get_text("NOTIFY_COMPLETED", name), bot.get_text(key, name)) + f"\n{told}"


def due_text(name, told, renamed=None):
	return replacing_text("REPLACE_DUE", name, told, renamed)


def by_hand_text(name, told, renamed=None):
	return replacing_text("REPLACED_BY_HAND", name, told, renamed)


def kept_text(old):
	return bot.get_text("REPLACED_NAMED", bot.html.escape(old.name), old.download_dir, bot.sizeof_fmt(old.total_size))


def pending(torrent):
	return bot.pending_replaces.get(torrent.id)


# Automatic, with a minimum the old one has not seeded: written down, done when it has
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(2)
new = CLIENT.put(movie())
states = finish(new, poll(None))
check("an old one that has not seeded the minimum is not deleted", (removals(), renames()), ([], []))
check("the completion tells when it will be", texts(), [f"{completed_text(new.name)}\n\n{scheduled_text([old.name], when_in(5))}"])
check("and it is written down, with the name the new one takes", (pending(new)["old"], pending(new)["name"]), ([old.id], MOVIE_RENAMED))
bot.pending_replaces.reset_for_tests()
check("a restart of the bot does not lose it", pending(new)["old"], [old.id])
states = poll(states)
check("nothing happens while it waits", (len(NOTIFIED), removals()), (1, []))
CLIENT.torrents[old.id].seeding_time = 7 * DAY - 60
states = poll(states)
check("not a minute before", removals(), [])
CLIENT.torrents[old.id].seeding_time = 7 * DAY
states = poll(states)
check("once it has seeded the minimum it is deleted with its data", removals(), [("remove_torrents", [old.id], True)])
check("the new one takes the name", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
check("and it is told", texts()[1:], [due_text(MOVIE_NAME, replaced_text([old]), MOVIE_RENAMED)])
check("nothing is left written down", bot.pending_replaces.entries(), {})
states = poll(states)
check("it is done only once", (len(NOTIFIED), len(removals())), (2, 1))

# One that has already seeded it goes at once, as with no minimum
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(9)
new = CLIENT.put(movie())
finish(new, poll(None))
check("an old one that has seeded the minimum is replaced on completion", (removals(), bot.pending_replaces.entries()),
	([("remove_torrents", [old.id], True)], {}))
check("told as ever", texts(), [completed_replacing_text([old])])

# The add tells about the wait too
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old_copy()
_, lines = bot.auto_rename_lines(CLIENT.put(movie()))
check("the add tells that the replacement waits for the seeding", lines, [bot.get_text("REPLACE_HINT_AUTO_MIN", MOVIE_RENAMED, bot.days_text(7))])

# The clocks: the seeding time of the manager, else since it finished, else since it was scheduled
now = time.time()
timed = movie(progress=100.0)
timed.seeding_time = 3 * DAY
check("the manager tells how long it has seeded", bot.pending_replaces.seconds_left(timed, 7 * DAY, now, now), (4 * DAY, True))
timed.seeding_time, timed.completed_date = -1, now - 6 * DAY
check("one that does not goes by when it finished", bot.pending_replaces.seconds_left(timed, 7 * DAY, now, now), (DAY, False))
timed.completed_date = None
check("and with neither, by when it was scheduled", bot.pending_replaces.seconds_left(timed, 7 * DAY, now - 2 * DAY, now), (5 * DAY, False))
check("which always gets there", bot.pending_replaces.seconds_left(timed, 7 * DAY, now - 8 * DAY, now), (0, False))
timed.progress = 50.0
check("a torrent that never finished owes no seeding", bot.pending_replaces.seconds_left(timed, 7 * DAY, now, now), (0, True))
timed.progress, timed.seeding_time, timed.seeding_ended = 100.0, 60, True
check("nor does one the manager is done seeding", bot.pending_replaces.seconds_left(timed, 7 * DAY, now, now), (0, True))
timed.seeding_ended = False
check("and with no minimum nobody does", bot.pending_replaces.seconds_left(timed, 0, now, now), (0, True))
minimum("nonsense")
check("a minimum that is not a number is none", bot.replace_min_days(), 0)
minimum(-3)
check("nor is a negative one", bot.replace_min_days(), 0)
check("one day is told as one", (bot.days_text(1), bot.days_text(7), bot.days_text(0.5)),
	(bot.get_text("MOVER_DAYS_ONE"), bot.get_text("MOVER_DAYS_MANY", "7"), bot.get_text("MOVER_DAYS_MANY", bot.decimal("0.5"))))

# Asked: the confirmation says it will not be now, and confirming writes it down
fresh(auto_rename=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
check("with a minimum it is offered all the same", texts(), [offer_text(new.name, MOVIE_RENAMED)])
text, markup = press("replace", new.id)
check("the confirmation tells it will not be deleted yet, and that it will be done by itself",
	f"{bot.get_text('REPLACE_PICK_WHEN_LATER', when_in(6))}\n{bot.get_text('REPLACE_SCHEDULED_HINT')}" in text, True)
text, markup = press_call(buttons(markup)[0])
check("confirming deletes nothing yet", (removals(), renames()), ([], []))
check("and tells when it will", (text, markup), (f"{completed_text(new.name)}\n\n{scheduled_text([old.name], when_in(6))}", None))
CLIENT.torrents[old.id].seeding_time = 8 * DAY
states = poll(states)
check("the monitor does it when the time comes", (removals(), CLIENT.torrents[new.id].name), ([("remove_torrents", [old.id], True)], MOVIE_RENAMED))
fresh(auto_rename=True)
old = seeded_old(1)
new = CLIENT.put(movie())
text, _ = press("replace", new.id)
check("with no minimum the confirmation says nothing of a wait", (bot.get_text("REPLACE_PICK_WHEN_LATER", "")[:5] in text, bot.get_text("REPLACE_PICK_WHEN_NOW") in text), (False, True))

# An old one that is not seeding: its time does not go by, and the screen says so
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(2, status=TorrentStatus.PAUSED)
new = CLIENT.put(movie())
states = finish(new, poll(None))
check("an old one that is not seeding is told as such",
	texts(), [f"{completed_text(new.name)}\n\n{scheduled_text([old.name], when_in(5) + bot.get_text('REPLACE_WHEN_STALLED'), stalled=True)}"])
line = "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id)))
check("and on the screen of the new one", line,
	bot.get_text("INFO_REPLACES", bot.names_text([old.name]), bot.get_text("REPLACE_WHEN_IN", bot.format_eta(5 * DAY)) + bot.get_text("REPLACE_WHEN_STALLED")))
line = "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(old.id)))
check("and of the old one, which names the new one", line,
	bot.get_text("INFO_REPLACED_BY", bot.names_text([new.name]), bot.get_text("REPLACE_WHEN_IN", bot.format_eta(5 * DAY)) + bot.get_text("REPLACE_WHEN_STALLED")))
check("a torrent in no replacement has no such line", bot.pending_detail_lines(CLIENT.put(plain())), [])

# The wait is a moment the app counts down to, and only while it goes by
fresh(auto_rename=True, auto_replace=True)
minimum(7)
seeding, stopped = seeded_old(2), seeded_old(2, name="Stopped.One.1999.mkv", status=TorrentStatus.PAUSED)
new = CLIENT.put(movie(progress=100.0))
bot.moment = real_moment
notice = bot.replace_scheduled_text(new, [seeding], None)
told, again, still = [bot.replace_when(new, [old], short=True)[0] for old in (seeding, seeding, stopped)]
bot.moment = lambda timestamp, text=None, lasting=False: text or "date"
moment = bot.re.match(r'<tg-time unix="(\d+)" format="r">(.*)</tg-time>$', told)
check("the wait is counted down by the app, with the words for one that cannot", moment and moment.group(2), bot.get_text("REPLACE_WHEN_IN", bot.format_eta(5 * DAY)))
check("to the right moment", abs(int(moment.group(1)) - time.time() - 5 * DAY) <= 61, True)
check("on the minute, so a repaint does not change it", int(moment.group(1)) % 60, 0)
check("a notice tells the date, which does not end up as days ago", ('format="Dt"' in notice, 'format="r"' in notice), (True, False))
check("a wait that is not going by is not counted down", "<tg-time" in still, False)

# Download Station: a finished task will not seed again, so nothing is waited for
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(0.1, status=TorrentStatus.PAUSED)
old.seeding_ended = True
new = CLIENT.put(movie())
finish(new, poll(None))
check("an old one the manager is done seeding is replaced at once", removals(), [("remove_torrents", [old.id], True)])

# The old one stops at a limit of the manager: it will not seed more, so it goes now, with its data
FakeClient.supports_ratio_limit = True
fresh(auto_rename=True, auto_replace=True)
minimum(7)
bot_settings.set("auto_remove_ratio", True)
bot_settings.set("notify_ratio_reached", False)
old = seeded_old(1)
old.ratio, old.ratio_limit = 0.5, 0.5
new = CLIENT.put(movie())
states = finish(new, poll(None))
check("scheduled while the old one seeds", pending(new)["old"], [old.id])
CLIENT.torrents[old.id].status = TorrentStatus.PAUSED
states = poll(states)
check("stopped at its limit, it is not removed keeping its files: it is replaced, data and all",
	removals(), [("remove_torrents", [old.id], True)])
check("told as the replacement it is", texts()[1:], [due_text(MOVIE_NAME, replaced_text([old]), MOVIE_RENAMED)])
bot_settings.set("auto_remove_ratio", False)
bot_settings.set("notify_ratio_reached", True)
FakeClient.supports_ratio_limit = False

# The seeding time is asked torrent by torrent: the list of a manager can hold an old one (qBittorrent)
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
CLIENT.torrents[old.id].seeding_time = 7 * DAY
_real_list = CLIENT.get_torrents


def stale_list(status=None, query=None):
	listed = _real_list(status, query)
	for torrent in listed:
		if torrent.id == old.id:
			torrent.seeding_time = DAY
	return listed


CLIENT.get_torrents = stale_list
states = poll(states)
CLIENT.get_torrents = _real_list
check("a list that still tells the old seeding time does not hold the replacement back", removals(), [("remove_torrents", [old.id], True)])

# And not on every poll: a replacement that has days to wait is not asked about again until it can be due
fresh(auto_rename=True, auto_replace=True)
minimum(7)
bot.PENDING_RECHECK_MAX = 600
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
states = poll(states)
CLIENT.calls.clear()
for _ in range(5):
	states = poll(states)
check("while it has days to wait the manager is not asked about it on every poll", [c for c in CLIENT.calls if c[0] == "get_torrent"], [])
check("and it is looked at again within ten minutes at most", bot._pending_recheck[new.id][0] - time.time() <= 600, True)
minimum(0)
states = poll(states)
check("a change of the minimum is seen on the next poll, without waiting", removals(), [("remove_torrents", [old.id], True)])
fresh(auto_rename=True, auto_replace=True)
minimum(7)
bot.PENDING_RECHECK_MAX = 600
old = seeded_old(7 - 30 / DAY)
new = CLIENT.put(movie())
states = finish(new, poll(None))
states = poll(states)
check("with seconds left it is looked at again as soon as it can be due", 0 < bot._pending_recheck[new.id][0] - time.time() <= 30, True)
bot.PENDING_RECHECK_MAX = 0

# The old one leaves the manager some other way: nothing to delete, and the new one takes the name
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
del CLIENT.torrents[old.id]
for _ in range(bot.PENDING_GONE_POLLS - 1):
	states = poll(states)
check("an old one missing for a few polls is still waited for", (len(NOTIFIED), pending(new)["old"]), (1, [old.id]))
states = poll(states)
check("gone for good, the replacement is forgotten", bot.pending_replaces.entries(), {})
check("nothing is deleted", removals(), [])
check("the new one takes the name nobody has now", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
check("and it is told", texts()[1:], [bot.get_text("REPLACE_CANCELLED_OLD_GONE", bot.html.escape(MOVIE_NAME), bot.names_text([old.name]))
	+ "\n" + bot.get_text("REPLACE_TOOK_NAME", bot.html.escape(MOVIE_RENAMED))])

# One that only drops out of the list for a while (the manager is starting) loses nothing
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
gone = CLIENT.torrents.pop(old.id)
for _ in range(3):
	states = poll(states)
CLIENT.put(gone)
states = poll(states)
check("an old one that comes back is still to be replaced", (pending(new)["old"], bot._pending_misses), ([old.id], {}))
gone = CLIENT.torrents.pop(new.id)
for _ in range(bot.PENDING_GONE_POLLS + 2):
	states = poll(states)
check("a new one the manager no longer has is not waited for forever", pending(new), None)

# The new one leaves: the old one stays
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
del CLIENT.torrents[new.id]
for _ in range(bot.PENDING_GONE_POLLS):
	states = poll(states)
check("with the new one gone the replacement is forgotten", bot.pending_replaces.entries(), {})
check("the old one stays", (removals(), old.id in CLIENT.torrents), ([], True))
check("and it is told", texts()[1:], [bot.get_text("REPLACE_CANCELLED_NEW_GONE", bot.html.escape(MOVIE_NAME), bot.names_text([old.name]))])
CLIENT.torrents[old.id].seeding_time = 9 * DAY
states = poll(states)
check("nothing is deleted later either", removals(), [])

# A deletion that fails is told once and tried again on every poll
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
CLIENT.torrents[old.id].seeding_time = 7 * DAY
CLIENT.fail_remove = TorrentClientError("Manager busy")
states = poll(states)
check("a failed deletion is told, and that it will be tried again",
	texts()[1:], [due_text(MOVIE_NAME, bot.get_text("REPLACE_FAILED", "Manager busy") + "\n" + bot.get_text("REPLACE_RETRYING"))])
states = poll(states)
check("tried again without telling it again", (len(NOTIFIED), len(removals()), pending(new) is not None), (2, 2, True))
CLIENT.fail_remove = None
states = poll(states)
check("and done when the manager lets it", (sorted(CLIENT.torrents), CLIENT.torrents[new.id].name, bot.pending_replaces.entries()),
	([new.id], MOVIE_RENAMED, {}))
check("which is told", texts()[2:], [due_text(MOVIE_NAME, replaced_text([old]), MOVIE_RENAMED)])

# One already going away with another torrent is not offered to a third: the one
# taking its place is, which starts a chain, and only when confirmed
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
third = CLIENT.put(movie(name="Some.Movie.2030.2160p.WEB.x265.mkv"))
NOTIFIED.clear()
states = finish(third, poll(states))
check("a torrent already being replaced is not replaced twice", (texts(), list(bot.pending_replaces.entries())),
	([f"{completed_text(third.name)}\n{bot.get_text('REPLACE_OFFER_NAMED', bot.names_text([new.name]))}"], [new.id]))
text, markup = press("replace", third.id)
check("the confirmation lists the one in between only, and tells of the other",
	(old.download_dir in text, bot.get_text("REPLACE_CHAIN_NOTE", new.name, bot.names_text([old.name]), third.name) in text), (False, True))
press_call(buttons(markup)[0])
check("and confirming makes the chain", {k: v["old"] for k, v in bot.pending_replaces.entries().items()}, {new.id: [old.id], third.id: [new.id]})

# By hand, from the screen of a torrent: the one to replace is picked from a search
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
old.download_dir = "/media/old"
other = CLIENT.put(movie(name="Another.Thing.2001.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
text, markup = bot.build_replace_pick(new.id, "all", "0", "film")
check("the torrents found are offered, never the torrent itself",
	[b.text for row in markup.keyboard for b in row if b.callback_data.startswith("rpPick")],
	[f"{bot.STATUS_EMOJI[t.status]} {bot.truncate(t.name)}" for t in (old, other)])
check("with what was searched", bot.get_text("REPLACE_PICK_RESULTS", "film") in text and bot.html.escape(new.name) in text, True)
check("a way to search again, back to the torrent and out",
	[b.split("|")[0] for b in buttons(markup)[-3:]], ["rpType", "info", "cerrar"])
check("every button fits in callback_data", all(len(b.encode()) <= bot.MAX_CALLBACK_DATA_BYTES for b in buttons(markup)), True)
pick = buttons(markup)[0]
text, markup = press_call(pick)
check("picking one asks first, telling what is deleted and when",
	(bot.html.escape(old.name) in text, old.download_dir in text, bot.get_text("REPLACE_PICK_WHEN_NOW") in text), (True, True, True))
check("and that the new one keeps its name", text.endswith(stays_text(new)), True)
check("it confirms or goes back to the torrent", [b.split("|")[0] for b in buttons(markup)], ["rpOk", "info", "cerrar"])
check("asking deletes nothing", removals(), [])
text, markup = press_call(buttons(markup)[0])
check("confirming deletes the one picked, with its data", removals(), [("remove_torrents", [old.id], True)])
check("the new one keeps the name it had", (renames(), CLIENT.torrents[new.id].name), ([], "Film Remastered.mkv"))
check("and it is told, naming what was deleted", text, by_hand_text(new.name, kept_text(old)))
check("with the way back to the torrent", buttons(markup)[0], bot.build_call("info", new.id, "all", "0"))
text, _ = press_call(pick)
check("the same button afterwards finds the torrent gone", (text, len(removals())), (bot.get_text("TORRENT_NOT_FOUND"), 1))
text, _ = press("rpPick", "p000000", 0)
check("an expired search says so", text, bot.get_text("REPLACE_PICK_EXPIRED"))
text, _ = press("rpOk", "p000000", 0)
check("and its confirmation deletes nothing", (text, len(removals())), (bot.get_text("REPLACE_PICK_EXPIRED"), 1))
text, markup = bot.build_replace_pick(new.id, "all", "0", "zzz")
CLIENT.torrents.pop(other.id)
text, markup = bot.build_replace_pick(new.id, "all", "0", "zzz")
check("a search that finds nothing says so, with the way to search again",
	(bot.get_text("REPLACE_PICK_NONE", "zzz") in text, [b.split("|")[0] for b in buttons(markup)]), (True, ["rpType", "info", "cerrar"]))
for extra in range(bot.REPLACE_PICK_MAX + 3):
	CLIENT.put(movie(name=f"Filler.{extra}.2001.mkv", progress=100.0))
text, markup = bot.build_replace_pick(new.id, "all", "0", "filler")
check("more than fit are not all offered, and it says how many are left out",
	(len([b for b in buttons(markup) if b.startswith("rpPick")]), bot.get_text("REPLACE_PICK_MORE", 3) in text), (bot.REPLACE_PICK_MAX, True))

# The ones like it are offered at once, without typing
def suggested_for(name, others):
	fresh()
	bot.pending_inputs.clear()
	new = CLIENT.put(movie(name=name, progress=100.0))
	for other_name in others:
		CLIENT.put(movie(name=other_name, progress=100.0))
	text, markup = press("rpAsk", bot.new_nav_context(new.id, "all", "0"))
	picks = [call for call in buttons(markup) if call.startswith("rpPick|")] if hasattr(markup, "keyboard") else []
	if not picks:
		check("with none like it, the name is asked for at once", [pending["action"] for pending in bot.pending_inputs.values()], ["replacePick"])
		return []
	check("nothing is asked when there are suggestions, and there is a button to type",
		(bot.pending_inputs, [call.split("|")[0] for call in buttons(markup)[-3:]]), ({}, ["rpType", "info", "cerrar"]))
	return [CLIENT.torrents[torrent_id].name for torrent_id in bot.get_action_context(picks[0].split("|")[1], "p")["candidates"]]


for name, alike, others in (
		("Inception.2010.2160p.WEB-DL.x265", ["Inception (2010) - 720p.mkv"], ["Interstellar.2014.1080p.mkv", "Heat.1995.1080p.mkv"]),
		("Dune.2021.2160p.WEB-DL", ["Dune (2021) - 1080p.mkv"], ["Dune.1984.1080p.BluRay"]),
		("Toy.Story.3.2010.2160p", ["Toy.Story.3.2010.720p"], ["Toy.Story.2.1999.720p"]),
		("Loki.S02E03.2160p.WEB", ["Loki.S02E03.720p.WEB", "Loki.S02.720p.WEB"], ["Loki.S02E04.720p.WEB", "Loki.S01E03.720p.WEB", "Loki.S01.720p.WEB"]),
		("The.Office.S01.1080p", ["The Office S01 720p"], ["The.Boys.S01.1080p"]),
		("Inception.2010.2160p.WEB-DL", [], ["Heat.1995.1080p.mkv"])):
	check(f"the ones like {name}, the most alike first", suggested_for(name, others + alike[::-1]), alike)
suggested_for("Inception.2010.2160p.WEB-DL", ["Inception.2010.720p"])
new = next(t for t in CLIENT.torrents.values() if "2160p" in t.name)
text, markup = press("rpAsk", bot.new_nav_context(new.id, "all", "0"))
press_call(next(call for call in buttons(markup) if call.startswith("rpType|")))
check("the button to type asks for the name", [pending["action"] for pending in bot.pending_inputs.values()], ["replacePick"])
fresh()
minimum(7)
a, b, c = (CLIENT.put(movie(name=f"Chain.Film.2010.{res}", progress=100.0)) for res in ("2160p", "1080p", "720p"))
b.seeding_time = c.seeding_time = DAY
bot.schedule_replace(b, [c])
check("one already going away with another is not suggested", [t.id for t in bot.similar_to_replace(a)], [b.id])
bot.schedule_replace(a, [b])
check("nor one that would close a chain on itself", [t.id for t in bot.similar_to_replace(c)], [])
bot.pending_inputs.clear()

# By hand, when the one picked is what kept the new one from its name: it takes it
fresh()
old = seeded_old(1)
new = CLIENT.put(movie(progress=100.0))
_, markup = bot.build_replace_pick(new.id, "all", "0", "movie")
text, markup = press_call(buttons(markup)[0])
check("picking the one that has its name tells the new one will take it",
	stays_text(new, MOVIE_RENAMED) in text, True)
text, _ = press_call(buttons(markup)[0])
check("and it does", (removals(), CLIENT.torrents[new.id].name, text),
	([("remove_torrents", [old.id], True)], MOVIE_RENAMED, by_hand_text(MOVIE_NAME, replaced_text([old]), MOVIE_RENAMED)))

# By hand with a manager that cannot rename (Download Station): it replaces all the same, nothing is renamed
fresh(supports_rename=False)
old = seeded_old(1)
new = CLIENT.put(movie(progress=100.0))
_, markup = bot.build_replace_pick(new.id, "all", "0", "movie")
text, markup = press_call(buttons(markup)[0])
check("a manager that cannot rename never tells of a new name", text.endswith(stays_text(new)), True)
text, _ = press_call(buttons(markup)[0])
check("and replaces by hand without renaming", (removals(), renames(), text), ([("remove_torrents", [old.id], True)], [], by_hand_text(new.name, kept_text(old))))
fresh(supports_rename=False)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie(progress=100.0))
states = poll(None)
bot.schedule_replace(new, [old])
CLIENT.torrents[old.id].seeding_time = 7 * DAY
states = poll(states)
check("scheduled too, it is done without renaming", (removals(), renames(), texts()),
	([("remove_torrents", [old.id], True)], [], [due_text(new.name, kept_text(old))]))
FakeClient.supports_rename = True

# By hand while the new one is still downloading: it waits for the download
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv"))
states = poll(None)
_, markup = bot.build_replace_pick(new.id, "all", "0", "film")
text, markup = press_call(buttons(markup)[0])
check("a new one still downloading replaces when it finishes, and the confirmation says so",
	bot.get_text("REPLACE_PICK_WHEN_LATER", bot.get_text("REPLACE_WHEN_DOWNLOADED")) in text, True)
text, markup = press_call(buttons(markup)[0])
check("confirming deletes nothing yet", (removals(), pending(new)["old"], pending(new)["name"]), ([], [old.id], None))
check("and tells it is scheduled, with the way back to the torrent",
	(text, buttons(markup)), (scheduled_text([old.name], bot.get_text("REPLACE_WHEN_DOWNLOADED")), [bot.build_call("info", new.id, "all", "0"), "cerrar"]))
check("on its screen", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id))),
	bot.get_text("INFO_REPLACES", bot.names_text([old.name]), bot.get_text("REPLACE_WHEN_DOWNLOADED")))
check("and on the one of the old one", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(old.id))),
	bot.get_text("INFO_REPLACED_BY", bot.names_text([new.name]), bot.get_text("REPLACE_WHEN_DOWNLOADED")))
states = poll(states)
check("nothing is deleted while it downloads", removals(), [])
states = finish(new, states)
check("when the download finishes the old one is deleted", removals(), [("remove_torrents", [old.id], True)])
check("told with the completion, in one notice", texts(), [f"{completed_text(new.name)}\n\n{kept_text(old)}"])
check("and nothing is left written down", bot.pending_replaces.entries(), {})

# The same with the completion notice off: told all the same, data was deleted
fresh(notify_completed=False)
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv"))
states = poll(None)
bot.schedule_replace(new, [old])
states = finish(new, states)
check("with the completion notice off the replacement is still told", texts(), [f"{completed_text(new.name)}\n\n{kept_text(old)}"])
fresh(notify_completed=False)
minimum(7)
old = seeded_old(1, name="Old.Film.1999.720p.mkv")
new = CLIENT.put(movie(name="Film Remastered.mkv"))
states = poll(None)
bot.schedule_replace(new, [old])
states = finish(new, states)
check("but a completion that only keeps waiting is not", (NOTIFIED, removals()), ([], []))

# By hand with a minimum: scheduled, with the countdown on both screens
fresh()
minimum(7)
old = seeded_old(1, name="Old.Film.1999.720p.mkv")
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
states = poll(None)
_, markup = bot.build_replace_pick(new.id, "all", "0", "film")
text, markup = press_call(buttons(markup)[0])
check("the confirmation tells how long the old one still has to seed, and that it will be done by itself",
	f"{bot.get_text('REPLACE_PICK_WHEN_LATER', when_in(6))}\n{bot.get_text('REPLACE_SCHEDULED_HINT')}" in text, True)
press_call(buttons(markup)[0])
check("scheduled, nothing deleted", (removals(), pending(new)["old"]), ([], [old.id]))
countdown = bot.get_text("REPLACE_WHEN_IN", bot.format_eta(6 * DAY))
check("the screen of the new one counts down", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id))),
	bot.get_text("INFO_REPLACES", bot.names_text([old.name]), countdown))
check("and so does the one of the old one", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(old.id))),
	bot.get_text("INFO_REPLACED_BY", bot.names_text([new.name]), countdown))
_, markup = bot.build_replace_pick(new.id, "all", "0", "film")
text, markup = press_call(buttons(markup)[0])
check("one already in a replacement cannot be picked again", (text, [b.split("|")[0] for b in buttons(markup)]),
	(bot.get_text("REPLACE_PICK_BUSY", bot.html.escape(old.name), bot.html.escape(new.name)), ["info", "cerrar"]))
CLIENT.torrents[old.id].seeding_time = 7 * DAY
check("due, the screen says it is about to be done", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id))),
	bot.get_text("INFO_REPLACES", bot.names_text([old.name]), bot.get_text("REPLACE_WHEN_NOW")))
states = poll(states)
check("and the monitor does it, the new one keeping its name", (removals(), renames(), texts()),
	([("remove_torrents", [old.id], True)], [], [due_text(new.name, kept_text(old))]))

# With no minimum left, what was waiting goes on the next poll
fresh()
minimum(7)
old = seeded_old(1, name="Old.Film.1999.720p.mkv")
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
states = poll(None)
bot.schedule_replace(new, [old])
states = poll(states)
check("waiting with the minimum", removals(), [])
minimum(0)
states = poll(states)
check("the minimum taken away, it is done", removals(), [("remove_torrents", [old.id], True)])

# Never one that shares its files: neither picked, nor when the time comes
fresh()
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
twin = movie(name="Old.Film.1999.720p.mkv", progress=100.0)
twin.files = list(new.files)
CLIENT.put(twin)
_, markup = bot.build_replace_pick(new.id, "all", "0", "film")
text, markup = press_call(buttons(markup)[0])
check("a torrent sharing the files cannot be picked", (text, [b.split("|")[0] for b in buttons(markup)]),
	(bot.get_text("REPLACE_PICK_SHARED", bot.html.escape(twin.name)), ["info", "cerrar"]))
fresh()
new = CLIENT.put(movie(name="Film Remastered.mkv"))
twin = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
states = poll(None)
bot.schedule_replace(new, [twin])
CLIENT.torrents[twin.id].files = list(new.files)
states = finish(new, states)
check("one that turns out to share the files is never deleted", (removals(), bot.pending_replaces.entries()), ([], {}))
check("and the replacement is told as called off",
	texts(), [f"{completed_text(new.name)}\n\n{bot.get_text('REPLACE_CANCELLED_SHARED', bot.names_text([twin.name]))}"])

# Calling a replacement off, from either screen
fresh()
minimum(7)
first, second = seeded_old(1), seeded_old(1, directory="/media/older")
new = CLIENT.put(movie(progress=100.0))
bot.schedule_replace(new, [first, second], MOVIE_RENAMED)
check("several old ones are told as the first and how many more", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id))),
	bot.get_text("INFO_REPLACES", bot.get_text("REPLACE_AND_MORE", f"<b>{bot.html.escape(first.name)}</b>", 1),
		bot.get_text("REPLACE_WHEN_IN", bot.format_eta(6 * DAY))))
CLIENT.torrents[first.id].seeding_time = 8 * DAY
states = poll(poll(None))
check("and they all wait for the one that has seeded the least", removals(), [])
check("from an old one only its part is called off", (bot.cancel_pending_of(first.id), pending(new)["old"]), (True, [second.id]))
check("from the new one, all of it", (bot.cancel_pending_of(new.id), bot.pending_replaces.entries()), (True, {}))
check("and there is nothing to call off twice", bot.cancel_pending_of(new.id), False)
CLIENT.torrents[second.id].seeding_time = 8 * DAY
states = poll(states)
check("called off, nothing is deleted when the time would have come", (removals(), NOTIFIED), ([], []))
nav = bot.new_nav_context(new.id, "all", "0")
bot.schedule_replace(new, [first])
RENDERED.clear()
press("rpCancel", nav)
check("the button calls it off and goes back to the torrent", (bot.pending_replaces.entries(), RENDERED), ({}, [(new.id, "all", "0")]))
text, _ = press("rpCancel", "000000")
check("an expired button says so", text, bot.get_text("REPLACE_PICK_EXPIRED"))

# A chain: one that is going to be replaced can replace another meanwhile
def chain(a_progress=100.0, b_days=1, c_days=1):
	fresh()
	minimum(7)
	c = seeded_old(c_days, name="Film.Oldest.1999.480p.mkv", directory="/media/c")
	b = seeded_old(b_days, name="Film.Middle.1999.720p.mkv", directory="/media/b")
	a = CLIENT.put(movie(name="Film Newest.mkv", progress=a_progress))
	return a, b, c


def pick(new, old):
	_, markup = bot.build_replace_pick(new.id, "all", "0", old.name)
	picks = [call for call in buttons(markup) if call.startswith("rpPick|")]
	candidates = bot.get_action_context(picks[0].split("|")[1], "p")["candidates"]
	return press_call(picks[candidates.index(old.id)])


def scheduled():
	return {new_id: entry["old"] for new_id, entry in bot.pending_replaces.entries().items()}


for first in ("the end", "the start"):
	a, b, c = chain()
	states = poll(None)
	steps = [(b, c), (a, b)] if first == "the end" else [(a, b), (b, c)]
	for new, old in steps:
		text, markup = pick(new, old)
		if (new, first) == (a, "the end"):
			check("picking one that waits to replace another tells what will happen with that other",
				bot.get_text("REPLACE_CHAIN_NOTE", b.name, bot.names_text([c.name]), a.name) in text, True)
		press_call(buttons(markup)[0])
	check(f"a chain can be scheduled from {first}", (scheduled(), removals()), ({a.id: [b.id], b.id: [c.id]}, []))
text, _ = pick(c, a)
check("but never closed on itself", (text, scheduled()), (bot.get_text("REPLACE_PICK_LOOP", a.name, c.name), {a.id: [b.id], b.id: [c.id]}))
check("not even past the screen", bot.schedule_replace(c, [a]), None)
text, _ = pick(b, a)
check("nor one replacing the one that replaces it", text, bot.get_text("REPLACE_PICK_LOOP", a.name, b.name))
text, _ = pick(a, c)
check("and each one is replaced by one only, which is told", text, bot.get_text("REPLACE_PICK_BUSY", c.name, b.name))
countdown = bot.get_text("REPLACE_WHEN_IN", bot.format_eta(6 * DAY))
check("the one in the middle tells both", bot.pending_detail_lines(CLIENT.get_torrent(b.id)),
	[bot.get_text("INFO_REPLACES", bot.names_text([c.name]), countdown), bot.get_text("INFO_REPLACED_BY", bot.names_text([a.name]), countdown)])
bot.pending_replaces.reset_for_tests()
check("the chain survives a restart", scheduled(), {a.id: [b.id], b.id: [c.id]})
CLIENT.torrents[c.id].seeding_time = 7 * DAY
states = poll(states)
check("the end of the chain goes when its time comes, and the rest waits", (removals(), scheduled()), ([("remove_torrents", [c.id], True)], {a.id: [b.id]}))
CLIENT.torrents[b.id].seeding_time = 7 * DAY
states = poll(states)
check("and then the middle one", (removals()[1:], scheduled(), sorted(CLIENT.torrents)), ([("remove_torrents", [b.id], True)], {}, [a.id]))

# Both due on the same poll: the end first
a, b, c = chain(b_days=8, c_days=8)
bot.schedule_replace(a, [b])
bot.schedule_replace(b, [c])
poll(poll(None))
check("all due, each one is done in order", (removals(), scheduled()), ([("remove_torrents", [c.id], True), ("remove_torrents", [b.id], True)], {}))

# The middle one goes first: what it was waiting to replace is left to the new one
a, b, c = chain(b_days=8)
states = poll(None)
bot.schedule_replace(b, [c])
bot.schedule_replace(a, [b])
states = poll(states)
check("the middle one gone first leaves its own to the new one", (removals(), scheduled()), ([("remove_torrents", [b.id], True)], {a.id: [c.id]}))
check("told in the same notice", texts(), [due_text(a.name, kept_text(b) + "\n" + bot.get_text("REPLACE_INHERITED", bot.names_text([c.name])))])
states = poll(states)
check("which still waits for its seeding", removals()[1:], [])
CLIENT.torrents[c.id].seeding_time = 7 * DAY
states = poll(states)
check("and is replaced when it has it", (removals()[1:], scheduled(), sorted(CLIENT.torrents)), ([("remove_torrents", [c.id], True)], {}, [a.id]))

# A longer one, each with its own days seeded: whatever the order they are due
# in, each goes on its day and not before, and only the first one stays
for order in itertools.permutations((2, 4, 6)):
	fresh()
	minimum(7)
	links = [CLIENT.put(movie(name="Film Newest.mkv", progress=100.0))]
	for number, days in enumerate(order):
		links.append(seeded_old(days, name=f"Film.Link{number}.1999.mkv", directory=f"/media/{number}"))
	for new, old in zip(links, links[1:]):
		bot.schedule_replace(new, [old])
	states, gone_on = poll(None), {}
	for day in range(1, 7):
		for link in links[1:]:
			link.seeding_time += DAY
		bot._pending_recheck.clear()
		states = poll(states)
		for link in links[1:]:
			if link.id not in CLIENT.torrents:
				gone_on.setdefault(link.id, day)
	check(f"a chain with {order} days seeded goes each on its day", ([gone_on.get(link.id) for link in links[1:]], sorted(CLIENT.torrents), scheduled()),
		([7 - days for days in order], [links[0].id], {}))

# The same replaced by hand at once, while the new one already had another to replace
a, b, c = chain(b_days=8)
d = seeded_old(1, name="Film.Other.1999.480p.mkv", directory="/media/d")
bot.schedule_replace(b, [c])
bot.schedule_replace(a, [d])
_, markup = pick(a, b)
press_call(buttons(markup)[0])
check("by hand and at once, it adds to what the new one had", (removals(), scheduled()), ([("remove_torrents", [b.id], True)], {a.id: [d.id, c.id]}))

# A removal that fails leaves the chain as it was
a, b, c = chain(b_days=8)
bot.schedule_replace(b, [c])
bot.schedule_replace(a, [b])
remove, CLIENT.remove_torrents = CLIENT.remove_torrents, lambda *args, **kwargs: (_ for _ in ()).throw(TorrentClientError("busy"))
poll(poll(None))
del CLIENT.remove_torrents
check("a removal that fails leaves the chain whole", scheduled(), {a.id: [b.id], b.id: [c.id]})

# The name: the end of the chain has the one the new one should take
for b_days in (8, 1):
	fresh()
	minimum(7)
	c = seeded_old(1)
	b = seeded_old(b_days, name="Film.Middle.1999.720p.mkv", directory="/media/b")
	a = CLIENT.put(movie(progress=100.0))
	states = poll(None)
	bot.schedule_replace(b, [c])
	text, markup = pick(a, b)
	if b_days == 8:
		check("the confirmation tells the name it will end up with",
			stays_text(a, MOVIE_RENAMED) in text, True)
		press_call(buttons(markup)[0])
		check("not taken while another has it", (CLIENT.torrents[a.id].name, pending(a)["name"]), (a.name, MOVIE_RENAMED))
		CLIENT.torrents[c.id].seeding_time = 7 * DAY
		poll(states)
		check("and taken when that one goes", (CLIENT.torrents[a.id].name, sorted(CLIENT.torrents)), (MOVIE_RENAMED, [a.id]))

	else:
		check("the confirmation tells it too when the end goes first",
			stays_text(a, MOVIE_RENAMED) in text, True)
		press_call(buttons(markup)[0])
		CLIENT.torrents[c.id].seeding_time = 7 * DAY
		states = poll(states)
		CLIENT.torrents[b.id].seeding_time = 7 * DAY
		poll(states)
		check("and it is taken, in that order as well", (CLIENT.torrents[a.id].name, sorted(CLIENT.torrents)), (MOVIE_RENAMED, [a.id]))

# The name further down the chain than what the new one inherits: never two with it
for c_first in (True, False):
	fresh()
	minimum(7)
	d = seeded_old(1)
	c = seeded_old(1, name="Film.Third.1999.480p.mkv", directory="/media/c")
	b = seeded_old(8, name="Film.Middle.1999.720p.mkv", directory="/media/b")
	a = CLIENT.put(movie(progress=100.0))
	raw = a.name
	states = poll(None)
	bot.schedule_replace(c, [d])
	bot.schedule_replace(b, [c])
	bot.schedule_replace(a, [b], MOVIE_RENAMED)
	states = poll(states)
	check("a name held further down is not taken yet", (CLIENT.torrents[a.id].name, scheduled()), (raw, {a.id: [c.id], c.id: [d.id]}))
	for link in ((c, d) if c_first else (d, c)):
		CLIENT.torrents[link.id].seeding_time = 7 * DAY
		states = poll(states)
	check("and is once it is free", (CLIENT.torrents[a.id].name, sorted(CLIENT.torrents)), (MOVIE_RENAMED, [a.id]))

# Files shared by two that are not next to each other: the data of the one that stays is never deleted
for when in ("picked", "later"):
	a, b, c = chain(b_days=8, c_days=8)
	if when == "picked":
		c.files, c.download_dir = list(a.files), a.download_dir
		bot.schedule_replace(b, [c])
		text, _ = pick(a, b)
		check("a chain whose ends share files cannot be made", (text, scheduled()), (bot.get_text("REPLACE_PICK_SHARED_CHAIN", c.name, a.name), {b.id: [c.id]}))
		bot.cancel_pending_of(b.id)
		bot.schedule_replace(a, [b])
		text, _ = pick(b, c)
		check("nor from the other side", (text, scheduled()), (bot.get_text("REPLACE_PICK_SHARED_CHAIN", c.name, a.name), {a.id: [b.id]}))
	else:
		states = poll(None)
		bot.schedule_replace(b, [c])
		bot.schedule_replace(a, [b])
		CLIENT.torrents[c.id].files, CLIENT.torrents[c.id].download_dir = list(a.files), a.download_dir
		poll(poll(states))
		check("one that turns out to share them stays, and the rest goes on", (removals(), sorted(CLIENT.torrents), scheduled()),
			([("remove_torrents", [b.id], True)], sorted([a.id, c.id]), {}))
		check("which is told", bot.get_text("REPLACE_CANCELLED_SHARED_CHAIN", c.name, a.name) in "\n".join(texts()), True)

# The middle one missing from the list is given as many polls as any other
a, b, c = chain()
bot.schedule_replace(b, [c])
bot.schedule_replace(a, [b])
states = poll(None)
hidden = CLIENT.torrents.pop(b.id)
for _ in range(bot.PENDING_GONE_POLLS - 1):
	states = poll(states)
check("the middle one missing for a while calls nothing off", scheduled(), {a.id: [b.id], b.id: [c.id]})
CLIENT.torrents[b.id] = hidden
states = poll(states)
check("nor once it is back", (scheduled(), NOTIFIED), ({a.id: [b.id], b.id: [c.id]}, []))
CLIENT.torrents.pop(b.id)
for _ in range(bot.PENDING_GONE_POLLS):
	states = poll(states)
check("gone by hand, nothing is deleted for it", (scheduled(), removals(), sorted(CLIENT.torrents)), ({}, [], sorted([a.id, c.id])))

# At its limit, the middle one is not taken out of the manager after replacing: its data has to go with it
FakeClient.supports_ratio_limit = True
a, b, c = chain()
bot_settings.set("auto_remove_ratio", True)
bot.schedule_replace(b, [c])
bot.schedule_replace(a, [b])
b.ratio, b.ratio_limit, b.status = 1.0, 1.0, TorrentStatus.PAUSED
bot.pending_replaces.claim(b.id, [c.id])
bot.remove_new_at_limit(b.id)
check("one still to be replaced is not removed at its limit keeping its files", removals(), [])
FakeClient.supports_ratio_limit = False

# What the file holds is never trusted
with open(bot.pending_replaces.STATE_FILE, "w", encoding="utf-8") as state_file:
	state_file.write('{"pending": {"a": {"old": ["b"]}, "c": {"old": []}, "d": "nonsense", "e": {"old": ["f"], "name": 5, "added": {"f": "x", "e": 12}}}}')
bot.pending_replaces.reset_for_tests()
check("a file written by hand is read for what it has that makes sense",
	{new_id: (entry["old"], entry["name"], entry["added"]) for new_id, entry in bot.pending_replaces.entries().items()},
	{"a": (["b"], None, {}), "e": (["f"], None, {"e": 12})})
with open(bot.pending_replaces.STATE_FILE, "w", encoding="utf-8") as state_file:
	state_file.write("not json")
bot.pending_replaces.reset_for_tests()
check("and one that cannot be read is no replacement at all", bot.pending_replaces.entries(), {})

# Called off while the monitor was about to do it: the button wins, nothing is deleted
fresh()
minimum(7)
old = seeded_old(8, name="Old.Film.1999.720p.mkv")
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
read_before = bot.schedule_replace(new, [old])
bot.cancel_pending_of(new.id)
check("a replacement called off after the monitor read it is not done", (bot.run_pending_replace(new.id, read_before, []), removals()), (None, []))
changed = bot.schedule_replace(new, [old])
other = seeded_old(8, name="Another.Old.1999.mkv", directory="/media/other")
bot.schedule_replace(new, [other])
check("nor one that has changed since: what the monitor read is not what there is", (bot.run_pending_replace(new.id, changed, []), removals()), (None, []))
check("what there is now is done whole", (bot.run_pending_replace(new.id, pending(new), []) is not None, removals()),
	(True, [("remove_torrents", sorted([old.id, other.id]), True)]))

# The state keeps each torrent replaced by one at most, and no chain closed on itself
fresh()
first, second, third = (CLIENT.put(movie(name=f"Kept.{n}.mkv", progress=100.0)) for n in (1, 2, 3))
check("a replacement is written down", bot.schedule_replace(first, [second])["old"], [second.id])
check("a torrent being replaced cannot be replaced by another too", bot.schedule_replace(third, [second]), None)
check("nor replace the one that replaces it", bot.schedule_replace(second, [first]), None)
check("a torrent does not replace itself", bot.schedule_replace(third, [third]), None)
check("one more for the same new torrent joins what it already replaces", bot.schedule_replace(first, [third])["old"], [second.id, third.id])
check("and nothing else was written down", list(bot.pending_replaces.entries()), [first.id])

# An old one being checked is not one that never finished: it owes what it owed
checking = movie(progress=0.0)
checking.status, checking.seeding_time, checking.completed_date = TorrentStatus.CHECKING, DAY, time.time() - 3 * DAY
check("a finished torrent being checked still owes its seeding", bot.pending_replaces.seconds_left(checking, 7 * DAY, now, now), (6 * DAY, True))
checking.completed_date = None
check("even when the manager forgets when it finished", bot.pending_replaces.seconds_left(checking, 7 * DAY, now, now), (6 * DAY, True))
checking.status = TorrentStatus.QUEUED
check("or it is waiting to be checked", bot.pending_replaces.seconds_left(checking, 7 * DAY, now, now), (6 * DAY, True))
checking.status, checking.completed_date = TorrentStatus.PAUSED, time.time() - 3 * DAY
check("one that finished is never taken for unfinished, whatever its progress says", bot.pending_replaces.seconds_left(checking, 7 * DAY, now, now), (6 * DAY, True))
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(1)
new = CLIENT.put(movie())
states = finish(new, poll(None))
CLIENT.torrents[old.id].status, CLIENT.torrents[old.id].progress, CLIENT.torrents[old.id].completed_date = TorrentStatus.CHECKING, 0.0, time.time() - DAY
states = poll(poll(states))
check("a recheck of the old one does not get it deleted before its time", (removals(), pending(new)["old"]), ([], [old.id]))

# A new one the manager has a problem with is no copy to keep: it waits
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
states = poll(None)
bot.schedule_replace(new, [old])
CLIENT.torrents[new.id].status, CLIENT.torrents[new.id].error_message = TorrentStatus.ERROR, "No data found"
states = poll(states)
check("a new torrent in error does not replace anything", removals(), [])
check("and the screen tells what it waits for", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id))),
	bot.get_text("INFO_REPLACES", bot.names_text([old.name]), bot.get_text("REPLACE_WHEN_ERROR")))
CLIENT.torrents[new.id].error_is_tracker = True
states = poll(states)
check("an error of the tracker is no problem with the data", removals(), [("remove_torrents", [old.id], True)])

# Files the manager does not tell: nothing is deleted without knowing what is shared
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
CLIENT.torrents[old.id].files = []
_, markup = bot.build_replace_pick(new.id, "all", "0", "film")
text, markup = press_call(buttons(markup)[0])
check("a torrent whose files the manager does not tell cannot be picked", (text, [b.split("|")[0] for b in buttons(markup)]),
	(bot.get_text("REPLACE_PICK_UNKNOWN"), ["info", "cerrar"]))
states = poll(None)
CLIENT.torrents[old.id].files = [(old.name, 1000, True)]
bot.schedule_replace(new, [old])
CLIENT.torrents[old.id].files = []
states = poll(states)
check("nor is it deleted when its time comes", (removals(), pending(new)["old"]), ([], [old.id]))
CLIENT.torrents[old.id].total_size = -1
states = poll(states)
check("one with no size has nothing on disk (a magnet without metadata): it goes", removals(), [("remove_torrents", [old.id], True)])

# Download Station lists the files without their folder, which has the title and is deleted whole
FakeClient.files_under_title = True
fresh(supports_rename=False)
kept, same_title, inside, apart = (movie(name=name, progress=100.0) for name in ("Show S01", "Show S01", "Extras", "Other S01"))
kept.files, same_title.files = [("E01.mkv", 500, True)], [("E02.mkv", 500, True)]
inside.download_dir, inside.files = "/downloads/Show S01", [("making-of.mkv", 500, True)]
apart.files = [("E01.mkv", 500, True)]
single = movie(name="Film.mkv", progress=100.0)
check("two tasks with the same title in the same folder share their data, whatever their files are called", bot.share_data(kept, same_title), True)
check("so does a task saved inside the folder of another", (bot.share_data(kept, inside), bot.share_data(inside, kept)), (True, True))
check("but not two with files of the same name under different titles", bot.share_data(kept, apart), False)
check("a task of a single file is that file", bot.torrent_paths(single), {"/downloads/Film.mkv"})
for torrent in (kept, same_title):
	CLIENT.put(torrent)
_, markup = bot.build_replace_pick(kept.id, "all", "0", "show")
text, _ = press_call(buttons(markup)[0])
check("and such a task cannot be picked to be replaced", text, bot.get_text("REPLACE_PICK_SHARED", bot.html.escape(same_title.name)))
FakeClient.files_under_title = False
check("where the files come with their folder, only a file of both is shared", bot.share_data(kept, same_title), False)

# The old one had already stopped at its limit when the new one arrived: nothing to wait for
FakeClient.supports_ratio_limit = True
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(2, status=TorrentStatus.PAUSED)
old.ratio, old.ratio_limit = 1.0, 1.0
new = CLIENT.put(movie())
finish(new, poll(None))
check("an old one that had stopped at its limit is replaced on completion", removals(), [("remove_torrents", [old.id], True)])
fresh(auto_rename=True, auto_replace=True)
minimum(7)
old = seeded_old(2, status=TorrentStatus.PAUSED)
old.ratio, old.ratio_limit = 0.4, 1.0
new = CLIENT.put(movie())
finish(new, poll(None))
check("one paused short of its limit is not: someone paused it", (removals(), pending(new)["old"]), ([], [old.id]))

# The new one reaches its limit while it waits: it stays, or the old copy would never go
fresh()
minimum(7)
bot_settings.set("auto_remove_ratio", True)
bot_settings.set("notify_auto_removed", False)
old = seeded_old(1, name="Old.Film.1999.720p.mkv")
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
new.status, new.ratio, new.ratio_limit = TorrentStatus.SEEDING, 1.0, 1.0
states = poll(None)
bot.schedule_replace(new, [old])
CLIENT.torrents[new.id].status = TorrentStatus.PAUSED
states = poll(states)
check("a torrent that waits to replace another is not removed at its limit", (removals(), new.id in CLIENT.torrents), ([], True))
CLIENT.torrents[old.id].seeding_time = 7 * DAY
states = poll(states)
check("once it has replaced it, it is: first the old one with its data, then it, keeping its files",
	removals(), [("remove_torrents", [old.id], True), ("remove_torrents", [new.id], False)])
bot_settings.set("auto_remove_ratio", False)
bot_settings.set("notify_auto_removed", True)
FakeClient.supports_ratio_limit = False

# A torrent removed and added again under its id is another torrent: what the old one was to do is not done
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv"))
old.added_date, new.added_date = 1700000000, 1700001000
states = poll(None)
bot.schedule_replace(new, [old])
CLIENT.torrents[new.id].added_date = 1700009000
states = poll(states)
check("the replacement of a torrent added again under its id is forgotten", bot.pending_replaces.entries(), {})
states = finish(new, states)
check("and nothing is deleted when it completes", removals(), [])
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
old.added_date, new.added_date = 1700000000, 1700001000
bot.schedule_replace(new, [old])
CLIENT.torrents[old.id].added_date = 1700500000
told = bot.run_pending_replace(new.id, pending(new), [])
check("an id that names another torrent now (the bot was not there to see it change) is never deleted",
	(removals(), bot.pending_replaces.entries(), told),
	([], {}, bot.get_text("REPLACE_CANCELLED_OLD_GONE", bot.html.escape(new.name), bot.names_text([old.name]))))

# A deletion the manager refuses for good is not tried forever
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
states = poll(None)
bot.schedule_replace(new, [old])
CLIENT.fail_remove = bot.PermanentTorrentError("Deleting the data needs File Station")
states = poll(states)
check("a deletion refused for good is told as given up", texts(),
	[due_text(new.name, bot.get_text("REPLACE_FAILED", "Deleting the data needs File Station") + "\n" + bot.get_text("REPLACE_GAVE_UP"))])
states = poll(states)
check("and not tried again", (len(removals()), bot.pending_replaces.entries(), len(NOTIFIED)), (1, {}, 1))
CLIENT.fail_remove = None

bot.render_detail = _real_render_detail
fresh()

# ---------------------------------------------------------------------------
# 11. SETTINGS
# ---------------------------------------------------------------------------

# A settings file from before 1.6.0 knows nothing of the new keys
with open(bot_settings.SETTINGS_FILE, "w", encoding="utf-8") as file:
	file.write('{"notify_completed": false, "auto_rename": true, "auto_rename_files": true, "gone_key": 1}')
bot_settings._settings = None
check("an old settings file keeps what it had", (bot_settings.get("notify_completed"), bot_settings.get("auto_rename")), (False, True))
check("the external notification starts off", bot_settings.get("notify_external_added"), False)
check("the external rename starts off", bot_settings.get("auto_rename_external"), False)
check("unknown keys are dropped", bot_settings.get("gone_key"), None)

os.remove(bot_settings.SETTINGS_FILE)
bot_settings._settings = None
check("a fresh install has the external notification off", bot_settings.get("notify_external_added"), False)
check("a fresh install has the external rename off", bot_settings.get("auto_rename_external"), False)
check("a fresh install asks before replacing", bot_settings.get("auto_replace"), False)


def settings_screen(screen="main"):
	EDITS.clear()
	bot.dispatch_callback(1, 100, 1, bot.build_call("settings", screen))
	text, markup = EDITS[-1]
	return text, [b.callback_data for row in markup.keyboard for b in row]


def toggle(key):
	bot.dispatch_callback(1, 100, 1, bot.build_call("toggleSetting", key))


for auto_rename, rename_files, rename_external, supports_rename in itertools.product((False, True), repeat=4):
	label = f"[rename={auto_rename} files={rename_files} external={rename_external} supported={supports_rename}]"
	configure(auto_rename=auto_rename, rename_files=rename_files and auto_rename,
			rename_external=rename_external and auto_rename, supports_rename=supports_rename)
	_text, main_buttons = settings_screen()
	_text, notify_buttons = settings_screen("notify")
	text, buttons = settings_screen("rename")
	children = auto_rename and supports_rename
	check(f"{label} the external notification is always offered", "toggleSetting|notify_external_added" in notify_buttons, True)
	check(f"{label} the rename section is offered when the manager can rename", "settings|rename" in main_buttons, supports_rename)
	check(f"{label} the rename is offered when the manager can rename", "toggleSetting|auto_rename" in buttons, supports_rename)
	check(f"{label} the files scope only under an active rename", "toggleSetting|auto_rename_files" in buttons, children)
	check(f"{label} the external scope only under an active rename", "toggleSetting|auto_rename_external" in buttons, children)
	# What happens when the name is taken is set on the screen of the replacement: the rename one only tells it
	replace_text, replace_buttons = settings_screen("replace")
	check(f"{label} the replacement has its own section, whatever the manager can do", "settings|replace" in main_buttons, True)
	check(f"{label} replacing without asking is not offered among the rename settings", "toggleSetting|auto_replace" in buttons, False)
	check(f"{label} but only on the screen of the replacement, under an active rename", "toggleSetting|auto_replace" in replace_buttons, children)
	check(f"{label} the rename screen tells what happens to a taken name, and where it is changed",
		(bot.get_text("SETTINGS_AUTO_REPLACE", "").split(":")[0] in text, bot.get_text("SETTINGS_RENAME_REPLACE_WHERE") in text),
		(supports_rename, supports_rename))
	check(f"{label} and so does the screen of the replacement, when the manager can rename",
		bot.get_text("SETTINGS_AUTO_REPLACE", "").split(":")[0] in replace_text, supports_rename)
	check(f"{label} which says why it cannot be without asking while the rename is off",
		bot.get_text("SETTINGS_REPLACE_NEEDS_RENAME") in replace_text, supports_rename and not auto_rename)
	check(f"{label} replacing by name is only told of where the manager can rename",
		bot.get_text("SETTINGS_REPLACE_HELP_NAME").strip() in replace_text, supports_rename)
	check(f"{label} the minimum is always there, with its days to pick and the one to type",
		[b for b in replace_buttons if b.startswith("replaceMin")],
		["replaceMinSet|0", "replaceMinSet|3", "replaceMinSet|7", "replaceMinSet|14", "replaceMinAsk"])
	if children:
		check(f"{label} the files scope goes right under the rename",
			buttons.index("toggleSetting|auto_rename_files"), buttons.index("toggleSetting|auto_rename") + 1)
		check(f"{label} the external scope goes right after it",
			buttons.index("toggleSetting|auto_rename_external"), buttons.index("toggleSetting|auto_rename") + 2)
	summary = bot.get_text("SETTINGS_AUTO_RENAME", "").split(":")[0]
	check(f"{label} the summary is shown when the manager can rename", summary in text, supports_rename)
	if supports_rename:
		if not auto_rename:
			expected = bot.get_text("SETTINGS_AUTO_RENAME", bot.get_text("DISABLED"))
		else:
			expected = bot.get_text("SETTINGS_AUTO_RENAME", bot.get_text(
				"SETTINGS_AUTO_RENAME_ON",
				bot.get_text("AUTO_RENAME_SCOPE_FILES" if rename_files else "AUTO_RENAME_SCOPE_TORRENT"),
				bot.get_text("AUTO_RENAME_SOURCE_ALL" if rename_external else "AUTO_RENAME_SOURCE_BOT")))
		check(f"{label} the summary says exactly what is renamed", expected in text.split("\n"), True)

FakeClient.supports_rename = True
configure(auto_rename=True, rename_files=True, rename_external=True)
bot_settings.set("auto_replace", True)
toggle("auto_rename")
check("turning the rename off turns the replace off", bot_settings.get("auto_replace"), False)

# The screen of the replacement: the mode in words, the minimum with the mark on what is chosen, the ones waiting
def calls_of(markup):
	return [b.callback_data for row in markup.keyboard for b in row] if markup else []


def replace_screen():
	text, markup = bot.build_settings("replace")
	return text, [(rich_fake.label(b), b.callback_data) for row in markup.keyboard for b in row], [len(row) for row in markup.keyboard]


def marked(screen_buttons):
	return [call for label, call in screen_buttons if label.startswith("✅") and call.startswith("replaceMin")]


fresh(auto_rename=True)
check("a fresh install replaces without waiting", (bot.replace_min_days(), marked(replace_screen()[1])), (0, ["replaceMinSet|0"]))
text, shown, rows = replace_screen()
check("the switch of it all first, then suggesting, then asking or not, then the days side by side between no minimum and the one to type", rows[:6], [1, 1, 1, 1, 3, 1])
check("the switch is on in a fresh install", (bot.replace_enabled(), shown[0][1], shown[0][0].startswith("✅")), (True, "toggleSetting|replace_enabled", True))
check("named as days", [label for label, call in shown if call.startswith("replaceMinSet|") and call != "replaceMinSet|0"],
	[bot.days_text(days) for days in bot.REPLACE_MIN_PRESETS])
check("and the screen says that nothing is waited for", bot.get_text("SETTINGS_REPLACE_MIN_OFF") in text, True)
check("asked before replacing, as the completion notice is on", bot.get_text("SETTINGS_AUTO_REPLACE", bot.get_text("REPLACE_MODE_ASK")) in text, True)
press("replaceMinSet", 7)
text, shown, _ = replace_screen()
check("picking some days sets them and moves the mark", (bot.replace_min_days(), marked(shown)), (7, ["replaceMinSet|7"]))
check("and the screen tells them", bot.get_text("SETTINGS_REPLACE_MIN_ON", bot.days_text(7)) in text, True)
check("as the main screen does", bot.get_text("SETTINGS_ROW_REPLACE", bot.get_text("REPLACE_ROW_AFTER", bot.days_text(7))) in
	[b.text for row in bot.build_settings()[1].keyboard for b in row], True)
bot_settings.set("replace_min_seed_days", 5)
text, shown, _ = replace_screen()
check("days that are none of the offered ones are marked on the one to type, which tells them",
	[label for label, call in shown if call == "replaceMinAsk"], [f"✅ {bot.get_text('BUTTON_REPLACE_MIN_CUSTOM')} ({bot.days_text(5)})"])
check("and on no other", marked(shown), ["replaceMinAsk"])
for refused in ("-1", "nonsense", "99999"):
	press("replaceMinSet", refused)
check("a button with days that cannot be changes nothing", bot.replace_min_days(), 5)
press("replaceMinSet", 0)
check("no minimum is one more to pick", (bot.replace_min_days(), marked(replace_screen()[1])), (0, ["replaceMinSet|0"]))
check("which the main screen tells too", bot.get_text("SETTINGS_ROW_REPLACE", bot.get_text("REPLACE_ROW_NOW")) in
	[b.text for row in bot.build_settings()[1].keyboard for b in row], True)
bot_settings.set("auto_replace", True)
check("without asking is told as such", bot.get_text("SETTINGS_AUTO_REPLACE", bot.get_text("REPLACE_MODE_AUTO")) in replace_screen()[0], True)
bot_settings.set("auto_replace", False)
bot_settings.set("notify_completed", False)
check("with the completion notice off nobody is asked, and the screen does not say they are",
	bot.get_text("SETTINGS_AUTO_REPLACE", bot.get_text("REPLACE_MODE_NONE")) in replace_screen()[0], True)
bot_settings.set("notify_completed", True)
press("toggleSetting", "auto_replace")
check("its switch stays on the screen of the replacement", (bot_settings.get("auto_replace"), "toggleSetting|auto_replace" in calls_of(EDITS[-1][1]),
	bot.get_text("SETTINGS_REPLACE_TITLE") in EDITS[-1][0]), (True, True, True))
bot_settings.set("auto_replace", False)

# The switch of it all: off, no torrent replaces another, by name or by hand, and what was scheduled waits
def switch_off():
	bot_settings.set("replace_enabled", False)


fresh(auto_rename=True)
old_copy()
new = CLIENT.put(movie())
switch_off()
_, lines = bot.auto_rename_lines(CLIENT.get_torrent(new.id))
check("off, the add promises no replacement", lines, [bot.get_text("ADD_AUTO_RENAME_DUPLICATE", MOVIE_RENAMED)])
finish(new, poll(None))
check("off, a download that could replace another is only told as completed", (texts(), MARKUPS, removals()), ([completed_text(new.name)], [None], []))
fresh(auto_rename=True, auto_replace=True)
old_copy()
new = CLIENT.put(movie())
switch_off()
finish(new, poll(None))
check("off, nothing is replaced without asking either", (texts(), removals(), renames()), ([completed_text(new.name)], [], []))
check("and the bot does not count itself as replacing", bot.auto_replace_enabled(), False)
fresh(notify_completed=False, auto_rename=True, auto_replace=True)
old_copy()
new = CLIENT.put(movie())
switch_off()
finish(new, poll(None))
check("off and with the completion notice off, nothing is told nor done", (NOTIFIED, removals()), ([], []))

fresh()
minimum(7)
old = seeded_old(1, name="Old.Film.1999.720p.mkv")
new = CLIENT.put(movie(name="Film Remastered.mkv", progress=100.0))
states = poll(None)
bot.schedule_replace(new, [old])
switch_off()
CLIENT.torrents[old.id].seeding_time = 9 * DAY
for _ in range(3):
	states = poll(states)
check("off, a scheduled replacement whose time has come is not done", (removals(), NOTIFIED, pending(new)["old"]), ([], [], [old.id]))
paused = bot.get_text("REPLACE_WHEN_PAUSED")
check("the screen of the new one tells it is on hold", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(new.id))), bot.get_text("INFO_REPLACES", bot.names_text([old.name]), paused))
check("and so does the one of the old one", "\n".join(bot.pending_detail_lines(CLIENT.get_torrent(old.id))), bot.get_text("INFO_REPLACED_BY", bot.names_text([new.name]), paused))
text, markup = bot.build_settings("scheduled")
check("and the list, which still lets it be called off", (bot.get_text("SETTINGS_SCHEDULED_HELP_OFF") in text, f"· {paused}" in text, calls_of(markup)[0].split("|")[0]), (True, True, "rpDrop"))
text, shown, rows = replace_screen()
check("off, the screen has the switch and the way to what is on hold, and nothing else to set",
	([call.split("|")[0] if call.startswith("toggle") else call for _, call in shown], not shown[0][0].startswith("✅")),
	(["toggleSetting", bot.settings_call("scheduled"), bot.settings_call(), "cerrar"], True))
check("and says what being off means, and that one is waiting", (bot.get_text("SETTINGS_REPLACE_OFF") in text, bot.get_text("SETTINGS_REPLACE_OFF_PENDING", 1) in text), (True, True))
check("the main screen tells it is off, and still counts what waits",
	bot.get_text("SETTINGS_ROW_REPLACE", bot.get_text("REPLACE_ROW_OFF") + bot.get_text("REPLACE_ROW_PENDING", 1)) in [b.text for row in bot.build_settings()[1].keyboard for b in row], True)
check("the rename screen does not say anybody will be asked", bot.get_text("SETTINGS_AUTO_REPLACE", bot.get_text("REPLACE_MODE_OFF")) in bot.build_settings("rename")[0], True)
press("toggleSetting", "replace_enabled")
check("the switch turns it back on, on its own screen", (bot.replace_enabled(), bot.get_text("SETTINGS_REPLACE_TITLE") in EDITS[-1][0], "replaceMinAsk" in calls_of(EDITS[-1][1])), (True, True, True))
states = poll(states)
check("and what was waiting is done on the next poll", (removals(), bot.pending_replaces.entries()), ([("remove_torrents", [old.id], True)], {}))

# A torrent marked by hand finishes while it is off: told as completed, and it keeps waiting
fresh()
old = CLIENT.put(movie(name="Old.Film.1999.720p.mkv", progress=100.0))
new = CLIENT.put(movie(name="Film Remastered.mkv"))
states = poll(None)
bot.schedule_replace(new, [old])
switch_off()
states = finish(new, states)
check("off, the completion of a marked torrent deletes nothing and says nothing of it", (texts(), removals(), pending(new)["old"]), ([completed_text(new.name)], [], [old.id]))
bot_settings.set("replace_enabled", True)
states = poll(states)
check("switched on, it replaces what it was marked to", removals(), [("remove_torrents", [old.id], True)])

# The buttons left in the chats from when it was on do nothing, and say why
fresh(auto_rename=True)
old = old_copy()
new = CLIENT.put(movie(progress=100.0))
_, offer_markup = press("replace", new.id)
confirm_call = calls_of(offer_markup)[0]
_, pick_markup = bot.build_replace_pick(new.id, "all", "0", "movie")
pick_call = calls_of(pick_markup)[0]
_, pick_confirm = press_call(pick_call)
nav = bot.new_nav_context(new.id, "all", "0")
switch_off()
for call in (bot.build_call("replace", new.id), confirm_call, bot.build_call("rpAsk", nav), pick_call, calls_of(pick_confirm)[0]):
	text, markup = press_call(call)
	check(f"off, the {call.split('|')[0]} button of before says it is off and where it is switched on",
		(text, calls_of(markup)), (bot.get_text("REPLACE_DISABLED"), [bot.settings_call("replace"), "cerrar"]))
check("and none of them deleted nor scheduled anything", (removals(), bot.pending_replaces.entries(), bot.pending_inputs), ([], {}, {}))
text, markup = press("replaceSkip", new.id)
check("declining an offer of before still tidies its notice", (text, markup), (completed_text(new.name), None))
bot_settings.set("replace_enabled", True)
bot.schedule_replace(new, [old])
switch_off()
RENDERED.clear()
bot.render_detail, _detail_before = (lambda chat_id, message_id, torrent_id, filter_key, page, thread_id=None: RENDERED.append((torrent_id, filter_key, page))), bot.render_detail
press("rpCancel", nav)
bot.render_detail = _detail_before
check("calling a replacement off works while it is off too", (bot.pending_replaces.entries(), RENDERED), ({}, [(new.id, "all", "0")]))

# The ones waiting: listed with when, and called off from the list
fresh()
minimum(7)
text, shown, _ = replace_screen()
check("with nothing scheduled there is no list to open", [call for _, call in shown if call == bot.settings_call("scheduled")], [])
text, markup = bot.build_settings("scheduled")
check("and the list, opened from an old button, says there is none",
	(bot.get_text("SETTINGS_SCHEDULED_EMPTY") in text, calls_of(markup)), (True, [bot.settings_call("replace"), "cerrar"]))
first_old, second_old = seeded_old(1, name="Old.One.1999.mkv"), seeded_old(3, name="Old.Two.2001.mkv", directory="/media/two")
first_new = CLIENT.put(movie(name="New.One.1999.mkv", progress=100.0))
second_new = CLIENT.put(movie(name="New.Two.2001.mkv"))
bot.schedule_replace(first_new, [first_old])
bot.schedule_replace(second_new, [second_old])
text, shown, _ = replace_screen()
check("with some scheduled the screen tells how many, and that the minimum is theirs too", bot.get_text("SETTINGS_REPLACE_PENDING", 2) in text, True)
check("and opens their list", [label for label, call in shown if call == bot.settings_call("scheduled")], [bot.get_text("BUTTON_REPLACE_SCHEDULED", 2)])
check("the main screen counts them", bot.get_text("SETTINGS_ROW_REPLACE", bot.get_text("REPLACE_ROW_AFTER", bot.days_text(7)) + bot.get_text("REPLACE_ROW_PENDING", 2)) in
	[b.text for row in bot.build_settings()[1].keyboard for b in row], True)
text, markup = bot.build_settings("scheduled")
check("each one is listed with what it deletes and when",
	(f"{bot.get_text('SCHEDULED_ITEM', 'New.One.1999.mkv', bot.names_text(['Old.One.1999.mkv']))} · {bot.get_text('REPLACE_WHEN_IN', bot.format_eta(6 * DAY))}" in text,
	f"{bot.get_text('SCHEDULED_ITEM', 'New.Two.2001.mkv', bot.names_text(['Old.Two.2001.mkv']))} · {bot.get_text('REPLACE_WHEN_DOWNLOADED')}" in text), (True, True))
check("with a button to call each one off, and the way back to the replacement",
	([b.split("|")[0] for b in calls_of(markup)], [b.text for row in markup.keyboard for b in row][:2]),
	(["rpDrop", "rpDrop", "settings", "cerrar"], [bot.get_text("BUTTON_SCHEDULED_CANCEL", 1, "New.One.1999.mkv"), bot.get_text("BUTTON_SCHEDULED_CANCEL", 2, "New.Two.2001.mkv")]))
check("the buttons fit in callback_data", all(len(b.encode()) <= bot.MAX_CALLBACK_DATA_BYTES for b in calls_of(markup)), True)
drop_second = calls_of(markup)[1]
text, markup = press_call(drop_second)
check("calling one off forgets only that one, and nothing is deleted", (list(bot.pending_replaces.entries()), removals()), ([first_new.id], []))
check("and the list is shown again, with what is left", (bot.get_text("SETTINGS_SCHEDULED_TITLE") in text, "New.Two.2001.mkv" in text, "New.One.1999.mkv" in text), (True, False, True))
press_call(drop_second)
check("the same button pressed again calls off nothing else: it was the second of a list that is gone", list(bot.pending_replaces.entries()), [first_new.id])
press("rpDrop", "s000000", 0)
check("nor does a button of an expired list", list(bot.pending_replaces.entries()), [first_new.id])
text, markup = press_call(calls_of(markup)[0])
check("calling the last one off goes back to the screen of the replacement", (bot.pending_replaces.entries(), bot.get_text("SETTINGS_REPLACE_TITLE") in text), ({}, True))
CLIENT.fail_get = TorrentClientError("Manager busy")
bot.schedule_replace(first_new, [first_old])
text, markup = bot.build_settings("scheduled")
CLIENT.fail_get = None
check("a manager that does not answer still lists them, without the when", (f'<li>{bot.get_text("SCHEDULED_ITEM", "New.One.1999.mkv", bot.names_text(["Old.One.1999.mkv"]))}</li>' in text, "rpDrop" in calls_of(markup)[0]), (True, True))
for extra in range(bot.SCHEDULED_LISTED + 2):
	bot.pending_replaces.schedule(f"n{extra}", f"New {extra}", [(f"o{extra}", f"Old {extra}")])
text, markup = bot.build_settings("scheduled")
check("more than fit are counted, not listed",
	(len([b for b in calls_of(markup) if b.startswith("rpDrop")]), bot.get_text("SCHEDULED_MORE", 3) in text), (bot.SCHEDULED_LISTED, True))
fresh()
check("turning the rename off turns the files scope off", bot_settings.get("auto_rename_files"), False)
check("turning the rename off turns the external scope off", bot_settings.get("auto_rename_external"), False)
toggle("auto_rename")
check("turning the rename back on does not bring the scopes back",
	(bot_settings.get("auto_rename_files"), bot_settings.get("auto_rename_external")), (False, False))
toggle("auto_rename_external")
check("the external scope turns on alone", (bot_settings.get("auto_rename_files"), bot_settings.get("auto_rename_external")), (False, True))
toggle("auto_rename_files")
toggle("auto_rename_external")
check("each scope turns off without touching the other",
	(bot_settings.get("auto_rename_files"), bot_settings.get("auto_rename_external")), (True, False))
configure()
toggle("notify_external_added")
check("the external notification turns on", bot_settings.get("notify_external_added"), True)
check("without touching the rename", bot_settings.get("auto_rename"), False)
toggle("notify_external_added")
check("the external notification turns off", bot_settings.get("notify_external_added"), False)

with open(bot_settings.SETTINGS_FILE, encoding="utf-8") as file:
	stored = file.read()
check("the new settings are saved to disk", ('"notify_external_added"' in stored, '"auto_rename_external"' in stored), (True, True))

# ---------------------------------------------------------------------------
# RATIO LIMIT REACHED: the manager stopped a torrent that was seeding
# ---------------------------------------------------------------------------

def seeding(ratio=0.5, limit=0.5):
	torrent = movie(progress=100.0)
	torrent.status, torrent.ratio, torrent.ratio_limit = TorrentStatus.SEEDING, ratio, limit
	return CLIENT.put(torrent)


def ratio_text(torrent):
	return bot.get_text("NOTIFY_RATIO_REACHED", bot.html.escape(torrent.name), bot.decimal(f"{torrent.ratio_limit:g}"))


FakeClient.supports_ratio_limit = True
fresh()
bot_settings.set("notify_ratio_reached", True)
reached, paused_by_hand, no_limit = seeding(), seeding(ratio=0.2), seeding(limit=-1)
states = poll(None)
for torrent in (reached, paused_by_hand, no_limit):
	CLIENT.torrents[torrent.id].status = TorrentStatus.PAUSED
states = poll(states)
check("a torrent stopped at its ratio limit is told, and only that one", texts(), [ratio_text(reached)])
keep = MARKUPS[-1].keyboard[0][0].callback_data
check("the notice offers to keep seeding", keep, bot.build_call("keepSeeding", reached.id))
check("or to close it", MARKUPS[-1].keyboard[0][1].callback_data, bot.build_call("cerrar"))
states = poll(states)
check("a torrent that stays stopped is told once", len(NOTIFIED), 1)
bot.dispatch_callback(1, 7, 1, keep, message_html=ratio_text(reached))
check("keeping it seeding drops the limit and resumes it",
	[c for c in CLIENT.calls if c[0] in ("set_ratio_limit", "resume_torrents")],
	[("set_ratio_limit", [reached.id], -1), ("resume_torrents", [reached.id])])

fresh()
bot_settings.set("notify_ratio_reached", False)
quiet = seeding()
states = poll(None)
CLIENT.torrents[quiet.id].status = TorrentStatus.PAUSED
poll(states)
check("with the setting off nothing is told", NOTIFIED, [])
bot_settings.set("notify_ratio_reached", True)

fresh()
stopped = seeding()
stopped.status = TorrentStatus.PAUSED
states = poll(None)
poll(states)
check("a torrent already stopped at startup is not told", NOTIFIED, [])

# A torrent removed and added again has the id it had: it is a new torrent all the same
fresh(notify_external=True)
bot_settings.set("notify_completed", True)
old = movie(progress=100.0)
old.added_date = 1700000000
CLIENT.put(old)
states = poll(None)
states = poll(states)
check("a torrent the bot already knew is not told", NOTIFIED, [])
del CLIENT.torrents[old.id]
states = poll(states)
again = movie(progress=20.0, torrent_id=old.id)
again.added_date = 1700009000
CLIENT.put(again)
states = poll(states)
check("added again under the same id, it is told as the new torrent it is", len(NOTIFIED), 1)
CLIENT.torrents[old.id].progress = 100.0
states = poll(states)
check("and its completion too", len(NOTIFIED), 2)
CLIENT.torrents[old.id].added_date = 1700009002
states = poll(states)
check("a clock set right by a couple of seconds is not another add", len(NOTIFIED), 2)

# Started by force, the manager does not stop it at its limit: past it and paused by hand, it reached nothing
fresh()
forced = seeding(ratio=3.0, limit=0.5)
forced.forced = True
states = poll(None)
CLIENT.torrents[forced.id].status, CLIENT.torrents[forced.id].forced = TorrentStatus.PAUSED, False
poll(states)
check("a force started torrent paused past its limit is not told as reaching it", NOTIFIED, [])

# A limit already reached when the download ends: it never gets to be seen seeding
fresh()
bot_settings.set("notify_completed", False)
at_once = seeding(ratio=1.2, limit=1.0)
at_once.status, at_once.progress = TorrentStatus.DOWNLOADING, 90.0
states = poll(None)
CLIENT.torrents[at_once.id].status, CLIENT.torrents[at_once.id].progress = TorrentStatus.PAUSED, 100.0
states = poll(states)
check("a torrent stopped at its limit as soon as it finished is told", texts(), [ratio_text(at_once)])
bot_settings.set("notify_completed", True)
fresh()
unfinished = seeding(ratio=1.2, limit=1.0)
unfinished.status, unfinished.progress = TorrentStatus.DOWNLOADING, 50.0
states = poll(None)
CLIENT.torrents[unfinished.id].status = TorrentStatus.PAUSED
poll(states)
check("one paused half way is not", NOTIFIED, [])

# The manager not answering on the poll that sees the stop: looked at again
fresh()
later = seeding()
states = poll(None)
CLIENT.torrents[later.id].status = TorrentStatus.PAUSED
CLIENT.fail_get = TorrentClientError("timeout")
states = poll(states)
check("a stop that cannot be read is not told yet", NOTIFIED, [])
CLIENT.fail_get = None
states = poll(states)
check("it is on the next poll", texts(), [ratio_text(later)])
states = poll(states)
check("and only once", len(NOTIFIED), 1)
fresh()
resumed = seeding()
states = poll(None)
CLIENT.torrents[resumed.id].status = TorrentStatus.PAUSED
CLIENT.fail_get = TorrentClientError("timeout")
states = poll(states)
CLIENT.fail_get = None
CLIENT.torrents[resumed.id].status = TorrentStatus.SEEDING
states = poll(states)
CLIENT.torrents[resumed.id].ratio = 0.1
states = poll(states)
check("one resumed meanwhile is no longer waited for", NOTIFIED, [])
fresh()
never = seeding()
states = poll(None)
CLIENT.torrents[never.id].status = TorrentStatus.PAUSED
CLIENT.fail_get = TorrentClientError("timeout")
for _ in range(bot.STOP_CHECK_TRIES + 3):
	states = poll(states)
tries = len([c for c in CLIENT.calls if c == ("get_torrent", never.id)])
CLIENT.fail_get = None
poll(states)
check("a manager that never answers is not asked for ever", (tries, NOTIFIED), (bot.STOP_CHECK_TRIES, []))

# Automatic removal: the torrent leaves the manager, never its files, and
# the notice offering to keep it seeding gives way to the one telling it


def auto_removed_text(torrent, reason=None):
	reason = reason or bot.get_text("LIMIT_REACHED_RATIO", bot.decimal(f"{torrent.ratio_limit:g}"))
	return bot.with_table(bot.get_text("NOTIFY_AUTO_REMOVED", bot.html.escape(torrent.name), reason), bot.where_rows(torrent.download_dir, torrent.total_size))


def removals():
	return [c for c in CLIENT.calls if c[0] == "remove_torrents"]


bot_settings.set("auto_remove_ratio", True)
bot_settings.set("notify_auto_removed", True)
fresh()
reached, paused_by_hand, no_limit, still_seeding = seeding(), seeding(ratio=0.2), seeding(limit=-1), seeding()
states = poll(None)
for torrent in (reached, paused_by_hand, no_limit):
	CLIENT.torrents[torrent.id].status = TorrentStatus.PAUSED
states = poll(states)
check("a torrent stopped at its ratio limit is removed, and only that one", removals(), [("remove_torrents", [reached.id], False)])
check("without its data", removals()[0][2], False)
check("and the removal is told instead of the ratio notice", texts(), [auto_removed_text(reached)])
check("with nothing to press: the torrent is gone", MARKUPS[-1], None)
check("the others are still there", sorted(CLIENT.torrents), sorted([paused_by_hand.id, no_limit.id, still_seeding.id]))
states = poll(states)
check("a torrent that is gone is not removed again", len(removals()), 1)
check("nor told again", len(NOTIFIED), 1)

fresh()
bot_settings.set("notify_ratio_reached", False)
bot_settings.set("notify_auto_removed", False)
quiet = seeding()
states = poll(None)
CLIENT.torrents[quiet.id].status = TorrentStatus.PAUSED
poll(states)
check("the removal works with both notices off", removals(), [("remove_torrents", [quiet.id], False)])
check("and then nothing is told", NOTIFIED, [])

fresh()
failing = seeding()
states = poll(None)
CLIENT.torrents[failing.id].status = TorrentStatus.PAUSED
CLIENT.fail_remove = TorrentClientError("busy")
poll(states)
CLIENT.fail_remove = None
check("a removal that fails is told even with the notice off", texts(), [bot.get_text(
	"NOTIFY_AUTO_REMOVE_FAILED", bot.html.escape(failing.name), bot.get_text("LIMIT_REACHED_RATIO", bot.decimal(f"{failing.ratio_limit:g}")), "busy")])
check("and logged", any("Cannot remove" in w for w in WARNINGS), True)
check("the torrent stays", failing.id in CLIENT.torrents, True)

fresh()
stopped = seeding()
stopped.status = TorrentStatus.PAUSED
states = poll(None)
poll(states)
check("a torrent already stopped at startup is not removed", removals(), [])

# The seeding time limit (qBittorrent), with no ratio limit in the way


def timed(seeding_time, time_limit=-1):
	torrent = seeding(ratio=0.1, limit=-1)
	torrent.seeding_time, torrent.seeding_time_limit = seeding_time, time_limit
	return torrent


bot_settings.set("notify_auto_removed", True)
fresh()
by_time = timed(7300, time_limit=7200)
short_time = timed(3600, time_limit=7200)
no_limit = timed(9000)
states = poll(None)
for torrent in (by_time, short_time, no_limit):
	CLIENT.torrents[torrent.id].status = TorrentStatus.PAUSED
poll(states)
check("the torrent stopped at its seeding time limit is removed, the ones paused before it are not",
	[c[1][0] for c in removals()], [by_time.id])
check("and its removal tells the limit that stopped it", texts(),
	[auto_removed_text(by_time, bot.get_text("LIMIT_REACHED_TIME", bot.format_eta(7200)))])

bot_settings.set("auto_remove_ratio", False)
fresh()
quiet_time = timed(7300, time_limit=7200)
states = poll(None)
CLIENT.torrents[quiet_time.id].status = TorrentStatus.PAUSED
poll(states)
check("with the removal off, a time limit is not told as a ratio one", (NOTIFIED, removals()), ([], []))
bot_settings.set("auto_remove_ratio", True)

FakeClient.supports_ratio_limit = False
fresh()
unsupported = seeding()
states = poll(None)
CLIENT.torrents[unsupported.id].status = TorrentStatus.PAUSED
poll(states)
check("a manager without ratio limits never removes anything", removals(), [])
FakeClient.supports_ratio_limit = True

# The settings: the switch lives with the limits, and the notices offer the
# one that applies
fresh()
bot_settings.set("auto_remove_ratio", False)
_text, limit_buttons = settings_screen("limits")
check("the limits offer the removal", "toggleSetting|auto_remove_ratio" in limit_buttons, True)
_text, notify_buttons = settings_screen("notify")
check("with it off, the ratio notice is offered", "toggleSetting|notify_ratio_reached" in notify_buttons, True)
check("and not the removal one", "toggleSetting|notify_auto_removed" in notify_buttons, False)
toggle("auto_remove_ratio")
check("the removal turns on", bot_settings.get("auto_remove_ratio"), True)
check("repainting the limits", bot.get_text("SETTINGS_AUTO_REMOVE_RATIO_ON") in EDITS[-1][0], True)
_text, notify_buttons = settings_screen("notify")
check("with it on, the removal notice is offered", "toggleSetting|notify_auto_removed" in notify_buttons, True)
check("instead of the ratio one", "toggleSetting|notify_ratio_reached" in notify_buttons, False)
check("the notices row still counts five", len(bot.available_notices()), 5)
FakeClient.supports_ratio_limit = False
_text, limit_buttons = settings_screen("limits")
check("a manager without ratio limits does not offer the removal", "toggleSetting|auto_remove_ratio" in limit_buttons, False)
check("nor its notice", "notify_auto_removed" in bot.available_notices(), False)
FakeClient.supports_ratio_limit = True
toggle("auto_remove_ratio")
check("the removal turns off", bot_settings.get("auto_remove_ratio"), False)
bot_settings.set("notify_auto_removed", True)
bot_settings.set("notify_ratio_reached", True)
FakeClient.supports_ratio_limit = False

# ---------------------------------------------------------------------------
# LIMITS PER TRACKER: the torrents already there get them when the rule
# changes, the ones that arrive get them once, and a torrent changed by hand
# stays the exception it was made, even after a restart of the bot
# ---------------------------------------------------------------------------

PUBLIC, PRIVATE = "tracker.public.example", "tracker.private.example"


def on_tracker(*trackers, torrent_id=None):
	torrent = movie(progress=100.0, torrent_id=torrent_id)
	torrent.status, torrent.trackers = TorrentStatus.SEEDING, list(trackers)
	return CLIENT.put(torrent)


def limit_calls():
	return [c for c in CLIENT.calls if c[0] in ("set_ratio_limit", "set_torrent_speed_limit")]


def restart_bot():
	"""What survives a restart is on disk: forget what is held in memory"""
	bot.tracker_limits.reset_for_tests()


FakeClient.supports_ratio_limit = True
FakeClient.supports_torrent_speed_limit = True
bot_settings.set("notify_ratio_reached", False)
bot_settings.set("tracker_limits", {})
bot.tracker_limits.prune([])
fresh()
public_old, private_old = on_tracker(PUBLIC), on_tracker(PRIVATE)
states = poll(None)
check("with no rule the monitor touches no limit", limit_calls(), [])

check("a new rule is applied to the torrents the tracker already has", bot.set_tracker_rule(PUBLIC, "ratio", 0.5), 1)
check("and only the value that changed, only to that tracker", limit_calls(), [("set_ratio_limit", [public_old.id], 0.5)])
CLIENT.calls.clear()
bot.set_tracker_rule(PUBLIC, "up", 50)
check("another value of the rule is applied on its own", limit_calls(), [("set_torrent_speed_limit", [public_old.id], "up", 50)])
check("the rule is a setting", bot_settings.get("tracker_limits"), {PUBLIC: {"ratio": 0.5, "down": 0, "up": 50}})

CLIENT.calls.clear()
states = poll(states)
check("the torrents that already got the rule are left alone by the monitor", limit_calls(), [])

arrived = on_tracker(PUBLIC)
other = on_tracker(PRIVATE)
states = poll(states)
check("a torrent that arrives gets every value the rule sets, and only those",
	limit_calls(), [("set_ratio_limit", [arrived.id], 0.5), ("set_torrent_speed_limit", [arrived.id], "up", 50)])
check("it really has them", (CLIENT.torrents[arrived.id].ratio_limit, CLIENT.torrents[arrived.id].upload_limit), (0.5, 50))

CLIENT.calls.clear()
CLIENT.set_ratio_limit([arrived.id], -1)  # The user makes it an exception from its screen
CLIENT.calls.clear()
states = poll(poll(states))
check("a torrent changed by hand is not set back by the monitor", (limit_calls(), CLIENT.torrents[arrived.id].ratio_limit), ([], -1))

restart_bot()
while_down = on_tracker(PUBLIC)
states = poll(None)
check("after a restart only the torrent added while the bot was down gets the rule",
	limit_calls(), [("set_ratio_limit", [while_down.id], 0.5), ("set_torrent_speed_limit", [while_down.id], "up", 50)])
check("and the exception is still one", CLIENT.torrents[arrived.id].ratio_limit, -1)

# Removed and added again, a torrent has its id but none of the limits it had
CLIENT.torrents[while_down.id].added_date = 1700000000
states = poll(states)
del CLIENT.torrents[while_down.id]
states = poll(states)
back = on_tracker(PUBLIC, torrent_id=while_down.id)
back.added_date = 1700009000
CLIENT.calls.clear()
states = poll(states)
check("a torrent added again under its old id gets the rule of its tracker again",
	limit_calls(), [("set_ratio_limit", [back.id], 0.5), ("set_torrent_speed_limit", [back.id], "up", 50)])

CLIENT.calls.clear()
unannounced = on_tracker()  # A magnet the manager has not announced yet: no tracker known
states = poll(states)
check("a torrent with no tracker known yet gets nothing", limit_calls(), [])
CLIENT.torrents[unannounced.id].trackers = [PUBLIC]
states = poll(states)
check("it gets the rule once its tracker shows up",
	limit_calls(), [("set_ratio_limit", [unannounced.id], 0.5), ("set_torrent_speed_limit", [unannounced.id], "up", 50)])

CLIENT.calls.clear()
CLIENT.fail_limits = TorrentClientError("busy")
failing = on_tracker(PUBLIC)
states = poll(states)
check("a failure is told in the log", any(PUBLIC in w for w in WARNINGS), True)
CLIENT.fail_limits = None
CLIENT.calls.clear()
states = poll(states)
check("and the rule is tried again on the next poll",
	limit_calls(), [("set_ratio_limit", [failing.id], 0.5), ("set_torrent_speed_limit", [failing.id], "up", 50)])

CLIENT.calls.clear()
both = on_tracker(PRIVATE, PUBLIC)
states = poll(states)
check("a torrent on several trackers follows the first one with a rule", limit_calls()[0], ("set_ratio_limit", [both.id], 0.5))
CLIENT.calls.clear()
bot.set_tracker_rule(PRIVATE, "ratio", -1)
check("its main tracker wins once it has a rule", limit_calls(), [("set_ratio_limit", [private_old.id, other.id, both.id], -1)])
CLIENT.calls.clear()
check("deleting a rule can hand its torrents back to the manager", bot.delete_tracker_rule(PRIVATE, restore=True), 3)
check("only the values the rule set go back", limit_calls(), [("set_ratio_limit", [private_old.id, other.id, both.id], None)])
CLIENT.calls.clear()
states = poll(states)
check("with the main rule gone, the torrent follows the next one", limit_calls(),
	[("set_ratio_limit", [both.id], 0.5), ("set_torrent_speed_limit", [both.id], "up", 50)])
CLIENT.calls.clear()
check("or leave them as they are", bot.delete_tracker_rule(PUBLIC, restore=False), 0)
check("touching nothing", limit_calls(), [])
on_tracker(PUBLIC)
poll(states)
check("and the torrents that arrive afterwards get nothing", limit_calls(), [])
check("no rule is left", bot_settings.get("tracker_limits"), {})

# The screens
fresh()
public_one = on_tracker(PUBLIC)
key = bot.tracker_limits.tracker_key(PUBLIC)
EDITS.clear()
bot.dispatch_callback(1, 7, 1, bot.build_call("settings", "tlimits"))
check("the settings list the rules, empty at first", bot.get_text("TRACKER_LIMITS_EMPTY") in EDITS[-1][0], True)
bot.dispatch_callback(1, 7, 1, bot.build_call("tlAdd"))
pick = [b.callback_data for row in EDITS[-1][1].keyboard for b in row]
check("adding one offers the trackers in use", bot.build_call("tlRule", key) in pick, True)
bot.dispatch_callback(1, 7, 1, bot.build_call("tlRule", key))
check("a tracker without rule shows its torrents and no delete button",
	(bot.get_text("TRACKER_LIMITS_COUNT", 1) in EDITS[-1][0],
	bot.build_call("tlDel", key) in [b.callback_data for row in EDITS[-1][1].keyboard for b in row]), (True, False))
bot.dispatch_callback(1, 7, 1, bot.build_call("tlRatio", key, "1"))
check("pressing a ratio applies it and says to how many", bot.get_text("TRACKER_LIMITS_APPLIED", 1) in EDITS[-1][0], True)
check("the torrent has it", CLIENT.torrents[public_one.id].ratio_limit, 1)
filter_key = "t" + bot.new_tracker_context(PUBLIC)
text, markup = bot.build_mass_menu(filter_key, 0)
calls = [b.callback_data for row in markup.keyboard for b in row]
check("the actions on all of a tracker filter lead to its limits", bot.build_call("tlRule", key, filter_key) in calls, True)
check("instead of the ratio of all", bot.build_call("mass", "ratio", filter_key) in calls, False)
text, markup = bot.build_mass_menu("all", 0)
check("which the other filters keep", bot.build_call("mass", "ratio", "all") in [b.callback_data for row in markup.keyboard for b in row], True)
_, markup = bot.build_settings()
check("the settings group every limit under one row", [b.callback_data for row in markup.keyboard for b in row][0], bot.settings_call("limits"))
_, markup = bot.build_settings("limits")
check("speed, ratio and tracker limits, the removal at the ratio, then back to the main settings", [b.callback_data for row in markup.keyboard for b in row],
	[bot.settings_call("speed"), bot.settings_call("ratio"), bot.settings_call("tlimits"), bot.build_call("toggleSetting", "auto_remove_ratio"),
	bot.settings_call(), bot.build_call("cerrar")])
for sub in ("speed", "ratio", "tlimits"):
	_, markup = bot.build_settings(sub)
	check(f"the {sub} screen goes back to the limits", markup.keyboard[-1][0].callback_data, bot.settings_call("limits"))
text, markup = bot.build_tracker_rule_screen(PUBLIC, filter_key)
check("and back to that list", markup.keyboard[-1][0].callback_data, bot.build_call("list", filter_key, 0))
text, _ = bot.build_ratio_screen(CLIENT.get_torrent(public_one.id), "all", 0)
check("the limits of a torrent tell that its tracker has some", bot.get_text("LIMITS_FROM_TRACKER", PUBLIC) in text, True)
bot.dispatch_callback(1, 7, 1, bot.build_call("tlDelOk", key, "0"))
check("the rule can be deleted from its screen", bot_settings.get("tracker_limits"), {})
bot.dispatch_callback(1, 7, 1, bot.build_call("tlRule", "deadbeef"))
check("a button of a tracker that is gone says so", EDITS[-1][0], bot.get_text("TRACKER_LIMITS_GONE"))

FakeClient.supports_ratio_limit = False
FakeClient.supports_torrent_speed_limit = False
bot_settings.set("tracker_limits", {PUBLIC: {"ratio": 0.5, "down": 0, "up": 0}})
CLIENT.calls.clear()
poll(poll(None))
check("a manager without limits per torrent never gets them", limit_calls(), [])
check("nor the settings screen", bot.build_settings("tlimits")[0], bot.build_settings("main")[0])
bot_settings.set("tracker_limits", {})

# Every text the new settings use exists in both languages, with the same placeholders
import json
import re
locales = {lang: json.load(open(os.path.join(REPO, "locale", f"{lang}.json"), encoding="utf-8")) for lang in ("es", "en")}
for key in ("BUTTON_SETTING_AUTO_REPLACE", "SETTINGS_AUTO_REPLACE", "REPLACE_MODE_AUTO", "REPLACE_MODE_ASK",
			"REPLACE_HINT_AUTO", "REPLACE_HINT_ASK", "REPLACE_OFFER", "BUTTON_REPLACE", "REPLACE_CONFIRM", "ADD_REPLACE_OFFER",
			"BUTTON_REPLACE_CONFIRM", "REPLACING", "REPLACED", "REPLACED_NOT_RENAMED", "BUTTON_REPLACE_SKIP",
			"REPLACED_NAMED", "REPLACED_BY_HAND", "REPLACE_GOES", "REPLACE_STAYS", "REPLACE_STAYS_NAMED", "REPLACE_NEW_NAME", "REPLACE_NOTHING", "REPLACE_FAILED",
			"BUTTON_SETTING_NOTIFY_EXTERNAL", "BUTTON_SETTING_AUTO_RENAME_EXTERNAL", "BUTTON_SETTING_AUTO_RENAME_FILES",
			"NOTIFY_EXTERNAL_ADDED", "SETTINGS_AUTO_RENAME", "SETTINGS_AUTO_RENAME_ON", "AUTO_RENAME_SCOPE_TORRENT",
			"AUTO_RENAME_SCOPE_FILES", "AUTO_RENAME_SOURCE_BOT", "AUTO_RENAME_SOURCE_ALL",
			*[k for k in locales["es"] if "TRACKER_LIMITS" in k], "LIMITS_FROM_TRACKER", "SETTINGS_ROW_LIMITS", "SETTINGS_LIMITS_TITLE", "SETTINGS_LIMITS_HELP",
			"BUTTON_MASS_LIMITS", "MASS_LIMITS_TITLE", "MASS_RATIO_HINT", "MASS_LIMITS_ASK_DOWN", "MASS_LIMITS_ASK_UP", "MASS_DONE_DOWN", "MASS_DONE_UP"):
	check(f"{key} exists in both languages", all(key in texts_ for texts_ in locales.values()), True)
	check(f"{key} has the same placeholders in both languages",
		sorted(re.findall(r"\$\d", locales["es"].get(key, ""))), sorted(re.findall(r"\$\d", locales["en"].get(key, ""))))
check("both languages have exactly the same keys", sorted(locales["es"]), sorted(locales["en"]))

# ---------------------------------------------------------------------------
# REVIEW FIXES: each block is a bug that was reproduced before it was fixed
# ---------------------------------------------------------------------------

# A recheck is not a download: qBittorrent and Deluge give the progress of the
# check while it runs, so a finished torrent goes 100 -> 0 -> 100
for label, steps in (("qBittorrent", [(TorrentStatus.CHECKING, 0.0), (TorrentStatus.CHECKING, 37.0)]),
					("Deluge", [(TorrentStatus.QUEUED, 0.0), (TorrentStatus.CHECKING, 0.0)])):
	fresh()
	rechecked = CLIENT.put(movie(progress=100.0))
	rechecked.status = TorrentStatus.SEEDING
	states = poll(None)
	for status, progress in steps + [(TorrentStatus.SEEDING, 100.0)]:
		rechecked.status, rechecked.progress = status, progress
		states = poll(states)
	check(f"[{label}] a recheck of a finished torrent is not a new completion", texts(), [])

fresh()
states = poll(None)
checked = CLIENT.put(movie(progress=0.0))
checked.status = TorrentStatus.CHECKING
states = poll(states)
checked.status, checked.progress = TorrentStatus.SEEDING, 100.0
states = poll(states)
check("data that was already there, checked complete, is not announced as downloaded", texts(), [])

fresh()
states = poll(None)
queued = CLIENT.put(movie(progress=0.0))
queued.status = TorrentStatus.QUEUED
states = poll(states)
queued.status, queued.progress = TorrentStatus.SEEDING, 100.0
states = poll(states)
check("a queued download that finishes is announced", texts(), [completed_text(queued.name)])

fresh()
nothing_wanted = CLIENT.put(movie(progress=10.0))
states = poll(None)
nothing_wanted.progress, nothing_wanted.total_size = 100.0, 0  # Deluge with every file left out
states = poll(states)
check("a torrent with every file left out is not announced as finished", texts(), [])

# Replacing: a torrent that is not a whole copy never deletes the previous one
fresh(auto_rename=True, auto_replace=True)
old = old_copy(name=SERIES_RENAMED)
partial = CLIENT.put(series())
partial.file_priorities = {f"{SERIES_NAME}/Show.Name.S02E02.1080p.mkv": bot.FILE_SKIP}
states = finish(partial, poll(None))
check("a pack with episodes left out never replaces the previous one", removals(), [])
check("it is only announced as completed", texts(), [completed_text(partial.name)])
fresh(auto_rename=True)
old = old_copy(name=SERIES_RENAMED)
partial = CLIENT.put(series())
partial.file_priorities = {f"{SERIES_NAME}/Show.Name.S02E02.1080p.mkv": bot.FILE_SKIP}
states = finish(partial, poll(None))
check("nor is it offered to replace it", texts(), [completed_text(partial.name)])
fresh(auto_rename=True, auto_replace=True)
old = old_copy(name=SERIES_RENAMED)
old.files = [(f"{SERIES_RENAMED}/Show.Name.S02E{n:02d}.mkv", 400, True) for n in range(1, 9)]
smaller = CLIENT.put(series())
states = finish(smaller, poll(None))
check("a torrent with fewer videos never replaces one with more", removals(), [])

# A manager busy right after the delete does not leave the replace half done
fresh(auto_rename=True, auto_replace=True)
old = old_copy()
new = CLIENT.put(movie())
_real_client_remove = CLIENT.remove_torrents
_real_client_get = CLIENT.get_torrent
busy = [0]


def remove_then_busy(torrent_ids, delete_data=False):
	_real_client_remove(torrent_ids, delete_data)
	busy[0] = 3


def busy_get(torrent_id):
	if busy[0] > 0:
		busy[0] -= 1
		raise TorrentClientError("busy deleting")
	return _real_client_get(torrent_id)


CLIENT.remove_torrents = remove_then_busy
CLIENT.get_torrent = busy_get
states = finish(new, poll(None))
CLIENT.get_torrent = _real_client_get
CLIENT.remove_torrents = _real_client_remove
check("a manager busy right after the delete does not stop the rename", CLIENT.torrents[new.id].name, MOVIE_RENAMED)
check("nor the notice of what was done", completed_replacing_text([old]) in texts(), True)

# Each subtitle is renamed once, with the video it goes with: the longest
# name of its folder, the first one on a tie
folder = "Show.Name.S01.1080p"
subs_torrent = TorrentInfo(id=new_id(), name=folder, status=TorrentStatus.SEEDING, progress=100, total_size=1, download_dir="/d", files=[
	(f"{folder}/Show.Name.S01E01.1080p.mkv", 400, True), (f"{folder}/Show.Name.S01E01.1080p.mp4", 400, True),
	(f"{folder}/Show.Name.S01E01.1080p.srt", 1, True)])
subtitle_plan = [old for old, _ in bot.build_rename_plan(subs_torrent)[0] if old.endswith(".srt")]
check("a subtitle two videos share is renamed once", subtitle_plan, [f"{folder}/Show.Name.S01E01.1080p.srt"])
videos = ["Films/Alien.mkv", "Films/Alien Resurrection.mkv"]
check("a subtitle goes with the longest name it matches", bot.subtitle_owner("Films/Alien Resurrection.es.srt", videos), videos[1])
check("and the shorter one keeps its own", bot.subtitle_owner("Films/Alien.es.srt", videos), videos[0])

# A rule change that fails while the retry of another one runs stays queued
bot_settings.set("tracker_limits", {"t.org": {"ratio": 2.0, "down": 100, "up": 0}})
bot._rule_retries.clear()
bot._rule_retries["t.org"] = {"ratio"}
_real_apply_rule_fields = bot.apply_rule_fields
applied_fields = []


def apply_while_another_fails(ids, rule, fields):
	applied_fields.append(list(fields))
	if len(applied_fields) == 1:
		with bot._rule_retries_lock:
			bot._rule_retries.setdefault("t.org", set()).add("down")


bot.apply_rule_fields = apply_while_another_fails
bot.retry_failed_rule_changes([])
check("the retried field is done, the one failing meanwhile is kept", bot._rule_retries, {"t.org": {"down"}})
bot.retry_failed_rule_changes([])
check("and it is applied on the next round", (applied_fields[-1], bot._rule_retries), (["down"], {}))
bot.apply_rule_fields = _real_apply_rule_fields
bot_settings.set("tracker_limits", {})

# ---------------------------------------------------------------------------
# STARTING WITHOUT THE MANAGER: the monitor connects and tells it
# ---------------------------------------------------------------------------

from torrent_clients import LazyClient
from torrent_clients.lazy import RETRY_SECONDS

fresh(notify_external=True, notify_completed=True)
_real_client = bot.client
_lazy_clock = [0.0]
_manager_up = [False]
def _lazy_factory():
	if not _manager_up[0]:
		raise TorrentClientError("Cannot connect to Fake: Connection refused")
	return CLIENT
bot.client = LazyClient(_lazy_factory, FakeClient, clock=lambda: _lazy_clock[0])
_real_mover_tick = bot.auto_mover_tick
mover_ticks = []
bot.auto_mover_tick = lambda: mover_ticks.append(1)
monitor = bot.new_monitor()
for _ in range(3):
	bot.monitor_pass(monitor)
	_lazy_clock[0] += RETRY_SECONDS
check("down at start: the monitor tells nothing while the manager does not answer", NOTIFIED, [])
check("and logs the wait once, not on every pass", len([w for w in WARNINGS if "Torrent monitor" in w]), 1)
check("and the mover does not run", (mover_ticks, monitor["states"]), ([], None))
done = CLIENT.put(movie(progress=100.0))
CLIENT.put(movie(name="Other.Movie.2020.mkv"))
_manager_up[0] = True
bot.monitor_pass(monitor)
check("once it answers, the connection is told with the torrents there",
	texts(), [bot.get_text("CLIENT_CONNECTED", "Fake 1.0")])
check("and what was there is the baseline: nothing else is told", len(NOTIFIED), 1)

# A manager that has just started may list only part of its torrents at first
def had_already(torrent, ago=3600):
	"""A torrent the manager says it had before the bot first listed it"""
	torrent.added_date = time.time() - ago
	return torrent


NOTIFIED.clear()
late_ones = [CLIENT.put(had_already(movie(name=f"Late.{i}.2020.mkv", progress=100.0))) for i in range(3)]
bot.monitor_pass(monitor)
bot.monitor_pass(monitor)  # A pass with nothing new in between does not end it
late_ones += [CLIENT.put(had_already(movie(name=f"Later.{i}.2020.mkv", progress=100.0))) for i in range(3)]
bot.monitor_pass(monitor)
check("torrents a just started manager lists late, over several passes, join the baseline silently; the connection is told once",
	NOTIFIED, [])
check("and are remembered", all(t.id in monitor["states"] for t in late_ones), True)
# What comes in meanwhile is new: Sonarr sends what it was holding as soon as the manager is back
sent = CLIENT.put(movie(name="Sent.Meanwhile.2021.mkv", progress=100.0))
sent.added_date = time.time()
undated = CLIENT.put(movie(name="Undated.2021.mkv"))
bot.monitor_pass(monitor)
check("a torrent added while the baseline settles is told as external, and so is one that does not say when it was added",
	count_external(), 2)
check("and its completion is told", completed_text(sent.name) in texts(), True)
NOTIFIED.clear()
recent = CLIENT.put(had_already(movie(name="Just.Before.2021.mkv"), ago=bot.BASELINE_CLOCK_MARGIN // 2))
bot.monitor_pass(monitor)
check("one added just before the baseline, by a clock that may not be the bot's, is told rather than missed", count_external(), 1)
NOTIFIED.clear()
for _ in range(bot.BASELINE_SETTLE_POLLS):
	bot.monitor_pass(monitor)
CLIENT.put(had_already(movie(name="Old.But.Seen.Late.2019.mkv")))
bot.monitor_pass(monitor)
check("the baseline settles for a while only: after it a torrent first seen is told, whatever its date", count_external(), 1)

# A torrent the bot adds while the baseline settles is still the bot's
fresh(notify_external=True)
bot.client = LazyClient(lambda: CLIENT, FakeClient, clock=lambda: _lazy_clock[0])
bot.client.connect()  # As the bot does when it starts
monitor = bot.new_monitor()
check("up at start: nothing to tell about the connection", monitor["tell_connected"], False)
bot.monitor_pass(monitor)
added = bot_add(movie(progress=100.0))
CLIENT.put(movie(name="Added.Outside.2020.mkv")).added_date = time.time()
# A manager started just before the bot answers at once and is still loading its torrents
CLIENT.put(had_already(movie(name="Late.Listed.2020.mkv", progress=100.0)))
bot.monitor_pass(monitor)
check("a finished torrent the bot added right after starting is told", completed_text(added.name) in texts(), True)
check("and one added from outside right after starting is told too", count_external(), 1)
check("but not one the manager already had and listed late", completed_text("Late.Listed.2020.mkv") in texts(), False)

# While settling, what the bot adds is still the bot's
fresh(notify_external=True)
_manager_up[0] = False
bot.client = LazyClient(_lazy_factory, FakeClient, clock=lambda: _lazy_clock[0])
_lazy_clock[0] += RETRY_SECONDS
monitor = bot.new_monitor()
bot.monitor_pass(monitor)
_manager_up[0] = True
_lazy_clock[0] += RETRY_SECONDS
bot.monitor_pass(monitor)
NOTIFIED.clear()
added = bot_add(movie(progress=100.0))
CLIENT.put(had_already(movie(name="Late.Listed.2020.mkv")))
bot.monitor_pass(monitor)
check("while settling, a finished torrent the bot added is still told", completed_text(added.name) in texts(), True)
check("and the late listed one is not told as external", count_external(), 0)

# What the startup message says when the manager is not there: wait, or fix the configuration
from torrent_clients import LoginRefusedError
def startup_text(error):
	def failing():
		raise error
	NOTIFIED.clear()
	bot.client = LazyClient(failing, FakeClient, clock=lambda: _lazy_clock[0])
	_lazy_clock[0] += 2 * 3600
	try:
		bot.client.connect()
	except TorrentClientError:
		pass
	bot.send_startup_message()
	return texts()[0]
def startup_key(error):
	text = startup_text(error)
	return [key for key in ("STARTUP_MESSAGE_WAITING", "STARTUP_MESSAGE_REFUSED")
			if text == bot.get_text(key, bot.VERSION, bot.html.escape(str(error)))]
check("a manager that does not answer yet: the bot waits for it",
	startup_key(TorrentClientError("Cannot connect to Transmission at tr:9091: Connection refused")), ["STARTUP_MESSAGE_WAITING"])
check("a NAS whose Download Station has not started yet is waited for too, not told as a wrong password",
	startup_key(TorrentClientError("Download Station is not installed or not running on this NAS")), ["STARTUP_MESSAGE_WAITING"])
check("a refused login: the user is told to check the configuration",
	startup_key(LoginRefusedError("qBittorrent login failed (HTTP 403)")), ["STARTUP_MESSAGE_REFUSED"])
check("whatever words the error has", startup_key(LoginRefusedError("Cannot connect: timed out")), ["STARTUP_MESSAGE_REFUSED"])

bot.client = _real_client
bot.auto_mover_tick = _real_mover_tick

# ---------------------------------------------------------------------------
# REPLACING ASKED IN THE ADD MESSAGE
# ---------------------------------------------------------------------------

def added(torrent, **context):
	"""The add message of a torrent, and its buttons by command"""
	text, markup = bot.added_message(CLIENT.get_torrent(torrent.id), **context)
	return text, markup, {b.callback_data.split("|")[0]: b for row in (markup.keyboard if markup else []) for b in row}


def answer(call, text, markup):
	if call.split("|")[0] in bot.ADD_REPLACE_COMMANDS:
		bot.edit_message(1, 100, text, markup)  # In the chat, as it is when it is pressed
	EDITS.clear()
	bot.dispatch_callback(1, 100, 1, call, message_html=text, message_markup=markup)
	return EDITS[-1]


def asks(text):
	return bot.get_text("ADD_REPLACE_OFFER").split("$")[0].strip() in text


fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
check("adding a new copy of something asks whether to replace it", (asks(text), sorted(by)), (True, ["addRep", "addRepNo"]))
check("naming what would be deleted, where it is and when", bot.replace_items([old]) in text and bot.get_text("REPLACE_WHEN_DOWNLOADED") in text, True)
check("in blue, as what the bot works out by itself", (by["addRep"].style, by["addRepNo"].style), ("primary", None))
check("without saying as well that it will be asked later", bot.get_text("REPLACE_HINT_ASK", bot.html.escape(MOVIE_RENAMED)) in text, False)
check("the buttons fit", all(len(b.callback_data.encode()) <= bot.MAX_CALLBACK_DATA_BYTES for b in by.values()), True)
check("asking deletes and schedules nothing", (removals(), bot.pending_replaces.entries()), ([], {}))
told, left = answer(by["addRep"].callback_data, text, markup)
check("saying yes schedules it and deletes nothing yet", (removals(), bot.pending_replaces.get(new.id)["old"], left), ([], [old.id], None))
check("told in the place of the question, under what the message said", (asks(told), told.startswith(text.split("\n\n")[0]), bot.get_text("REPLACE_WHEN_DOWNLOADED") in told), (False, True, True))
finish(new, poll(None))
check("and it is done when the download finishes, told once", (removals(), CLIENT.torrents[new.id].name, len(texts())), ([("remove_torrents", [old.id], True)], MOVIE_RENAMED, 1))

fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
told, left = answer(by["addRepNo"].callback_data, text, markup)
check("saying no keeps both and says it is not asked again", (told.endswith(bot.get_text("ADD_REPLACE_KEPT")), asks(told), left), (True, False, None))
bot.pending_replaces.reset_for_tests()  # As after a restart: read back from the file
finish(new, poll(None))
check("nor is it on completion", (texts(), MARKUPS, removals()), ([completed_text(new.name)], [None], []))
check("a torrent added again is asked about again", bot.pending_replaces.is_declined("x", 100), False)
bot.pending_replaces.decline("x", 100)
check("the same add is not", (bot.pending_replaces.is_declined("x", 102), bot.pending_replaces.is_declined("x", 5000)), (True, False))

fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
finish(new, poll(None))
check("with no answer it is asked on completion", button_calls(MARKUPS[-1]), [f"replace|{new.id}", f"replaceSkip|{new.id}"])
told, left = answer(by["addRep"].callback_data, text, markup)
check("the first question decides nothing any more", (removals(), bot.pending_replaces.entries(), asks(told), left), ([], {}, False, None))

# Answered between finishing and the poll that tells it: done and told by that poll, with no second question
fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
states = poll(None)
text, markup, by = added(new)
new.progress = 100.0
new.files = [(p, size, True) for p, size, _ in new.files]
told, left = answer(by["addRep"].callback_data, text, markup)
poll(states)
check("a yes just after it finished is done by the next poll, which asks nothing", (left, removals(), len(texts()), MARKUPS), (None, [("remove_torrents", [old.id], True)], 1, [None]))

# With no completion notice the question stays: answered days later, it is confirmed before deleting
fresh(auto_rename=True, notify_completed=False)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
finish(new, poll(None))
told, left = answer(by["addRep"].callback_data, text, markup)
check("one answered long after it finished is confirmed before deleting", (removals(), button_calls(left)[0][:10]), ([], "replaceOk|"))

fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
bot.action_contexts.clear()
told, left = answer(by["addRep"].callback_data, text, markup)
check("an expired question is asked again with what there is now", (asks(told), told.count(old.name), bot.pending_replaces.entries()), (True, 1, {}))
CLIENT.torrents.pop(old.id)
told, left = answer(button_calls(left)[0], told, left)
check("and one whose old torrent has gone says so", told.endswith(bot.get_text("REPLACE_NOTHING")), True)

for label, settings, build in (("done on its own when it finishes", {"auto_replace": True}, movie),
							("a magnet with no files yet", {}, lambda: magnet(MOVIE_NAME))):
	fresh(auto_rename=True, **settings)
	old_copy()
	new = CLIENT.put(build())
	check(f"{label} is not asked about when added", added(new)[2], {})
fresh(auto_rename=True)
bot_settings.set("replace_enabled", False)
old_copy()
check("nor is anything with the replacement off", added(CLIENT.put(movie()))[2], {})
fresh(auto_rename=True)
check("nor what is not a copy of anything", added(CLIENT.put(movie()))[2], {})

# Files left out after saying yes: what is there is no whole copy any more
fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
answer(by["addRep"].callback_data, text, markup)
new.file_priorities = {new.files[0][0]: bot.FILE_SKIP}
finish(new, poll(None))
check("leaving files out calls the replacement off, and nothing is deleted",
	(removals(), bot.pending_replaces.entries(), bot.get_text("REPLACE_CANCELLED_PARTIAL", bot.names_text([old.name])) in "".join(texts())), ([], {}, True))

# Called off from the torrent screen before it finishes: that was the answer
fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
answer(by["addRep"].callback_data, text, markup)
bot.cancel_pending_of(new.id)
finish(new, poll(None))
check("a replacement called off is not asked about again", (texts(), removals()), ([completed_text(new.name)], []))

# What the review before 1.19.0 found
def tap(call, text, markup, message_id=100):
	EDITS.clear()
	bot.dispatch_callback(1, message_id, 1, call, message_html=text, message_markup=markup)
	return EDITS[-1]


def painted(**settings):
	fresh(auto_rename=True, **settings)
	olds, torrent = old_copy(), CLIENT.put(movie())
	message, keyboard, by_command = added(torrent)
	bot.edit_message(1, 100, message, keyboard)
	return olds, torrent, message, keyboard, by_command


old, new, text, markup, by = painted()
yes = tap(by["addRep"].callback_data, text, markup)
check("a second tap leaves the answer told, and what it did", (tap(by["addRep"].callback_data, text, markup)[0], len(bot.pending_replaces.entries())), (yes[0], 1))
late = tap(by["addRepNo"].callback_data, text, markup)
check("a stale no on a message already answered does not lie: it tells it is scheduled", (late[0], len(bot.pending_replaces.entries())), (yes[0], 1))
bot.edit_message(1, 100, text, markup)
check("a late paint of an answered message shows the answer, not the question", EDITS[-1], (yes[0], None))
press("replaceSkip", new.id)
check("keeping both in a notice calls off what was scheduled", bot.pending_replaces.entries(), {})
finish(new, poll(None))
check("and nothing is deleted", removals(), [])

old, new, text, markup, by = painted()
check("a button of another message about the same torrent decides nothing", (asks(tap(by["addRep"].callback_data, text, markup, message_id=77)[0]), bot.pending_replaces.entries()), (False, {}))

for where, call_off in (("the list of the settings", lambda: press("rpDrop", bot.new_action_context("s", ids=[str(new.id)]), 0)),
						("the screen of the old one", lambda: bot.cancel_pending_of(old.id))):
	old, new, text, markup, by = painted()
	tap(by["addRep"].callback_data, text, markup)
	bot_settings.set("auto_replace", True)
	call_off()
	finish(new, poll(None))
	check(f"called off from {where}, not even the automatic one deletes it", (removals(), bot.pending_replaces.entries()), ([], {}))

# Removed and added again: the answer given since stays
fresh(auto_rename=True)
old, new = old_copy(), CLIENT.put(movie())
new.added_date = 1000000
states = poll(None)
new.added_date = 1000500
text, markup, by = added(new)
bot.edit_message(1, 100, text, markup)
tap(by["addRep"].callback_data, text, markup)
states = poll(states)
check("a yes given right after adding it again is kept", list(bot.pending_replaces.entries()), [str(new.id)])
new.added_date = 1002000
poll(states)
check("one from before adding it again is not", bot.pending_replaces.entries(), {})

# Accepted when it was a whole copy: picking another by hand does not lift that
fresh(auto_rename=True)
old, other, new = old_copy(), CLIENT.put(movie(name="Other.Film.1999.mkv", progress=100.0)), CLIENT.put(movie())
bot.schedule_replace(new, [old])
new.file_priorities = {new.files[0][0]: bot.FILE_SKIP}
check("a second scheduling keeps the protection of the first", bot.schedule_replace(new, [other])["whole"], True)

# The suggestions have a switch of their own: off, nothing is offered, and the
# automatic replacement and the one by hand go on
fresh(auto_rename=True)
press("toggleSetting", "replace_suggest")
check("the switch is on the screen of the replacement, and says what is done now",
	(bot.replace_suggest_enabled(), "toggleSetting|replace_suggest" in calls_of(EDITS[-1][1]), bot.get_text("REPLACE_MODE_NO_SUGGEST") in EDITS[-1][0]), (False, True, True))
old, new = old_copy(), CLIENT.put(movie())
text, markup, by = added(new)
check("off, adding a torrent offers nothing nor says it will", (by, asks(text), bot.get_text("REPLACE_HINT_ASK", bot.html.escape(MOVIE_RENAMED)) in text), ({}, False, False))
finish(new, poll(None))
check("nor does the completion", (texts(), MARKUPS), ([completed_text(new.name)], [None]))
check("by hand it is still there", "rpAsk" in [c.split("|")[0] for c in calls_of(bot.build_detail(new.id, "al", 0)[1])], True)
fresh(auto_rename=True, auto_replace=True)
bot_settings.set("replace_suggest", False)
old, new = old_copy(), CLIENT.put(movie())
finish(new, poll(None))
check("and the automatic one too", removals(), [("remove_torrents", [old.id], True)])

# Only one place to answer at a time: asked again on completion, the add
# message loses its question. Its buttons could say the opposite of the notice's
def shown_question(**settings):
	"""An add message with its question, as it is painted in the chat"""
	fresh(auto_rename=True, **settings)
	olds, torrent = old_copy(), CLIENT.put(movie())
	message, keyboard, by_command = added(torrent)
	bot.edit_message(1, 100, message, keyboard)
	EDITS.clear()
	return olds, torrent, message, keyboard, by_command


old, new, text, markup, by = shown_question()
bot.pending_replaces.reset_for_tests()  # The bot restarted meanwhile
finish(new, poll(None))
check("asked again on completion, the add message loses its question and its buttons",
	(len(EDITS), asks(EDITS[0][0]), EDITS[0][0] == text.split("\n\n")[0], EDITS[0][1]), (1, False, True, None))
check("and the notice is the only one that asks", [button_calls(m) for m in MARKUPS], [[f"replace|{new.id}", f"replaceSkip|{new.id}"]])
bot.edit_message(1, 100, text, markup)
check("a late paint of that message does not bring it back", (asks(EDITS[-1][0]), EDITS[-1][1]), (False, None))

for command in ("addRep", "addRepNo"):
	old, new, text, markup, by = shown_question()
	answer(by[command].callback_data, text, markup)
	EDITS.clear()
	finish(new, poll(None))
	check(f"[{command}] once answered, completing leaves the add message as it is", EDITS, [])

old, new, text, markup, by = shown_question()
bot.schedule_and_tell(new, [old])
check("decided from the torrent screen, the add message stops asking", (len(EDITS), asks(EDITS[-1][0]), EDITS[-1][1]), (1, False, None))

old, new, text, markup, by = shown_question()
CLIENT.torrents.pop(old.id)
finish(new, poll(None))
check("nor does it go on asking when there is nothing left to replace", (asks(EDITS[-1][0]), EDITS[-1][1], texts()), (False, None, [completed_text(new.name)]))

old, new, text, markup, by = shown_question(notify_completed=False)
finish(new, poll(None))
check("with no completion notice to ask in, the question stays where it is", (EDITS, NOTIFIED), ([], []))

old, new, text, markup, by = shown_question()
markup.row(bot.InlineKeyboardButton("d", callback_data="serDrop"))
bot.edit_message(1, 100, text, markup)
EDITS.clear()
finish(new, poll(None))
check("the buttons of the series folder stay", button_calls(EDITS[-1][1]), ["serDrop"])

# The question of the series folder goes with it: answering one keeps the other
both = bot.InlineKeyboardMarkup()
both.row(bot.InlineKeyboardButton("a", callback_data="addRep|r123456|x"), bot.InlineKeyboardButton("b", callback_data="addRepNo|x"))
both.row(bot.InlineKeyboardButton("c", callback_data="serMove|x|1"))
both.row(bot.InlineKeyboardButton("d", callback_data="serDrop"))
question = bot.get_text("ADD_REPLACE_OFFER", "x", "y")
series_block = bot.get_text("SERIES_SUGGEST_ONE", "/tv", "Show")
whole = f"head\n\n{question}\n\n{series_block}"
told, left = answer("serDrop", whole, both)
check("dropping the series folder leaves the replacement to answer", (told, button_calls(left)), (f"head\n\n{question}", ["addRep|r123456|x", "addRepNo|x"]))
fresh()
new = CLIENT.put(movie())
both.keyboard[0][1].callback_data = f"addRepNo|{new.id}"
told, left = answer(f"addRepNo|{new.id}", whole, both)
check("and answering the replacement leaves the series folder", (told, button_calls(left)),
	(f"head\n\n{bot.get_text('ADD_REPLACE_KEPT')}\n\n{series_block}", ["serMove|x|1", "serDrop"]))

# The buttons are read back from a rich message
received = type("Received", (), {"json": {"rich_message": {"blocks": [{"type": "paragraph", "text": "x"},
	{"type": "buttons", "buttons": [{"text": "A & <B>", "callback_data": "serKeep", "style": "primary"}]}]}}})()
check("the buttons of a rich message are read back as they were", [(b.text, b.callback_data, b.style) for row in bot.message_keyboard(received).keyboard for b in row],
	[("A & <B>", "serKeep", "primary")])

check("every rich message was one Telegram takes, with the same text and buttons and none cut", rich_fake.PROBLEMS[:5], [])

if FAILED:
	print(f"{len(FAILED)} FAILED:\n")
	print("\n\n".join(FAILED))
	raise SystemExit(1)
print(f"ALL TESTS OK ({CHECKS[0]} checks)")
