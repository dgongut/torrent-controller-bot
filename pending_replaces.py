"""
Scheduled replacements: a torrent that will take the place of others once
they can go.

Many private trackers ask for a minimum time seeding, so the torrent being
replaced cannot always be deleted the moment the new one finishes. Instead of
leaving the user to come back and delete it by hand on the right day, the
replacement is written down here and the monitor does it when its time comes:
when the new torrent has finished and every old one has seeded the minimum
(bot_settings "replace_min_seed_days").

The state is a file (CONFIG_PATH/pending_replaces.json), since the wait is of
days and the bot restarts meanwhile:
	{new torrent id: {
		"old": [ids of the torrents it replaces],
		"name": the name the new one takes afterwards, None to keep its own,
		"new_name": its name when scheduled, to tell about it once it is gone,
		"old_names": {id: name}, the same for the old ones,
		"ts": when it was scheduled,
		"added": {id: when the manager says it was added}, of every torrent
			in it: an id is not enough to know a torrent by, the same one
			removed and added again has it too,
		"whole": whether the new one was downloading all its files}}
and next to it, the torrents whose replacement was turned down before they
finished, not to ask again: {torrent id: {"added": ..., "ts": ...}}, and the
add messages that are asking about it: {torrent id: {"chat", "message",
"text", "buttons": the other ones it has, "ts"}}
A new torrent has one replacement at most and an old one is in one at most. A
torrent can be on both sides, A replacing B while B replaces C, but a chain
never comes back to where it started: schedule() is what keeps it so. When A
replaces B before B has replaced C, C is left to A: see inherit().
"""

import copy
import json
import os
import threading
import time
from config import CONFIG_PATH
from logger import error, warning
from torrent_clients.base import TorrentStatus

STATE_FILE = os.path.join(CONFIG_PATH, "pending_replaces.json")
DAY = 86400

_lock = threading.RLock()
_pending = None  # new torrent id -> entry
_declined = {}  # torrent id -> {"added", "ts"}
_questions = {}  # torrent id -> {"chat", "message", "text", "buttons", "ts"}
DECLINED_TTL = 180 * DAY  # Kept at most: a torrent removed before finishing is never asked about
SAME_ADD_SECONDS = 5  # Managers round the date a torrent was added


def _number(value):
	return isinstance(value, (int, float)) and not isinstance(value, bool)


# ---------------------------------------------------------------------------
# THE WAIT
# ---------------------------------------------------------------------------

def seeded_seconds(torrent, scheduled_at, now):
	"""How long the torrent has been seeding, as (seconds, counted). The
	manager tells it; one that does not gives the time since the torrent
	finished, and with neither it is the time since the replacement was
	scheduled, a clock that always gets there. counted is False for those two
	clocks, which run whether the torrent is seeding or not"""
	if _number(torrent.seeding_time) and torrent.seeding_time >= 0:
		return torrent.seeding_time, True
	completed = torrent.completed_date
	if _number(completed) and completed > 0:
		return max(0, now - completed), False
	return max(0, now - (scheduled_at or now)), False


def seconds_left(torrent, min_seconds, scheduled_at, now):
	"""Seconds of seeding the torrent still owes before it can be replaced, as
	(seconds, counted), see seeded_seconds. A torrent that never finished owes
	nothing: there is no copy of it being seeded. Nor does one the manager is
	done seeding, which no wait would make seed any longer.
	Never finished is not the same as not at 100 % now: qBittorrent and Deluge
	give the progress of the check while a finished torrent is checked, or
	waits to be, and that one owes what it owed"""
	if min_seconds <= 0 or getattr(torrent, "seeding_ended", False):
		return 0, True
	completed = torrent.completed_date
	finished = torrent.is_finished or (_number(completed) and completed > 0)
	if not finished and torrent.status not in (TorrentStatus.CHECKING, TorrentStatus.QUEUED):
		return 0, True
	seeded, counted = seeded_seconds(torrent, scheduled_at, now)
	return max(0, int(min_seconds - seeded)), counted


# ---------------------------------------------------------------------------
# STATE
# ---------------------------------------------------------------------------

def _clean(entry):
	"""An entry as it must be, or None when the file holds something else"""
	if not isinstance(entry, dict) or not isinstance(entry.get("old"), list):
		return None
	old = [str(torrent_id) for torrent_id in entry["old"] if torrent_id]
	if not old:
		return None
	old_names = entry.get("old_names") if isinstance(entry.get("old_names"), dict) else {}
	added = entry.get("added") if isinstance(entry.get("added"), dict) else {}
	return {
		"old": old,
		"name": entry["name"] if isinstance(entry.get("name"), str) and entry["name"] else None,
		"new_name": str(entry.get("new_name") or ""),
		"old_names": {torrent_id: str(old_names.get(torrent_id) or "") for torrent_id in old},
		"ts": entry["ts"] if _number(entry.get("ts")) else time.time(),
		"added": {str(torrent_id): value for torrent_id, value in added.items() if _number(value) and value > 0},
		"whole": bool(entry.get("whole")),
	}


def _load():
	global _pending, _declined, _questions
	if _pending is not None:
		return
	_pending, _declined, _questions = {}, {}, {}
	try:
		with open(STATE_FILE, "r", encoding="utf-8") as file:
			stored = json.load(file)
		for new_id, entry in (stored.get("pending") or {}).items():
			entry = _clean(entry)
			if entry is not None:
				_pending[str(new_id)] = entry
		_declined = {str(torrent_id): {"added": value["added"], "ts": value["ts"]} for torrent_id, value in (stored.get("declined") or {}).items()
					if isinstance(value, dict) and _number(value.get("added")) and _number(value.get("ts"))}
		_questions = {str(torrent_id): value for torrent_id, value in (stored.get("questions") or {}).items()
					if isinstance(value, dict) and {"chat", "message", "text", "buttons", "ts"} <= set(value)}
	except FileNotFoundError:
		pass
	except Exception as e:
		warning(f"Cannot read {STATE_FILE}, the scheduled replacements are lost: {e}")


def _save():
	try:
		os.makedirs(CONFIG_PATH, exist_ok=True)
		tmp_file = STATE_FILE + ".tmp"
		with open(tmp_file, "w", encoding="utf-8") as file:
			json.dump({"pending": _pending, "declined": _declined, "questions": _questions}, file, indent=4)
		os.replace(tmp_file, STATE_FILE)
	except Exception as e:
		error(f"Cannot write {STATE_FILE}: {e}")


def schedule(new_id, new_name, olds, name=None, added=None, whole=False):
	"""Writes down that new_id replaces olds, [(id, name)], taking name
	afterwards (None keeps its own). added is {id: when it was added} of the
	torrents in it. What new_id was already going to replace stays in it.
	Returns the entry, or None when it cannot be: one of olds is already to be
	replaced by another, or ends up replacing new_id itself"""
	new_id = str(new_id)
	olds = [(str(old_id), old_name) for old_id, old_name in olds if str(old_id) != new_id]
	with _lock:
		_load()
		if not olds or not _free(new_id, [old_id for old_id, _ in olds]):
			return None
		before = _pending.get(new_id) or {"old": [], "old_names": {}, "added": {}}
		old_names = dict(before["old_names"], **dict(olds))
		entry = _clean({"old": before["old"] + [old_id for old_id, _ in olds if old_id not in before["old"]],
						"name": name or before.get("name"), "new_name": new_name, "old_names": old_names,
						"ts": before.get("ts") or time.time(), "added": dict(before["added"], **(added or {})), "whole": whole or before.get("whole")})
		_pending[new_id] = entry
		_declined.pop(new_id, None)
		_save()
		return copy.deepcopy(entry)


def _free(new_id, old_ids):
	"""Whether new_id can replace old_ids: no other torrent is to replace any
	of them, and none of them ends up replacing new_id"""
	for other_id, other in _pending.items():
		if other_id != new_id and any(old_id in other["old"] for old_id in old_ids):
			return False
	return not any(new_id in below(old_id) for old_id in old_ids)


def below(new_id):
	"""Every torrent that goes away for new_id, at any step of its chain: what
	it replaces, what those replace, and so on"""
	with _lock:
		_load()
		found, look_at = set(), [str(new_id)]
		while look_at:
			for old_id in (_pending.get(look_at.pop()) or {"old": []})["old"]:
				if old_id not in found:
					found.add(old_id)
					look_at.append(old_id)
		return found


def above(old_id):
	"""Every torrent that old_id goes away for, at any step of its chain: the
	one that replaces it, the one that replaces that, and so on"""
	found = []
	step = replaced_by(old_id)
	while step is not None and step[0] not in found:
		found.append(step[0])
		step = replaced_by(step[0])
	return found


def set_name(new_id, name):
	"""The name new_id takes once it has replaced its own, when it had none"""
	with _lock:
		_load()
		entry = _pending.get(str(new_id))
		if entry is not None and not entry["name"]:
			entry["name"] = name
			_save()


def inherit(new_id, new_name, gone_ids, name=None, added=None):
	"""new_id has replaced gone_ids: what those were still waiting to replace
	is left to new_id, so it does not stay behind for good. name is the one
	new_id takes afterwards. Returns {id: name} of what it inherits"""
	new_id = str(new_id)
	with _lock:
		_load()
		taken = [_pending.pop(str(gone_id)) for gone_id in gone_ids if str(gone_id) in _pending]
		if not taken:
			return {}
		before = _pending.get(new_id) or {"old": [], "old_names": {}, "added": {}, "ts": 0}
		inherited, dates = {}, dict(added or {})
		for entry in taken:
			inherited.update({old_id: entry["old_names"].get(old_id, "") for old_id in entry["old"] if old_id != new_id})
			dates.update({old_id: date for old_id, date in entry["added"].items() if old_id in inherited})
		entry = _clean({"old": before["old"] + [old_id for old_id in inherited if old_id not in before["old"]],
						"name": name or before.get("name"), "new_name": new_name,
						"old_names": dict(before["old_names"], **inherited),
						# The latest of them: none is made to wait less than it had to
						"ts": max([before["ts"]] + [entry["ts"] for entry in taken]), "added": dict(before["added"], **dates), "whole": before.get("whole")})
		if entry is not None:
			_pending[new_id] = entry
		_save()
		return inherited


def get(new_id):
	"""What new_id is going to replace, or None"""
	with _lock:
		_load()
		return copy.deepcopy(_pending.get(str(new_id)))


def entries():
	"""{new id: entry} of every scheduled replacement, as copies"""
	with _lock:
		_load()
		return copy.deepcopy(_pending)


def replaced_by(old_id):
	"""(new id, entry) of the replacement old_id goes away with, or None"""
	old_id = str(old_id)
	with _lock:
		_load()
		for new_id, entry in _pending.items():
			if old_id in entry["old"]:
				return new_id, copy.deepcopy(entry)
	return None


def cancel(new_id):
	"""Forgets the replacement of new_id. Returns the entry it had, or None"""
	with _lock:
		_load()
		entry = _pending.pop(str(new_id), None)
		if entry is not None:
			_save()
		return entry


def drop_old(new_id, old_id):
	"""Takes old_id out of the replacement of new_id, which is forgotten when
	it was the only one. Returns the entry as it ends up, None when forgotten"""
	new_id, old_id = str(new_id), str(old_id)
	with _lock:
		_load()
		entry = _pending.get(new_id)
		if entry is None or old_id not in entry["old"]:
			return copy.deepcopy(entry)
		entry["old"].remove(old_id)
		entry["old_names"].pop(old_id, None)
		entry["added"].pop(old_id, None)
		if not entry["old"]:
			del _pending[new_id]
			entry = None
		_save()
		return copy.deepcopy(entry)


def decline(new_id, added):
	"""new_id replaces nothing: it is not asked again when it finishes"""
	with _lock:
		_load()
		now = time.time()
		for torrent_id in [key for key, value in _declined.items() if now - value["ts"] > DECLINED_TTL]:
			del _declined[torrent_id]
		_declined[str(new_id)] = {"added": added or 0, "ts": now}
		_save()


def ask(new_id, chat_id, message_id, text, buttons):
	"""The add message of new_id is asking whether it replaces another"""
	with _lock:
		_load()
		now = time.time()
		for torrent_id in [key for key, value in _questions.items() if now - value["ts"] > DECLINED_TTL]:
			del _questions[torrent_id]
		_questions[str(new_id)] = {"chat": chat_id, "message": message_id, "text": text, "buttons": buttons, "ts": now}
		_save()


def take_question(new_id, chat_id=None, message_id=None):
	"""The message that is asking about new_id, which stops being remembered,
	or None. With a message, only if it is that one"""
	with _lock:
		_load()
		question = _questions.get(str(new_id))
		if question is None or (message_id is not None and (str(question["chat"]), question["message"]) != (str(chat_id), message_id)):
			return None
		del _questions[str(new_id)]
		_save()
		return question


def is_declined(new_id, added):
	"""Not when the torrent was removed and added again since"""
	with _lock:
		_load()
		value = _declined.get(str(new_id))
		return value is not None and (not value["added"] or not added or abs(value["added"] - added) <= SAME_ADD_SECONDS)


def claim(new_id, old_ids):
	"""Takes the replacement of new_id out to do it, if it is still the one
	of these old torrents: called off or changed since it was read, there is
	nothing to do. Returns the entry taken, or None. Between a claim and what
	follows nobody else can call it off, so it is never both called off on a
	screen and done"""
	with _lock:
		_load()
		entry = _pending.get(str(new_id))
		if entry is None or entry["old"] != [str(old_id) for old_id in old_ids]:
			return None
		del _pending[str(new_id)]
		_save()
		return entry


def restore(new_id, entry):
	"""Puts back a claimed replacement that could not be done, unless another
	one took its place meanwhile"""
	with _lock:
		_load()
		if str(new_id) not in _pending and _free(str(new_id), entry["old"]):
			_pending[str(new_id)] = entry
			_save()


def reset_for_tests():
	global _pending
	with _lock:
		_pending = None
