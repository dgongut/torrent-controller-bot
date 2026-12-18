"""Transmission implementation of the TorrentClient interface"""

from collections import Counter
from urllib.parse import urlparse

import transmission_rpc

from torrent_clients.base import (
	DuplicateTorrentError,
	FILE_HIGH,
	FILE_LOW,
	FILE_NORMAL,
	FILE_SKIP,
	RATIO_MODE_GLOBAL,
	RATIO_MODE_NONE,
	RATIO_MODE_TORRENT,
	PermanentTorrentError,
	SessionSummary,
	TorrentClient,
	LoginRefusedError,
	TorrentClientError,
	TorrentInfo,
	TorrentStatus,
	capped_progress,
	clean_ratio,
	content_root,
	query_matcher,
	sort_files,
)

# Light fields requested when listing (keeps RPC payload small with thousands of torrents)
LIGHT_FIELDS = [
	"id", "name", "status", "error", "errorString", "percentDone",
	"sizeWhenDone", "rateDownload", "rateUpload", "downloadDir", "addedDate",
	"trackers", "hashString", "uploadRatio", "activityDate", "leftUntilDone",
	# How long ago it finished, which the automatic mover goes by
	"doneDate", "secondsSeeding",
]

FULL_FIELDS = LIGHT_FIELDS + [
	"totalSize", "downloadedEver", "uploadedEver", "eta",
	"peersConnected", "peersSendingToUs", "peersGettingFromUs",
	"files", "isFinished",
	"seedRatioLimit", "seedRatioMode",
	"downloadLimit", "downloadLimited", "uploadLimit", "uploadLimited",
	"isPrivate", "trackerStats",
	# get_files() combines these three: without them it raises KeyError
	"fileStats", "priorities", "wanted",
]

SUMMARY_FIELDS = ["id", "status", "error", "percentDone", "leftUntilDone", "rateDownload", "rateUpload"]

# Generous timeout for move orders: the daemon can be slow to answer the RPC
# while it is relocating large amounts of data
MOVE_RPC_TIMEOUT = 300

# seedRatioMode: follow the session setting, this torrent's own limit, or none
SEED_RATIO_GLOBAL = 0
SEED_RATIO_SINGLE = 1
SEED_RATIO_UNLIMITED = 2
RATIO_MODES = {SEED_RATIO_GLOBAL: RATIO_MODE_GLOBAL, SEED_RATIO_SINGLE: RATIO_MODE_TORRENT, SEED_RATIO_UNLIMITED: RATIO_MODE_NONE}

# Transmission status (string) -> normalized status
STATUS_MAP = {
	"stopped": TorrentStatus.PAUSED,
	"check pending": TorrentStatus.CHECKING,
	"checking": TorrentStatus.CHECKING,
	"download pending": TorrentStatus.QUEUED,
	"downloading": TorrentStatus.DOWNLOADING,
	"seed pending": TorrentStatus.QUEUED,
	"seeding": TorrentStatus.SEEDING,
}


# File priority of Transmission -> normalized one, for the files it downloads
FILE_PRIORITIES = {-1: FILE_LOW, 0: FILE_NORMAL, 1: FILE_HIGH}
# Argument of change_torrent that gives each normalized priority
PRIORITY_ARGUMENTS = {FILE_LOW: "priority_low", FILE_NORMAL: "priority_normal", FILE_HIGH: "priority_high"}


HEX_DIGITS = set("0123456789abcdefABCDEF")


def is_info_hash(torrent_id):
	return isinstance(torrent_id, str) and len(torrent_id) == 40 and not set(torrent_id) - HEX_DIGITS


def rpc_id(torrent_id):
	"""The info hash is the id handed to the bot, never the numeric id:
	Transmission renumbers those every time the daemon starts, and a button
	pressed after a restart would act on whichever torrent took that number.
	Anything else is an id from before this change, which cannot be trusted"""
	if not is_info_hash(torrent_id):
		raise PermanentTorrentError(f"Torrent not found: {torrent_id}")
	return torrent_id


def rpc_ids(torrent_ids):
	return [rpc_id(i) for i in torrent_ids]


class TransmissionClient(TorrentClient):
	def __init__(self, host, port, username=None, password=None, protocol="http", rpc_path="/transmission/rpc"):
		try:
			self.client = transmission_rpc.Client(
				host=host,
				port=port,
				username=username if username else None,
				password=password if password else None,
				protocol=protocol,
				path=rpc_path,
			)
		except transmission_rpc.TransmissionAuthError as e:
			# It answers: told apart from one that does not, since waiting will
			# not help. 401 is the login; 403 is Transmission not letting the
			# address of the bot in, whatever its password
			if getattr(getattr(e, "original", None), "status_code", None) == 403:
				raise LoginRefusedError(
					f"Transmission does not let the bot in at {host}:{port} (HTTP 403): its address is not in the "
					"RPC whitelist of Transmission, or it failed to log in too many times")
			raise LoginRefusedError(f"Transmission login failed at {host}:{port}: wrong user or password")
		except Exception as e:
			raise TorrentClientError(f"Cannot connect to Transmission at {host}:{port}: {e}")

	def _raw(self, torrent, field, default=None):
		try:
			return torrent.fields.get(field, default)
		except Exception:
			return default

	def _progress(self, torrent):
		"""percentDone is a share of the wanted bytes: only the bytes left tell
		a big torrent that lacks a few MB (99.999 %) from a finished one"""
		return capped_progress((self._raw(torrent, "percentDone", 0) or 0) * 100, self._raw(torrent, "leftUntilDone"))

	def _normalize_status(self, torrent):
		if self._raw(torrent, "error", 0):
			return TorrentStatus.ERROR
		status = str(torrent.status)
		return STATUS_MAP.get(status, TorrentStatus.PAUSED)

	def _ratio_limit(self, torrent, session_limit):
		mode = self._raw(torrent, "seedRatioMode", -1)
		if mode == SEED_RATIO_SINGLE:
			return self._raw(torrent, "seedRatioLimit", -1)
		if mode == SEED_RATIO_GLOBAL:
			return session_limit
		return -1

	def _tracker_stats(self, torrent):
		"""Swarm size as the trackers report it, and the answer of the first one
		that fails when none of them works (empty while any of them answers)"""
		seeders, leechers, errors, working = -1, -1, [], False
		for stat in self._raw(torrent, "trackerStats", []) or []:
			seeders = max(seeders, stat.get("seederCount", -1))
			leechers = max(leechers, stat.get("leecherCount", -1))
			if stat.get("lastAnnounceSucceeded"):
				working = True
			elif stat.get("hasAnnounced") and stat.get("lastAnnounceResult"):
				errors.append(stat["lastAnnounceResult"])
		return seeders, leechers, "" if working or not errors else errors[0]

	def _session_ratio_limit(self):
		try:
			session = self.client.get_session()
		except Exception:
			return -1
		if not session.fields.get("seedRatioLimited"):
			return -1
		return session.fields.get("seedRatioLimit", -1)

	def _to_info(self, torrent, full=False, session_ratio_limit=-1):
		files = []
		priorities = {}
		if full:
			try:
				for f in torrent.get_files():
					files.append((f.name, f.size, f.completed))
					priorities[f.name] = FILE_PRIORITIES.get(int(f.priority), FILE_NORMAL) if f.selected else FILE_SKIP
				sort_files(files)
			except Exception:
				files, priorities = [], {}
		trackers = []
		for tracker in self._raw(torrent, "trackers", []) or []:
			try:
				host = urlparse(tracker.get("announce", "")).hostname
			except Exception:
				host = None
			if host and host not in trackers:
				trackers.append(host)
		eta = self._raw(torrent, "eta", -1)
		swarm_seeders, swarm_leechers, tracker_error = self._tracker_stats(torrent)
		info = TorrentInfo(
			id=self._raw(torrent, "hashString", "") or "",
			name=torrent.name,
			status=self._normalize_status(torrent),
			error_is_tracker=self._raw(torrent, "error", 0) in (1, 2),  # 1 and 2: a warning or an error of the tracker; 3: a local one
			progress=self._progress(torrent),
			total_size=self._raw(torrent, "sizeWhenDone", 0) or self._raw(torrent, "totalSize", 0),
			downloaded=self._raw(torrent, "downloadedEver", 0),
			uploaded=self._raw(torrent, "uploadedEver", 0),
			download_rate=self._raw(torrent, "rateDownload", 0),
			upload_rate=self._raw(torrent, "rateUpload", 0),
			eta=eta if eta is not None and eta >= 0 else -1,
			ratio=clean_ratio(self._raw(torrent, "uploadRatio", 0)),  # -1 (none yet) and -2 (infinite) are sentinels
			ratio_limit=self._ratio_limit(torrent, session_ratio_limit),
			ratio_limit_mode=RATIO_MODES.get(self._raw(torrent, "seedRatioMode", -1), ""),
			download_limit=self._raw(torrent, "downloadLimit", -1) if self._raw(torrent, "downloadLimited") else -1,
			upload_limit=self._raw(torrent, "uploadLimit", -1) if self._raw(torrent, "uploadLimited") else -1,
			seeding_time=self._raw(torrent, "secondsSeeding", -1),
			peers=self._raw(torrent, "peersConnected", 0),
			seeders=self._raw(torrent, "peersSendingToUs", 0),
			leechers=self._raw(torrent, "peersGettingFromUs", 0),
			swarm_seeders=swarm_seeders,
			swarm_leechers=swarm_leechers,
			download_dir=self._raw(torrent, "downloadDir", "") or "",
			error_message=self._raw(torrent, "errorString", "") or "",
			tracker_error=tracker_error,
			private=bool(self._raw(torrent, "isPrivate", False)),
			added_date=self._raw(torrent, "addedDate", None),
			completed_date=self._raw(torrent, "doneDate", 0) or None,  # 0 while not done
			last_activity=self._raw(torrent, "activityDate", 0) or None,  # 0 never
			files=files,
			file_priorities=priorities,
			trackers=trackers,
		)
		return info

	def _version(self, session):
		# Transmission reports "4.1.3 (838877323f)": drop the commit hash
		return f"Transmission {session.version.split(' (')[0]}"

	def test_connection(self):
		try:
			session = self.client.get_session()
			return self._version(session)
		except Exception as e:
			raise TorrentClientError(f"Cannot connect to Transmission: {e}")

	def get_summary(self):
		try:
			torrents = self.client.get_torrents(arguments=SUMMARY_FIELDS)
			session = self.client.get_session()
		except Exception as e:
			raise TorrentClientError(f"Error getting summary: {e}")

		counts = Counter()
		completed = 0
		uploading = 0
		downloading = 0
		download_rate = 0
		upload_rate = 0
		for t in torrents:
			counts[self._normalize_status(t)] += 1
			if self._progress(t) >= 100:
				completed += 1
			rate_download = self._raw(t, "rateDownload", 0)
			download_rate += rate_download
			if rate_download > 0:
				downloading += 1
			rate_upload = self._raw(t, "rateUpload", 0)
			upload_rate += rate_upload
			if rate_upload > 0:
				uploading += 1

		free_space = self.get_free_space(session.download_dir)
		current, cumulative = self._transfer_stats()
		return SessionSummary(
			counts=dict(counts),
			total=len(torrents),
			completed=completed,
			uploading=uploading,
			downloading=downloading,
			download_rate=download_rate,
			upload_rate=upload_rate,
			free_space=free_space,
			alt_speed_enabled=bool(session.alt_speed_enabled),
			session_downloaded=current.get("downloadedBytes", -1),
			session_uploaded=current.get("uploadedBytes", -1),
			session_seconds=current.get("secondsActive", -1),
			total_downloaded=cumulative.get("downloadedBytes", -1),
			total_uploaded=cumulative.get("uploadedBytes", -1),
			total_seconds=cumulative.get("secondsActive", -1),
			session_count=cumulative.get("sessionCount", -1),
		)

	def _transfer_stats(self):
		"""Raw stats of the current session and of all of them, empty when the
		daemon does not answer: the dashboard still shows without them"""
		try:
			fields = self.client.session_stats().fields
		except Exception:
			return {}, {}
		return (fields.get("current-stats") or fields.get("current_stats") or {},
			fields.get("cumulative-stats") or fields.get("cumulative_stats") or {})

	def get_torrents(self, status=None, query=None):
		try:
			torrents = self.client.get_torrents(arguments=LIGHT_FIELDS)
		except Exception as e:
			raise TorrentClientError(f"Error listing torrents: {e}")

		result = []
		matches = query_matcher(query)
		for t in torrents:
			if matches and not matches(t.name, self._raw(t, "downloadDir", "") or ""):
				continue
			info = self._to_info(t)
			if status and info.status != status:
				continue
			result.append(info)
		result.sort(key=lambda i: i.added_date or 0, reverse=True)
		return result

	def get_torrent(self, torrent_id):
		if not is_info_hash(torrent_id):
			return None
		try:
			torrent = self.client.get_torrent(torrent_id, arguments=FULL_FIELDS)
		except KeyError:
			return None
		except Exception as e:
			raise TorrentClientError(f"Error getting torrent {torrent_id}: {e}")
		return self._to_info(torrent, full=True, session_ratio_limit=self._session_ratio_limit())

	def add_torrent(self, magnet=None, torrent_data=None, download_dir=None, category=None):
		try:
			kwargs = {}
			if download_dir:
				kwargs["download_dir"] = download_dir
			if not (magnet or torrent_data):
				raise TorrentClientError("No magnet or torrent data provided")
			# Transmission answers a torrent it already has with that one, leaving
			# it where it was, and transmission-rpc hands it back exactly like a
			# new one: only the hashes from before the add tell them apart
			before = {self._hash(t) for t in self.client.get_torrents(arguments=["id", "hashString"])}
			torrent = self.client.add_torrent(magnet or torrent_data, **kwargs)
			torrent_hash = self._hash(torrent)
			if torrent_hash in before:
				raise DuplicateTorrentError(f"Torrent already in Transmission: {torrent.name}", torrent_id=torrent_hash)
			return self.get_torrent(torrent_hash) or self._to_info(torrent)
		except TorrentClientError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error adding torrent: {e}")

	def _hash(self, torrent):
		return (self._raw(torrent, "hashString", "") or "").lower()

	def set_ratio_limit(self, torrent_ids, limit):
		try:
			if limit is None:
				kwargs = {"seed_ratio_mode": SEED_RATIO_GLOBAL}
			elif limit < 0:
				kwargs = {"seed_ratio_mode": SEED_RATIO_UNLIMITED}
			else:
				kwargs = {"seed_ratio_mode": SEED_RATIO_SINGLE, "seed_ratio_limit": float(limit)}
			self.client.change_torrent(rpc_ids(torrent_ids), **kwargs)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error setting ratio limit: {e}")

	def set_torrent_speed_limit(self, torrent_ids, direction, kbps):
		try:
			key = "download" if direction == "down" else "upload"
			kwargs = {f"{key}_limited": kbps > 0}
			if kbps > 0:
				kwargs[f"{key}_limit"] = int(kbps)
			self.client.change_torrent(rpc_ids(torrent_ids), **kwargs)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error setting speed limit: {e}")

	def reannounce_torrents(self, torrent_ids):
		try:
			self.client.reannounce_torrent(rpc_ids(torrent_ids))
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error reannouncing: {e}")

	def get_global_ratio_limit(self):
		try:
			session = self.client.get_session()
			return session.fields.get("seedRatioLimit", -1) if session.fields.get("seedRatioLimited") else -1
		except Exception as e:
			raise TorrentClientError(f"Error getting ratio limit: {e}")

	def set_global_ratio_limit(self, limit):
		try:
			if limit < 0:
				self.client.set_session(seed_ratio_limited=False)
			else:
				self.client.set_session(seed_ratio_limited=True, seed_ratio_limit=float(limit))
		except Exception as e:
			raise TorrentClientError(f"Error setting ratio limit: {e}")

	def remove_torrents(self, torrent_ids, delete_data=False):
		try:
			self.client.remove_torrent(rpc_ids(torrent_ids), delete_data=delete_data)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error removing torrents: {e}")

	def pause_torrents(self, torrent_ids):
		try:
			self.client.stop_torrent(rpc_ids(torrent_ids))
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error pausing torrents: {e}")

	def resume_torrents(self, torrent_ids):
		try:
			self.client.start_torrent(rpc_ids(torrent_ids))
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error resuming torrents: {e}")

	def verify_torrent(self, torrent_id):
		try:
			self.client.verify_torrent(rpc_id(torrent_id))
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error verifying torrent {torrent_id}: {e}")

	def verify_torrents(self, torrent_ids):
		try:
			self.client.verify_torrent([rpc_id(torrent_id) for torrent_id in torrent_ids])
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error verifying torrents: {e}")

	def set_file_priority(self, torrent_id, paths, priority):
		try:
			torrent = self.client.get_torrent(rpc_id(torrent_id), arguments=["id", "files"])
			# The id of a file for Transmission is its position in its own list
			wanted = set(paths)
			indexes = [i for i, f in enumerate(self._raw(torrent, "files", []) or []) if f.get("name") in wanted]
			if not indexes:
				raise PermanentTorrentError(f"No such files in torrent {torrent_id}")
			if priority == FILE_SKIP:
				self.client.change_torrent(rpc_id(torrent_id), files_unwanted=indexes)
			else:
				self.client.change_torrent(rpc_id(torrent_id), files_wanted=indexes,
					**{PRIORITY_ARGUMENTS[priority]: indexes})
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error setting the priority of the files of {torrent_id}: {e}")

	def rename_torrent(self, torrent_id, new_name):
		try:
			torrent = self.client.get_torrent(rpc_id(torrent_id), arguments=["id", "name", "files"])
			paths = [f.get("name", "") for f in (self._raw(torrent, "files", []) or [])]
			# The path has to come from the file list: Transmission only accepts
			# a path it really has on disk, which is not always the torrent name
			location = content_root(paths, fallback=torrent.name)
			if not location:
				# Single file at top level: the path to rename is the file itself
				location = paths[0] if len(paths) == 1 else torrent.name
			self.client.rename_torrent_path(rpc_id(torrent_id), location=location, name=new_name)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error renaming torrent {torrent_id}: {e}")

	def rename_file(self, torrent_id, old_path, new_name):
		try:
			self.client.rename_torrent_path(rpc_id(torrent_id), location=old_path, name=new_name)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error renaming file {old_path}: {e}")

	def rename_folder(self, torrent_id, old_path, new_name):
		try:
			self.client.rename_torrent_path(rpc_id(torrent_id), location=old_path, name=new_name)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error renaming folder {old_path}: {e}")

	def move_torrents(self, torrent_ids, new_dir):
		try:
			self.client.move_torrent_data(rpc_ids(torrent_ids), location=new_dir, timeout=MOVE_RPC_TIMEOUT)
		except PermanentTorrentError:
			raise
		except Exception as e:
			raise TorrentClientError(f"Error moving torrents: {e}")

	def get_download_dirs(self):
		try:
			torrents = self.client.get_torrents(arguments=["id", "downloadDir"])
		except Exception as e:
			raise TorrentClientError(f"Error getting download dirs: {e}")
		counts = Counter()
		for t in torrents:
			directory = self._raw(t, "downloadDir", "")
			if directory:
				counts[directory.rstrip("/") or "/"] += 1
		default_dir = self.get_default_download_dir()
		if default_dir:
			counts[default_dir.rstrip("/") or "/"] += 0
		return [d for d, _ in counts.most_common()]

	def get_default_download_dir(self):
		try:
			return self.client.get_session().download_dir
		except Exception as e:
			raise TorrentClientError(f"Error getting default download dir: {e}")

	def get_free_space(self, path):
		try:
			free = self.client.free_space(path)
			return free if free is not None else -1
		except Exception:
			return -1

	def get_settings(self):
		try:
			session = self.client.get_session()
			return {
				"version": self._version(session),
				"alt_speed_enabled": bool(session.alt_speed_enabled),
				"alt_speed_down": session.alt_speed_down,
				"alt_speed_up": session.alt_speed_up,
				"speed_limit_down": session.speed_limit_down,
				"speed_limit_down_enabled": bool(session.speed_limit_down_enabled),
				"speed_limit_up": session.speed_limit_up,
				"speed_limit_up_enabled": bool(session.speed_limit_up_enabled),
				"download_dir": session.download_dir,
			}
		except Exception as e:
			raise TorrentClientError(f"Error getting settings: {e}")

	def set_alt_speed(self, enabled):
		try:
			self.client.set_session(alt_speed_enabled=bool(enabled))
		except Exception as e:
			raise TorrentClientError(f"Error setting alternative speed: {e}")

	def set_alt_speed_limit(self, direction, kbps):
		try:
			self.client.set_session(**{"alt_speed_down" if direction == "down" else "alt_speed_up": int(kbps)})
		except Exception as e:
			raise TorrentClientError(f"Error setting alternative speed limit: {e}")

	def set_speed_limit(self, direction, kbps, enabled):
		try:
			kwargs = {}
			if direction == "down":
				kwargs["speed_limit_down_enabled"] = bool(enabled)
				if kbps is not None:
					kwargs["speed_limit_down"] = int(kbps)
			else:
				kwargs["speed_limit_up_enabled"] = bool(enabled)
				if kbps is not None:
					kwargs["speed_limit_up"] = int(kbps)
			self.client.set_session(**kwargs)
		except Exception as e:
			raise TorrentClientError(f"Error setting speed limit: {e}")
