"""Test battery for the series folders. Run with: python3 test_series_dirs.py

A new episode is offered (or sent straight to) the folder where the rest of its
series already is. Getting it wrong is worse than not offering anything: an
episode moved to the wrong show is data in the wrong place, and the user only
notices when the media server shows it under another title. So most of this
file is about what must NOT match: shows that share words, a movie named after
a series, the same title from another year, the default download folder where
anything lands before being sorted.

The first half tests the detection in name_parser on its own. The second half
loads the bot against a mutable fake torrent client and drives the screens,
the automatic add, the buttons under the add message and the monitor."""

import copy
import dataclasses
import importlib.util
import itertools
import os
import sys
import tempfile
import threading
import time
from datetime import datetime

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)

from name_parser import series_auto_dir, series_dir_candidates, series_identity

FAILED = []
CHECKS = [0]


def check(description, actual, expected):
	CHECKS[0] += 1
	if actual != expected:
		FAILED.append(f"{description}\n  expected: {expected!r}\n  actual:   {actual!r}")


def key(name):
	identity = series_identity(name)
	return identity and (identity["key"], identity["year"], identity["season"])


def dirs(name, torrents, **kwargs):
	return [d for d, _named in series_dir_candidates(name, torrents, **kwargs)]


# ---------------------------------------------------------------------------
# 1. WHAT A SERIES IS
# ---------------------------------------------------------------------------

check("a release name", key("Chicago.Fire.S14E04.1080p.WEB.h264-ETHEL"), ("chicago fire", "", 14))
check("a name the bot renamed with the default template", key("14x04 - Chicago Fire.mkv"), ("chicago fire", "", 14))
check("renamed, with the resolution", key("14x04 - Chicago Fire - 1080p HDR.mkv"), ("chicago fire", "", 14))
check("renamed season pack", key("T14 - Chicago Fire - 1080p"), ("chicago fire", "", 14))
check("renamed season pack in English", key("S14 - Chicago Fire"), ("chicago fire", "", 14))
check("a season pack in Spanish", key("Chicago Fire - Temporada 14 [HDTV 720p]"), ("chicago fire", "", 14))
check("a name that starts with 'Temporada'", key("Temporada 14 - Chicago Fire"), ("chicago fire", "", 14))
check("a name that starts with S01E01", key("S14E04 - Chicago Fire - 1080p.mkv"), ("chicago fire", "", 14))
check("a pack of several seasons has no single season", key("Chicago.Fire.S01-S03.1080p"), ("chicago fire", "", None))
check("an episode range", key("Chicago.Fire.S14E01-E08.1080p"), ("chicago fire", "", 14))
check("the year is kept apart from the title", key("Doctor.Who.2005.S01E01.720p"), ("doctor who", "2005", 1))
check("a year in parentheses", key("Chicago Fire (2012) S14E05"), ("chicago fire", "2012", 14))
check("lowercase and dots", key("chicago.fire.s14e04"), ("chicago fire", "", 14))
check("accents do not count", key("Pokémon S01E01"), ("pokemon", "", 1))
check("underscores", key("chicago_fire_S14E04"), ("chicago fire", "", 14))
check("a .torrent file name", key("Chicago.Fire.S14E04.1080p.torrent"), ("chicago fire", "", 14))
check("the 'Capitulo' convention", key("La.Que.Se.Avecina.Capitulo.1301.1080p.mkv"), ("la que se avecina", "", 13))
check("a movie is not a series", series_identity("El Camino Una pelicula de Breaking Bad (2019) 1080p"), None)
check("a movie with a series name in it", series_identity("El.Camino.A.Breaking.Bad.Movie.2019.1080p.NF.WEB-DL"), None)
check("a plain movie", series_identity("The.Matrix.1999.1080p.BluRay.x264-GROUP.mkv"), None)
check("an episode with no title at all", series_identity("1x01.mkv"), None)
check("an episode marker and nothing else", series_identity("S01E01"), None)
check("nothing", series_identity(""), None)
check("None", series_identity(None), None)
check("a magnet with no name", series_identity("magnet"), None)
check("a number as .torrent name", series_identity("123456"), None)
check("the title keeps how it was written, for the messages",
	series_identity("Chicago.Fire.S14E04.1080p")["title"], "Chicago Fire")

# ---------------------------------------------------------------------------
# 2. WHERE THE SERIES IS
# ---------------------------------------------------------------------------

CHICAGO = [
	("Chicago.Fire.S14E01.1080p.WEB.h264-ETHEL", "/media/SERIES/Chicago Fire", 100),
	("14x02 - Chicago Fire.mkv", "/media/SERIES/Chicago Fire/", 200),
	("chicago fire s14e03 720p", "/media/SERIES/Chicago Fire", 300),
	("Chicago.Med.S10E01.1080p", "/media/SERIES/Chicago Med", 400),
	("Chicago.PD.S12E01.1080p", "/media/SERIES/Chicago PD", 500),
]
NEW = "Chicago.Fire.S14E04.1080p.WEB.h264-ETHEL"

check("the episodes of the series point at their folder",
	series_dir_candidates(NEW, CHICAGO, current_dir="/downloads", generic_dirs=["/downloads"]),
	[("/media/SERIES/Chicago Fire", True)])
check("a trailing slash is the same folder", dirs(NEW, CHICAGO), ["/media/SERIES/Chicago Fire"])
check("a show that shares a word is another show", dirs("Chicago.Med.S10E02", CHICAGO), ["/media/SERIES/Chicago Med"])
check("the user's example, renamed", dirs("14x04 - Chicago Fire.mkv", CHICAGO), ["/media/SERIES/Chicago Fire"])
check("a word of the title is not the title", dirs("Fire.S01E01", CHICAGO), [])
check("a longer title is not the title", dirs("Chicago.Fire.Rescue.S01E01", CHICAGO), [])
check("a movie never gets a series folder", dirs("Chicago.Fire.2019.1080p", CHICAGO), [])
check("nothing of the series", dirs("Severance.S02E01", CHICAGO), [])
check("no torrents at all", dirs(NEW, []), [])

BREAKING = [("Breaking.Bad.S05E16.1080p", "/tv/Breaking Bad", 1)]
check("El Camino is a movie: no Breaking Bad folder for it",
	dirs("El.Camino.A.Breaking.Bad.Movie.2019.1080p", BREAKING), [])
check("and a Breaking Bad episode never goes where El Camino is",
	dirs("Breaking.Bad.S01E01", [("El.Camino.A.Breaking.Bad.Movie.2019.1080p", "/movies", 1)]), [])

# Years
WHO = [("Doctor.Who.1963.S01E01", "/tv/Doctor Who (1963)", 1), ("Doctor.Who.2005.S01E01", "/tv/Doctor Who (2005)", 2)]
check("a year picks its own series", dirs("Doctor.Who.2005.S02E01", WHO), ["/tv/Doctor Who (2005)"])
check("the other year too", dirs("Doctor Who (1963) S02E01", WHO), ["/tv/Doctor Who (1963)"])
check("without a year both are possible, and both are offered",
	sorted(dirs("Doctor.Who.S02E01", WHO)), ["/tv/Doctor Who (1963)", "/tv/Doctor Who (2005)"])
check("so nothing is moved without asking", series_auto_dir(series_dir_candidates("Doctor.Who.S02E01", WHO)), None)
check("a reference without a year matches a name with one",
	dirs("Chicago Fire (2012) S14E05", CHICAGO), ["/media/SERIES/Chicago Fire"])
check("a folder named with another year is not the series",
	dirs("Chicago Fire (2012) S14E05", [], known_dirs=["/tv/Chicago Fire (1999)"]), [])

# The default download folder
STRAY = [("Chicago.Fire.S14E01", "/media/SERIES/Chicago Fire", 1),
		("Chicago.Fire.S14E02", "/downloads", 2), ("Chicago.Fire.S14E03", "/downloads", 3)]
check("the folder where everything lands is never the series folder",
	dirs(NEW, STRAY, generic_dirs=["/downloads"]), ["/media/SERIES/Chicago Fire"])
check("even when more episodes are still there",
	series_auto_dir(series_dir_candidates(NEW, STRAY, generic_dirs=["/downloads/"])), "/media/SERIES/Chicago Fire")
check("a generic folder named after the series does count",
	dirs(NEW, [("Chicago.Fire.S14E01", "/media/Chicago Fire", 1)], generic_dirs=["/media/Chicago Fire"]),
	["/media/Chicago Fire"])
check("an empty generic dir changes nothing", dirs(NEW, STRAY, generic_dirs=["", None]),
	["/media/SERIES/Chicago Fire", "/downloads"])

# Where the torrent already is
check("already in the series folder: nothing to suggest",
	dirs(NEW, CHICAGO, current_dir="/media/SERIES/Chicago Fire"), [])
check("already there, written with a trailing slash",
	dirs(NEW, CHICAGO, current_dir="/media/SERIES/Chicago Fire/"), [])
check("a stray episode elsewhere is no reason to move it",
	dirs(NEW, CHICAGO + [("Chicago.Fire.S14E09", "/old/stuff", 1)], current_dir="/media/SERIES/Chicago Fire"), [])
check("but from somewhere else the series folder is offered",
	dirs(NEW, CHICAGO, current_dir="/media/peliculas"), ["/media/SERIES/Chicago Fire"])

# Ranking
FLAT = [("Chicago.Fire.S13E01", "/data/series", 50), ("Chicago.Fire.S13E02", "/data/series", 60),
		("Chicago.Fire.S14E01", "/media/SERIES/Chicago Fire", 10)]
check("a folder named after the series goes before a shared one",
	dirs(NEW, FLAT), ["/media/SERIES/Chicago Fire", "/data/series"])
check("a shared folder alone is still offered",
	series_dir_candidates(NEW, FLAT[:2]), [("/data/series", False)])
check("but never moved to without asking", series_auto_dir(series_dir_candidates(NEW, FLAT[:2])), None)
TWO = [("Chicago.Fire.S14E01", "/a/Chicago Fire", 10), ("Chicago.Fire.S14E02", "/b/Chicago Fire", 20),
		("Chicago.Fire.S14E03", "/b/Chicago Fire", 30)]
check("more episodes first", dirs(NEW, TWO), ["/b/Chicago Fire", "/a/Chicago Fire"])
check("two named folders are a doubt", series_auto_dir(series_dir_candidates(NEW, TWO)), None)
TIE = [("Chicago.Fire.S14E01", "/a/Chicago Fire", 10), ("Chicago.Fire.S14E02", "/b/Chicago Fire", 20)]
check("a tie goes to the most recent", dirs(NEW, TIE), ["/b/Chicago Fire", "/a/Chicago Fire"])
check("a missing date is the oldest", dirs(NEW, [TIE[0], ("Chicago.Fire.S14E02", "/b/Chicago Fire", None)]),
	["/a/Chicago Fire", "/b/Chicago Fire"])
check("a torrent without folder is ignored", dirs(NEW, [("Chicago.Fire.S14E01", "", 1)]), [])
check("a torrent without name is ignored", dirs(NEW, [("", "/x/Chicago Fire", 1)]), [])
check("no candidates, nothing automatic", series_auto_dir([]), None)

# Favorites
check("a favorite named after the series counts with no torrent at all",
	series_dir_candidates(NEW, [], known_dirs=["/media/SERIES/Chicago Fire", "/media/SERIES"]),
	[("/media/SERIES/Chicago Fire", True)])
check("which is enough to move it", series_auto_dir(series_dir_candidates(NEW, [], known_dirs=["/tv/Chicago Fire/"])),
	"/tv/Chicago Fire")
check("a favorite that is not named after it does not", dirs(NEW, [], known_dirs=["/media/SERIES", "/downloads"]), [])
check("a favorite for another show does not", dirs(NEW, [], known_dirs=["/media/SERIES/Chicago Med"]), [])
check("a favorite with the series deeper in the path does not",
	dirs(NEW, [], known_dirs=["/media/Chicago Fire/extras"]), [])
check("a favorite with the year in parentheses", dirs(NEW, [], known_dirs=["/tv/Chicago Fire (2012)"]),
	["/tv/Chicago Fire (2012)"])
check("a favorite with dots", dirs(NEW, [], known_dirs=["/tv/chicago.fire"]), ["/tv/chicago.fire"])
check("the root is nobody's folder", dirs(NEW, [], known_dirs=["/", ""]), [])
check("a favorite and the torrents agree on one folder",
	series_dir_candidates(NEW, CHICAGO, known_dirs=["/media/SERIES/Chicago Fire"]), [("/media/SERIES/Chicago Fire", True)])

# Season folders
MAD = [("Mad.Men.S01E01", "/tv/Mad Men/Season 01", 1), ("Mad.Men.S01E02", "/tv/Mad Men/Season 01", 2)]
check("the same season, the same folder", dirs("Mad.Men.S01E03", MAD), ["/tv/Mad Men/Season 01"])
check("the next season, the next folder, padding kept", dirs("Mad.Men.S02E01", MAD), ["/tv/Mad Men/Season 02"])
check("a season folder inside the series folder counts as named",
	series_auto_dir(series_dir_candidates("Mad.Men.S02E01", MAD)), "/tv/Mad Men/Season 02")
check("a season over 9 with padding", dirs("Mad.Men.S10E01", MAD), ["/tv/Mad Men/Season 10"])
check("a pack of several seasons goes to the series folder", dirs("Mad.Men.S01-S03.1080p", MAD), ["/tv/Mad Men"])
check("Temporada without padding", dirs("Mad.Men.S12E01", [("Mad.Men.S11E01", "/tv/Mad Men/Temporada 11", 1)]),
	["/tv/Mad Men/Temporada 12"])
check("Temporada from 9 to 10", dirs("Mad.Men.S10E01", [("Mad.Men.S09E01", "/tv/Mad Men/Temporada 9", 1)]),
	["/tv/Mad Men/Temporada 10"])
check("a bare S01 folder", dirs("Mad.Men.S02E01", [("Mad.Men.S01E01", "/tv/Mad Men/S01", 1)]), ["/tv/Mad Men/S02"])
check("a season pack follows the season folders", dirs("Mad.Men.S03.1080p", MAD), ["/tv/Mad Men/Season 03"])
check("two seasons of folders become one for the next season",
	series_dir_candidates("Mad.Men.S03E01", MAD + [("Mad.Men.S02E01", "/tv/Mad Men/Season 02", 9)]),
	[("/tv/Mad Men/Season 03", True)])
check("a favorite season folder is followed too", dirs("Mad.Men.S02E01", [], known_dirs=["/tv/Mad Men/Season 01"]),
	["/tv/Mad Men/Season 02"])
check("a season folder of another show is not followed",
	dirs("Mad.Men.S02E01", [], known_dirs=["/tv/Lost/Season 01"]), [])
check("already in the next season folder", dirs("Mad.Men.S02E01", MAD, current_dir="/tv/Mad Men/Season 02"), [])
check("in last season's folder, the next one is offered",
	dirs("Mad.Men.S02E05", MAD, current_dir="/tv/Mad Men/Season 01"), ["/tv/Mad Men/Season 02"])
check("a season folder at the root is left as it is", dirs("Mad.Men.S02E01", [("Mad.Men.S01E01", "Season 01", 1)]),
	["Season 01"])
check("a folder with a number that is not a season is left as it is",
	dirs("Mad.Men.S02E01", [("Mad.Men.S01E01", "/tv/Mad Men 2007", 1)]), ["/tv/Mad Men 2007"])

# Windows paths (Deluge on Windows)
check("backslashes are kept", dirs("Mad.Men.S02E01", [("Mad.Men.S01E01", "D:\\TV\\Mad Men\\Temporada 1", 1)]),
	["D:\\TV\\Mad Men\\Temporada 2"])
check("a Windows series folder is named", series_auto_dir(series_dir_candidates("Mad.Men.S02E01",
	[("Mad.Men.S01E01", "D:\\TV\\Mad Men", 1)])), "D:\\TV\\Mad Men")

# Numbers that are no season: a year, or more digits than a season ever has.
# The folder is left as it is, and nothing breaks on the way
MYTH = [("MythBusters.S10E01.1080p", "/tv/MythBusters/Season 2010", 1)]
check("a season named after its year is no season 20",
	series_dir_candidates("MythBusters.S11E01.1080p", MYTH), [("/tv/MythBusters/Season 2010", False)])
check("so it is only offered", series_auto_dir(series_dir_candidates("MythBusters.S11E01.1080p", MYTH)), None)
check("the same goes for a favorite", dirs("MythBusters.S11E01.1080p", [], known_dirs=["/tv/MythBusters/Season 2010"]), [])
for folder in ("Season 2010", "Season 001", "Season 100", "Temporada 2010"):
	check(f"'{folder}' is left as it is", dirs("Mad.Men.S02E01", [("Mad.Men.S01E01", f"/tv/Mad Men/{folder}", 1)]),
		[f"/tv/Mad Men/{folder}"])
	check(f"'{folder}' is no season", key(folder), None)
check("Open Season is a movie, not season 20", series_identity("Open.Season.2006.1080p.BluRay.x264-GRP"), None)
check("nor is Killing Season", series_identity("Killing.Season.2013.1080p.BluRay"), None)
check("Season 2 still is one", key("Mad.Men.Season.2.1080p"), ("mad men", "", 2))

# A folder named after the series and its season: the season is swapped as
# well, never sending a new season into last season's folder
FIRE13 = [("Chicago Fire - Temporada 13 [HDTV][Cap.1310]", "/media/series/Chicago Fire - Temporada 13", 1)]
FIRE14 = "Chicago Fire - Temporada 14 [HDTV][Cap.1404]"
check("the next season of a 'Show - Temporada N' folder",
	series_dir_candidates(FIRE14, FIRE13), [("/media/series/Chicago Fire - Temporada 14", True)])
check("which is where it goes without asking", series_auto_dir(series_dir_candidates(FIRE14, FIRE13)),
	"/media/series/Chicago Fire - Temporada 14")
check("never into last season's", "/media/series/Chicago Fire - Temporada 13" in dirs("Chicago.Fire.S14E04", FIRE13), False)
check("the same season stays in it", dirs("Chicago Fire - Temporada 13 [HDTV][Cap.1311]", FIRE13),
	["/media/series/Chicago Fire - Temporada 13"])
check("a release name as the folder", series_dir_candidates("Show.Name.S02E01", [("Show.Name.S01E01", "/tv/Show.Name.S01", 1)]),
	[("/tv/Show.Name.S02", True)])
check("keeping its padding", dirs("Show.Name.S10E01", [("Show.Name.S09E01", "/tv/Show.Name.S09", 1)]), ["/tv/Show.Name.S10"])
check("from 9 to 10", dirs("Chicago.Fire.S10E01", [("Chicago.Fire.S09E01", "/media/Chicago Fire - Temporada 9", 1)]),
	["/media/Chicago Fire - Temporada 10"])
check("with the year of the show", dirs("Doctor.Who.2005.S02E01", [("Doctor.Who.2005.S01E01", "/tv/Doctor Who (2005) - Season 1", 1)]),
	["/tv/Doctor Who (2005) - Season 2"])
check("digits in the title are not the season", dirs("9-1-1.S02E01", [("9-1-1.S01E01", "/tv/9-1-1 - Temporada 1", 1)]),
	["/tv/9-1-1 - Temporada 2"])
check("with backslashes", dirs("Chicago.Fire.S14E01", [("Chicago.Fire.S13E01", "D:\\TV\\Chicago Fire - Temporada 13", 1)]),
	["D:\\TV\\Chicago Fire - Temporada 14"])
check("a favorite named that way is followed too",
	dirs("Chicago.Fire.S14E01", [], known_dirs=["/media/series/Chicago Fire - Temporada 13"]), ["/media/series/Chicago Fire - Temporada 14"])
check("a pack of several seasons goes next to the season folders, asking first",
	series_dir_candidates("Chicago.Fire.S01-S03.1080p", FIRE13), [("/media/series", False)])
check("the season folder of another show is left as it is, and only offered",
	series_dir_candidates("Chicago.Fire.S14E01", [("Chicago.Fire.S13E01", "/media/series/Chicago Med - Temporada 9", 1)]),
	[("/media/series/Chicago Med - Temporada 9", False)])
check("a folder for part of another season is no place for it",
	dirs("Stranger.Things.S05E01", [("Stranger.Things.S04E01", "/tv/Stranger Things S04 Vol 1", 1)]), [])
check("but it is for that season",
	dirs("Stranger.Things.S04E08", [("Stranger.Things.S04E01", "/tv/Stranger Things S04 Vol 1", 1)]), ["/tv/Stranger Things S04 Vol 1"])

# An older season: the number is written the way the folders write it, which
# a number with no leading zero cannot tell. 'Temporada 2' is what sits next
# to 'Temporada 13', never 'Temporada 02'
check("an older season of a 'Temporada 13' folder",
	dirs("Chicago.Fire.S02E01", [("Chicago.Fire.S13E01", "/tv/Chicago Fire/Temporada 13", 1)]), ["/tv/Chicago Fire/Temporada 2"])
check("named after the show too", dirs("Chicago.Fire.S02E01", FIRE13), ["/media/series/Chicago Fire - Temporada 2"])
check("a padded folder stays padded", dirs("Mad.Men.S02E01", [("Mad.Men.S09E01", "/tv/Mad Men/Season 09", 1)]),
	["/tv/Mad Men/Season 02"])
check("and so does a compact marker", dirs("Show.Name.S02E01", [("Show.Name.S13E01", "/tv/Show.Name.S13", 1)]), ["/tv/Show.Name.S02"])
check("a compact one with a single digit", dirs("Show.Name.S10E01", [("Show.Name.S9E01", "/tv/Show.Name.S9", 1)]), ["/tv/Show.Name.S10"])
# An English ordinal goes with its number
for season, folder in [(2, "2nd Season"), (3, "3rd Season"), (4, "4th Season"), (11, "11th Season"), (12, "12th Season"),
						(21, "21st Season"), (22, "22nd Season")]:
	check(f"'1st Season' for season {season}",
		dirs(f"Show.Name.S{season:02d}E01", [("Show.Name.S01E01", "/tv/Show Name/1st Season", 1)]), [f"/tv/Show Name/{folder}"])
check("an ordinal folder named after the show", series_dir_candidates("Show.Name.S02E01",
	[("Show.Name.S01E01", "/tv/Show Name 1st Season", 1)]), [("/tv/Show Name 2nd Season", True)])
# A spaced dash between 'Season' and its number
check("a 'Season - 13' folder", dirs("Show.Name.S14E01", [("Show.Name.S13E01", "/tv/Show Name/Season - 13", 1)]),
	["/tv/Show Name/Season - 14"])
check("is named", series_auto_dir(series_dir_candidates("Show.Name.S14E01", [("Show.Name.S13E01", "/tv/Show Name/Season - 13", 1)])),
	"/tv/Show Name/Season - 14")
check("a 'Show - Season - 1' name", key("Show - Season - 1 - 1080p"), ("show", "", 1))
# A pack whose dash number may be ten seasons is still that show's
check("a 'Season 1 - 10' pack", (key("Friends Season 1 - 10 [1080p BluRay x265]") or ("",))[0], "friends")

# The same series written differently
VARIANTS = ["Chicago.Fire.S14E01", "chicago fire 14x02", "CHICAGO_FIRE_S14E03", "Chicago Fire - 14x05 - Título",
			"[Grupo] Chicago Fire S14E06 [1080p]", "14x07 - Chicago Fire - 1080p.mkv"]
for variant in VARIANTS:
	check(f"'{variant}' is Chicago Fire", key(variant)[0], "chicago fire")

# ---------------------------------------------------------------------------
# 3. THE BOT
# ---------------------------------------------------------------------------

os.environ.setdefault("TELEGRAM_TOKEN", "0:fake")
os.environ.setdefault("TELEGRAM_ADMIN", "1")
os.environ.setdefault("LOCALE_PATH", os.path.join(REPO, "locale"))

import config
config.CONFIG_PATH = tempfile.mkdtemp()  # Never touch the real /config

import torrent_clients
from torrent_clients import PermanentTorrentError, TorrentClientError, TorrentStatus
from torrent_clients.base import TorrentInfo

_ids = itertools.count(1)


def new_id():
	return f"{next(_ids):040x}"


class FakeClient:
	supports_alt_speed = True
	supports_ratio_limit = False  # Not what these tests are about
	supports_torrent_speed_limit = False
	supports_reannounce = False
	supports_rename = True
	supports_verify = True
	supports_categories = False

	def __init__(self):
		self.reset()

	def reset(self):
		self.torrents = {}
		self.calls = []
		self.added = None  # Name the next added torrent takes
		self.fail_move = None
		self.fail_list = None
		self.categories = []
		self.session = {"version": "Fake 1.0", "alt_speed_enabled": False, "alt_speed_down": 50, "alt_speed_up": 10,
						"speed_limit_down": 0, "speed_limit_down_enabled": False,
						"speed_limit_up": 0, "speed_limit_up_enabled": False, "download_dir": "/downloads"}

	def put(self, name, download_dir, added=None, auto_managed=False, category=""):
		torrent = TorrentInfo(id=new_id(), name=name, status=TorrentStatus.SEEDING, progress=100.0,
							total_size=1000, download_dir=download_dir, auto_managed=auto_managed, category=category,
							added_date=added or datetime(2026, 1, 1), files=[(name, 1000, True)])
		self.torrents[torrent.id] = torrent
		return torrent

	def test_connection(self):
		return "Fake 1.0"

	def get_torrents(self, status=None, query=None):
		self.calls.append(("get_torrents",))
		if self.fail_list:
			raise self.fail_list
		# Like every real manager: a listing carries no file list, only
		# get_torrent of one torrent does
		return [dataclasses.replace(t, files=[]) for t in self.torrents.values()]

	def get_torrent(self, torrent_id):
		torrent = self.torrents.get(torrent_id)
		return copy.deepcopy(torrent) if torrent else None

	def add_torrent(self, magnet=None, torrent_data=None, download_dir=None, category=None):
		self.calls.append(("add_torrent", download_dir, category))
		directory = download_dir
		auto_managed = False
		if category:
			directory = dict(self.categories).get(category, "/downloads")
			auto_managed = True
		return self.put(self.added, directory, added=datetime(2026, 6, 1), auto_managed=auto_managed, category=category or "")

	def move_torrents(self, torrent_ids, new_dir):
		self.calls.append(("move", list(torrent_ids), new_dir))
		if self.fail_move:
			raise self.fail_move
		for torrent_id in torrent_ids:
			self.torrents[torrent_id].download_dir = new_dir

	def rename_torrent(self, torrent_id, new_name):
		self.calls.append(("rename", torrent_id, new_name))
		self.torrents[torrent_id].name = new_name

	def get_free_space(self, path):
		return 1024 ** 4

	def get_default_download_dir(self):
		return "/downloads"

	def get_download_dirs(self):
		return sorted({t.download_dir for t in self.torrents.values()} | {"/downloads"})

	def get_categories(self):
		return list(self.categories)

	def get_settings(self):
		return dict(self.session)

	def set_alt_speed(self, enabled):
		self.session["alt_speed_enabled"] = enabled

	def set_speed_limit(self, direction, kbps, enabled=True):
		if kbps is not None:
			self.session[f"speed_limit_{direction}"] = kbps
		self.session[f"speed_limit_{direction}_enabled"] = enabled


CLIENT = FakeClient()
torrent_clients.create_client = lambda config_module: CLIENT

_spec = importlib.util.spec_from_file_location("tcbot", os.path.join(REPO, "torrent-controller-bot.py"))
bot = importlib.util.module_from_spec(_spec)
sys.modules["tcbot"] = bot
_spec.loader.exec_module(bot)
bot_settings = bot.bot_settings

time.sleep = lambda seconds: None


class _InlineThread(threading.Thread):
	"""The move order runs in a thread: inline here, so its outcome is known
	when the button returns"""
	def start(self):
		self.run()


bot.threading = type("ThreadingProxy", (), {"Thread": _InlineThread, "Lock": threading.Lock})

SCREENS = []  # (kind, text, markup) of every message sent or edited


class _Sent:
	message_id = 500


def _send(chat_id, text, **kw):
	SCREENS.append(("send", text, kw.get("reply_markup")))
	return _Sent()


bot.bot.send_message = _send
bot.bot.edit_message_text = lambda text, chat_id, message_id, **kw: SCREENS.append(("edit", text, kw.get("reply_markup"))) or True
bot.bot.edit_message_reply_markup = lambda chat_id, message_id, reply_markup=None: SCREENS.append(("markup", None, reply_markup)) or True
NOTIFIED = []
bot.notify = lambda text, chat_id=None, thread_id=None, reply_markup=None: NOTIFIED.append((text, reply_markup)) or _Sent()


def fresh(**settings):
	CLIENT.reset()
	bot._new_series_given.clear()
	SCREENS.clear()
	NOTIFIED.clear()
	defaults = {"auto_download": False, "auto_download_dir": "", "auto_category": "", "auto_rename": False,
				"auto_move_series": False, "auto_move_series_external": False, "new_series_dir": "", "notify_external_added": False,
				"favorite_dirs": [], "low_space_warning": True, "notify_completed": False,
				"new_series_template": "", "movie_dir": "", "movie_dir_template": ""}
	defaults.update(settings)
	for name, value in defaults.items():
		bot_settings.set(name, value)


def buttons(markup):
	if markup is None:
		return []
	return [(b.text, b.callback_data) for row in markup.keyboard for b in row]


def button_texts(markup):
	return [text for text, _ in buttons(markup)]


def last():
	return SCREENS[-1]


def roundtrip(text):
	"""What Telegram gives back as html_text: the entities come back as tags,
	but the escaping is its own (it only escapes &, < and >), so an apostrophe
	the bot sent as &#x27; comes back as a plain one"""
	return text.replace("&#x27;", "'").replace("&quot;", '"')


def press(data, message_html=None):
	bot.dispatch_callback(1, 100, 1, data, message_html=message_html)


def chicago():
	CLIENT.put("Chicago.Fire.S14E01.1080p.WEB.h264-ETHEL", "/media/SERIES/Chicago Fire", added=datetime(2026, 9, 1))
	CLIENT.put("14x02 - Chicago Fire.mkv", "/media/SERIES/Chicago Fire", added=datetime(2026, 9, 8))
	CLIENT.put("14x03 - Chicago Fire.mkv", "/media/SERIES/Chicago Fire", added=datetime(2026, 9, 15))
	CLIENT.put("Chicago.Med.S10E01.1080p", "/media/SERIES/Chicago Med", added=datetime(2026, 9, 16))
	CLIENT.put("Some.Movie.2024.1080p", "/media/PELIS", added=datetime(2026, 9, 17))


def series_buttons(markup):
	return [text for text in button_texts(markup) if text.startswith("✨")]


# --- The folder picker when adding -----------------------------------------
fresh(favorite_dirs=[f"/fav/{n}" for n in range(20)])
chicago()
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="magnet:?xt=urn:btih:abc")
bot.ask_download_dir(1, pending_id, "Chicago.Fire.S14E04.1080p")
kind, text, markup = last()
check("the series folder is the first button", button_texts(markup)[0], "✨ /media/SERIES/Chicago Fire")
check("only once", len(series_buttons(markup)), 1)
check("on the first page even with 20 favorites", any("Chicago Fire" in t for t in button_texts(markup)), True)
check("the message tells why", bot.get_text("SERIES_DIR_HINT", "Chicago Fire") in text, True)
dir_id = bot.get_dir_id("/media/SERIES/Chicago Fire")
check("the button adds it there", buttons(markup)[0][1], bot.build_call("addTo", pending_id, dir_id))
check("the favorites come right after", button_texts(markup)[1], "📂 /fav/0")
check("the folder is not repeated further on",
	sum(1 for t in button_texts(markup) if t.endswith("Chicago Fire")), 1)
bot.ask_download_dir(1, pending_id, "Chicago.Fire.S14E04.1080p", message_id=100, dir_page=1)
kind, text, markup = last()
check("page two has no ✨", series_buttons(markup), [])
check("and does not repeat the folder", any(t.endswith("SERIES/Chicago Fire") for t in button_texts(markup)), False)

fresh(favorite_dirs=["/media/SERIES/Chicago Fire", "/media/PELIS"])
chicago()
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="m")
bot.ask_download_dir(1, pending_id, "Chicago.Fire.S14E04.1080p")
kind, text, markup = last()
check("a favorite that is the series folder gets the ✨ instead of 📂",
	[t for t in button_texts(markup) if "Chicago Fire" in t], ["✨ /media/SERIES/Chicago Fire"])
check("and goes first", button_texts(markup)[0], "✨ /media/SERIES/Chicago Fire")

fresh()
chicago()
pending_id = bot.new_pending_torrent("Some.Other.Movie.2025.1080p", magnet="m")
before = len(CLIENT.calls)
bot.ask_download_dir(1, pending_id, "Some.Other.Movie.2025.1080p")
kind, text, markup = last()
check("a movie gets no ✨", series_buttons(markup), [])
check("nor the hint", "✨" in text, False)
check("and the manager is not even asked for the torrents of a movie",
	[c for c in CLIENT.calls[before:] if c == ("get_torrents",)], [])

fresh()
chicago()
pending_id = bot.new_pending_torrent("Severance.S02E01.1080p", magnet="m")
bot.ask_download_dir(1, pending_id, "Severance.S02E01.1080p")
check("a series with nothing in the manager gets no ✨", series_buttons(last()[2]), [])

fresh()
chicago()
CLIENT.fail_list = TorrentClientError("down")
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="m")
bot.ask_download_dir(1, pending_id, "Chicago.Fire.S14E04.1080p")
check("a manager that does not answer still shows the picker", "📂" in " ".join(button_texts(last()[2])) or
	bot.get_text("BUTTON_WRITE_DIR") in button_texts(last()[2]), True)
check("without ✨", series_buttons(last()[2]), [])

# The name inside a .torrent file, not the file name
fresh()
chicago()
data = b"d8:announce3:abc4:infod6:lengthi10e4:name25:Chicago.Fire.S14E04.1080p12:piece lengthi1ee"
pending_id = bot.new_pending_torrent("123456", data=data)
bot.ask_download_dir(1, pending_id, "123456")
check("a .torrent named with a number is recognised by the name inside it",
	series_buttons(last()[2]), ["✨ /media/SERIES/Chicago Fire"])
check("torrent_data_name reads it", bot.torrent_data_name(data), "Chicago.Fire.S14E04.1080p")
check("torrent_data_name without data", bot.torrent_data_name(None), None)
check("torrent_data_name with garbage", bot.torrent_data_name(b"garbage"), None)

# Two folders
fresh()
CLIENT.put("Doctor.Who.1963.S01E01", "/tv/Doctor Who (1963)")
CLIENT.put("Doctor.Who.2005.S01E01", "/tv/Doctor Who (2005)")
CLIENT.put("Doctor.Who.2005.S01E02", "/tv/Doctor Who (2005)")
pending_id = bot.new_pending_torrent("Doctor.Who.S02E01", magnet="m")
bot.ask_download_dir(1, pending_id, "Doctor.Who.S02E01")
check("two possible folders, two ✨, most episodes first", series_buttons(last()[2]),
	["✨ /tv/Doctor Who (2005)", "✨ /tv/Doctor Who (1963)"])
CLIENT.put("Doctor.Who.S01E01", "/tv/Doctor Who")
bot.ask_download_dir(1, pending_id, "Doctor.Who.S02E01")
check("never more than two", len(series_buttons(last()[2])), bot.SERIES_SUGGESTIONS_MAX)

# --- Managers with categories: the category screen ---------------------------
fresh()
chicago()
CLIENT.categories = [("Series", "/media/SERIES"), ("Pelis", "/media/PELIS")]
bot.client.supports_categories = True
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="m")
bot.ask_add_category(1, pending_id, "Chicago.Fire.S14E04.1080p")
kind, text, markup = last()
check("the series folder goes above the categories", button_texts(markup)[0], "✨ /media/SERIES/Chicago Fire")
check("and adds it to that folder", buttons(markup)[0][1],
	bot.build_call("addTo", pending_id, bot.get_dir_id("/media/SERIES/Chicago Fire")))
check("with the hint", bot.get_text("SERIES_DIR_HINT", "Chicago Fire") in text, True)
check("the categories are still there", any(t.startswith("🏷️") for t in button_texts(markup)), True)
pending_id = bot.new_pending_torrent("Some.Movie.2025", magnet="m")
bot.ask_add_category(1, pending_id, "Some.Movie.2025")
check("a movie gets the category screen as always", button_texts(last()[2])[0].startswith("🏷️"), True)
bot.client.supports_categories = False

# --- The move screen ---------------------------------------------------------
fresh()
chicago()
stray = CLIENT.put("Chicago.Fire.S14E04.1080p", "/downloads")
press(bot.build_call("move", stray.id, config.FILTER_ALL, 0))
kind, text, markup = last()
check("moving an episode offers its series folder first", button_texts(markup)[0], "✨ /media/SERIES/Chicago Fire")
check("with the hint", bot.get_text("SERIES_DIR_HINT", "Chicago Fire") in text, True)
placed = CLIENT.put("Chicago.Fire.S14E05.1080p", "/media/SERIES/Chicago Fire")
press(bot.build_call("move", placed.id, config.FILTER_ALL, 0))
check("one already in its folder gets no ✨", series_buttons(last()[2]), [])
check("nor the hint", bot.get_text("SERIES_DIR_HINT", "Chicago Fire") in last()[1], False)
alone = CLIENT.put("Lonely.Show.S01E01", "/downloads")
press(bot.build_call("move", alone.id, config.FILTER_ALL, 0))
check("an episode does not suggest the folder it is in to itself", series_buttons(last()[2]), [])

# --- The automatic add, without the automatic move ---------------------------
fresh(auto_download=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p.WEB.h264-ETHEL"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p.WEB.h264-ETHEL", magnet="m")
kind, text, markup = last()
check("it is added where it was going to", CLIENT.calls[-1] if CLIENT.calls[-1][0] == "add_torrent" else
	[c for c in CLIENT.calls if c[0] == "add_torrent"][-1], ("add_torrent", "/downloads", None))
check("the add message says where it is", "📂 <code>/downloads</code>" in text, True)
check("and suggests the series folder at the end",
	text.endswith(bot.get_text("SERIES_SUGGEST_ONE", "/media/SERIES/Chicago Fire", "Chicago Fire")), True)
check("separated from the rest", f"\n\n{bot.get_text('SERIES_SUGGEST_ONE', '/media/SERIES/Chicago Fire', 'Chicago Fire')}" in text, True)
added_id = [t for t in CLIENT.torrents.values() if t.name == CLIENT.added][0].id
check("with Move and Cancel", button_texts(markup),
	[bot.get_text("BUTTON_SERIES_MOVE", "/media/SERIES/Chicago Fire"), bot.get_text("BUTTON_CANCEL")])
check("Move carries the torrent and the folder", buttons(markup)[0][1],
	bot.build_call("serMove", added_id, bot.get_dir_id("/media/SERIES/Chicago Fire")))
check("the callback fits in Telegram", all(len(c.encode()) <= 64 for _, c in buttons(markup)), True)
check("nothing was moved yet", [c for c in CLIENT.calls if c[0] == "move"], [])
add_message = text

# Move
SCREENS.clear()
press(buttons(markup)[0][1], message_html=roundtrip(add_message))
check("Move moves it", [c for c in CLIENT.calls if c[0] == "move"], [("move", [added_id], "/media/SERIES/Chicago Fire")])
check("first saying it is moving", bot.get_text("SERIES_MOVING", "/media/SERIES/Chicago Fire") in SCREENS[0][1], True)
kind, text, markup = last()
check("then the same add message is edited, not a new one", kind, "edit")
check("its 📂 line now tells the new folder", "📂 <code>/media/SERIES/Chicago Fire</code>" in text, True)
check("the old folder is gone", "/downloads" in text, False)
check("the suggestion is gone", "💡" in text, False)
check("no 'moved to' line", bot.get_text("SERIES_MOVED", "/media/SERIES/Chicago Fire") in text, False)
check("no buttons left", markup, None)
check("the rest of the message is untouched", text.split("\n")[0], add_message.split("\n")[0])
check("no new message was sent", [s for s in SCREENS if s[0] == "send"], [])

# Cancel
fresh(auto_download=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
add_message = last()[1]
press(bot.build_call("serDrop"), message_html=roundtrip(add_message))
kind, text, markup = last()
check("Cancel edits the message", kind, "edit")
check("without the suggestion", "💡" in text, False)
check("keeping where it is", "📂 <code>/downloads</code>" in text, True)
check("and without buttons", markup, None)
check("exactly the message before the suggestion", text, add_message.split("\n\n💡")[0])
check("nothing is moved", [c for c in CLIENT.calls if c[0] == "move"], [])
press(bot.build_call("serDrop"))
check("a Cancel with no message to read only drops the buttons", last()[0], "markup")

# Move with an apostrophe and an ampersand in the folder
fresh(auto_download=True)
CLIENT.put("Grey's.Anatomy.S21E01", "/tv/Grey's Anatomy & Co")
CLIENT.added = "Grey's.Anatomy.S21E02"
bot.start_add_flow(1, "Grey's.Anatomy.S21E02", magnet="m")
kind, add_message, markup = last()
check("a folder with HTML characters is suggested",
	button_texts(markup)[0], bot.get_text("BUTTON_SERIES_MOVE", bot.truncate_dir("/tv/Grey's Anatomy & Co")))
press(buttons(markup)[0][1], message_html=roundtrip(add_message).replace("&#x27;", "'"))
kind, text, markup = last()
check("the 📂 line is rewritten with it escaped", "📂 <code>/tv/Grey's Anatomy &amp; Co</code>" in text, True)
check("and the suggestion removed", "💡" in text, False)

# Move fails
fresh(auto_download=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
kind, add_message, markup = last()
CLIENT.fail_move = PermanentTorrentError("disk full")
press(buttons(markup)[0][1], message_html=roundtrip(add_message))
kind, text, markup = last()
check("a refused move keeps the add message", text.startswith(add_message.split("\n\n💡")[0]), True)
check("telling why", bot.get_text("MOVE_REFUSED", "disk full") in text, True)
check("the 📂 line still tells the truth", "📂 <code>/downloads</code>" in text, True)
check("no suggestion left behind", "💡" in text, False)

# Buttons that outlived a restart, a torrent that is gone
fresh(auto_download=True)
press(bot.build_call("serMove", "f" * 40, "99999"), message_html="✅ Añadido <b>x</b>\n📂 <code>/downloads</code>\n\n💡 Esto quizá...")
check("a folder id the bot forgot says so", bot.get_text("SERIES_EXPIRED") in last()[1], True)
check("keeping the message", last()[1].startswith("✅ Añadido <b>x</b>\n📂 <code>/downloads</code>"), True)
check("and nothing moves", [c for c in CLIENT.calls if c[0] == "move"], [])
press(bot.build_call("serMove", "f" * 40, bot.get_dir_id("/tv/x")), message_html="✅ Añadido <b>x</b>\n📂 <code>/downloads</code>\n\n💡 Esto...")
check("a torrent that was deleted says so", bot.get_text("TORRENT_NOT_FOUND") in last()[1], True)
check("and nothing moves either", [c for c in CLIENT.calls if c[0] == "move"], [])
press(bot.build_call("serMove", "f" * 40, "99999"))
check("without the message to read, the expiry alone", last()[1], bot.get_text("SERIES_EXPIRED"))

# What gets no suggestion
fresh(auto_download=True)
chicago()
CLIENT.added = "Some.New.Movie.2026.1080p"
bot.start_add_flow(1, "Some.New.Movie.2026.1080p", magnet="m")
check("a movie added automatically gets no suggestion", ("💡" in last()[1], last()[2]), (False, None))
CLIENT.added = "Severance.S02E01"
bot.start_add_flow(1, "Severance.S02E01", magnet="m")
check("a series with nothing in the manager neither", ("💡" in last()[1], last()[2]), (False, None))

fresh(auto_download=True, auto_download_dir="/media/SERIES/Chicago Fire")
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("added straight into the series folder: nothing to suggest", ("💡" in last()[1], last()[2]), (False, None))

fresh(auto_download=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="m")
bot.do_add_torrent(1, 100, pending_id, "/media/PELIS")
check("a folder the user picked is never second-guessed", "💡" in last()[1], False)

# qBittorrent with an automatic category
fresh(auto_download=True, auto_category="Series")
bot.client.supports_categories = True
CLIENT.categories = [("Series", "/media/SERIES")]
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("an auto managed torrent follows its category: no suggestion", ("💡" in last()[1], last()[2]), (False, None))
bot_settings.set("auto_move_series", True)
CLIENT.calls.clear()
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("nor an automatic move: the category decides",
	[c for c in CLIENT.calls if c[0] in ("add_torrent", "move")], [("add_torrent", "", "Series")])
bot.client.supports_categories = False

# A list that fails while looking for the series
fresh(auto_download=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
_real_get_torrents = CLIENT.get_torrents
CLIENT.get_torrents = lambda status=None, query=None: (_ for _ in ()).throw(TorrentClientError("busy"))
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("a manager that cannot list still gets the torrent added", bot.get_text("ADD_OK", "Chicago.Fire.S14E04.1080p", "/downloads") in last()[1], True)
check("just without suggestion", last()[2], None)
CLIENT.get_torrents = _real_get_torrents

# --- The automatic add, with the automatic move --------------------------------
fresh(auto_download=True, auto_move_series=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p.WEB.h264-ETHEL"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p.WEB.h264-ETHEL", magnet="m")
kind, text, markup = last()
check("it is added straight into the series folder, not moved",
	[c for c in CLIENT.calls if c[0] in ("add_torrent", "move")], [("add_torrent", "/media/SERIES/Chicago Fire", None)])
check("the add message tells that folder", "📂 <code>/media/SERIES/Chicago Fire</code>" in text, True)
check("and why", text.endswith(bot.get_text("SERIES_PLACED", "Chicago Fire")), True)
check("no 'moved' line", bot.get_text("SERIES_MOVED", "/media/SERIES/Chicago Fire") in text, False)
added_id = [t for t in CLIENT.torrents.values() if t.name == CLIENT.added][0].id
check("with an undo button and an OK one, side by side", [buttons(markup)], [[
	(bot.get_text("BUTTON_SERIES_UNDO"), bot.build_call("serUndo", added_id, bot.get_dir_id("/downloads"))),
	(bot.get_text("BUTTON_SERIES_KEEP"), bot.build_call("serKeep"))]])
check("in a single row", len(markup.keyboard), 1)
check("a single message", [s[0] for s in SCREENS], ["send"])
add_message = text

press(buttons(markup)[0][1], message_html=roundtrip(add_message))
kind, text, markup = last()
check("Undo moves it where it would have gone", [c for c in CLIENT.calls if c[0] == "move"],
	[("move", [added_id], "/downloads")])
check("editing the same message", kind, "edit")
check("whose 📂 line tells it", "📂 <code>/downloads</code>" in text, True)
check("without the series line", bot.get_text("SERIES_PLACED", "Chicago Fire") in text, False)
check("nor buttons", markup, None)

fresh(auto_download=True, auto_move_series=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
CLIENT.calls.clear()
press(buttons(last()[2])[1][1], message_html=roundtrip(last()[1]))
check("OK only drops the buttons, keeping the message", (last()[0], last()[2]), ("markup", None))
check("and nothing is moved", [c for c in CLIENT.calls if c[0] == "move"], [])

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/media/incoming")
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("the undo goes back to the automatic folder",
	buttons(last()[2])[0][1], bot.build_call("serUndo", [t for t in CLIENT.torrents.values() if t.name == CLIENT.added][0].id,
											bot.get_dir_id("/media/incoming")))

fresh(auto_download=True, auto_move_series=True)
CLIENT.put("Mad.Men.S01E01", "/tv/Mad Men/Season 01")
CLIENT.added = "Mad.Men.S02E01.1080p"
bot.start_add_flow(1, "Mad.Men.S02E01.1080p", magnet="m")
check("a new season goes straight to its new season folder",
	[c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/tv/Mad Men/Season 02", None)])

fresh(auto_download=True, auto_move_series=True)
CLIENT.put("Chicago Fire - Temporada 13 [HDTV][Cap.1310]", "/media/series/Chicago Fire - Temporada 13")
CLIENT.added = "Chicago Fire - Temporada 14 [HDTV][Cap.1404]"
bot.start_add_flow(1, CLIENT.added, magnet="m")
check("and so it does when the folder is named after the show too, not into last season's",
	[c for c in CLIENT.calls if c[0] in ("add_torrent", "move")], [("add_torrent", "/media/series/Chicago Fire - Temporada 14", None)])

# 'Season 2010' is no season 20: nothing breaks, and that folder is only offered
fresh(auto_download=True, auto_move_series=True)
CLIENT.put("MythBusters.S10E01.1080p", "/tv/MythBusters/Season 2010")
CLIENT.added = "MythBusters.S11E01.1080p"
bot.start_add_flow(1, CLIENT.added, magnet="m")
check("a season folder named after its year does not break the automatic add",
	[c for c in CLIENT.calls if c[0] in ("add_torrent", "move")], [("add_torrent", "/downloads", None)])
check("its folder is only offered", bot.get_text("SERIES_SUGGEST_ONE", "/tv/MythBusters/Season 2010", "MythBusters") in last()[1], True)
fresh()
CLIENT.put("MythBusters.S10E01.1080p", "/tv/MythBusters/Season 2010")
pending_id = bot.new_pending_torrent("MythBusters.S11E01.1080p", magnet="m")
bot.ask_download_dir(1, pending_id, "MythBusters.S11E01.1080p")
check("nor the folder picker", series_buttons(last()[2]), ["✨ /tv/MythBusters/Season 2010"])
stray = CLIENT.put("MythBusters.S11E02.1080p", "/downloads")
press(bot.build_call("move", stray.id, config.FILTER_ALL, 0))
check("nor the move screen", series_buttons(last()[2]), ["✨ /tv/MythBusters/Season 2010"])

fresh(auto_download=True, auto_move_series=True)
CLIENT.put("Doctor.Who.1963.S01E01", "/tv/Doctor Who (1963)")
CLIENT.put("Doctor.Who.2005.S01E01", "/tv/Doctor Who (2005)")
CLIENT.added = "Doctor.Who.S02E01"
bot.start_add_flow(1, "Doctor.Who.S02E01", magnet="m")
check("in doubt it is not moved", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/downloads", None)])
check("but both folders are offered", len([b for b in button_texts(last()[2]) if b.startswith("📦")]), 2)
check("with the text for several folders", bot.get_text("SERIES_SUGGEST_MANY", "Doctor Who") in last()[1], True)

fresh(auto_download=True, auto_move_series=True)
CLIENT.put("Chicago.Fire.S13E01", "/data/series")
CLIENT.added = "Chicago.Fire.S14E04"
bot.start_add_flow(1, "Chicago.Fire.S14E04", magnet="m")
check("a folder not named after the series is never chosen without asking",
	[c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/downloads", None)])
check("only offered", bot.get_text("SERIES_SUGGEST_ONE", "/data/series", "Chicago Fire") in last()[1], True)

fresh(auto_download=True, auto_move_series=True)
CLIENT.put("Breaking.Bad.S05E16", "/tv/Breaking Bad")
CLIENT.added = "El.Camino.A.Breaking.Bad.Movie.2019.1080p"
bot.start_add_flow(1, "El.Camino.A.Breaking.Bad.Movie.2019.1080p", magnet="m")
check("El Camino goes where movies go", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/downloads", None)])
check("with nothing about Breaking Bad", (last()[2], "Breaking" in last()[1].split("\n", 1)[1]), (None, False))

fresh(auto_download=True, auto_move_series=True)
chicago()
data = b"d4:infod6:lengthi10e4:name25:Chicago.Fire.S14E04.1080p12:piece lengthi1ee"
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "777", data=data)
check("a .torrent named with a number goes by the name inside it",
	[c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/media/SERIES/Chicago Fire", None)])

fresh(auto_download=True, auto_move_series=True)
chicago()
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.start_add_flow(1, "magnet", magnet="magnet:?xt=urn:btih:abc")
check("a magnet without a name is added as always",
	[c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/downloads", None)])
check("and once the manager knows its name, the folder is offered",
	bot.get_text("SERIES_SUGGEST_ONE", "/media/SERIES/Chicago Fire", "Chicago Fire") in last()[1], True)

fresh(auto_download=False, auto_move_series=True)
chicago()
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="m")
CLIENT.added = "Chicago.Fire.S14E04.1080p"
bot.do_add_torrent(1, 100, pending_id, "/media/PELIS")
check("asking for the folder, the answer is the folder: no automatic move",
	[c for c in CLIENT.calls if c[0] in ("add_torrent", "move")], [("add_torrent", "/media/PELIS", None)])

# --- The automatic move needs the automatic download ----------------------------
# When the bot asks for the folder, the series folder is already the first
# button: the setting only changes what the bot does when it does not ask
fresh(auto_download=False, auto_move_series=True)
chicago()
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("without the automatic download it still asks", [c for c in CLIENT.calls if c[0] == "add_torrent"], [])
check("offering the series folder first", series_buttons(last()[2]), ["✨ /media/SERIES/Chicago Fire"])
check("so it is not active", bot.auto_move_series_enabled(), False)

fresh(auto_download=False, auto_move_series=True)
bot.client.supports_categories = True
CLIENT.categories = [("Series", "/media/SERIES")]
chicago()
bot.start_add_flow(1, "Chicago.Fire.S14E04.1080p", magnet="m")
check("with categories it asks the category, the folder first", (
	[c for c in CLIENT.calls if c[0] == "add_torrent"], button_texts(last()[2])[0]), ([], "✨ /media/SERIES/Chicago Fire"))
bot.client.supports_categories = False

# --- Torrents added outside the bot ------------------------------------------
def external(name, directory="/downloads", **kwargs):
	states = bot.poll_torrents(None)
	torrent = CLIENT.put(name, directory, **kwargs)
	bot.poll_torrents(states)
	return torrent


fresh(notify_external_added=True)
chicago()
torrent = external("Chicago.Fire.S14E04.1080p")
check("the notice of an external torrent suggests the folder", len(NOTIFIED), 1)
text, markup = NOTIFIED[0]
check("at its end", text.endswith(bot.get_text("SERIES_SUGGEST_ONE", "/media/SERIES/Chicago Fire", "Chicago Fire")), True)
check("with the buttons", buttons(markup)[0][1], bot.build_call("serMove", torrent.id, bot.get_dir_id("/media/SERIES/Chicago Fire")))
check("nothing moved", [c for c in CLIENT.calls if c[0] == "move"], [])
press(buttons(markup)[0][1], message_html=roundtrip(text))
check("Move edits the notice with the new folder", "📂 <code>/media/SERIES/Chicago Fire</code>" in last()[1], True)
check("dropping the suggestion", "💡" in last()[1], False)
check("keeping the header", last()[1].startswith(text.split("\n")[0]), True)

fresh(notify_external_added=False)
chicago()
external("Chicago.Fire.S14E04.1080p")
check("with the notice off nothing is told", NOTIFIED, [])
check("nor looked for", [c for c in CLIENT.calls if c[0] == "move"], [])

fresh(notify_external_added=True, auto_download=True, auto_move_series=True)
chicago()
torrent = external("Chicago.Fire.S14E04.1080p")
check("the automatic move alone does not touch external torrents", [c for c in CLIENT.calls if c[0] == "move"], [])
check("they are only suggested", "💡" in NOTIFIED[0][0], True)

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
torrent = external("Chicago.Fire.S14E04.1080p")
check("with external on, an external torrent is moved (it is already in the manager)",
	[c for c in CLIENT.calls if c[0] == "move"], [("move", [torrent.id], "/media/SERIES/Chicago Fire")])
check("the notice goes out at once saying where it is going",
	NOTIFIED[0][0].endswith(bot.get_text("SERIES_MOVING", "/media/SERIES/Chicago Fire")), True)
_, text, markup = last()  # The move, delivered in the background, edits the notice
check("the notice tells the final folder", "📂 <code>/media/SERIES/Chicago Fire</code>" in text, True)
check("not the one it arrived in", "/downloads" in text, False)
check("and why", text.endswith(bot.get_text("SERIES_PLACED", "Chicago Fire")), True)
check("with undo back to where it arrived", buttons(markup)[0][1], bot.build_call("serUndo", torrent.id, bot.get_dir_id("/downloads")))

fresh(notify_external_added=True, auto_download=False, auto_move_series=True, auto_move_series_external=True)
chicago()
external("Chicago.Fire.S14E04.1080p")
check("without the automatic download no external torrent is moved", [c for c in CLIENT.calls if c[0] == "move"], [])
check("only suggested", "💡" in NOTIFIED[0][0], True)

fresh(notify_external_added=False, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
torrent = external("Chicago.Fire.S14E04.1080p")
check("a move is told even with the external notice off", len(NOTIFIED), 1)
check("since the torrent changed without anyone asking", "📂 <code>/media/SERIES/Chicago Fire</code>" in last()[1], True)
external("Some.Movie.2025.1080p")
check("but a movie still says nothing", len(NOTIFIED), 1)
external("Doctor.Who.S01E01")
check("nor a series with nothing to go by", len(NOTIFIED), 1)

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
CLIENT.fail_move = TorrentClientError("busy")
torrent = external("Chicago.Fire.S14E04.1080p")
check("a failed external move is told in its notice", last()[1].endswith(bot.get_text("MOVE_GIVE_UP", "busy")), True)
check("without the undo and keep buttons of a move that happened", last()[2], None)
check("telling the folder it is really in", "📂 <code>/downloads</code>" in last()[1], True)

fresh(notify_external_added=False, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
CLIENT.fail_move = TorrentClientError("busy")
external("Chicago.Fire.S14E04.1080p")
check("with the notice off a failed move is told too: the bot tried to move its data",
	(len(NOTIFIED), last()[1].endswith(bot.get_text("MOVE_GIVE_UP", "busy"))), (1, True))
CLIENT.fail_move = None

# The monitor does not wait for the data to move: a manager still moving it
# when the order times out is told as moving, then as moved once it answers
fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
CLIENT.fail_move = TorrentClientError("timed out")
_real_client_move = CLIENT.move_torrents
_moves = []


def _times_out_once(torrent_ids, new_dir):
	_moves.append(new_dir)
	if len(_moves) == 1:
		raise TorrentClientError("timed out")
	CLIENT.fail_move = None
	return _real_client_move(torrent_ids, new_dir)


CLIENT.move_torrents = _times_out_once
torrent = external("Chicago.Fire.S14E04.1080p")
CLIENT.move_torrents = _real_client_move
check("a move that timed out is retried, not told as staying behind", "📂 <code>/media/SERIES/Chicago Fire</code>" in last()[1], True)
check("and ends told as placed", last()[1].endswith(bot.get_text("SERIES_PLACED", "Chicago Fire")), True)

# Managers report when a torrent was added as a unix number: the tie still goes to the most recent
fresh()
CLIENT.put("Show.Name.S01E01.1080p", "/a/Show Name", added=1_700_000_000)
CLIENT.put("Show.Name.S01E02.1080p", "/b/Show Name", added=1_800_000_000)
check("a tie goes to the most recent with the unix times managers report", bot.series_dirs("Show.Name.S01E03.1080p")[0], "/b/Show Name")
# A folder the parser cannot make sense of does not take the screens down
_real_candidates = bot.series_dir_candidates
bot.series_dir_candidates = lambda *a, **k: next(iter([]))
check("a parser failure only means no suggestion", bot.series_candidates("Show.Name.S01E03.1080p"), [])
bot.series_dir_candidates = _real_candidates

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
torrent = external("Chicago.Fire.S14E04.1080p", auto_managed=True, category="Series")
check("an external auto managed torrent is never moved", [c for c in CLIENT.calls if c[0] == "move"], [])
check("nor suggested", "💡" in NOTIFIED[0][0], False)

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True)
chicago()
torrent = external("Chicago.Fire.S14E04.1080p", directory="/media/SERIES/Chicago Fire")
check("an external torrent already in place is left alone", [c for c in CLIENT.calls if c[0] == "move"], [])
check("and told as always", (len(NOTIFIED), "💡" in NOTIFIED[0][0], NOTIFIED[0][1]), (1, False, None))

# --- A series nobody has yet, with a folder for new series -------------------
def add_auto(name):
	CLIENT.calls.clear()
	CLIENT.added = name
	bot.start_add_flow(1, name, magnet="m")
	return [c for c in CLIENT.calls if c[0] in ("add_torrent", "move")]


fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS")
chicago()
check("without a folder for new series, a new series stays in the automatic folder",
	add_auto("The.Bear.S03E01.1080p"), [("add_torrent", "/ssd/PELICULAS", None)])
check("with nothing about a series folder", ("✨" in last()[1], last()[2]), (False, None))

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES/")
chicago()
check("with one, a new series goes to a folder named after it in there",
	add_auto("The.Bear.S03E01.1080p.WEB"), [("add_torrent", "/ssd/SERIES/The Bear", None)])
kind, text, markup = last()
check("the add message tells that folder", "📂 <code>/ssd/SERIES/The Bear</code>" in text, True)
check("and that it is a new series", text.endswith(bot.get_text("SERIES_PLACED_NEW", "The Bear")), True)
bear_id = [t for t in CLIENT.torrents.values() if t.name == CLIENT.added][0].id
check("with undo back to the automatic folder, and OK", buttons(markup), [
	(bot.get_text("BUTTON_SERIES_UNDO"), bot.build_call("serUndo", bear_id, bot.get_dir_id("/ssd/PELICULAS"))),
	(bot.get_text("BUTTON_SERIES_KEEP"), bot.build_call("serKeep"))])
press(buttons(markup)[0][1], message_html=roundtrip(text))
check("Undo sends it where it was going", [c for c in CLIENT.calls if c[0] == "move"], [("move", [bear_id], "/ssd/PELICULAS")])
check("and drops the new series line", bot.get_text("SERIES_PLACED_NEW", "The Bear") in last()[1], False)

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.put("The.Bear.S03E01.1080p.WEB", "/ssd/SERIES/The Bear")
check("the next episode finds that folder as the folder of its series",
	add_auto("The.Bear.S03E02.1080p.WEB"), [("add_torrent", "/ssd/SERIES/The Bear", None)])
check("told as usual, not as new", last()[1].endswith(bot.get_text("SERIES_PLACED", "The Bear")), True)

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
chicago()
check("a series that has a folder still goes to it",
	add_auto("Chicago.Fire.S14E04.1080p"), [("add_torrent", "/media/SERIES/Chicago Fire", None)])
check("a movie is untouched", add_auto("Some.Other.Movie.2025.1080p"), [("add_torrent", "/ssd/PELICULAS", None)])
check("and so is El Camino", add_auto("El.Camino.A.Breaking.Bad.Movie.2019.1080p"), [("add_torrent", "/ssd/PELICULAS", None)])

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.put("Doctor.Who.1963.S01E01", "/tv/Doctor Who (1963)")
CLIENT.put("Doctor.Who.2005.S01E01", "/tv/Doctor Who (2005)")
check("a doubt is still asked, never taken for a new series",
	add_auto("Doctor.Who.S02E01"), [("add_torrent", "/ssd/PELICULAS", None)])
check("offering both", len([b for b in button_texts(last()[2]) if b.startswith("📦")]), 2)

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.put("Chicago.Fire.S13E01", "/data/series")
check("a series with episodes in a folder not named after it is not new either: only offered",
	add_auto("Chicago.Fire.S14E04"), [("add_torrent", "/ssd/PELICULAS", None)])

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.put("The.Bear.S02E10.1080p", "/ssd/PELICULAS")
check("an earlier episode left in the automatic folder does not stop it: that folder is no series folder",
	add_auto("The.Bear.S03E01.1080p"), [("add_torrent", "/ssd/SERIES/The Bear", None)])

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
check("the year goes in the folder name, as series folders are told apart",
	add_auto("Doctor.Who.2005.S01E01.1080p"), [("add_torrent", "/ssd/SERIES/Doctor Who (2005)", None)])
check("a season pack is a new series too", add_auto("The Penguin - Temporada 1 [HDTV 1080p]"),
	[("add_torrent", "/ssd/SERIES/The Penguin", None)])
check("characters a folder cannot carry are dropped", bot.new_series_folder("CSI: NY S01E01"), "/ssd/SERIES/CSI NY")
check("not a series: no folder", bot.new_series_folder("Some.Movie.2024.1080p"), None)
for not_series in ("Saw.X.2023.1080p", "Rocky.IV.1985.1080p", "Kill.Bill.Vol.1.2003", "Cyberpunk.2077-GOG",
				"Pink Floyd - The Wall (1979) [FLAC]", "Sapiens (2014) [EPUB]", "Dune.Part.Two.2024.2160p"):
	check(f"{not_series} gets no series folder", bot.new_series_folder(not_series), None)
bot_settings.set("new_series_dir", "/")
check("the root folder works as the folder for new series", bot.new_series_folder("The.Bear.S01E01"), "/The Bear")
bot_settings.set("new_series_dir", "ssd/SERIES/")
check("a folder without its leading slash (Download Station) is kept as written", bot.new_series_folder("The.Bear.S01E01"), "ssd/SERIES/The Bear")
bot_settings.set("new_series_dir", "D:\\Series\\")
check("a Windows folder loses its trailing backslash and keeps its separator", bot.new_series_folder("The.Bear.S01E01"), "D:\\Series\\The Bear")

# Not knowing where the series is never makes it a new one
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
chicago()
_real_get_torrents = CLIENT.get_torrents
CLIENT.get_torrents = lambda status=None, query=None: (_ for _ in ()).throw(TorrentClientError("timed out"))
check("a manager that cannot list: an existing series is not taken for new", bot.series_target("Chicago.Fire.S14E04", current_dir="/ssd/PELICULAS"), (None, None))
check("and the add stays where it was going", add_auto("Chicago.Fire.S14E04.1080p"), [("add_torrent", "/ssd/PELICULAS", None)])
check("without telling it is new", bot.get_text("SERIES_PLACED_NEW", "Chicago Fire") in last()[1], False)
CLIENT.get_torrents = _real_get_torrents
_real_parser = bot.series_dir_candidates
bot.series_dir_candidates = lambda *a, **k: next(iter([]))
check("nor when the parser fails", bot.series_target("The.Bear.S03E01", current_dir="/ssd/PELICULAS"), (None, None))
bot.series_dir_candidates = _real_parser
_real_default = CLIENT.get_default_download_dir
CLIENT.get_default_download_dir = lambda: (_ for _ in ()).throw(TorrentClientError("timed out"))
check("nor when the manager does not tell its default folder", bot.series_target("The.Bear.S03E01", current_dir="/downloads"), (None, None))
CLIENT.get_default_download_dir = _real_default
check("with everything answering it is new", bot.series_target("The.Bear.S03E01", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/The Bear", True))
bot._new_series_given.clear()
check("also from the default folder of the manager", bot.series_target("The.Bear.S03E01", current_dir="/downloads/"), ("/ssd/SERIES/The Bear", True))

# Two episodes of a new series sent at once: the second does not see the first
# in the manager yet, but goes to the same folder and is not told as new again
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
check("the first of two at once is new", bot.series_target("The.Bear.S03E01", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/The Bear", True))
check("the second goes to the same folder, not as new", bot.series_target("The.Bear.S03E02", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/The Bear", False))
check("another series is still new", bot.series_target("Andor.S02E01", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/Andor", True))
bot._new_series_given["/ssd/SERIES/The Bear"] -= bot.NEW_SERIES_MEMORY + 1
check("after a while it counts as new again (its torrents may have been removed)", bot.series_target("The.Bear.S03E03", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/The Bear", True))
results = []
threads = [threading.Thread(target=lambda: results.append(bot.series_target("Severance.S02E01", current_dir="/ssd/PELICULAS"))) for _ in range(8)]
for t in threads: t.start()
for t in threads: t.join()
check("eight at the same time: one new, all to the same folder", sorted(results),
	[("/ssd/SERIES/Severance", False)] * 7 + [("/ssd/SERIES/Severance", True)])

# Windows paths: a trailing backslash is the same folder
fresh(auto_download=True, auto_move_series=True, auto_move_series_external=True, new_series_dir="D:\\Series")
CLIENT.put("Chicago.Fire.S14E01", "D:\\Series\\Chicago Fire")
check("a torrent already in its series folder, written with a trailing backslash, stays",
	bot.series_target("Chicago.Fire.S14E02", current_dir="D:\\Series\\Chicago Fire\\"), (None, False))
_real_default = CLIENT.get_default_download_dir
CLIENT.get_default_download_dir = lambda: "D:\\Downloads\\"
check("and one in the default folder written that way is a new series",
	bot.series_target("The.Bear.S03E01", current_dir="D:\\Downloads"), ("D:\\Series\\The Bear", True))
CLIENT.get_default_download_dir = _real_default

# Download Station tells its folders without the leading slash, and the
# settings may have been typed with it: the same folder either way
fresh(auto_download=True, auto_move_series=True, auto_move_series_external=True, notify_external_added=True,
	auto_download_dir="/DESCARGAS/PELICULAS", new_series_dir="/DESCARGAS/SERIES")
check("the same folder with and without its leading slash", (bot.same_dir("/DESCARGAS/SERIES/", "DESCARGAS/SERIES"),
	bot.same_dir("DESCARGAS/SERIES", "DESCARGAS/SERIES/The Bear")), (True, False))
torrent = external("Severance.S02E01.1080p.mkv", directory="DESCARGAS/PELICULAS")
check("an external new series in the automatic folder told without slash is moved",
	[c for c in CLIENT.calls if c[0] == "move"], [("move", [torrent.id], "/DESCARGAS/SERIES/Severance")])
fresh(auto_download=True, auto_move_series=True, auto_move_series_external=True, notify_external_added=True,
	auto_download_dir="/DESCARGAS/PELICULAS", new_series_dir="/DESCARGAS/SERIES")
CLIENT.put("Chicago.Fire.S14E01", "DESCARGAS/SERIES/Chicago Fire")
external("Chicago.Fire.S14E02", directory="DESCARGAS/SERIES/Chicago Fire")
check("one already in its series folder, told without slash, stays", [c for c in CLIENT.calls if c[0] == "move"], [])
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/DESCARGAS/PELICULAS", new_series_dir="/DESCARGAS/SERIES")
CLIENT.put("The.Bear.S02E10", "DESCARGAS/PELICULAS")
check("an earlier episode left in the automatic folder told without slash does not count as its folder",
	bot.series_target("The.Bear.S03E01", current_dir="/DESCARGAS/PELICULAS"), ("/DESCARGAS/SERIES/The Bear", True))
fresh(auto_download=True, auto_move_series=True, auto_download_dir="DESCARGAS/PELICULAS", new_series_dir="DESCARGAS/SERIES")
_real_default = CLIENT.get_default_download_dir
CLIENT.get_default_download_dir = lambda: "DESCARGAS"
check("written without slash everywhere, as in Download Station", bot.series_target("The.Bear.S03E01", current_dir="DESCARGAS"),
	("DESCARGAS/SERIES/The Bear", True))
CLIENT.get_default_download_dir = _real_default

# A queued add keeps what was worked out, and tells it as new
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
pending = {"magnet": "m", "data": None, "name": "The.Bear.S03E01.1080p"}
context = bot.add_context(pending, "/ssd/PELICULAS", chat_id=1, automatic=True)
check("the context of an add carries the new folder", (context["download_dir"], context["series_new"]), ("/ssd/SERIES/The Bear", True))
CLIENT.added = "The.Bear.S03E01.1080p"
text, markup = bot.add_with_context(pending, context)
check("added from it, it is told as new", text.endswith(bot.get_text("SERIES_PLACED_NEW", "The Bear")), True)
old_context = {k: v for k, v in context.items() if k != "series_new"}
text, markup = bot.added_message(CLIENT.get_torrent([t for t in CLIENT.torrents.values() if t.name == CLIENT.added][0].id), **old_context)
check("a context queued before this setting existed still reads", text.endswith(bot.get_text("SERIES_PLACED", "The Bear")), True)

# A manager that refuses the new folder (Download Station without File
# Station permission) does not lose the add: it goes where it was going
fresh(auto_download=True, auto_move_series=True, auto_download_dir="DESCARGAS/PELICULAS", new_series_dir="DESCARGAS/SERIES")
_real_add = CLIENT.add_torrent
def _refuses_new_folder(magnet=None, torrent_data=None, download_dir=None, category=None):
	if download_dir == "DESCARGAS/SERIES/The Bear":
		CLIENT.calls.append(("add_torrent", download_dir, category))
		raise TorrentClientError("Error adding torrent: Destination does not exist")
	return _real_add(magnet=magnet, torrent_data=torrent_data, download_dir=download_dir, category=category)
CLIENT.add_torrent = _refuses_new_folder
calls = add_auto("The.Bear.S03E01.1080p")
check("a refused new folder falls back to the automatic folder", calls,
	[("add_torrent", "DESCARGAS/SERIES/The Bear", None), ("add_torrent", "DESCARGAS/PELICULAS", None)])
kind, text, markup = last()
check("the message tells why it is there", bot.get_text("SERIES_NEW_DIR_FAILED", "DESCARGAS/SERIES/The Bear",
	"Error adding torrent: Destination does not exist") in text, True)
check("and not that it is a new series", (bot.get_text("SERIES_PLACED_NEW", "The Bear") in text, markup), (False, None))
check("the folder is not taken as given out", bot.series_target("The.Bear.S03E02", current_dir="DESCARGAS/PELICULAS"),
	("DESCARGAS/SERIES/The Bear", True))
CLIENT.add_torrent = _real_add
bot._new_series_given.clear()

# Several at once whose add is refused as a duplicate: the folder is free again
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.add_torrent = lambda **kw: (_ for _ in ()).throw(bot.DuplicateTorrentError("already there"))
add_auto("The.Bear.S03E01.1080p")
CLIENT.add_torrent = _real_add
check("a duplicate does not keep the folder given out", bot.series_target("The.Bear.S03E02", current_dir="/ssd/PELICULAS"),
	("/ssd/SERIES/The Bear", True))

# Undo: the next episode finds that folder empty, so it is new again
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
add_auto("The.Bear.S03E01.1080p")
press(buttons(last()[2])[0][1], message_html=roundtrip(last()[1]))
CLIENT.torrents.clear()
add_auto("The.Bear.S03E02.1080p")
check("after an undo the next one is told as new, not as joining others", last()[1].endswith(bot.get_text("SERIES_PLACED_NEW", "The Bear")), True)

# The series could not be looked for: a queued add looks again when it is sent
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
chicago()
CLIENT.fail_list = TorrentClientError("timed out")
CLIENT.add_torrent = lambda **kw: (_ for _ in ()).throw(TorrentClientError("Error adding torrent: timed out"))
pending = {"magnet": "magnet:?xt=urn:btih:" + "cd" * 20, "data": None, "name": "Chicago.Fire.S14E04.1080p"}
text, markup, item = bot.add_or_queue(pending, "/ssd/PELICULAS", chat_id=1, automatic=True)
check("an add that could not look for its series is queued to look again", (item is not None, item and item.get("resolve")), (True, True))
CLIENT.fail_list = None
CLIENT.add_torrent = _real_add
CLIENT.added = "Chicago.Fire.S14E04.1080p"
context = bot.add_context(pending, item["context"]["download_dir"], 1, None, None, True)
check("and when it is sent, it finds the series folder", context["download_dir"], "/media/SERIES/Chicago Fire")
bot.queued_adds.take(item["id"])
bot.queued_adds.succeeded()  # The queue no longer waits for a manager that failed

# A soundtrack or a game named like an episode is not a new series
def bencode(value):
	if isinstance(value, int): return b"i%de" % value
	if isinstance(value, bytes): return b"%d:%s" % (len(value), value)
	if isinstance(value, str): return bencode(value.encode())
	if isinstance(value, list): return b"l" + b"".join(bencode(v) for v in value) + b"e"
	return b"d" + b"".join(bencode(k) + bencode(value[k]) for k in sorted(value)) + b"e"
def torrent_file(name, paths):
	files = [{"path": path.split("/"), "length": 10} for path in paths]
	return bencode({"info": {"name": name, "piece length": 16, "pieces": b"x" * 20, "files": files}})
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
soundtrack = torrent_file("Andor S01 Soundtrack", ["01 - Main Title.flac", "02 - Ferrix.flac", "cover.jpg"])
check("the files inside a .torrent are read", bot.torrent_data_files(soundtrack), ["01 - Main Title.flac", "02 - Ferrix.flac", "cover.jpg"])
check("so is a single file one", bot.torrent_data_files(bencode({"info": {"name": "Show.S01E01.mkv", "length": 5}})), ["Show.S01E01.mkv"])
check("a broken one reads as unknown", (bot.torrent_data_files(b"d4:infod4:name"), bot.torrent_data_files(None)), (None, None))
CLIENT.added = "Andor S01 Soundtrack"
CLIENT.calls.clear()
bot.start_add_flow(1, "andor.torrent", data=soundtrack)
check("a series named torrent without a video gets no new folder", [c for c in CLIENT.calls if c[0] == "add_torrent"],
	[("add_torrent", "/ssd/PELICULAS", None)])
pack = torrent_file("The Bear S01 1080p", ["The.Bear.S01E01.1080p.mkv", "The.Bear.S01E01.srt"])
CLIENT.added = "The Bear S01 1080p"
CLIENT.calls.clear()
bot.start_add_flow(1, "bear.torrent", data=pack)
check("one with a video does", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/ssd/SERIES/The Bear", None)])
fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True,
	new_series_dir="/ssd/SERIES", auto_download_dir="/ssd/PELICULAS")
external("Need.for.Speed.S01.Soundtrack", directory="/ssd/PELICULAS")
check("nor an external one whose files are known to have no video", [c for c in CLIENT.calls if c[0] == "move"], [])

# A torrent whose name says nothing ('Twin Peaks') is the series its videos are
def with_files(name, directory, *paths):
	torrent = CLIENT.put(name, directory)
	CLIENT.torrents[torrent.id].files = [(path, 1000, True) for path in paths]
	return CLIENT.get_torrent(torrent.id)


TWIN = [f"S0{season}/{season}x0{episode} - Twin Peaks [x265].mkv" for season in (1, 2, 3) for episode in (1, 2)] + ["S01/info.nfo"]
check("a pack named just after the show is told by its videos", bot.series_name("Twin Peaks", TWIN), "Twin Peaks S01-S03")
check("one season of it", bot.series_name("Twin Peaks", TWIN[:2]), "Twin Peaks S01")
check("episodes named only by number say no series: the torrent name may be anything",
	bot.series_name("Twin Peaks", ["S01/S01E01.mkv", "S01/S01E02.mkv"]), "Twin Peaks")
for generic in ("Coleccion", "Complete Series 1080p", "[DonTorrent] Serie", "Temporada 1"):
	check(f"so a generic pack name ({generic}) never becomes a series", bot.series_name(generic, ["Season 1/S01E01.mkv", "Season 1/S01E02.mkv"]), generic)
check("the casing of the torrent name wins when it is the show", bot.series_name("Friends", ["friends.s01e01.mkv", "friends.s01e02.mkv"]), "Friends S01")
check("a name that is something else does not confirm the videos", bot.series_name("Pack 1080p", ["friends.s01e01.mkv", "friends.s01e02.mkv"]), "Pack 1080p")
check("nor does a folder inside it: in doubt it stays", bot.series_name("Pack 1080p", ["Friends/friends.s01e01.mkv", "Friends/friends.s01e02.mkv"]), "Pack 1080p")
check("a spin-off named the show and more is not the show", bot.series_name("The Walking Dead World Beyond",
	["The.Walking.Dead.S01E01.mkv", "The.Walking.Dead.S01E02.mkv"]), "The Walking Dead World Beyond")
check("a tag is never a show, even as the torrent name", bot.series_name("Castellano", ["S01E01 - Castellano.mkv", "S01E02 - Castellano.mkv"]), "Castellano")
check("nor the show and more", bot.series_name("Castellano Series Pack", ["S01E01 - Castellano.mkv", "S01E02 - Castellano.mkv"]), "Castellano Series Pack")
check("extras numbered in season 0 are no episodes", bot.series_name("Avatar (2009) Extended",
	["Avatar.2009.Extended.mkv", "Avatar.2009.S00E01.Featurette.mkv", "Avatar.2009.S00E02.Featurette.mkv"]), "Avatar (2009) Extended")
check("a movie next to episodes is a doubt", bot.series_name("Gladiator", ["Gladiator.mkv", "Gladiator 1x01 Making Of.mkv", "Gladiator 1x02 Making Of.mkv"]), "Gladiator")
check("so is the movie of the show in its pack", bot.series_name("Twin Peaks", TWIN + ["Twin Peaks Fire Walk With Me (1992).mkv"]), "Twin Peaks")
_real_identity = bot.series_identity
bot._series_name_from_files.cache_clear()
bot.series_identity = lambda text: (_ for _ in ()).throw(ValueError("parser")) if text.endswith(".mkv") else _real_identity(text)
check("a file name the parser chokes on keeps the name", bot.series_name("Twin Peaks", ["1x01 - Twin Peaks.mkv", "1x02 - Twin Peaks.mkv"]), "Twin Peaks")
bot.series_identity = _real_identity
bot._series_name_from_files.cache_clear()
check("and so does a name that is the show and more", bot.series_name("Twin Peaks Complete 1080p", TWIN), "Twin Peaks S01-S03")
for tag in ("Castellano", "Spanish 1080p", "VOSE", "Dual"):
	check(f"a tag every file carries ({tag}) is no show", bot.series_name("La Casa de Papel", [f"S01E01 - {tag}.mkv", f"S01E02 - {tag}.mkv"]), "La Casa de Papel")
check("a sample is known by its folder too", bot.series_name("Twin Peaks", ["Samples/clip.mkv", "1x01 - Twin Peaks.mkv", "1x02 - Twin Peaks.mkv"]), "Twin Peaks S01")
check("samples do not count", bot.series_name("Twin Peaks", ["Twin.Peaks.Sample.mkv", "1x01 - Twin Peaks.mkv", "1x02 - Twin Peaks.mkv"]), "Twin Peaks S01")
check("one episode alone is not enough: it may be read wrong", bot.series_name("The Office", ["S01E01 - Pilot.mkv"]), "The Office")
check("a featurette or the movie of the show in a big pack does not stop it",
	bot.series_name("Twin Peaks", TWIN + ["Extras/Making of Twin Peaks.mkv"]), "Twin Peaks S01-S03")
check("but many videos that are not episodes do", bot.series_name("Mixed", ["1x01 - Lost.mkv", "1x02 - Lost.mkv", "Movie A.mkv", "Movie B.mkv"]), "Mixed")
check("the year of the videos wins over the one in the torrent name",
	bot.series_name("Twin Peaks (1990)", ["Twin.Peaks.2017.S03E01.mkv", "Twin.Peaks.2017.S03E02.mkv"]), "Twin Peaks (2017) S03")
check("the year of the videos is kept", bot.series_name("Doctor Who", ["Doctor.Who.2005.S01E01.mkv", "Doctor.Who.2005.S01E02.mkv"]), "Doctor Who (2005) S01")
check("a movie collection keeps its name", bot.series_name("Alien Collection", ["Alien (1979).mkv", "Aliens (1986).mkv"]), "Alien Collection")
check("a movie with extras too", bot.series_name("Some Movie 2024", ["Some.Movie.2024.mkv", "Extras/Making of.mkv"]), "Some Movie 2024")
check("and a pack of two shows", bot.series_name("Mixed", ["1x01 - Lost.mkv", "1x01 - Fringe.mkv"]), "Mixed")
check("without files known it keeps its name", bot.series_name("Twin Peaks", None), "Twin Peaks")
check("a name that already says it is kept as it is", bot.series_name("Chicago.Fire.S14E01", ["x.mkv"]), "Chicago.Fire.S14E01")

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
twin = torrent_file("Twin Peaks", TWIN)
CLIENT.added = "Twin Peaks"
CLIENT.calls.clear()
bot.start_add_flow(1, "twin.torrent", data=twin)
check("a 'Twin Peaks' pack is a new series", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/ssd/SERIES/Twin Peaks", None)])
check("told by its title", last()[1].endswith(bot.get_text("SERIES_PLACED_NEW", "Twin Peaks")), True)
movies = torrent_file("Alien Collection", ["Alien (1979).mkv", "Aliens (1986).mkv"])
CLIENT.added = "Alien Collection"
CLIENT.calls.clear()
bot.start_add_flow(1, "alien.torrent", data=movies)
check("a movie collection is left alone", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/ssd/PELICULAS", None)])

# The next episode of a pack named just after the show: a listing of the
# manager carries no files, so the pack is not recognised there, but it sits
# in the folder a new series gets, which the episode goes to and joins
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Twin Peaks", "/ssd/SERIES/Twin Peaks", *TWIN)
check("the next episode of a pack goes to the folder the pack got", add_auto("Twin.Peaks.S03E18.1080p"), [("add_torrent", "/ssd/SERIES/Twin Peaks", None)])
check("told as joining it, not as a new series", last()[1].endswith(bot.get_text("SERIES_PLACED", "Twin Peaks")), True)
CLIENT.calls.clear()
CLIENT.added = "Twin Peaks Missing Pieces"
bot.start_add_flow(1, "twin2.torrent", data=torrent_file("Twin Peaks Missing Pieces", ["S03/3x17 - Twin Peaks.mkv", "S03/3x18 - Twin Peaks.mkv"]))
check("a pack named the show and more words is a doubt: it stays", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/ssd/PELICULAS", None)])
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Twin Peaks", "/ssd/SERIES/Twin Peaks/Season 03", *TWIN)
check("also with the pack in a season folder of it", bot.series_target("Twin.Peaks.S03E18", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/Twin Peaks", False))

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True,
	new_series_dir="/ssd/SERIES", auto_download_dir="/ssd/PELICULAS")
states = bot.poll_torrents(None)
torrent = with_files("Twin Peaks", "/ssd/PELICULAS", *TWIN)
bot.poll_torrents(states)
check("an external 'Twin Peaks' pack is moved to its new folder", [c for c in CLIENT.calls if c[0] == "move"],
	[("move", [torrent.id], "/ssd/SERIES/Twin Peaks")])
check("told by its title", last()[1].endswith(bot.get_text("SERIES_PLACED_NEW", "Twin Peaks")), True)

# Folders are never matched by their name alone outside the series found:
# a game, a movie or a pack kept elsewhere is no series folder
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/downloads", new_series_dir="/media/SERIES")
CLIENT.put("Chicago.Fire.S14E01", "/media/Chicago Fire")
CLIENT.put("Fallout.4.GOTY", "/media/JUEGOS/Fallout")
CLIENT.put("Fargo.1996.1080p", "/media/PELICULAS/Fargo (1996)")
CLIENT.put("Some.Album.FLAC", "/downloads/Fargo (1996)")
check("a game folder named like a show is no series folder", add_auto("Fallout.S01E01.1080p"), [("add_torrent", "/media/SERIES/Fallout", None)])
check("nor a movie folder, wherever it is", add_auto("Fargo.S05E01.1080p"), [("add_torrent", "/media/SERIES/Fargo", None)])
CLIENT.put("Fallout.S01E01.1080p", "/media/SERIES/Fallout")
check("and they do not get in the way of the real one", add_auto("Fallout.S01E02.1080p"), [("add_torrent", "/media/SERIES/Fallout", None)])
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/downloads", new_series_dir="video")
CLIENT.put("Chicago.Fire.S14E01", "video/Chicago Fire")
CLIENT.put("Fargo.1996.1080p", "video/Fargo (1996)")
check("a movie next to the series is not taken for one", add_auto("Fargo.S05E01.1080p"), [("add_torrent", "video/Fargo", None)])
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/downloads", new_series_dir="/ssd/SERIES")
CLIENT.put("Chicago.Fire.S14E01", "/media/SERIES/Chicago Fire")
CLIENT.put("Chicago Fire Soundtrack", "/media/SERIES/Chicago Fire (2012)")
check("a torrent whose name already says the series moves as before", add_auto("Chicago.Fire.S14E04.1080p"), [("add_torrent", "/media/SERIES/Chicago Fire", None)])

# Years and cases
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.put("Battlestar.Galactica.1978.S01E01", "/ssd/SERIES/Battlestar Galactica (1978)")
bsg = torrent_file("Battlestar Galactica (2004)", ["1x01 - Battlestar Galactica.mkv", "1x02 - Battlestar Galactica.mkv"])
check("the year of the torrent name is kept when the videos have none", bot.series_name("Battlestar Galactica (2004)",
	["1x01 - Battlestar Galactica.mkv", "1x02 - Battlestar Galactica.mkv"]), "Battlestar Galactica (2004) S01")
CLIENT.added = "Battlestar Galactica (2004)"
CLIENT.calls.clear()
bot.start_add_flow(1, "bsg.torrent", data=bsg)
check("so the show of 2004 does not go into the one of 1978", [c for c in CLIENT.calls if c[0] == "add_torrent"],
	[("add_torrent", "/ssd/SERIES/Battlestar Galactica (2004)", None)])
check("a pack with its special is still the show", bot.series_name("Sherlock S04", ["Sherlock.S04E01.mkv", "Sherlock.S04E02.mkv", "Sherlock.The.Abominable.Bride.mkv"]),
	"Sherlock S04")
check("folders told apart only by case are not the same one", bot.same_dir("/media/series/X", "/media/SERIES/X"), False)

# Movie sagas and documentaries numbered like seasons are no series
for pack, files in (("Saga Crepusculo", ["Saga Crepusculo T1.mkv", "Saga Crepusculo T2.mkv", "Saga Crepusculo T3.mkv"]),
		("Saga El Senor de los Anillos", ["El Senor de los Anillos T1 La Comunidad del Anillo.mkv", "El Senor de los Anillos T2 Las Dos Torres.mkv"]),
		("Documental 1080p", ["Documental.Cap.101.mkv", "Documental.Cap.102.mkv"]),
		("Movie with bonus", ["Movie.2019.mkv", "Bonus/S1E1 Bonus.mkv", "Bonus/S1E2 Bonus.mkv"])):
	check(f"{pack} is no series", bot.series_name(pack, files), pack)
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.added = "Saga Crepusculo"
CLIENT.calls.clear()
bot.start_add_flow(1, "saga.torrent", data=torrent_file("Saga Crepusculo", ["Saga Crepusculo T1.mkv", "Saga Crepusculo T2.mkv"]))
check("so a saga stays with the movies", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/ssd/PELICULAS", None)])
check("a series pack with Extras is still the show", bot.series_name("Twin Peaks", TWIN + ["Extras/Making of.mkv", "Extras/Interview.mkv", "Extras/Trailer.mkv"]), "Twin Peaks S01-S03")

# The pack in the folder for new series is joined even when its folder has a
# year or another case; a movie named like the show in there is not it
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Twin Peaks (1990)", "/ssd/SERIES/Twin Peaks (1990)", *TWIN)
check("an episode joins the pack whose folder has the year", add_auto("Twin.Peaks.S03E18.1080p"), [("add_torrent", "/ssd/SERIES/Twin Peaks (1990)", None)])
check("told as joining it", last()[1].endswith(bot.get_text("SERIES_PLACED", "Twin Peaks")), True)
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("friends", "/ssd/SERIES/friends", "friends.s01e01.mkv", "friends.s01e02.mkv")
check("and the pack whose folder is in another case", add_auto("Friends.S01E03.1080p"), [("add_torrent", "/ssd/SERIES/friends", None)])
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Fargo.1996.1080p", "/ssd/SERIES/Fargo", "Fargo.1996.1080p.mkv")
check("a movie named like the show in there does not make it joined", add_auto("Fargo.S05E01.1080p"), [("add_torrent", "/ssd/SERIES/Fargo", None)])
check("it is told as the new series it is", last()[1].endswith(bot.get_text("SERIES_PLACED_NEW", "Fargo")), True)
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Twin Peaks", "/archivo/Twin Peaks", *TWIN)
check("a pack outside the folder for new series is not looked for", add_auto("Twin.Peaks.S03E18.1080p"), [("add_torrent", "/ssd/SERIES/Twin Peaks", None)])

# Tagged packs of different shows never end up together
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
for show in ("La Casa de Papel", "Elite", "Vis a Vis"):
	CLIENT.added = show
	CLIENT.calls.clear()
	bot.start_add_flow(1, "pack.torrent", data=torrent_file(show, ["S01E01 - Castellano.mkv", "S01E02 - Castellano.mkv"]))
	check(f"{show}, tagged Castellano, stays where it was going", [c for c in CLIENT.calls if c[0] == "add_torrent"], [("add_torrent", "/ssd/PELICULAS", None)])

# Two packs of a title of two years: an episode without a year is asked
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Battlestar Galactica (1978)", "/ssd/SERIES/Battlestar Galactica (1978)", "1x01 - Battlestar Galactica.mkv", "1x02 - Battlestar Galactica.mkv")
with_files("Battlestar Galactica (2004)", "/ssd/SERIES/Battlestar Galactica (2004)", "1x01 - Battlestar Galactica.mkv", "1x02 - Battlestar Galactica.mkv")
check("an episode that may be of either is not guessed", add_auto("Battlestar.Galactica.S02E05.1080p"), [("add_torrent", "/ssd/PELICULAS", None)])
check("one with its year joins its own", add_auto("Battlestar.Galactica.2004.S02E05.1080p"), [("add_torrent", "/ssd/SERIES/Battlestar Galactica (2004)", None)])

# Not knowing never makes it new, in the pack lookup either
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
with_files("Twin Peaks", "/ssd/SERIES/Twin Peaks", *TWIN)
_real_get_torrent = CLIENT.get_torrent
CLIENT.get_torrent = lambda torrent_id: (_ for _ in ()).throw(TorrentClientError("timed out"))
check("a manager that does not answer while looking at a pack: nothing is decided", bot.series_target("Twin.Peaks.S03E18", current_dir="/ssd/PELICULAS"), (None, None))
CLIENT.get_torrent = _real_get_torrent
_real_get_torrent = CLIENT.get_torrent
CLIENT.get_torrent = lambda torrent_id: dataclasses.replace(_real_get_torrent(torrent_id), files=[])
check("nor when it does not tell the files of the pack", bot.series_target("Twin.Peaks.S03E18", current_dir="/ssd/PELICULAS"), (None, None))
CLIENT.get_torrent = _real_get_torrent

# A pack of thousands of files is read once per add
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
_real_files = bot.torrent_data_files
_reads = []
bot.torrent_data_files = lambda data: _reads.append(1) or _real_files(data)
CLIENT.added = "Twin Peaks"
bot.start_add_flow(1, "twin.torrent", data=torrent_file("Twin Peaks", TWIN))
bot.torrent_data_files = _real_files
check("the files of a .torrent are read at most twice per add (name and placement)", len(_reads) <= 2, True)

# Friends and friends are one series and one folder
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
check("the first of two at once names the folder", bot.series_target("1x01 - Friends.mkv", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/Friends", True))
check("the second, written in lower case, goes to that same folder", bot.series_target("1x02 - friends.mkv", current_dir="/ssd/PELICULAS"), ("/ssd/SERIES/Friends", False))
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
CLIENT.put("1x01 - Friends.mkv", "/ssd/SERIES/Friends")
check("one in lower case finds the folder of the one in the manager", add_auto("1x02 - friends.mkv"), [("add_torrent", "/ssd/SERIES/Friends", None)])

fresh(auto_download=True, auto_move_series=False, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES")
check("with the automatic move off the folder does nothing", add_auto("The.Bear.S03E01.1080p"), [("add_torrent", "/ssd/PELICULAS", None)])

fresh(auto_download=False, auto_move_series=True, new_series_dir="/ssd/SERIES")
pending_id = bot.new_pending_torrent("The.Bear.S03E01.1080p", magnet="m")
CLIENT.added = "The.Bear.S03E01.1080p"
bot.do_add_torrent(1, 100, pending_id, "/ssd/PELICULAS")
check("asking for the folder, the answer is the folder", [c for c in CLIENT.calls if c[0] in ("add_torrent", "move")],
	[("add_torrent", "/ssd/PELICULAS", None)])

fresh(auto_download=True, auto_move_series=True, auto_category="Pelis", new_series_dir="/ssd/SERIES")
bot.client.supports_categories = True
CLIENT.categories = [("Pelis", "/ssd/PELICULAS")]
check("with an automatic category the category decides", add_auto("The.Bear.S03E01.1080p"), [("add_torrent", "", "Pelis")])
bot.client.supports_categories = False

# Torrents added outside the bot
fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True,
	new_series_dir="/ssd/SERIES", auto_download_dir="/ssd/PELICULAS")
torrent = external("The.Bear.S03E01.1080p.mkv", directory="/ssd/PELICULAS")
check("an external new series is moved to its new folder", [c for c in CLIENT.calls if c[0] == "move"],
	[("move", [torrent.id], "/ssd/SERIES/The Bear")])
check("told as a new series, with undo back", (last()[1].endswith(bot.get_text("SERIES_PLACED_NEW", "The Bear")),
	buttons(last()[2])[0][1]), (True, bot.build_call("serUndo", torrent.id, bot.get_dir_id("/ssd/PELICULAS"))))

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True,
	new_series_dir="/ssd/SERIES", auto_download_dir="/ssd/PELICULAS")
external("The.Bear.S03E01.1080p", directory="/ssd/SERIES/The Bear")
check("one already in its folder is left alone", [c for c in CLIENT.calls if c[0] == "move"], [])
fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=True,
	new_series_dir="/ssd/SERIES", auto_download_dir="/ssd/PELICULAS")
external("Severance.S02E01.1080p", directory="/tv/Severance/Season 02")
check("also in a season folder inside its own", [c for c in CLIENT.calls if c[0] == "move"], [])
external("Andor.S02E01.1080p", directory="/tv/Andor")
check("or in a folder named after it anywhere else", [c for c in CLIENT.calls if c[0] == "move"], [])
external("Slow.Horses.S04E01.1080p", directory="/sonarr/tv")
check("or in a folder another app keeps: only the generic folders are left", [c for c in CLIENT.calls if c[0] == "move"], [])

fresh(notify_external_added=True, auto_download=True, auto_move_series=True, auto_move_series_external=False,
	new_series_dir="/ssd/SERIES", auto_download_dir="/ssd/PELICULAS")
external("The.Bear.S03E01.1080p.mkv", directory="/ssd/PELICULAS")
check("external ones are only moved with the external toggle", [c for c in CLIENT.calls if c[0] == "move"], [])

# Its setting
fresh(auto_download=True, auto_move_series=False)
text, markup = bot.build_settings("addSeries")
check("hidden while the automatic move is off", bot.build_call("newSerMenu", 0) in [c for _, c in buttons(markup)], False)
bot_settings.set("auto_move_series", True)
text, markup = bot.build_settings("addSeries")
calls = [c for _, c in buttons(markup)]
check("shown with it, the first one", calls[0], bot.build_call("newSerMenu", 0))
check("telling it is not set", bot.get_text("SETTINGS_PLACE_BASE", bot.get_text("FOLDER_NOT_SET")) in text, True)
check("and where new series go meanwhile", bot.get_text("PLACE_SERIES_NEW_UNSET") in text, True)
press(bot.build_call("newSerMenu", 0))
kind, text, markup = last()
check("its screen explains it", text.startswith(bot.get_text("NEW_SERIES_DIR_ASK")), True)
check("with a first button to not use it", buttons(markup)[0], ("✅ " + bot.get_text("BUTTON_NEW_SERIES_DIR_NONE"), bot.build_call("newSerNone")))
bot_settings.set("favorite_dirs", ["/ssd/SERIES"])
press(bot.build_call("newSerMenu", 0))
press(bot.build_call("newSerSet", bot.get_dir_id("/ssd/SERIES")))
check("a folder is picked", bot_settings.get("new_series_dir"), "/ssd/SERIES")
check("back on the series screen telling it", bot.get_text("SETTINGS_PLACE_BASE", "<code>/ssd/SERIES</code>") in last()[1], True)
press(bot.build_call("newSerNone"))
check("and dropped", bot_settings.get("new_series_dir"), "")
check("the telemetry says it is not used", bot.collect_telemetry_metrics()["new_series_dir"], False)
bot_settings.set("new_series_dir", "/ssd/SERIES")
check("and that it is", bot.collect_telemetry_metrics()["new_series_dir"], True)
bot_settings.set("auto_move_series", False)
check("only while the series move is on", bot.collect_telemetry_metrics()["new_series_dir"], False)
bot_settings.set("auto_move_series", True)
bot_settings.set("new_series_dir", "")
SCREENS.clear()
bot.pending_inputs.clear()
press(bot.build_call("newSerNew"))
pending = bot.pop_pending_input(1, 1)
check("typing it can be cancelled back to the series screen", pending["back_call"], bot.settings_call("addSeries"))
message = type("M", (), {"chat": type("C", (), {"id": 1})(), "message_thread_id": None, "text": "/ssd/SERIES/", "message_id": 9,
						"from_user": type("U", (), {"id": 1})()})()
bot.handle_pending_input(message, pending)
check("a typed folder is saved without its trailing slash", bot_settings.get("new_series_dir"), "/ssd/SERIES")
check("and the series screen comes back telling it", bot.get_text("SETTINGS_PLACE_BASE", "<code>/ssd/SERIES</code>") in SCREENS[-1][1], True)

# Found while the series move is off
fresh(auto_download=True, auto_move_series=False)
text, markup = bot.build_settings("addSeries")
check("with the series move off, the screen says what turning it on brings", bot.get_text("PLACE_SERIES_OFF") in text, True)
bot_settings.set("auto_move_series", True)
text, markup = bot.build_settings("addSeries")
check("and stops saying it once it is on", bot.get_text("PLACE_SERIES_OFF") in text, False)
bot_settings.set("auto_download", False)
text, markup = bot.build_settings("addSeries")
check("nor while the bot asks for the folder", bot.get_text("PLACE_SERIES_OFF") in text, False)

# The folder of one series is not the folder of every new series
fresh(auto_download=True, auto_move_series=True, favorite_dirs=["/media/SERIES", "/media/SERIES/Chicago Fire"])
chicago()
check("a general folder is no series folder", bot.series_of_folder("/media/SERIES"), None)
check("the folder of a series is told", bot.series_of_folder("/media/SERIES/Chicago Fire/"), "Chicago Fire")
check("and so is a season folder inside it", bot.series_of_folder("/media/SERIES/Chicago Fire/Temporada 14"), "Chicago Fire")
check("a movie folder is no series folder", bot.series_of_folder("/media/PELIS"), None)
press(bot.build_call("newSerSet", bot.get_dir_id("/media/SERIES/Chicago Fire")))
kind, text, markup = last()
check("picking a series folder warns instead of saving", (bot_settings.get("new_series_dir"),
	text), ("", "⚠️ " + bot.get_text("NEW_SERIES_DIR_LOOKS_SERIES", "/media/SERIES/Chicago Fire", "Chicago Fire", "/media/SERIES/Chicago Fire/The Bear")))
check("offering another folder first, then using it anyway, then cancel", buttons(markup), [
	(bot.get_text("BUTTON_NEW_SERIES_DIR_OTHER"), bot.build_call("newSerMenu", 0)),
	(bot.get_text("BUTTON_NEW_SERIES_DIR_FORCE"), bot.build_call("newSerForce", bot.get_dir_id("/media/SERIES/Chicago Fire"))),
	(bot.get_text("BUTTON_CANCEL"), bot.settings_call("addSeries"))])
press(buttons(markup)[1][1])
check("using it anyway saves it", bot_settings.get("new_series_dir"), "/media/SERIES/Chicago Fire")
press(bot.build_call("newSerSet", bot.get_dir_id("/media/SERIES")))
check("a general folder is saved straight away", (bot_settings.get("new_series_dir"), last()[1].startswith(bot.get_text("PLACE_SERIES_TITLE"))), ("/media/SERIES", True))
SCREENS.clear()
bot.pending_inputs.clear()
press(bot.build_call("newSerNew"))
pending = bot.pop_pending_input(1, 1)
message.text = "/media/SERIES/Chicago Med"
bot.handle_pending_input(message, pending)
check("a typed series folder warns too", (bot_settings.get("new_series_dir"), SCREENS[-1][1].startswith("⚠️")), ("/media/SERIES", True))
_real_get_torrents = CLIENT.get_torrents
CLIENT.get_torrents = lambda status=None, query=None: (_ for _ in ()).throw(TorrentClientError("busy"))
press(bot.build_call("newSerSet", bot.get_dir_id("/media/SERIES/Chicago Fire")))
check("a manager that cannot list does not block choosing", bot_settings.get("new_series_dir"), "/media/SERIES/Chicago Fire")
CLIENT.get_torrents = _real_get_torrents

# The download folder is not the folder for new series either
fresh(auto_download=True, auto_move_series=True, auto_download_dir="/media/PELIS", favorite_dirs=["/media/PELIS"])
press(bot.build_call("newSerSet", bot.get_dir_id("/media/PELIS")))
check("picking the download folder warns", (bot_settings.get("new_series_dir"), last()[1]),
	("", "⚠️ " + bot.get_text("NEW_SERIES_DIR_LOOKS_GENERIC", "/media/PELIS", "/media/PELIS/The Bear")))
press(bot.build_call("newSerSet", bot.get_dir_id("/downloads")))
check("and the default one of the manager", last()[1].startswith("⚠️"), True)

# The folders that hold the series are offered first
fresh(auto_download=True, auto_move_series=True)
chicago()
CLIENT.put("Mad.Men.S01E01", "/tv/Mad Men/Season 01")
check("the folders holding the series folders, most used first", bot.series_parent_dirs(), ["/media/SERIES", "/tv"])
press(bot.build_call("newSerMenu", 0))
kind, text, markup = last()
check("are the first buttons, marked", button_texts(markup)[1:3], ["✨ /media/SERIES", "✨ /tv"])
check("with the line that says what they are", bot.get_text("NEW_SERIES_DIR_SUGGESTED") in text, True)
fresh(auto_download=True, auto_move_series=True)
press(bot.build_call("newSerMenu", 0))
check("without series in the manager there is nothing marked", (bot.get_text("NEW_SERIES_DIR_SUGGESTED") in last()[1],
	any(t.startswith("✨") for t in button_texts(last()[2]))), (False, False))
CLIENT.get_torrents = _real_get_torrents

# --- Settings ----------------------------------------------------------------
fresh()
text, markup = bot.build_settings("add")
check("off by default", bot.auto_move_series_enabled(), False)
check("the add screen tells the bot asks", bot.get_text("SETTINGS_ADD_ASKING") in text, True)
check("with the mode in use marked", buttons(markup)[:2], [
	(bot.get_text("BUTTON_ADD_MODE_AUTO"), bot.build_call("addMode", "auto")),
	("✅ " + bot.get_text("BUTTON_ADD_MODE_ASK"), bot.build_call("addMode", "ask"))])
TOGGLE = bot.build_call("toggleSetting", "auto_move_series")
EXTERNAL = bot.build_call("toggleSetting", "auto_move_series_external")
series_calls = lambda: [c for _, c in buttons(bot.build_settings("addSeries")[1])]
check("no toggle while the bot asks", TOGGLE in series_calls(), False)
press(bot.build_call("addMode", "auto"))
check("the automatic mode is on and marked", (bot_settings.get("auto_download"), button_texts(last()[2])[:2]),
	(True, ["✅ " + bot.get_text("BUTTON_ADD_MODE_AUTO"), bot.get_text("BUTTON_ADD_MODE_ASK")]))
press(bot.build_call("addMode", "auto"))
check("pressing the mode in use changes nothing", bot_settings.get("auto_download"), True)
press(bot.build_call("addMode", "nope"))
check("nor does an unknown one", bot_settings.get("auto_download"), True)
check("the series go with everything else", bot.get_text("PLACE_SERIES", bot.get_text("PLACE_WITH_THE_REST")) in last()[1], True)
check("the toggle shows up on the series screen, alone", series_calls()[:-2], [TOGGLE])
press(TOGGLE)
check("turning it on", bot.auto_move_series_enabled(), True)
check("the toggles stay on the series screen", last()[1].startswith(bot.get_text("PLACE_SERIES_TITLE")), True)
check("which tells what it does", bot.get_text("PLACE_SERIES_KNOWN_AUTO") in last()[1], True)
check("only for the bot's own adds", bot.auto_move_series_enabled(external=True), False)
check("the add screen tells it too", bot.get_text("PLACE_SERIES", bot.get_text("PLACE_WITH_ITS_EPISODES")) in bot.build_settings("add")[0], True)
check("the external toggle shows up", series_calls()[:-2], [bot.build_call("newSerMenu", 0), TOGGLE, EXTERNAL])
press(EXTERNAL)
check("external on", bot.auto_move_series_enabled(external=True), True)
press(bot.build_call("addMode", "ask"))
check("asking turns it off", (bot.auto_move_series_enabled(), bot.auto_move_series_enabled(external=True)), (False, False))
check("and the add screen goes back to asking", bot.get_text("SETTINGS_ADD_ASKING") in last()[1], True)
check("the telemetry agrees", (bot.collect_telemetry_metrics()["auto_move_series"], bot.collect_telemetry_metrics()["auto_move_series_external"]), (False, False))
press(bot.build_call("toggleSetting", "auto_download"))
check("a button of an older message still turns it back on as it was", (bot.auto_move_series_enabled(), bot.auto_move_series_enabled(external=True)), (True, True))
press(TOGGLE)
check("turning it off turns external off too", bot_settings.get("auto_move_series_external"), False)
check("so it never stays on while hidden", bot.auto_move_series_enabled(external=True), False)

# --- Settings screens ----------------------------------------------------------
# One screen per section, painted on the same message, each one with a way
# back to where it came from and a way out
def screen(call):
	press(call)
	return last()[1], [c for _, c in buttons(last()[2])]


def title_of(text):
	return text.split("\n", 1)[0]


fresh()
text, calls = screen(bot.build_call("settings"))
check("the bare settings call is the main screen", title_of(text), bot.get_text("SETTINGS_TITLE", "Fake 1.0"))
check("the main screen has one row per section", calls[:-2], [
	bot.build_call("settings", "limits"), bot.build_call("settings", "notify"), bot.build_call("settings", "add"),
	bot.build_call("settings", "rename"), bot.build_call("favDirsMenu"), bot.build_call("settings", "mover"),
	bot.build_call("telemetryMenu")])
check("and goes back to the dashboard", calls[-2:], [bot.build_call("dashboard"), bot.build_call("cerrar")])
check("no toggle on the main screen", [c for c in calls if c.startswith("toggleSetting")], [])
labels = button_texts(last()[2])
check("the limits row leads to the limits", labels[0], bot.get_text("SETTINGS_ROW_LIMITS"))
check("where the speed row tells the speed", button_texts(bot.build_settings("limits")[1])[0], bot.get_text("SETTINGS_ROW_SPEED", bot.get_text("NO_LIMIT")))
check("the notices row counts them", labels[1], bot.get_text("SETTINGS_ROW_NOTIFY", 2, 4))
check("the add row tells what it is", labels[2], bot.get_text("SETTINGS_ROW_ADD"))
check("the rename row tells its state", labels[3], bot.get_text("SETTINGS_ROW_RENAME", "❌"))
check("the favorites row counts them", labels[4], bot.get_text("SETTINGS_ROW_FAV_DIRS", 0))
check("an unknown screen is the main one", title_of(screen(bot.build_call("settings", "nope"))[0]), bot.get_text("SETTINGS_TITLE", "Fake 1.0"))

titles = {"limits": "SETTINGS_LIMITS_TITLE", "speed": "SETTINGS_SPEED_TITLE", "notify": "SETTINGS_NOTIFY_TITLE", "add": "SETTINGS_ADD_TITLE", "addSeries": "PLACE_SERIES_TITLE", "addMovies": "PLACE_MOVIES_TITLE", "rename": "SETTINGS_RENAME_TITLE"}
for name, key in titles.items():
	text, calls = screen(bot.build_call("settings", name))
	check(f"the {name} screen has its title", title_of(text), bot.get_text(key))
	parent = {"speed": "limits", "addSeries": "add", "addMovies": "add"}.get(name, "main")
	check(f"the {name} screen goes back to the {parent} one", calls[-2:], [bot.build_call("settings", parent), bot.build_call("cerrar")])
	for call in calls:
		if call.startswith("toggleSetting"):
			text, _ = screen(call)
			check(f"{call} repaints the {name} screen", title_of(text), bot.get_text(key))
			screen(call)  # Back as it was

check("toggleAltSpeed repaints the speed screen", title_of(screen(bot.build_call("toggleAltSpeed"))[0]), bot.get_text("SETTINGS_SPEED_TITLE"))
# Turning on a limit never set anywhere asks for it: there is none to bring back
for call, action in ((bot.build_call("toggleDownLimit"), "downLimit"), (bot.build_call("toggleUpLimit"), "upLimit")):
	bot.pending_inputs.clear()
	press(call)
	check(f"{call} with no limit known asks for one", [p["action"] for p in bot.pending_inputs.values()], [action])
bot.pending_inputs.clear()
fresh()
press(bot.build_call("toggleAltSpeed"))
check("turtle mode shows on the speed row", button_texts(bot.build_settings("limits")[1])[0],
	bot.get_text("SETTINGS_ROW_SPEED", bot.get_text("SPEED_VALUE_ALT")))
press(bot.build_call("toggleAltSpeed"))
CLIENT.set_speed_limit("down", 5000)
check("a limit shows on the speed row", button_texts(bot.build_settings("limits")[1])[0],
	bot.get_text("SETTINGS_ROW_SPEED", bot.get_text("SPEED_VALUE_LIMITS", "5000 KB/s", bot.get_text("NO_LIMIT"))))

fresh(auto_download=True)
text, calls = screen(bot.build_call("settings", "add"))
check("the automatic folder lives in the add screen", bot.build_call("autoDirMenu", 0) in calls, True)
text, calls = screen(bot.build_call("autoDirMenu", 0))
check("the automatic folder picker goes back to the add screen", bot.build_call("settings", "add") in calls, True)
press(bot.build_call("autoDirDefault"))
check("picking the default goes back to the add screen", title_of(last()[1]), bot.get_text("SETTINGS_ADD_TITLE"))
press(bot.build_call("autoDirSet", bot.get_dir_id("/media/incoming")))
check("picking a folder goes back to the add screen", title_of(last()[1]), bot.get_text("SETTINGS_ADD_TITLE"))
check("telling it", bot.get_text("PLACE_REST", "<code>/media/incoming</code>") in last()[1], True)
bot.client.supports_categories = True
CLIENT.categories = [("Series", "/media/SERIES")]
text, calls = screen(bot.build_call("settings", "add"))
check("with categories, everything else has a screen", bot.settings_call("addOther") in calls, True)
text, calls = screen(bot.settings_call("addOther"))
check("with the folder and the category", calls, [bot.build_call("autoDirMenu", 0), bot.build_call("autoCatMenu"), bot.settings_call("add"), bot.build_call("cerrar")])
for call in (bot.build_call("autoDirMenu", 0), bot.build_call("autoCatMenu")):
	check(f"{call} goes back to it", bot.settings_call("addOther") in screen(call)[1], True)
press(bot.build_call("autoCatSet", bot.get_cat_id("Series")))
check("picking a category goes back to it", title_of(last()[1]), bot.get_text("PLACE_REST_TITLE"))
text, calls = screen(bot.settings_call("add"))
check("then the add screen tells the category decides, not the folders", (bot.get_text("SETTINGS_ADD_CATEGORY", "Series") in text, "📺" in text), (True, False))
check("without saying that it goes by what it is", bot.get_text("SETTINGS_ADD_AUTO") in text, False)
bot.client.supports_categories = False
check("without categories that screen is the add one", title_of(screen(bot.settings_call("addOther"))[0]), bot.get_text("SETTINGS_ADD_TITLE"))
fresh(auto_download=False)
text, calls = screen(bot.build_call("settings", "add"))
check("when the bot asks there is no place for everything else", calls[2:-2], [bot.settings_call("addSeries"), bot.settings_call("addMovies")])

text, calls = screen(bot.build_call("settings", "rename"))
check("the templates live in the rename screen", bot.build_call("tplMenu") in calls, True)
text, calls = screen(bot.build_call("tplMenu"))
check("and go back to it", bot.build_call("settings", "rename") in calls, True)
text, calls = screen(bot.build_call("favDirsMenu"))
check("the favorites go back to the main screen", bot.build_call("settings") in calls, True)
text, calls = screen(bot.build_call("telemetryMenu"))
check("the statistics go back to the main screen", bot.build_call("settings") in calls, True)

bot.client.supports_rename = False
text, calls = screen(bot.build_call("settings"))
check("a manager that cannot rename has no rename row", bot.build_call("settings", "rename") in calls, False)
check("nor rename screen", title_of(screen(bot.build_call("settings", "rename"))[0]), bot.get_text("SETTINGS_TITLE", "Fake 1.0"))
bot.client.supports_rename = True
bot.client.supports_alt_speed = False
text, calls = screen(bot.build_call("settings", "speed"))
check("a manager without turtle mode has no turtle button", bot.build_call("toggleAltSpeed") in calls, False)
check("nor turtle line", bot.get_text("SETTINGS_ALT_SPEED", "", "", "").split(":")[0] in text, False)
bot.client.supports_alt_speed = True

# The limits are typed: the answer comes back to the speed screen
SCREENS.clear()
bot.pending_inputs.clear()
press(bot.build_call("setDownLimit"))
pending = bot.pop_pending_input(1, 1)
check("typing a limit can be cancelled back to the speed screen", pending["back_call"], bot.build_call("settings", "speed"))
SENT_BEFORE = len(SCREENS)
message = type("M", (), {"chat": type("C", (), {"id": 1})(), "message_thread_id": None, "text": "800", "message_id": 9,
						"from_user": type("U", (), {"id": 1})()})()
bot.handle_pending_input(message, pending)
check("the limit is set", (CLIENT.session["speed_limit_down"], CLIENT.session["speed_limit_down_enabled"]), (800, True))
check("and the speed screen comes back", SCREENS[-1][1].startswith(f"{bot.get_text('SETTINGS_UPDATED')}\n\n{bot.get_text('SETTINGS_SPEED_TITLE')}"), True)

# --- Names the parser cannot tell apart ------------------------------------------
# A pack that may be ten seasons ('Friends Season 1 - 10') must not take the
# name of its tenth episode: renamed that way, the episode would take it for an
# older copy of itself and the automatic replace would delete the whole pack
def with_files(name, directory, *paths):
	torrent = CLIENT.put(name, directory)
	CLIENT.torrents[torrent.id].files = [(path, 1000, True) for path in paths]
	return CLIENT.get_torrent(torrent.id)


PREFIX = "T" if bot.LANGUAGE.lower() == "es" else "S"
fresh(auto_rename=True)
PACK = "Friends Season 1 - 10 [1080p BluRay x265]"
pack = with_files(PACK, "/tv", f"{PACK}/Season 1/Friends.S01E01.1080p.BluRay.x265.mkv",
				f"{PACK}/Season 10/Friends.S10E01.1080p.BluRay.x265.mkv")
check("a pack that may be ten seasons keeps its name", bot.auto_rename_torrent(pack), (None, None))
episode = with_files("Friends.S01E10.1080p.BluRay.x265-GRP", "/tv",
					"Friends.S01E10.1080p.BluRay.x265-GRP/Friends.S01E10.1080p.BluRay.x265-GRP.mkv")
check("so the tenth episode replaces nothing", bot.replace_targets(episode), (None, []))
check("and nothing is renamed", [c for c in CLIENT.calls if c[0] == "rename"], [])

# The files and folders of a torrent agree on the title, and a sample clip
# listed first leaves the name to the episode it samples
fresh()
wolf = with_files("Wolf.Pack.S01-S02.1080p.WEB", "/tv", "Wolf.Pack.S01-S02.1080p.WEB/Season 1/01.mkv",
				"Wolf.Pack.S01-S02.1080p.WEB/Season 1/02.mkv")
files, folders, skipped = bot.build_full_plan(wolf)
check("the files of Wolf Pack keep the whole title", [new for _, new in files],
	["1x01 - Wolf Pack - 1080p.mkv", "1x02 - Wolf Pack - 1080p.mkv"])
check("as their folder does", [new for _, new in folders], [f"{PREFIX}1 - Wolf Pack - 1080p"])
SAMPLED = "Show.Name.S01.720p.HDTV.x264-GRP"
sampled = with_files(SAMPLED, "/tv", f"{SAMPLED}/sample.show.name.s01e01.720p.hdtv.x264-grp.mkv",
					f"{SAMPLED}/show.name.s01e01.720p.hdtv.x264-grp.mkv")
check("a sample clip listed first leaves the name to its episode", bot.build_full_plan(sampled),
	([(f"{SAMPLED}/show.name.s01e01.720p.hdtv.x264-grp.mkv", "1x01 - Show Name - 720p.mkv")], [], 0))

# ---------------------------------------------------------------------------
# 4. FOLDER TEMPLATES
# ---------------------------------------------------------------------------
# A new series or a movie goes to the folder its template makes, where a "/"
# makes one folder inside another. The folders of a series have to be found
# again by their name, or every episode would be a new series: that is what
# most of this section is about

def typed(text, action_call):
	"""Presses the button that asks for something and types text as the answer"""
	bot.pending_inputs.clear()
	press(action_call)
	pending = bot.pop_pending_input(1, 1)
	SCREENS.clear()
	answer = type("M", (), {"chat": type("C", (), {"id": 1})(), "message_thread_id": None, "text": text, "message_id": 9,
						"from_user": type("U", (), {"id": 1})()})()
	bot.handle_pending_input(answer, pending)
	return pending


def problem_code(template, kind):
	try:
		bot.validate_dir_template(template, kind)
	except bot.TemplateError as e:
		return e.code
	return None


# --- What a template can be ---------------------------------------------------
check("a season folder inside the folder of the series", problem_code("{titulo}/Temporada {temporada}", "series"), None)
check("the fields in English too", problem_code("{title}/Season {season.2}", "series"), None)
check("the movies of a year together", problem_code("{año}", "movie"), None)
check("or a folder per movie inside the one of its year", problem_code("{año}/{titulo} ({año})", "movie"), None)
check("a field that would give each release its own folder is refused", problem_code("{titulo}/{resolucion}", "series"), "dir_field")
check("a movie has no season", problem_code("{titulo}/{temporada}", "movie"), "dir_field")
check("a folder without a field is refused: that one is picked as the folder itself", problem_code("Peliculas/{año}", "movie"), "empty")
check("a / at the start", problem_code("/{año}", "movie"), "empty_folder")
check("at the end", problem_code("{año}/", "movie"), "empty_folder")
check("two together", problem_code("{año}//{titulo}", "movie"), "empty_folder")
check("a backslash", problem_code("{año}\\{titulo}", "movie"), "invalid_char")
check("a .. that leaves the folder", problem_code("{año}/../{titulo}", "movie"), "invalid_char")
check("an unknown field", problem_code("{titulo}/{nada}", "series"), "unknown_field")
check("nothing at all", problem_code("  ", "series"), "empty")

fresh()
for template in ("{titulo}", "{titulo} ({año})", "{titulo}[ ({año})]", "{titulo}/Temporada {temporada}",
				"{titulo}/Season {temporada.2}", "{titulo}/T{temporada}", "{titulo} - Temporada {temporada}"):
	check(f"{template} names folders the series is found in again", bot.dir_template_problem(template, "series"), None)
for template in ("{año}/{titulo}", "{titulo}/{año}", "{temporada}/{titulo}", "{titulo}/Temporada {temporada}/{titulo}"):
	check(f"{template} would lose the series: refused", bot.dir_template_problem(template, "series") is not None, True)

# --- A new series -------------------------------------------------------------
fresh(new_series_dir="/ssd/SERIES")
check("without a template, as always", bot.new_series_folder("Doctor.Who.2005.S01E01.1080p"), "/ssd/SERIES/Doctor Who (2005)")
check("without a year, as always", bot.new_series_folder("The.Bear.S03E01"), "/ssd/SERIES/The Bear")
bot_settings.set("new_series_template", "{titulo}/Temporada {temporada}")
check("with a season folder", bot.new_series_folder("The.Bear.S03E01.1080p"), "/ssd/SERIES/The Bear/Temporada 3")
check("a season pack too", bot.new_series_folder("The Penguin - Temporada 1 [HDTV 1080p]"), "/ssd/SERIES/The Penguin/Temporada 1")
check("a pack of several seasons stays in the folder of the series", bot.new_series_folder("The.Bear.S01-S03.1080p"), "/ssd/SERIES/The Bear")
check("characters a folder cannot carry are dropped", bot.new_series_folder("CSI: NY S01E01"), "/ssd/SERIES/CSI NY/Temporada 1")
bot_settings.set("new_series_template", "{titulo}/Season {temporada.2}")
check("padded", bot.new_series_folder("The.Bear.S03E01"), "/ssd/SERIES/The Bear/Season 03")
bot_settings.set("new_series_template", "{titulo} ({año})/Season {temporada}")
check("a year it does not have leaves the folder it always got", bot.new_series_folder("The.Bear.S03E01"), "/ssd/SERIES/The Bear")
check("one it has is used", bot.new_series_folder("Doctor.Who.2005.S01E01"), "/ssd/SERIES/Doctor Who (2005)/Season 1")
bot_settings.set("new_series_dir", "D:\\Series\\")
bot_settings.set("new_series_template", "{titulo}/Temporada {temporada}")
check("a Windows folder keeps its separator inside too", bot.new_series_folder("The.Bear.S03E01"), "D:\\Series\\The Bear\\Temporada 3")
check("not a series: no folder", bot.new_series_folder("Some.Movie.2024.1080p"), None)

fresh(auto_download=True, auto_move_series=True, auto_download_dir="/ssd/PELICULAS", new_series_dir="/ssd/SERIES",
	new_series_template="{titulo}/Temporada {temporada}")
check("a new series goes to its season folder", add_auto("The.Bear.S03E01.1080p.WEB"),
	[("add_torrent", "/ssd/SERIES/The Bear/Temporada 3", None)])
check("told as a new series", last()[1].endswith(bot.get_text("SERIES_PLACED_NEW", "The Bear")), True)
check("the next episode finds it as the folder of its series", add_auto("The.Bear.S03E02.1080p.WEB"),
	[("add_torrent", "/ssd/SERIES/The Bear/Temporada 3", None)])
check("told as usual, not as new", last()[1].endswith(bot.get_text("SERIES_PLACED", "The Bear")), True)
check("the next season goes next to it", add_auto("The.Bear.S04E01.1080p.WEB"),
	[("add_torrent", "/ssd/SERIES/The Bear/Temporada 4", None)])
check("as the same series", last()[1].endswith(bot.get_text("SERIES_PLACED", "The Bear")), True)
chicago()
check("a series that has a folder without season folders keeps going to it", add_auto("Chicago.Fire.S14E04.1080p"),
	[("add_torrent", "/media/SERIES/Chicago Fire", None)])

# --- Movies -------------------------------------------------------------------
MATRIX = "The.Matrix.1999.1080p.BluRay.x264-GROUP"
fresh(auto_download=True, auto_download_dir="/ssd/DESCARGAS")
check("without a folder for movies, a movie stays in the automatic folder", add_auto(MATRIX), [("add_torrent", "/ssd/DESCARGAS", None)])
check("and nothing is told about it", (bot.get_text("MOVIE_PLACED", "The Matrix") in last()[1], last()[2]), (False, None))

fresh(auto_download=True, auto_download_dir="/ssd/DESCARGAS", movie_dir="/media/PELIS/")
check("with one, a movie goes to the folder of its year in there", add_auto(MATRIX), [("add_torrent", "/media/PELIS/1999", None)])
kind, text, markup = last()
check("the add message tells that folder", "📂 <code>/media/PELIS/1999</code>" in text, True)
check("and why", text.endswith(bot.get_text("MOVIE_PLACED", "The Matrix")), True)
matrix_id = [t for t in CLIENT.torrents.values() if t.name == MATRIX][0].id
check("with undo back to the automatic folder, and OK", buttons(markup), [
	(bot.get_text("BUTTON_SERIES_UNDO"), bot.build_call("serUndo", matrix_id, bot.get_dir_id("/ssd/DESCARGAS"))),
	(bot.get_text("BUTTON_SERIES_KEEP"), bot.build_call("serKeep"))])
press(buttons(markup)[0][1], message_html=roundtrip(text))
check("Undo sends it where it was going", [c for c in CLIENT.calls if c[0] == "move"], [("move", [matrix_id], "/ssd/DESCARGAS")])
check("and drops the movie line", bot.get_text("MOVIE_PLACED", "The Matrix") in last()[1], False)

bot_settings.set("movie_dir_template", "{titulo} ({año})")
check("or one folder per movie", add_auto(MATRIX), [("add_torrent", "/media/PELIS/The Matrix (1999)", None)])
bot_settings.set("movie_dir_template", "{año}/{titulo} ({año})")
check("or each one in a folder inside the one of its year", add_auto(MATRIX), [("add_torrent", "/media/PELIS/1999/The Matrix (1999)", None)])
check("a title a folder cannot carry", bot.movie_target("Mission: Impossible 1996 1080p BluRay")[0],
	"/media/PELIS/1996/Mission Impossible (1996)")
for not_movie in ("Some.Movie.1080p.BluRay", "Pink Floyd - The Wall (1979) [FLAC]", "Sapiens (2014) [EPUB]", "Cyberpunk.2077-GOG",
				"Movies.1999-2005.1080p.BluRay", "Severance.S02E01.1080p", "The.Bear.S01-S03.1080p", "magnet"):
	check(f"{not_movie} gets no movie folder", bot.movie_target(not_movie), (None, None))
check("a series goes nowhere new without its own setting", add_auto("Severance.S02E01.1080p"), [("add_torrent", "/ssd/DESCARGAS", None)])
movie = torrent_file("Kill.Bill.Vol.1.2003", ["Kill.Bill.Vol.1.2003/Kill.Bill.Vol.1.2003.mkv", "Kill.Bill.Vol.1.2003/sample.mkv"])
check("a .torrent with a video and a year is a movie, whatever its name lacks",
	bot.movie_target("Kill.Bill.Vol.1.2003", bot.torrent_data_files(movie)), ("/media/PELIS/2003/Kill Bill Vol 1 (2003)", "Kill Bill Vol 1"))
concert = torrent_file("Concert.2020.1080p", ["Concert.2020.1080p/01.flac", "Concert.2020.1080p/sample.mkv"])
check("one with no video but a sample is not", bot.movie_target("Concert.2020.1080p", bot.torrent_data_files(concert)), (None, None))
CLIENT.added = "Kill.Bill.Vol.1.2003"
CLIENT.calls.clear()
bot.start_add_flow(1, "kill.torrent", data=movie)
check("added from the .torrent", [c for c in CLIENT.calls if c[0] == "add_torrent"],
	[("add_torrent", "/media/PELIS/2003/Kill Bill Vol 1 (2003)", None)])

fresh(auto_download=True, auto_download_dir="/media/PELIS/1999", movie_dir="/media/PELIS", movie_dir_template="{año}")
check("a movie already going to its folder is told nothing", (add_auto(MATRIX), last()[2]), ([("add_torrent", "/media/PELIS/1999", None)], None))

# A manager that refuses the new folder does not lose the add either
fresh(auto_download=True, auto_download_dir="DESCARGAS/PELICULAS", movie_dir="DESCARGAS/CINE")
def _refuses_movie_folder(magnet=None, torrent_data=None, download_dir=None, category=None):
	if download_dir == "DESCARGAS/CINE/1999":
		CLIENT.calls.append(("add_torrent", download_dir, category))
		raise TorrentClientError("Error adding torrent: Destination does not exist")
	return _real_add(magnet=magnet, torrent_data=torrent_data, download_dir=download_dir, category=category)
CLIENT.add_torrent = _refuses_movie_folder
check("a refused movie folder falls back to the automatic folder", add_auto(MATRIX),
	[("add_torrent", "DESCARGAS/CINE/1999", None), ("add_torrent", "DESCARGAS/PELICULAS", None)])
kind, text, markup = last()
check("the message tells why it is there", bot.get_text("MOVIE_DIR_FAILED", "DESCARGAS/CINE/1999",
	"Error adding torrent: Destination does not exist") in text, True)
check("and not that it went to its folder", (bot.get_text("MOVIE_PLACED", "The Matrix") in text, markup), (False, None))
CLIENT.add_torrent = _real_add

# --- Offered first when the folder is asked -----------------------------------
fresh(movie_dir="/media/PELIS", movie_dir_template="{año}")
chicago()
pending_id = bot.new_pending_torrent(MATRIX, magnet="magnet:?xt=urn:btih:abc")
bot.ask_download_dir(1, pending_id, MATRIX)
kind, text, markup = last()
check("the folder of a movie is the first button", button_texts(markup)[0], "✨ /media/PELIS/1999")
check("the message tells why", bot.get_text("TEMPLATE_DIR_HINT") in text, True)
fresh(new_series_dir="/ssd/SERIES", new_series_template="{titulo}/Temporada {temporada}")
chicago()
pending_id = bot.new_pending_torrent("The.Bear.S03E01.1080p", magnet="magnet:?xt=urn:btih:abc")
bot.ask_download_dir(1, pending_id, "The.Bear.S03E01.1080p")
check("so is the one of a new series", button_texts(last()[2])[0], f"✨ {bot.truncate_dir('/ssd/SERIES/The Bear/Temporada 3')}")
pending_id = bot.new_pending_torrent("Chicago.Fire.S14E04.1080p", magnet="magnet:?xt=urn:btih:abc")
bot.ask_download_dir(1, pending_id, "Chicago.Fire.S14E04.1080p")
kind, text, markup = last()
check("the folder of a series it already has goes before any template", series_buttons(markup), ["✨ /media/SERIES/Chicago Fire"])
check("told as always", bot.get_text("SERIES_DIR_HINT", "Chicago Fire") in text, True)
fresh()
pending_id = bot.new_pending_torrent(MATRIX, magnet="magnet:?xt=urn:btih:abc")
bot.ask_download_dir(1, pending_id, MATRIX)
check("without templates, nothing is offered", ("✨" in last()[1], series_buttons(last()[2])), (False, []))

# --- The settings ---------------------------------------------------------------
def order_buttons(kind):
	return buttons(bot.build_dir_order(kind)[1])[:-2]


def order_label(number, folder):
	return bot.get_text("BUTTON_DIR_ORDER_EXAMPLE", number, folder)


ORDER_MOVIES, ORDER_SERIES = bot.build_call("dirTplMenu", "movie"), bot.build_call("dirTplMenu", "series")
fresh(auto_download=True)
text, markup = bot.build_settings("addMovies")
check("the folder for movies, unset", (buttons(markup)[0], bot.get_text("PLACE_MOVIES_UNSET") in text),
	((bot.get_text("BUTTON_PLACE_BASE"), bot.build_call("movDirMenu", 0)), True))
check("its order only once there is one", ORDER_MOVIES in [d for _, d in buttons(markup)], False)
press(bot.build_call("movDirMenu", 0))
check("the folder is picked like any other, or none", button_texts(last()[2])[0], "✅ " + bot.get_text("BUTTON_MOVIE_DIR_NONE"))
check("and cancelled back to its screen", bot.settings_call("addMovies") in [d for _, d in buttons(last()[2])], True)
press(bot.build_call("movDirSet", bot.get_dir_id("/media/PELIS/")))
check("picked", (bot_settings.get("movie_dir"), last()[1].startswith(bot.get_text("PLACE_MOVIES_TITLE"))), ("/media/PELIS", True))
check("then its order is shown with its example", (bot.get_text("SETTINGS_PLACE_ORDER", bot.get_text("DIR_ORDER_MOVIE_0")) in last()[1],
	bot.get_text("SETTINGS_PLACE_EXAMPLE", "1999") in last()[1]), (True, True))
check("with the button to change it", ORDER_MOVIES in [d for _, d in buttons(last()[2])], True)
check("and the add screen tells the folder", bot.get_text("PLACE_MOVIES", "<code>/media/PELIS</code>") in bot.build_settings("add")[0], True)
press(ORDER_MOVIES)
check("the orders are buttons with what they make, the one in use marked", button_texts(last()[2])[:-2],
	["✅ " + order_label(1, "1999"), order_label(2, "The Matrix (1999)"), order_label(3, "1999/The Matrix (1999)"), bot.get_text("BUTTON_DIR_ORDER_CUSTOM")])
check("the text numbers them like the buttons", bot.get_text("DIR_ORDER_LINE", 3, bot.get_text("DIR_ORDER_MOVIE_2"), "1999/The Matrix (1999)") in last()[1], True)
for index, (_, call) in enumerate(order_buttons("movie")[:-1]):
	press(call)
	check(f"movie order {index} is set, back on the movies screen", (bot.dir_template_preset("movie"), last()[1].startswith(bot.get_text("PLACE_MOVIES_TITLE"))), (index, True))
	check(f"movie order {index} makes what its button says", bot.movie_target(MATRIX)[0],
		"/media/PELIS/" + order_buttons("movie")[index][0].split(": ", 1)[1])
	check(f"movie order {index} is a valid template", bot.dir_template_problem(bot.dir_template("movie"), "movie"), None)
press(bot.build_call("dirTplSet", "movie", 0))
check("the first one is the built-in one", bot_settings.get("movie_dir_template"), "")
for call in (bot.build_call("dirTplSet", "movie", 9), bot.build_call("dirTplSet", "movie", "x"), bot.build_call("dirTplSet", "nope", 1), bot.build_call("dirTplMenu", "nope")):
	press(call)
	check(f"{call} changes nothing", bot_settings.get("movie_dir_template"), "")
pending = typed("{year} - {title}", bot.build_call("dirTplEdit", "movie"))
check("a typed order is saved as typed", bot_settings.get("movie_dir_template"), "{year} - {title}")
check("cancelling it goes back to the orders", pending["back_call"], ORDER_MOVIES)
check("told in the language of the user, with its example", last()[1].startswith(bot.get_text("DIR_TPL_SAVED", "{año} - {titulo}", "/media/PELIS/1999 - The Matrix")), True)
check("then custom is the one marked", (button_texts(bot.build_dir_order("movie")[1])[3], bot.get_text("DIR_ORDER_CUSTOM", "{año} - {titulo}") in bot.build_dir_order("movie")[0]),
	("✅ " + bot.get_text("BUTTON_DIR_ORDER_CUSTOM"), True))
typed("{Año}/{ titulo } ({year})", bot.build_call("dirTplEdit", "movie"))
check("one of the orders typed in any language is that order", bot.dir_template_preset("movie"), 2)
typed("{año}", bot.build_call("dirTplEdit", "movie"))
typed("{año}/{resolucion}", bot.build_call("dirTplEdit", "movie"))
check("a wrong one is refused with its reason", last()[1].startswith(bot.get_text("DIR_TPL_ERROR_FIELDS_MOVIE")), True)
check("and not saved", bot_settings.get("movie_dir_template"), "{año}")
typed("{año}\\{titulo}", bot.build_call("dirTplEdit", "movie"))
check("a backslash is told as such", last()[1].startswith(bot.get_text("DIR_TPL_ERROR_INVALID_CHAR", "\\")), True)
check("the built-in one is shown in the language of the user", bot.localized_template("{title}[ ({year})]/Season {season.2}"), "{titulo}[ ({año})]/Season {temporada.2}")
press(bot.build_call("movDirNone"))
check("and the folder for movies can be dropped", bot_settings.get("movie_dir"), "")
typed("/media/CINE/", bot.build_call("movDirNew"))
check("or typed", (bot_settings.get("movie_dir"), bot.get_text("PLACE_MOVIES_TITLE") in last()[1]), ("/media/CINE", True))

fresh(auto_download=True, auto_move_series=True)
check("the series order only once there is a folder for new series", ORDER_SERIES in [d for _, d in buttons(bot.build_settings("addSeries")[1])], False)
bot_settings.set("new_series_dir", "/ssd/SERIES")
text, markup = bot.build_settings("addSeries")
check("then it is there", ORDER_SERIES in [d for _, d in buttons(markup)], True)
check("with its example", bot.get_text("SETTINGS_PLACE_EXAMPLE", "Breaking Bad (2008)") in text, True)
check("the series orders", button_texts(bot.build_dir_order("series")[1])[:-2],
	["✅ " + order_label(1, "Breaking Bad (2008)"), order_label(2, "Breaking Bad (2008)/Season 1"), bot.get_text("BUTTON_DIR_ORDER_CUSTOM")])
press(bot.build_call("dirTplSet", "series", 1))
check("a folder per season is one press away", bot.new_series_folder("The.Bear.S03E01.1080p"), "/ssd/SERIES/The Bear/Season 3")
check("and a valid template", bot.dir_template_problem(bot.dir_template("series"), "series"), None)
check("its example is code: nothing after a slash is a command", "<code>Breaking Bad (2008)/Season 1</code>" in last()[1], True)
bot_settings.set("new_series_template", "{titulo}[ ({año})]/Season {temporada}")
check("typed by hand it is the same order", bot.dir_template_preset("series"), 1)
typed("{titulo}/Temporada {temporada}", bot.build_call("dirTplEdit", "series"))
check("a season folder is saved", bot_settings.get("new_series_template"), "{titulo}/Temporada {temporada}")
check("told with its example", last()[1].startswith(bot.get_text("DIR_TPL_SAVED", "{titulo}/Temporada {temporada}",
	"/ssd/SERIES/Breaking Bad/Temporada 1")), True)
typed("{año}/{titulo}", bot.build_call("dirTplEdit", "series"))
check("one the series would not be found in is refused", last()[1].startswith(bot.get_text("DIR_TPL_ERROR_SERIES", "2008/Breaking Bad")), True)
check("and not saved", bot_settings.get("new_series_template"), "{titulo}/Temporada {temporada}")

fresh()
text, markup = bot.build_settings("add")
check("when the bot asks, both folders are told as unset", (bot.get_text("PLACE_SERIES", bot.get_text("FOLDER_NOT_SET")) in text,
	bot.get_text("PLACE_MOVIES", bot.get_text("FOLDER_NOT_SET")) in text), (True, True))
for name, menu in (("addSeries", bot.build_call("newSerMenu", 0)), ("addMovies", bot.build_call("movDirMenu", 0))):
	check(f"{name} has just the folder", [d for _, d in buttons(bot.build_settings(name)[1])][:-2], [menu])
press(bot.build_call("movDirSet", bot.get_dir_id("/media/PELIS")))
press(bot.build_call("newSerSet", bot.get_dir_id("/ssd/SERIES")))
for name, order in (("addSeries", ORDER_SERIES), ("addMovies", ORDER_MOVIES)):
	check(f"once set, {name} has its order", [d for _, d in buttons(bot.build_settings(name)[1])][1:-2], [order])
check("the series screen tells what happens when asked", bot.get_text("PLACE_SERIES_KNOWN_ASK") in bot.build_settings("addSeries")[0], True)
press(bot.build_call("dirTplSet", "movie", 1))
pending_id = bot.new_pending_torrent(MATRIX, magnet="magnet:?xt=urn:btih:abc")
bot.ask_download_dir(1, pending_id, MATRIX)
check("and is the one offered first", button_texts(last()[2])[0], "✨ /media/PELIS/The Matrix (1999)")

# --- The option in use is marked in its picker ----------------------------------
def marked(call):
	press(call)
	return [t for t in button_texts(last()[2]) if t.startswith("✅")]


for setting, menu, none in (("auto_download_dir", "autoDirMenu", "BUTTON_AUTO_DIR_DEFAULT"), ("movie_dir", "movDirMenu", "BUTTON_MOVIE_DIR_NONE"),
		("new_series_dir", "newSerMenu", "BUTTON_NEW_SERIES_DIR_NONE")):
	menu = bot.build_call(menu, 0)
	fresh(auto_download=True, auto_move_series=True, favorite_dirs=["/media/PELIS", "/media/OTRA"])
	check(f"{setting} unset: the one for none is marked", marked(menu), ["✅ " + bot.get_text(none)])
	bot_settings.set(setting, "/media/PELIS")
	check(f"{setting}: only its folder is marked", marked(menu), ["✅ 📂 /media/PELIS"])
	bot_settings.set(setting, "media/PELIS/")
	check(f"{setting} written another way is marked too", marked(menu), ["✅ 📂 /media/PELIS"])
	bot_settings.set(setting, "/media/ESCRITA")
	check(f"{setting} typed by hand is listed and marked", marked(menu), ["✅ 📂 /media/ESCRITA"])
fresh(auto_download=True, auto_move_series=True)
chicago()
bot_settings.set("new_series_dir", "/media/SERIES")
check("a suggested folder in use keeps its ✨", marked(bot.build_call("newSerMenu", 0)), ["✅ ✨ /media/SERIES"])
check("and the line that says what it is", bot.get_text("NEW_SERIES_DIR_SUGGESTED") in last()[1], True)
fresh(auto_download=True)
bot.client.supports_categories = True
CLIENT.categories = [("Series", "/media/SERIES"), ("Cine", "/media/PELIS")]
bot._categories_cache["ts"] = 0  # The list is held for a few seconds
check("no category: the one for none is marked", marked(bot.build_call("autoCatMenu")), ["✅ " + bot.get_text("BUTTON_AUTO_CATEGORY_NONE")])
bot_settings.set("auto_category", "Cine")
check("a category: only it is marked", [len(marked(bot.build_call("autoCatMenu"))), "Cine" in marked(bot.build_call("autoCatMenu"))[0]], [1, True])
bot_settings.set("auto_category", "")
bot.client.supports_categories = False

# --- Locales -----------------------------------------------------------------
import json
locales = {lang: json.load(open(os.path.join(REPO, "locale", f"{lang}.json"), encoding="utf-8")) for lang in ("es", "en")}
for name in ("SERIES_DIR_HINT", "SERIES_SUGGEST_ONE", "SERIES_SUGGEST_MANY", "SERIES_PLACED", "SERIES_MOVING",
			"SERIES_MOVED", "SERIES_EXPIRED", "BUTTON_SERIES_MOVE", "BUTTON_SERIES_UNDO", "BUTTON_SERIES_KEEP",
			"BUTTON_SETTING_AUTO_MOVE_SERIES", "BUTTON_SETTING_AUTO_MOVE_SERIES_EXTERNAL", "MOVIE_PLACED", "MOVIE_DIR_FAILED", "TEMPLATE_DIR_HINT",
			"MOVIE_DIR_ASK", "MOVIE_DIR_CURRENT", "MOVIE_DIR_NONE", "MOVIE_DIR_SET", "BUTTON_MOVIE_DIR_NONE",
			"DIR_TPL_ASK_SERIES", "DIR_TPL_ASK_MOVIE", "DIR_TPL_FIELDS_HELP_SERIES", "DIR_TPL_FIELDS_HELP_MOVIE", "DIR_TPL_SAVED",
			"DIR_TPL_ERROR_INVALID_CHAR", "DIR_TPL_ERROR_EMPTY_FOLDER", "DIR_TPL_ERROR_FIELDS_SERIES", "DIR_TPL_ERROR_FIELDS_MOVIE", "DIR_TPL_ERROR_SERIES",
			"FOLDER_NOT_SET", "SETTINGS_ADD_AUTO", "SETTINGS_ADD_CATEGORY", "BUTTON_ADD_MODE_AUTO", "BUTTON_ADD_MODE_ASK",
			"PLACE_SERIES", "PLACE_MOVIES", "PLACE_REST", "PLACE_WITH_THE_REST", "PLACE_WITH_ITS_EPISODES",
			"BUTTON_PLACE_SERIES", "BUTTON_PLACE_MOVIES", "BUTTON_PLACE_REST", "PLACE_SERIES_TITLE", "PLACE_MOVIES_TITLE",
			"PLACE_REST_TITLE", "SETTINGS_PLACE_DIR", "SETTINGS_PLACE_BASE", "SETTINGS_PLACE_ORDER", "SETTINGS_PLACE_EXAMPLE", "BUTTON_PLACE_DIR", "BUTTON_PLACE_BASE",
			"BUTTON_PLACE_ORDER", "PLACE_SERIES_OFF", "PLACE_SERIES_KNOWN_AUTO", "PLACE_SERIES_KNOWN_ASK", "PLACE_SERIES_NEW_UNSET",
			"PLACE_MOVIES_UNSET", "PLACE_REST_CATEGORY_HELP", "DIR_ORDER_TITLE_SERIES", "DIR_ORDER_TITLE_MOVIE", "DIR_ORDER_SERIES_0",
			"DIR_ORDER_SERIES_1", "DIR_ORDER_MOVIE_0", "DIR_ORDER_MOVIE_1", "DIR_ORDER_MOVIE_2", "DIR_ORDER_LINE", "DIR_ORDER_CUSTOM",
			"DIR_ORDER_SERIES_NOTE", "BUTTON_DIR_ORDER_EXAMPLE", "BUTTON_DIR_ORDER_CUSTOM", "DIR_TPL_CURRENT", "DIR_FIELD_TITLE", "DIR_FIELD_YEAR",
			"DIR_FIELD_SEASON"):
	for lang, texts in locales.items():
		check(f"{name} is in {lang}", name in texts, True)
for lang, texts in locales.items():
	# The block at the end of an add message is found by how it starts: two
	# blocks starting the same way, or one that starts with a placeholder,
	# would make the buttons cut the wrong part
	prefixes = [texts[name].split("$", 1)[0] for name in bot.SERIES_BLOCK_KEYS]
	check(f"the series blocks start with text of their own in {lang}", all(prefixes), True)
	check(f"and differently in {lang}", len(set(prefixes)), len(prefixes))
	check(f"the add message keeps its 📂 line in {lang}", "\n📂 <code>$2</code>" in texts["ADD_OK"], True)
	check(f"and the external notice in {lang}", "\n📂 <code>$2</code>" in texts["NOTIFY_EXTERNAL_ADDED"], True)

if FAILED:
	print(f"{len(FAILED)} FAILED:\n")
	print("\n\n".join(FAILED))
	raise SystemExit(1)
print(f"ALL TESTS OK ({CHECKS[0]} checks)")
