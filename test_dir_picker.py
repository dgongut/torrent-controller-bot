"""Test battery for the folder picker. Run with: python3 test_dir_picker.py

A folder is picked by browsing a table: tapping one opens it and a button of
its own picks it. What is moved to the wrong folder, or to one the manager has
not got mounted, is data the user has to go and look for (or has lost), so
this file is mostly about what must NOT pick: opening a folder, the folder a
torrent is already in, one above the others that nobody uses, and the second
tap of a double one.

It loads the bot against a fake torrent client and goes through the five
screens that pick a folder, tapping the buttons they paint."""

import dataclasses
import importlib.util
import json
import os
import re
import sys
import tempfile
import threading
import time

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)
os.environ.update({"TELEGRAM_TOKEN": "0:fake", "TELEGRAM_ADMIN": "1", "TELEMETRY": "false", "LANGUAGE": "ES"})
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


class FakeClient:
	supports_alt_speed = supports_rename = supports_verify = supports_new_folders = reports_last_activity = True
	supports_ratio_limit = supports_torrent_speed_limit = supports_reannounce = supports_categories = False
	ratio_limit_copied_on_add = skipped_files_in_size = False
	file_priority_levels = ()

	def __init__(self):
		self.reset()

	def reset(self):
		self.torrents, self.moves, self.adds, self.categories = {}, [], [], []
		self.default_dir, self.down = "", False
		self.supports_new_folders, self.supports_categories = True, False

	def put(self, directory, name=None, count=1, **changes):
		"""count torrents in a folder, and the last one"""
		for _ in range(count):
			torrent_id = f"{len(self.torrents) + 1:040x}"
			title = name or f"Movie {len(self.torrents) + 1} (2020)"
			self.torrents[torrent_id] = TorrentInfo(id=torrent_id, name=title, status=TorrentStatus.SEEDING, progress=100.0, total_size=1000,
													download_dir=directory, files=[(title, 1000, True)], **changes)
		return self.torrents[torrent_id]

	def test_connection(self):
		return "Fake 1.0"

	def _answer(self):
		if self.down:
			raise TorrentClientError("down")

	def get_torrents(self, status=None, query=None):
		self._answer()
		return [dataclasses.replace(torrent, files=[]) for torrent in self.torrents.values()]

	def get_torrent(self, torrent_id):
		self._answer()
		return self.torrents.get(torrent_id)

	def get_download_dirs(self):
		"""Most used first, as every manager does"""
		self._answer()
		counts = {}
		for torrent in self.torrents.values():
			counts[torrent.download_dir] = counts.get(torrent.download_dir, 0) + 1
		if self.default_dir:
			counts.setdefault(self.default_dir, 0)
		return sorted(counts, key=lambda directory: -counts[directory])

	def get_default_download_dir(self):
		self._answer()
		return self.default_dir

	def get_free_space(self, path):
		return 1024 ** 4

	def get_categories(self):
		return list(self.categories)

	def move_torrents(self, torrent_ids, new_dir):
		self.moves.append((list(torrent_ids), new_dir))
		for torrent_id in torrent_ids:
			self.torrents[torrent_id].download_dir = new_dir

	def add_torrent(self, magnet=None, torrent_data=None, download_dir=None, category=None):
		self.adds.append(download_dir)
		return self.put(download_dir)

	def get_settings(self):
		return {"version": "Fake 1.0", "alt_speed_enabled": False, "alt_speed_down": 0, "alt_speed_up": 0, "speed_limit_down": 0,
				"speed_limit_down_enabled": False, "speed_limit_up": 0, "speed_limit_up_enabled": False, "download_dir": self.default_dir}


CLIENT = FakeClient()
torrent_clients.create_client = lambda config_module: CLIENT
_spec = importlib.util.spec_from_file_location("tcbot", os.path.join(REPO, "torrent-controller-bot.py"))
bot = importlib.util.module_from_spec(_spec)
sys.modules["tcbot"] = bot
_spec.loader.exec_module(bot)
get_text, bot_settings = bot.get_text, bot.bot_settings
real_sleep, time.sleep = time.sleep, lambda seconds: None


class InlineThread(threading.Thread):
	"""A move is delivered in a thread: here, before the tap returns"""

	def start(self):
		self.run()


bot.threading = type("ThreadingProxy", (), {"Thread": InlineThread, "Lock": threading.Lock, "Timer": threading.Timer})
bot._live_refresher = lambda *args, **kwargs: None

SCREENS = []  # (text, markup) of every message sent or edited
bot.bot.send_message = lambda chat_id, text, **kw: SCREENS.append((text, kw.get("reply_markup"))) or type("Sent", (), {"message_id": 500})()
bot.bot.edit_message_text = lambda text, chat_id, message_id, **kw: SCREENS.append((text, kw.get("reply_markup"))) or True
bot.bot.delete_message = lambda *args, **kwargs: True
rich_fake.install(bot)

CHOOSE, NEW, WRITE, BACK, CLOSE = (get_text(f"BUTTON_{name}") for name in ("DIR_CHOOSE", "NEW_DIR", "WRITE_DIR", "BACK", "CLOSE"))
ALL = config.FILTER_ALL


def fresh(**settings):
	CLIENT.reset()
	SCREENS.clear()
	bot.pending_inputs.clear()
	bot.pending_torrents.clear()
	bot.dir_pickers.clear()
	for name, value in {"favorite_dirs": [], "auto_download_dir": "", "auto_download": False, "new_series_dir": "", **settings}.items():
		bot_settings.set(name, value)


def press(call):
	"""What a button does, as (its screens)"""
	before = len(SCREENS)
	bot.dispatch_callback(1, 100, 1, call)
	return SCREENS[before:]


def keyboard():
	return [button for row in SCREENS[-1][1].keyboard for button in row]


def texts():
	return [button.text for button in keyboard()]


def text():
	return SCREENS[-1][0]


def button(label):
	"""The button of the last screen that says that, or starts so"""
	found = next((b for b in keyboard() if b.text == label), None) or next((b for b in keyboard() if b.text.startswith(label)), None)
	if found is None:
		raise AssertionError(f"No button {label!r} in {texts()}")
	return found


def tap(label):
	return press(button(label).callback_data)


def write(answer):
	message = type("Message", (), {})()
	message.chat, message.from_user = type("Chat", (), {"id": 1, "type": "private"})(), type("User", (), {"id": 1})()
	message.message_id, message.text, message.message_thread_id, message.is_topic_message = 9, answer, None, False
	bot.handle_pending_input(message, bot.pop_pending_input(1, 1))


def table():
	"""The rows of the table of the last screen, as (what it says, figure)"""
	cells = [re.findall(r"<td[^>]*>(.*?)</td>", row) for row in re.findall(r"<tr>(.*?)</tr>", text())]
	return [tuple(bot.rich_text.without_tags(cell) for cell in row) for row in cells]


def opened():
	"""The folder the last screen has open, None in the one it starts with"""
	found = re.search(re.escape(get_text("DIR_CURRENT", "@@")).replace("@@", "(.*?)"), text())
	return found and found.group(1)


def move(torrent):
	return press(bot.build_call("move", torrent.id, ALL, 0))


def library():
	"""Series with their folders, films, and two favorites, one with nothing in it"""
	fresh(favorite_dirs=["/media/pelis", "/media/docs"])
	CLIENT.put("/media/series/Lost", "Lost.S01E01.1080p", count=3)
	CLIENT.put("/media/series/Dark", "Dark.S01E01.1080p", count=2)
	CLIENT.put("/media/pelis", count=1)
	CLIENT.put("/media/pelis/4K", count=1)
	return CLIENT.put("/downloads", "Some Film (2021)")


# ---------------------------------------------------------------------------
# 1. THE SCREEN IT STARTS WITH
# ---------------------------------------------------------------------------

film = library()
move(film)
check("the favorites come first, then the ones in use, the most used first", table(), [
	("⭐ /media/pelis", "2 torrents"), ("⭐ /media/docs", "0 torrents"), ("📂 /media/series/Lost", "3 torrents"), ("📂 /media/series/Dark", "2 torrents"),
	("📂 /media/pelis/4K", "1 torrent"), ("📂 /downloads", "1 torrent")])
check("each one with its button in the keyboard, and then only the ways out", texts(), [
	"⭐ /media/pelis (2 torrents)", "⭐ /media/docs (0 torrents)", "📂 /media/series/Lost (3 torrents)", "📂 /media/series/Dark (2 torrents)",
	"📂 /media/pelis/4K (1 torrent)", "📂 /downloads (1 torrent)", WRITE, BACK, CLOSE])
check("it says what a tap does", get_text("DIR_ENTER") in text(), True)
check("none of them has a color", {b.style for b in keyboard()}, {None})

# ---------------------------------------------------------------------------
# 2. OPENING A FOLDER DOES NOT PICK IT
# ---------------------------------------------------------------------------

tap("⭐ /media/pelis")
check("tapping a folder opens it", opened(), "/media/pelis")
check("and moves nothing", CLIENT.moves, [])
check("with the one above first", table(), [("📁 .. (media)", ""), ("📁 4K", "1 torrent")])
check("and what can be done with it", texts(), ["📁 .. (media)", "📁 4K (1 torrent)", CHOOSE, NEW, WRITE, BACK, CLOSE])
check("only the one that picks has a color, green", [b.text for b in keyboard() if b.style == "success"], [CHOOSE])
check("and no other has another", {b.style for b in keyboard()}, {None, "success"})
check("the title says all along what is being moved", get_text("MOVE_ASK_DIR", film.name).split("\n")[-1] in text(), True)
tap("📁 4K")
check("a folder with nothing known inside says so, and that there may be more", (opened(), get_text("DIR_NO_SUBFOLDERS") in text()), ("/media/pelis/4K", True))
tap(CHOOSE)
check("its button moves the torrent there", CLIENT.moves, [([film.id], "/media/pelis/4K")])
check("back from there is the torrent", button(BACK).callback_data, bot.build_call("info", film.id, ALL, 0))

# ---------------------------------------------------------------------------
# 3. GOING UP
# ---------------------------------------------------------------------------

film = library()
move(film)
tap("📂 /media/series/Lost")
way = [opened()]
for _ in range(3):
	tap("📁 ..")
	way.append(opened())
check("from a shortcut, up one level at a time to the screen it started with", way, ["/media/series/Lost", "/media/series", "/media", None])
check("where the folders are again", table()[0][0], "⭐ /media/pelis")
tap("📂 /media/series/Lost")
check("the one above has its name", table()[0], ("📁 .. (series)", ""))
tap("📁 ..")
check("the folders inside go in alphabetical order", [row[0] for row in table()], ["📁 .. (media)", "📁 Dark", "📁 Lost"])
CLIENT.put("/media/series/Zombis")
CLIENT.put("/media/series/Ánime")
tap("📁 Dark")
tap("📁 ..")
check("whatever their accents", [row[0] for row in table()][1:], ["📁 Ánime", "📁 Dark", "📁 Lost", "📁 Zombis"])
del CLIENT.torrents[list(CLIENT.torrents)[-1]], CLIENT.torrents[list(CLIENT.torrents)[-1]]
tap("📁 ..")
check("with nothing above, it goes to all of them", table(), [
	(f"📁 .. ({get_text('DIR_ALL')})", ""), ("📁 docs", "0 torrents"), ("📁 pelis", "2 torrents"), ("📁 series", "5 torrents")])

# ---------------------------------------------------------------------------
# 4. LEAVING, FROM ANY LEVEL
# ---------------------------------------------------------------------------

def leaves_to(open_it, expected, last_row=(BACK, CLOSE)):
	"""That the way out is the same in the first screen and down to a folder"""
	press(open_it)
	for step in (None, "📂 /media/series/Lost", "📁 ..", "📁 .."):
		if step:
			tap(step)
		row = [b.text for b in SCREENS[-1][1].keyboard[-1]]
		check(f"back from {opened()} of {open_it} leaves the picker", (row, button(last_row[0]).callback_data), (list(last_row), expected))


film = library()
leaves_to(bot.build_call("move", film.id, ALL, 3), bot.build_call("info", film.id, ALL, 3))
leaves_to(bot.build_call("mass", "move", ALL), bot.build_call("massMenu", ALL, 0))
leaves_to(bot.build_call("autoDirMenu", 0), bot.settings_call("add"))
leaves_to(bot.build_call("newSerMenu", 0), bot.settings_call("add"))
waiting = bot.new_pending_torrent("Another Film (2022)", magnet="m")
leaves_to(bot.build_call("addDirPage", waiting, 0), bot.build_call("cancelAdd", waiting), (get_text("BUTTON_CANCEL"),))
CLIENT.supports_categories, CLIENT.categories = True, [("Films", "/media/pelis")]
bot._categories_cache["ts"] = 0
leaves_to(bot.build_call("addDirPage", waiting, 0), bot.build_call("addCatPage", waiting, 0), (BACK, get_text("BUTTON_CANCEL")))
managed = CLIENT.put("/media/pelis", "Managed (2020)", auto_managed=True, category="Films")
move(managed)
check("the move of one that goes by category goes back to its category", button(BACK).callback_data.split("|")[0], "catMenu")
bot._categories_cache["ts"] = 0

# ---------------------------------------------------------------------------
# 5. THE FOLDER IT IS ALREADY IN
# ---------------------------------------------------------------------------

film = library()
move(film)
tap("📂 /downloads")
check("the folder of the torrent opens, but is not picked", (opened(), CHOOSE in texts()), ("/downloads", False))
check("and it says why", get_text("DIR_ALREADY_HERE") in text(), True)
check("a new folder in it can be", NEW in texts(), True)
tap("📁 ..")
tap("⭐ /media/pelis")
check("another folder has nothing of that", (CHOOSE in texts(), get_text("DIR_ALREADY_HERE") in text()), (True, False))

press(bot.build_call("mass", "move", ALL))
tap("📂 /media/series/Lost")
check("moving several, the folder some of them are in is picked", (CHOOSE in texts(), get_text("DIR_ALL_ALREADY_HERE") in text()), (True, False))
fresh(favorite_dirs=["/media/pelis"])
CLIENT.put("/downloads", count=3)
press(bot.build_call("mass", "move", ALL))
tap("📂 /downloads")
check("not when all of them are", (CHOOSE in texts(), get_text("DIR_ALL_ALREADY_HERE") in text()), (False, True))
tap("📁 ..")
tap("⭐ /media/pelis")
tap(CHOOSE)
check("all of them are moved to another", CLIENT.moves, [(list(CLIENT.torrents), "/media/pelis")])

# ---------------------------------------------------------------------------
# 6. THE ONES ABOVE THAT NOBODY USES
# ---------------------------------------------------------------------------

film = library()
move(film)
tap("📂 /media/series/Lost")
tap("📁 ..")
check("one that only holds others is not picked, nor a new one made in it", texts(), [
	"📁 .. (media)", "📁 Dark (2 torrents)", "📁 Lost (3 torrents)", WRITE, BACK, CLOSE])
check("and it says why", get_text("DIR_NOT_USED") in text(), True)
tap("📁 ..")
check("nor is the one above it", (opened(), CHOOSE in texts(), NEW in texts()), ("/media", False, False))
CLIENT.put("/media/series")
tap("📁 series")
check("once a torrent is right there, it is", (CHOOSE in texts(), NEW in texts(), get_text("DIR_NOT_USED") in text()), (True, True, False))

# ---------------------------------------------------------------------------
# 7. THE FOLDERS OF THE SERIES, IN ONE TAP
# ---------------------------------------------------------------------------

library()
episode = CLIENT.put("/downloads", "Lost.S01E04.1080p")
move(episode)
suggested = button("✨ /media/series/Lost")
check("the folder of the series is a blue button before anything", (keyboard()[0], suggested.style), (suggested, "primary"))
check("with what it is", get_text("SERIES_DIR_HINT", "Lost") in text(), True)
check("over the table, where it is too, to be opened", (text().index("✨ /media/series/Lost") < text().index("<table>"),
	("📂 /media/series/Lost", "3 torrents") in table()), (True, True))
tap("📂 /media/series/Lost")
check("inside a folder there is none", ([t for t in texts() if t.startswith("✨")], get_text("SERIES_DIR_HINT", "Lost") in text()), ([], False))
move(episode)
tap("✨ /media/series/Lost")
check("one tap moves it there", CLIENT.moves, [([episode.id], "/media/series/Lost")])

press(bot.build_call("newSerMenu", 0))
check("for new series, the button to use none and the ones of the series, all in the first screen", texts()[:2],
	[get_text("BUTTON_NEW_SERIES_DIR_NONE"), "✨ /media/series"])
check("with the help", (get_text("NEW_SERIES_DIR_HELP") in text(), get_text("NEW_SERIES_DIR_SUGGESTED") in text()), (True, True))
tap("📂 /media/series/Lost")
tap("📁 ..")
check("and gone in the next ones", (get_text("BUTTON_NEW_SERIES_DIR_NONE") in texts(), get_text("NEW_SERIES_DIR_HELP") in text()), (False, False))
check("the one the bot offers can be picked inside too, though no torrent is right there", (opened(), CHOOSE in texts()), ("/media/series", True))
tap(CHOOSE)
check("which saves it", bot_settings.get("new_series_dir"), "/media/series")
press(bot.build_call("autoDirMenu", 0))
check("the automatic folder has the button to use the default one", texts()[0], get_text("BUTTON_AUTO_DIR_DEFAULT"))
check("with the help, over the table", text().index(get_text("AUTO_DIR_HELP")) < text().index("<table>"), True)
tap("⭐ /media/pelis")
check("only there", (get_text("BUTTON_AUTO_DIR_DEFAULT") in texts(), get_text("AUTO_DIR_HELP") in text()), (False, False))
check("and opening one saves nothing", bot_settings.get("auto_download_dir"), "")
tap(CHOOSE)
check("until it is picked", bot_settings.get("auto_download_dir"), "/media/pelis")

# ---------------------------------------------------------------------------
# 8. PAGES
# ---------------------------------------------------------------------------

fresh()
film = CLIENT.put("/downloads", "Some Film (2021)", count=40)
for number in range(25):
	CLIENT.put(f"/media/series/Show {number:02d}", count=25 - number)
move(film)
check("ten folders at a time", (len(table()), "1/3" in texts()), (10, True))
tap("➡️")
check("the next page has the next ones", table()[0][0], "📂 /media/series/Show 09")
tap("📂 /media/series/Show 09")
tap("📁 ..")
check("inside, the one above is on every page and is none of the ten", (table()[0][0], len(table()), "1/3" in texts()), ("📁 .. (media)", 11, True))
tap("➡️")
tap("➡️")
check("the last page has the rest", [row[0] for row in table()], ["📁 .. (media)"] + [f"📁 Show {number}" for number in range(20, 25)])
tap("📁 Show 22")
tap("📁 ..")
check("coming back up is to the page it was on", ("3/3" in texts(), table()[1][0]), (True, "📁 Show 20"))
tap("📁 ..")
tap("📁 ..")
check("and so is coming back to the first screen", (opened(), "2/3" in texts()), (None, True))
tap("2/3")
write("3")
check("a page can be typed", (opened(), "3/3" in texts()), (None, True))
arrow = button("⬅️").callback_data
press(arrow)
press(arrow)
check("a double tap on an arrow turns one page", "2/3" in texts(), True)

# ---------------------------------------------------------------------------
# 9. ONLY ONE FOLDER
# ---------------------------------------------------------------------------

fresh()
film = CLIENT.put("/data/downloads", "Some Film (2021)")
move(film)
check("the only folder is open from the start, with nowhere to go up", (opened(), table()), ("/data/downloads", []))
check("it is the one it is in", (texts(), get_text("DIR_ALREADY_HERE") in text()), ([NEW, WRITE, BACK, CLOSE], True))
press(bot.build_call("autoDirMenu", 0))
check("what the first screen has is there too", texts(), [get_text("BUTTON_AUTO_DIR_DEFAULT"), CHOOSE, NEW, WRITE, BACK, CLOSE])
fresh()
CLIENT.put("/tv/Lost", "Lost.S01E01.1080p")
bot.start_add_flow(1, "Lost.S01E02.1080p", magnet="m")
check("a folder that is open is not offered again in blue", (opened(), texts()), ("/tv/Lost", [CHOOSE, NEW, WRITE, get_text("BUTTON_CANCEL")]))
fresh()
bot.start_add_flow(1, "Some Film (2021)", magnet="m")
check("with none, there is only writing it", (get_text("DIR_NONE_KNOWN") in text(), texts()), (True, [WRITE, get_text("BUTTON_CANCEL")]))

# ---------------------------------------------------------------------------
# 10. PATHS WITHOUT A SLASH IN FRONT, AS DOWNLOAD STATION TELLS THEM
# ---------------------------------------------------------------------------

fresh(favorite_dirs=["/DESCARGAS/SERIES"])
CLIENT.put("DESCARGAS/SERIES/Lost", "Lost.S01E01.1080p", count=2)
CLIENT.put("DESCARGAS/SERIES")
film = CLIENT.put("DESCARGAS", "Some Film (2021)")
move(film)
check("a favorite typed with the slash is the folder the manager tells without it", table(), [
	("⭐ DESCARGAS/SERIES", "3 torrents"), ("📂 DESCARGAS/SERIES/Lost", "2 torrents"), ("📂 DESCARGAS", "4 torrents")])
tap("📂 DESCARGAS/SERIES/Lost")
way = [opened()]
for _ in range(3):
	tap("📁 ..")
	way.append(opened())
check("it goes up to the shared folder and then to the start", way, ["DESCARGAS/SERIES/Lost", "DESCARGAS/SERIES", "DESCARGAS", None])
tap("📂 DESCARGAS (")
check("the folder it is in is that one however it is written", CHOOSE in texts(), False)
tap(NEW)
write("Cine clásico")
check("a new folder is inside it, with no slash of its own", opened(), "DESCARGAS/Cine clásico")
tap(CHOOSE)
check("and is moved to as it is", CLIENT.moves, [([film.id], "DESCARGAS/Cine clásico")])
fresh(favorite_dirs=["media/pelis"])
CLIENT.put("/media/pelis")
film = CLIENT.put("/downloads", "Some Film (2021)")
move(film)
tap("⭐ /media/pelis")
tap(CHOOSE)
check("nor does a favorite typed without it take the place of the real one", CLIENT.moves, [([film.id], "/media/pelis")])
fresh()
film = CLIENT.put("D:\\Downloads", "Some Film (2021)")
CLIENT.put("D:\\Media\\Series")
move(film)
tap("📂 D:\\Media\\Series")
way = [opened()]
for _ in range(3):
	tap("📁 ..")
	way.append(opened())
check("nor is the separator taken for granted (a Deluge on Windows)", way, ["D:\\Media\\Series", "D:\\Media", "D:", None])

# ---------------------------------------------------------------------------
# 11. A DOUBLE TAP
# ---------------------------------------------------------------------------

film = library()
move(film)
tap("⭐ /media/pelis")
choose = button(CHOOSE).callback_data
press(choose)
painted = len(SCREENS)
press(choose)
check("the second tap on the button that picks does nothing, not even paint", (CLIENT.moves, len(SCREENS)), ([([film.id], "/media/pelis")], painted))
move(film)
suggested_twice = CLIENT.put("/downloads", "Lost.S01E05.1080p")
CLIENT.moves.clear()
move(suggested_twice)
blue = button("✨").callback_data
taps = [threading.Thread(target=bot.dispatch_callback, args=(1, 100, 1, blue)) for _ in range(8)]
for one in taps:
	one.start()
for one in taps:
	one.join()
check("nor on a blue one, both at once", CLIENT.moves, [([suggested_twice.id], "/media/series/Lost")])
press(bot.build_call("mass", "move", ALL))
tap("⭐ /media/docs")
CLIENT.moves.clear()
choose = button(CHOOSE).callback_data
press(choose)
painted = len(SCREENS)
press(choose)
check("nor moving several", (len(CLIENT.moves), len(SCREENS)), (1, painted))
bot.start_add_flow(1, "Another Film (2022)", magnet="m")
tap("⭐ /media/pelis")
choose = button(CHOOSE).callback_data
press(choose)
added = SCREENS[-1]
press(choose)
check("nor adding: what was added stays told", (CLIENT.adds, SCREENS[-1]), (["/media/pelis"], added))
library()
move(film)
folder = button("📂 /media/series/Lost").callback_data
press(folder)
press(folder)
check("on a folder, it opens that one and no other", opened(), "/media/series/Lost")
up = button("📁 ..").callback_data
press(up)
press(up)
check("on the one above, it goes up once", opened(), "/media/series")

# A manager that takes its time: what was asked before picking arrives after
film = library()
move(film)
tap("⭐ /media/pelis")
up, choose, listed = button("📁 ..").callback_data, button(CHOOSE).callback_data, CLIENT.get_torrents


def picked_meanwhile(status=None, query=None):
	CLIENT.get_torrents = listed
	press(choose)
	return listed()


CLIENT.get_torrents = picked_meanwhile
press(up)
check("a screen that arrives once the folder is picked does not cover what came of it", (CLIENT.moves, opened(), film.name in text()), ([([film.id], "/media/pelis")], None, True))
check("nor has buttons that do nothing", texts(), [BACK, CLOSE])
move(film)
tap("⭐ /media/docs")
tap(WRITE)
for picker in bot.dir_pickers.values():
	picker["used_in"] = 100
tap(get_text("BUTTON_CANCEL"))
check("cancelling a question whose picker is over goes back to the torrent", texts()[-2:], [BACK, CLOSE])
move(film)
other = button("⭐ /media/docs").callback_data
tap("⭐ /media/docs")
tap(CHOOSE)
bot.dispatch_callback(1, 101, 1, other)
check("the same picker left in another message says it is over", text(), get_text("DIR_PICKER_EXPIRED"))

# ---------------------------------------------------------------------------
# 12. A NEW FOLDER
# ---------------------------------------------------------------------------

film = library()
move(film)
tap("⭐ /media/pelis")
tap(NEW)
check("it asks for its name, saying where it goes", get_text("NEW_DIR_ASK", "/media/pelis") in text(), True)
tap(get_text("BUTTON_CANCEL"))
check("cancelled, the folder that was open is back", opened(), "/media/pelis")
for wrong in ("../series", "a/b", "a\\b", "..", ".", "a\nb"):
	tap(NEW)
	write(wrong)
	check(f"{wrong!r} is no name: it is asked again, saying why", (get_text("NEW_DIR_INVALID") in text(), get_text("NEW_DIR_ASK", "/media/pelis") in text()), (True, True))
	bot.dispatch_callback(1, 100, 1, bot.build_call("cancelInput"))
tap(NEW)
write("Cine")
check("the new folder is open, to be picked, and says it will be made", (opened(), CHOOSE in texts(), get_text("DIR_IS_NEW") in text(), get_text("DIR_NO_SUBFOLDERS") in text()),
	("/media/pelis/Cine", True, True, False))
check("nothing is moved yet", CLIENT.moves, [])
tap("📁 ..")
check("from the one above it can be opened again", [row[0] for row in table()], ["📁 .. (media)", "📁 4K", "📁 Cine"])
tap(NEW)
write("Cine negro")
tap("📁 ..")
check("another name takes its place", [row[0] for row in table()], ["📁 .. (media)", "📁 4K", "📁 Cine negro"])
tap("📁 Cine negro")
tap(NEW)
write("Años 40")
tap("📁 ..")
check("one inside another keeps both", (opened(), CHOOSE in texts(), [row[0] for row in table()]), ("/media/pelis/Cine negro", True, ["📁 .. (pelis)", "📁 Años 40"]))
tap("📁 Años 40")
tap(CHOOSE)
check("picking it moves the torrent there", CLIENT.moves, [([film.id], "/media/pelis/Cine negro/Años 40")])
move(film)
tap("⭐ /media/pelis")
tap(NEW)
write("4K")
check("the name of a known one opens that one, which is not new", (opened(), get_text("DIR_IS_NEW") in text()), ("/media/pelis/4K", False))
CLIENT.supports_new_folders = False
tap("📁 ..")
check("where the manager cannot make it, it is not offered", (CHOOSE in texts(), NEW in texts()), (True, False))

# The capability of each manager
for module, name in (("transmission_client", "TransmissionClient"), ("qbittorrent_client", "QBittorrentClient"), ("deluge_client", "DelugeClient"), ("synology_client", "SynologyClient")):
	check(f"{name} says whether it makes new folders", getattr(importlib.import_module(f"torrent_clients.{module}"), name).supports_new_folders, True)

# ---------------------------------------------------------------------------
# 13. A TYPED PATH, AND A TORRENT WAITING FOR ITS FOLDER
# ---------------------------------------------------------------------------

film = library()
for opens in (bot.build_call("move", film.id, ALL, 0), bot.build_call("mass", "move", ALL), bot.build_call("autoDirMenu", 0), bot.build_call("newSerMenu", 0)):
	press(opens)
	tap("📂 /media/series/Lost")
	tap("📁 ..")
	tap(WRITE)
	check(f"a path is asked for from any folder of {opens}", bot.pending_inputs[(1, 1)]["prompt_message_id"], 100)
	tap(get_text("BUTTON_CANCEL"))
	check("cancelled, that folder is back", opened(), "/media/series")
move(film)
tap("📂 /media/series/Lost")
tap("📁 ..")
tap(WRITE)
write("/media/series")
check("a folder that has no button to pick it can be typed", CLIENT.moves, [([film.id], "/media/series")])
check("and what comes next goes back to the torrent", button(BACK).callback_data, bot.build_call("info", film.id, ALL, 0))

for question in (NEW, WRITE):
	library()
	bot.start_add_flow(1, "Another Film (2022)", magnet="m")
	tap("⭐ /media/pelis")
	tap(question)
	bot.drop_pending_input(1, 1)
	check(f"{question}: another button brings back the folder of a torrent waiting for one", (opened(), CHOOSE in texts()), ("/media/pelis", True))
	tap(question)
	write("Cine" if question == NEW else "/media/pelis/Cine")
	if question == NEW:
		tap(CHOOSE)
	check(f"{question}: and it is added there", CLIENT.adds, ["/media/pelis/Cine"])

fresh()
for number in range(12):
	CLIENT.put(f"/media/series/Show {number:02d}")
bot.start_add_flow(1, "Another Film (2022)", magnet="m")
tap("1/2")
bot.drop_pending_input(1, 1)
check("nor is it lost when a page was being asked for", ("1/2" in texts(), get_text("BUTTON_CANCEL") in texts()), (True, True))
tap("1/2")
write("2")
check("which still goes to that page", "2/2" in texts(), True)

library()
bot.start_add_flow(1, "Another Film (2022)", magnet="m")
late = button("⭐ /media/pelis").callback_data
for picker in bot.dir_pickers.values():
	picker["ts"] -= config.SEARCH_CONTEXT_TTL + 1
move(film)
press(late)
check("a torrent waiting for its folder can be answered late", opened(), "/media/pelis")
bot.dir_pickers.clear()  # What a restart leaves
check("a picker that is gone says so", press(late)[-1][0], get_text("DIR_PICKER_EXPIRED"))
check("and so does its button to pick", press(late.replace("dirOpen", "dirOk"))[-1][0], get_text("DIR_PICKER_EXPIRED"))
check("and nothing is added", CLIENT.adds, [])

# ---------------------------------------------------------------------------
# 14. A MANAGER THAT DOES NOT ANSWER
# ---------------------------------------------------------------------------

film = library()
move(film)
CLIENT.down = True
tap("⭐ /media/pelis")
check("moving, it says so and there is still the way back", (get_text("DIR_CURRENT", "") in text(), texts()), (False, [BACK, CLOSE]))
bot.start_add_flow(1, "Another Film (2022)", magnet="m")
check("adding, the favorites are there without their figures", table(), [("⭐ /media/pelis", "-"), ("⭐ /media/docs", "-")])
CLIENT.down = False
bot.start_add_flow(1, "Another Film (2022)", magnet="m")
CLIENT.down = True
tap("📂 /media/series/Lost")
check("a folder it had shown can still be picked", (opened(), CHOOSE in texts(), get_text("DIR_NOT_USED") in text()), ("/media/series/Lost", True, False))
tap("📁 ..")
check("and the way up is the same", (opened(), [row[0] for row in table()]), ("/media/series", ["📁 .. (media)", "📁 Dark", "📁 Lost"]))

# ---------------------------------------------------------------------------
# 15. WHAT TELEGRAM TAKES
# ---------------------------------------------------------------------------

fresh(favorite_dirs=["/media/" + "ñ" * 120 + f"/{number}" for number in range(12)] + ["/media/A & <b>B", "/media/Show.S01.1080p.WEB-DL"])
CLIENT.supports_categories, CLIENT.categories = True, [("Films", "/media/pelis")]
bot._categories_cache["ts"] = 0
film = CLIENT.put("/downloads", "Some Film (2021)")
waiting = bot.new_pending_torrent("Lost.S01E02.1080p", magnet="m")
longest = 0
for opens in (bot.build_call("move", film.id, "t" + bot.new_tracker_context("x"), 999), bot.build_call("mass", "move", "q" + bot.new_search_context("Some")),
			bot.build_call("addDirPage", waiting, 0), bot.build_call("autoDirMenu", 0), bot.build_call("newSerMenu", 0)):
	press(opens)
	for step in ("➡️", "⭐ …", "📁 ..", "📁 ..", "📁 A & <b>B"):
		tap(step)
		longest = max(longest, *(len(b.callback_data.encode()) for b in keyboard()))
	check(f"a name with markup is shown as it is in {opens.split('|')[0]}", opened(), "/media/A &amp; &lt;b&gt;B")
check("every button fits in what Telegram takes", longest <= config.MAX_CALLBACK_DATA_BYTES, True)
bot._categories_cache["ts"] = 0
tap("📁 ..")
check("the dots of a name are spaces in the table, for it to break in lines, and not in its button", ("📁 Show S01 1080p WEB-DL", "0 torrents") in table() and
	"📁 Show.S01.1080p.WEB-DL (0 torrents)" in texts(), True)

rich_fake.REFUSE[0] = rich_fake.refusal("Bad Request: rich messages are not for this chat")
library()
move(CLIENT.put("/downloads", "Lost.S01E04.1080p"))
check("a plain message has every button in its keyboard", texts()[:2] + texts()[-3:], ["✨ /media/series/Lost", "⭐ /media/pelis (2 torrents)", WRITE, BACK, CLOSE])
check("and no tag of a rich one", "tg-button" in text(), False)
rich_fake.REFUSE[0] = None

# ---------------------------------------------------------------------------
# 16. THE TEXTS
# ---------------------------------------------------------------------------

used = {"BUTTON_DIR_CHOOSE", "BUTTON_NEW_DIR", "BUTTON_WRITE_DIR"} | set(re.findall(r'"((?:NEW_)?DIR_[A-Z_]+)"', open(os.path.join(REPO, "torrent-controller-bot.py"), encoding="utf-8").read()))
for name in sorted(os.listdir(config.LOCALE_PATH)):
	with open(os.path.join(config.LOCALE_PATH, name), encoding="utf-8") as file:
		check(f"{name} has every text of the picker", used - set(json.load(file)), set())

check("every rich message was one Telegram takes, with the same text and buttons and none cut", rich_fake.PROBLEMS[:5], [])

if FAILED:
	print(f"{len(FAILED)} FAILED:\n")
	print("\n\n".join(FAILED))
	raise SystemExit(1)
print(f"ALL TESTS OK ({CHECKS[0]} checks)")
