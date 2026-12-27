"""The screens of the bot that show in the README, for readme_images.sh.

Out of the bot's own code, against a made-up torrent client, so an image says
what the bot says. The torrents are films and a series that anyone can share,
and Linux images. Each screen goes as the HTML of a rich message, in both
languages, into a file page.html loads."""

import importlib.util
import json
import os
import sys
import tempfile
import time
from collections import Counter

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, REPO)
os.environ.update({"TELEGRAM_TOKEN": "0:fake", "TELEGRAM_ADMIN": "1", "TELEMETRY": "false", "LOCALE_PATH": os.path.join(REPO, "locale")})

import config
config.CONFIG_PATH = tempfile.mkdtemp()  # Never touch the real /config

import bot_settings
import pending_replaces
import torrent_clients
from torrent_clients import TorrentStatus
from torrent_clients.base import RATIO_MODE_GLOBAL, SessionSummary, TorrentInfo

NOW = time.time()
MB, GB, TB = 1024 ** 2, 1024 ** 3, 1024 ** 4
HOUR, DAY = 3600, 86400
# The folders are named by whoever uses the bot, and no locale has them
FOLDERS_IN_ENGLISH = {"PELICULAS": "MOVIES", "DESCARGAS": "DOWNLOADS"}
SERIES_DIR = "/media/SERIES/Pioneer One"


def torrent(name, size, days, directory="/ssd/PELICULAS", **changes):
	"""One that finished days ago and is being seeded, unless it is said otherwise"""
	values = dict(id=f"{abs(hash(name)):040x}"[-40:], name=name, status=TorrentStatus.SEEDING, progress=100.0, total_size=int(size), downloaded=int(size),
				uploaded=int(size * 0.8), ratio=0.8, download_dir=directory, trackers=["tracker.example.org"], added_date=NOW - days * DAY - HOUR,
				completed_date=NOW - days * DAY, last_activity=NOW - 600, seeding_time=days * DAY, files=[(name, int(size), True)])
	return TorrentInfo(**(values | changes))


def unfinished(name, size, progress, rate=0, **changes):
	return torrent(name, size, 0, progress=progress, downloaded=int(size * progress / 100), uploaded=0, ratio=0.0, download_rate=int(rate), completed_date=None,
				seeding_time=0, added_date=NOW - 900, status=TorrentStatus.DOWNLOADING, **changes)


SERIES = "Pioneer.One.2010.COMPLETE.720p.WEB-DL"
EPISODES = [(f"{SERIES}/Pioneer.One.S01.720p.WEB-DL/Pioneer.One.S01E{number:02d}.720p.mkv", 640 * MB, True) for number in range(1, 7)]
EPISODES += [(f"{SERIES}/Extras/Making.of.mkv", 210 * MB, True)]

WHOLE_SERIES = torrent(SERIES, sum(size for _, size, _ in EPISODES), 3, "/ssd/SERIES", files=EPISODES)
FILM = torrent("Sintel.2010.1080p.BluRay.x264.mkv", 1.2 * GB, 26, uploaded=int(2.1 * GB), ratio=1.75, ratio_limit=2.0, ratio_limit_mode=RATIO_MODE_GLOBAL,
			upload_rate=int(1.4 * MB), peers=9, seeders=2, leechers=7, swarm_seeders=214, swarm_leechers=31)
FLEET = [
	unfinished("debian-13.2.0-amd64-DVD-1.iso", 3.7 * GB, 64, 11.8 * MB, directory="/ssd/ISOS"),
	unfinished("Cosmos.Laundromat.2015.2160p.mkv", 2.9 * GB, 21, 6.3 * MB),
	torrent("ubuntu-26.04.1-desktop-amd64.iso", 6.1 * GB, 2, "/ssd/ISOS", upload_rate=int(2.2 * MB)),
	WHOLE_SERIES,
	torrent("Tears.of.Steel.2012.2160p.mkv", 6.3 * GB, 12, status=TorrentStatus.PAUSED),
	FILM,
	torrent("Big.Buck.Bunny.2008.1080p.mkv", 0.9 * GB, 31),
	torrent("Nosferatu.1922.1080p.BluRay.mkv", 7.4 * GB, 44),
	torrent("Metropolis.1927.1080p.BluRay.mkv", 9.8 * GB, 52),
	torrent("The.General.1926.1080p.BluRay.mkv", 6.6 * GB, 60),
]
EARLIER = [torrent(f"1x0{number} - Pioneer One - 720p.mkv", 640 * MB, 80 - number, SERIES_DIR) for number in range(1, 6)]
EPISODE = unfinished("Pioneer.One.S01E06.720p.WEB-DL.mkv", 640 * MB, 0)
OLD_COPY = torrent("Night of the Living Dead (1968) - 1080p.mkv", 3.1 * GB, 2, "/media/PELICULAS")
NEW_COPY = unfinished("Night.of.the.Living.Dead.1968.2160p.WEB-DL.mkv", 9.6 * GB, 0)
SSD_ROOM = 38 * GB
ROOMS = {"/ssd": SSD_ROOM, "/media": 5.2 * TB}


class Client:
	"""What each screen needs of a manager. Nothing is asked to change"""

	supports_alt_speed = supports_rename = supports_verify = supports_ratio_limit = supports_torrent_speed_limit = True
	supports_reannounce = reports_last_activity = supports_new_folders = True
	supports_categories = ratio_limit_copied_on_add = skipped_files_in_size = False
	file_priority_levels = ("skip", "low", "normal", "high")
	torrents = []

	def test_connection(self):
		return "qBittorrent 5.3.0"

	def get_torrents(self, status=None, query=None):
		return list(self.torrents)

	def get_torrent(self, torrent_id):
		return next((one for one in self.torrents if one.id == torrent_id), None)

	def get_summary(self):
		counts = {TorrentStatus.DOWNLOADING: 2, TorrentStatus.SEEDING: 139, TorrentStatus.PAUSED: 6, TorrentStatus.ERROR: 1}
		return SessionSummary(counts=counts, total=sum(counts.values()), completed=145, uploading=3, downloading=2, download_rate=int(18.1 * MB), upload_rate=int(3.6 * MB),
							free_space=int(1.4 * TB), session_downloaded=int(212 * GB), session_uploaded=int(388 * GB), total_downloaded=int(9.7 * TB), total_uploaded=int(21.3 * TB))

	def get_free_space(self, path):
		return int(next((room for root, room in ROOMS.items() if path.startswith(root)), 1.4 * TB))

	def get_default_download_dir(self):
		return "/ssd/DESCARGAS"

	def get_download_dirs(self):
		used = Counter(one.download_dir for one in self.torrents)
		return [directory for directory, _ in used.most_common()] + [self.get_default_download_dir()]

	def get_categories(self):
		return []

	def get_global_ratio_limit(self):
		return 2.0

	def rename_torrent(self, torrent_id, new_name):
		pass


torrent_clients.create_client = lambda config_module: Client()
spec = importlib.util.spec_from_file_location("tcbot", os.path.join(REPO, "torrent-controller-bot.py"))
bot = importlib.util.module_from_spec(spec)
sys.modules["tcbot"] = bot
spec.loader.exec_module(bot)

painted = []  # What the bot paints, as (text, buttons)
bot.show_screen = bot.edit_message = lambda *args, **kwargs: painted.append(tuple(args[2:4])) or 1
bot.send_message = lambda chat_id, text, reply_markup=None, **kwargs: painted.append((text, reply_markup))


def painted_by(function, *args):
	function(*args)
	return painted[-1]


def settings(**values):
	for key, value in (bot_settings.DEFAULTS | values).items():
		bot_settings.set(key, value)


def rename(torrent):
	"""The proposal of the button that renames it, as the press paints it"""
	press = type("Press", (), {})
	call, call.message, call.from_user = press(), press(), press()
	call.id, call.data, call.from_user.id, call.from_user.username = "1", bot.build_call("rename", torrent.id, bot.FILTER_ALL, 0), 1, "admin"
	message = call.message
	message.chat, message.message_id, message.message_thread_id, message.json, message.html_text, message.reply_markup = press(), 1, None, {}, "", None
	message.chat.id, message.chat.type, message.is_topic_message, message.text, message.date = 1, "private", False, "", int(NOW)
	bot.handle_callback(call)
	return painted[-1]


def completed(torrent):
	return torrent.__class__(**(vars(torrent) | dict(status=TorrentStatus.SEEDING, progress=100.0, downloaded=torrent.total_size, completed_date=NOW)))


def screens():
	shown = {}
	settings()
	Client.torrents = FLEET
	shown["dashboard"] = bot.build_dashboard(refreshing=True)
	shown["list"] = bot.build_list(bot.FILTER_ALL, 0, refreshing=True)
	shown["detail"] = bot.build_detail(FILM.id, bot.FILTER_ALL, 0, refreshing=True)
	shown["rename"], shown["rename_series"] = rename(FILM), rename(WHOLE_SERIES)

	# Where to download it, the episode proposed the folder of the rest, or straight in it
	Client.torrents = [one for one in FLEET if one is not WHOLE_SERIES] + EARLIER
	settings(favorite_dirs=["/ssd/PELICULAS"])
	shown["ask_dir"] = painted_by(bot.ask_download_dir, 1, "p", EPISODE.name)
	settings()
	suggested = EPISODE.__class__(**(vars(EPISODE) | dict(download_dir="/ssd/DESCARGAS")))
	shown["series_suggested"] = bot.added_message(suggested, automatic=True)
	settings(auto_rename=True)
	placed = EPISODE.__class__(**(vars(EPISODE) | dict(download_dir=SERIES_DIR)))
	shown["series_placed"] = bot.added_message(placed, series_title="Pioneer One", previous_dir="/ssd/DESCARGAS", automatic=True)
	shown["completed"] = (bot.completed_text(completed(placed.__class__(**(vars(placed) | dict(name="1x06 - Pioneer One - 720p.mkv"))))), None)

	# A better copy of something that was there
	bot._closed_add_questions.clear()
	settings(replace_min_seed_days=7)
	Client.torrents = FLEET + [OLD_COPY, NEW_COPY]
	shown["replace_offer"] = bot.added_message(NEW_COPY)
	done = completed(NEW_COPY)
	Client.torrents = FLEET + [OLD_COPY, done]
	shown["replace_scheduled"] = (f"{bot.completed_text(done)}\n\n{bot.schedule_and_tell(done, [OLD_COPY])}", None)
	pending_replaces.cancel(done.id)

	settings(auto_mover=True, auto_mover_source="/ssd", auto_mover_target="/media", auto_mover_wanted_free_gb=60)
	Client.torrents = FLEET
	plan = bot.auto_mover_plan(force=True)
	ROOMS["/ssd"] += sum(one.total_size for one in plan.torrents)
	shown["mover"] = bot.build_settings_mover()
	ROOMS["/ssd"] = SSD_ROOM
	shown["mover_done"] = (f"{bot.get_text('SETTINGS_MOVER_TITLE')}\n\n"
						f"{bot.mover_table('MOVER_DONE', plan.torrents, plan.rule)}\n{bot.mover_told(plan.torrents, plan.rule)}", None)
	return {name: bot.rich_message(*screen).html for name, screen in shown.items()}


data = {"now": NOW, "screens": {}}
for language in ("es", "en"):
	bot.LANGUAGE = language
	data["screens"][language] = screens()
for spanish, english in FOLDERS_IN_ENGLISH.items():
	data["screens"]["en"] = {name: screen.replace(spanish, english) for name, screen in data["screens"]["en"].items()}
with open(sys.argv[1], "w", encoding="utf-8") as output:
	output.write(f"window.DATA = {json.dumps(data, ensure_ascii=False)};\n")
