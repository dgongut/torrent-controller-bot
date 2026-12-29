import base64
import hashlib
import html
import json
import math
import os
import re
import requests
import socket
import sys
import telebot
import functools
import threading
import time
import types
import unicodedata
import uuid
from collections import Counter
from config import *
from datetime import datetime
from urllib.parse import urljoin
from telebot.apihelper import ApiTelegramException
from telebot.types import InlineKeyboardButton
from telebot.types import InlineKeyboardMarkup
from telebot.types import InputRichMessage
from logger import debug, error, mask_library_log, mask_tracebacks, warning
from message_queue import MessageQueue, describe_error, not_delivered, retry_after
from name_parser import FIELD_ALIASES, DEFAULT_MOVIE_TEMPLATE, DEFAULT_SERIES_TEMPLATE, DEFAULT_SEASON_PACK_TEMPLATE, SUBTITLE_EXTENSIONS, TemplateError, VALID_EXTENSIONS, comparable_text, companion_subtitle_name, is_sample_file, parse_metadata, series_auto_dir, series_dir_candidates, series_identity, suggest_file_name, suggest_folder_name, suggest_name, validate_template
from torrent_clients import DuplicateTorrentError, RestartRequiredError, expected_torrent_ids, FILE_HIGH, FILE_LOW, FILE_NORMAL, FILE_SKIP, PermanentTorrentError, RATIO_MODE_GLOBAL, RATIO_MODE_NONE, RATIO_MODE_TORRENT, TorrentClientError, TorrentStatus, client_class, content_root, create_client, LazyClient
import auto_mover
from add_queue import AddQueue, MAX_AGE as ADD_QUEUE_MAX_AGE
import bot_settings
import config as _config_module
import pending_replaces
import rich_text
import telemetry
import tracker_limits

VERSION = "1.20.3"

if LANGUAGE.lower() not in ("es", "en"):
	error("LANGUAGE only can be ES/EN")
	sys.exit(1)

# MODULO DE TRADUCCIONES
_locale_cache = {}

def load_locale(locale):
	"""Load locale with caching to avoid repeated file I/O"""
	if locale not in _locale_cache:
		with open(f"{LOCALE_PATH}/{locale}.json", "r", encoding="utf-8") as file:
			_locale_cache[locale] = json.load(file)
	return _locale_cache[locale]

def get_text(key, *args):
	"""Get translated text with caching"""
	messages = load_locale(LANGUAGE.lower())
	if key in messages:
		translated_text = messages[key]
	else:
		messages_en = load_locale("en")
		if key in messages_en:
			warning(f"key ['{key}'] is not in locale {LANGUAGE}")
			translated_text = messages_en[key]
		else:
			error(f"key ['{key}'] is not in locale {LANGUAGE} or EN")
			return f"key ['{key}'] is not in locale {LANGUAGE} or EN"

	if args:
		# One pass: a value that itself contains "$2" (a torrent called
		# "Price$2Off") must not get the second argument put inside it
		def argument(match):
			index = int(match.group(1))
			if not 1 <= index <= len(args):
				return match.group(0)
			value = str(args[index - 1])
			if match.group(2) is None:
				return value
			return f"{value} {match.group(2) if value == '1' else match.group(3)}"
		translated_text = _PLACEHOLDER.sub(argument, translated_text)

	return translated_text


# $1, or $1{file|files} for a number with what it counts, one or more of them
_PLACEHOLDER = re.compile(r"\$(\d+)(?:\{([^|{}]*)\|([^|{}]*)\})?")


def parse_name(filename):
	"""Suggests a name using the user templates (or the defaults).
	Returns None when no suggestion can be produced"""
	return suggest_name(
		filename,
		template_movie=bot_settings.get("template_movie") or None,
		template_series=bot_settings.get("template_series") or None,
		template_season=bot_settings.get("template_season") or None,
		season_prefix="T" if LANGUAGE.lower() == "es" else "S",
	)


def parse_file_name(filename, parent_name, single_video, folder_name=None):
	"""Same as parse_name but for a file inside a torrent, using the torrent
	name (and the folder holding the file) as context"""
	return suggest_file_name(
		filename,
		parent_name=parent_name,
		single_video=single_video,
		folder_name=folder_name,
		template_movie=bot_settings.get("template_movie") or None,
		template_series=bot_settings.get("template_series") or None,
		template_season=bot_settings.get("template_season") or None,
		season_prefix="T" if LANGUAGE.lower() == "es" else "S",
	)


def parse_folder_name(folder_name, parent_name):
	"""Same as parse_name but for a folder inside a torrent (a season folder),
	using the torrent name as context"""
	return suggest_folder_name(
		folder_name,
		parent_name=parent_name,
		template_movie=bot_settings.get("template_movie") or None,
		template_series=bot_settings.get("template_series") or None,
		template_season=bot_settings.get("template_season") or None,
		season_prefix="T" if LANGUAGE.lower() == "es" else "S",
	)


for problem in CONFIG_WARNINGS:
	warning(problem)
for removed in REMOVED_VARIABLES:
	if os.environ.get(removed):
		warning(f"{removed} is no longer used: screens repaint themselves every {DASHBOARD_REFRESH_SECONDS} s "
				f"for {DASHBOARD_REFRESH_DURATION} s, then the update button takes over")

# Initial variable validation
if TELEGRAM_TOKEN is None or TELEGRAM_TOKEN == '':
	error("You need to configure the bot token with the TELEGRAM_TOKEN variable")
	sys.exit(1)
if TELEGRAM_ADMIN is None or TELEGRAM_ADMIN == '':
	error("You need to configure the chatId of the user who will interact with the bot with the TELEGRAM_ADMIN variable")
	sys.exit(1)
if str(ANONYMOUS_USER_ID) in str(TELEGRAM_ADMIN).split(','):
	error("You cannot be anonymous to control the bot. In the variable TELEGRAM_ADMIN you have to put your user id.")
	sys.exit(1)
if TELEGRAM_GROUP is None or TELEGRAM_GROUP == '':
	if len(str(TELEGRAM_ADMIN).split(',')) > 1:
		error("Multiple administrators can only be specified if used in a group (using the TELEGRAM_GROUP variable)")
		sys.exit(1)

try:
	TELEGRAM_THREAD = int(str(TELEGRAM_THREAD).strip()) if str(TELEGRAM_THREAD).strip() else 1
except:
	error(f"The variable TELEGRAM_THREAD is the thread within a supergroup, it is a numeric value. It has been set to {TELEGRAM_THREAD}.")
	sys.exit(1)

ADMIN_IDS = [x.strip() for x in str(TELEGRAM_ADMIN).split(',')]

bot = telebot.TeleBot(TELEGRAM_TOKEN)
# Neither what telebot logs on its own nor an exception nobody caught shows the token
mask_library_log(telebot.logger)
mask_tracebacks()
message_queue = MessageQueue(delay_between_messages=0.3)

# The bot starts even when the manager does not answer yet: exiting made a
# container with restart: always go up and down until it did. Until then
# every call tries to connect first and fails like a call to a manager that
# went away (see LazyClient), and the monitor connects in the background
try:
	client = LazyClient(lambda: create_client(_config_module), client_class(_config_module))
except TorrentClientError as e:  # A TORRENT_CLIENT that does not exist: no point in waiting
	error(str(e))
	sys.exit(1)
try:
	client.connect()
	debug(f"Connected to {client.version}")
except TorrentClientError as e:
	warning(f"{e}. Starting anyway: the bot connects as soon as the torrent client answers")


# ---------------------------------------------------------------------------
# GENERIC HELPERS
# ---------------------------------------------------------------------------

STATUS_EMOJI = {
	TorrentStatus.DOWNLOADING: "📥",
	TorrentStatus.SEEDING: "🌱",
	TorrentStatus.PAUSED: "⏸️",
	TorrentStatus.QUEUED: "⏳",
	TorrentStatus.CHECKING: "🔍",
	TorrentStatus.ERROR: "❌",
}

STATUS_TEXT_KEY = {
	TorrentStatus.DOWNLOADING: "STATUS_DOWNLOADING",
	TorrentStatus.SEEDING: "STATUS_SEEDING",
	TorrentStatus.PAUSED: "STATUS_PAUSED",
	TorrentStatus.QUEUED: "STATUS_QUEUED",
	TorrentStatus.CHECKING: "STATUS_CHECKING",
	TorrentStatus.ERROR: "STATUS_ERROR",
}

FILTER_TO_STATUS = {
	FILTER_DOWNLOADING: TorrentStatus.DOWNLOADING,
	FILTER_SEEDING: TorrentStatus.SEEDING,
	FILTER_PAUSED: TorrentStatus.PAUSED,
	FILTER_QUEUED: TorrentStatus.QUEUED,
	FILTER_CHECKING: TorrentStatus.CHECKING,
	FILTER_ERROR: TorrentStatus.ERROR,
}


def decimal(number):
	"""A number already written, with the decimal separator of the language of
	the bot: every figure shown goes through here, so 0,5 is never next to 0.5.
	Not what goes in a button's callback_data or is read back as a number"""
	return str(number).replace(".", ",") if LANGUAGE.lower() == "es" else str(number)


def sizeof_fmt(num, suffix="B"):
	if num is None or num < 0:
		return "?"
	for unit in ("", "Ki", "Mi", "Gi", "Ti", "Pi", "Ei", "Zi"):
		if abs(num) < 1024.0:
			return decimal(f"{num:3.1f}{unit}{suffix}")
		num /= 1024.0
	return decimal(f"{num:.1f}Yi{suffix}")


def speed_text(kbps):
	"""A speed limit as it is shown: in MB/s from 1000 KB/s up, which is how
	it is thought of. Whether the manager counts 1000 or 1024 KB to the MB,
	the difference is not worth showing 5000 KB/s"""
	kbps = int(kbps)
	if kbps < 1000:
		return f"{kbps} KB/s"
	return decimal(f"{kbps / 1000:.2f}".rstrip("0").rstrip(".")) + " MB/s"


# What may follow a typed speed, and what it is worth in KB/s
SPEED_UNITS = {unit: 1 for unit in ("", "k", "kb", "kbs", "kb/s", "kib", "kib/s")}
SPEED_UNITS.update({unit: 1000 for unit in ("m", "mb", "mbs", "mb/s", "mib", "mib/s", "megas")})


def parse_speed(text):
	"""The KB/s of a typed speed limit: a whole number, or one with its unit
	("5 MB", "1,5 mb/s", "500 kb"). Raises ValueError when it is none: half a
	KB is not a limit, and a number with decimals and no unit could be either"""
	match = re.fullmatch(r"(\d{1,9}(?:[.,]\d{1,3})?)\s*([a-z/]*)", text.strip().lower())
	if not match or match.group(2) not in SPEED_UNITS:
		raise ValueError(text)
	kbps = float(match.group(1).replace(",", ".")) * SPEED_UNITS[match.group(2)]
	if kbps != int(kbps):
		raise ValueError(text)
	return int(kbps)


def format_eta(seconds):
	if seconds is None or seconds < 0:
		return "-"
	if seconds < 60:
		return f"{seconds}s"
	minutes, _ = divmod(seconds, 60)
	hours, minutes = divmod(minutes, 60)
	days, hours = divmod(hours, 24)
	if days > 0:
		return f"{days}d {hours}h"
	if hours > 0:
		return f"{hours}h {minutes}m"
	return f"{minutes}m"


def moment(timestamp, text=None, lasting=False):
	"""A date as how long ago it was or how long until it, which the Telegram
	app keeps counting, or as itself when it is lasting. text is for an app
	that cannot, the date by default"""
	return rich_text.moment(timestamp, text or datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M"), lasting)


def truncate(text, length=MAX_NAME_LENGTH_IN_BUTTON):
	return text if len(text) <= length else text[:length - 1] + "…"


# Extensions kept as such in a name, besides the ones of videos and subtitles
FILE_EXTENSIONS = {"iso", "img", "zip", "rar", "7z", "gz", "xz", "tar", "exe", "dmg", "apk", "jpg", "jpeg", "png", "nfo", "txt", "pdf", "epub", "mobi",
				"cbr", "cbz", "mp3", "flac", "m4a", "m4b", "ogg", "wav", "sfv"}


def spaced_name(name):
	"""A name to be read, with spaces where it has dots: without them a long
	one has nowhere to break and widens its whole table. The ones of a number
	stay (5.1, 24.04.1, 2026.12.01), and so does the one of the extension"""
	known = is_video_file(name) or is_subtitle_file(name) or file_extension(name) in FILE_EXTENSIONS
	stem, extension = (name[:name.rindex(".")], name[name.rindex("."):]) if known else (name, "")
	return name if " " in name else (re.sub(r"(?<!\d)[._]+|[._]+(?!\d{1,2}(?![0-9A-Za-z]))", " ", stem).strip() + extension) or name or "?"


def share_text(share):
	"""How much of something there is, which is not told whole until it is"""
	return f"{100 if share >= 100 else min(int(share), 99)}%"


def truncate_dir(path, length=30):
	return path if len(path) <= length else "…" + path[-(length - 1):]


def build_call(command, *args):
	call = "|".join([command] + [str(a) for a in args])
	# Telegram rejects the whole keyboard with BUTTON_DATA_INVALID over 64 bytes
	size = len(call.encode("utf-8"))
	if size > MAX_CALLBACK_DATA_BYTES:
		warning(f"callback_data too long ({size} bytes), Telegram will reject the keyboard: {call}")
	return call


def opened_by_name(markup, rows, icon, name, figure, call, label=None):
	"""Adds something to a list that is a table: a row opened by its name, with
	a figure, and the same button to the keyboard, for a plain message"""
	rows.append([f"{icon} {rich_text.button(truncate(name), call)}", figure])
	markup.add(InlineKeyboardButton(label or f"{icon} {truncate(name)} ({figure})", callback_data=call))


def pagination_row(page, pages, *base):
	"""Prev/next buttons plus a central one (current page) that asks which page
	to jump to. base is the callback prefix that receives the page as last arg"""
	base_call = build_call(*base)
	prev_call = f"{base_call}|{page - 1}" if page > 0 else build_call("noop")
	next_call = f"{base_call}|{page + 1}" if page < pages - 1 else build_call("noop")
	return [
		InlineKeyboardButton("⬅️", callback_data=prev_call),
		InlineKeyboardButton(f"{page + 1}/{pages}", callback_data=build_call("goto", new_page_context(base_call), page, pages)),
		InlineKeyboardButton("➡️", callback_data=next_call),
	]


def is_authorized(user_id, chat_id):
	if str(user_id) not in ADMIN_IDS:
		return False
	if TELEGRAM_GROUP and str(chat_id) != str(TELEGRAM_GROUP) and str(chat_id) not in ADMIN_IDS:
		return False
	return True


_HTML_TAG = re.compile(r"<(/?)([a-z][a-z0-9-]*)[^>]*>")


def _pending_close_tags(text):
	"""The HTML a cut would leave open, as the closing tags it still needs"""
	stack = []
	for closing, tag in _HTML_TAG.findall(text):
		if tag in ("hr", "copy"):
			continue  # They have nothing to close
		if closing:
			if stack and stack[-1] == tag:
				stack.pop()
		else:
			stack.append(tag)
	return "".join(f"</{tag}>" for tag in reversed(stack))


def clamp_text(text, limit=MAX_MESSAGE_LENGTH):
	"""A torrent or file name long enough to push a screen past the Telegram
	limit would only get the message rejected, and the screen would silently
	stay as it was, so it is cut here instead. The cut prefers a line boundary
	because every line closes its own tags, and whatever is still open at the
	cut is closed so Telegram can parse what is left"""
	if len(text) <= limit:
		return text
	marker = f"\n{get_text('MESSAGE_TRUNCATED')}"
	budget = limit - len(marker)
	cut = text[:budget]
	if "\n" in cut:
		cut = cut[:cut.rindex("\n")]
	closing = ""
	# Making room for the closing tags can uncover another one, and the screens
	# never nest HTML more than a couple of levels deep
	for _ in range(8):
		cut = re.sub(r"<[^>]*$", "", cut)  # Never leave half a tag behind
		closing = _pending_close_tags(cut)
		if len(cut) + len(closing) <= budget:
			break
		cut = cut[:budget - len(closing)]
	warning(f"Message truncated: {len(text)} characters exceed the Telegram limit")
	return cut + closing + marker


def normalize_thread(thread_id):
	"""Telegram addresses the General topic of a forum by omitting the thread,
	so both it (thread 1) and a chat without topics normalize to None"""
	try:
		thread_id = int(thread_id)
	except (TypeError, ValueError):
		return None
	return thread_id if thread_id > 1 else None


def message_thread(message):
	"""The forum topic a message is in, normalized, or None. Outside a forum a
	reply also carries message_thread_id (the id of the message that started
	the reply chain, which every answer to a ForceReply prompt is), and
	sending to it fails with "message thread not found": only a topic message
	(is_topic_message) is really in a topic"""
	if message is None or not getattr(message, "is_topic_message", False):
		return None
	return normalize_thread(getattr(message, "message_thread_id", None))


# Widths inside a message bubble on a phone, in points: what a row of buttons
# has, the gap between two, what a button loses on its sides, and a letter
ROW_WIDTH, BUTTON_GAP, BUTTON_PADDING, LETTER_WIDTH = 285, 6, 12, 6.8


# Colors only where they say something: red deletes, green confirms or marks
# what is chosen or on, blue is what the bot worked out by itself (the ones with
# the wand, the folder of a series), and the rest have none
STYLE_DELETE, STYLE_ON, STYLE_SUGGESTED = "danger", "success", "primary"


def option_button(text, chosen, call):
	"""One of several to choose from, or a switch: green when it is the one in
	force or it is on"""
	return InlineKeyboardButton(text, callback_data=call, style=STYLE_ON if chosen else None)


def label_width(text):
	"""Roughly how wide a button text is, in letters"""
	return sum(0 if char in "\ufe0f\u200d" else 0.5 if char == " " else 2.7 if ord(char) >= 0x2190 else 1 for char in text)


def fit_row(row):
	"""A row of buttons as the rows it takes for no text to be cut: the
	buttons of a row are all as wide, and they are narrower inside a message"""
	room = ((ROW_WIDTH - BUTTON_GAP * (len(row) - 1)) / len(row) - BUTTON_PADDING) / LETTER_WIDTH
	if len(row) == 1 or max(label_width(button.text) for button in row) <= room:
		return [row]
	half = len(row) // 2
	return fit_row(row[:half]) + fit_row(row[half:])


def rich_message(text, markup=None):
	"""A screen as a rich message: the text (see rich_text) and its buttons
	under it, inside the message"""
	parts = [rich_text.to_rich(text)]
	# The ones the text already has are not under it too
	inside = rich_text.button_data(text)
	rows = [[button for button in row if button.callback_data not in inside] for row in (markup.keyboard if markup else [])]
	for row in (fitted for row in rows if row for fitted in fit_row(row)):
		parts.append("<tg-button-row>")
		for button in row:
			if button.callback_data == "noop":
				# The arrow of a list that leads nowhere is seen as such
				parts.append(f'<tg-button type="disabled">{html.escape(button.text)}</tg-button>')
				continue
			style = f' style="{button.style}"' if button.style else ""
			parts.append(f'<tg-button type="callback_data"{style} data="{html.escape(button.callback_data)}">{html.escape(button.text)}</tg-button>')
		parts.append("</tg-button-row>")
	return InputRichMessage(html="".join(parts))


def message_keyboard(message):
	"""The buttons a message of the bot has, inside or under it, to keep the
	ones that still stand when another is pressed. None when it has none"""
	rich = (getattr(message, "json", None) or {}).get("rich_message")
	if not rich:
		return getattr(message, "reply_markup", None)
	rows = [[InlineKeyboardButton(html.unescape(rich_text.without_tags(rich_text.inline_html(button.get("text") or ""))), callback_data=button["callback_data"], style=button.get("style"))
			for button in block["buttons"] if button.get("callback_data")]
			for block in rich.get("blocks") or [] if block.get("type") == "buttons"]
	return InlineKeyboardMarkup(keyboard=rows) if any(rows) else None


def only_buttons(markup, commands):
	"""The rows of a keyboard whose buttons are of those commands, None when there is none"""
	rows = [row for row in getattr(markup, "keyboard", None) or [] if row and (row[0].callback_data or "").split("|")[0] in commands]
	return InlineKeyboardMarkup(keyboard=rows) if rows else None


def goes_inside(markup):
	"""Whether the buttons go inside the message. Not the ones of a question
	that forces the reply: that only exists for a keyboard under it"""
	return isinstance(markup, InlineKeyboardMarkup) and any(markup.keyboard) and not markup.force_reply


def goes_rich(text, markup):
	"""Whether a message is sent as a rich one: for its buttons, or for what
	only a rich message can show. Not a question that forces the reply"""
	return goes_inside(markup) or (not getattr(markup, "force_reply", None) and rich_text.has_blocks(text))


def is_message_gone(e):
	"""The message to edit was deleted, or Telegram does not let it change"""
	return "message to edit not found" in str(e) or "message can't be edited" in str(e)


def is_rich_refused(e):
	"""Telegram answered that it does not take the message as a rich one, so
	it is worth sending it plain. Not when the plain one would fail as well"""
	return (isinstance(e, ApiTelegramException) and e.error_code == 400
			and not is_message_gone(e) and "message is not modified" not in str(e))


def deliver_rich(rich, plain):
	"""rich(), or plain() when Telegram refuses it: the same screen with its
	buttons under it, so nobody is left without them"""
	try:
		return rich()
	except Exception as e:
		if not is_rich_refused(e):
			raise
		warning(f"Telegram refused a rich message, sending it plain: {describe_error(e)}")
		return plain()


def send_message(chat_id, text, reply_markup=None, thread_id=None):
	text, reply_markup = without_closed_question(text, reply_markup)
	where = {}
	thread_id = normalize_thread(thread_id)
	if thread_id:
		where["message_thread_id"] = thread_id

	def plain():
		return bot.send_message(chat_id, clamp_text(rich_text.to_plain(text)), parse_mode="HTML", reply_markup=reply_markup, disable_web_page_preview=True, **where)

	def send():
		if not goes_rich(text, reply_markup):
			return plain()
		return deliver_rich(lambda: bot.send_rich_message(chat_id, rich_message(clamp_text(text, MAX_RICH_LENGTH), reply_markup), **where), plain)

	sent = message_queue.enqueue_and_wait(send)
	if sent:
		remember_add_question(chat_id, sent.message_id, text, reply_markup)
	return sent


EDIT_ATTEMPTS = 3


def _edit(chat_id, message_id, text, reply_markup, retry=True):
	"""(what Telegram answered, whether the message certainly does not show
	it). Editing twice does no harm, so it is tried again when Telegram asks
	to wait or was not reached"""
	if holds_question(chat_id, message_id):
		# A screen that took long to build, for a tap from before the question
		debug(f"Message {message_id} holds a question now, not painted over")
		return None, False
	text, reply_markup = without_closed_question(text, reply_markup)

	def plain():
		return bot.edit_message_text(clamp_text(rich_text.to_plain(text)), chat_id, message_id, parse_mode="HTML", reply_markup=reply_markup, disable_web_page_preview=True)

	def edit():
		if not goes_rich(text, reply_markup):
			return plain()
		return deliver_rich(lambda: bot.edit_message_text(chat_id=chat_id, message_id=message_id,
														rich_message=rich_message(clamp_text(text, MAX_RICH_LENGTH), reply_markup)), plain)

	for attempt in range(1, EDIT_ATTEMPTS + 1):
		try:
			answered = edit()
			remember_add_question(chat_id, message_id, text, reply_markup)
			return answered, False
		except Exception as e:
			if "message is not modified" in str(e):
				return None, False
			wait = retry_after(e) if retry_after(e) is not None else attempt if not_delivered(e) else None
			if retry and wait is not None and attempt < EDIT_ATTEMPTS:
				time.sleep(wait)
				continue
			warning(f"Cannot edit message {message_id}: {describe_error(e)}")
			# A read that timed out may have been painted: that one is not known
			return None, is_message_gone(e) or isinstance(e, ApiTelegramException) or not_delivered(e)


def edit_message(chat_id, message_id, text, reply_markup=None, retry=True):
	return _edit(chat_id, message_id, text, reply_markup, retry)[0]


def show_screen(chat_id, message_id, text, reply_markup=None, thread_id=None):
	"""Paints a screen over message_id, or as a new message when there is none
	or it cannot be painted there. Returns the id of the message that shows
	it, None if none"""
	if message_id and not _edit(chat_id, message_id, text, reply_markup)[1]:
		return message_id
	sent = send_message(chat_id, text, reply_markup=reply_markup, thread_id=thread_id)
	return sent.message_id if sent else None


def message_text_html(message):
	"""The HTML of the text of a message of the bot, rich or not and without
	its buttons, to update it. None when Telegram does not give it"""
	rich = (getattr(message, "json", None) or {}).get("rich_message")
	if not rich:
		return getattr(message, "html_text", None)
	return rich_text.from_blocks(rich.get("blocks") or []) or None


def send_notice(chat_id, text, thread_id=None):
	"""A message with nothing to press that goes away by itself: what was
	just done, told without leaving anything behind to close"""
	sent = send_message(chat_id, text, thread_id=thread_id)
	if sent:
		timer = threading.Timer(NOTICE_SECONDS, delete_message, (chat_id, sent.message_id))
		timer.daemon = True
		timer.start()
	return sent


def delete_message(chat_id, message_id):
	"""Returns whether the message is gone. Telegram refuses to delete a
	message older than 48 hours"""
	try:
		bot.delete_message(chat_id, message_id)
		return True
	except Exception:
		return False


def remove_markup(chat_id, message_id, message_html=None):
	"""Takes the buttons away from a message. A second tap on a button that
	already did it gets "message is not modified" from Telegram, which must
	not be painted over the message as an error. The buttons inside a rich
	message are part of it: it is painted again with only its text (message_html)"""
	if message_html:
		edit_message(chat_id, message_id, message_html)
		return
	try:
		bot.edit_message_reply_markup(chat_id, message_id, reply_markup=None)
	except Exception as e:
		if "message is not modified" not in str(e):
			warning(f"Cannot remove the buttons of message {message_id}: {e}")


def notify(text, chat_id=None, thread_id=None, reply_markup=None):
	"""Sends a bot-initiated notification. A conversation that originated it
	takes precedence, so the answer lands in the topic where it was asked;
	otherwise it goes to the configured destination: the group (and its
	TELEGRAM_THREAD) if set, or the first admin. Returns the message sent,
	None when it could not be sent"""
	if chat_id is not None:
		return send_message(chat_id, text, reply_markup=reply_markup, thread_id=thread_id)
	target = TELEGRAM_GROUP if TELEGRAM_GROUP else ADMIN_IDS[0]
	return send_message(target, text, reply_markup=reply_markup, thread_id=TELEGRAM_THREAD)


# ---------------------------------------------------------------------------
# IN-MEMORY CONTEXTS
# ---------------------------------------------------------------------------

_contexts_lock = threading.Lock()

# Search contexts: short id -> {"query": str, "ts": float}
search_contexts = {}

# Tracker filter contexts: short id -> {"tracker": str, "ts": float}
tracker_contexts = {}

# Category filter contexts: short id -> {"category": str, "ts": float}
category_contexts = {}

# Pending torrents waiting for a download dir: id -> {"magnet"/"data", "name", "ts"}
pending_torrents = {}
# Pending ids whose add is under way (the folder was chosen)
_adding = set()

# Navigation contexts: short id -> {"torrent_id", "filter_key", "page", "ts"}
nav_contexts = {}

# Pagination contexts: short id -> {"base": callback prefix, "ts": float}
page_contexts = {}

# Pending text inputs: (chat_id, user_id) -> {"action": str, "ts": float, "thread": int|None, ...}
pending_inputs = {}

# What a confirmation was shown about, so pressing it acts on exactly that
# (the torrents a mass action counted, the ones a replace listed): short id
# -> {"ts": float, ...}. The id starts with a letter of its own kind
action_contexts = {}

# Folder pickers open in a chat: short id -> {"title", "choose", "pages"..., "ts"}
# (see open_dir_picker)
dir_pickers = {}

# Folders and categories behind the short ids of their buttons. The id is a
# hash of the name, so it is the same in every run: buttons outlive restarts
_dir_by_id = {}
_cat_by_id = {}

# Live screens (the dashboard, a list, a torrent, files) repainting themselves.
# live_views: (chat_id, thread_id) -> {"message_id": int, "generation": int},
# the one live screen of each chat or topic, so Telegram never gets more edits
# than one. live_messages: (chat_id, message_id) -> generation of the refresher
# painting that message; a button pressed on it bumps it, which stops that
# refresher wherever it was registered
live_views = {}
live_messages = {}
_live_generation = [0]
_live_views_lock = threading.Lock()


def _stable_id(text):
	"""Short id of a folder or a category for callback_data, the same in every
	run. Handing them out in order of appearance made an old button point at
	another folder after a restart, and move the data there"""
	return hashlib.sha1(text.encode("utf-8")).hexdigest()[:8]


DIR_IDS_FILE = os.path.join(_config_module.CONFIG_PATH, "dir_ids.json")
_dir_ids_loaded = [False]


def _load_dir_ids():
	"""Folders that had a button before a restart. Some exist nowhere else
	yet (the folder of a new season, offered before anything is in it)"""
	if _dir_ids_loaded[0]:
		return
	_dir_ids_loaded[0] = True
	try:
		with open(DIR_IDS_FILE, "r", encoding="utf-8") as file:
			stored = json.load(file)
		for path in stored if isinstance(stored, list) else []:
			if isinstance(path, str):
				_dir_by_id.setdefault(_stable_id(path), path)
	except FileNotFoundError:
		pass
	except Exception as e:
		warning(f"Cannot read {DIR_IDS_FILE}: {e}")


def _save_dir_ids():
	try:
		os.makedirs(_config_module.CONFIG_PATH, exist_ok=True)
		tmp_file = DIR_IDS_FILE + ".tmp"
		with open(tmp_file, "w", encoding="utf-8") as file:
			json.dump(list(_dir_by_id.values())[-MAX_REMEMBERED_DIRS:], file)
		os.replace(tmp_file, DIR_IDS_FILE)
	except Exception as e:
		warning(f"Cannot write {DIR_IDS_FILE}: {e}")


def get_dir_id(path):
	dir_id = _stable_id(path)
	with _contexts_lock:
		_load_dir_ids()
		if _dir_by_id.get(dir_id) != path:
			_dir_by_id[dir_id] = path
			_save_dir_ids()
	return dir_id


def get_dir_by_id(dir_id):
	"""The folder of a button, None when unknown. The folders that had a
	button are remembered across restarts, and a miss also learns the
	known folders again"""
	with _contexts_lock:
		_load_dir_ids()
		found = _dir_by_id.get(dir_id)
	if found is None:
		for directory in get_known_dirs():
			get_dir_id(directory)
		with _contexts_lock:
			found = _dir_by_id.get(dir_id)
	return found


def get_cat_id(category):
	cat_id = _stable_id(category)
	with _contexts_lock:
		_cat_by_id[cat_id] = category
	return cat_id


def get_cat_by_id(cat_id):
	with _contexts_lock:
		found = _cat_by_id.get(cat_id)
	if found is None:
		for name in [""] + [name for name, _ in get_known_categories()]:
			get_cat_id(name)
		with _contexts_lock:
			found = _cat_by_id.get(cat_id)
	return found


def new_action_context(kind, **data):
	"""Short id (kind + 6 hex) for what a confirmation is about"""
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in action_contexts.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del action_contexts[key]
		ctx_id = f"{kind}{uuid.uuid4().hex[:6]}"
		action_contexts[ctx_id] = dict(data, ts=now)
		return ctx_id


def get_action_context(ctx_id, kind):
	"""The data of an action context of that kind, or None when it expired, the
	bot restarted, or ctx_id is something else (a button from an older version)"""
	if not ctx_id or not ctx_id.startswith(kind):
		return None
	with _contexts_lock:
		ctx = action_contexts.get(ctx_id)
		if ctx is None or time.time() - ctx["ts"] > SEARCH_CONTEXT_TTL:
			return None
		return dict(ctx)


def new_search_context(query):
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in search_contexts.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del search_contexts[key]
		ctx_id = uuid.uuid4().hex[:6]
		search_contexts[ctx_id] = {"query": query, "ts": now}
		return ctx_id


def get_search_query(ctx_id):
	with _contexts_lock:
		ctx = search_contexts.get(ctx_id)
		if ctx:
			ctx["ts"] = time.time()
			return ctx["query"]
		return None


def new_tracker_context(tracker):
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in tracker_contexts.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del tracker_contexts[key]
		ctx_id = uuid.uuid4().hex[:6]
		tracker_contexts[ctx_id] = {"tracker": tracker, "ts": now}
		return ctx_id


def new_category_context(category):
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in category_contexts.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del category_contexts[key]
		ctx_id = uuid.uuid4().hex[:6]
		category_contexts[ctx_id] = {"category": category, "ts": now}
		return ctx_id


def get_category_filter(ctx_id):
	with _contexts_lock:
		ctx = category_contexts.get(ctx_id)
		if ctx:
			ctx["ts"] = time.time()
			return ctx["category"]
		return None


def get_tracker_filter(ctx_id):
	with _contexts_lock:
		ctx = tracker_contexts.get(ctx_id)
		if ctx:
			ctx["ts"] = time.time()
			return ctx["tracker"]
		return None


def new_nav_context(torrent_id, filter_key, page):
	"""Short id for the (torrent, filter, page) triplet: the files and move
	screens need extra args too and everything must fit in callback_data"""
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in nav_contexts.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del nav_contexts[key]
		for ctx_id, ctx in nav_contexts.items():
			if ctx["torrent_id"] == torrent_id and ctx["filter_key"] == filter_key and ctx["page"] == str(page):
				ctx["ts"] = now
				return ctx_id
		ctx_id = uuid.uuid4().hex[:6]
		nav_contexts[ctx_id] = {"torrent_id": torrent_id, "filter_key": filter_key, "page": str(page), "ts": now}
		return ctx_id


def get_nav_context(ctx_id):
	with _contexts_lock:
		ctx = nav_contexts.get(ctx_id)
		if ctx:
			ctx["ts"] = time.time()
			return ctx["torrent_id"], ctx["filter_key"], ctx["page"]
		return None


def new_page_context(base):
	"""Short id for the callback prefix of a paginated view, so the jump to
	page button always fits in callback_data"""
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in page_contexts.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del page_contexts[key]
		for ctx_id, ctx in page_contexts.items():
			if ctx["base"] == base:
				ctx["ts"] = now
				return ctx_id
		ctx_id = uuid.uuid4().hex[:6]
		page_contexts[ctx_id] = {"base": base, "ts": now}
		return ctx_id


def get_page_context(ctx_id):
	with _contexts_lock:
		ctx = page_contexts.get(ctx_id)
		if ctx:
			ctx["ts"] = time.time()
			return ctx["base"]
		return None


def new_pending_torrent(name, magnet=None, data=None):
	with _contexts_lock:
		now = time.time()
		for key in [k for k, v in pending_torrents.items() if now - v["ts"] > SEARCH_CONTEXT_TTL]:
			del pending_torrents[key]
		pending_id = uuid.uuid4().hex[:8]
		pending_torrents[pending_id] = {"name": name, "magnet": magnet, "data": data, "ts": now}
		return pending_id


def get_pending_torrent(pending_id):
	with _contexts_lock:
		return pending_torrents.get(pending_id)


def pop_pending_torrent(pending_id):
	with _contexts_lock:
		return pending_torrents.pop(pending_id, None)


# ---------------------------------------------------------------------------
# FILTER RESOLUTION
# ---------------------------------------------------------------------------

class ExpiredContext(Exception):
	"""What a screen points at is gone. screen is (text, markup) to show in its
	place, None for the generic expired search one"""

	def __init__(self, screen=None):
		super().__init__()
		self.screen = screen


def is_known_filter(filter_key):
	return filter_key in (FILTER_ALL, FILTER_COMPLETED, FILTER_UPLOADING, FILTER_DOWNLOADING_NOW) or filter_key in FILTER_TO_STATUS


def get_filter_label(filter_key):
	if not is_known_filter(filter_key) and filter_key.startswith("q"):
		query = get_search_query(filter_key[1:])
		if query is None:
			raise ExpiredContext()
		return get_text("SEARCH_RESULTS_TITLE", html.escape(query))
	if not is_known_filter(filter_key) and filter_key.startswith("t"):
		tracker = get_tracker_filter(filter_key[1:])
		if tracker is None:
			raise ExpiredContext()
		return get_text("TRACKER_RESULTS_TITLE", html.escape(tracker))
	if not is_known_filter(filter_key) and filter_key.startswith("c"):
		category = get_category_filter(filter_key[1:])
		if category is None:
			raise ExpiredContext()
		return get_text("CATEGORY_RESULTS_TITLE", html.escape(category or get_text("CATEGORY_NONE")))
	if filter_key == FILTER_ALL:
		return get_text("STATUS_ALL")
	if filter_key == FILTER_COMPLETED:
		return get_text("STATUS_COMPLETED")
	if filter_key == FILTER_UPLOADING:
		return f"🔼 {get_text('STATUS_UPLOADING')}"
	if filter_key == FILTER_DOWNLOADING_NOW:
		return f"🔽 {get_text('STATUS_DOWNLOADING_NOW')}"
	status = FILTER_TO_STATUS.get(filter_key)
	emoji = STATUS_EMOJI.get(status, "")
	return f"{emoji} {get_text(STATUS_TEXT_KEY[status])}" if status else get_text("STATUS_ALL")


def get_filtered_torrents(filter_key):
	"""Returns the list of TorrentInfo matching a filter key.
	Raises ExpiredContext if it points to an expired search or tracker filter"""
	if not is_known_filter(filter_key) and filter_key.startswith("q"):
		query = get_search_query(filter_key[1:])
		if query is None:
			raise ExpiredContext()
		return client.get_torrents(query=query)
	if not is_known_filter(filter_key) and filter_key.startswith("t"):
		tracker = get_tracker_filter(filter_key[1:])
		if tracker is None:
			raise ExpiredContext()
		return [t for t in client.get_torrents() if tracker in t.trackers]
	if not is_known_filter(filter_key) and filter_key.startswith("c"):
		# An empty category is a real filter: the torrents with no category at all
		category = get_category_filter(filter_key[1:])
		if category is None:
			raise ExpiredContext()
		return [t for t in client.get_torrents() if t.category == category]
	if filter_key == FILTER_ALL:
		return client.get_torrents()
	if filter_key == FILTER_COMPLETED:
		return [t for t in client.get_torrents() if t.is_finished]
	if filter_key == FILTER_UPLOADING:
		return [t for t in client.get_torrents() if t.upload_rate > 0]
	if filter_key == FILTER_DOWNLOADING_NOW:
		return [t for t in client.get_torrents() if t.download_rate > 0]
	status = FILTER_TO_STATUS.get(filter_key)
	if status is None:
		return client.get_torrents()
	return client.get_torrents(status=status)


# ---------------------------------------------------------------------------
# DASHBOARD
# ---------------------------------------------------------------------------

def transfer_stats_table(periods):
	"""Table of the dashboard with what the manager has transferred, a row per
	period: (title, downloaded, uploaded). A period the manager does not
	report is left out. Values below 0 are unknown"""
	return rich_text.table(
		[[get_text(title), sizeof_fmt(down), sizeof_fmt(up), decimal(f"{up / down:.2f}") if down > 0 and up >= 0 else "-"]
			for title, down, up in periods if down >= 0 or up >= 0],
		header=["", get_text("DASHBOARD_STATS_DOWN"), get_text("DASHBOARD_STATS_UP"), get_text("DASHBOARD_STATS_RATIO")])


def build_dashboard(refreshing):
	summary = client.get_summary()
	counts = summary.counts

	# How many there are of each kind is on the buttons, and only there
	lines = [get_text("DASHBOARD_TITLE", summary.total)]
	lines.append(get_text("DASHBOARD_SPEEDS", sizeof_fmt(summary.download_rate), sizeof_fmt(summary.upload_rate)))
	if summary.free_space >= 0:
		lines.append(get_text("DASHBOARD_FREE_SPACE", sizeof_fmt(summary.free_space)))
	if summary.alt_speed_enabled:
		lines.append(get_text("DASHBOARD_TURTLE_ON"))
	lines += ["", transfer_stats_table([
		("DASHBOARD_STATS_SESSION", summary.session_downloaded, summary.session_uploaded),
		("DASHBOARD_STATS_TOTAL", summary.total_downloaded, summary.total_uploaded),
	]), ""]
	lines.append(live_footer(refreshing))

	markup = InlineKeyboardMarkup(row_width=2)
	filter_buttons = [
		InlineKeyboardButton(f"📋 {get_text('STATUS_ALL')} ({summary.total})", callback_data=build_call("list", FILTER_ALL, 0)),
		InlineKeyboardButton(f"✅ {get_text('STATUS_COMPLETED')} ({summary.completed})", callback_data=build_call("list", FILTER_COMPLETED, 0)),
		InlineKeyboardButton(f"📥 {get_text('STATUS_DOWNLOADING')} ({counts.get(TorrentStatus.DOWNLOADING, 0)})", callback_data=build_call("list", FILTER_DOWNLOADING, 0)),
		InlineKeyboardButton(f"🔽 {get_text('STATUS_DOWNLOADING_NOW')} ({summary.downloading})", callback_data=build_call("list", FILTER_DOWNLOADING_NOW, 0)),
		InlineKeyboardButton(f"🌱 {get_text('STATUS_SEEDING')} ({counts.get(TorrentStatus.SEEDING, 0)})", callback_data=build_call("list", FILTER_SEEDING, 0)),
		InlineKeyboardButton(f"🔼 {get_text('STATUS_UPLOADING')} ({summary.uploading})", callback_data=build_call("list", FILTER_UPLOADING, 0)),
		InlineKeyboardButton(f"⏸️ {get_text('STATUS_PAUSED')} ({counts.get(TorrentStatus.PAUSED, 0)})", callback_data=build_call("list", FILTER_PAUSED, 0)),
		InlineKeyboardButton(f"⏳ {get_text('STATUS_QUEUED')} ({counts.get(TorrentStatus.QUEUED, 0)})", callback_data=build_call("list", FILTER_QUEUED, 0)),
		InlineKeyboardButton(f"🔍 {get_text('STATUS_CHECKING')} ({counts.get(TorrentStatus.CHECKING, 0)})", callback_data=build_call("list", FILTER_CHECKING, 0)),
		InlineKeyboardButton(f"❌ {get_text('STATUS_ERROR')} ({counts.get(TorrentStatus.ERROR, 0)})", callback_data=build_call("list", FILTER_ERROR, 0)),
	]
	markup.add(*filter_buttons)
	markup.add(
		InlineKeyboardButton(get_text("BUTTON_SEARCH"), callback_data=build_call("search")),
		InlineKeyboardButton(get_text("BUTTON_TRACKERS"), callback_data=build_call("trackers")),
	)
	if client.supports_categories:
		markup.add(InlineKeyboardButton(get_text("BUTTON_CATEGORIES"), callback_data=build_call("categories")))
	markup.add(InlineKeyboardButton(get_text("BUTTON_SETTINGS"), callback_data=build_call("settings")))
	bottom = []
	if not refreshing:
		bottom.append(InlineKeyboardButton(get_text("BUTTON_UPDATE"), callback_data=build_call("refreshDashboard")))
	bottom.append(InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")))
	markup.add(*bottom)

	return "\n".join(lines), markup


def show_dashboard(chat_id, message_id=None, thread_id=None):
	"""Sends (or edits) the dashboard and starts the auto-refresh cycle"""
	try:
		text, markup = build_dashboard(refreshing=True)
	except TorrentClientError as e:
		text = client_error_text(e)
		show_screen(chat_id, message_id, text, thread_id=thread_id)
		return

	message_id = show_screen(chat_id, message_id, text, markup, thread_id=thread_id)
	if not message_id:
		return
	start_live_view(chat_id, message_id, thread_id, build_dashboard, build_call("refreshDashboard"))


# ---------------------------------------------------------------------------
# LIVE SCREENS
# ---------------------------------------------------------------------------

def live_footer(refreshing):
	if refreshing:
		return get_text("DASHBOARD_AUTOUPDATING")
	return get_text("DASHBOARD_LAST_UPDATE", moment(time.time(), datetime.now().strftime("%H:%M:%S")))


def live_buttons(refreshing, refresh_call, *buttons):
	"""Bottom row of a live screen: the update button only shows up once it has
	stopped repainting itself, on the left of the rest"""
	if refreshing:
		return list(buttons)
	return [InlineKeyboardButton(get_text("BUTTON_UPDATE"), callback_data=refresh_call)] + list(buttons)


def _live_status(key, chat_id, message_id, generation):
	"""live, stopped (a button of this message was pressed, or a newer
	refresher took the message over) or replaced (another message became the
	live screen of the chat or topic)"""
	if live_messages.get((chat_id, message_id)) != generation:
		return "stopped"
	state = live_views.get(key)
	if state and state["message_id"] != message_id:
		return "replaced"
	return "live"


def client_error_text(error):
	"""What a failure of the torrent manager says: a refusal is not a
	connection problem, and a manager that has to be restarted says so"""
	if isinstance(error, RestartRequiredError):
		return get_text("MANAGER_RESTART_REQUIRED", html.escape(str(error)))
	if isinstance(error, PermanentTorrentError):
		return get_text("ACTION_REFUSED", html.escape(str(error)))
	return get_text("CONNECTION_ERROR", html.escape(str(error)))


def live_error_screen(error, refresh_call=None):
	"""What a live screen shows when the last repaint cannot be built: the
	error and the button to try again, instead of being left saying it
	updates itself"""
	if isinstance(error, TorrentClientError):
		text = client_error_text(error)
	else:
		text = get_text("ERROR_GENERIC", html.escape(str(error)))
	markup = InlineKeyboardMarkup()
	row = [InlineKeyboardButton(get_text("BUTTON_UPDATE"), callback_data=refresh_call)] if refresh_call else []
	row.append(InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")))
	markup.row(*row)
	return text, markup


def _live_refresher(chat_id, thread_id, message_id, generation, build, refresh_call=None):
	key = (chat_id, thread_id)
	last = None

	def paint(refreshing):
		"""Builds outside the lock (the client can be slow) but edits inside it,
		so a button pressed meanwhile can never be painted over with this screen.
		Returns False when the screen is no longer live"""
		nonlocal last
		gone = False
		try:
			text, markup = build(refreshing=refreshing)
		except ExpiredContext as e:
			# What the screen showed is gone: it says so, instead of being
			# left behind still saying it updates itself
			text, markup = e.screen or (get_text("SEARCH_EXPIRED"), back_close_markup())
			gone = True
		except Exception as e:
			warning(f"Live screen refresh failed: {e}")
			if refreshing:
				return True
			text, markup = live_error_screen(e, refresh_call)
		with _live_views_lock:
			status = _live_status(key, chat_id, message_id, generation)
			if status == "stopped" or (refreshing and status == "replaced"):
				return False
			# An identical screen is not sent: it is a wasted call to Telegram
			current = (text, markup.to_json() if markup else None)
			if current != last:
				edit_message(chat_id, message_id, text, markup, retry=False)
				last = current
		return not gone

	try:
		iterations = max(1, DASHBOARD_REFRESH_DURATION // DASHBOARD_REFRESH_SECONDS)
		for _ in range(iterations):
			time.sleep(DASHBOARD_REFRESH_SECONDS)
			with _live_views_lock:
				status = _live_status(key, chat_id, message_id, generation)
			if status == "stopped":
				return
			# A screen left behind by a newer one stops right away, with its update button
			if status == "replaced" or not paint(refreshing=True):
				break
		with _live_views_lock:
			if _live_status(key, chat_id, message_id, generation) == "stopped":
				return
		paint(refreshing=False)
	finally:
		with _live_views_lock:
			if live_messages.get((chat_id, message_id)) in (generation, None):
				live_messages.pop((chat_id, message_id), None)


def start_live_view(chat_id, message_id, thread_id, build, refresh_call=None):
	"""Starts repainting a screen already painted with build(refreshing=True).
	It becomes the live screen of its chat or topic, replacing the previous
	one. refresh_call repaints it by hand, offered if the last repaint fails"""
	if holds_question(chat_id, message_id):
		return  # Not painted either, see _edit
	key = (chat_id, normalize_thread(thread_id))
	with _live_views_lock:
		_live_generation[0] += 1
		generation = _live_generation[0]
		live_views[key] = {"message_id": message_id, "generation": generation}
		live_messages[(chat_id, message_id)] = generation
	threading.Thread(target=_live_refresher, args=(chat_id, key[1], message_id, generation, build, refresh_call), daemon=True).start()


def stop_live_view(chat_id, message_id, thread_id=None):
	"""Stops the refresher of that message, whatever chat or topic it was
	registered under and whether or not a newer screen replaced it: a button
	pressed on a message means what it shows is about to change"""
	with _live_views_lock:
		if (chat_id, message_id) in live_messages:
			live_messages[(chat_id, message_id)] = None


# ---------------------------------------------------------------------------
# TORRENT LIST
# ---------------------------------------------------------------------------

def list_tracker(filter_key):
	"""The tracker of a tracker filter, None for any other filter or an expired one"""
	if is_known_filter(filter_key) or not filter_key.startswith("t"):
		return None
	return get_tracker_filter(filter_key[1:])


# Orders of the torrent lists: (callback code, value of a torrent, natural
# order is the highest first). A value of None is unknown and always goes last
LIST_SORTS = {
	"added": ("a", lambda t: t.added_date, True),
	"name": ("n", lambda t: (t.name or "").casefold(), False),
	"size": ("s", lambda t: t.total_size or 0, True),
	"progress": ("p", lambda t: t.progress, True),
	"ratio": ("r", lambda t: t.ratio, True),
	"speed": ("v", lambda t: (t.download_rate or 0) + (t.upload_rate or 0), True),
	"activity": ("t", lambda t: t.last_activity, True),
}
LIST_SORT_BY_CODE = {code: key for key, (code, _, _) in LIST_SORTS.items()}


def available_sorts():
	"""The orders the torrent manager can give, the last activity is not in every listing"""
	return [key for key in LIST_SORTS if key != "activity" or client.reports_last_activity]


def current_sort():
	key = bot_settings.get("list_sort")
	if key not in available_sorts():
		key = "added"
	return key, bool(bot_settings.get("list_sort_reverse"))


def sort_label(key, reverse, short=False):
	"""The short one fits in half a row, next to the actions button of the list"""
	return get_text(f"SORT_{key.upper()}{'_REVERSE' if reverse else ''}{'_SHORT' if short else ''}")


def sort_torrents(torrents):
	"""Torrents in the order chosen for the lists. Ties keep the order of the
	manager's listing, the newest first"""
	key, reverse = current_sort()
	_, value, highest_first = LIST_SORTS[key]
	known = [t for t in torrents if value(t) is not None]
	unknown = [t for t in torrents if value(t) is None]
	return sorted(known, key=value, reverse=highest_first != reverse) + unknown


def build_sort_menu(filter_key):
	key, reverse = current_sort()
	text = get_text("SORT_TITLE", sort_label(key, reverse))
	markup = InlineKeyboardMarkup(row_width=2)
	markup.add(*[option_button(sort_label(option, reverse if option == key else False, short=True), option == key,
							build_call("sortSet", filter_key, LIST_SORTS[option][0]))
				for option in available_sorts()])
	markup.row(InlineKeyboardButton(get_text("BUTTON_SORT_REVERSE"), callback_data=build_call("sortSet", filter_key, "x")))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("list", filter_key, 0)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return text, markup


def set_sort(code):
	"""Applies a button of the sort menu: an order, or turning the current one around"""
	key, reverse = current_sort()
	if code == "x":
		bot_settings.set("list_sort_reverse", not reverse)
		return
	chosen = LIST_SORT_BY_CODE.get(code)
	if chosen in available_sorts() and chosen != key:
		bot_settings.set("list_sort", chosen)
		bot_settings.set("list_sort_reverse", False)


def build_list(filter_key, page, refreshing=False, order=None):
	"""order is {torrent id: position} shared by the paints of one live list:
	the first one fills it and the rest keep the torrents in those places (new
	ones go last), so a list sorted by speed or activity does not reshuffle
	every two seconds under the finger about to tap one"""
	torrents = sort_torrents(get_filtered_torrents(filter_key))
	if order is not None:
		if order:
			torrents.sort(key=lambda t: order.get(t.id, len(order)))
		else:
			order.update({t.id: position for position, t in enumerate(torrents)})
	total = len(torrents)
	pages = max(1, math.ceil(total / TORRENTS_PER_PAGE))
	page = max(0, min(int(page), pages - 1))
	label = get_filter_label(filter_key)

	text = get_text("LIST_TITLE", label, total, page + 1, pages)
	if total > 0:
		text += "\n" + get_text("LIST_SIZE", sizeof_fmt(sum(t.total_size or 0 for t in torrents)))
	if total == 0:
		text += f"\n\n{get_text('LIST_EMPTY')}"

	# Each torrent is a row of a table, opened by its name. The same buttons go
	# in the keyboard, which is where a plain message has them
	markup = InlineKeyboardMarkup(row_width=1)
	rows = []
	start = page * TORRENTS_PER_PAGE
	for torrent in torrents[start:start + TORRENTS_PER_PAGE]:
		emoji = STATUS_EMOJI.get(torrent.status, "")
		call = build_call("info", torrent.id, filter_key, page)
		rows.append([f"{emoji} {rich_text.button(truncate(spaced_name(torrent.name)), call)}", share_text(100 if torrent.is_finished else torrent.progress),
					sizeof_fmt(torrent.total_size) if torrent.total_size else "-"])
		progress = "" if torrent.is_finished else f" {torrent.progress:.0f}%"
		markup.add(InlineKeyboardButton(f"{emoji}{progress} {truncate(torrent.name)}", callback_data=call))
	text += f"\n{rich_text.table(rows, figures=True)}\n{live_footer(refreshing)}"

	if pages > 1:
		markup.row(*pagination_row(page, pages, "list", filter_key))

	# What acts on every torrent of the list waits in a menu of its own: it is
	# seldom used and would otherwise take three rows of every list
	tools = []
	if total > 1:
		tools.append(InlineKeyboardButton(get_text("BUTTON_SORT", sort_label(*current_sort(), short=True)), callback_data=build_call("sort", filter_key)))
	if mass_menu_rows(filter_key, total):
		tools.append(InlineKeyboardButton(get_text("BUTTON_MASS_MENU"), callback_data=build_call("massMenu", filter_key, page)))
	if tools:
		markup.row(*tools)

	markup.row(*live_buttons(refreshing, build_call("list", filter_key, page),
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("dashboard")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	))
	return text, markup


def announces(torrent):
	"""Only an active torrent announces: not a paused one, nor one being checked"""
	return torrent.status in (TorrentStatus.DOWNLOADING, TorrentStatus.SEEDING)


def mass_menu_rows(filter_key, total):
	"""Buttons of the actions on every torrent of a list, empty when there is none"""
	rows = []
	if total > 0:
		rows.append([
			InlineKeyboardButton(get_text("BUTTON_MASS_RESUME"), callback_data=build_call("mass", "resume", filter_key)),
			InlineKeyboardButton(get_text("BUTTON_MASS_PAUSE"), callback_data=build_call("mass", "pause", filter_key)),
		])
		upkeep = []
		if client.supports_verify:
			upkeep.append(InlineKeyboardButton(get_text("BUTTON_MASS_VERIFY"), callback_data=build_call("mass", "verify", filter_key)))
		if client.supports_reannounce:
			upkeep.append(InlineKeyboardButton(get_text("BUTTON_MASS_REANNOUNCE"), callback_data=build_call("mass", "reannounce", filter_key)))
		if upkeep:
			rows.append(upkeep)
		rows.append([InlineKeyboardButton(get_text("BUTTON_MASS_MOVE"), callback_data=build_call("mass", "move", filter_key))])
		if client.supports_categories:
			# Where the folders go by category, the category is what is changed, not the folder
			rows[-1].append(InlineKeyboardButton(get_text("BUTTON_MASS_CATEGORY"), callback_data=build_call("mass", "cat", filter_key)))
	# On a tracker filter the limits of the tracker take the place of the ratio
	# of all: they cover the torrents there are now and the ones that arrive
	tracker = list_tracker(filter_key) if tracker_limits_supported() else None
	if total > 0 and (client.supports_ratio_limit or client.supports_torrent_speed_limit) and not tracker:
		# "ratio" is the name the limits of all had when they were only the ratio:
		# kept, so the buttons already in the chats still work
		rows.append([InlineKeyboardButton(get_text("BUTTON_MASS_LIMITS"), callback_data=build_call("mass", "ratio", filter_key))])
	if tracker:
		rows.append([InlineKeyboardButton(get_text("BUTTON_TRACKER_LIMITS_OF", "📌" if tracker_limits.get_rule(tracker) else "➕"),
										callback_data=build_call("tlRule", tracker_limits.tracker_key(tracker), filter_key))])
	if total > 0:
		rows.append([InlineKeyboardButton(get_text("BUTTON_MASS_DELETE"), callback_data=build_call("mass", "delete", filter_key), style=STYLE_DELETE)])
	return rows


def build_mass_menu(filter_key, page):
	total = len(get_filtered_torrents(filter_key))
	text = get_text("MASS_MENU_TITLE", get_filter_label(filter_key), total)
	markup = InlineKeyboardMarkup()
	for row in mass_menu_rows(filter_key, total):
		markup.row(*row)
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("list", filter_key, page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return text, markup


def render_list(chat_id, message_id, filter_key, page, thread_id=None):
	live = True
	order = {}
	try:
		text, markup = build_list(filter_key, page, refreshing=True, order=order)
	except ExpiredContext:
		text = get_text("SEARCH_EXPIRED")
		markup = back_close_markup()
		live = False
	except TorrentClientError as e:
		text = client_error_text(e)
		markup = back_close_markup()
		live = False
	message_id = show_screen(chat_id, message_id, text, markup, thread_id=thread_id)
	if live and message_id:
		start_live_view(chat_id, message_id, thread_id, lambda refreshing: build_list(filter_key, page, refreshing, order),
						build_call("list", filter_key, page))


def back_close_row(back_call=None):
	return [
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=back_call or build_call("dashboard")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	]


def leave_row(call):
	"""The way out of a choice: a cancel button when leaving calls something
	off (the torrent is not added), and otherwise the ones of any screen"""
	if call.split("|")[0] == "cancelAdd":
		return [InlineKeyboardButton(get_text("BUTTON_CANCEL"), callback_data=call)]
	return back_close_row(call)


def back_close_markup(back_call=None):
	markup = InlineKeyboardMarkup()
	markup.row(*back_close_row(back_call))
	return markup


def close_markup():
	markup = InlineKeyboardMarkup()
	markup.row(InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")))
	return markup


# ---------------------------------------------------------------------------
# TORRENT DETAIL
# ---------------------------------------------------------------------------

def build_detail(torrent_id, filter_key, page, refreshing=False):
	torrent = client.get_torrent(torrent_id)
	if torrent is None:
		return get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page))

	emoji = STATUS_EMOJI.get(torrent.status, "")
	status_label = get_text(STATUS_TEXT_KEY.get(torrent.status, "STATUS_ALL"))
	# Everything it has goes in the table, and under it only what is not always
	# there: a note, an error, a replacement
	rows = []
	status_text = f"{emoji} {status_label}"
	idle = torrent.status in (TorrentStatus.DOWNLOADING, TorrentStatus.SEEDING) and not torrent.download_rate and not torrent.upload_rate
	if idle and torrent.last_activity:
		status_text += f" · {get_text('INFO_IDLE', moment(min(torrent.last_activity, time.time())))}"
	rows.append([get_text("INFO_STATUS"), status_text])
	progress_text = f"{decimal(f'{torrent.progress:.1f}')}%"
	if torrent.status == TorrentStatus.DOWNLOADING and torrent.availability >= 0:
		progress_text += f" · {get_text('INFO_AVAILABILITY', decimal(f'{round(torrent.availability, 2):g}'))}"
	rows.append([get_text("INFO_PROGRESS"), progress_text])
	rows.append([get_text("INFO_SIZE"), sizeof_fmt(torrent.total_size)])
	down_cap = f" · {get_text('INFO_SPEED_LIMIT', speed_limit_text(torrent.download_limit))}" if torrent.download_limit > 0 else ""
	up_cap = f" · {get_text('INFO_SPEED_LIMIT', speed_limit_text(torrent.upload_limit))}" if torrent.upload_limit > 0 else ""
	rows.append([get_text("INFO_DOWNLOADED"), f"{sizeof_fmt(torrent.downloaded)} (🔽 {sizeof_fmt(torrent.download_rate)}/s{down_cap})"])
	rows.append([get_text("INFO_UPLOADED"), f"{sizeof_fmt(torrent.uploaded)} (🔼 {sizeof_fmt(torrent.upload_rate)}/s{up_cap})"])
	ratio_text = decimal(torrent.ratio)
	if torrent.ratio_limit >= 0:
		ratio_text += f" {get_text('INFO_RATIO_LIMIT', decimal(f'{torrent.ratio_limit:g}'))}"
	rows.append([get_text("INFO_RATIO"), ratio_text])
	if torrent.status == TorrentStatus.DOWNLOADING:
		rows.append([get_text("INFO_ETA"), format_eta(torrent.eta)])
	# While seeding, the eta is the time left until the seeding limit stops it
	seeding_left = torrent.eta if torrent.status == TorrentStatus.SEEDING else -1
	if torrent.seeding_time > 0 or seeding_left >= 0:
		seeding_text = format_eta(torrent.seeding_time)
		if torrent.seeding_time_limit > 0:
			seeding_text += f" {get_text('INFO_SEEDING_TIME_LIMIT', format_eta(torrent.seeding_time_limit))}"
		if seeding_left >= 0:
			seeding_text += f" {get_text('INFO_SEEDING_LEFT', format_eta(seeding_left))}"
		rows.append([get_text("INFO_SEEDING_TIME"), seeding_text])
	if torrent.swarm_seeders >= 0 and torrent.swarm_leechers >= 0:
		# The swarm can never be smaller than what we are connected to
		peers_detail = get_text("INFO_PEERS_DETAIL_SWARM",
			torrent.seeders, max(torrent.swarm_seeders, torrent.seeders),
			torrent.leechers, max(torrent.swarm_leechers, torrent.leechers))
	else:
		peers_detail = get_text("INFO_PEERS_DETAIL", torrent.seeders, torrent.leechers)
	rows.append([get_text("INFO_PEERS"), f"{torrent.peers} {peers_detail}"])
	if torrent.trackers:
		tracker_text = html.escape(torrent.trackers[0])
		if len(torrent.trackers) > 1:
			tracker_text += f" {get_text('INFO_TRACKER_AND_MORE', len(torrent.trackers) - 1)}"
		if torrent.private:
			tracker_text += f" · {get_text('INFO_PRIVATE')}"
		# Transmission also turns it into the error of the torrent, shown below
		if torrent.tracker_error and torrent.tracker_error != torrent.error_message:
			tracker_text += f" · ⚠️ <code>{html.escape(torrent.tracker_error)}</code>"
		rows.append([get_text("INFO_TRACKER"), tracker_text])
	if client.supports_categories:
		rows.append([get_text("INFO_CATEGORY"), html.escape(torrent.category) if torrent.category else get_text("CATEGORY_NONE")])
	rows.append([get_text("INFO_DIR"), rich_text.copyable(torrent.download_dir)])
	for key, date in (("INFO_ADDED", torrent.added_date), ("INFO_COMPLETED", torrent.completed_date)):
		if date and torrent.added_date:
			rows.append([get_text(key), moment(min(date, time.time()))])
	lines = [f"<h3>{html.escape(torrent.name)}</h3>", rich_text.table(rows)]
	if client.supports_categories and torrent.auto_managed:
		lines.append(get_text("INFO_AUTO_MANAGED"))
	elif client.supports_categories and category_save_path(torrent.category) not in ("", torrent.download_dir.rstrip("/")):
		lines.append(get_text("INFO_CATEGORY_IGNORED"))
	if torrent.error_message:
		lines.append(f"{get_text('INFO_ERROR')}: <code>{html.escape(torrent.error_message)}</code>")
	pending_lines = pending_detail_lines(torrent)
	lines += pending_lines
	show_files = has_browsable_files(torrent)
	if show_files:
		# Without the folder of the torrent, which is its name and all of them have
		root = torrent_root(torrent)
		title, listed = get_text("INFO_FILES", len(torrent.files)), rich_text.bullets(
			f"<code>{html.escape(path[len(root):].lstrip('/'))}</code> ({sizeof_fmt(size)}){' ⏭️' if torrent.file_priorities.get(path) == FILE_SKIP else ''}"
			for path, size, _ in torrent.files[:MAX_DETAIL_FILES])
		if len(torrent.files) > MAX_DETAIL_FILES:
			listed += "\n" + get_text("INFO_AND_MORE_FILES", len(torrent.files) - MAX_DETAIL_FILES)
		lines += ["", rich_text.folded(title, listed) if len(torrent.files) > LISTED_IN_SIGHT else f"<h4>{title}</h4>\n{listed}"]
	lines.append("")
	lines.append(live_footer(refreshing))

	markup = InlineKeyboardMarkup()
	if torrent.status == TorrentStatus.PAUSED:
		toggle = InlineKeyboardButton(get_text("BUTTON_RESUME"), callback_data=build_call("resume", torrent.id, filter_key, page))
	else:
		toggle = InlineKeyboardButton(get_text("BUTTON_PAUSE"), callback_data=build_call("pause", torrent.id, filter_key, page))
	first_row = [toggle]
	if client.supports_verify:
		first_row.append(InlineKeyboardButton(get_text("BUTTON_VERIFY"), callback_data=build_call("verify", torrent.id, filter_key, page)))
	# And only if it has a tracker to ask
	if client.supports_reannounce and torrent.trackers and announces(torrent):
		first_row.append(InlineKeyboardButton(get_text("BUTTON_REANNOUNCE"), callback_data=build_call("reannounce", torrent.id, filter_key, page)))
	markup.row(*first_row)
	action_row = []
	if client.supports_rename:
		action_row.append(InlineKeyboardButton(get_text(rename_key(torrent, "BUTTON_RENAME")), callback_data=build_call("rename", torrent.id, filter_key, page),
											style=STYLE_SUGGESTED if torrent_is_folder(torrent) else None))
	# An auto managed torrent takes its directory from its category, and moving
	# it by hand is what drops it out of automatic management: the category is
	# the only control offered for it, with the move as an informed way out
	if not (client.supports_categories and torrent.auto_managed):
		action_row.append(InlineKeyboardButton(get_text("BUTTON_MOVE"), callback_data=build_call("move", torrent.id, filter_key, page)))
	if action_row:
		markup.row(*action_row)
	limits_row = []
	if client.supports_categories:
		cat_ctx = new_nav_context(torrent.id, filter_key, page)
		limits_row.append(InlineKeyboardButton(get_text("BUTTON_CATEGORY"), callback_data=build_call("catMenu", cat_ctx)))
	if client.supports_ratio_limit or client.supports_torrent_speed_limit:
		ratio_ctx = new_nav_context(torrent.id, filter_key, page)
		limits_row.append(InlineKeyboardButton(get_text("BUTTON_RATIO_LIMIT"), callback_data=build_call("ratioMenu", ratio_ctx)))
	if limits_row:
		markup.row(*limits_row)
	# The file screen is where folders and files are renamed one by one and
	# where the files to download are chosen
	if show_files and (client.supports_rename or client.file_priority_levels):
		files_ctx = new_nav_context(torrent.id, filter_key, page)
		folders = torrent_folders(torrent)
		root_ref = folder_ref(folders, folders.index(torrent_root(torrent)))
		markup.row(InlineKeyboardButton(get_text("BUTTON_FILES"), callback_data=build_call("files", files_ctx, root_ref, 0)))
	# Replacing another torrent with this one, or forgetting the replacement it
	# is in. One that is to be replaced can still replace another
	replace_ctx = new_nav_context(torrent.id, filter_key, page)
	last_row = [InlineKeyboardButton(get_text("BUTTON_DELETE"), callback_data=build_call("delete", torrent.id, filter_key, page), style=STYLE_DELETE)]
	replaces, replaced = pending_replaces.get(torrent.id), pending_replaces.replaced_by(torrent.id)
	if replaces and replaced:
		# In the middle of a chain: which of the two is called off has to be said
		old_name, more = truncate(next(iter(replaces["old_names"].values())), 28), len(replaces["old"]) - 1
		markup.row(InlineKeyboardButton(get_text("BUTTON_REPLACE_CANCEL_OLD", get_text("REPLACE_AND_MORE", old_name, more) if more else old_name),
										callback_data=build_call("rpCancel", replace_ctx, "new")))
		markup.row(InlineKeyboardButton(get_text("BUTTON_REPLACE_CANCEL_NEW", truncate(replaced[1]["new_name"], 28)),
										callback_data=build_call("rpCancel", replace_ctx, "old")))
	elif replaces or replaced:
		cancel = InlineKeyboardButton(get_text("BUTTON_REPLACE_CANCEL"), callback_data=build_call("rpCancel", replace_ctx, "new" if replaces else "old"))
		if replaces or not replace_enabled():
			last_row.insert(0, cancel)
		else:
			markup.row(cancel)
	if not replaces and replace_enabled():
		last_row.insert(0, InlineKeyboardButton(get_text("BUTTON_REPLACE_OTHER"), callback_data=build_call("rpAsk", replace_ctx)))
	markup.row(*last_row)
	markup.row(*live_buttons(refreshing, build_call("info", torrent.id, filter_key, page),
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("list", filter_key, page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	))
	return "\n".join(lines), markup


def render_detail(chat_id, message_id, torrent_id, filter_key, page, thread_id=None):
	try:
		text, markup = build_detail(torrent_id, filter_key, page, refreshing=True)
	except TorrentClientError as e:
		text = client_error_text(e)
		markup = back_close_markup(build_call("list", filter_key, page))
		edit_message(chat_id, message_id, text, markup)
		return
	edit_message(chat_id, message_id, text, markup)
	start_live_view(chat_id, message_id, thread_id, lambda refreshing: build_detail(torrent_id, filter_key, page, refreshing),
					build_call("info", torrent_id, filter_key, page))


# ---------------------------------------------------------------------------
# TORRENT FILES
# ---------------------------------------------------------------------------

def file_basename(path):
	return path.rsplit("/", 1)[-1]


def file_folder(path):
	return path.rsplit("/", 1)[0] if "/" in path else ""


def file_extension(path):
	name = file_basename(path)
	return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def is_video_file(path):
	return file_extension(path) in VALID_EXTENSIONS


def is_subtitle_file(path):
	return file_extension(path) in SUBTITLE_EXTENSIONS


def torrent_is_folder(torrent):
	"""True when the torrent keeps its files inside a folder. Renaming such a
	torrent only renames that folder, never the files inside"""
	return any("/" in path for path, _, _ in torrent.files)


def has_browsable_files(torrent):
	"""Single file torrents are renamed through the torrent itself, so there is
	nothing to browse in their file list"""
	return bool(torrent.files) and (len(torrent.files) > 1 or torrent_is_folder(torrent))


def rename_key(torrent, key):
	"""Picks the folder wording of a rename string when the torrent is a folder"""
	return f"{key}_FOLDER" if torrent_is_folder(torrent) else key


def torrent_root(torrent):
	"""Folder holding the whole torrent, or an empty string when its files sit
	at the top level. Renaming it is renaming the torrent"""
	return content_root(path for path, _, _ in torrent.files)


def torrent_folders(torrent):
	"""Every folder of the torrent sorted by path, with the top level ("")
	first. The browsing screens point at a folder by its index here because a
	path does not fit in callback_data. Renaming a folder never moves the index
	of the folder holding it, nor of a folder whose contents were renamed: they
	only change paths sorting after them"""
	folders = set()
	for path, _, _ in torrent.files:
		folder = file_folder(path)
		while folder:
			folders.add(folder)
			folder = file_folder(folder)
	return [""] + sorted(folders, key=str.lower)


def is_inside(path, folder):
	return not folder or path.startswith(folder + "/")


def folder_key(folder):
	"""Short hash of a folder path, carried with its index by the buttons"""
	return hashlib.sha1(folder.encode("utf-8")).hexdigest()[:4]


def folder_ref(folders, index):
	"""How a button points at folders[index]: "index.key". A rename elsewhere
	in the torrent can move a folder in the sorted list, and the index alone
	would then name another one"""
	return f"{index}.{folder_key(folders[index])}"


def get_torrent_folder(torrent, folder_index, strict=False):
	"""Folder a button points at, or the torrent folder when the index is out
	of range or points above it (the top level only holds the torrent folder).
	A button that carries the folder's key follows it if it moved, and when it
	is gone, strict (a button that acts on the folder) gives None instead"""
	root = torrent_root(torrent)
	folders = torrent_folders(torrent)
	index_text, _, key = str(folder_index).partition(".")
	try:
		folder = folders[int(index_text)]
	except (IndexError, ValueError):
		folder = None
	if key:
		if folder is None or folder_key(folder) != key:
			folder = next((f for f in folders if folder_key(f) == key), None)
		if folder is None:
			return None if strict else root
	elif folder is None:
		return root
	return folder if is_inside(folder, root) or folder == root else root


def folder_entries(torrent, folder):
	"""(subfolder paths, file indexes) directly inside folder"""
	subfolders = [f for f in torrent_folders(torrent)[1:] if file_folder(f) == folder]
	files = [i for i, (path, _, _) in enumerate(torrent.files) if file_folder(path) == folder]
	return subfolders, files


def single_video(torrent):
	"""Whether the torrent holds one video, its sample clips aside"""
	return sum(1 for path, _, _ in torrent.files if is_video_file(path) and not is_sample_file(path)) == 1


def suggest_for_file(torrent, path, one_video=None, root=None):
	"""Suggestion for one file of the torrent, using the torrent name and the
	folder holding it (a season folder) as context. Returns None when nothing
	can be suggested, and always for a sample clip, which would otherwise take
	the name of the real video. one_video and root, when given, spare the scan
	of every file that a plan over thousands of files repeated for each one"""
	if not is_video_file(path) or is_sample_file(path):
		return None
	if one_video is None:
		one_video = single_video(torrent)
	if root is None:
		root = torrent_root(torrent)
	folder = file_folder(path)
	folder_name = file_basename(folder) if folder and folder != root else None
	suggested = parse_file_name(file_basename(path), torrent.name, one_video, folder_name)
	if not suggested or suggested == file_basename(path):
		return None
	return suggested


def suggest_for_folder(torrent, folder):
	"""Suggestion for a folder of the torrent. The torrent folder takes the
	suggestion of the torrent, exactly like the rename button of the torrent.
	Returns None when nothing can be suggested"""
	if not folder:
		return None
	if folder == torrent_root(torrent):
		suggested = parse_name(torrent.name)
		return suggested if suggested and suggested not in (torrent.name, folder) else None
	suggested = parse_folder_name(file_basename(folder), torrent.name)
	if not suggested or suggested == file_basename(folder):
		return None
	return suggested


def subtitles_by_folder(torrent):
	"""{folder: subtitle paths in it}"""
	subtitles = {}
	for path, _, _ in torrent.files:
		if is_subtitle_file(path):
			subtitles.setdefault(file_folder(path), []).append(path)
	return subtitles


def subtitle_renames(torrent, video_path, new_name, subtitles=None):
	"""Renames needed so the subtitles of video_path keep matching it.
	subtitles is subtitles_by_folder(torrent), when already worked out"""
	renames = []
	folder = file_folder(video_path)
	video_file = file_basename(video_path)
	videos = [path for path, _, _ in torrent.files if file_folder(path) == folder and is_video_file(path)]
	candidates = (subtitles if subtitles is not None else subtitles_by_folder(torrent)).get(folder, [])
	for path in candidates:
		if path == video_path:
			continue
		companion = companion_subtitle_name(file_basename(path), video_file, new_name)
		if companion and companion != file_basename(path) and subtitle_owner(path, videos) == video_path:
			renames.append((path, companion))
	return renames


def subtitle_owner(subtitle_path, videos):
	"""The video a subtitle goes with when several of its folder would take
	it: the one with the longest name ('Alien Resurrection.es.srt' is the
	one of 'Alien Resurrection.mkv', not of 'Alien.mkv'), the first one on a
	tie ('Ep.mkv' and 'Ep.mp4'), so a subtitle is only ever renamed once"""
	subtitle = file_basename(subtitle_path)
	owners = [video for video in videos if companion_subtitle_name(subtitle, file_basename(video), "x") is not None]
	return max(owners, key=lambda video: len(file_basename(video).rpartition(".")[0]), default=None)


def build_rename_plan(torrent, only_path=None, within=""):
	"""List of (old_path, new_name) for the videos of the torrent inside the
	folder within (or just only_path) plus their subtitles. Also returns the
	names that collide"""
	plan = []
	taken = {file_basename(p) for p, _, _ in torrent.files}
	collisions = []
	one_video = single_video(torrent)
	root = torrent_root(torrent)
	subtitles = subtitles_by_folder(torrent)
	for path, _, _ in torrent.files:
		if only_path and path != only_path:
			continue
		if not is_inside(path, within):
			continue
		suggested = suggest_for_file(torrent, path, one_video, root)
		if not suggested:
			continue
		taken.discard(file_basename(path))
		if suggested in taken:
			collisions.append(suggested)
			taken.add(file_basename(path))
			continue
		taken.add(suggested)
		plan.append((path, suggested))
		plan.extend(subtitle_renames(torrent, path, suggested, subtitles))
	return plan, collisions


def build_folder_plan(torrent, within=""):
	"""List of (old_path, new_name) for the folders below within, never within
	itself nor the torrent folder (that one is renamed with the torrent).
	Deepest first: a folder rename changes the path of everything under it, so
	going upwards every rename still finds the path it was planned with. Also
	returns the names that collide with something next to them"""
	root = torrent_root(torrent)
	folders = torrent_folders(torrent)[1:]
	taken = {}  # parent folder -> names in use inside it
	for path in folders + [p for p, _, _ in torrent.files]:
		taken.setdefault(file_folder(path), set()).add(file_basename(path))
	plan = []
	collisions = []
	for folder in folders:
		if folder in (root, within) or not is_inside(folder, within):
			continue
		suggested = suggest_for_folder(torrent, folder)
		if not suggested:
			continue
		siblings = taken[file_folder(folder)]
		siblings.discard(file_basename(folder))
		if suggested in siblings:
			collisions.append(suggested)
			siblings.add(file_basename(folder))
			continue
		siblings.add(suggested)
		plan.append((folder, suggested))
	plan.sort(key=lambda item: item[0].count("/"), reverse=True)
	return plan, collisions


def build_full_plan(torrent, within=""):
	"""Files and folders below within that have a suggestion: (file plan,
	folder plan, number of names skipped because they collide)"""
	files, file_collisions = build_rename_plan(torrent, within=within)
	folders, folder_collisions = build_folder_plan(torrent, within)
	return files, folders, len(file_collisions) + len(folder_collisions)


def file_rename_ok_text(new_name, done):
	"""Result of renaming one file: done counts the file itself plus the
	subtitles renamed along with it"""
	subtitles = max(done - 1, 0)
	if subtitles:
		return get_text("FILE_RENAME_OK_SUBTITLES", html.escape(new_name), subtitles)
	return get_text("FILE_RENAME_OK", html.escape(new_name))


def apply_rename_plan(torrent_id, plan, rename=None):
	"""Applies the renames one by one with rename (files by default).
	Returns (done, errors)"""
	rename = rename or client.rename_file
	done = 0
	errors = []
	for old_path, new_name in plan:
		try:
			rename(torrent_id, old_path, new_name)
			done += 1
		except TorrentClientError as e:
			errors.append(str(e))
	return done, errors


def apply_full_plan(torrent_id, files, folders):
	"""Files first and then the folders, deepest first: every rename uses a
	path none of the renames before it has changed.
	Returns (files done, folders done, errors)"""
	files_done, errors = apply_rename_plan(torrent_id, files)
	folders_done, folder_errors = apply_rename_plan(torrent_id, folders, client.rename_folder)
	return files_done, folders_done, errors + folder_errors


def rename_count_text(files, folders):
	"""'1 folder and 40 files', or just one of them when there is none of the other"""
	if folders:
		return get_text("RENAME_COUNT_FOLDERS", folders, files) if files else get_text("RENAME_COUNT_ONLY_FOLDERS", folders)
	return get_text("RENAME_COUNT_FILES", files)


def rename_result_text(files_done, folders_done, errors):
	if errors:
		return get_text("FILES_RENAME_PARTIAL", files_done + folders_done, len(errors), html.escape(errors[0]))
	return get_text("FILES_RENAME_OK", rename_count_text(files_done, folders_done))


# Whether a file is downloaded and how eagerly are two separate things on
# screen, though the manager keeps both in its priority: leaving a file out is
# a switch, and the priority is only offered for the files downloaded.
# Codes of the buttons in callback_data: "d" downloads what was left out
# (with the normal priority) and "s" leaves it out
FILE_PRIORITY_CODES = {FILE_SKIP: "s", FILE_LOW: "l", FILE_NORMAL: "n", FILE_HIGH: "h"}
FILE_PRIORITY_BY_CODE = {code: priority for priority, code in FILE_PRIORITY_CODES.items()}
FILE_WANT_CODE = "d"
# Mark of a file in the file list, none for the normal ones
FILE_PRIORITY_MARKS = {FILE_SKIP: "⏭️ ", FILE_LOW: "🔻 ", FILE_HIGH: "🔺 "}


def file_priority(torrent, path):
	return torrent.file_priorities.get(path, FILE_NORMAL)


def priority_label(priority):
	return get_text(f"PRIORITY_{priority.upper()}")


def download_priorities():
	"""Priorities a downloaded file can have, the ones offered as such"""
	return [level for level in client.file_priority_levels if level != FILE_SKIP]


def can_skip_files():
	return FILE_SKIP in client.file_priority_levels


def files_inside(torrent, folder):
	"""Paths of every file under folder, at any depth"""
	return [path for path, _, _ in torrent.files if is_inside(path, folder)]


def priority_row(current, set_call):
	"""One button per priority of a downloaded file, the current one marked.
	set_call receives the code of the priority as its last argument. Empty
	when the manager has a single one: there would be nothing to choose"""
	levels = download_priorities()
	if len(levels) < 2:
		return []
	return [option_button(priority_label(level), level == current, f"{set_call}|{FILE_PRIORITY_CODES[level]}") for level in levels]


def wanted_files_line(torrent, folder=""):
	"""How much of the content is downloaded, only when some file is left out"""
	paths = files_inside(torrent, folder)
	inside = set(paths)
	wanted = [(path, size) for path, size, _ in torrent.files if path in inside and file_priority(torrent, path) != FILE_SKIP]
	if len(wanted) == len(paths):
		return None
	return get_text("FILES_WANTED", len(wanted), len(paths), sizeof_fmt(sum(size for _, size in wanted)))


def file_download_table_rows(priority):
	"""Whether a file is downloaded and, when it is, with which priority"""
	if priority == FILE_SKIP:
		return [[get_text("FILE_DOWNLOAD"), get_text("FILE_SKIPPED")]]
	rows = [[get_text("FILE_DOWNLOAD"), get_text("FILE_DOWNLOADED")]]
	if len(download_priorities()) > 1:
		rows.append([get_text("FILE_PRIORITY"), priority_label(priority)])
	return rows


def file_download_rows(priority, set_call):
	"""The switch to download the file or leave it out, and the priority
	while it is downloaded"""
	rows = []
	if priority == FILE_SKIP:
		rows.append([InlineKeyboardButton(get_text("BUTTON_FILE_WANT"), callback_data=f"{set_call}|{FILE_WANT_CODE}")])
		return rows
	row = priority_row(priority, set_call)
	if row:
		rows.append(row)
	if can_skip_files():
		rows.append([InlineKeyboardButton(get_text("BUTTON_FILE_SKIP"), callback_data=f"{set_call}|{FILE_PRIORITY_CODES[FILE_SKIP]}")])
	return rows


def folder_download_change(torrent, folder, code):
	"""(paths, priority) a button of the folder screen changes. Leaving out and
	downloading only touch the files that need it, and a priority is only
	given to the files downloaded: the ones left out stay so"""
	paths = files_inside(torrent, folder)
	skipped = [path for path in paths if file_priority(torrent, path) == FILE_SKIP]
	wanted = [path for path in paths if file_priority(torrent, path) != FILE_SKIP]
	if code == FILE_WANT_CODE:
		return skipped, FILE_NORMAL
	priority = FILE_PRIORITY_BY_CODE.get(code)
	if priority == FILE_SKIP and can_skip_files():
		return wanted, FILE_SKIP
	if priority in download_priorities():
		return [path for path in wanted if file_priority(torrent, path) != priority], priority
	return [], None


def build_folder_priority(torrent, folder, ctx_id, folder_index, file_page):
	"""Which files under the folder are downloaded, and how eagerly"""
	paths = files_inside(torrent, folder)
	wanted = [path for path in paths if file_priority(torrent, path) != FILE_SKIP]
	name = file_basename(folder) if folder else torrent.name
	lines = [get_text("FOLDER_PRIORITY_TITLE", html.escape(name), len(paths))]
	rows = [[get_text("FOLDER_WANTED"), len(wanted)], [get_text("FOLDER_SKIPPED"), len(paths) - len(wanted)]]
	levels = {file_priority(torrent, path) for path in wanted}
	if wanted and len(download_priorities()) > 1:
		counts = [(level, sum(1 for path in wanted if file_priority(torrent, path) == level)) for level in download_priorities()]
		rows.append([get_text("FILE_PRIORITY"), " · ".join(
			priority_label(level) if len(levels) == 1 else f"{priority_label(level)}: {count}" for level, count in counts if count)])
		lines += [rich_text.table(rows), get_text("FOLDER_PRIORITY_HINT")]
	else:
		lines.append(rich_text.table(rows))
	if len(wanted) < len(paths) and client.skipped_files_in_size:
		lines.append("")
		lines.append(get_text("FOLDER_SKIPPED_IN_SIZE"))
	set_call = build_call("folderPrio", ctx_id, folder_index, file_page)
	markup = InlineKeyboardMarkup()
	switches = []
	if len(wanted) < len(paths):
		switches.append(InlineKeyboardButton(get_text("BUTTON_FOLDER_WANT_ALL"), callback_data=f"{set_call}|{FILE_WANT_CODE}"))
	if wanted and can_skip_files():
		switches.append(InlineKeyboardButton(get_text("BUTTON_FOLDER_SKIP_ALL"), callback_data=f"{set_call}|{FILE_PRIORITY_CODES[FILE_SKIP]}"))
	if switches:
		markup.row(*switches)
	if wanted:
		row = priority_row(levels.pop() if len(levels) == 1 else None, set_call)
		if row:
			markup.row(*row)
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("files", ctx_id, folder_index, file_page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return "\n".join(lines), markup


def folder_figures(torrent, folder):
	"""How much there is of a folder and its size, for its row: the share is
	the one of the files that are downloaded, none when none is"""
	inside = [(path, size, completed) for path, size, completed in torrent.files if is_inside(path, folder)]
	wanted = [(size, completed) for path, size, completed in inside if not client.file_priority_levels or file_priority(torrent, path) != FILE_SKIP]
	share = share_text(file_progress(sum(size for size, _ in wanted), sum(completed or 0 for _, completed in wanted))) if wanted else "-"
	return share, sizeof_fmt(sum(size for _, size, _ in inside))


def parent_name(name):
	"""What the folder above is called in a listing. With ".." alone there
	would be very little to tap, and no telling which folder it goes to"""
	return f".. ({truncate(name, PARENT_NAME_LENGTH)})"


def build_files(ctx_id, torrent_id, filter_key, page, folder_index, file_page, refreshing=False):
	torrent = client.get_torrent(torrent_id)
	if torrent is None:
		return get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page))

	folders = torrent_folders(torrent)
	folder = get_torrent_folder(torrent, folder_index)
	folder_index = folder_ref(folders, folders.index(folder))
	subfolders, files = folder_entries(torrent, folder)
	entries = [("folder", folders.index(f)) for f in subfolders] + [("file", i) for i in files]
	total = len(entries)
	pages = max(1, math.ceil(total / FILES_PER_PAGE))
	file_page = max(0, min(int(file_page), pages - 1))
	root = torrent_root(torrent)
	location = "/" + folder[len(root):].lstrip("/") if root else "/" + folder
	text = get_text("FILES_TITLE", html.escape(torrent.name), html.escape(location),
					len(subfolders), len(files), file_page + 1, pages)
	wanted_line = wanted_files_line(torrent, folder) if client.file_priority_levels else None
	if wanted_line:
		text += f"\n{wanted_line}"

	# A table opened by its names, with the same buttons in the keyboard, as in
	# the list of torrents
	markup = InlineKeyboardMarkup(row_width=1)
	rows = []
	if folder != root:
		# The first one on every page, as in any file explorer, and not one of the entries
		parent = file_folder(folder)
		name = file_basename(parent) or "/"
		call = build_call("files", ctx_id, folder_ref(folders, folders.index(parent)), 0)
		rows.append([f"📁 {rich_text.button(parent_name(spaced_name(name)), call)}", "", ""])
		markup.add(InlineKeyboardButton(f"📁 {parent_name(name)}", callback_data=call))
	start = file_page * FILES_PER_PAGE
	for kind, index in entries[start:start + FILES_PER_PAGE]:
		if kind == "folder":
			name = file_basename(folders[index])
			call = build_call("files", ctx_id, folder_ref(folders, index), 0)
			rows.append([f"📁 {rich_text.button(truncate(spaced_name(name)), call)}", *folder_figures(torrent, folders[index])])
			markup.add(InlineKeyboardButton(f"📁 {truncate(name)}", callback_data=call))
		else:
			path = torrent.files[index][0]
			icon = "🎬" if is_video_file(path) else ("💬" if is_subtitle_file(path) else "📄")
			mark = FILE_PRIORITY_MARKS.get(file_priority(torrent, path), "") if client.file_priority_levels else ""
			# Like the torrent list: the share only shows while there is some
			# left, and not on a file left out, which is not going anywhere
			_, size, completed = torrent.files[index]
			share = file_progress(size, completed)
			skipped = client.file_priority_levels and file_priority(torrent, path) == FILE_SKIP
			progress = f" {share:.0f}%" if share < 100 and not skipped else ""
			call = file_call("file", ctx_id, folder_index, file_page, index, path)
			rows.append([f"{mark}{icon} {rich_text.button(truncate(spaced_name(file_basename(path))), call)}", "-" if skipped else share_text(share), sizeof_fmt(size)])
			markup.add(InlineKeyboardButton(f"{mark}{icon}{progress} {truncate(file_basename(path))}", callback_data=call))

	if pages > 1:
		markup.row(*pagination_row(file_page, pages, "files", ctx_id, folder_index))

	# What acts on the folder being browsed shares a row
	folder_row = []
	if client.file_priority_levels:
		folder_row.append(InlineKeyboardButton(get_text("BUTTON_FOLDER_PRIORITY"), callback_data=build_call("folderPrio", ctx_id, folder_index, file_page)))
	if folder and client.supports_rename:
		folder_row.append(InlineKeyboardButton(get_text("BUTTON_FOLDER_RENAME"), callback_data=build_call("folder", ctx_id, folder_index, file_page)))
	if folder_row:
		markup.row(*folder_row)
	files_plan, folders_plan, _ = build_full_plan(torrent, within=folder) if client.supports_rename else ([], [], [])
	if files_plan or folders_plan:
		markup.row(InlineKeyboardButton(get_text("BUTTON_FILES_RENAME_ALL"), callback_data=build_call("filesAll", ctx_id, folder_index, file_page), style=STYLE_SUGGESTED))
	text += f"\n{rich_text.table(rows, figures=True)}\n{live_footer(refreshing)}"
	markup.row(*live_buttons(refreshing, build_call("files", ctx_id, folder_index, file_page),
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("info", torrent_id, filter_key, page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	))
	return text, markup


def render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=None):
	"""The file list repaints itself for a while, like the torrent screen: it
	shows how far each file has got"""
	try:
		text, markup = build_files(ctx_id, torrent_id, filter_key, page, folder_index, file_page, refreshing=True)
	except TorrentClientError as e:
		edit_message(chat_id, message_id, client_error_text(e),
					back_close_markup(build_call("info", torrent_id, filter_key, page)))
		return
	edit_message(chat_id, message_id, text, markup)
	start_live_view(chat_id, message_id, thread_id,
		lambda refreshing: build_files(ctx_id, torrent_id, filter_key, page, folder_index, file_page, refreshing),
		build_call("files", ctx_id, folder_index, file_page))


def file_key(path):
	"""Short hash of a file path. The buttons of a file carry it next to the
	file's position, which a rename can hand over to another file"""
	return hashlib.sha1(path.encode("utf-8")).hexdigest()[:6]


def file_call(command, ctx_id, folder_index, file_page, file_index, path, *extra):
	return build_call(command, ctx_id, folder_index, file_page, file_index, file_key(path), *extra)


def get_torrent_file(torrent, file_index):
	"""Returns (path, size) for the file index or None when out of range"""
	try:
		path, size, _ = torrent.files[int(file_index)]
	except (IndexError, TypeError, ValueError):
		return None
	return path, size


def resolve_file(torrent, file_index, key=None):
	"""(index, path, size) of the file a button points at, or None when it is
	no longer in the torrent. The position alone is not trusted: renaming a
	file reorders the list, and the same position then names another file,
	which the skip button would have left out. key is None on buttons from
	before the hash, which only carried the position"""
	if torrent is None:
		return None
	entry = get_torrent_file(torrent, file_index)
	if key is None:
		return (int(file_index),) + entry if entry else None
	if entry and file_key(entry[0]) == key:
		return (int(file_index),) + entry
	for index, (path, size, _) in enumerate(torrent.files):
		if file_key(path) == key:
			return index, path, size
	return None


def renamed_file_call(ctx_id, folder_index, file_page, torrent_id, old_path, new_name):
	"""Where the back button of a file rename goes: the file under its new
	name, or the file list when it cannot be found"""
	folder = file_folder(old_path)
	new_path = f"{folder}/{new_name}" if folder else new_name
	try:
		torrent = client.get_torrent(torrent_id)
	except TorrentClientError:
		torrent = None
	for index, (path, _, _) in enumerate(torrent.files if torrent else []):
		if path in (new_path, old_path):
			return file_call("file", ctx_id, folder_index, file_page, index, path)
	return build_call("files", ctx_id, folder_index, file_page)


def file_progress(size, completed):
	"""Share of a file already on disk, 0-100"""
	if size <= 0:
		return 100.0
	return min(100.0, max(0.0, completed / size * 100))


def file_completed(torrent, path):
	return next((completed for p, _, completed in torrent.files if p == path), 0) or 0


def build_file_detail(torrent, path, size, ctx_id, folder_index, file_page, file_index, refreshing=False):
	completed = file_completed(torrent, path)
	rows = [[get_text("INFO_SIZE"), sizeof_fmt(size)],
			[get_text("INFO_PROGRESS"), get_text("FILE_PROGRESS", decimal(f"{file_progress(size, completed):.1f}"), sizeof_fmt(completed), sizeof_fmt(size))]]

	markup = InlineKeyboardMarkup(row_width=1)
	if client.file_priority_levels:
		priority = file_priority(torrent, path)
		rows += file_download_table_rows(priority)
		for row in file_download_rows(priority, file_call("filePrio", ctx_id, folder_index, file_page, file_index, path)):
			markup.row(*row)
	folder = file_folder(path)
	if folder:
		rows.append([get_text("INFO_DIR"), rich_text.copyable(folder)])
	lines = [f"<h3>{html.escape(file_basename(path))}</h3>", rich_text.table(rows)]
	suggested = suggest_for_file(torrent, path) if client.supports_rename else None
	if suggested:
		lines.append("")
		lines.append(get_text("FILE_SUGGEST", html.escape(suggested)))
		subtitles = subtitle_renames(torrent, path, suggested)
		if subtitles:
			lines.append(get_text("FILE_SUBTITLES", len(subtitles)))
		markup.add(InlineKeyboardButton(get_text("BUTTON_RENAME_AUTO"), callback_data=file_call("fileAuto", ctx_id, folder_index, file_page, file_index, path), style=STYLE_SUGGESTED))
	elif is_video_file(path) and client.supports_rename:
		# One line: the screen is also where the download of the file is chosen
		lines.append("")
		lines.append(get_text("FILE_NO_SUGGESTION_SHORT"))
	if client.supports_rename:
		markup.add(InlineKeyboardButton(get_text("BUTTON_RENAME_MANUAL"), callback_data=file_call("fileManual", ctx_id, folder_index, file_page, file_index, path)))
	lines.append("")
	lines.append(live_footer(refreshing))
	markup.row(*live_buttons(refreshing, file_call("file", ctx_id, folder_index, file_page, file_index, path),
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("files", ctx_id, folder_index, file_page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	))
	return "\n".join(lines), markup


def build_file_screen(torrent_id, ctx_id, folder_index, file_page, file_index, refreshing=False, key=None):
	"""The file screen read again from the manager. It follows the file if
	another rename moved it in the list, and a file that is gone (the torrent
	removed, or the file renamed meanwhile) ends the repainting"""
	torrent = client.get_torrent(torrent_id)
	back = back_close_markup(build_call("files", ctx_id, folder_index, file_page))
	if torrent is None:
		raise ExpiredContext((get_text("TORRENT_NOT_FOUND"), back_close_markup()))
	resolved = resolve_file(torrent, file_index, key)
	if resolved is None:
		raise ExpiredContext((get_text("FILE_NOT_FOUND"), back))
	index, path, size = resolved
	return build_file_detail(torrent, path, size, ctx_id, folder_index, file_page, index, refreshing)


def render_file_detail(chat_id, message_id, thread_id, torrent, resolved, ctx_id, folder_index, file_page):
	"""Paints the file screen of resolved (index, path, size) and keeps it
	repainting itself for a while"""
	index, path, size = resolved
	text, markup = build_file_detail(torrent, path, size, ctx_id, folder_index, file_page, index, refreshing=True)
	edit_message(chat_id, message_id, text, markup)
	key = file_key(path)
	start_live_view(chat_id, message_id, thread_id,
		lambda refreshing: build_file_screen(torrent.id, ctx_id, folder_index, file_page, index, refreshing, key=key),
		file_call("file", ctx_id, folder_index, file_page, index, path))


def build_folder_detail(torrent, folder, ctx_id, folder_index, file_page):
	"""Rename screen of the folder being browsed: only the folder itself, its
	contents have their own button in the files screen"""
	lines = [get_text("FOLDER_RENAME_TITLE", html.escape(file_basename(folder)))]
	markup = InlineKeyboardMarkup(row_width=1)
	suggested = suggest_for_folder(torrent, folder)
	if suggested:
		lines.append("")
		lines.append(get_text("FILE_SUGGEST", html.escape(suggested)))
		markup.add(InlineKeyboardButton(get_text("BUTTON_RENAME_AUTO"), callback_data=build_call("folderAuto", ctx_id, folder_index, file_page), style=STYLE_SUGGESTED))
	else:
		lines.append("")
		lines.append(get_text("FOLDER_NO_SUGGESTION"))
	markup.add(InlineKeyboardButton(get_text("BUTTON_RENAME_MANUAL"), callback_data=build_call("folderManual", ctx_id, folder_index, file_page)))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("files", ctx_id, folder_index, file_page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return "\n".join(lines), markup


def folder_rename_back_call(torrent, ctx_id, folder):
	"""Where to go once folder is renamed: the folder holding it, whose index
	the rename does not move. The torrent folder has nothing above it to show,
	and its index does not move either: every other folder is inside it"""
	folders = torrent_folders(torrent)
	target = folder if folder == torrent_root(torrent) else file_folder(folder)
	return build_call("files", ctx_id, folder_ref(folders, folders.index(target)), 0)


def rename_folder_to(torrent, folder, new_name):
	"""Renames a folder of the torrent: the torrent folder through the torrent.
	Returns the error text to show, or None when it was renamed"""
	if folder == torrent_root(torrent):
		if name_already_exists(new_name, exclude_id=torrent.id):
			return get_text("RENAME_DUPLICATE", html.escape(new_name))
		client.rename_torrent(torrent.id, new_name)
		return None
	siblings = {file_basename(p) for p in torrent_folders(torrent)[1:] + [p for p, _, _ in torrent.files]
				if file_folder(p) == file_folder(folder) and p != folder}
	if new_name in siblings:
		return get_text("FOLDER_RENAME_DUPLICATE", html.escape(new_name))
	client.rename_folder(torrent.id, folder, new_name)
	return None


def build_torrent_rename(torrent):
	"""Everything the rename button of a torrent renames: the torrent itself
	and, when it is a folder, every subfolder and file inside it too (a
	complete series with a folder per season). Returns (suggested torrent name
	or None, file plan, folder plan, names skipped because they collide)"""
	suggested = parse_name(torrent.name)
	if not suggested or suggested == torrent.name:
		suggested = None
	if not torrent_is_folder(torrent):
		return suggested, [], [], 0
	files_plan, folders_plan, skipped = build_full_plan(torrent)
	return suggested, files_plan, folders_plan, skipped


def torrent_rename_text(torrent, suggested, files_plan, folders_plan, skipped):
	if not files_plan and not folders_plan:
		return get_text(rename_key(torrent, "RENAME_SUGGEST"), html.escape(torrent.name), html.escape(suggested))
	lines = [get_text("RENAME_FULL_TITLE", html.escape(torrent.name)), ""]
	if suggested:
		lines.append(get_text("FILE_SUGGEST", html.escape(suggested)))
	else:
		lines.append(get_text("RENAME_FULL_KEEP_NAME"))
	lines.append("")
	lines.append(get_text("RENAME_FULL_CONTENTS", rename_count_text(len(files_plan), len(folders_plan))))
	lines.append(build_plan_preview(files_plan, folders_plan))
	if skipped:
		lines.append("")
		lines.append(get_text("FILES_RENAME_SKIPPED", skipped))
	return "\n".join(lines)


def apply_torrent_rename(torrent, suggested, files_plan, folders_plan):
	"""Renames the contents first and the torrent last, so every planned path
	is still there when its turn comes. Returns the text with the outcome"""
	lines = []
	if files_plan or folders_plan:
		lines.append(rename_result_text(*apply_full_plan(torrent.id, files_plan, folders_plan)))
	if suggested:
		if name_already_exists(suggested, exclude_id=torrent.id):
			lines.append(get_text("RENAME_DUPLICATE", html.escape(suggested)))
		else:
			client.rename_torrent(torrent.id, suggested)
			lines.insert(0, get_text(rename_key(torrent, "RENAME_OK"), html.escape(suggested)))
	return "\n".join(lines)


def build_plan_preview(plan, folders=(), whole=False):
	"""A list of the renames of a plan, each name over the one it gets, the
	folders first and by path. A long one shows how it starts and folds the
	rest, but for whole, which is for one that is folded already"""
	entries = [("📁 ", old, new) for old, new in sorted(folders, key=lambda f: f[0].lower())]
	entries += [("", old, new) for old, new in plan]
	shown = entries[:MAX_PLAN_PREVIEW_LINES]
	items = [f"{icon}<code>{html.escape(file_basename(old))}</code>\n→ <code>{html.escape(new)}</code>" for icon, old, new in shown]
	cut = "\n" + get_text("INFO_AND_MORE_FILES", len(entries) - len(shown)) if len(entries) > len(shown) else ""
	# Folding a single one would take as much room as showing it
	if whole or len(items) <= LISTED_IN_SIGHT + 1:
		return rich_text.bullets(items) + cut
	return (rich_text.bullets(items[:LISTED_IN_SIGHT]) + "\n"
			+ rich_text.folded(get_text("INFO_AND_MORE_FILES", len(entries) - LISTED_IN_SIGHT), rich_text.bullets(items[LISTED_IN_SIGHT:]) + cut))


# ---------------------------------------------------------------------------
# TRACKER FILTER
# ---------------------------------------------------------------------------

def build_trackers_menu():
	counts = Counter()
	for torrent in client.get_torrents():
		for tracker in torrent.trackers:
			counts[tracker] += 1
	text = get_text("TRACKERS_TITLE", len(counts))
	if not counts:
		text += f"\n\n{get_text('TRACKERS_EMPTY')}"
	markup = InlineKeyboardMarkup(row_width=1)
	rows = []
	for tracker, count in counts.most_common(MAX_TRACKER_BUTTONS):
		opened_by_name(markup, rows, "🌐", tracker, mover_count(count), build_call("list", f"t{new_tracker_context(tracker)}", 0))
	text += f"\n{rich_text.table(rows, figures=True)}"
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("dashboard")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return text, markup


_categories_cache = {"value": [], "ts": 0.0}


def get_known_categories():
	"""Categories defined in the torrent manager, or an empty list when it has
	none or does not support them. A single screen asks for them more than once
	and they change about never, so the answer is held for a few seconds"""
	if not client.supports_categories:
		return []
	with _contexts_lock:
		if time.time() - _categories_cache["ts"] < CATEGORIES_CACHE_TTL:
			return list(_categories_cache["value"])
	try:
		categories = client.get_categories()
	except TorrentClientError as e:
		warning(f"Cannot get categories: {e}")
		return []
	with _contexts_lock:
		_categories_cache["value"] = list(categories)
		_categories_cache["ts"] = time.time()
	return categories


def category_save_path(category):
	"""The folder a category points at, or an empty string when it has none"""
	if not category:
		return ""
	for name, save_path in get_known_categories():
		if name == category:
			return (save_path or "").rstrip("/")
	return ""


def build_categories_menu(page=0):
	categories = get_known_categories()
	counts = Counter()
	for torrent in client.get_torrents():
		counts[torrent.category] += 1
	text = get_text("CATEGORIES_TITLE", len(categories))
	if not categories:
		text += f"\n\n{get_text('CATEGORIES_EMPTY')}"
	markup = InlineKeyboardMarkup(row_width=1)
	# A library organized by category easily has more of them than fit in one
	# keyboard, and a truncated list makes the rest unreachable for good
	pages = max(1, math.ceil(len(categories) / CATEGORIES_PER_PAGE))
	page = max(0, min(int(page), pages - 1))
	start = page * CATEGORIES_PER_PAGE
	rows = []
	for name, save_path in categories[start:start + CATEGORIES_PER_PAGE]:
		opened_by_name(markup, rows, "🏷️", name, mover_count(counts.get(name, 0)), build_call("list", f"c{new_category_context(name)}", 0))
	# Torrents with no category are invisible in the list above and are exactly
	# the ones a user organizing by category needs to find
	if counts.get("", 0):
		opened_by_name(markup, rows, "🚫", get_text("CATEGORY_NONE"), mover_count(counts[""]), build_call("list", f"c{new_category_context('')}", 0))
	text += f"\n{rich_text.table(rows, figures=True)}"
	if pages > 1:
		markup.row(*pagination_row(page, pages, "categories"))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("dashboard")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return text, markup


def build_category_markup(cat_call, cancel_call, include_none=True, extra_rows=None, page_parts=None, page=0, lead_rows=None):
	"""Keyboard with one button per category defined in the manager, paginated
	the same way the directories are. Category names are free text, so they
	travel as short ids like directories do.
	page_parts is the callback prefix that receives the page as last arg.
	lead_rows go above the categories, extra_rows below them"""
	markup = InlineKeyboardMarkup(row_width=1)
	for row in lead_rows or []:
		markup.add(row)
	categories = get_known_categories()
	pages = max(1, math.ceil(len(categories) / CATEGORIES_PER_PAGE))
	page = max(0, min(int(page), pages - 1))
	start = page * CATEGORIES_PER_PAGE
	for name, _save_path in categories[start:start + CATEGORIES_PER_PAGE]:
		markup.add(InlineKeyboardButton(f"🏷️ {truncate(name)}", callback_data=cat_call(get_cat_id(name))))
	if pages > 1 and page_parts:
		markup.row(*pagination_row(page, pages, *page_parts))
	if include_none:
		markup.add(InlineKeyboardButton(get_text("BUTTON_CATEGORY_NONE"), callback_data=cat_call(get_cat_id(""))))
	for row in extra_rows or []:
		markup.add(row)
	markup.row(*leave_row(cancel_call))
	return markup


def build_torrent_category_screen(torrent, filter_key, page, cat_page=0):
	"""The screen that changes the category of a torrent. On an auto managed
	torrent this is what decides its directory, so the manual move is offered
	here instead, spelling out that it gives up the automatic management"""
	lines = [get_text("CATEGORY_ASK", html.escape(torrent.name))]
	current = html.escape(torrent.category) if torrent.category else get_text("CATEGORY_NONE")
	lines.append(get_text("CATEGORY_CURRENT", current))
	if not get_known_categories():
		lines.append("")
		lines.append(get_text("CATEGORIES_EMPTY"))
	if torrent.auto_managed:
		lines.append("")
		lines.append(get_text("CATEGORY_MOVES_WARNING"))
	nav_ctx = new_nav_context(torrent.id, filter_key, page)
	extra = []
	if torrent.auto_managed:
		extra.append(InlineKeyboardButton(
			get_text("BUTTON_MOVE_MANUAL"),
			callback_data=build_call("move", torrent.id, filter_key, page)))
	elif torrent.category:
		# Only with a category: without one the manager would drag the torrent
		# to the default download folder, which nobody asked for
		lines.append("")
		lines.append(get_text("CATEGORY_AUTO_MANAGE_HINT", html.escape(category_save_path(torrent.category) or "?")))
		extra.append(InlineKeyboardButton(
			get_text("BUTTON_AUTO_MANAGE"),
			callback_data=build_call("autoManage", nav_ctx)))
	markup = build_category_markup(
		cat_call=lambda cat_id: build_call("catSet", nav_ctx, cat_id),
		cancel_call=build_call("info", torrent.id, filter_key, page),
		extra_rows=extra,
		page_parts=("catMenu", nav_ctx),
		page=cat_page,
	)
	return "\n".join(lines), markup


# ---------------------------------------------------------------------------
# RATIO LIMIT
# ---------------------------------------------------------------------------

RATIO_PRESETS = (0.5, 1, 2)
MAX_RATIO_LIMIT = 9998  # The highest qBittorrent accepts


def ratio_limit_label(torrent):
	"""What decides when the torrent stops seeding, in words"""
	limit = decimal(f"{torrent.ratio_limit:g}") if torrent.ratio_limit >= 0 else get_text("NO_LIMIT")
	if torrent.ratio_limit_mode == RATIO_MODE_GLOBAL:
		return get_text("RATIO_GLOBAL_VALUE", limit)
	return limit


def parse_ratio(text):
	"""Ratio typed by the user (a comma works as decimal separator too), or
	None when it is not a valid limit"""
	try:
		value = float(text.strip().replace(",", "."))
	except ValueError:
		return None
	if not 0 <= value <= MAX_RATIO_LIMIT or value != value:
		return None
	return round(value, 2)


def ratio_option_rows(limit, selected, set_call, ask_call, with_global=False):
	"""The choice of ratio limit shared by a torrent and the settings: limit is
	the one in force and selected the option it came from ("g" the manager's,
	"n" none, "v" a value, "" unknown)"""
	def option(text, value, chosen):
		return option_button(text, chosen, set_call(value))

	first = [option(get_text("BUTTON_RATIO_NONE"), "n", selected == "n")]
	if with_global:
		first.insert(0, option(get_text("BUTTON_RATIO_GLOBAL"), "g", selected == "g"))
	custom = selected == "v" and limit not in RATIO_PRESETS
	custom_text = get_text("BUTTON_RATIO_CUSTOM") + (f" ({decimal(f'{limit:g}')})" if custom else "")
	return [
		first,
		[option(decimal(f"{preset:g}"), f"{preset:g}", selected == "v" and limit == preset) for preset in RATIO_PRESETS],
		[option_button(custom_text, custom, ask_call)],
	]


def speed_limit_text(kbps):
	return speed_text(kbps) if kbps > 0 else get_text("NO_LIMIT")


def build_ratio_screen(torrent, filter_key, page):
	"""The limits of a single torrent: until which ratio it keeps seeding and
	how fast it may download and upload, whatever the manager supports"""
	rows = []
	nav_ctx = new_nav_context(torrent.id, filter_key, page)
	markup = InlineKeyboardMarkup()
	if client.supports_ratio_limit:
		rows += [[get_text("INFO_RATIO"), decimal(torrent.ratio)], [get_text("LIMIT_LABEL"), ratio_limit_label(torrent)]]
	if client.supports_torrent_speed_limit:
		rows += [[get_text("LIMITS_DOWN"), speed_limit_text(torrent.download_limit)], [get_text("LIMITS_UP"), speed_limit_text(torrent.upload_limit)]]
	lines = [get_text("LIMITS_TITLE", html.escape(torrent.name)), rich_text.table(rows)]
	if client.supports_ratio_limit:
		lines += ["", get_text("RATIO_HINT")]
		selected = {RATIO_MODE_GLOBAL: "g", RATIO_MODE_NONE: "n", RATIO_MODE_TORRENT: "v"}.get(torrent.ratio_limit_mode, "")
		for row in ratio_option_rows(torrent.ratio_limit, selected, lambda value: build_call("ratioSet", nav_ctx, value),
									build_call("ratioAsk", nav_ctx), with_global=True):
			markup.row(*row)
	if client.supports_torrent_speed_limit:
		markup.row(
			InlineKeyboardButton(get_text("BUTTON_TORRENT_DOWN_LIMIT"), callback_data=build_call("tSpeedAsk", nav_ctx, "down")),
			InlineKeyboardButton(get_text("BUTTON_TORRENT_UP_LIMIT"), callback_data=build_call("tSpeedAsk", nav_ctx, "up")),
		)
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("info", torrent.id, filter_key, page)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	# Told by the rule it got, not by its trackers: the list of a manager and
	# the full torrent may name them differently (Deluge, qBittorrent)
	rule_tracker = tracker_limits.applied_tracker(torrent.id) if tracker_limits_supported() else None
	if rule_tracker:
		lines += ["", get_text("LIMITS_FROM_TRACKER", html.escape(rule_tracker))]
	return "\n".join(lines), markup


# ---------------------------------------------------------------------------
# LIMITS PER TRACKER
# ---------------------------------------------------------------------------
# A rule is applied to the torrents a tracker already has when it is changed
# (only the value that changed), and by the monitor to the ones that arrive
# (see tracker_limits for why each torrent gets it only once)

def tracker_limits_supported():
	return client.supports_ratio_limit or client.supports_torrent_speed_limit


def tracker_rule_ratio_label(ratio):
	if ratio is None:
		return get_text("BUTTON_RATIO_GLOBAL")
	return decimal(f"{ratio:g}") if ratio >= 0 else get_text("NO_LIMIT")


def tracker_rule_summary(rule):
	"""The values of a rule in a few characters, for its button"""
	parts = []
	if client.supports_ratio_limit and rule["ratio"] is not None:
		parts.append("⚖️ " + decimal(f"{rule['ratio']:g}") if rule["ratio"] >= 0 else "⚖️ ♾️")
	if client.supports_torrent_speed_limit and rule["down"] > 0:
		parts.append(f"🔽 {rule['down']}")
	if client.supports_torrent_speed_limit and rule["up"] > 0:
		parts.append(f"🔼 {rule['up']}")
	return " · ".join(parts) if parts else get_text("TRACKER_LIMITS_NONE_SET")


def apply_rule_fields(torrent_ids, rule, fields):
	if not torrent_ids:
		return
	if "ratio" in fields and client.supports_ratio_limit:
		client.set_ratio_limit(torrent_ids, rule["ratio"])
	for direction in ("down", "up"):
		if direction in fields and client.supports_torrent_speed_limit:
			client.set_torrent_speed_limit(torrent_ids, direction, rule[direction])


def tracker_rule_torrent_ids(tracker, torrents):
	"""Ids of the torrents that follow the rule of the tracker (or would, for a
	tracker that has none yet): the ones whose main ruled tracker it is"""
	current = tracker_limits.rules()
	current.setdefault(tracker, dict(tracker_limits.EMPTY_RULE))
	return [str(t.id) for t in torrents if tracker_limits.rule_tracker(t.trackers, current) == tracker]


def known_trackers():
	trackers = []
	for torrent in client.get_torrents():
		for tracker in torrent.trackers:
			if tracker not in trackers:
				trackers.append(tracker)
	return trackers


def tracker_from_key(key):
	"""The tracker of a button, among the ones with a rule and the ones in use"""
	tracker = tracker_limits.tracker_by_key(key)
	if tracker is None:
		tracker = tracker_limits.tracker_by_key(key, known_trackers())
	return tracker


def set_tracker_rule(tracker, field, value):
	"""Changes one value of the rule and applies it to the torrents the tracker
	already has. Returns how many got it"""
	rule = tracker_limits.set_field(tracker, field, value)
	try:
		torrents = client.get_torrents()
		ids = tracker_rule_torrent_ids(tracker, torrents)
		apply_rule_fields(ids, rule, [field])
	except TorrentClientError:
		# The rule is saved but its torrents may not have the new value, and
		# they are marked as having the rule already, so the monitor would
		# never give it to them. The change itself is left for the monitor to
		# finish, that field only: the rest of the rule, and the limits set by
		# hand on some of them, stay as they are
		with _rule_retries_lock:
			_rule_retries.setdefault(tracker, set()).add(field)
		raise
	tracker_limits.mark_applied(ids, tracker)
	# A fresh and whole list of the manager: the moment to forget torrents that are gone
	tracker_limits.prune(t.id for t in torrents)
	return len(ids)


def delete_tracker_rule(tracker, restore):
	"""Removes the rule; with restore, its torrents go back to the manager's
	ratio and no speed limits, for the values the rule had set. Returns how
	many were restored"""
	rule = tracker_limits.get_rule(tracker)
	restored = 0
	if restore and rule:
		fields = tracker_limits.non_default_fields(rule)
		ids = tracker_rule_torrent_ids(tracker, client.get_torrents())
		apply_rule_fields(ids, tracker_limits.EMPTY_RULE, fields)
		restored = len(ids) if fields else 0
	tracker_limits.delete_rule(tracker)
	return restored


# Rule changes the manager failed to apply: tracker -> fields. The monitor
# applies them on its next poll, as the change would have
_rule_retries = {}
_rule_retries_lock = threading.Lock()


def keep_hand_limit(torrent_id, fields):
	"""A limit set by hand on one torrent is its own. A torrent the rule of its
	tracker had not reached yet (it arrived after the last poll) gets the rest
	of the rule now and is marked as having it: the monitor would otherwise put
	the rule over the hand-set fields, and marking it without the rest would
	leave it without the rule's other limits for good"""
	if not tracker_limits_supported():
		return
	try:
		# From the listing, like the monitor that gives the rules: a manager can
		# name the tracker of a torrent differently there (Deluge lists
		# example.org for what the torrent itself calls tracker.example.org)
		torrent = next((t for t in client.get_torrents() if str(t.id) == str(torrent_id)), None)
		current = tracker_limits.rules()
		tracker = tracker_limits.rule_tracker(torrent.trackers, current) if torrent else None
		if torrent and not tracker:
			# The listing may not name the tracker yet (qBittorrent only lists
			# one that is working): the torrent itself has them all
			full = client.get_torrent(torrent_id)
			tracker = tracker_limits.rule_tracker(full.trackers, current) if full else None
		if not tracker or tracker_limits.applied_tracker(torrent_id) == tracker:
			return
		others = [f for f in tracker_limits.non_default_fields(current[tracker]) if f not in fields]
		apply_rule_fields([str(torrent_id)], current[tracker], others)
	except TorrentClientError as e:
		warning(f"Cannot give {torrent_id} the rest of the limits of its tracker: {e}")
		return
	tracker_limits.mark_applied([torrent_id], tracker)


def retry_failed_rule_changes(torrents):
	"""The rule changes that failed, applied as they would have been: the
	field changed, to every torrent that follows the rule"""
	# Copies: a change failing meanwhile adds its field to the set kept here,
	# and must still be there after this round
	with _rule_retries_lock:
		retries = {tracker: frozenset(fields) for tracker, fields in _rule_retries.items()}
	for tracker, fields in retries.items():
		rule = tracker_limits.get_rule(tracker)
		try:
			if rule:
				apply_rule_fields(tracker_rule_torrent_ids(tracker, torrents), rule, sorted(fields))
		except TorrentClientError as e:
			warning(f"Cannot apply the changed limits of the tracker {tracker} yet: {e}")
			continue
		with _rule_retries_lock:
			left = _rule_retries.get(tracker, set()) - fields
			if left:
				_rule_retries[tracker] = left
			else:
				_rule_retries.pop(tracker, None)


def apply_pending_tracker_limits(torrents):
	"""Gives the rule of their tracker to the torrents that did not get it yet:
	new ones, the ones added while the bot was down, and the ones whose tracker
	the manager did not know yet (a magnet before its first announce)"""
	retry_failed_rule_changes(torrents)
	for tracker, ids in tracker_limits.pending(torrents):
		rule = tracker_limits.get_rule(tracker)
		fields = tracker_limits.non_default_fields(rule)
		try:
			apply_rule_fields(ids, rule, fields)
		except PermanentTorrentError as e:
			warning(f"Cannot apply the limits of the tracker {tracker}, giving up on {len(ids)} torrents: {e}")
		except TorrentClientError as e:
			# Tried again on the next poll
			warning(f"Cannot apply the limits of the tracker {tracker} to {len(ids)} torrents: {e}")
			continue
		else:
			if fields:
				debug(f"Limits of the tracker {tracker} applied to {len(ids)} torrents")
				count_usage("auto_tracker_limits")
		tracker_limits.mark_applied(ids, tracker)


def tracker_rule_back(back_filter):
	"""Where the back button of a rule goes: the list of the tracker filter it
	was opened from, or the screen of the rules"""
	return build_call("list", back_filter, 0) if back_filter else settings_call("tlimits")


def build_tracker_rule_screen(tracker, back_filter="", done=None):
	key = tracker_limits.tracker_key(tracker)
	extra = (back_filter,) if back_filter else ()
	rule = tracker_limits.get_rule(tracker)
	shown = rule or tracker_limits.EMPTY_RULE
	count = len(tracker_rule_torrent_ids(tracker, client.get_torrents()))
	lines = []
	if done:
		lines += [done, ""]
	rows = []
	if client.supports_ratio_limit:
		rows.append([get_text("LIMIT_LABEL"), tracker_rule_ratio_label(shown["ratio"])])
	if client.supports_torrent_speed_limit:
		rows += [[get_text("LIMITS_DOWN"), speed_limit_text(shown["down"])], [get_text("LIMITS_UP"), speed_limit_text(shown["up"])]]
	lines += [get_text("TRACKER_LIMITS_RULE_TITLE", html.escape(tracker)), get_text("TRACKER_LIMITS_COUNT", count), rich_text.table(rows),
			get_text("TRACKER_LIMITS_RULE_HELP")]
	markup = InlineKeyboardMarkup()
	if client.supports_ratio_limit:
		ratio = shown["ratio"]
		selected = "g" if ratio is None else ("n" if ratio < 0 else "v")
		for row in ratio_option_rows(ratio if ratio is not None else -1, selected,
									lambda value: build_call("tlRatio", key, value, *extra),
									build_call("tlRatioAsk", key, *extra), with_global=True):
			markup.row(*row)
	if client.supports_torrent_speed_limit:
		markup.row(
			InlineKeyboardButton(get_text("BUTTON_TORRENT_DOWN_LIMIT"), callback_data=build_call("tlSpeedAsk", key, "down", *extra)),
			InlineKeyboardButton(get_text("BUTTON_TORRENT_UP_LIMIT"), callback_data=build_call("tlSpeedAsk", key, "up", *extra)),
		)
	if rule is not None:
		markup.row(InlineKeyboardButton(get_text("BUTTON_TRACKER_LIMITS_DELETE"), callback_data=build_call("tlDel", key, *extra), style=STYLE_DELETE))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=tracker_rule_back(back_filter)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return "\n".join(lines), markup


def build_tracker_rule_delete(tracker, back_filter=""):
	key = tracker_limits.tracker_key(tracker)
	extra = (back_filter,) if back_filter else ()
	count = len(tracker_rule_torrent_ids(tracker, client.get_torrents()))
	text = get_text("TRACKER_LIMITS_DELETE_ASK", html.escape(tracker), count)
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(InlineKeyboardButton(get_text("BUTTON_TRACKER_LIMITS_DELETE_RESTORE"), callback_data=build_call("tlDelOk", key, "1", *extra)))
	markup.add(InlineKeyboardButton(get_text("BUTTON_TRACKER_LIMITS_DELETE_KEEP"), callback_data=build_call("tlDelOk", key, "0", *extra)))
	markup.row(*back_close_row(build_call("tlRule", key, *extra)))
	return text, markup


def build_tracker_rule_pick():
	"""The trackers in use that have no rule yet, most used first"""
	current = tracker_limits.rules()
	counts = Counter()
	for torrent in client.get_torrents():
		for tracker in torrent.trackers:
			if tracker not in current:
				counts[tracker] += 1
	text = get_text("TRACKER_LIMITS_PICK")
	if not counts:
		text += f"\n\n{get_text('TRACKERS_EMPTY')}"
	markup = InlineKeyboardMarkup(row_width=1)
	rows = []
	for tracker, count in counts.most_common(MAX_TRACKER_BUTTONS):
		opened_by_name(markup, rows, "🌐", tracker, mover_count(count), build_call("tlRule", tracker_limits.tracker_key(tracker)))
	text += f"\n{rich_text.table(rows, figures=True)}"
	return text, settings_nav(markup, back=settings_call("tlimits"))


def build_settings_tracker_limits(page=0):
	"""The rules, a page at a time: Telegram refuses a keyboard of more than
	100 buttons, and every rule is one"""
	current = tracker_limits.rules()
	trackers = sorted(current)
	pages = max(1, math.ceil(len(trackers) / TRACKER_RULES_PER_PAGE))
	page = max(0, min(int(page), pages - 1))
	lines = [get_text("SETTINGS_TRACKER_LIMITS_TITLE"), "", settings_help(get_text("SETTINGS_TRACKER_LIMITS_HELP"), bool(current))]
	if not current:
		lines += ["", get_text("TRACKER_LIMITS_EMPTY")]
	markup = InlineKeyboardMarkup(row_width=1)
	rows = []
	start = page * TRACKER_RULES_PER_PAGE
	for tracker in trackers[start:start + TRACKER_RULES_PER_PAGE]:
		summary = tracker_rule_summary(current[tracker])
		opened_by_name(markup, rows, "🌐", tracker, summary, build_call("tlRule", tracker_limits.tracker_key(tracker)), label=f"🌐 {truncate(tracker, 28)} · {summary}")
	lines.append(rich_text.table(rows, figures=True))
	if pages > 1:
		markup.row(*pagination_row(page, pages, "tlPage"))
	markup.add(InlineKeyboardButton(get_text("BUTTON_TRACKER_LIMITS_ADD"), callback_data=build_call("tlAdd")))
	return "\n".join(lines), settings_nav(markup, back=settings_call("limits"))


def send_tracker_rule_screen(chat_id, thread_id, tracker, back_filter, done, message_id=None):
	"""After a typed value: back on the rule, as when a preset is pressed"""
	text, markup = build_tracker_rule_screen(tracker, back_filter, done=done)
	show_screen(chat_id, message_id, text, markup, thread_id=thread_id)


# ---------------------------------------------------------------------------
# DIRECTORIES
# ---------------------------------------------------------------------------

def get_known_dirs(in_use=None):
	"""Known directories: favorite dirs first, then the ones in use by the
	client (most used first) and the auto download dir. One written in two
	ways (Download Station tells its folders without the leading slash, and a
	favorite can be typed with it) is only there once, as the client tells it.
	in_use are the ones of the client, when they are already known"""
	if in_use is None:
		try:
			in_use = client.get_download_dirs()
		except TorrentClientError as e:
			warning(f"Cannot get download dirs: {e}")
			in_use = []
	as_told = {}
	for directory in in_use:
		as_told.setdefault(_same_key(directory), directory)
	dirs = {}
	for directory in [*(bot_settings.get("favorite_dirs") or []), *in_use, bot_settings.get("auto_download_dir")]:
		key = _same_key(directory)
		directory = (as_told.get(key) or directory or "").strip().rstrip("/")
		if directory:
			dirs.setdefault(key, directory)
	return list(dirs.values())


def _dir_above(path):
	"""The folder above one, "" when there is nothing above to go to: the root
	of a disk is not a folder, nor is what a shared folder is in"""
	above = _parent_dir(path)
	return above if above.strip(_SEPARATORS) else ""


def _dir_name(path):
	return _dir_key(path)[len(_parent_dir(path)):].lstrip(_SEPARATORS)


def _alphabetical(name):
	"""What names are sorted by: an accent does not send Ánime after Zombis"""
	bare = "".join(char for char in unicodedata.normalize("NFD", name) if not unicodedata.combining(char))
	return bare.casefold(), name


def _dir_and_above(path):
	"""A folder and all the ones above it, from the inside out"""
	path = _dir_key(path)
	while path.strip(_SEPARATORS):
		yield path
		path = _dir_above(path)


# ---------------------------------------------------------------------------
# FOLDER PICKER
# ---------------------------------------------------------------------------
# A folder is picked by browsing: a table whose folders open when tapped, ".."
# to go up, and a button that picks the one that is open. The bot does not see
# the disks, so what there is to browse are the known folders (get_known_dirs)
# and the ones above them. The ones above that nobody uses can be walked
# through but not picked: with the manager in Docker they may not be mounted,
# and what is moved there would be lost with the container.
#
# The buttons carry the folder they open or pick, never its place in the list:
# the second tap of a double one never opens or picks another

DIR_START = "-"  # In a button, the list the picker starts from instead of a folder


def open_dir_picker(title, choose, write, leave, intro="", extra=None, suggested=(), hint="", torrent_ids=(), pending_id=None):
	"""A new picker, as its id. choose is the callback prefix that takes the
	id of the folder picked, and write the one of the button to type a path,
	which takes where to come back to (see dir_picker_return). leave is the
	last row of every screen.
	Only in the screen it starts with: intro is what is said under the title,
	extra a button for not picking any, and suggested the folders the bot
	offers by itself, picked in one tap, with hint saying why.
	torrent_ids are the torrents being moved, whose folder is not picked
	again, and pending_id the torrent waiting to be added"""
	with _contexts_lock:
		now = time.time()
		# The question of a torrent still waiting for its folder can be answered any time
		for key in [k for k, v in dir_pickers.items() if now - v["ts"] > SEARCH_CONTEXT_TTL and v["pending_id"] not in pending_torrents]:
			del dir_pickers[key]
		picker_id = uuid.uuid4().hex[:6]
		dir_pickers[picker_id] = {
			"title": title, "choose": choose, "write": write, "leave": leave, "intro": intro, "extra": extra, "suggested": list(suggested),
			"hint": hint, "torrent_ids": {str(torrent_id) for torrent_id in torrent_ids}, "pending_id": pending_id,
			"pages": {},  # The page each folder was left on
			"new": [],  # The folders named in it, that nobody uses yet
			"known": [],  # The last ones the manager told, for when it does not answer
			"used_in": None,  # The message its folder was picked in, once it is
			"ts": now}
		return picker_id


def get_dir_picker(picker_id):
	with _contexts_lock:
		picker = dir_pickers.get(picker_id)
		if picker:
			picker["ts"] = time.time()
		return picker


def claim_dir_picker(picker, message_id):
	"""Whether this is the tap that picks: only the first one of a picker is,
	so a double tap never moves or adds twice"""
	with _contexts_lock:
		if picker["used_in"]:
			return False
		picker["used_in"] = message_id
		return True


def open_picker_of(question):
	"""(picker id, folder) a question was asked from, None when it was not
	asked from a picker, or nothing can be picked in it any more"""
	picker_id, folder_ref = (question or {}).get("picker") or (None, None)
	picker = get_dir_picker(picker_id)
	return (picker_id, folder_ref) if picker and not picker["used_in"] else None


def dir_picker_return(args):
	"""What a question asked from a picker keeps to go back to it, to the same
	folder. Nothing for a button from before there were pickers"""
	return {"picker": tuple(args[:2])} if len(args) > 1 else {}


def torrents_by_dir(torrents):
	"""How many torrents there are in each folder, counting the ones inside it"""
	counts = Counter()
	for directory, count in Counter(torrent.download_dir for torrent in torrents if torrent.download_dir).items():
		for folder in _dir_and_above(directory):
			counts[_same_key(folder)] += count
	return counts


def build_dir_picker(picker_id, picker, folder=None):
	"""The screen of a picker with that folder open, or the one it starts with"""
	try:
		torrents = client.get_torrents()
		known = picker["known"] = get_known_dirs(client.get_download_dirs())
	except TorrentClientError as e:
		if picker["torrent_ids"]:
			raise
		# A folder can be picked all the same, among the ones it had shown: an add waits for the manager
		warning(f"Cannot get the folders in use: {e}")
		torrents, known = None, picker["known"] or get_known_dirs(in_use=[])
	counts = torrents_by_dir(torrents) if torrents is not None else None
	if folder is None and len(known) == 1:
		folder = known[0]  # A list of one folder would only be a step more
	at_start = folder is None or (len(known) == 1 and same_dir(folder, known[0]))
	key = _same_key(folder) if folder else ""
	tree = {}
	for directory in known + picker["new"]:
		tree.setdefault(_same_key(directory), directory)
	usable = set(tree) | {_same_key(directory) for directory in picker["suggested"]}
	for directory in known + picker["new"]:
		for above in _dir_and_above(directory):
			tree.setdefault(_same_key(above), above)

	def ref(directory):
		return get_dir_id(directory) if directory else DIR_START

	markup = InlineKeyboardMarkup(row_width=1)
	paragraphs = [picker["title"]]

	def button_in_text(button):
		markup.add(button)
		return rich_text.button_row(button.text, button.callback_data, button.style)

	if at_start:
		if picker["intro"]:
			paragraphs.append(picker["intro"])
		if picker["extra"]:
			paragraphs.append(button_in_text(picker["extra"]))
		suggested = [directory for directory in picker["suggested"] if not folder or not same_dir(directory, folder)]
		if suggested:
			paragraphs.append("\n".join([picker["hint"], *(button_in_text(
				InlineKeyboardButton(f"✨ {truncate_dir(directory)}", callback_data=build_call("dirOk", picker_id, ref(directory)), style=STYLE_SUGGESTED)) for directory in suggested)]))

	moving = [torrent for torrent in torrents or [] if str(torrent.id) in picker["torrent_ids"]]
	is_here = bool(key and moving) and all(_same_key(torrent.download_dir) == key for torrent in moving)
	if folder:
		entries = sorted((path for path in tree.values() if key == _same_key(_dir_above(path))), key=lambda path: _alphabetical(_dir_name(path)))
		lines = [get_text("DIR_CURRENT", html.escape(folder))]
		if is_here:
			lines.append(get_text("DIR_ALREADY_HERE" if len(moving) == 1 else "DIR_ALL_ALREADY_HERE"))
		elif key not in usable:
			lines.append(get_text("DIR_NOT_USED"))
		if any(same_dir(folder, new) for new in picker["new"]) and not any(same_dir(folder, directory) for directory in known):
			lines.append(get_text("DIR_IS_NEW"))
		elif not entries:
			lines.append(get_text("DIR_NO_SUBFOLDERS"))
		paragraphs.append("\n".join(lines))
	else:
		entries = known
		paragraphs.append(get_text("DIR_ENTER" if known else "DIR_NONE_KNOWN"))

	rows = []
	if not at_start:
		# The first one on every page, as in the files of a torrent
		above = _dir_above(folder)
		name = _dir_name(above) if above else get_text("DIR_ALL")
		up_call = build_call("dirOpen", picker_id, ref(tree.get(_same_key(above))))
		rows.append([f"📁 {rich_text.button(parent_name(spaced_name(name)), up_call)}", ""])
		markup.add(InlineKeyboardButton(f"📁 {parent_name(name)}", callback_data=up_call))
	favorites = {_same_key(directory) for directory in bot_settings.get("favorite_dirs") or []}
	pages = max(1, math.ceil(len(entries) / MAX_DIR_BUTTONS))
	page = max(0, min(picker["pages"].get(key, 0), pages - 1))
	for directory in entries[page * MAX_DIR_BUTTONS:(page + 1) * MAX_DIR_BUTTONS]:
		figure = "-" if counts is None else mover_count(counts[_same_key(directory)])
		if folder:
			icon, name, shown = "📁", truncate(_dir_name(directory)), spaced_name(_dir_name(directory))
		else:
			icon, name = "⭐" if _same_key(directory) in favorites else "📂", truncate_dir(directory)
			shown = name
		opened_by_name(markup, rows, icon, shown, figure, build_call("dirOpen", picker_id, ref(directory)), label=f"{icon} {name} ({figure})")
	if pages > 1:
		markup.row(*pagination_row(page, pages, "dirOpen", picker_id, ref(folder)))

	if folder and key in usable and not is_here:
		markup.add(InlineKeyboardButton(get_text("BUTTON_DIR_CHOOSE"), callback_data=build_call("dirOk", picker_id, ref(folder)), style=STYLE_ON))
	write = InlineKeyboardButton(get_text("BUTTON_WRITE_DIR"), callback_data=build_call(*picker["write"], picker_id, ref(folder)))
	if folder and key in usable and client.supports_new_folders:
		markup.row(InlineKeyboardButton(get_text("BUTTON_NEW_DIR"), callback_data=build_call("dirNew", picker_id, ref(folder))), write)
	else:
		markup.row(write)
	markup.row(*picker["leave"])
	return "\n".join(part for part in ("\n\n".join(paragraphs), rich_text.table(rows, figures=True)) if part), markup


def show_dir_picker(chat_id, message_id, picker_id, folder_ref=DIR_START, thread_id=None):
	picker = get_dir_picker(picker_id)
	if picker is None:
		show_screen(chat_id, message_id, get_text("DIR_PICKER_EXPIRED"), back_close_markup(), thread_id=thread_id)
		return
	try:
		text, markup = build_dir_picker(picker_id, picker, get_dir_by_id(folder_ref) if folder_ref != DIR_START else None)
	except TorrentClientError as e:
		text, markup = client_error_text(e), InlineKeyboardMarkup(keyboard=[picker["leave"]])
	if picker["used_in"]:
		return  # Its folder was picked while the manager answered: what came of it is not painted over
	show_screen(chat_id, message_id, text, markup, thread_id=thread_id)


def ask_new_dir(chat_id, user_id, picker_id, picker, folder, thread_id=None, message_id=None, problem=""):
	"""Asks for the name of a new folder inside the open one"""
	question = get_text("NEW_DIR_ASK", html.escape(folder))
	ask_for_input(chat_id, user_id, "newDir", f"{question}\n\n{problem}" if problem else question, thread_id=thread_id, message_id=message_id,
				picker=(picker_id, get_dir_id(folder)), folder=folder, pending_id=picker["pending_id"])


def name_new_dir(chat_id, user_id, pending, name, thread_id=None, message_id=None):
	"""The answer to ask_new_dir: the new folder opens, to be picked. Nothing
	creates it until then, when the manager does on putting something in it"""
	picker_id, folder = pending["picker"][0], pending["folder"]
	picker = get_dir_picker(picker_id)
	if picker is None:
		show_dir_picker(chat_id, message_id, picker_id, thread_id=thread_id)
		return
	if name in (".", "..") or any(character in name for character in _SEPARATORS + "\n"):
		ask_new_dir(chat_id, user_id, picker_id, picker, folder, thread_id=thread_id, message_id=message_id, problem=get_text("NEW_DIR_INVALID"))
		return
	new = new_series_folder_in(folder, name)
	# Another name takes the place of the one before, unless it is inside it
	inside = {_same_key(above) for above in _dir_and_above(new)}
	picker["new"] = [directory for directory in picker["new"] if _same_key(directory) in inside] + [new]
	show_dir_picker(chat_id, message_id, picker_id, get_dir_id(new), thread_id=thread_id)


# ---------------------------------------------------------------------------
# SERIES FOLDERS
# ---------------------------------------------------------------------------
# A new episode is offered the folder where the rest of its series already is,
# found through the other torrents of the manager (see name_parser)

SERIES_SUGGESTIONS_MAX = 2  # Folders offered at most: more would only be noise

# Texts that open the block about the series folder at the end of an add
# message: the buttons under it rebuild the message without that block
SERIES_BLOCK_KEYS = ("SERIES_SUGGEST_ONE", "SERIES_SUGGEST_MANY", "SERIES_PLACED", "SERIES_PLACED_NEW", "SERIES_MOVING")


# What makes a video an episode when the torrent name does not say it: an
# S01E02 or 1x02 marker. 'T1', 'Cap.101' or 'Parte 1' alone are as often
# the parts of a movie saga or a documentary
_EPISODE_MARKER = re.compile(r"(?i)(?:^|[^a-z0-9])(?:s\d{1,2}\s*e\d{1,3}|\d{1,2}x\d{2,3})(?:[^a-z0-9]|$)")
# Folders whose videos are extras of the torrent, never its episodes
_EXTRAS_FOLDER = re.compile(r"(?i)(?:^|/)(?:extras?|bonus|featurettes?|specials?|behind the scenes|deleted scenes|trailers?|samples?)/")


# Words a torrent name may carry after the show without being another show
# ('Twin Peaks Complete 1080p'). Anything else ('World Beyond', 'Series
# Pack') leaves the doubt, and a doubt keeps the torrent where it was
_NAME_LEFTOVERS = {"complete", "completa", "completo", "integral", "uhd", "4k", "hdr", "x264", "x265", "h264", "h265",
	"hevc", "bluray", "bdrip", "brrip", "webrip", "webdl", "web", "dl", "hdtv", "remux", "480p", "576p", "720p",
	"1080p", "2160p"}
# Tags a whole pack may carry in every file name ('S01E01 - Castellano.mkv'):
# never the name of a show
_TAG_TITLES = {"castellano", "espanol", "spanish", "latino", "vose", "vos", "vo", "dual", "english", "ingles", "multi",
	"subs", "subtitulado", "subtitulos", "final", "capitulo", "episodio", "episode", "part", "parte", "pilot",
	"proper", "repack"}


def series_name(name, files=None):
	"""The name that tells which series a torrent is: its own when it says
	(Show.S01E02, Show - Temporada 1), otherwise one made from the videos
	inside, when every one of them is an episode of the show the torrent is
	named after: 'Twin Peaks' holding 1x01 - Twin Peaks.mkv... is that series,
	seasons included ('Twin Peaks S01-S03'). Any doubt (a movie with extras, a
	mixed pack, a tag for a title, no files known yet) keeps its name, and so
	the torrent goes where it was going"""
	name = name or ""
	if series_identity(name) is not None or not files:
		return name
	try:
		return _series_name_from_files(name, tuple(files))
	except Exception as e:
		# A file name the parser chokes on must not take the add down
		warning(f"Cannot tell the series of {name} from its files: {e}")
		return name


@functools.lru_cache(maxsize=64)
def _series_name_from_files(name, files):
	"""series_name for a torrent whose name does not say it. Cached: a pack
	of thousands of files is asked about more than once per add"""
	videos = [file_basename(path) for path in files
			if is_video_file(path) and not is_sample_file(path) and not _EXTRAS_FOLDER.search(path)]
	# Every video an episode (S01E02 or 1x02, not of season 0, which is where
	# the extras of a movie get numbered), at least two of them
	identities = []
	for video in videos:
		identity = series_identity(video) if _EPISODE_MARKER.search(video) else None
		if identity is None or not identity["season"]:
			return name
		identities.append(identity)
	if len(identities) < 2 or len({identity["key"] for identity in identities}) != 1:
		return name
	key = identities[0]["key"]
	# The torrent name has to be that show: what the videos say alone may be
	# a tag every file carries, and a name that is the show and more may be
	# another one ('The Walking Dead World Beyond')
	if key in _TAG_TITLES:
		return name
	from_name = _as_show(name)
	if not from_name or not _same_show(from_name["key"], key):
		return name
	title = from_name["title"] if from_name["key"] == key else identities[0]["title"]
	years = {identity["year"] for identity in identities if identity["year"]} or ({from_name["year"]} if from_name["year"] else set())
	if len(years) > 1:
		return name
	if years:
		title = f"{title} ({years.pop()})"
	seasons = sorted({identity["season"] for identity in identities})
	if len(seasons) == 1:
		return f"{title} S{seasons[0]:02d}"
	return f"{title} S{seasons[0]:02d}-S{seasons[-1]:02d}"


def _as_show(text):
	"""What series_identity makes of text taken as the name of a show, or None"""
	text = " ".join(re.sub(r"[._]+", " ", text or "").split())
	return series_identity(f"{text} S01E01") if text else None


def _same_show(found_key, key):
	"""Whether a torrent name, as a show key, is the show of key: the same,
	or the same followed only by words of _NAME_LEFTOVERS or a year ('twin
	peaks complete 1080p' is Twin Peaks; 'the walking dead world beyond' is
	not The Walking Dead)"""
	if found_key == key:
		return True
	if not found_key.startswith(key + " "):
		return False
	rest = found_key[len(key) + 1:].split()
	return all(word in _NAME_LEFTOVERS or re.fullmatch(r"(19|20)\d\d", word) for word in rest)


def torrent_series_name(torrent):
	"""series_name of a torrent in the manager, with the files it reports"""
	files = [path for path, _size, _done in torrent.files] if torrent.files else None
	return series_name(torrent.name, files)


def series_candidates(name, exclude_id=None, current_dir=None):
	"""Folders the series of name already lives in, best first, as (dir, named).
	Empty when name is not a series, the manager has nothing of it, or they
	could not be looked for (see series_lookup to tell that apart)"""
	return series_lookup(name, exclude_id, current_dir) or []


def series_lookup(name, exclude_id=None, current_dir=None):
	"""series_candidates, but None when the folders could not be looked for
	(the manager did not answer, the parser failed): "nowhere" and "could
	not tell" are not the same for a series about to get a new folder"""
	if series_identity(name) is None:
		return []
	try:
		torrents = client.get_torrents()
	except TorrentClientError as e:
		warning(f"Cannot look for the series folder of {name}: {e}")
		return None
	others = []
	for torrent in torrents:
		if str(torrent.id) == str(exclude_id) or not torrent.download_dir:
			continue
		others.append((torrent.name, torrent.download_dir, added_timestamp(torrent.added_date)))
	try:
		return series_dir_candidates(name, others, known_dirs=bot_settings.get("favorite_dirs") or [],
									current_dir=current_dir, generic_dirs=with_and_without_slash(generic_dirs()))
	except Exception as e:
		# A folder name the parser chokes on must not take the add, move or
		# series screens down with it: nothing is suggested instead
		warning(f"Cannot work out the series folder of {name}: {e}")
		return None


def _series_root(name, directory):
	"""The folder holding the folder of the series of name, when directory is
	that series folder (or a season folder inside it). None otherwise"""
	directory = _dir_key(directory)
	if not _named_after(name, directory):
		return None
	parent = _parent_dir(directory)
	if parent and _named_after(name, parent):
		parent = _parent_dir(parent)
	return parent or None


def generic_dirs(strict=False):
	"""Where anything lands before being sorted: the automatic download folder
	and the default one of the manager. strict: None when the manager does not
	tell its default one, instead of leaving it out"""
	generic = [bot_settings.get("auto_download_dir")]
	try:
		generic.append(client.get_default_download_dir())
	except TorrentClientError:
		if strict:
			return None
	return [_dir_key(d) for d in generic if d]


def _dir_key(path):
	"""A folder as it is compared: without its trailing separator, which a
	Windows Deluge writes as a backslash. "/" stays "/" """
	path = (path or "").strip()
	return path.rstrip("/\\") or path[:1]


def _same_key(path):
	"""What two folders are the same one by. Download Station tells its
	folders without the leading slash (DESCARGAS/SERIES) and takes them
	either way, so a folder typed as /DESCARGAS/SERIES is that one too"""
	return _dir_key(path).lstrip("/")


def same_dir(a, b):
	return _same_key(a) == _same_key(b)


def with_and_without_slash(dirs):
	"""Each folder of dirs both with and without its leading slash, for the
	comparisons done in name_parser, which take a folder as written"""
	variants = []
	for directory in dirs:
		bare = _dir_key(directory).lstrip("/")
		for variant in (bare, "/" + bare):
			if bare and variant not in variants:
				variants.append(variant)
	return variants


def added_timestamp(added_date):
	"""When a torrent was added as a unix number, 0 when unknown. Every
	manager reports a unix number; a datetime is taken too"""
	if not added_date:
		return 0
	try:
		return added_date.timestamp() if hasattr(added_date, "timestamp") else float(added_date)
	except (OverflowError, OSError, TypeError, ValueError):
		return 0


def series_dirs(name, exclude_id=None, current_dir=None):
	"""The folders worth offering for name, see series_candidates"""
	return [d for d, _named in series_candidates(name, exclude_id, current_dir)][:SERIES_SUGGESTIONS_MAX]


def series_hint(name, suggested):
	"""The line that explains the ✨ buttons of a folder picker"""
	identity = series_identity(name)
	if not suggested or identity is None:
		return ""
	return get_text("SERIES_DIR_HINT", html.escape(identity["title"]))


def auto_move_series_enabled(external=False):
	"""The series go straight to their folder only when the bot adds without
	asking: when it asks, the folder is offered first and that is enough"""
	if not bot_settings.get("auto_download") or not bot_settings.get("auto_move_series"):
		return False
	return bool(bot_settings.get("auto_move_series_external")) if external else True


# Characters no folder name can carry on some of the systems behind a manager
# (Windows Deluge, SMB shares of a NAS), dropped from the name of a new one
_FOLDER_UNSAFE = re.compile(r'[\\/:*?"<>|]+')
_SEPARATORS = "/\\"  # Of a path, a Windows Deluge using backslashes


def new_series_folder(name):
	"""The folder a series nobody has yet would get: one named after it
	("Title (Year)", the way the series folders are recognised) inside the
	folder for new series. None without that folder or a usable title"""
	identity = series_identity(name)
	if not (bot_settings.get("new_series_dir") or "").strip() or identity is None:
		return None
	title = " ".join(_FOLDER_UNSAFE.sub(" ", identity["title"] or "").split()).strip(". ")
	if not title:
		return None
	if identity["year"]:
		title = f"{title} ({identity['year']})"
	return new_series_folder_in(bot_settings.get("new_series_dir"), title)


def new_series_folder_in(base, title):
	"""base/title, whatever separator base ends with ("/" stays the root)"""
	base = _dir_key(base).rstrip(_SEPARATORS)
	# A Windows folder (D:\\Series) gets its own separator
	separator = "\\" if "\\" in base and "/" not in base else "/"
	return base + separator + title


# New series folders given out lately, {folder: when}: an episode of the same
# series added right after (two sent at once) does not see the first one in
# the manager yet, and would be told as a new series too
_new_series_given = {}
_new_series_lock = threading.Lock()
NEW_SERIES_MEMORY = 600  # Seconds a new series folder counts as given out


def claim_new_series_folder(target):
	"""(folder, new): target and True the first time it is given out as the
	folder of a new series; the folder given out a moment ago and False when
	it already was, written as it was then (Friends, not friends)"""
	now = time.time()
	with _new_series_lock:
		for folder in [f for f, ts in _new_series_given.items() if now - ts > NEW_SERIES_MEMORY]:
			del _new_series_given[folder]
		# Friends and friends are one folder: two episodes of it sent at once
		# must not get one each
		for given in _new_series_given:
			if _dir_key(given).lstrip("/").casefold() == _dir_key(target).lstrip("/").casefold():
				return given, False
		_new_series_given[target] = now
		return target, True


def release_new_series_folder(folder):
	"""A new series folder given out that ended up with nothing in it (the
	add failed, or was undone): the next episode is new again"""
	with _new_series_lock:
		for given in [f for f in _new_series_given if same_dir(f, folder)]:
			del _new_series_given[given]


def has_video(files):
	"""Whether a list of file paths holds a video. None (not known yet, a
	magnet without its metadata) counts as yes: the name is all there is"""
	return files is None or any(is_video_file(path) for path in files)


def series_target(name, exclude_id=None, current_dir=None, files=None):
	"""Where a series goes without asking, as (folder, new): the only folder
	named after it, or, when it is nowhere at all, a new one in the folder for
	new series (new=True) when it is in one of the generic_dirs and has a
	video (a soundtrack named 'Show S01' is no episode). (None, False) when it
	stays where it is: not a series, already there, or a doubt the user is
	asked about instead. (None, None) when it could not be told: the manager
	or the parser failed while looking for the series"""
	# Looked for without current_dir: with it, a torrent already in the folder
	# of its series finds no folder either, and would look like a new series
	candidates = series_lookup(name, exclude_id=exclude_id)
	if candidates is None:
		# Not knowing where the series is never makes it a new one
		return None, None
	current = _dir_key(current_dir)
	if candidates:
		# What series_candidates does with current_dir
		if same_dir(candidates[0][0], current):
			return None, False
		return series_auto_dir([c for c in candidates if not same_dir(c[0], current)]), False
	# A new series only leaves the folders where everything lands before being
	# sorted: anywhere else (its own folder, one another app keeps...) someone
	# chose to put it there
	target = new_series_folder(name)
	if target is None or not has_video(files):
		return None, False
	generic = generic_dirs(strict=True)
	if generic is None:
		return None, None
	if current and not any(same_dir(current, d) for d in generic):
		return None, False
	taken = new_series_folder_taken(name, exclude_id)
	if taken is None:
		return None, None
	if len(taken) > 1:
		# Two packs it may be part of: asked, never guessed
		return None, False
	if taken:
		# A pack of it is there already, named so that it was not found as
		# the series: the episode joins it, not new
		return taken[0], False
	return claim_new_series_folder(target)


def new_series_folder_taken(name, exclude_id=None):
	"""The folder inside the folder for new series that already holds this
	series, or None. A pack named just 'Twin Peaks' says nothing by its name,
	and a listing of the manager carries no files, so it is not found as the
	series it is: its folder is looked for by name ('Twin Peaks (1990)' for a
	Twin Peaks episode, any case), and only counts when the files of a
	torrent in it say it is that series. A movie named like the show in there
	is not it.
	Returns a list of the folders found: more than one is a doubt (the show
	of 1978 and the one of 2004, for an episode without a year). None when
	the manager could not be read"""
	base = (bot_settings.get("new_series_dir") or "").strip()
	identity = series_identity(name)
	if not base or identity is None:
		return []
	try:
		torrents = client.get_torrents()
	except TorrentClientError:
		return None
	found = []
	for torrent in torrents:
		if str(torrent.id) == str(exclude_id) or not torrent.download_dir:
			continue
		folder = _dir_key(torrent.download_dir)
		if not same_dir(_parent_dir(folder), base):
			# A season folder inside the folder of the series
			folder = _parent_dir(folder)
			if not folder or not same_dir(_parent_dir(folder), base):
				continue
		if any(same_dir(folder, known) for known in found) or not _named_after(name, folder):
			continue
		try:
			full = client.get_torrent(torrent.id)
		except TorrentClientError:
			return None
		if full is not None and not full.files:
			# The manager did not tell its files: not knowing decides nothing
			return None
		other = series_identity(torrent_series_name(full)) if full else None
		if other is not None and other["key"] == identity["key"] and not (
				identity["year"] and other["year"] and identity["year"] != other["year"]):
			found.append(folder)
	return found


def series_auto_target(pending, current_dir=None, name=None):
	"""Where a torrent about to be added goes without asking, as (folder,
	new), see series_target: only with the automatic move on. name is its
	pending_series_name, when already worked out"""
	if not auto_move_series_enabled():
		return None, False
	if name is None:
		name = pending_series_name(pending)
	return series_target(name, current_dir=current_dir, files=torrent_data_files(pending.get("data")))


def series_suggestion(torrent, current_dir):
	"""The block that offers the series folder to a torrent that was added
	somewhere else, with its buttons: (text, markup), or (None, None) when
	there is nothing to offer. An auto managed torrent takes its folder from
	its category, and moving it by hand would drop it out of that"""
	if torrent.auto_managed:
		return None, None
	name = torrent_series_name(torrent)
	identity = series_identity(name)
	if identity is None:
		return None, None
	dirs = series_dirs(name, exclude_id=torrent.id, current_dir=current_dir)
	if not dirs:
		return None, None
	title = html.escape(identity["title"])
	if len(dirs) == 1:
		text = get_text("SERIES_SUGGEST_ONE", html.escape(dirs[0]), title)
	else:
		text = get_text("SERIES_SUGGEST_MANY", title)
	markup = InlineKeyboardMarkup(row_width=1)
	for directory in dirs:
		markup.add(InlineKeyboardButton(get_text("BUTTON_SERIES_MOVE", truncate_dir(directory)),
										callback_data=build_call("serMove", torrent.id, get_dir_id(directory)), style=STYLE_SUGGESTED))
	markup.add(InlineKeyboardButton(get_text("BUTTON_CANCEL"), callback_data=build_call("serDrop")))
	count_usage("auto_series_suggestion")
	return text, markup


def series_placed(torrent_id, title, previous_dir, new=False):
	"""The block that tells a torrent went straight to the folder of its
	series (a new one for a series that had none), with the button that sends
	it where it would have gone instead and the one that leaves it there and
	takes both buttons away"""
	text = get_text("SERIES_PLACED_NEW" if new else "SERIES_PLACED", html.escape(title))
	markup = None
	if previous_dir:
		markup = InlineKeyboardMarkup()
		markup.row(InlineKeyboardButton(get_text("BUTTON_SERIES_UNDO"), callback_data=build_call("serUndo", torrent_id, get_dir_id(previous_dir))),
				InlineKeyboardButton(get_text("BUTTON_SERIES_KEEP"), callback_data=build_call("serKeep")))
	return text, markup


# The two questions an add message can carry, each with its own buttons:
# answering one leaves the other as it was
SERIES_COMMANDS = ("serMove", "serDrop", "serUndo", "serKeep")
ADD_REPLACE_COMMANDS = ("addRep", "addRepNo")


def starts_as(block, text_key):
	"""Whether a block of a message is the text of that key, whatever tags it
	has: the ones sent by an older version had others"""
	start = rich_text.without_tags(get_text(text_key).split("$", 1)[0]).strip()
	return bool(start) and rich_text.without_tags(block).startswith(start)


def without_series_block(message_html):
	"""The add message without its block about the series folder (the text
	of the buttons being pressed), read back from what Telegram shows"""
	blocks = (message_html or "").split("\n\n")
	for index in range(len(blocks) - 1, 0, -1):
		if any(starts_as(blocks[index], key) for key in SERIES_BLOCK_KEYS):
			return "\n\n".join(blocks[:index])
	return message_html or ""


# In a row of its table, which in a plain message is a line, or as an older version wrote it
_DIR_LINE = re.compile(r"(📂 (?:[^<]*</td><td>|[^<\n]*: )?<code>)[^<]*(?=</code>)")


def with_dir_line(message_html, new_dir):
	"""The add message with its folder being new_dir: the message always
	tells where the torrent is, never how it got there"""
	return _DIR_LINE.sub(lambda match: match.group(1) + html.escape(new_dir, quote=False), message_html, count=1)


def place_series_from_message(chat_id, message_id, message_html, torrent_id, dir_id, kept=None):
	"""A button under an add message sends the torrent to dir_id: the message
	itself is updated, showing the new folder in its 📂 line. kept are the
	buttons of the other question of the message, still to be answered"""
	base = without_series_block(message_html)

	def wrap(text):
		return f"{base}\n\n{text}" if base else text

	new_dir = get_dir_by_id(dir_id)
	if new_dir is None:
		edit_message(chat_id, message_id, wrap(get_text("SERIES_EXPIRED")), kept)
		return
	torrent = client.get_torrent(torrent_id)
	if torrent is None:
		edit_message(chat_id, message_id, wrap(get_text("TORRENT_NOT_FOUND")))
		return
	if torrent.download_dir:
		# Undone: the next episode finds that folder empty, a new series again
		release_new_series_folder(torrent.download_dir)
	progress_text = wrap(get_text("SERIES_MOVING", html.escape(new_dir)))
	success_text = with_dir_line(base, new_dir) if base else get_text("SERIES_MOVED", html.escape(new_dir))
	deliver_move_order(chat_id, [torrent_id], new_dir, progress_text, success_text, message_id=message_id, wrap=wrap, reply_markup=kept)


# ---------------------------------------------------------------------------
# SETTINGS
# ---------------------------------------------------------------------------

def auto_dir_label():
	"""How the automatic download directory reads, or that the one of the
	torrent manager is used when there is none set"""
	auto_dir = bot_settings.get("auto_download_dir")
	return f"<code>{html.escape(auto_dir)}</code>" if auto_dir else get_text("AUTO_DIR_CLIENT_DEFAULT")


def auto_category():
	"""The configured automatic category, or an empty string when there is none.
	A category deleted in the manager since it was picked is not usable, and
	silently adding torrents to a category that no longer exists is worse than
	falling back to the directory"""
	category = bot_settings.get("auto_category") or ""
	if not category or not client.supports_categories:
		return ""
	if category not in [name for name, _ in get_known_categories()]:
		warning(f"The automatic category '{category}' no longer exists in the torrent manager")
		return ""
	return category


def auto_category_label():
	category = bot_settings.get("auto_category")
	return f"<b>{html.escape(category)}</b>" if category else get_text("AUTO_CATEGORY_NONE")


def auto_rename_label():
	"""What the automatic rename touches, so the two options under it read as
	what they are: independent scopes that add up"""
	if not bot_settings.get("auto_rename"):
		return get_text("DISABLED")
	scope = get_text("AUTO_RENAME_SCOPE_FILES" if bot_settings.get("auto_rename_files") else "AUTO_RENAME_SCOPE_TORRENT")
	source = get_text("AUTO_RENAME_SOURCE_ALL" if bot_settings.get("auto_rename_external") else "AUTO_RENAME_SOURCE_BOT")
	return get_text("SETTINGS_AUTO_RENAME_ON", scope, source)


def auto_move_series_label():
	"""Whether the series go straight to their folder, and which torrents"""
	if not auto_move_series_enabled():
		return get_text("DISABLED")
	source = get_text("AUTO_RENAME_SOURCE_ALL" if auto_move_series_enabled(external=True) else "AUTO_RENAME_SOURCE_BOT")
	return get_text("SETTINGS_AUTO_MOVE_SERIES_ON", source)


def _named_after(torrent_name, directory):
	"""Whether directory is named after the series of torrent_name (or is a
	season folder inside one)"""
	try:
		found = series_dir_candidates(torrent_name, [(torrent_name, directory, 0)])
	except Exception:
		return False
	return bool(found and found[0][1])


def _parent_dir(path):
	path = _dir_key(path)
	cut = max(path.rfind("/"), path.rfind("\\"))
	return path[:cut] if cut > 0 else ""


def series_of_folder(directory):
	"""The title of the series directory is the folder of (named after it, or
	a season folder inside one), going by the series in the manager. None for
	a folder of no series, or when the manager cannot be read"""
	try:
		torrents = client.get_torrents()
	except TorrentClientError:
		return None
	directory = _dir_key(directory)
	for torrent in torrents:
		identity = series_identity(torrent.name)
		if identity is not None and _named_after(torrent.name, directory):
			return identity["title"]
	return None


def series_parent_dirs():
	"""The folders that hold the folders of the series in the manager (where
	the user keeps their series), the most used first: what the folder for new
	series most likely is"""
	try:
		torrents = client.get_torrents()
	except TorrentClientError:
		return []
	counts = {}
	for torrent in torrents:
		if not torrent.download_dir or series_identity(torrent.name) is None:
			continue
		parent = _series_root(torrent.name, torrent.download_dir)
		if parent:
			counts[parent] = counts.get(parent, 0) + 1
	return sorted(counts, key=lambda d: (-counts[d], d))[:SERIES_SUGGESTIONS_MAX]


def new_series_dir_problem(directory):
	"""Why directory looks like a wrong folder for new series, as the text
	that warns about it, or None. The folder of one series would get every new
	series inside it; the download folder is where they are now"""
	example = html.escape(new_series_folder_in(directory, "The Bear"))
	title = series_of_folder(directory)
	if title:
		return get_text("NEW_SERIES_DIR_LOOKS_SERIES", html.escape(directory), html.escape(title), example)
	if any(same_dir(directory, d) for d in generic_dirs()):
		return get_text("NEW_SERIES_DIR_LOOKS_GENERIC", html.escape(directory), example)
	return None


def new_series_dir_warning(directory, problem):
	"""The screen that stops a doubtful folder for new series from being
	saved, with the way to pick another one or to use it anyway"""
	dir_id = get_dir_id(directory)
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(InlineKeyboardButton(get_text("BUTTON_NEW_SERIES_DIR_OTHER"), callback_data=build_call("newSerMenu", 0)))
	markup.add(InlineKeyboardButton(get_text("BUTTON_NEW_SERIES_DIR_FORCE"), callback_data=build_call("newSerForce", dir_id)))
	markup.row(*back_close_row(settings_call("add")))
	return f"⚠️ {problem}", markup


def new_series_dir_label():
	"""Where a series with no folder yet goes"""
	base = bot_settings.get("new_series_dir")
	if not base:
		return get_text("NEW_SERIES_DIR_NONE")
	return get_text("NEW_SERIES_DIR_SET", html.escape(base))


# The settings are a main screen with one row per section and a screen per
# section, all painted on the same message: every screen ends with a way
# back to the one it came from and a way out

# Screen each toggle lives in, so pressing it repaints that same screen
SETTING_SCREENS = {
	"notify_completed": "notify", "notify_errors": "notify", "notify_external_added": "notify",
	"low_space_warning": "notify", "notify_ratio_reached": "notify",
	"auto_download": "add", "auto_move_series": "add", "auto_move_series_external": "add",
	"auto_rename": "rename", "auto_rename_files": "rename", "auto_rename_external": "rename",
	"auto_replace": "replace", "replace_enabled": "replace", "replace_suggest": "replace", "auto_remove_ratio": "limits", "notify_auto_removed": "notify",
	"auto_mover": "mover",
}


def auto_remove_ratio_enabled():
	return client.supports_ratio_limit and bool(bot_settings.get("auto_remove_ratio"))


def available_notices():
	"""The notices this manager can give. Where the ratio limit stops a
	torrent, there is one notice or the other: with the automatic removal on
	the torrent is gone, so the notice offering to keep it seeding gives way
	to the one telling it was removed"""
	notices = ["notify_completed", "notify_errors", "notify_external_added", "low_space_warning"]
	if client.supports_ratio_limit:
		notices.append("notify_auto_removed" if auto_remove_ratio_enabled() else "notify_ratio_reached")
	return notices


def settings_call(screen="main"):
	return build_call("settings", screen)


def settings_nav(markup, back=None):
	"""The last row of a settings screen: one step back, and out"""
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=back or settings_call()),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return markup


def settings_help(text, in_use):
	"""What a setting is for: in sight until it is in use, and folded from
	then on, when what matters is how it is"""
	return rich_text.folded(get_text("HELP_FOLDED"), text) if in_use else text


def toggle_button(setting_key, text_key, prefix=""):
	return option_button(f"{prefix}{get_text(text_key)}", bot_settings.get(setting_key), build_call("toggleSetting", setting_key))


def limit_text(value, enabled):
	return speed_text(value) if enabled else get_text("NO_LIMIT")


def speed_label(settings):
	"""How the speed reads in one line of the main screen"""
	if client.supports_alt_speed and settings["alt_speed_enabled"]:
		return get_text("SPEED_VALUE_ALT")
	if not settings["speed_limit_down_enabled"] and not settings["speed_limit_up_enabled"]:
		return get_text("NO_LIMIT")
	return get_text("SPEED_VALUE_LIMITS", limit_text(settings["speed_limit_down"], settings["speed_limit_down_enabled"]),
					limit_text(settings["speed_limit_up"], settings["speed_limit_up_enabled"]))


def limits_row_label(settings):
	"""The limits in force in one line of the main screen: only the ones there are"""
	parts = []
	if client.supports_alt_speed and settings["alt_speed_enabled"]:
		parts.append(get_text("SPEED_VALUE_ALT"))
	else:
		parts += [f"{arrow} {limit_text(settings[f'speed_limit_{direction}'], True)}" for direction, arrow in (("down", "🔽"), ("up", "🔼"))
				if settings[f"speed_limit_{direction}_enabled"]]
	if client.supports_ratio_limit:
		ratio = client.get_global_ratio_limit()
		if ratio >= 0:
			parts.append(f"⚖️ {decimal(f'{ratio:g}')}")
	if tracker_limits_supported() and tracker_limits.rules():
		parts.append(f"📌 {len(tracker_limits.rules())}")
	return " · ".join(parts) if parts else get_text("LIMITS_ROW_NONE")


def build_settings_main():
	settings = client.get_settings()
	markup = InlineKeyboardMarkup(row_width=1)

	def row(text, call, on=None):
		"""on: for what is just on or off, told by its color"""
		markup.add(InlineKeyboardButton(text, callback_data=call) if on is None else option_button(text, on, call))

	row(get_text("SETTINGS_ROW_LIMITS", limits_row_label(settings)), settings_call("limits"))
	notices = available_notices()
	enabled_notices = sum(1 for key in notices if bot_settings.get(key))
	row(get_text("SETTINGS_ROW_NOTIFY", enabled_notices, len(notices)), settings_call("notify"))
	add_mode = "ADD_MODE_AUTO" if bot_settings.get("auto_download") else "ADD_MODE_ASK"
	row(get_text("SETTINGS_ROW_ADD", get_text(add_mode)), settings_call("add"))
	if client.supports_rename:
		row(get_text("SETTINGS_ROW_RENAME"), settings_call("rename"), on=auto_rename_enabled())
	row(get_text("SETTINGS_ROW_REPLACE", replace_row_label()), settings_call("replace"), on=replace_enabled())
	row(get_text("SETTINGS_ROW_FAV_DIRS", len(bot_settings.get("favorite_dirs") or [])), build_call("favDirsMenu"))
	row(get_text("SETTINGS_ROW_MOVER"), settings_call("mover"), on=auto_mover_enabled())
	row(get_text("SETTINGS_ROW_TELEMETRY"), build_call("telemetryMenu"), on=telemetry_on())
	settings_nav(markup, back=build_call("dashboard"))
	lines = [get_text("SETTINGS_TITLE", settings["version"]), "",
			get_text("SETTINGS_DEFAULT_DIR", html.escape(settings["download_dir"]))]
	return "\n".join(lines), markup


def build_settings_limits():
	"""The limits of the manager (speed and ratio) and the ones per tracker"""
	settings = client.get_settings()
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(InlineKeyboardButton(get_text("SETTINGS_ROW_SPEED", speed_label(settings)), callback_data=settings_call("speed")))
	if client.supports_ratio_limit:
		markup.add(InlineKeyboardButton(get_text("SETTINGS_ROW_RATIO", global_ratio_label(client.get_global_ratio_limit())),
										callback_data=settings_call("ratio")))
	if tracker_limits_supported():
		markup.add(InlineKeyboardButton(get_text("SETTINGS_ROW_TRACKER_LIMITS", len(tracker_limits.rules())),
										callback_data=settings_call("tlimits")))
	lines = [get_text("SETTINGS_LIMITS_TITLE"), "", get_text("SETTINGS_LIMITS_HELP")]
	if client.supports_ratio_limit:
		markup.add(toggle_button("auto_remove_ratio", "BUTTON_SETTING_AUTO_REMOVE_RATIO"))
		lines += ["", get_text("SETTINGS_AUTO_REMOVE_RATIO_ON" if auto_remove_ratio_enabled() else "SETTINGS_AUTO_REMOVE_RATIO_OFF")]
	return "\n".join(lines), settings_nav(markup)


SPEED_PRESETS = (500, 1000, 5000)  # KB/s (shown as 500 KB/s, 1 MB/s and 5 MB/s) offered with a button for each limit of the manager
TURTLE_PRESETS = (50, 100, 500)  # ...and for the ones of the turtle mode, which is there to go slower


def build_settings_speed():
	"""The speed of the manager: the turtle mode and the limit of each
	direction, every button telling what there is. Each limit opens its own
	screen, like the ratio does"""
	settings = client.get_settings()
	lines = [get_text("SETTINGS_SPEED_TITLE"), "", get_text("SETTINGS_SPEED_HELP")]
	markup = InlineKeyboardMarkup(row_width=1)
	if client.supports_alt_speed:
		turtle = settings["alt_speed_enabled"]
		lines += ["", get_text("SETTINGS_ALT_SPEED", get_text("ENABLED") if turtle else get_text("DISABLED")),
				rich_text.table([[get_text(key), limit_text(settings[f"speed_limit_{direction}"], settings[f"speed_limit_{direction}_enabled"]),
								speed_text(settings[f"alt_speed_{direction}"])] for key, direction in (("LIMITS_DOWN", "down"), ("LIMITS_UP", "up"))],
								header=["", get_text("SPEED_COLUMN_NORMAL"), get_text("SPEED_COLUMN_TURTLE")])]
		markup.add(option_button(get_text("BUTTON_TOGGLE_ALT_SPEED"), turtle, build_call("toggleAltSpeed")))
		if turtle:
			# The limits in force are the ones changed: with the turtle on, its own
			lines.append(get_text("SETTINGS_ALT_SPEED_RULES"))
			markup.add(InlineKeyboardButton(get_text("SETTINGS_TURTLE_DOWN_LIMIT", limit_text(settings["alt_speed_down"], True)),
											callback_data=settings_call("turtleDown")))
			markup.add(InlineKeyboardButton(get_text("SETTINGS_TURTLE_UP_LIMIT", limit_text(settings["alt_speed_up"], True)),
											callback_data=settings_call("turtleUp")))
			return "\n".join(lines), settings_nav(markup, back=settings_call("limits"))
		lines.append(get_text("SETTINGS_ALT_SPEED_HINT"))
	markup.add(InlineKeyboardButton(get_text("SETTINGS_DOWN_LIMIT", limit_text(settings["speed_limit_down"], settings["speed_limit_down_enabled"])),
									callback_data=settings_call("speedDown")))
	markup.add(InlineKeyboardButton(get_text("SETTINGS_UP_LIMIT", limit_text(settings["speed_limit_up"], settings["speed_limit_up_enabled"])),
									callback_data=settings_call("speedUp")))
	return "\n".join(lines), settings_nav(markup, back=settings_call("limits"))


def build_settings_turtle_limit(direction):
	"""One limit of the turtle mode: the usual low ones, the one it has, or
	one typed. Never none: the mode is there to go slower, and what no limit
	means for it is not the same in every manager"""
	settings = client.get_settings()
	down = direction == "down"
	value = int(settings["alt_speed_down" if down else "alt_speed_up"] or 0)
	lines = [get_text("SETTINGS_TURTLE_DOWN_TITLE" if down else "SETTINGS_TURTLE_UP_TITLE"), "",
			get_text("SETTINGS_TURTLE_DOWN_HELP" if down else "SETTINGS_TURTLE_UP_HELP"), "",
			get_text("RATIO_LIMIT_NOW", limit_text(value, True))]
	if not settings["alt_speed_enabled"]:
		lines.append(get_text("SETTINGS_TURTLE_OFF_NOTE"))
	offered = sorted(set(TURTLE_PRESETS) | ({value} if value > 0 else set()))
	markup = InlineKeyboardMarkup()
	per_row = 3 if len(offered) <= 3 else 2
	for start in range(0, len(offered), per_row):
		markup.row(*[option_button(limit_text(kbps, True), kbps == value, build_call("speedSet", "tdown" if down else "tup", kbps))
					for kbps in offered[start:start + per_row]])
	markup.row(InlineKeyboardButton(get_text("BUTTON_RATIO_CUSTOM"), callback_data=build_call("setTurtleLimit", direction)))
	return "\n".join(lines), settings_nav(markup, back=settings_call("speed"))


def build_settings_speed_limit(direction):
	"""One speed limit of the manager: none, the usual ones, the last one it
	had (managers forget a limit that is turned off) or one typed"""
	settings = client.get_settings()
	enabled = settings[f"speed_limit_{direction}_enabled"]
	value = settings[f"speed_limit_{direction}"] if enabled else 0
	down = direction == "down"
	lines = [get_text("SETTINGS_SPEED_DOWN_TITLE" if down else "SETTINGS_SPEED_UP_TITLE"), "",
			get_text("SETTINGS_SPEED_DOWN_HELP" if down else "SETTINGS_SPEED_UP_HELP"), "",
			get_text("RATIO_LIMIT_NOW", limit_text(value, enabled))]
	if client.supports_alt_speed and settings["alt_speed_enabled"]:
		lines.append(get_text("SETTINGS_ALT_SPEED_OVERRIDES"))

	def option(text, kbps, chosen):
		return option_button(text, chosen, build_call("speedSet", direction, kbps))

	known = settings[f"speed_limit_{direction}"] or saved_speed_limit(direction)
	offered = sorted(set(SPEED_PRESETS) | ({int(known)} if known and known > 0 else set()))
	markup = InlineKeyboardMarkup()
	markup.row(option(get_text("BUTTON_RATIO_NONE"), 0, not enabled))
	per_row = 3 if len(offered) <= 3 else 2
	for start in range(0, len(offered), per_row):
		markup.row(*[option(limit_text(kbps, True), kbps, enabled and value == kbps) for kbps in offered[start:start + per_row]])
	markup.row(InlineKeyboardButton(get_text("BUTTON_RATIO_CUSTOM"), callback_data=build_call("setDownLimit" if down else "setUpLimit")))
	return "\n".join(lines), settings_nav(markup, back=settings_call("speed"))


def global_ratio_label(limit):
	return decimal(f"{limit:g}") if limit >= 0 else get_text("NO_LIMIT")


def build_settings_ratio():
	limit = client.get_global_ratio_limit()
	lines = [get_text("SETTINGS_RATIO_TITLE"), "", get_text("SETTINGS_RATIO_HELP"), "",
			get_text("RATIO_LIMIT_NOW", global_ratio_label(limit))]
	if client.ratio_limit_copied_on_add:
		lines += ["", get_text("SETTINGS_RATIO_ONLY_NEW")]
	markup = InlineKeyboardMarkup()
	for row in ratio_option_rows(limit, "n" if limit < 0 else "v", lambda value: build_call("globalRatioSet", value),
								build_call("globalRatioAsk")):
		markup.row(*row)
	return "\n".join(lines), settings_nav(markup, back=settings_call("limits"))


def build_settings_notify():
	lines = [get_text("SETTINGS_NOTIFY_TITLE"), "", get_text("SETTINGS_NOTIFY_HELP")]
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(toggle_button("notify_completed", "BUTTON_SETTING_NOTIFY_COMPLETED"))
	markup.add(toggle_button("notify_errors", "BUTTON_SETTING_NOTIFY_ERRORS"))
	markup.add(toggle_button("notify_external_added", "BUTTON_SETTING_NOTIFY_EXTERNAL"))
	markup.add(toggle_button("low_space_warning", "BUTTON_SETTING_LOW_SPACE"))
	if "notify_ratio_reached" in available_notices():
		markup.add(toggle_button("notify_ratio_reached", "BUTTON_SETTING_NOTIFY_RATIO"))
	if "notify_auto_removed" in available_notices():
		markup.add(toggle_button("notify_auto_removed", "BUTTON_SETTING_NOTIFY_AUTO_REMOVED"))
	return "\n".join(lines), settings_nav(markup)


def build_settings_add():
	lines = [get_text("SETTINGS_ADD_TITLE"), "", get_text("SETTINGS_ADD_HELP"), ""]
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(toggle_button("auto_download", "BUTTON_SETTING_AUTO_DOWNLOAD"))
	if bot_settings.get("auto_download"):
		lines.append(get_text("SETTINGS_AUTO_DIR", auto_dir_label()))
		markup.add(InlineKeyboardButton(f"↳ {get_text('BUTTON_SETTING_AUTO_DIR')}", callback_data=build_call("autoDirMenu", 0)))
		if client.supports_categories:
			lines.append(get_text("SETTINGS_AUTO_CATEGORY", auto_category_label()))
			markup.add(InlineKeyboardButton(f"↳ {get_text('BUTTON_SETTING_AUTO_CATEGORY')}", callback_data=build_call("autoCatMenu")))
		lines.append(get_text("SETTINGS_AUTO_MOVE_SERIES", auto_move_series_label()))
		lines.append(get_text("SETTINGS_AUTO_MOVE_SERIES_HELP"))
		markup.add(toggle_button("auto_move_series", "BUTTON_SETTING_AUTO_MOVE_SERIES", prefix="↳ "))
		if bot_settings.get("auto_move_series"):
			markup.add(toggle_button("auto_move_series_external", "BUTTON_SETTING_AUTO_MOVE_SERIES_EXTERNAL", prefix="↳ "))
			lines.append(get_text("SETTINGS_NEW_SERIES_DIR", new_series_dir_label()))
			markup.add(InlineKeyboardButton(f"↳ {get_text('BUTTON_SETTING_NEW_SERIES_DIR')}", callback_data=build_call("newSerMenu", 0)))
		else:
			# What turning it on brings, the folder for new series included,
			# which is only shown once it is on
			lines.append(get_text("SETTINGS_AUTO_MOVE_SERIES_HINT"))
	else:
		lines.append(get_text("SETTINGS_ADD_ASKING"))
	return "\n".join(lines), settings_nav(markup)


def build_settings_rename():
	lines = [get_text("SETTINGS_RENAME_TITLE"), "", get_text("SETTINGS_RENAME_HELP"), "",
			get_text("SETTINGS_AUTO_RENAME", auto_rename_label())]
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(toggle_button("auto_rename", "BUTTON_SETTING_AUTO_RENAME"))
	if bot_settings.get("auto_rename"):
		markup.add(toggle_button("auto_rename_files", "BUTTON_SETTING_AUTO_RENAME_FILES", prefix="↳ "))
		markup.add(toggle_button("auto_rename_external", "BUTTON_SETTING_AUTO_RENAME_EXTERNAL", prefix="↳ "))
	# What happens when the name is already taken is a setting of the replacement
	lines += [get_text("SETTINGS_AUTO_REPLACE", replace_mode_label()), get_text("SETTINGS_RENAME_REPLACE_WHERE")]
	markup.add(InlineKeyboardButton(get_text("BUTTON_SETTING_TEMPLATES"), callback_data=build_call("tplMenu")))
	return "\n".join(lines), settings_nav(markup)


# The replacement: everything about one torrent taking the place of another is
# on one screen, whatever part of the bot it belongs to. When it is done
# without asking (which goes with the automatic rename), how long the old one
# has to have seeded first, and the ones that are waiting for that
REPLACE_MIN_PRESETS = (3, 7, 14)  # Days offered with a button: what most private trackers ask for
SCHEDULED_LISTED = 8  # Scheduled replacements listed, each with its button


def replace_mode_label():
	"""What happens when a download finishes and its name is taken, in words.
	The offer travels in the completion notice: with it off, and nothing
	automatic, nothing happens"""
	if not replace_enabled():
		return get_text("REPLACE_MODE_OFF")
	if auto_replace_enabled():
		return get_text("REPLACE_MODE_AUTO")
	if not replace_suggest_enabled():
		return get_text("REPLACE_MODE_NO_SUGGEST")
	return get_text("REPLACE_MODE_ASK" if bot_settings.get("notify_completed") else "REPLACE_MODE_NONE")


def replace_row_label():
	"""How the replacement reads in one line of the main screen"""
	minimum = replace_min_days()
	if not replace_enabled():
		label = get_text("REPLACE_ROW_OFF")
	else:
		label = get_text("REPLACE_ROW_AFTER", days_text(minimum)) if minimum > 0 else get_text("REPLACE_ROW_NOW")
	scheduled = len(pending_replaces.entries())
	return label + (get_text("REPLACE_ROW_PENDING", scheduled) if scheduled else "")


def build_settings_replace():
	minimum = replace_min_days()
	scheduled = len(pending_replaces.entries())
	lines = [get_text("SETTINGS_REPLACE_TITLE"), "",
			settings_help(get_text("SETTINGS_REPLACE_HELP") + (get_text("SETTINGS_REPLACE_HELP_NAME") if client.supports_rename else ""), replace_enabled()), ""]
	markup = InlineKeyboardMarkup()
	markup.row(toggle_button("replace_enabled", "BUTTON_SETTING_REPLACE_ENABLED"))
	if not replace_enabled():
		# Off, only the switch is left, and what was scheduled, which waits
		lines.append(get_text("SETTINGS_REPLACE_OFF"))
		if scheduled:
			lines += ["", get_text("SETTINGS_REPLACE_OFF_PENDING", scheduled)]
			markup.row(InlineKeyboardButton(get_text("BUTTON_REPLACE_SCHEDULED", scheduled), callback_data=settings_call("scheduled")))
		return "\n".join(lines), settings_nav(markup)
	if client.supports_rename:
		lines.append(get_text("SETTINGS_AUTO_REPLACE", replace_mode_label()))
		markup.row(toggle_button("replace_suggest", "BUTTON_SETTING_REPLACE_SUGGEST"))
		# Without asking only goes with the automatic rename, which is what leaves the name to take
		if auto_rename_enabled():
			markup.row(toggle_button("auto_replace", "BUTTON_SETTING_AUTO_REPLACE"))
		else:
			lines.append(get_text("SETTINGS_REPLACE_NEEDS_RENAME"))
		lines.append("")
	lines.append(get_text("SETTINGS_REPLACE_MIN_ON", days_text(minimum)) if minimum > 0 else get_text("SETTINGS_REPLACE_MIN_OFF"))

	def option(text, days, chosen):
		return option_button(text, chosen, build_call("replaceMinSet", f"{days:g}"))

	custom = minimum > 0 and minimum not in REPLACE_MIN_PRESETS
	markup.row(option(get_text("BUTTON_REPLACE_MIN_NONE"), 0, minimum <= 0))
	markup.row(*[option(days_text(days), days, minimum == days) for days in REPLACE_MIN_PRESETS])
	markup.row(option_button(get_text("BUTTON_REPLACE_MIN_CUSTOM") + (f" ({days_text(minimum)})" if custom else ""), custom, build_call("replaceMinAsk")))
	if scheduled:
		lines += ["", get_text("SETTINGS_REPLACE_PENDING", scheduled)]
		markup.row(InlineKeyboardButton(get_text("BUTTON_REPLACE_SCHEDULED", scheduled), callback_data=settings_call("scheduled")))
	return "\n".join(lines), settings_nav(markup)


def build_settings_scheduled():
	"""The replacements that are waiting, each with when it will be done and a
	button that calls it off: the only place that has them all together"""
	pending = pending_replaces.entries()
	help_key = "SETTINGS_SCHEDULED_EMPTY" if not pending else "SETTINGS_SCHEDULED_HELP" if replace_enabled() else "SETTINGS_SCHEDULED_HELP_OFF"
	lines = [get_text("SETTINGS_SCHEDULED_TITLE"), "", get_text(help_key)]
	markup = InlineKeyboardMarkup(row_width=1)
	items = []
	listed = list(pending.items())[:SCHEDULED_LISTED]
	drop_ctx = new_action_context("s", ids=[new_id for new_id, _ in listed]) if listed else None
	for index, (new_id, entry) in enumerate(listed):
		name, when = entry["new_name"], None
		try:
			new = client.get_torrent(new_id)
			olds = [old for old in (client.get_torrent(old_id) for old_id in entry["old"]) if old is not None]
			if new is not None:
				name = new.name
				if len(olds) == len(entry["old"]):
					when = replace_when(new, olds, entry, short=True)[0]
		except TorrentClientError as e:
			debug(f"Cannot tell when {entry['new_name']} replaces what it is scheduled to: {e}")
		old_names = names_text([truncate(old_name, 60) for old_name in entry["old_names"].values()])
		item = get_text("SCHEDULED_ITEM", html.escape(truncate(name, 60)), old_names)
		items.append(f"{item} · {when}" if when else item)
		markup.add(InlineKeyboardButton(get_text("BUTTON_SCHEDULED_CANCEL", index + 1, truncate(name, 28)),
										callback_data=build_call("rpDrop", drop_ctx, index)))
	if items:
		lines.append(rich_text.numbered(items))
	if len(pending) > len(listed):
		lines += ["", get_text("SCHEDULED_MORE", len(pending) - len(listed))]
	return "\n".join(lines), settings_nav(markup, back=settings_call("replace"))


# ---------------------------------------------------------------------------
# AUTOMATIC MOVER
# ---------------------------------------------------------------------------
# One rule, see auto_mover.py: when the source folder runs low on space, the
# torrents finished longest ago go to the same place under the target folder.
# The free space is the one the manager tells: the bot does not see the disks.
# A move is only told as done once the torrents are seen in their new folder:
# qBittorrent and Deluge take the order and move later, and say nothing when
# they could not

# The fields of the rule that are typed: field -> (setting, text of the question)
MOVER_FIELDS = {
	"source": ("auto_mover_source", "MOVER_ASK_SOURCE"),
	"target": ("auto_mover_target", "MOVER_ASK_TARGET"),
	"min": ("auto_mover_min_free_gb", "MOVER_ASK_MIN_FREE"),
	"wanted": ("auto_mover_wanted_free_gb", "MOVER_ASK_WANTED_FREE"),
	"days": ("auto_mover_min_days", "MOVER_ASK_DAYS"),
}

# What a pass found that the user has to know and the monitor tells only once
MOVER_QUIET_SECONDS = 120  # After a move, how long the errors of its torrents are still the mover's to tell
MOVER_MAX_CHOICES = 6  # Folders offered with a button for the source or the target
# What may follow a typed number, and what it is worth in GB or in days
MOVER_SIZE_UNITS = {"": 1, "g": 1, "gb": 1, "gib": 1, "gigas": 1, "t": 1024, "tb": 1024, "tib": 1024, "teras": 1024,
					"m": 1 / 1024, "mb": 1 / 1024, "mib": 1 / 1024, "megas": 1 / 1024}
MOVER_DAY_UNITS = {unit: 1 for unit in ("", "d", "dia", "dias", "día", "días", "day", "days")}
MOVER_PROBLEMS = ("none", "target_full", "same_disk", "unknown")
MOVER_UNKNOWN_PASSES = 3  # Passes in a row without the free space of the source before it is told

_mover_quiet = {}  # id -> until when the monitor leaves the errors of a torrent to the notice of the mover
_auto_mover_job = [None]  # {"count": torrents being moved} while a move of the mover is going on
_auto_mover_unknown = [0]  # Passes in a row in which the manager did not tell the free space of the source
_auto_mover_told = [None]  # The problem the monitor told last, so it is not told every five minutes
_auto_mover_lock = threading.Lock()
_auto_mover_run_lock = threading.Lock()  # One pass at a time, the monitor's or the one asked by hand


class MoverPlan:
	"""What a pass of the mover found, see auto_mover_plan"""

	def __init__(self, outcome, rule, free=-1, units=(), skipped=None, target_free=-1):
		self.outcome = outcome
		self.rule = rule
		self.free = free
		self.units = list(units)
		self.skipped = skipped or {}
		self.target_free = target_free
		self.torrents = [torrent for unit in self.units for torrent in unit.torrents]
		self.size = sum(unit.size for unit in self.units)


def mover_number(key):
	"""A margin of the rule, the default one when the file holds nonsense"""
	value = bot_settings.get(key)
	if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
		return bot_settings.DEFAULTS[key]
	return value


def auto_mover_rule():
	"""The rule as the settings hold it, with the margins in bytes and seconds"""
	return {
		"source": bot_settings.get("auto_mover_source") or "",
		"target": bot_settings.get("auto_mover_target") or "",
		"min_free": mover_number("auto_mover_min_free_gb") * auto_mover.GB,
		"wanted_free": mover_number("auto_mover_wanted_free_gb") * auto_mover.GB,
		"min_seconds": mover_number("auto_mover_min_days") * auto_mover.DAY,
	}


def auto_mover_configured():
	rule = auto_mover_rule()
	return bool(rule["source"] and rule["target"]) and auto_mover.paths_error(rule["source"], rule["target"]) is None


def auto_mover_enabled():
	return bool(bot_settings.get("auto_mover")) and auto_mover_configured()


def mover_free(path):
	"""Free bytes the manager tells for a folder, -1 when it does not"""
	free = client.get_free_space(path)
	return free if isinstance(free, (int, float)) and not isinstance(free, bool) and free >= 0 else -1


def mover_target_free(path):
	"""(free bytes, whether the folder is there) of the target. A manager only
	tells the space of a folder that exists, and the target, or the subfolder
	of it a torrent goes to, may still have to be made: its space is then the
	one of the closest folder above it that is there"""
	free = mover_free(path)
	if free >= 0:
		return free, True
	parent = auto_mover.normalize_dir(path)
	while parent.strip("/"):
		# Up to the root itself: a folder at the top that is not there is the
		# commonest slip, a path typed wrong
		parent = parent.rsplit("/", 1)[0] if "/" in parent.strip("/") else ("/" if parent.startswith("/") else "")
		if not parent:
			break
		free = mover_free(parent)
		if free >= 0:
			return free, False
	return -1, True


def auto_mover_plan(force=False):
	"""What the mover would do right now, a MoverPlan whose outcome is:
	"busy": a move it ordered is still going on.
	"unknown": the manager does not tell the free space of the source.
	"enough": there is no need to move anything.
	"wait": the manager is checking or moving torrents of the source, by hand
	or from before a restart of the bot: the space they free is not there yet.
	"none": space is needed, but no torrent may be moved (skipped tells why).
	"same_disk": the target tells the same free space as the source, so they
	are the same disk and moving would free nothing.
	"target_full": what would be moved does not fit in the target.
	"move": units holds what to move.
	force is the pass asked by hand, which does not wait for the space to drop
	under the minimum: it moves whenever the wanted free space is not there"""
	rule = auto_mover_rule()
	with _auto_mover_lock:
		if _auto_mover_job[0]:
			return MoverPlan("busy", rule)
	free = mover_free(rule["source"])
	if free < 0:
		return MoverPlan("unknown", rule)
	if free >= (rule["wanted_free"] if force else rule["min_free"]):
		return MoverPlan("enough", rule, free)
	torrents = client.get_torrents()
	if any(torrent.status == TorrentStatus.CHECKING and auto_mover.is_under(torrent.download_dir, rule["source"]) for torrent in torrents):
		return MoverPlan("wait", rule, free)
	units, skipped = auto_mover.candidates(torrents, rule["source"], rule["min_seconds"], time.time())
	picked = auto_mover.pick(units, free, rule["wanted_free"])
	if not picked:
		return MoverPlan("none", rule, free, skipped=skipped)
	plan = MoverPlan("move", rule, free, picked, skipped, mover_target_free(rule["target"])[0])
	if plan.target_free >= 0:
		# The source is read again: a download going on changes it between the
		# two readings, and one disk told twice would then look like two
		again = mover_free(rule["source"])
		if again >= 0 and min(free, again) <= plan.target_free <= max(free, again):
			plan.outcome = "same_disk"
		elif plan.size > plan.target_free:
			plan.outcome = "target_full"
	return plan


def mover_count(count):
	return get_text("MOVER_TORRENTS_ONE") if count == 1 else get_text("MOVER_TORRENTS", count)


def mover_days():
	days = mover_number("auto_mover_min_days")
	return days_text(days)


def mover_listing(torrents, rule=None, reasons=None):
	"""One line per torrent, the first AUTO_MOVER_MAX_LISTED of them, the ones
	sharing their data on one line. With the rule, under the folder each one
	is in and the one it goes to; with reasons, {id: text}, the ones not moved for the same reason
	together, followed by it"""
	entries = {}  # (folder, name) -> [torrent, how many, reason]
	for torrent in torrents:
		entry = entries.setdefault((torrent.download_dir, torrent.name), [torrent, 0, (reasons or {}).get(str(torrent.id))])
		entry[1] += 1
	ordered = list(entries.values())
	if reasons:
		# The ones that failed for the same reason together, and the reason once
		distinct = list(dict.fromkeys(reason for _torrent, _count, reason in ordered))
		ordered.sort(key=lambda entry: distinct.index(entry[2]))
	if rule:
		# Each folder once, in the order they first show up, with all of its
		# torrents under it: they come by age, which mixes the folders
		folders = list(dict.fromkeys(entry[0].download_dir for entry in ordered))
		ordered.sort(key=lambda entry: folders.index(entry[0].download_dir))
	shown = ordered[:AUTO_MOVER_MAX_LISTED]
	lines, items, folder = [], [], None
	for index, (torrent, count, reason) in enumerate(shown):
		if rule and torrent.download_dir != folder:
			# From where to where: the torrents are still in the first one
			if items:
				lines.append(rich_text.bullets(items))
				items = []
			folder = torrent.download_dir
			target = auto_mover.target_dir(folder, rule["source"], rule["target"])
			lines.append(f"📁 <code>{html.escape(auto_mover.normalize_dir(folder))}</code> → <code>{html.escape(target or '')}</code>")
		item = f"{html.escape(truncate(torrent.name, 60))} ({sizeof_fmt(torrent.total_size)})"
		if count > 1:
			item += f" ×{count}"
		if reason and (index + 1 == len(shown) or shown[index + 1][2] != reason):
			item += f"\n<i>{html.escape(truncate(reason, 300))}</i>"
		items.append(item)
	if items:
		lines.append(rich_text.bullets(items))
	if len(entries) > len(shown):
		lines.append(get_text("MOVER_AND_MORE", len(entries) - len(shown)))
	return "\n".join(lines)


def mover_tells(torrent_id):
	"""Whether an error of the torrent is the mover's to tell: it is moving
	it, or just did, and its notice names the ones that failed with why. The
	monitor telling each of them again would be the same news twice"""
	with _auto_mover_lock:
		until = _mover_quiet.get(str(torrent_id))
		if until is not None and until < time.time():
			del _mover_quiet[str(torrent_id)]
			until = None
		return until is not None


def mover_failure_reason(torrent_id):
	"""Why the manager says a torrent was not moved, or that it does not say"""
	try:
		torrent = client.get_torrent(torrent_id)
	except TorrentClientError:
		torrent = None
	message = (torrent.error_message if torrent else "") or ""
	# qBittorrent only tells "Error"
	return message if len(message) > 8 else get_text("MOVER_REASON_SILENT")


def mover_watch(rule, torrents, failed, stopped):
	"""Waits until the manager is done with the torrents whose move order it
	took. Returns the ones seen out of the source and adds to failed, {id:
	reason}, the ones it left there: in error, not being moved any more, or
	not there after AUTO_MOVER_TIMEOUT. One removed meanwhile is neither.
	stopped gets the ones the manager left stopped in error for not moving them"""
	pending = {str(torrent.id): torrent for torrent in torrents}
	moved = []
	started = time.time()
	while pending:
		try:
			listed = {str(torrent.id): torrent for torrent in client.get_torrents()}
		except TorrentClientError:
			listed = None  # Transmission does not answer while it moves
		elapsed = time.time() - started
		if listed is not None:
			for torrent_id, torrent in list(pending.items()):
				now = listed.get(torrent_id)
				if now is None:
					del pending[torrent_id]
				elif now.status == TorrentStatus.CHECKING:
					continue  # How qBittorrent and Deluge tell a torrent being moved
				elif not auto_mover.is_under(now.download_dir, rule["source"]):
					moved.append(torrent)
					del pending[torrent_id]
				elif auto_mover.in_error(now) or elapsed >= AUTO_MOVER_GRACE_SECONDS:
					failed[torrent_id] = mover_failure_reason(torrent_id)
					if auto_mover.in_error(now):
						stopped.append(torrent)
					del pending[torrent_id]
		if pending and elapsed >= AUTO_MOVER_TIMEOUT:
			for torrent_id in pending:
				failed[torrent_id] = get_text("MOVER_REASON_TIMEOUT")
			break
		if pending:
			time.sleep(AUTO_MOVER_WATCH_SECONDS)
	return moved


def mover_restart(torrents):
	"""Puts back as they were the torrents a failed move left stopped in
	error (Transmission, Deluge): their data is intact where it was, and left
	like that they would neither seed nor be moved once the problem is solved"""
	if not torrents:
		return
	try:
		client.resume_torrents([torrent.id for torrent in torrents])
		paused = [torrent.id for torrent in torrents if torrent.status == TorrentStatus.PAUSED]
		if paused:
			client.pause_torrents(paused)
	except TorrentClientError as e:
		warning(f"Automatic mover: cannot restart the torrents that were not moved: {e}")


def mover_source_sizes(source):
	"""What each torrent of the source has on disk, as {id: (data, bytes)}:
	torrents sharing their data have the same data. None when the manager does
	not answer"""
	try:
		torrents = client.get_torrents()
	except TorrentClientError:
		return None
	sizes = {}
	for torrent in torrents:
		if torrent.download_dir and auto_mover.is_under(torrent.download_dir, source):
			size = (torrent.total_size or 0) * min(max(torrent.progress or 0, 0), 100) / 100
			sizes[str(torrent.id)] = ((torrent.download_dir, torrent.name), size)
	return sizes


def mover_occupied_bytes(sizes):
	"""The bytes of mover_source_sizes, the torrents sharing their data counted once"""
	by_data = {}
	for data, size in sizes.values():
		by_data[data] = max(by_data.get(data, 0), size)
	return sum(by_data.values())


def mover_occupied(source):
	"""The bytes the torrents of the source have on disk, the ones sharing
	their data counted once. None when the manager does not answer"""
	sizes = mover_source_sizes(source)
	return None if sizes is None else mover_occupied_bytes(sizes)


def mover_table(text_key, torrents, rule, free=-1):
	"""A move of the mover in a table: what is moved, as text_key puts it, and
	from where to where. With the free space of the source, also what it will be"""
	size = mover_size_bytes(torrents)
	rows = [[get_text(text_key), f"<b>{mover_count(len(torrents))}</b> · {sizeof_fmt(size)}"],
			mover_dir_row("MOVER_SOURCE", rule["source"], free), mover_dir_row("MOVER_TARGET", rule["target"], -1)]
	if free >= 0:
		rows.append([get_text("MOVER_LEFT"), get_text("MOVER_LEFT_FREE", sizeof_fmt(free + size))])
	return rich_text.table(rows)


def mover_told(torrents, rule):
	"""The torrents of a move in its notice, folded when they are many: how
	many and how big has just been said"""
	listing = mover_listing(torrents, rule)
	return rich_text.folded(get_text("MOVER_WHICH"), listing) if len(torrents) > LISTED_IN_SIGHT else listing


def mover_job(plan, sent, chat_id, thread_id):
	"""The move of a plan, in its own thread: orders it, waits for the manager
	to be done and tells how it went on the notice that announced it. After a
	failure, or a move that freed nothing, the mover is turned off: the next
	pass would only run into the same"""
	rule = plan.rule
	ordered, failed = [], {}
	before = mover_source_sizes(rule["source"])
	for target_dir, group in auto_mover.group_by_target(plan.units, rule["source"], rule["target"]):
		ids = [torrent.id for torrent in group]
		order = register_move_order(ids)
		reason = run_move_order(lambda: client.move_torrents(ids, target_dir), ids, order, target_dir, plain=True)
		if reason is None:
			ordered += group
		elif reason != get_text("MOVE_SUPERSEDED"):
			# Superseded: sent somewhere else by hand meanwhile, which is no failure
			failed.update({str(torrent.id): reason for torrent in group})
	stopped = []
	moved = mover_watch(rule, ordered, failed, stopped)
	mover_restart(stopped)
	blocks = [get_text("SETTINGS_MOVER_TITLE")]
	if moved:
		blocks.append(f"{mover_table('MOVER_DONE', moved, rule)}\n{mover_told(moved, rule)}")
	not_moved = [torrent for torrent in plan.torrents if str(torrent.id) in failed]
	if not_moved:
		blocks.append(f"{get_text('MOVER_FAILED', mover_count(len(not_moved)))}\n{mover_listing(not_moved, reasons=failed)}")
	if not moved and not not_moved:
		blocks.append(get_text("MOVER_GONE"))
	turned_off = bool(not_moved) and bool(bot_settings.get("auto_mover"))
	if turned_off:
		bot_settings.set("auto_mover", False)
		blocks.append(get_text("MOVER_TURNED_OFF"))
	done = "\n\n".join(blocks)
	# Good news takes the place of the notice. Bad news is a message of its
	# own: Telegram tells nobody of an edit, and this one says the mover is off
	if not sent or not_moved or not edit_message(chat_id, sent.message_id, done):
		if sent:
			delete_message(chat_id, sent.message_id)
		send_message(chat_id, done, thread_id=thread_id)
	bot_settings.set("auto_mover_notice", None)
	# The space the move freed is only trusted a while later: qBittorrent
	# takes about half a minute to tell it
	if not moved:
		return
	with _auto_mover_lock:
		if _auto_mover_job[0]:
			_auto_mover_job[0]["settling"] = True  # Told as moved: what is left is the wait
	time.sleep(AUTO_MOVER_SETTLE_SECONDS)
	if not not_moved and bot_settings.get("auto_mover"):
		free = mover_free(rule["source"])
		now = mover_source_sizes(rule["source"])
		if free < 0 or before is None or now is None:
			return
		# A torrent that left the source some other way meanwhile (removed
		# keeping its data, as the removal at the ratio limit does, or sent by
		# hand to another folder) may have freed nothing: counted as still
		# there, or its size would pass for room this move did not free
		moved_ids = {str(torrent.id) for torrent in moved}
		occupied = mover_occupied_bytes(before)
		occupied_now = mover_occupied_bytes({**{i: v for i, v in before.items() if i not in now and i not in moved_ids}, **now})
		# Free space plus what the torrents of the source take stays the same
		# when what left the source freed its room, whatever was downloaded
		# or added meanwhile. It drops by what was moved when it freed nothing
		# Nearly all of it, so that something else writing to the disk
		# meanwhile is not taken for a move that freed nothing
		lost = (plan.free + occupied) - (free + occupied_now)
		if lost > mover_size_bytes(moved) * 0.9:
			bot_settings.set("auto_mover", False)
			send_message(chat_id, f"{get_text('SETTINGS_MOVER_TITLE')}\n\n{get_text('MOVER_NO_GAIN', sizeof_fmt(plan.free), sizeof_fmt(free))}", thread_id=thread_id)


def mover_size_bytes(torrents):
	"""What the torrents take on disk, the ones sharing their data counted once"""
	seen, total = set(), 0
	for torrent in torrents:
		key = (torrent.download_dir, torrent.name)
		if key not in seen:
			seen.add(key)
			total += torrent.total_size or 0
	return total


def run_auto_mover(force=False, chat_id=None, thread_id=None, message_id=None):
	"""One pass of the mover: when there is something to move, tells it and
	moves it in the background. Returns the MoverPlan of the pass. The notice
	goes over message_id, the screen it was run from, when there is one"""
	with _auto_mover_run_lock:
		plan = auto_mover_plan(force)
		if plan.outcome != "move":
			return plan
		with _auto_mover_lock:
			_auto_mover_job[0] = {"count": len(plan.torrents), "chat_id": chat_id, "message_id": message_id}
			_mover_quiet.update({str(torrent.id): float("inf") for torrent in plan.torrents})
	count_usage("auto_mover")
	rule = plan.rule
	debug(f"Automatic mover: {sizeof_fmt(plan.free)} free in {rule['source']}, moving {len(plan.torrents)} torrents to {rule['target']}")
	text = "\n\n".join([
		get_text("SETTINGS_MOVER_TITLE"),
		f"{mover_table('MOVER_MOVING', plan.torrents, rule, plan.free)}\n{mover_told(plan.torrents, rule)}",
		*mover_short_text(plan),
		get_text("MOVER_MOVING_WAIT")])
	if message_id and not _edit(chat_id, message_id, text, None)[1]:
		sent = types.SimpleNamespace(message_id=message_id)
	else:
		sent = notify(text, chat_id=chat_id, thread_id=thread_id)
	if chat_id is None:
		chat_id, thread_id = (TELEGRAM_GROUP if TELEGRAM_GROUP else ADMIN_IDS[0]), TELEGRAM_THREAD
	if sent:
		# Remembered across a restart, see mover_close_lost_notice
		bot_settings.set("auto_mover_notice", [chat_id, sent.message_id, thread_id])

	def worker():
		try:
			mover_job(plan, sent, chat_id, thread_id)
		except Exception as e:
			error(f"Automatic mover: {e}")
			mover_close_lost_notice()
		finally:
			with _auto_mover_lock:
				_auto_mover_job[0] = None
				# The monitor may still be about to see what the move left
				until = time.time() + MOVER_QUIET_SECONDS
				_mover_quiet.update({str(torrent.id): until for torrent in plan.torrents})

	threading.Thread(target=worker, daemon=True).start()
	return plan


def mover_close_lost_notice():
	"""The notice of a move nobody is following any more, because the bot was
	restarted or failed meanwhile, would say for ever that it will change:
	it is replaced by one telling that how it ended is not known"""
	notice = bot_settings.get("auto_mover_notice")
	if not isinstance(notice, list) or len(notice) != 3:
		return
	bot_settings.set("auto_mover_notice", None)
	chat_id, message_id, thread_id = notice
	delete_message(chat_id, message_id)
	send_message(chat_id, f"{get_text('SETTINGS_MOVER_TITLE')}\n\n{get_text('MOVER_LOST')}", thread_id=thread_id)


def auto_mover_tick():
	"""The pass of the monitor. Silent unless it moves something, or finds a
	problem the user has to solve, which is told once and not on every pass"""
	if not auto_mover_enabled():
		_auto_mover_told[0] = None
		return
	plan = run_auto_mover()
	if plan.outcome == "unknown":
		# A manager that is busy or down does not tell it either: only after
		# a few passes in which it does answer is the folder the problem
		_auto_mover_unknown[0] += 1
		if _auto_mover_unknown[0] < MOVER_UNKNOWN_PASSES or _auto_mover_told[0] == "unknown":
			return
		try:
			client.get_torrents()
		except TorrentClientError:
			return
	else:
		_auto_mover_unknown[0] = 0
	if plan.outcome in MOVER_PROBLEMS:
		if _auto_mover_told[0] != plan.outcome:
			_auto_mover_told[0] = plan.outcome
			notify(f"{get_text('SETTINGS_MOVER_TITLE')}\n\n{mover_outcome_text(plan)}")
	elif plan.outcome in ("enough", "move"):
		_auto_mover_told[0] = None


def mover_skipped_list(plan):
	"""Why the torrents of the source that are not moved stay, as a list with
	a line per reason, empty when none stays"""
	texts = {
		auto_mover.SKIP_RECENT: lambda count: get_text("MOVER_SKIP_RECENT", mover_count(count), mover_days()),
		auto_mover.SKIP_UNFINISHED: lambda count: get_text("MOVER_SKIP_UNFINISHED", mover_count(count)),
		auto_mover.SKIP_BUSY: lambda count: get_text("MOVER_SKIP_BUSY", mover_count(count)),
		auto_mover.SKIP_MANAGED: lambda count: get_text("MOVER_SKIP_MANAGED", mover_count(count)),
		auto_mover.SKIP_UNDATED: lambda count: get_text("MOVER_SKIP_UNDATED", mover_count(count)),
	}
	return rich_text.bullets(texts[reason](plan.skipped[reason]) for reason in auto_mover.SKIP_REASONS if plan.skipped.get(reason))


def mover_short_text(plan):
	"""[what to tell] when moving everything that can be moved does not get
	to the free space wanted: that it will not, and what holds the rest back.
	Empty when it gets there"""
	rule = plan.rule
	if plan.free + plan.size >= rule["wanted_free"]:
		return []
	wanted, source = sizeof_fmt(rule["wanted_free"]), html.escape(rule["source"])
	skipped = mover_skipped_list(plan)
	if not skipped:
		return [get_text("MOVER_SHORT_ALL", wanted, source)]
	return [f"{get_text('MOVER_SHORT_REST', wanted)}\n{skipped}"]


def mover_busy_text(job):
	"""Why nothing is moved right now: a move is going on, or one just ended
	and the manager is given a while to tell the space it freed"""
	if job.get("settling"):
		return get_text("MOVER_SETTLING")
	return get_text("MOVER_BUSY", mover_count(job.get("count", 0)))


def mover_outcome_text(plan):
	"""What a pass would do, or why it does nothing"""
	rule = plan.rule
	source = html.escape(rule["source"])
	if plan.outcome == "busy":
		with _auto_mover_lock:
			job = _auto_mover_job[0] or {}
		return mover_busy_text(job)
	if plan.outcome == "unknown":
		return mover_unknown_text()
	if plan.outcome == "wait":
		return get_text("MOVER_WAIT", source)
	if plan.outcome == "enough":
		return get_text("MOVER_ENOUGH", sizeof_fmt(plan.free), source, sizeof_fmt(rule["wanted_free"]))
	if plan.outcome == "none":
		return f"{get_text('MOVER_NONE', sizeof_fmt(plan.free), source)}\n{mover_skipped_list(plan) or rich_text.bullets([get_text('MOVER_NONE_EMPTY')])}"
	if plan.outcome in ("same_disk", "target_full"):
		why = (get_text("MOVER_SAME_DISK") if plan.outcome == "same_disk"
			else get_text("MOVER_TARGET_FULL", html.escape(rule["target"]), sizeof_fmt(plan.target_free)))
		# Nothing will be moved: without the room it would leave
		return f"{mover_table('MOVER_DUE', plan.torrents, rule)}\n{mover_listing(plan.torrents, rule)}\n\n{why}"
	return "\n\n".join([f"{mover_table('MOVER_WOULD_MOVE', plan.torrents, rule, plan.free)}\n{mover_listing(plan.torrents, rule)}"] + mover_short_text(plan))


def mover_unknown_text():
	"""The manager does not tell the free space of the source. A qBittorrent
	without app/getFreeSpaceAtPath only knows the one of its default folder,
	which is then named"""
	text = get_text("MOVER_FREE_UNKNOWN")
	if TORRENT_CLIENT != "qbittorrent" or getattr(client, "free_space_anywhere", False):
		# The others tell it of any folder that is there
		return f"{text} {get_text('MOVER_FREE_UNKNOWN_MISSING', html.escape(auto_mover_rule()['source']))}"
	try:
		default_dir = client.get_default_download_dir()
	except TorrentClientError:
		default_dir = ""
	if default_dir:
		text += " " + get_text("MOVER_FREE_UNKNOWN_HINT", html.escape(default_dir))
	return text


def mover_dir_row(text_key, directory, free):
	if not directory:
		return [get_text(text_key), get_text("MOVER_NOT_SET")]
	shown = rich_text.copyable(directory)
	return [get_text(text_key), f"{shown} · {get_text('MOVER_FREE', sizeof_fmt(free))}" if free >= 0 else shown]


def build_settings_mover():
	rule = auto_mover_rule()
	configured = auto_mover_configured()
	with _auto_mover_lock:
		job = _auto_mover_job[0]
	# Not asked while the mover moves: Transmission answers nothing meanwhile
	asked = not job or job.get("settling")
	free = mover_free(rule["source"]) if rule["source"] and asked else -1
	target_free, target_there = mover_target_free(rule["target"]) if rule["target"] and asked else (-1, True)
	enabled = auto_mover_enabled()
	lines = [get_text("SETTINGS_MOVER_TITLE"), "", settings_help(get_text("SETTINGS_MOVER_HELP"), configured), "",
			rich_text.table([
				mover_dir_row("MOVER_SOURCE", rule["source"], free),
				# Not the room of a folder that is not there: it is the one of another
				mover_dir_row("MOVER_TARGET", rule["target"], target_free if target_there else -1),
				[get_text("MOVER_MIN_FREE"), get_text("MOVER_FREE", sizeof_fmt(rule["min_free"]))],
				[get_text("MOVER_WANTED_FREE"), get_text("MOVER_FREE", sizeof_fmt(rule["wanted_free"]))],
				[get_text("MOVER_DAYS"), get_text("MOVER_DAYS_OVER", mover_days()) if rule["min_seconds"] else get_text("MOVER_DAYS_ANY")],
			])]
	if not configured:
		lines.append(get_text("MOVER_NEEDS_DIRS"))
	elif job:
		lines.append(mover_busy_text(job))
	elif free < 0:
		lines.append(mover_unknown_text())
	elif 0 <= target_free == free:
		lines.append(get_text("MOVER_SAME_DISK"))
	else:
		if not target_there:
			lines.append(get_text("MOVER_TARGET_MISSING", html.escape(rule["target"])))
		elif target_free < 0:
			lines.append(get_text("MOVER_TARGET_UNKNOWN"))
		# A stop that not even an empty source would reach: everything would go, every time
		occupied = mover_occupied(rule["source"])
		if occupied is not None and free + occupied < rule["wanted_free"]:
			lines.append(get_text("MOVER_WANTED_TOO_HIGH", sizeof_fmt(rule["wanted_free"]), sizeof_fmt(free + occupied)))
		lines.append(get_text("MOVER_STATUS_OFF" if not enabled else "MOVER_STATUS_DUE" if free < rule["min_free"] else "MOVER_STATUS_OK"))
	markup = InlineKeyboardMarkup(row_width=1)
	# No switch to turn on what could not work, but always one to turn it off
	if enabled or (configured and (free >= 0 or not asked)):
		markup.add(toggle_button("auto_mover", "BUTTON_SETTING_AUTO_MOVER"))

	# One per row, each telling what it has: none has to be pressed to know
	def ask(field, text_key, value):
		return InlineKeyboardButton(get_text(text_key, value), callback_data=build_call("moverAsk", field))

	def folder(directory):
		return truncate_dir(directory, 28) if directory else get_text("BUTTON_MOVER_NOT_SET")

	markup.add(ask("source", "BUTTON_MOVER_SOURCE", folder(rule["source"])))
	markup.add(ask("target", "BUTTON_MOVER_TARGET", folder(rule["target"])))
	markup.add(ask("min", "BUTTON_MOVER_MIN_FREE", sizeof_fmt(rule["min_free"])))
	markup.add(ask("wanted", "BUTTON_MOVER_WANTED_FREE", sizeof_fmt(rule["wanted_free"])))
	markup.add(ask("days", "BUTTON_MOVER_DAYS", mover_days()) if rule["min_seconds"]
			else InlineKeyboardButton(get_text("BUTTON_MOVER_DAYS_ANY"), callback_data=build_call("moverAsk", "days")))
	if configured:
		markup.add(InlineKeyboardButton(get_text("BUTTON_MOVER_PREVIEW"), callback_data=build_call("moverPreview")))
	return "\n".join(lines), settings_nav(markup)


def build_mover_preview():
	"""What the pass asked by hand would move right now, and the button to do it"""
	plan = auto_mover_plan(force=True)
	lines = [get_text("MOVER_PREVIEW_TITLE"), "", mover_outcome_text(plan)]
	if plan.outcome == "move" and plan.free >= plan.rule["min_free"]:
		lines += ["", get_text("MOVER_NOT_YET", sizeof_fmt(plan.rule["min_free"]))]
	if plan.outcome == "move" and not mover_target_free(plan.rule["target"])[1]:
		lines += ["", get_text("MOVER_TARGET_MISSING", html.escape(plan.rule["target"]))]
	markup = InlineKeyboardMarkup(row_width=1)
	if plan.outcome == "move":
		markup.add(InlineKeyboardButton(get_text("BUTTON_MOVER_RUN"), callback_data=build_call("moverRun")))
	return "\n".join(lines), settings_nav(markup, back=settings_call("mover"))


def mover_ask_text(field):
	"""The question of a typed field"""
	return get_text(MOVER_FIELDS[field][1])


def mover_folder_choices(field):
	"""[(folder, [subfolders in use])] to offer for the source or the target:
	the folders that hold the ones in use, without those that cannot go with
	the other folder of the rule"""
	try:
		dirs = client.get_download_dirs()
	except TorrentClientError:
		return []
	other = bot_settings.get("auto_mover_target" if field == "source" else "auto_mover_source") or ""
	choices = []
	roots = auto_mover.root_folders(dirs)
	for root in roots:
		if auto_mover.paths_error(root, other):
			continue
		inside = [auto_mover.normalize_dir(d).strip("/")[len(root.strip("/")):].strip("/") for d in dirs if auto_mover.is_under(d, root)]
		choices.append((root, [sub for sub in inside if sub]))
	# A folder the manager names but is not there (its default one, never
	# used) is not offered, where the manager tells which ones are
	try:
		there = {root: mover_free(root) >= 0 for root in roots}
	except TorrentClientError:
		there = {}
	if any(there.values()):
		choices = [choice for choice in choices if there[choice[0]]]
	# The folder the manager downloads to, as it is, when the one above it
	# was left out: qBittorrent only tells the free space of that one
	try:
		default_dir = auto_mover.normalize_dir(client.get_default_download_dir() or "")
		offered = [root for root, _inside in choices]
		if (default_dir.strip("/") and not any(auto_mover.is_under(default_dir, root) for root in offered)
				and not auto_mover.paths_error(default_dir, other) and mover_free(default_dir) >= 0):
			choices.insert(0, (default_dir, []))
	except TorrentClientError:
		pass
	return choices[:MOVER_MAX_CHOICES]


def build_mover_folder(field):
	"""The folders to pick the source or the target from, with what each one
	holds: the rule is about the folder above, not about one of its
	subfolders. None when there is none to offer, and the folder is typed"""
	choices = mover_folder_choices(field)
	if not choices:
		return None
	current = bot_settings.get(MOVER_FIELDS[field][0]) or ""
	lines = [get_text("MOVER_PICK_SOURCE" if field == "source" else "MOVER_PICK_TARGET")]
	items = []
	markup = InlineKeyboardMarkup()
	for root, inside in choices:
		item = f"<code>{html.escape(root)}</code>"
		if inside:
			shown = ", ".join(html.escape(truncate(sub, 30)) for sub in inside[:3]) + ("…" if len(inside) > 3 else "")
			item += f"\n{get_text('MOVER_PICK_INSIDE', shown)}"
		items.append(item)
		markup.add(option_button(f"📁 {truncate(root, 40)}", root == current, build_call("moverSet", field, get_dir_id(root))))
	lines.append(rich_text.bullets(items))
	markup.add(InlineKeyboardButton(get_text("BUTTON_WRITE_DIR"), callback_data=build_call("moverType", field)))
	return "\n".join(lines), settings_nav(markup, back=settings_call("mover"))


def mover_path(text):
	"""A typed folder the way the manager writes its own: with the leading
	slash, or without it where the manager has none (Download Station)"""
	directory = auto_mover.normalize_dir(text).strip("/")
	try:
		default_dir = client.get_default_download_dir() or ""
	except TorrentClientError:
		default_dir = ""
	return directory if default_dir and not default_dir.startswith("/") else f"/{directory}"


def set_mover_field(field, text):
	"""Stores a typed field of the rule. Returns what to tell about it: why
	it cannot be, or what else changed with it. None once stored as it came"""
	key = MOVER_FIELDS[field][0]
	if field in ("source", "target"):
		directory = mover_path(text)
		other = bot_settings.get("auto_mover_target" if field == "source" else "auto_mover_source") or ""
		if auto_mover.paths_error(directory, other):
			return get_text("MOVER_ERROR_NESTED")
		bot_settings.set(key, directory)
		_auto_mover_told[0] = None  # Another rule: what was told of the old one may be so again
		return None
	# "50", "50 GB", "0,5", "1 TB": the number, in the unit that comes with it.
	# Another unit is not guessed: 500 MB taken for 500 GB would move it all
	match = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*([a-zñáí]*)", text.strip().lower())
	units = MOVER_DAY_UNITS if field == "days" else MOVER_SIZE_UNITS
	if not match or match.group(2) not in units:
		return get_text("MOVER_ERROR_DAYS" if field == "days" else "MOVER_ERROR_NUMBER")
	number = round(float(match.group(1).replace(",", ".")) * units[match.group(2)], 3)
	number = int(number) if number == int(number) else number
	if field != "days" and number <= 0:
		return get_text("MOVER_ERROR_ZERO")
	bot_settings.set(key, number)
	_auto_mover_told[0] = None
	# The start stays under the stop: the other one follows, and it is told,
	# instead of refusing a value until the other is changed first
	if field == "min" and number >= mover_number("auto_mover_wanted_free_gb"):
		bot_settings.set("auto_mover_wanted_free_gb", number * 2)
		return get_text("MOVER_ADJUSTED_WANTED", sizeof_fmt(number * 2 * auto_mover.GB))
	if field == "wanted" and number <= mover_number("auto_mover_min_free_gb"):
		bot_settings.set("auto_mover_min_free_gb", round(number / 2, 3))
		return get_text("MOVER_ADJUSTED_MIN", sizeof_fmt(round(number / 2, 3) * auto_mover.GB))
	return None


SETTINGS_SCREENS = {
	"main": build_settings_main,
	"limits": build_settings_limits,
	"speed": build_settings_speed,
	"speedDown": lambda: build_settings_speed_limit("down"),
	"speedUp": lambda: build_settings_speed_limit("up"),
	"turtleDown": lambda: build_settings_turtle_limit("down"),
	"turtleUp": lambda: build_settings_turtle_limit("up"),
	"ratio": build_settings_ratio,
	"notify": build_settings_notify,
	"add": build_settings_add,
	"rename": build_settings_rename,
	"replace": build_settings_replace,
	"scheduled": build_settings_scheduled,
	"tlimits": build_settings_tracker_limits,
	"mover": build_settings_mover,
}


def build_settings(screen="main"):
	"""(text, markup) of a settings screen; an unknown one is the main screen.
	The rename screen does not exist for a manager that cannot rename"""
	if screen in ("turtleDown", "turtleUp") and not client.supports_alt_speed:
		screen = "speed"
	if ((screen == "rename" and not client.supports_rename) or (screen == "ratio" and not client.supports_ratio_limit)
			or (screen == "tlimits" and not tracker_limits_supported())):
		screen = "main"
	return SETTINGS_SCREENS.get(screen, build_settings_main)()


def render_settings(chat_id, message_id, screen="main"):
	try:
		text, markup = build_settings(screen)
	except TorrentClientError as e:
		text = client_error_text(e)
		markup = back_close_markup()
	edit_message(chat_id, message_id, text, markup)


def send_settings_menu(chat_id, thread_id=None, prefix=None, screen="main", message_id=None):
	"""A settings screen, optionally preceded by a confirmation, over message_id or as a new message"""
	try:
		text, markup = build_settings(screen)
	except TorrentClientError as e:
		text = client_error_text(e)
		markup = back_close_markup()
	if prefix:
		text = f"{prefix}\n\n{text}"
	show_screen(chat_id, message_id, text, markup, thread_id=thread_id)


# ---------------------------------------------------------------------------
# ANONYMOUS STATISTICS
# ---------------------------------------------------------------------------
# Once a day, a snapshot of the settings and how many times each command and
# button was used, sent to telemetry.dgongut.com. Numbers, yes/no and values
# from closed lists only: never a torrent, a directory, a category or an id.
# What may be sent is declared in projects/torrent-controller-bot.yaml of the
# telemetry repo, whose server drops anything else, and is listed on
# https://stats.dgongut.com/torrent-controller-bot/privacy
#
# On by default, with no notice asking first. Nothing is counted or sent unless
# CONFIG_PATH is a volume, TELEMETRY=false is not set and the setting is on.
# Without a volume the install id would be new on every recreate, so one
# installation would count as many, and turning it off would not survive the
# next update.

TELEMETRY_PROJECT = "torrent-controller-bot"
TELEMETRY_PREVIEW_USAGE_KEYS = 25  # Shown instead of the whole list when it would not fit a message
_config_persistent = None


def config_is_persistent():
	"""Whether CONFIG_PATH survives a container recreate. os.path.ismount
	compares device ids, which is enough for the volumes Docker creates, but
	/proc/mounts is read too. Worked out once: it cannot change while running"""
	global _config_persistent
	if _config_persistent is None:
		path = os.path.abspath(_config_module.CONFIG_PATH)
		persistent = False
		try:
			persistent = os.path.ismount(path)
		except OSError:
			pass
		if not persistent:
			try:
				with open("/proc/mounts", "r", encoding="utf-8") as mounts:
					persistent = any(len(fields) > 1 and fields[1] == path for fields in (line.split() for line in mounts))
			except OSError:
				pass
		_config_persistent = persistent
	return _config_persistent


def telemetry_forced_off():
	"""Why the statistics are off whatever the setting says: "TELEMETRY" when
	the variable turned them off, "volume" when the settings would not survive
	a recreate, or None when nothing overrides the setting"""
	if telemetry.disabled_by_environment():
		return "TELEMETRY"
	if not config_is_persistent():
		return "volume"
	return None


def telemetry_on():
	return telemetry_forced_off() is None and bool(bot_settings.get("telemetry"))


def collect_telemetry_metrics():
	"""The snapshot sent with each ping, on the telemetry thread. Every key has
	to be declared in the manifest, or the server drops it. What needs the
	torrent manager is left out, rather than sent as zero, when it does not answer"""
	client_name = (TORRENT_CLIENT or "transmission").lower()
	metrics = {
		"client": client_name,
		"language": LANGUAGE.lower(),
		"admins": len([admin for admin in ADMIN_IDS if admin]),
		"telegram_group": bool(TELEGRAM_GROUP),
		"torrents_per_page": TORRENTS_PER_PAGE,
		"notify_completed": bool(bot_settings.get("notify_completed")),
		"notify_errors": bool(bot_settings.get("notify_errors")),
		"notify_external_added": bool(bot_settings.get("notify_external_added")),
		"notify_ratio_reached": client.supports_ratio_limit and bool(bot_settings.get("notify_ratio_reached")),
		"auto_remove_ratio": auto_remove_ratio_enabled(),
		"notify_auto_removed": auto_remove_ratio_enabled() and bool(bot_settings.get("notify_auto_removed")),
		"auto_download": bool(bot_settings.get("auto_download")),
		"auto_download_dir": bool(bot_settings.get("auto_download_dir")),
		"auto_category": bool(bot_settings.get("auto_category")),
		"auto_rename": auto_rename_enabled(),
		"auto_rename_files": auto_rename_enabled() and bool(bot_settings.get("auto_rename_files")),
		"auto_rename_external": auto_rename_enabled() and bool(bot_settings.get("auto_rename_external")),
		"auto_replace": auto_replace_enabled(),
		"auto_move_series": auto_move_series_enabled(),
		"auto_move_series_external": auto_move_series_enabled(external=True),
		"new_series_dir": auto_move_series_enabled() and bool(bot_settings.get("new_series_dir")),
		"low_space_warning": bool(bot_settings.get("low_space_warning")),
		"auto_mover": auto_mover_enabled(),
		"favorite_dirs": len(bot_settings.get("favorite_dirs") or []),
		"custom_templates": sum(1 for key in ("template_movie", "template_series", "template_season") if bot_settings.get(key)),
		"tracker_limits": len(tracker_limits.rules()) if tracker_limits_supported() else 0,
	}
	try:
		match = re.search(r"(\d+)\.", client.test_connection())
		if match:
			metrics[f"{client_name}_major"] = int(match.group(1))
	except Exception as e:
		debug(f"Telemetry could not read the torrent manager version: {e}")
	try:
		metrics["torrents"] = len(client.get_torrents())
	except Exception as e:
		debug(f"Telemetry could not count the torrents: {e}")
	return metrics


telemetry_client = telemetry.Telemetry(
	project=TELEMETRY_PROJECT,
	version=VERSION,
	state_path=os.path.join(_config_module.CONFIG_PATH, "telemetry.json"),
	metrics=collect_telemetry_metrics,
	enabled=telemetry_on,
	endpoint=TELEMETRY_ENDPOINT,
	log=debug,
	debug=TELEMETRY_DEBUG,
)


def count_usage(key):
	"""Counts one use of key for the next ping. Never raises into the caller"""
	try:
		telemetry_client.count(key)
	except Exception as e:
		debug(f"Telemetry could not count {key}: {e}")


def build_telemetry_settings():
	"""What the statistics are, the switch and what they send. When something
	outside the menu turned them off there is no switch, only the reason,
	because pressing it would change nothing"""
	forced = telemetry_forced_off()
	lines = [get_text("TELEMETRY_TITLE"), "", get_text("TELEMETRY_HELP")]
	markup = InlineKeyboardMarkup(row_width=1)
	if forced == "volume":
		lines += ["", get_text("TELEMETRY_FORCED_VOLUME", html.escape(_config_module.CONFIG_PATH))]
	elif forced:
		lines += ["", get_text("TELEMETRY_FORCED_ENV", forced)]
	else:
		markup.add(option_button(get_text("BUTTON_TELEMETRY_TOGGLE"), bot_settings.get("telemetry"), build_call("toggleTelemetry")))
	markup.add(InlineKeyboardButton(get_text("BUTTON_TELEMETRY_SHOW"), callback_data=build_call("telemetryShow")))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("settings")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return "\n".join(lines), markup


def build_telemetry_preview():
	"""Exactly what the next ping would carry. The usage counters are cut to
	the most used ones when the whole list would not fit in a message"""
	payload = telemetry_client.preview()
	usage = payload.get("usage") or {}
	hidden = 0
	if len(usage) > TELEMETRY_PREVIEW_USAGE_KEYS:
		ranked = sorted(usage.items(), key=lambda item: (-item[1], item[0]))
		payload["usage"] = dict(ranked[:TELEMETRY_PREVIEW_USAGE_KEYS])
		hidden = len(usage) - TELEMETRY_PREVIEW_USAGE_KEYS
	body = html.escape(json.dumps(payload, indent=1, ensure_ascii=False, sort_keys=True))
	text = f"{get_text('TELEMETRY_PREVIEW')}\n\n<pre>{body}</pre>"
	if hidden:
		text += f"\n{get_text('TELEMETRY_PREVIEW_TRUNCATED', hidden)}"
	return text, close_markup()


def build_favorite_dirs_menu():
	favorites = bot_settings.get("favorite_dirs") or []
	lines = [get_text("FAV_DIRS_TITLE"), ""]
	if favorites:
		lines.append(get_text("FAV_DIRS_HINT"))
	else:
		lines.append(get_text("FAV_DIRS_EMPTY"))
	markup = InlineKeyboardMarkup(row_width=1)
	for directory in favorites:
		label = directory if len(directory) <= MAX_NAME_LENGTH_IN_BUTTON else "…" + directory[-MAX_NAME_LENGTH_IN_BUTTON:]
		markup.add(InlineKeyboardButton(f"🗑 {label}", callback_data=build_call("favDirDel", get_dir_id(directory)), style=STYLE_DELETE))
	markup.add(InlineKeyboardButton(get_text("BUTTON_FAV_DIR_ADD"), callback_data=build_call("favDirAdd")))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("settings")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return "\n".join(lines), markup


def render_favorite_dirs_menu(chat_id, message_id):
	text, markup = build_favorite_dirs_menu()
	edit_message(chat_id, message_id, text, markup)


# ---------------------------------------------------------------------------
# RENAME TEMPLATES
# ---------------------------------------------------------------------------

# Example names contain every detectable field so any template can be previewed
TEMPLATE_EXAMPLE_MOVIE = "Minions.and.Monsters.2026.1080p.HDR.Castellano.WEB-DL.AAC.2.0.H.264-HDZ.mkv"
TEMPLATE_EXAMPLE_SERIES = "Breaking.Bad.2008.S01E03.720p.HDR.Castellano.HDTV.DD+5.1.x264-NTb.mkv"
TEMPLATE_EXAMPLE_SEASON = "Breaking.Bad.2008.S02.1080p.HDR.Castellano.WEB-DL.DD+5.1.H.264-NTb.mkv"


def localized_template(template):
	"""The template with its fields named as the help of the bot names them.
	The default templates are written with the English names and a typed one
	as it was typed, any of the names a field goes by: shown next to a help
	that lists other names, nobody knows which ones to write"""
	shown_as = {}
	for name in re.findall(r"\{([^{}\[\].]+)\}", get_text("TPL_FIELDS_HELP")):
		if name in FIELD_ALIASES:
			shown_as.setdefault(FIELD_ALIASES[name], name)

	def rename(match):
		name = shown_as.get(FIELD_ALIASES.get(match.group(1).strip().lower()))
		if not name:
			return match.group(0)
		return "{" + name + (f".{match.group(2)}" if match.group(2) else "") + "}"

	return re.sub(r"\{([^{}\[\].]+?)(?:\.(\d+))?\}", rename, template)


def render_templates_menu(chat_id, message_id):
	template_movie = localized_template(bot_settings.get("template_movie") or DEFAULT_MOVIE_TEMPLATE)
	template_series = localized_template(bot_settings.get("template_series") or DEFAULT_SERIES_TEMPLATE)
	template_season = localized_template(bot_settings.get("template_season") or DEFAULT_SEASON_PACK_TEMPLATE)
	lines = [
		get_text("TPL_TITLE"),
		"",
		get_text("TPL_CURRENT_MOVIE", html.escape(template_movie)),
		get_text("TPL_PREVIEW", html.escape(parse_name(TEMPLATE_EXAMPLE_MOVIE) or "-")),
		"",
		get_text("TPL_CURRENT_SERIES", html.escape(template_series)),
		get_text("TPL_PREVIEW", html.escape(parse_name(TEMPLATE_EXAMPLE_SERIES) or "-")),
		"",
		get_text("TPL_CURRENT_SEASON", html.escape(template_season)),
		get_text("TPL_PREVIEW", html.escape(parse_name(TEMPLATE_EXAMPLE_SEASON) or "-")),
		"",
		rich_text.folded(get_text("TPL_FIELDS_TITLE"), get_text("TPL_FIELDS_HELP")),
	]
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(InlineKeyboardButton(get_text("BUTTON_TPL_EDIT_MOVIE"), callback_data=build_call("tplEdit", "movie")))
	markup.add(InlineKeyboardButton(get_text("BUTTON_TPL_EDIT_SERIES"), callback_data=build_call("tplEdit", "series")))
	markup.add(InlineKeyboardButton(get_text("BUTTON_TPL_EDIT_SEASON"), callback_data=build_call("tplEdit", "season")))
	markup.add(InlineKeyboardButton(get_text("BUTTON_TPL_RESET"), callback_data=build_call("tplReset")))
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=settings_call("rename")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	edit_message(chat_id, message_id, "\n".join(lines), markup)


# ---------------------------------------------------------------------------
# ADD TORRENT
# ---------------------------------------------------------------------------

def pending_series_name(pending):
	"""The name that tells which series a pending torrent belongs to: the one
	inside a .torrent file, since the file itself is often just a number, or
	the one its videos tell (see series_name)"""
	data = pending.get("data")
	return series_name(torrent_data_name(data) or pending.get("name") or "", torrent_data_files(data))


def ask_download_dir(chat_id, pending_id, name, thread_id=None, message_id=None):
	pending = get_pending_torrent(pending_id) or {}
	series_name = pending_series_name(pending) or name
	suggested = series_dirs(series_name)
	leave = leave_row(build_call("cancelAdd", pending_id))
	if get_known_categories():
		# The category was asked first (see start_add_flow): that is where it is come from
		leave.insert(0, InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("addCatPage", pending_id, 0)))
	picker_id = open_dir_picker(get_text("ADD_ASK_DIR", html.escape(name)), choose=("addTo", pending_id), write=("addNewDir", pending_id), leave=leave,
								suggested=suggested, hint=series_hint(series_name, suggested), pending_id=pending_id)
	show_dir_picker(chat_id, message_id, picker_id, thread_id=thread_id)


def ask_add_category(chat_id, pending_id, name, thread_id=None, message_id=None, cat_page=0):
	"""On a manager with categories the category is what decides the directory,
	so it is asked first; picking a folder by hand is still one button away,
	and the folder of the series, when there is one, is offered before anything"""
	pending = get_pending_torrent(pending_id) or {}
	series_name = pending_series_name(pending) or name
	suggested = series_dirs(series_name)
	markup = build_category_markup(
		cat_call=lambda cat_id: build_call("addCat", pending_id, cat_id),
		cancel_call=build_call("cancelAdd", pending_id),
		include_none=False,  # "no category" here is just "let me pick the folder"
		extra_rows=[InlineKeyboardButton(get_text("BUTTON_ADD_CHOOSE_DIR"),
					callback_data=build_call("addDirPage", pending_id, 0))],
		page_parts=("addCatPage", pending_id),
		page=cat_page,
		lead_rows=[InlineKeyboardButton(f"✨ {truncate_dir(directory)}", callback_data=build_call("addTo", pending_id, get_dir_id(directory)), style=STYLE_SUGGESTED)
				for directory in suggested],
	)
	text = get_text("ADD_ASK_CATEGORY", html.escape(name))
	hint = series_hint(series_name, suggested)
	if hint:
		text = f"{text}\n\n{hint}"
	show_screen(chat_id, message_id, text, markup, thread_id=thread_id)


def name_key(name):
	"""What two names are compared by: capitals do not tell them apart. The
	same film arrives as "El Lobo de..." and "El lobo de...", and on many
	disks both would be the same folder"""
	return unicodedata.normalize("NFC", name or "").casefold()


def name_already_exists(name, exclude_id=None):
	"""True when another torrent already has that name, whatever its capitals"""
	try:
		for t in client.get_torrents():
			if name_key(t.name) == name_key(name) and str(t.id) != str(exclude_id):
				return True
	except TorrentClientError:
		pass
	return False


# Held from checking that a name is free until the torrent has it
_rename_lock = threading.Lock()


def auto_rename_enabled():
	"""Auto-rename needs both the setting and a client able to rename"""
	return client.supports_rename and bool(bot_settings.get("auto_rename"))


def auto_rename_torrent(torrent):
	"""Renames the torrent to its suggested name. Returns (new name, duplicate):
	new name is None when there is no suggestion or the rename is skipped, and
	duplicate is the suggested name when it was skipped because another
	torrent already has it, so the user can be told why"""
	suggested = parse_name(torrent.name)
	if not suggested or suggested == torrent.name:
		return None, None
	# The check and the rename go together: two renames at once (two magnets
	# getting their metadata in the same poll) would both find the name free
	with _rename_lock:
		if name_already_exists(suggested, exclude_id=torrent.id):
			warning(f"Auto-rename skipped for {torrent.name}: a torrent named '{suggested}' already exists")
			return None, suggested
		client.rename_torrent(torrent.id, suggested)
	count_usage("auto_rename")
	return suggested, None


def auto_rename_torrent_files(torrent):
	"""Renames the subfolders and files inside a folder torrent to their
	suggested names. It has to run before the torrent is renamed: the paths are
	planned from this snapshot, and a torrent manager that renames in the
	background (qBittorrent) would still be reporting a mix of old and new
	paths right after renaming the torrent folder.
	Returns what tells it, folded because the torrent has just been told with
	its new name, or None when nothing was done"""
	if not torrent_is_folder(torrent):
		return None
	torrent_id = torrent.id
	files_plan, folders_plan, skipped = build_full_plan(torrent)
	if skipped:
		warning(f"Auto-rename skipped {skipped} name(s) of {torrent.name}: the suggested name is already in use")
	if not files_plan and not folders_plan:
		return None
	files_done, folders_done, errors = apply_full_plan(torrent_id, files_plan, folders_plan)
	for message in errors:
		warning(f"Auto-rename failed for an item of {torrent.name}: {message}")
	if not files_done and not folders_done:
		return None
	return rich_text.folded(get_text("ADD_AUTO_RENAMED_FILES", rename_count_text(files_done, folders_done)), build_plan_preview(files_plan, folders_plan, whole=True))


def deferred_auto_rename(torrent_id, original_name, chat_id=None, thread_id=None):
	"""A magnet has no metadata when it is added: the client only knows the
	name hinted in the link and rejects renaming until the real one arrives.
	Waits in background for the metadata and renames then"""
	for _ in range(AUTO_RENAME_WAIT_ATTEMPTS):
		time.sleep(AUTO_RENAME_WAIT_DELAY)
		try:
			torrent = client.get_torrent(torrent_id)
		except PermanentTorrentError as e:
			warning(f"Auto-rename failed for {original_name}: {e}")
			notify(get_text("NOTIFY_AUTO_RENAME_FAILED", html.escape(original_name), html.escape(str(e))), chat_id, thread_id)
			return
		except TorrentClientError as e:
			# A manager that does not answer once is asked again: the add promised this rename
			debug(f"Auto-rename of {original_name} cannot read the torrent yet: {e}")
			continue
		if torrent is None:
			return  # Removed meanwhile: nothing to rename nor to tell
		if not torrent.files:
			continue
		try:
			files_renamed = auto_rename_torrent_files(torrent) if bot_settings.get("auto_rename_files") else None
			renamed, duplicate = auto_rename_torrent(torrent)
		except TorrentClientError as e:
			warning(f"Auto-rename failed for {torrent.name}: {e}")
			notify(get_text("NOTIFY_AUTO_RENAME_FAILED", html.escape(original_name), html.escape(str(e))), chat_id, thread_id)
			return
		if renamed:
			notify(with_table(get_text("NOTIFY_AUTO_RENAMED", html.escape(original_name)), [renamed_row(renamed)]), chat_id, thread_id)
		if duplicate:
			hint = replace_hint(duplicate)
			notify(f"🧲 <b>{html.escape(original_name)}</b>\n{hint}" if hint
				else get_text("NOTIFY_AUTO_RENAME_DUPLICATE", html.escape(original_name), html.escape(duplicate)), chat_id, thread_id)
		if files_renamed:
			notify(f"{get_text('NOTIFY_AUTO_RENAMED_FILES', html.escape(renamed or original_name))}\n{files_renamed}", chat_id, thread_id)
		return
	warning(f"Auto-rename gave up for {original_name}: the metadata never arrived")
	notify(get_text("NOTIFY_AUTO_RENAME_GAVE_UP", html.escape(original_name)), chat_id, thread_id)


def renamed_row(name):
	"""The row of the table of a notice that tells the new name of its torrent"""
	return [get_text("ADD_AUTO_RENAMED"), f"<b>{html.escape(name)}</b>"]


def auto_rename_lines(torrent, asked=False):
	"""Auto-renames a torrent whose metadata is already known and returns what
	tells it: (rows for the table of the message, lines under it). asked: the
	message already asks what to do with the torrent that has its name"""
	rows, lines = [], []
	try:
		# The contents go first, see auto_rename_torrent_files
		files_renamed = auto_rename_torrent_files(torrent) if bot_settings.get("auto_rename_files") else None
		renamed, duplicate = auto_rename_torrent(torrent)
		if renamed:
			rows.append(renamed_row(renamed))
		if duplicate and not asked:
			lines.append(replace_hint(duplicate) or get_text("ADD_AUTO_RENAME_DUPLICATE", html.escape(duplicate)))
		if files_renamed:
			lines.append(files_renamed)
	except TorrentClientError as e:
		warning(f"Auto-rename failed for {torrent.name}: {e}")
	return rows, lines


# ---------------------------------------------------------------------------
# REPLACE: a finished download takes the name of the torrent it supersedes
# ---------------------------------------------------------------------------
# The automatic rename skips a torrent whose name is already taken, which is
# what happens when a better copy of something you already have arrives. Once
# it finishes, the old one can go (with its data) and the new one take its name

def replace_enabled():
	"""The switch of the whole thing: off, no torrent replaces another. It is
	neither offered nor done, by name or by hand, and what was scheduled waits"""
	return bool(bot_settings.get("replace_enabled"))


def replace_suggest_enabled():
	"""Whether the bot offers a replacement nobody asked for. Off, there is
	still the one done by hand and the automatic one"""
	return replace_enabled() and bool(bot_settings.get("replace_suggest"))


def auto_replace_enabled():
	return replace_enabled() and auto_rename_enabled() and bool(bot_settings.get("auto_replace"))


def replace_hint(name):
	"""What will happen to a torrent whose rename was skipped because another
	one has that name, or None when nothing will: the offer travels in the
	completion notice. It is told instead of the rename that was skipped, not
	after it: the torrent does take the name in the end, so nothing went wrong"""
	name = html.escape(name)
	if not replace_enabled():
		return None
	if auto_replace_enabled():
		minimum = replace_min_days()
		return get_text("REPLACE_HINT_AUTO_MIN", name, days_text(minimum)) if minimum > 0 else get_text("REPLACE_HINT_AUTO", name)
	if replace_suggest_enabled() and bot_settings.get("notify_completed"):
		return get_text("REPLACE_HINT_ASK", name)
	return None


def torrent_data_root(torrent):
	"""The folder (or the file) that is the whole of the torrent for a manager
	that lists its files without naming it: Download Station, where it has the
	title of the task and is what deleting the data removes, all of it. None
	for the other managers, whose file list has every path whole"""
	if not getattr(client, "files_under_title", False):
		return None
	base = (torrent.download_dir or "").rstrip("/\\")
	return f"{base}/{(torrent.name or '').strip('/')}"


def torrent_paths(torrent):
	"""Where the files of the torrent are on disk"""
	base = (torrent.download_dir or "").rstrip("/\\")
	root = torrent_data_root(torrent)
	if root is None:
		return {f"{base}/{path}" for path, _, _ in torrent.files}
	# A single file listed under the very title is a torrent of that one file
	return {root if path.strip("/") == (torrent.name or "").strip("/") else f"{root}/{path.strip('/')}" for path, _, _ in torrent.files}


def share_data(torrent, other):
	"""Whether deleting the data of one of them would delete data of the
	other: a file of both, or one inside what the manager deletes whole"""
	if torrent_paths(torrent) & torrent_paths(other):
		return True
	root, other_root = torrent_data_root(torrent), torrent_data_root(other)
	if root is None or other_root is None:
		return False
	return root == other_root or root.startswith(other_root + "/") or other_root.startswith(root + "/")


def files_unknown(torrent):
	"""Whether the manager is not telling the files of a torrent that has
	them: what it shares with another cannot be told then. One with no size
	(a magnet without its metadata) has nothing on disk to share"""
	return not torrent.files and (torrent.total_size or 0) > 0


# What a media manager writes of its own in a name ("{imdb-tt1375666}",
# "[tmdbid-27205]") and a size in pixels: the parser does not know them, and
# takes them for something that tells the name apart from its siblings
LIBRARY_ID_PATTERN = re.compile(r"(?i)[\[({]\s*(?:imdb|tmdb|tvdb)(?:id)?\s*[-=:][^\])}]*[\])}]")
FRAME_PATTERN = re.compile(r"(?<!\d)(\d{3,4})[xX]\d{3,4}(?!\d)")
HEIGHT_PATTERN = re.compile(r"(?i)(?<!\d)(\d{3,4})[pi](?![a-z])")
# "4K Remastered" is what the copy was made from, not what it is
UHD_PATTERN = re.compile(r"(?i)(?<![a-z0-9])(?:4k(?![\s._-]*(?:remaster|restor|scan))|uhd)(?![a-z0-9])|uhd[\s._-]?remux")
FULL_HD_PATTERN = re.compile(r"(?i)(?<![a-z0-9])(?:full[\s._-]?hd|fhd)(?![a-z0-9])")
PART_PATTERN = re.compile(r"(?i)(?<![a-z0-9])(?:part|parte|pt|cd|dis[ck]|disco|vol|volume|volumen)[\s._-]*(\d{1,2}|[ivx]{1,4})(?![a-z0-9])")


def title_key(title):
	"""What two titles are compared by. comparable_text only keeps the latin
	letters, so of a title in another alphabet it would leave its numbers at
	most, and any two of them would be the same one"""
	plain = "".join(char for char in unicodedata.normalize("NFKD", title or "") if not unicodedata.combining(char)).casefold()
	words = re.findall(r"[^\W_]+", plain)
	return comparable_text(title) if all(word.isascii() for word in words) else " ".join(words)


def replace_key(name):
	"""What names two copies of the same thing share: a film is its title and
	its year (without it two films with the same title would be the same one),
	a series is its title, its season and its episode when it is a single one,
	so an episode only pairs with the same episode and a season pack with
	another pack. Without the quality and the rest the suggested name carries:
	the copy a library renamed ("Origen (2010) - mHD.mkv") and the release
	that supersedes it ("Origen (2010) - 1080p.mkv") are the same film whatever
	their names say. None when it cannot be read, or when the name says
	something that tells it apart from its siblings (a volume, an air date, a
	soundtrack) and that the key would lose"""
	name = LIBRARY_ID_PATTERN.sub(" ", name or "")
	try:
		metadata = parse_metadata(HEIGHT_PATTERN.sub("1080p", FRAME_PATTERN.sub("1080p", name)))
		identity = series_identity(name) if metadata.get("is_series") else None
	except TemplateError:
		return None
	# With the season in front of the title, as the default templates write it
	# ("T2 - Loki - 1080p"), the parser finds no title, and takes it for that
	# something: only series_identity reads those names
	if metadata.get("ambiguous") and metadata.get("title"):
		return None
	if metadata.get("is_series"):
		if identity is None or identity["season"] is None:
			return None
		episode = str(metadata.get("episode_number") or "")
		return ("series", title_key(identity["title"]), identity["season"], episode.zfill(2) if episode.isdigit() else episode)
	title, year = title_key(metadata.get("title")), str(metadata.get("year") or "")
	return ("movie", title, year) if title and year else None


def same_part(a, b):
	"""Whether two names can be the same part of something: not when both say
	which one they are and it is another ("S01E05 Part 1" and "S01E05 Part 2")"""
	parts = [{part.lower() for part in PART_PATTERN.findall(name or "")} for name in (a, b)]
	return not parts[0] or not parts[1] or parts[0] == parts[1]


def replace_by_name(previous, suggested):
	"""Whether the copies that would go carry the name the new one takes: only
	those are replaced without asking. The ones paired by what they are, under
	another name, are always offered for confirmation, since two editions of
	the same film can share a title and a year"""
	return bool(previous) and bool(suggested) and all(name_key(t.name) == name_key(suggested) for t in previous)


def same_series_year(a, b):
	"""Whether two series names can be the same series as far as their year
	goes: a library names a season with its own year and a release with the
	first of the series ("Loki S02 (2023)" and "Loki 2021 S02 ..." are the
	same one), but two series of one title decades apart are two series
	("Doctor Who (1963)" and "Doctor.Who.2005"). Two years and no more are
	the same series"""
	try:
		first, second = series_identity(a), series_identity(b)
	except TemplateError:
		return True
	years = []
	for identity in (first, second):
		year = str((identity or {}).get("year") or "")
		years.append(int(year) if year.isdigit() else None)
	return years[0] is None or years[1] is None or abs(years[0] - years[1]) <= 2


def resolution_range(name):
	"""The resolution a name states, as (the least it can be, the most), None
	when it states none or one that cannot be compared ("mHD"). The lines go
	before the words: "UHD BluRay 1080p" is a 1080p. A remux that does not say
	of what, which is how the default template leaves them, is of a Blu-ray:
	1080p or 2160p"""
	name = name or ""
	height = HEIGHT_PATTERN.search(name)
	if height:
		return int(height.group(1)), int(height.group(1))
	frame = FRAME_PATTERN.search(name)
	if frame:
		width = int(frame.group(1))
		lines = next((lines for least, lines in ((7000, 4320), (3000, 2160), (2300, 1440), (1700, 1080), (1100, 720)) if width >= least), 480)
		return lines, lines
	if re.search(r"(?i)(?<![a-z0-9])8k(?![a-z0-9])", name):
		return 4320, 4320
	if UHD_PATTERN.search(name):
		return 2160, 2160
	if FULL_HD_PATTERN.search(name):
		return 1080, 1080
	if re.search(r"(?i)remux", name):
		return 1080, 2160
	if re.search(r"(?i)(?<![a-z0-9])sd(?![a-z0-9])", name):
		return 480, 480
	return None


def torrent_resolution(torrent):
	"""The resolution of a torrent: the one its name states or, when it states
	none (a library that only writes "Loki S02 (2023)"), its biggest video's"""
	found = resolution_range(torrent.name)
	if found is None:
		videos = sorted((size, path) for path, size, _ in torrent.files if is_video_file(path) and not is_sample_file(path))
		found = resolution_range(videos[-1][1].rsplit("/", 1)[-1]) if videos else None
	return found or (0, 0)


def replace_targets(torrent):
	"""What torrent would replace: (its suggested name, the other torrents that
	already have that name, or that are the same film or series under another
	name). A torrent sharing any file with it never is one, since deleting its
	data would delete this download too, and neither is one whose files are
	still unknown. Returns (None, []) when there is nothing"""
	if not client.supports_rename:
		return None, []
	suggested = parse_name(torrent.name)
	if not suggested:
		# A torrent the bot renamed when it was added already carries the name
		# it would be given: it is still the copy of what the library holds
		# under another name, and only what it is can tell
		if replace_key(torrent.name) is None:
			return None, []
		suggested = torrent.name
	try:
		key = replace_key(torrent.name)
		named, similar = [], []
		for other in client.get_torrents():
			if str(other.id) == str(torrent.id):
				continue
			if pending_replaces.replaced_by(other.id) is not None or str(torrent.id) in pending_replaces.below(other.id):
				# Already going away with another torrent, which may be the one
				# this one replaces, or waiting to take the place of this one
				continue
			if suggested != torrent.name and name_key(other.name) == name_key(suggested):
				named.append(other)
			elif name_key(other.name) == name_key(torrent.name) or not other.is_finished:
				# The very same release in another folder (a cross-seed) is no
				# older copy, and one still downloading was asked for too
				continue
			elif key is not None and replace_key(other.name) == key and same_series_year(other.name, torrent.name) \
					and same_part(other.name, torrent.name):
				similar.append(other)
		# The ones with the name first: if there are any, those are the copies
		# this one replaces. Otherwise the ones that are the same thing under
		# another name, always offered to confirm, never replaced on their own
		holders = named or similar
		if not holders:
			return None, []
		# Managers list torrents without their files
		holders = [client.get_torrent(t.id) for t in holders]
		if not torrent.files:
			torrent = client.get_torrent(torrent.id)
	except TorrentClientError as e:
		warning(f"Cannot look for what {torrent.name} would replace: {e}")
		return None, []
	if torrent is None or not torrent.files:
		return None, []
	# A torrent that leaves files out is not a whole copy of anything: done
	# with a few episodes of a pack, it would delete the complete one before it
	if leaves_files_out(torrent):
		return None, []
	videos = video_count(torrent)
	# Nor does it replace one with more videos than it brings, whatever the
	# names say: that is another release that only looks the same to the parser
	previous = [t for t in holders if t is not None and t.files and not share_data(t, torrent) and video_count(t) <= videos]
	try:
		previous = [t for t in previous if chain_shared(torrent, t) is None]
	except TorrentClientError as e:
		warning(f"Cannot look at the chain of what {torrent.name} would replace: {e}")
		return None, []
	if not named:
		# Only looking alike, it has to be a video too (not the soundtrack nor
		# the book of the film), and no better than what would take its place
		least = torrent_resolution(torrent)[0]
		previous = [t for t in previous if video_count(t) > 0 and torrent_resolution(t)[1] <= least]
	return (suggested, previous) if previous else (None, [])


def video_count(torrent):
	"""Videos the torrent downloads, its sample clips and the files left out
	not counted"""
	return sum(1 for path, _, _ in torrent.files
			if is_video_file(path) and not is_sample_file(path) and torrent.file_priorities.get(path) != FILE_SKIP)


def wait_until_removed(torrent_ids):
	"""Waits a while for the manager to drop the torrents. Only a wait: the
	data is already being deleted, so a manager that does not answer here
	must not stop what comes after (the notice, the rename)"""
	for _ in range(REPLACE_WAIT_ATTEMPTS):
		try:
			if all(client.get_torrent(torrent_id) is None for torrent_id in torrent_ids):
				return
		except TorrentClientError as e:
			debug(f"Still waiting for the removal of {', '.join(torrent_ids)}: {e}")
		time.sleep(REPLACE_WAIT_DELAY)


def replace_chain_names(torrents):
	"""The names that are free once torrents, and all that waits to be
	replaced by them, are gone. What replaces them takes its own if it is one"""
	names = []
	for torrent in torrents:
		names.append(torrent.name)
		for torrent_id in {str(torrent.id)} | pending_replaces.below(torrent.id):
			entry = pending_replaces.get(torrent_id)
			if entry:
				names += [name for name in entry["old_names"].values()] + ([entry["name"]] if entry["name"] else [])
	return names


def chain_shared(new, old):
	"""Two torrents of the chain new and old would make that share files, one
	that goes away and one it goes away for, as (the one that stays longer,
	the one that goes), None when there are none. Deleting the data of the
	second would delete that of the first, however many steps are between them.
	The files of one of them being unknown gives (None, None)"""
	stay = [new] + [client.get_torrent(torrent_id) for torrent_id in pending_replaces.above(new.id)]
	go = [old] + [client.get_torrent(torrent_id) for torrent_id in pending_replaces.below(old.id)]
	stay, go = [t for t in stay if t is not None], [t for t in go if t is not None]
	# Those of old first: what run_pending_replace asks about is old itself
	pairs = [(kept, gone) for gone in go for kept in stay]
	found = next(((kept, gone) for kept, gone in pairs if share_data(kept, gone)), None)
	if found is None and any(files_unknown(t) for t in stay + go):
		return None, None
	return found


def name_the_ones_above(torrent, gone):
	"""torrent has replaced gone, which may have had the name that one further
	up its chain should take: that one takes it when its turn comes"""
	for new_id in pending_replaces.above(torrent.id):
		try:
			new = client.get_torrent(new_id)
			name = replace_name(new, [t.name for t in gone]) if new is not None else None
			if name:
				pending_replaces.set_name(new_id, name)
		except TorrentClientError as e:
			warning(f"Cannot tell whether {new_id} takes the name of what {torrent.name} replaced: {e}")


def replace_chain_notes(torrent, previous):
	"""What the confirmation adds, a line each, for the ones of previous that
	wait to replace another: whatever comes first, that other goes too"""
	notes = []
	for old in previous:
		entry = pending_replaces.get(old.id)
		if entry:
			notes.append(get_text("REPLACE_CHAIN_NOTE", html.escape(old.name), names_text(list(entry["old_names"].values())), html.escape(torrent.name)))
	return "".join(f"\n{note}" for note in notes)


def name_held_below(previous, name):
	"""Whether a torrent that goes away for one of previous has that name"""
	ids = set().union(*(pending_replaces.below(old.id) for old in previous))
	try:
		return any(str(t.id) in ids and name_key(t.name) == name_key(name) for t in client.get_torrents())
	except TorrentClientError as e:
		debug(f"Cannot tell who has the name {name}: {e}")
		return any(name_key(held) == name_key(name) for held in replace_chain_names(previous))


def inherit_replaces(torrent, previous, suggested):
	"""torrent has replaced previous: it takes over what they were waiting to
	replace. Returns (the name torrent can take now, the lines telling it). A
	name one of those still has, or one further down, is left for when it goes
	(see name_the_ones_above for the latter)"""
	waiting = [name for old in previous for name in (pending_replaces.get(old.id) or {"old_names": {}})["old_names"].values()]
	if not waiting:
		return suggested, []
	if suggested and any(name_key(name) == name_key(suggested) for name in waiting):
		later, suggested = suggested, None
	else:
		later = replace_name(torrent, waiting)
		if suggested and name_held_below(previous, suggested):
			suggested = None
	inherited = pending_replaces.inherit(torrent.id, torrent.name, [old.id for old in previous], name=later,
										added={str(torrent.id): added_timestamp(torrent.added_date)})
	if not inherited:
		return suggested, []
	_pending_failed.discard(str(torrent.id))
	_pending_recheck.pop(str(torrent.id), None)
	names = names_text(list(inherited.values()))
	if later:
		return suggested, [get_text("REPLACE_INHERITED_RENAMES", names, html.escape(later))]
	return suggested, [get_text("REPLACE_INHERITED", names)]


def replaced_line(old, name):
	"""What tells that a torrent took the place of old: by where old was and
	how big, and by its name too unless it is the one the torrent takes"""
	where, size = html.escape(old.download_dir or ""), sizeof_fmt(old.total_size)
	if name and name_key(old.name) == name_key(name):
		return get_text("REPLACED", where, size)
	return get_text("REPLACED_NAMED", html.escape(old.name), where, size)


def replace_torrents(torrent, previous, suggested, rows):
	"""Deletes previous, with their data, and then gives torrent the name
	suggested (its subfolders and files too when the automatic rename includes
	them); None leaves it with the name it has. The manager deletes in the
	background and the old files can still be on disk when the rename runs,
	so the rename is retried for a while.
	rows are the ones of the table the text goes under: the new name is added.
	Returns (done, text): whether the torrents were deleted (None when they
	never will be, the manager refuses for good), and what to tell"""
	torrent_id = torrent.id
	lines = [replaced_line(old, suggested) for old in previous]
	try:
		client.remove_torrents([t.id for t in previous], delete_data=True)
	except TorrentClientError as e:
		warning(f"Cannot replace the torrents before {torrent_id}: {e}")
		# None: the manager will not do it however many times it is asked
		return (None if isinstance(e, PermanentTorrentError) else False), get_text("REPLACE_FAILED", html.escape(str(e)))
	debug(f"Replaced {', '.join(t.name for t in previous)} with {torrent.name}")
	suggested, inherited = inherit_replaces(torrent, previous, suggested)
	name_the_ones_above(torrent, previous)
	wait_until_removed([t.id for t in previous])
	if not suggested or suggested == torrent.name:
		return True, "\n".join(lines + inherited)
	try:
		# The contents go first, see auto_rename_torrent_files
		if auto_rename_enabled() and bot_settings.get("auto_rename_files"):
			files_renamed = auto_rename_torrent_files(client.get_torrent(torrent_id) or torrent)
			if files_renamed:
				inherited.append(files_renamed)
	except TorrentClientError as e:
		warning(f"Cannot rename the contents of {torrent.name} after replacing: {e}")
	for attempt in range(REPLACE_WAIT_ATTEMPTS):
		try:
			client.rename_torrent(torrent_id, suggested)
			rows.append(renamed_row(suggested))
			break
		except TorrentClientError as e:
			if attempt == REPLACE_WAIT_ATTEMPTS - 1:
				warning(f"Cannot rename {torrent.name} to {suggested} after replacing: {e}")
				lines.append(get_text("REPLACED_NOT_RENAMED", html.escape(suggested), html.escape(str(e))))
				break
			time.sleep(REPLACE_WAIT_DELAY)
	return True, "\n".join(lines + inherited)


def replace_previous(torrent_id, rows, only=None):
	"""Deletes, with their data, the torrents that have the name torrent_id
	should take, and renames it to that name, see replace_torrents. only, when
	given, are the ids a confirmation listed: nothing else is deleted, whatever
	has turned up since. rows, as in replace_torrents. Returns the text telling
	what was done"""
	try:
		torrent = client.get_torrent(torrent_id)
		suggested, previous = replace_targets(torrent) if torrent else (None, [])
	except TorrentClientError as e:
		warning(f"Cannot replace the torrents before {torrent_id}: {e}")
		return get_text("REPLACE_FAILED", html.escape(str(e)))
	if only is not None:
		previous = [t for t in previous if str(t.id) in only]
	if not previous:
		return get_text("REPLACE_NOTHING")
	return replace_torrents(torrent, previous, suggested, rows)[1]


# ---------------------------------------------------------------------------
# SCHEDULED REPLACEMENTS: the old torrent goes once it has seeded long enough
# ---------------------------------------------------------------------------
# Many private trackers ask for a minimum time seeding. With that minimum set
# (replace_min_seed_days), a replacement whose old torrent has not seeded it
# yet is written down (pending_replaces) instead of done, and the monitor does
# it when its time comes. The same goes for one marked by hand from the screen
# of a torrent that is still downloading: it waits for the download

# Polls in a row a torrent of a scheduled replacement has to be missing before
# it counts as gone: a manager that is starting lists its torrents bit by bit
PENDING_GONE_POLLS = 10
_pending_misses = {}  # (new id, torrent id) of a replacement and one of its torrents -> polls in a row the manager did not list it
_pending_failed = set()  # new ids whose replacement failed and was told: tried again in silence
# The seeding time is asked torrent by torrent, never read from the list:
# qBittorrent lists only what changed, and the time of a torrent nobody
# downloads from stays in its list as it was. Asking costs requests, so a
# replacement that still has to wait is not looked at again before it can be
# due (a torrent seeds a second per second at most), nor later than this many
# seconds, in case the manager counts some other way.
# new id -> (when to look again, what the wait depended on)
PENDING_RECHECK_MAX = 600
_pending_recheck = {}
REPLACE_MIN_DAYS_MAX = 3650  # No tracker asks for more, and a number typed with too many digits stays a number


def days_text(days):
	return get_text("MOVER_DAYS_ONE") if days == 1 else get_text("MOVER_DAYS_MANY", decimal(f"{days:g}"))


def replace_min_days():
	"""Days a torrent has to have seeded before it is replaced, 0 for none"""
	value = bot_settings.get("replace_min_seed_days")
	if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
		return 0
	return value


def torrent_done(torrent):
	return bool(torrent.is_finished) and (torrent.total_size or 0) > 0


def data_error(torrent):
	"""Whether the manager has a problem with the data of the torrent: it is
	no copy to keep in place of another while that lasts"""
	return torrent.status == TorrentStatus.ERROR and not torrent.error_is_tracker


def replace_wait(olds, entry=None):
	"""How long until every one of olds has seeded the minimum, as (seconds,
	stalled): stalled when one that still owes time is not seeding, so its
	time is not going by. entry is the scheduled replacement they are in.
	olds have to come from get_torrent: the list of a manager carries neither
	the limits nor, in qBittorrent, a seeding time that can be trusted"""
	now = time.time()
	min_seconds = replace_min_days() * pending_replaces.DAY
	wait, stalled = 0, False
	for old in olds:
		# Stopped by the manager at one of its limits: it will not seed any
		# longer, so no wait would add to what it has seeded
		if old.status == TorrentStatus.PAUSED and old.is_finished and client.supports_ratio_limit and seeding_limit_reached(old):
			continue
		left, counted = pending_replaces.seconds_left(old, min_seconds, entry["ts"] if entry else now, now)
		wait = max(wait, left)
		if left > 0 and counted and old.status != TorrentStatus.SEEDING:
			stalled = True
	return wait, stalled


def replace_when(new, olds, entry=None, short=False, lasting=False):
	"""When new replaces olds, in words, and whether that is now. short leaves
	out the reason for the wait, for the line of a torrent screen. lasting is
	for a notice, still there once that moment is gone: with the date, as a
	countdown would end up saying it was two days ago"""
	wait, stalled = replace_wait(olds, entry)
	if not replace_enabled():
		return get_text("REPLACE_WHEN_PAUSED"), False
	if data_error(new):
		return get_text("REPLACE_WHEN_ERROR"), False
	if not torrent_done(new):
		if wait > 0 and not short:
			return get_text("REPLACE_WHEN_DOWNLOADED_MIN", days_text(replace_min_days())), False
		return get_text("REPLACE_WHEN_DOWNLOADED"), False
	if wait <= 0:
		return get_text("REPLACE_WHEN_NOW"), True
	text = get_text("REPLACE_WHEN_IN", format_eta(wait))
	if not stalled:
		# Counted down by the app, to the minute so it is the same moment on
		# every repaint. Not while that time is not going by
		text = moment(math.ceil((time.time() + wait) / 60) * 60, text, lasting)
	if not short:
		text = get_text("REPLACE_WHEN_IN_WHY", text, days_text(replace_min_days()))
	if stalled:
		text += get_text("REPLACE_WHEN_STALLED")
	return text, False


def names_text(names):
	"""The torrents of a replacement in a line: the first one, and how many more"""
	names = [name for name in names if name] or ["?"]
	first = f"<b>{html.escape(names[0])}</b>"
	return first if len(names) == 1 else get_text("REPLACE_AND_MORE", first, len(names) - 1)


def replace_name(torrent, old_names):
	"""The name torrent takes when it replaces torrents with these names: its
	suggested one when one of them is what kept it from having it. None when
	it stays as it is, which is what replacing a torrent with another name
	does: the new one already has the name it should"""
	if not client.supports_rename:
		return None
	suggested = parse_name(torrent.name)
	if not suggested or suggested == torrent.name:
		return None
	return suggested if any(name_key(name) == name_key(suggested) for name in old_names) else None


def leaves_files_out(torrent):
	return any(priority == FILE_SKIP for priority in torrent.file_priorities.values())


def schedule_replace(torrent, previous, suggested=None):
	"""Writes down that torrent replaces previous when their time comes.
	Returns the entry, None when it cannot be: one of them is already to be
	replaced by another, or is to end up replacing torrent"""
	added = {str(t.id): added_timestamp(t.added_date) for t in [torrent] + list(previous)}
	entry = pending_replaces.schedule(torrent.id, torrent.name, [(t.id, t.name) for t in previous], name=suggested, added=added,
									whole=not leaves_files_out(torrent))
	if entry is not None:
		close_add_question(torrent.id)
		count_usage("replace_scheduled")
		_pending_failed.discard(str(torrent.id))
		_pending_recheck.pop(str(torrent.id), None)
	return entry


def replace_later_hint(torrent, previous, entry=None):
	"""What goes with the telling of a replacement that waits: that it will be
	done by itself or, while the old one is not seeding and so never gets
	there, what gets it going"""
	stalled = torrent_done(torrent) and not data_error(torrent) and replace_wait(previous, entry)[1]
	return get_text("REPLACE_SCHEDULED_HINT_STALLED" if stalled else "REPLACE_SCHEDULED_HINT")


def replace_scheduled_text(torrent, previous, entry):
	"""Tells that a replacement is written down, and when it will be done"""
	when, _ = replace_when(torrent, previous, entry, lasting=True)
	return f"{get_text('REPLACE_SCHEDULED', names_text([t.name for t in previous]), when)}\n{replace_later_hint(torrent, previous, entry)}"


def schedule_and_tell(torrent, previous, suggested=None):
	"""Schedules the replacement and returns the text that tells it"""
	entry = schedule_replace(torrent, previous, suggested)
	if entry is None:
		return next((problem for problem in (replace_chain_problem(torrent, old) for old in previous) if problem), get_text("REPLACE_NOTHING"))
	return replace_scheduled_text(torrent, previous, entry)


def changed_since(torrent, torrent_id, entry):
	"""Whether what the manager has under an id of a scheduled replacement is
	not the torrent it was scheduled with: removed and added again, or the id
	now names something else (the ids of another Download Station)"""
	if str(torrent.id) != str(torrent_id):
		return True
	before = entry["added"].get(str(torrent_id)) or 0
	return before > 0 and abs(added_timestamp(torrent.added_date) - before) > ADDED_AGAIN_SECONDS


def run_pending_replace(new_id, entry, rows):
	"""Does a scheduled replacement if its time has come. Returns what to tell,
	None when there is nothing to: it is not time yet, it cannot be looked at
	now, or it failed again. Only what it was scheduled with is deleted. rows,
	as in replace_torrents"""
	torrent = client.get_torrent(new_id)
	olds = [client.get_torrent(old_id) for old_id in entry["old"]]
	if torrent is None or any(old is None for old in olds):
		return None  # One of them is leaving: the monitor finds out which
	names = names_text(list(entry["old_names"].values()))
	if changed_since(torrent, new_id, entry):
		pending_replaces.cancel(new_id)
		return get_text("REPLACE_CANCELLED_NEW_GONE", html.escape(entry["new_name"]), names)
	if any(changed_since(old, old_id, entry) for old, old_id in zip(olds, entry["old"])):
		pending_replaces.cancel(new_id)
		return get_text("REPLACE_CANCELLED_OLD_GONE", html.escape(entry["new_name"]), names)
	if not torrent_done(torrent) or data_error(torrent):
		return None
	wait = replace_wait(olds, entry)[0]
	if wait > 0:
		_pending_recheck[new_id] = (time.time() + min(wait, PENDING_RECHECK_MAX), pending_wait_key(entry))
		return None
	if files_unknown(torrent) or any(files_unknown(old) for old in olds):
		return None  # Whether they share data cannot be told yet
	if entry["whole"] and leaves_files_out(torrent):
		# It was a whole copy when it was accepted and it is not any more
		pending_replaces.cancel(new_id)
		return get_text("REPLACE_CANCELLED_PARTIAL", names_text([old.name for old in olds]))
	if any(share_data(torrent, old) for old in olds):
		# Deleting its data would delete this download too
		pending_replaces.cancel(new_id)
		return get_text("REPLACE_CANCELLED_SHARED", names_text([old.name for old in olds]))
	for old in olds:
		shared = chain_shared(torrent, old)
		if shared == (None, None):
			return None
		if shared is not None and shared[1].id == old.id:
			# The same for a download further up the chain, which stays when this one is gone
			pending_replaces.cancel(new_id)
			return get_text("REPLACE_CANCELLED_SHARED_CHAIN", html.escape(old.name), html.escape(shared[0].name))
	suggested = (entry["name"] or replace_name(torrent, [old.name for old in olds])) if client.supports_rename else None
	if suggested == torrent.name:
		suggested = None
	# Taken out to do it: from here on a button that calls it off finds
	# nothing, and one pressed before this finds nothing done
	claimed = pending_replaces.claim(new_id, entry["old"])
	if claimed is None:
		return None
	done, text = replace_torrents(torrent, olds, suggested, rows)
	if done:
		_pending_failed.discard(new_id)
		count_usage("replace_scheduled_done")
		remove_new_at_limit(new_id)
		return text
	if done is None:
		_pending_failed.discard(new_id)
		return f"{text}\n{get_text('REPLACE_GAVE_UP')}"
	pending_replaces.restore(new_id, claimed)
	# Tried again on every poll, and told only the first time
	if new_id in _pending_failed:
		return None
	_pending_failed.add(new_id)
	return f"{text}\n{get_text('REPLACE_RETRYING')}"


def remove_new_at_limit(new_id):
	"""A torrent that reached its limit while it waited to replace another
	was left in the manager for that, see handle_seeding_stopped: with the
	automatic removal on, it goes now. Not one that still has another to
	replace, nor one that is to be replaced, whose data has to go with it"""
	if not auto_remove_ratio_enabled() or pending_replaces.get(new_id) is not None or pending_replaces.replaced_by(new_id) is not None:
		return
	try:
		torrent = client.get_torrent(new_id)
		reached = seeding_limit_reached(torrent) if torrent is not None and torrent.status == TorrentStatus.PAUSED else None
		if reached:
			remove_at_limit(torrent, *reached)
	except TorrentClientError as e:
		warning(f"Cannot look at the limit of {new_id} after it replaced another: {e}")


def pending_wait_key(entry):
	"""What the wait of a scheduled replacement depends on besides the time:
	when any of it changes, it is looked at again at once"""
	return replace_enabled(), replace_min_days(), tuple(entry["old"])


def pending_gone(new_id, torrent_id):
	"""Whether a torrent of a scheduled replacement has left the manager: it
	has to be missing from the list for PENDING_GONE_POLLS polls in a row, and
	the manager has to say it does not have it. Counted for each replacement
	on its own: one in the middle of a chain is looked at twice in a poll"""
	key = (new_id, torrent_id)
	misses = _pending_misses.get(key, 0) + 1
	_pending_misses[key] = misses
	if misses < PENDING_GONE_POLLS:
		return False
	del _pending_misses[key]
	return client.get_torrent(torrent_id) is None


def pending_old_gone(new_id, entry):
	"""Every torrent a replacement was going to delete has left the manager
	some other way: nothing is deleted. The new one takes the name it was
	waiting for, when it was, now that nobody has it"""
	lines = [get_text("REPLACE_CANCELLED_OLD_GONE", html.escape(entry["new_name"]), names_text(list(entry["old_names"].values())))]
	name = entry["name"]
	if name and client.supports_rename:
		try:
			torrent = client.get_torrent(new_id)
			if torrent is not None and torrent.name != name:
				with _rename_lock:
					if not name_already_exists(name, exclude_id=new_id):
						# The contents go first, see auto_rename_torrent_files
						if auto_rename_enabled() and bot_settings.get("auto_rename_files"):
							auto_rename_torrent_files(torrent)
						client.rename_torrent(new_id, name)
						lines.append(get_text("REPLACE_TOOK_NAME", html.escape(name)))
		except TorrentClientError as e:
			warning(f"Cannot rename {entry['new_name']} to {name} once what it replaced is gone: {e}")
	notify("\n".join(lines))


def check_pending_replace(new_id, entry, listed):
	"""One scheduled replacement on a poll of the monitor: done when its time
	has come, forgotten (and told) when one of its sides has left the manager"""
	if new_id not in listed:
		if pending_gone(new_id, new_id):
			pending_replaces.cancel(new_id)
			notify(get_text("REPLACE_CANCELLED_NEW_GONE", html.escape(entry["new_name"]), names_text(list(entry["old_names"].values()))))
		return
	_pending_misses.pop((new_id, new_id), None)
	unknown = False
	for old_id in list(entry["old"]):
		if old_id in listed:
			_pending_misses.pop((new_id, old_id), None)
		elif pending_gone(new_id, old_id):
			remaining = pending_replaces.drop_old(new_id, old_id)
			if remaining is None:
				pending_old_gone(new_id, entry)
				return
			entry = remaining
		else:
			unknown = True
	# Switched off, what is scheduled waits: nothing is deleted meanwhile
	if unknown or not replace_enabled() or not torrent_done(listed[new_id]):
		return
	until, key = _pending_recheck.get(new_id, (0, None))
	if time.time() < until and key == pending_wait_key(entry):
		return
	new = listed[new_id]
	rows = where_rows(new.download_dir, new.total_size)  # The same the completion notice tells of the one that stays
	told = run_pending_replace(new_id, entry, rows)
	if told:
		notify(with_table(get_text("REPLACE_DUE", html.escape(new.name)), rows, told))


def check_pending_replaces(torrents):
	"""The part of the monitor that does the scheduled replacements"""
	pending = pending_replaces.entries()
	listed = {str(t.id): t for t in torrents}
	# The end of a chain first, so each one takes its place before it is
	# replaced itself. Read again on its turn: the ones before may change it
	for new_id in sorted(pending, key=lambda torrent_id: len(pending_replaces.below(torrent_id))):
		entry = pending_replaces.get(new_id)
		if entry is None:
			continue
		try:
			check_pending_replace(new_id, entry, listed)
		except TorrentClientError as e:
			debug(f"Cannot look at the scheduled replacement of {entry['new_name']} now: {e}")
		except Exception as e:
			warning(f"Cannot look at the scheduled replacement of {entry['new_name']}: {e}")
	# What is no longer waited for is not counted any more
	waited = {(new_id, torrent_id) for new_id, entry in pending.items() for torrent_id in [new_id] + entry["old"]}
	for key in [key for key in _pending_misses if key not in waited]:
		del _pending_misses[key]
	for new_id in [key for key in _pending_recheck if key not in pending]:
		del _pending_recheck[new_id]
	_pending_failed.intersection_update(pending)


def pending_sides(torrent, entry, new_id):
	"""(new, olds) of a scheduled replacement torrent is in, asking the manager
	for the others. new is None when it is gone, and so are left out the olds"""
	def fetch(torrent_id):
		return torrent if str(torrent_id) == str(torrent.id) else client.get_torrent(torrent_id)
	return fetch(new_id), [old for old in (fetch(old_id) for old_id in entry["old"]) if old is not None]


def pending_detail_lines(torrent):
	"""The lines of the screen of a torrent that is in a scheduled replacement:
	one for what it replaces and one for what replaces it, both in the middle
	of a chain and neither when it is in none"""
	lines = []
	entry = pending_replaces.get(torrent.id)
	if entry is not None:
		new, olds = pending_sides(torrent, entry, torrent.id)
		names = names_text([old.name for old in olds] or list(entry["old_names"].values()))
		if not olds:
			lines.append(get_text("INFO_REPLACES_GONE", names))
		else:
			lines.append(get_text("INFO_REPLACES", names, replace_when(new, olds, entry, short=True)[0]))
	found = pending_replaces.replaced_by(torrent.id)
	if found is not None:
		new_id, entry = found
		new, olds = pending_sides(torrent, entry, new_id)
		if new is None:
			lines.append(get_text("INFO_REPLACED_BY_GONE", names_text([entry["new_name"]])))
		else:
			lines.append(get_text("INFO_REPLACED_BY", names_text([new.name]), replace_when(new, olds, entry, short=True)[0]))
	return lines


def cancel_pending_of(torrent_id, side=None):
	"""Forgets the scheduled replacement the torrent is in: the whole of it
	from the new one, and only its part from an old one. side tells which when
	it is in two, "new" for the one where it replaces and "old" for the one
	where it is replaced"""
	if side != "old":
		entry = pending_replaces.cancel(torrent_id)
		if entry is not None:
			# Not asked again when it finishes
			pending_replaces.decline(torrent_id, entry["added"].get(str(torrent_id)) or 0)
			return True
	if side == "new":
		return False
	found = pending_replaces.replaced_by(torrent_id)
	if found is None:
		return False
	new_id, entry = found
	if pending_replaces.drop_old(new_id, torrent_id) is None:
		pending_replaces.decline(new_id, entry["added"].get(str(new_id)) or 0)  # It was the only one: the same as from the new one
	return True


def forget_replaces_before(torrent):
	"""A torrent removed and added again is not the one its scheduled
	replacements were about: those go, but not one accepted since"""
	torrent_id, added = str(torrent.id), added_timestamp(torrent.added_date)

	def about_another(entry):
		return abs((entry["added"].get(torrent_id) or 0) - added) > ADDED_AGAIN_SECONDS

	entry, found = pending_replaces.get(torrent_id), pending_replaces.replaced_by(torrent_id)
	if entry is not None and about_another(entry):
		pending_replaces.cancel(torrent_id)
	if found is not None and about_another(found[1]):
		pending_replaces.drop_old(found[0], torrent_id)


# Replacing by hand: from the screen of a torrent, the one it replaces is
# picked among the ones with a similar title or, when it is none of those,
# looked for by name. It is the way when the bot cannot tell for sure that one
# is a newer copy of the other
REPLACE_PICK_MAX = 8  # Torrents offered with a button for a search


def replace_pick_ask(chat_id, user_id, message_id, torrent, filter_key, page, thread_id=None):
	"""Asks which torrent the one on screen replaces"""
	minimum = replace_min_days()
	text = get_text("REPLACE_PICK_ASK", html.escape(torrent.name),
					get_text("REPLACE_PICK_ASK_MIN", days_text(minimum)) if minimum > 0 else "")
	ask_for_input(chat_id, user_id, "replacePick", text, thread_id=thread_id, message_id=message_id,
				torrent_id=str(torrent.id), filter_key=filter_key, page=str(page),
				back_call=build_call("info", torrent.id, filter_key, page))


def title_and_place(name):
	"""What a name is compared by to suggest it, as (its title words, year,
	season, episode), with None for what it does not say"""
	try:
		metadata = parse_metadata(name or "")
		identity = series_identity(name or "") if metadata.get("is_series") else None
	except TemplateError:
		metadata, identity = {}, None
	title = (identity or {}).get("title") or metadata.get("title") or name
	year = str(metadata.get("year") or "")
	episode = str(metadata.get("episode_number") or "")
	return (set(title_key(title).split()), int(year) if year.isdigit() else None, (identity or {}).get("season"),
			episode.lstrip("0") or episode or None)


def title_likeness(ours, theirs):
	"""How alike two names are, 0 for not enough to suggest one for the other,
	see title_and_place. The whole title of one has to be in the other, or half
	of the words of both be the same. Another year, season, episode or number
	in the title is another thing, however alike the rest is"""
	(words, year, season, episode), (other_words, other_year, other_season, other_episode) = ours, theirs
	common = words & other_words
	if not any(len(word) > 1 and not word.isdigit() for word in common) and words != other_words:
		return 0
	if season is None and other_season is None and year and other_year and abs(year - other_year) > 1:
		return 0
	if season != other_season or (episode and other_episode and episode != other_episode):
		return 0
	numbers, other_numbers = ({word for word in side if word.isdigit()} for side in (words, other_words))
	if numbers and other_numbers and not numbers & other_numbers:
		return 0
	likeness = len(common) / len(words | other_words)
	return likeness if likeness >= 0.5 or common in (words, other_words) else 0


def similar_to_replace(torrent):
	"""The torrents that look like an older copy of torrent, the most alike
	first, for it to replace by hand. Not the ones the replacements already
	scheduled would not let it replace"""
	ours, key = title_and_place(torrent.name), replace_key(torrent.name)
	found = []
	for other in sort_torrents(client.get_torrents()):
		if str(other.id) == str(torrent.id):
			continue
		likeness = title_likeness(ours, title_and_place(other.name))
		if likeness and replace_chain_problem(torrent, other) is None:
			found.append((key is not None and replace_key(other.name) == key, likeness, other))
	return [other for _, _, other in sorted(found, key=lambda item: item[:2], reverse=True)]


def build_replace_pick(torrent_id, filter_key, page, query=None):
	"""The torrents a search found for the one on screen to replace or, with
	no query, the ones that look like it. None when none does"""
	back = build_call("info", torrent_id, filter_key, page)
	torrent = client.get_torrent(torrent_id)
	if torrent is None:
		return get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page))
	if query is None:
		found = similar_to_replace(torrent)
		if not found:
			return None
	else:
		found = [t for t in sort_torrents(client.get_torrents(query=query)) if str(t.id) != str(torrent.id)]
	shown = found[:REPLACE_PICK_MAX]
	lines = [get_text("REPLACE_PICK_TITLE", html.escape(torrent.name)), ""]
	if query is None:
		lines.append(get_text("REPLACE_PICK_SIMILAR"))
		if len(found) > len(shown):
			lines.append(get_text("REPLACE_PICK_SIMILAR_MORE", len(found) - len(shown)))
	elif not found:
		lines.append(get_text("REPLACE_PICK_NONE", html.escape(query)))
	else:
		lines.append(get_text("REPLACE_PICK_RESULTS", html.escape(query)))
		if len(found) > len(shown):
			lines.append(get_text("REPLACE_PICK_MORE", len(found) - len(shown)))
	markup = InlineKeyboardMarkup(row_width=1)
	pick_ctx = new_action_context("p", torrent_id=str(torrent.id), filter_key=filter_key, page=str(page),
								candidates=[str(t.id) for t in shown])
	for index, candidate in enumerate(shown):
		markup.add(InlineKeyboardButton(f"{STATUS_EMOJI.get(candidate.status, '')} {truncate(candidate.name)}",
										callback_data=build_call("rpPick", pick_ctx, index)))
	nav_ctx = new_nav_context(str(torrent.id), filter_key, str(page))
	markup.add(InlineKeyboardButton(get_text("BUTTON_REPLACE_SEARCH" if query is None else "BUTTON_REPLACE_SEARCH_AGAIN"), callback_data=build_call("rpType", nav_ctx)))
	markup.row(InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=back),
			InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")))
	return "\n".join(lines), markup


def replace_chain_problem(torrent, old):
	"""Why the replacements already scheduled do not let torrent replace old,
	in words, None when they do"""
	found = pending_replaces.replaced_by(old.id)
	if found is not None:
		return get_text("REPLACE_PICK_BUSY", html.escape(old.name), html.escape(found[1]["new_name"]))
	if str(torrent.id) in pending_replaces.below(old.id):
		return get_text("REPLACE_PICK_LOOP", html.escape(old.name), html.escape(torrent.name))
	return None


def replace_pick_problem(torrent, old):
	"""Why torrent cannot replace old, in words, None when it can"""
	problem = replace_chain_problem(torrent, old)
	if problem:
		return problem
	if files_unknown(torrent) or files_unknown(old):
		# Never deleted without knowing: a file request that fails must not pass for nothing shared
		return get_text("REPLACE_PICK_UNKNOWN")
	if share_data(torrent, old):
		return get_text("REPLACE_PICK_SHARED", html.escape(old.name))
	shared = chain_shared(torrent, old)
	if shared == (None, None):
		return get_text("REPLACE_PICK_UNKNOWN")
	if shared is not None:
		return get_text("REPLACE_PICK_SHARED_CHAIN", html.escape(shared[1].name), html.escape(shared[0].name))
	return None


def picked_torrents(ctx_id, index):
	"""(context, new, old) of a button of the torrents found, with None for
	what is no longer there: the context expires, and the torrents can leave"""
	ctx = get_action_context(ctx_id, "p")
	if ctx is None:
		return None, None, None
	try:
		old_id = ctx["candidates"][int(index)]
	except (ValueError, IndexError):
		return ctx, client.get_torrent(ctx["torrent_id"]), None
	return ctx, client.get_torrent(ctx["torrent_id"]), client.get_torrent(old_id)


def build_replace_pick_confirm(ctx_id, index):
	"""What picking a torrent to replace will do, before it does it"""
	ctx, torrent, old = picked_torrents(ctx_id, index)
	if ctx is None:
		return get_text("REPLACE_PICK_EXPIRED"), back_close_markup()
	back = build_call("info", ctx["torrent_id"], ctx["filter_key"], ctx["page"])
	if torrent is None or old is None:
		return get_text("TORRENT_NOT_FOUND"), back_close_markup(back if torrent else build_call("list", ctx["filter_key"], ctx["page"]))
	problem = replace_pick_problem(torrent, old)
	if problem:
		return problem, back_close_markup(back)
	when, now = replace_when(torrent, [old])
	when = get_text("REPLACE_PICK_WHEN_NOW") if now else f"{get_text('REPLACE_PICK_WHEN_LATER', when)}\n{replace_later_hint(torrent, [old])}"
	text = (f"{get_text('REPLACE_PICK_CONFIRM')}\n\n{replace_sides(torrent, [old], replace_name(torrent, replace_chain_names([old])), when)}"
			f"{replace_chain_notes(torrent, [old])}")
	markup = InlineKeyboardMarkup(row_width=1)
	markup.add(InlineKeyboardButton(get_text("BUTTON_REPLACE_CONFIRM"), callback_data=build_call("rpOk", ctx_id, index), style=STYLE_ON))
	markup.row(*back_close_row(back))
	return text, markup


def replace_picked(chat_id, message_id, ctx_id, index, thread_id=None):
	"""The confirmed replacement by hand: done now when it can be, and written
	down for the monitor when it has to wait. Either way it tells what there
	is, with the way back to the torrent that stays"""
	ctx, torrent, old = picked_torrents(ctx_id, index)
	if ctx is None:
		edit_message(chat_id, message_id, get_text("REPLACE_PICK_EXPIRED"), back_close_markup())
		return
	back = build_call("info", ctx["torrent_id"], ctx["filter_key"], ctx["page"])
	if torrent is None or old is None:
		edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"),
					back_close_markup(back if torrent else build_call("list", ctx["filter_key"], ctx["page"])))
		return
	problem = replace_pick_problem(torrent, old)
	if problem:
		edit_message(chat_id, message_id, problem, back_close_markup(back))
		return
	count_usage("replace_by_hand")
	if not replace_when(torrent, [old])[1]:
		# Told as the notices tell it, with the way back to the torrent, whose screen keeps saying it
		edit_message(chat_id, message_id, schedule_and_tell(torrent, [old]), back_close_markup(back))
		return
	edit_message(chat_id, message_id, get_text("REPLACING"))
	rows = where_rows(torrent.download_dir, torrent.total_size)
	done, text = replace_torrents(torrent, [old], replace_name(torrent, [old.name]), rows)
	if done:
		text = with_table(get_text("REPLACED_BY_HAND", html.escape(torrent.name)), rows, text)
	edit_message(chat_id, message_id, text, back_close_markup(back))


def show_replace(chat_id, message_id, torrent_id, confirm):
	"""The replace confirmation listing what would be deleted (confirm), or the
	completion notice with its offer again. The confirm button carries exactly
	the torrents listed: what turns up afterwards is never deleted with them"""
	torrent = client.get_torrent(torrent_id)
	if torrent is None:
		edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), close_markup())
		return
	suggested, previous = replace_targets(torrent)
	completed = completed_text(torrent)
	if not previous:
		edit_message(chat_id, message_id, f"{completed}\n\n{get_text('REPLACE_NOTHING')}")
	elif not confirm:
		edit_message(chat_id, message_id, *replace_offer(torrent, suggested, previous))
	else:
		when = get_text("REPLACE_PICK_WHEN_NOW")
		if replace_wait(previous)[0] > 0:
			# Not deleted on confirming: said before it is asked
			when = f"{get_text('REPLACE_PICK_WHEN_LATER', replace_when(torrent, previous)[0])}\n{replace_later_hint(torrent, previous)}"
		text = (f"{get_text('REPLACE_CONFIRM')}\n\n{replace_sides(torrent, previous, None if suggested == torrent.name else suggested, when)}"
				f"{replace_chain_notes(torrent, previous)}")
		replace_ctx = new_action_context("r", torrent_id=str(torrent.id), previous=[str(t.id) for t in previous])
		markup = InlineKeyboardMarkup(row_width=1)
		markup.add(InlineKeyboardButton(get_text("BUTTON_REPLACE_CONFIRM"), callback_data=build_call("replaceOk", replace_ctx), style=STYLE_ON))
		markup.row(*back_close_row(build_call("replaceNo", torrent.id)))
		edit_message(chat_id, message_id, text, markup)


def replace_confirmed(torrent, only, rows):
	"""What pressing the confirmation of a replacement does, as the text that
	tells it: the torrents it listed (only) are deleted now, or written down
	for the monitor while they have not seeded the minimum. rows, as in
	replace_torrents"""
	try:
		full = client.get_torrent(torrent.id)
		suggested, previous = replace_targets(full) if full else (None, [])
	except TorrentClientError as e:
		warning(f"Cannot replace the torrents before {torrent.id}: {e}")
		return get_text("REPLACE_FAILED", html.escape(str(e)))
	previous = [t for t in previous if str(t.id) in only]
	if not previous:
		return get_text("REPLACE_NOTHING")
	# Only the seeding is waited for: the button comes with the completion notice
	if replace_wait(previous)[0] <= 0:
		return replace_torrents(full, previous, suggested, rows)[1]
	return schedule_and_tell(full, previous, suggested)


def with_table(text, rows, *rest):
	"""A text with its details in a table under it, and what goes after"""
	return "\n".join(part for part in (text, rich_text.table(rows), *rest) if part)


def where_rows(download_dir, size):
	"""Where a torrent is and how big, in a table. A magnet has no size until
	its metadata arrives"""
	rows = [[get_text("INFO_DIR"), rich_text.copyable(download_dir or "")]]
	return rows + [[get_text("INFO_SIZE"), sizeof_fmt(size)]] if size and size > 0 else rows


def completed_text(torrent, rows=()):
	"""The completion notice, before whatever goes with it. rows are what its
	table tells besides where the torrent is"""
	return with_table(get_text("NOTIFY_COMPLETED", html.escape(torrent.name or "")), where_rows(torrent.download_dir, torrent.total_size) + list(rows))


def replace_offer(torrent, suggested, previous=None):
	"""The completion notice of a torrent that can replace another, with the
	buttons that do it or leave both. When the copies it would replace have a
	name of their own (see replace_by_name) they are told as they are called"""
	if previous and not replace_by_name(previous, suggested):
		offer = get_text("REPLACE_OFFER_NAMED", names_text([t.name for t in previous]))
	else:
		offer = get_text("REPLACE_OFFER", html.escape(suggested))
	text = f"{completed_text(torrent)}\n{offer}"
	markup = InlineKeyboardMarkup()
	markup.row(InlineKeyboardButton(get_text("BUTTON_REPLACE"), callback_data=build_call("replace", torrent.id), style=STYLE_SUGGESTED),
			InlineKeyboardButton(get_text("BUTTON_REPLACE_SKIP"), callback_data=build_call("replaceSkip", torrent.id)))
	return text, markup


def replace_sides(torrent, previous, name, when):
	"""What a confirmed replacement deletes, and when, and what stays: in the
	same rows, to compare them. name is the one torrent takes, None when it
	keeps its own"""
	goes = [with_table(f"<b>{html.escape(old.name)}</b>", where_rows(old.download_dir, old.total_size)) for old in previous]
	rows = where_rows(torrent.download_dir, torrent.total_size)
	if name:
		rows.append([get_text("REPLACE_NEW_NAME"), f"<b>{html.escape(name)}</b>"])
	return "\n".join([get_text("REPLACE_GOES"), *goes, f"{when}\n", get_text("REPLACE_STAYS" if name else "REPLACE_STAYS_NAMED"),
					with_table(f"<b>{html.escape(torrent.name)}</b>", rows)])


def replace_items(torrents):
	"""What a replacement would delete, one by one"""
	return "\n".join(with_table(f"🗑️ <b>{html.escape(t.name)}</b>", where_rows(t.download_dir, t.total_size)) for t in torrents)


def add_replace_offer(torrent):
	"""The block of an add message that offers to replace what the torrent is
	a new copy of, with its buttons: (text, markup), or (None, None). Nothing
	is deleted on accepting, the replacement is scheduled for when it has
	downloaded. A magnet has no files yet to compare: it is asked on completion"""
	if not replace_suggest_enabled() or torrent_done(torrent) or pending_replaces.get(torrent.id) is not None:
		return None, None
	try:
		suggested, previous = replace_targets(torrent)
		if not previous or (auto_replace_enabled() and replace_by_name(previous, suggested)):
			return None, None  # Done on its own when it finishes, and told so
		when = replace_when(torrent, previous)[0]
	except TorrentClientError as e:
		warning(f"Cannot look for what {torrent.name} would replace: {e}")
		return None, None
	count_usage("add_replace_offer")
	_closed_add_questions.discard(str(torrent.id))
	ctx_id = new_action_context("r", torrent_id=str(torrent.id), previous=[str(t.id) for t in previous])
	markup = InlineKeyboardMarkup()
	markup.row(InlineKeyboardButton(get_text("BUTTON_REPLACE"), callback_data=build_call("addRep", ctx_id, torrent.id), style=STYLE_SUGGESTED),
			InlineKeyboardButton(get_text("BUTTON_REPLACE_SKIP"), callback_data=build_call("addRepNo", torrent.id)))
	return get_text("ADD_REPLACE_OFFER", replace_items(previous), when), markup


# An add message whose question about replacing is open is remembered (see
# pending_replaces.ask), to take the question out of it once it is settled or
# asked somewhere else: there is only one place to answer it at a time
_closed_add_questions = set()  # Torrents whose question was closed, for a message painted late


def add_question_of(markup):
	"""The torrent an add message asks about, from its buttons, or None"""
	for row in getattr(markup, "keyboard", None) or []:
		for button in row:
			parts = (button.callback_data or "").split("|")
			if parts[0] == "addRepNo":
				return parts[1]
	return None


def without_closed_question(text, markup):
	"""A message that was being worked on (the move of its series folder)
	while its question was closed is not painted with it again"""
	torrent_id = add_question_of(markup)
	if torrent_id not in _closed_add_questions:
		return text, markup
	return with_replace_block(text, settled_answer(torrent_id)), only_buttons(markup, SERIES_COMMANDS)


def remember_add_question(chat_id, message_id, text, markup):
	torrent_id = add_question_of(markup)
	if torrent_id is not None:
		rest = only_buttons(markup, SERIES_COMMANDS)
		pending_replaces.ask(torrent_id, chat_id, message_id, text,
							[[[b.text, b.callback_data, b.style] for b in row] for row in rest.keyboard] if rest else [])


def close_add_question(torrent_id):
	"""Takes the question about replacing out of the add message of a torrent,
	with its buttons. Nothing when it has none open"""
	_closed_add_questions.add(str(torrent_id))
	question = pending_replaces.take_question(torrent_id)
	if question is None:
		return
	rows = [[InlineKeyboardButton(text, callback_data=data, style=style) for text, data, style in row] for row in question["buttons"]]
	edit_message(question["chat"], question["message"], with_replace_block(question["text"], None), InlineKeyboardMarkup(keyboard=rows) if rows else None)


def with_replace_block(message_html, text):
	"""The add message with its question about replacing changed for text, or
	taken out without one"""
	blocks = (message_html or "").split("\n\n")
	if any(starts_as(block, "ADD_REPLACE_OFFER") for block in blocks):
		blocks = [text if starts_as(block, "ADD_REPLACE_OFFER") else block for block in blocks]
	else:
		blocks.append(text)
	return "\n\n".join(block for block in blocks if block)


def keep_both(torrent):
	"""The torrent replaces nothing: neither what was scheduled, wherever it
	was accepted, nor asked again"""
	pending_replaces.cancel(torrent.id)
	pending_replaces.decline(torrent.id, added_timestamp(torrent.added_date))


def settled_answer(torrent_id):
	"""What became of a question that is no longer open, or None when there is
	nothing to tell in its place"""
	try:
		torrent, entry = client.get_torrent(torrent_id), pending_replaces.get(torrent_id)
		if torrent is None:
			return None
		if entry is not None:
			olds = [old for old in (client.get_torrent(old_id) for old_id in entry["old"]) if old is not None]
			return replace_scheduled_text(torrent, olds, entry) if olds else None
		return get_text("ADD_REPLACE_KEPT") if pending_replaces.is_declined(torrent.id, added_timestamp(torrent.added_date)) else None
	except TorrentClientError as e:
		debug(f"Cannot tell what became of the question about {torrent_id}: {e}")
		return None


def answer_add_replace(chat_id, message_id, command, args, message_html, kept):
	"""The answer to the question of an add message. kept are the buttons of
	the other question it may have"""
	def tell(text, markup=kept):
		edit_message(chat_id, message_id, with_replace_block(message_html, text), markup)

	torrent_id = args[-1]
	if pending_replaces.take_question(torrent_id, chat_id, message_id) is None:
		# Already answered or asked somewhere else (a second tap, a message left
		# from before): nothing is decided here, it shows what was
		tell(settled_answer(torrent_id))
		return
	_closed_add_questions.add(str(torrent_id))
	torrent = client.get_torrent(torrent_id)
	if torrent is None:
		tell(get_text("TORRENT_NOT_FOUND"))
		return
	if command == "addRepNo":
		keep_both(torrent)
		tell(get_text("ADD_REPLACE_KEPT"))
		return
	if pending_replaces.get(torrent.id) is None and torrent_done(torrent) and not bot_settings.get("notify_completed"):
		# It finished meanwhile and no notice told it, so it would be deleted
		# now: confirmed first. With the notice on, the question only stays open
		# until the next poll, which does what was asked and tells it
		show_replace(chat_id, message_id, torrent.id, confirm=True)
		return
	ctx = get_action_context(args[0], "r")
	suggested, previous = replace_targets(torrent)
	if ctx is None:
		# Expired or from before a restart, what it listed is not known: asked again, listed now
		text, markup = add_replace_offer(torrent)
		if text and kept:
			markup.keyboard.extend(kept.keyboard)
		tell(text or get_text("REPLACE_NOTHING"), markup or kept)
		return
	previous = [t for t in previous if str(t.id) in ctx["previous"]]
	tell(schedule_and_tell(torrent, previous, suggested) if previous else get_text("REPLACE_NOTHING"))


def completed_pending_text(torrent, entry, rows):
	"""What the completion notice of a torrent with a scheduled replacement
	adds, as (text, done): the replacement, done right now when nothing is
	left to wait for, or when it will be. None when there is nothing to add.
	rows, as in replace_torrents"""
	try:
		told = run_pending_replace(str(torrent.id), entry, rows) if replace_enabled() else None
		if told:
			return told, True
		olds = [old for old in (client.get_torrent(old_id) for old_id in entry["old"]) if old is not None]
	except TorrentClientError as e:
		debug(f"Cannot look at the scheduled replacement of {torrent.name} now: {e}")
		return None, False
	if not olds or pending_replaces.get(torrent.id) is None:
		return None, False
	return replace_scheduled_text(torrent, olds, entry), False


def handle_completed(torrent):
	"""Tells that a download finished and, when it can replace a torrent that
	has the name it should have, replaces it (automatic setting) or offers to.
	With a minimum seeding time the replacement waits for it, see the
	scheduled replacements, and one already scheduled is told with the notice"""
	notify_on = bot_settings.get("notify_completed")
	if notify_on:
		count_usage("auto_notify_completed")
	text = completed_text(torrent)
	rows = []  # What a replacement done now adds to its table
	if not replace_enabled():
		if notify_on:
			notify(text)
		return
	entry = pending_replaces.get(torrent.id)
	if entry is not None:
		told, done = completed_pending_text(torrent, entry, rows)
		# Told even with the notice off when data was deleted
		if told and (done or notify_on):
			notify(f"{completed_text(torrent, rows)}\n\n{told}")
		elif notify_on:
			notify(text)
		return
	# Said no when it was added, or called off since: not asked again
	declined = pending_replaces.is_declined(torrent.id, added_timestamp(torrent.added_date))
	offers = notify_on and replace_suggest_enabled()
	suggested, previous = replace_targets(torrent) if not declined and (offers or auto_replace_enabled()) else (None, [])
	if notify_on or auto_replace_enabled():
		# Asked again here, or settled: two open questions about the same could get two answers
		close_add_question(torrent.id)
	if previous and auto_replace_enabled() and replace_by_name(previous, suggested):
		count_usage("auto_replace")
		# Told even with the notice off: data was deleted, or is going to be
		if replace_wait(previous)[0] <= 0:
			# only the copies that made it a replacement by name: if one of them
			# has gone by the time it is looked at again, another copy that only
			# shares what it is must not take its place without being asked
			told = replace_previous(torrent.id, rows, only=[str(t.id) for t in previous])
			notify(f"{completed_text(torrent, rows)}\n\n{told}")
		else:
			notify(f"{text}\n\n{schedule_and_tell(torrent, previous, suggested)}")
	elif previous and offers:
		offer_text, markup = replace_offer(torrent, suggested, previous)
		notify(offer_text, reply_markup=markup)
	elif notify_on:
		notify(text)


def seeding_limit_reached(torrent):
	"""The limit of the manager that stopped a torrent that was seeding, as
	(kind, text telling it), or None when it reached none: someone paused it.
	Ratio, and seeding time where the manager has it (only qBittorrent)"""
	if torrent.ratio_limit >= 0 and torrent.ratio + 0.005 >= torrent.ratio_limit:
		return "ratio", get_text("LIMIT_REACHED_RATIO", decimal(f"{torrent.ratio_limit:g}"))
	if torrent.seeding_time_limit > 0 and torrent.seeding_time >= torrent.seeding_time_limit:
		return "seeding time", get_text("LIMIT_REACHED_TIME", format_eta(torrent.seeding_time_limit))
	return None


def handle_seeding_stopped(torrent_id):
	"""A torrent went from seeding to stopped: when it was a limit of the
	manager that stopped it (and not someone pausing it), removes it from the
	manager (automatic removal) or, for the ratio limit, tells so with a way to
	keep it seeding. The light listing does not carry the limits, so they are
	read here"""
	torrent = client.get_torrent(torrent_id)
	reached = seeding_limit_reached(torrent) if torrent else None
	if reached is None:
		return
	replaced = pending_replaces.replaced_by(torrent.id)
	if replaced is not None:
		# It is going to be replaced, which deletes its data too: it stays in
		# the manager for that. It will not seed any more, so its seeding is no
		# longer waited for (see replace_wait): looked at on this same poll
		_pending_recheck.pop(replaced[0], None)
		return
	# One that waits to replace another stays as well: removed, the old copy
	# would never be deleted. It goes once it has replaced it
	if auto_remove_ratio_enabled() and pending_replaces.get(torrent.id) is None:
		remove_at_limit(torrent, *reached)
		return
	if reached[0] != "ratio" or not bot_settings.get("notify_ratio_reached"):
		return
	count_usage("auto_notify_ratio")
	markup = InlineKeyboardMarkup()
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_KEEP_SEEDING"), callback_data=build_call("keepSeeding", torrent.id)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	notify(get_text("NOTIFY_RATIO_REACHED", html.escape(torrent.name), decimal(f"{torrent.ratio_limit:g}")), reply_markup=markup)


def remove_at_limit(torrent, kind, reason):
	"""Removes from the manager a torrent one of its limits stopped. Only the
	torrent: its files stay where they are. The monitor sees the stop once, so
	a removal that fails is told even with the notice off: nothing will try
	again and the torrent is still there"""
	name = html.escape(torrent.name)
	try:
		client.remove_torrents([torrent.id], delete_data=False)
	except TorrentClientError as e:
		warning(f"Cannot remove {torrent.name}, which reached its {kind} limit: {e}")
		notify(get_text("NOTIFY_AUTO_REMOVE_FAILED", name, reason, html.escape(str(e))))
		return
	count_usage("auto_remove_ratio")
	debug(f"Removed {torrent.name}, which reached its {kind} limit")
	if bot_settings.get("notify_auto_removed"):
		notify(with_table(get_text("NOTIFY_AUTO_REMOVED", name, reason), where_rows(torrent.download_dir, torrent.total_size)))


# Torrents added through the bot that the monitor has not seen yet: id -> ts.
# The lock is held for the whole add, so the monitor can never classify as
# external a torrent the manager already lists but the bot has not registered
_bot_adds_lock = threading.Lock()
_bot_added_ids = {}
BOT_ADDED_TTL = 3600  # Seconds an unseen id is kept (torrent deleted before the next poll)

# Adds that failed but may still land: a manager that is busy can take the
# torrent after the bot gave up waiting for its answer. Info hash -> what the
# add was for, so the monitor finishes it as the bot's own add instead of
# telling it as an external one
_late_adds = {}


def add_torrent_from_bot(late_add=None, **kwargs):
	"""Adds the torrent and registers it as the bot's. When the add fails and
	late_add is given (the context to finish it with), the torrent is watched
	for in case the manager takes it anyway"""
	with _bot_adds_lock:
		now = time.time()
		for registry in (_bot_added_ids, _late_adds):
			for key, entry in list(registry.items()):
				if now - (entry["ts"] if isinstance(entry, dict) else entry) > BOT_ADDED_TTL:
					del registry[key]
		try:
			torrent = client.add_torrent(**kwargs)
		except PermanentTorrentError:
			raise  # Refused for good (or there already): nothing can land late
		except TorrentClientError:
			if late_add is not None:
				# Every id it can get: a v2 torrent is known by two
				# One entry under every key, so that it is found by any and leaves with all
				entry = dict(late_add, ts=now)
				for key in add_keys(kwargs.get("magnet"), kwargs.get("torrent_data")):
					_late_adds[key] = entry
			raise
		_bot_added_ids[str(torrent.id)] = now
	# Whatever had this id before is gone: the limits of its tracker are for this one to get
	tracker_limits.unmark([torrent.id])
	return torrent


def pop_late_add(torrent_id):
	"""The context of a failed add that turned out to land as torrent_id, or
	None. Must be called holding _bot_adds_lock"""
	found = _late_adds.pop(str(torrent_id).lower(), None)
	if found is not None:
		# The other keys of the same add: left behind, another torrent could be taken for it
		for key in [key for key, entry in _late_adds.items() if entry is found]:
			del _late_adds[key]
	return found


def add_keys(magnet, torrent_data):
	"""What a torrent added from this magnet or .torrent is told by once in
	the manager: its info hashes, and where the manager gives its torrents
	ids of its own (Download Station), what it keeps of the link or the file.
	Asked to the class: the manager may be down, which is when it matters"""
	holder = getattr(client, "_instance", None)
	if holder is None:
		holder = getattr(client, "_class", None) or type(client)
	keys = getattr(holder, "add_keys", None)
	return list(keys(magnet, torrent_data)) if keys else expected_torrent_ids(magnet, torrent_data)


def torrent_add_keys(torrent_id):
	"""What the torrent goes by among the add_keys of the adds still waited
	for. With none waited for, only its id: the manager is not asked"""
	keys = [str(torrent_id).lower()]
	asked = getattr(client, "torrent_keys", None)
	if asked and (_late_adds or len(queued_adds)):
		try:
			keys += [key for key in asked(torrent_id) if key not in keys]
		except TorrentClientError:
			pass
	return keys


def find_queued_add(torrent_id):
	"""The queued add whose torrent is torrent_id, or None"""
	for key in torrent_add_keys(torrent_id):
		queued = queued_adds.find(key)
		if queued is not None:
			return queued
	return None


def perform_add_torrent(pending, download_dir, chat_id=None, thread_id=None, category=None, automatic=False):
	"""Adds the torrent and returns the result (text, markup): add + optional
	auto-rename + optional low space warning, and when it was added without
	asking (automatic), the folder of its series. With the automatic move on
	and no doubt about that folder, the torrent goes straight there instead of
	to download_dir; otherwise it is offered under the message"""
	return add_with_context(pending, add_context(pending, download_dir, chat_id, thread_id, category, automatic))


def add_context(pending, download_dir, chat_id=None, thread_id=None, category=None, automatic=False):
	"""What an add is for: where it goes and where it is told. It is worked
	out once, so an add that is retried later goes where it was going to go"""
	series_title = None
	previous_dir = None
	series_new = False
	series_unknown = False
	if automatic and not category:
		# Worked out once: a pack of thousands of files takes its time
		name = pending_series_name(pending)
		series_dir, series_new = series_auto_target(pending, current_dir=download_dir, name=name)
		# None: the manager did not tell where the series is. An add retried
		# later works it out again then, instead of going without it
		series_unknown = series_new is None
		series_new = bool(series_new)
		if series_dir:
			series_title = series_identity(name)["title"]
			previous_dir = download_dir
			download_dir = series_dir
	return {"chat_id": chat_id, "thread_id": thread_id, "download_dir": download_dir, "category": category,
			"automatic": automatic, "series_title": series_title, "previous_dir": previous_dir, "series_new": series_new,
			"series_unknown": series_unknown}


def add_with_context(pending, context):
	"""Adds the torrent for what add_context worked out: (text, markup). A
	new series folder the manager refuses (Download Station cannot create it:
	no File Station permission, a share that does not exist...) does not lose
	the add: it goes where it was going to go, telling why"""
	try:
		torrent = add_torrent_from_bot(late_add=context, magnet=pending["magnet"], torrent_data=pending["data"],
								download_dir=context["download_dir"], category=context["category"] or None)
	except DuplicateTorrentError:
		if context.get("series_new"):
			release_new_series_folder(context["download_dir"])
		raise
	except TorrentClientError as e:
		if not (context.get("series_new") and context.get("previous_dir")) or add_failure_is_temporary(e):
			raise
		folder = context["download_dir"]
		release_new_series_folder(folder)
		warning(f"Cannot add {pending.get('name')} to the new series folder {folder}, adding it to {context['previous_dir']}: {e}")
		with _bot_adds_lock:
			# It failed for good: nothing of that add can land late
			for key in add_keys(pending["magnet"], pending["data"]):
				_late_adds.pop(key, None)
		context = dict(context, download_dir=context["previous_dir"], series_title=None, previous_dir=None, series_new=False)
		torrent = add_torrent_from_bot(late_add=context, magnet=pending["magnet"], torrent_data=pending["data"],
								download_dir=context["download_dir"], category=context["category"] or None)
		return added_message(torrent, **context, note=get_text("SERIES_NEW_DIR_FAILED", html.escape(folder), html.escape(str(e))))
	return added_message(torrent, **context)


def added_message(torrent, chat_id=None, thread_id=None, download_dir=None, category=None, automatic=False,
				series_title=None, previous_dir=None, series_new=False, series_unknown=False, note=None):
	"""The message that tells a torrent the bot added: (text, markup). note is
	a line told right under the first one"""
	if series_title:
		count_usage("auto_new_series" if series_new else "auto_move_series")
	# With a category the directory is not known until the manager has resolved
	# it, so the one it reports back is the only accurate one
	download_dir = torrent.download_dir or download_dir or ""
	rows, lines = where_rows(download_dir, torrent.total_size), [note] if note else []
	if category:
		rows.append([get_text("INFO_CATEGORY"), html.escape(category)])
	# Looked for before the rename, which may give the torrent its new name
	offer, offer_markup = add_replace_offer(torrent)
	if auto_rename_enabled():
		if torrent.files:
			renamed_rows, renamed_lines = auto_rename_lines(torrent, asked=offer is not None)
			rows += renamed_rows
			lines += renamed_lines
		else:
			lines.append(get_text("ADD_AUTO_RENAME_PENDING"))
			threading.Thread(target=deferred_auto_rename, args=(torrent.id, torrent.name, chat_id, thread_id), daemon=True).start()
	if bot_settings.get("low_space_warning"):
		space_warning = build_low_space_warning(torrent.total_size, download_dir)
		if space_warning:
			lines.append(space_warning)
	block, markup = None, None
	if series_title:
		block, markup = series_placed(torrent.id, series_title, previous_dir, series_new)
	elif automatic:
		block, markup = series_suggestion(torrent, download_dir)
	text = "\n".join([get_text("ADD_OK", html.escape(torrent.name)), rich_text.table(rows)] + lines)
	if offer:
		text = f"{text}\n\n{offer}"
		if markup:
			offer_markup.keyboard.extend(markup.keyboard)
		markup = offer_markup
	if block:
		# The last one: its buttons cut the message from it on
		text = f"{text}\n\n{block}"
	return text, markup


def build_low_space_warning(total_size, download_dir):
	"""Returns the warning text if the torrent does not fit in download_dir, else None"""
	if not total_size or total_size <= 0:
		return None
	try:
		free = client.get_free_space(download_dir)
	except TorrentClientError:
		return None
	if free is None or free < 0 or total_size <= free:
		return None
	return get_text("LOW_SPACE_WARNING", sizeof_fmt(total_size), sizeof_fmt(free))


def handle_late_add(torrent_id, late_add):
	"""A torrent whose add failed showed up in the manager after all: it is
	told as the bot's add it was, with its rename and its series folder. When
	it was waiting in the queue, it leaves it, and the message that said it
	was queued is the one that tells it was added"""
	try:
		torrent = client.get_torrent(torrent_id)
	except TorrentClientError as e:
		warning(f"Cannot read the late added torrent {torrent_id}: {e}")
		return
	if torrent is None:
		return
	queued = find_queued_add(torrent_id)
	if queued is not None:
		# None: the queue worker got to it first and tells it itself
		item = queued_adds.take(queued["id"])
		if item is not None:
			count_usage("late_add")
			text, markup = added_message(torrent, **item["context"])
			finish_queued_add(item, text, markup)
		return
	if not late_add:
		return
	context = {key: value for key, value in late_add.items() if key != "ts"}
	text, markup = added_message(torrent, **context)
	count_usage("late_add")
	notify(f"{get_text('ADD_LATE')}\n\n{text}", context["chat_id"], context["thread_id"], reply_markup=markup)


def add_error_text(error):
	"""What a failed add says. A torrent that was already in the manager is
	named, so it can be found, instead of looking like a broken file"""
	if isinstance(error, DuplicateTorrentError):
		existing = None
		if error.torrent_id:
			try:
				existing = client.get_torrent(error.torrent_id)
			except TorrentClientError:
				pass
		return get_text("ADD_DUPLICATE", html.escape(existing.name if existing else str(error.torrent_id or "?")))
	if isinstance(error, RestartRequiredError):
		return client_error_text(error)
	return get_text("ADD_ERROR", html.escape(str(error)))


# ---------------------------------------------------------------------------
# ADD QUEUE
# ---------------------------------------------------------------------------
# An add the manager did not answer (it is busy moving terabytes, restarting,
# down...) is not lost: it waits in CONFIG_PATH/add_queue, which survives a
# restart, and is sent again, oldest first, until the manager takes it. The
# message that says it is queued becomes the one that tells how it ended.
# What the manager refused is not queued: sending it again would not help.

queued_adds = AddQueue(os.path.join(_config_module.CONFIG_PATH, "add_queue"))
ADD_QUEUE_IDLE_SECONDS = 60  # Seconds between looks at the queue when nothing woke the worker

# What a manager that is not answering looks like in the error of an add
TEMPORARY_ADD_ERROR = re.compile(
	r"time ?out|timed out|connect|refused|unreachable|reset by peer|broken pipe|aborted|temporar"
	r"|unavailable|max retries|name resolution|bad gateway|\b50[234]\b", re.IGNORECASE)


def add_failure_is_temporary(error):
	"""Whether an add failed because the manager did not answer, so trying
	again later can work. Anything else (a broken file, a refusal...) is
	final. When the error does not say, the manager is asked something
	simple: if that fails too, it is the manager that is not answering"""
	if isinstance(error, PermanentTorrentError):
		return False
	if TEMPORARY_ADD_ERROR.search(str(error)):
		return True
	try:
		client.test_connection()
	except TorrentClientError:
		return True
	except Exception:
		return True
	return False


def add_queued_text(item):
	text = get_text("ADD_QUEUED", html.escape(item["name"] or "?"), ADD_QUEUE_MAX_AGE // 3600)
	waiting = len(queued_adds)
	if waiting > 1:
		text = f"{text}\n\n{get_text('ADD_QUEUE_COUNT', waiting)}"
	return text


def add_queued_markup(item):
	markup = InlineKeyboardMarkup()
	markup.add(InlineKeyboardButton(get_text("BUTTON_ADD_QUEUE_CANCEL"), callback_data=build_call("addQCancel", item["id"])))
	return markup


def add_or_queue(pending, download_dir, chat_id=None, thread_id=None, category=None, automatic=False,
				message_id=None, manager_down=False):
	"""Adds the torrent, or queues it when the manager is not answering.
	Returns (text, markup, item): item is the queued add, None when it was
	added or failed for good. The message that shows the text is the one
	that tells how a queued add ends: message_id when it is already known,
	otherwise the caller gives it with queued_adds.set_message.
	When the manager has just failed to answer (manager_down, or the queue is
	waiting after a failure) the add is queued without trying: a try would
	only keep the conversation waiting for another timeout, and add to the
	load of the manager. What needs the manager to be worked out (the folder
	of its series) is then worked out when it is sent"""
	if manager_down or queued_adds.wait_time() > 0:
		context = {"chat_id": chat_id, "thread_id": thread_id, "download_dir": download_dir, "category": category,
				"automatic": automatic, "series_title": None, "previous_dir": None}
		return queue_add(pending, context, time.time(), message_id, "the manager has just failed to answer", resolve=True)
	context = add_context(pending, download_dir, chat_id, thread_id, category, automatic)
	started = time.time()
	try:
		text, markup = add_with_context(pending, context)
	except TorrentClientError as e:
		if not add_failure_is_temporary(e):
			return add_error_text(e), None, None
		# Where its series is could not be told either: it is looked for again
		# when the add is sent, instead of going without it
		return queue_add(pending, context, started, message_id, e, failure=e, resolve=bool(context.get("series_unknown")))
	if len(queued_adds):
		queued_adds.succeeded()  # The manager answers again: the queue goes now
	return text, markup, None


def queue_add(pending, context, started, message_id, reason, failure=None, resolve=False):
	"""Puts an add in the queue: (text, markup, item) for add_or_queue"""
	try:
		item = queued_adds.put(pending.get("name"), pending.get("magnet"), pending.get("data"),
							add_keys(pending.get("magnet"), pending.get("data")),
							context, started=started, resolve=resolve)
	except OSError as write_error:
		error(f"Cannot queue {pending.get('name')}: {write_error}")
		if failure is not None:
			return add_error_text(failure), None, None
		return get_text("ADD_ERROR", html.escape(str(write_error))), None, None
	warning(f"{pending.get('name')} waits in the add queue: {reason}")
	count_usage("add_queued")
	if message_id is not None:
		queued_adds.set_message(item["id"], message_id)
	return add_queued_text(item), add_queued_markup(item), item


def finish_queued_add(item, text, markup=None):
	"""Tells how a queued add ended, on the message that said it was queued
	when it can still be changed, in a new one otherwise"""
	context = item["context"]
	if item.get("message_id") and context.get("chat_id") is not None:
		if edit_message(context["chat_id"], item["message_id"], text, markup) is not None:
			return
	notify(text, context.get("chat_id"), context.get("thread_id"), reply_markup=markup)


def queued_duplicate(item, duplicate):
	"""What a retry the manager answers with "already there" means. Often the
	try that did not get an answer had in fact added it: it is the add, told
	as such. A torrent that was there before the first try is a duplicate"""
	torrent = None
	if duplicate.torrent_id:
		try:
			torrent = client.get_torrent(duplicate.torrent_id)
		except TorrentClientError:
			pass
	with _bot_adds_lock:
		ours = False
		for torrent_id in set(item["ids"]) | ({str(duplicate.torrent_id).lower()} if duplicate.torrent_id else set()):
			ours = pop_late_add(torrent_id) is not None or ours
	started = item.get("started") or item["created"]
	if torrent is not None and (ours or added_timestamp(torrent.added_date) >= started - 5):
		# The bot's own add: the monitor must not tell it again as external
		with _bot_adds_lock:
			_bot_added_ids[str(torrent.id)] = time.time()
		return added_message(torrent, **item["context"])
	return add_error_text(duplicate), None


def run_queued_add(item):
	"""One try at a queued add. False when the manager still does not answer"""
	name = html.escape(item["name"] or "?")
	# From here on it cannot be cancelled: what the user is told has to be true
	if not queued_adds.begin(item["id"]):
		return True
	try:
		context = item["context"]
		data = queued_adds.data(item["id"]) if item["has_data"] else None
		if item["has_data"] and data is None:
			queued_adds.end(item["id"])
			if queued_adds.take(item["id"]) is not None:
				error(f"The queued .torrent of {item['name']} is gone")
				finish_queued_add(item, get_text("ADD_QUEUE_FILE_GONE", name))
			return True
		pending = {"name": item["name"], "magnet": item["magnet"], "data": data}
		if item.get("resolve"):
			# Queued without trying: what needed the manager is worked out now
			context = add_context(pending, context["download_dir"], context["chat_id"], context["thread_id"],
								context["category"], context["automatic"])
			item = dict(item, context=context)
		try:
			text, markup = add_with_context(pending, context)
		except DuplicateTorrentError as e:
			if queued_adds.get(item["id"]) is None:
				return True  # Seen landing by the monitor, which told it
			text, markup = queued_duplicate(item, e)
		except TorrentClientError as e:
			if add_failure_is_temporary(e):
				delay = queued_adds.failed()
				warning(f"The manager still does not answer, next try of the add queue in {delay} s: {e}")
				return False
			# The message said which torrent was waiting: so does its error
			text, markup = get_text("ADD_QUEUE_FAILED", name, html.escape(str(e))), None
	finally:
		queued_adds.end(item["id"])
	queued_adds.succeeded()
	if queued_adds.take(item["id"]) is not None:
		count_usage("add_queue_done")
		finish_queued_add(item, text, markup)
	return True


def process_add_queue():
	"""Sends what is queued, oldest first, while the manager takes it. An add
	that has waited too long is given up and told"""
	for item in queued_adds.items():
		if time.time() - item["created"] > ADD_QUEUE_MAX_AGE:
			if queued_adds.take(item["id"]) is not None:
				warning(f"Giving up on the queued add of {item['name']}: the manager did not take it in time")
				count_usage("add_queue_gave_up")
				finish_queued_add(item, get_text("ADD_QUEUE_GAVE_UP", html.escape(item["name"] or "?"), ADD_QUEUE_MAX_AGE // 3600))
			continue
		if queued_adds.wait_time() > 0:
			return
		if not run_queued_add(item):
			return


def add_queue_worker():
	while True:
		try:
			process_add_queue()
		except Exception as e:
			warning(f"Add queue: {e}")
		queued_adds.wait(queued_adds.wait_time() or ADD_QUEUE_IDLE_SECONDS)


def do_add_torrent(chat_id, message_id, pending_id, download_dir, thread_id=None, category=None):
	pending = pop_pending_torrent(pending_id)
	if pending is None:
		edit_message(chat_id, message_id, get_text("ADD_EXPIRED"))
		return
	with _contexts_lock:
		_adding.add(pending_id)
	try:
		# The folder buttons (and cancel) go away while the manager takes it
		edit_message(chat_id, message_id, "⏳")
		text, markup, _item = add_or_queue(pending, download_dir, chat_id, thread_id, category, message_id=message_id)
		edit_message(chat_id, message_id, text, markup)
	finally:
		with _contexts_lock:
			_adding.discard(pending_id)


def start_add_flow(chat_id, name, magnet=None, data=None, thread_id=None):
	"""Entry point when receiving a torrent: asks for the category or the download
	dir, or adds it directly when auto download is enabled"""
	if bot_settings.get("auto_download"):
		category = auto_category()
		download_dir = bot_settings.get("auto_download_dir")
		manager_down = False
		if not category and not download_dir and not queued_adds.wait_time():
			try:
				download_dir = client.get_default_download_dir()
			except TorrentClientError as e:
				# Not worth losing the add over: without a folder the manager
				# puts it in its own default one all the same. A manager that
				# does not answer this would not answer the add either
				warning(f"Cannot get the default download dir, adding without one: {e}")
				download_dir = None
				manager_down = add_failure_is_temporary(e)
		text, markup, item = add_or_queue({"name": name, "magnet": magnet, "data": data},
								download_dir, chat_id, thread_id, category, automatic=True, manager_down=manager_down)
		sent = send_message(chat_id, text, reply_markup=markup, thread_id=thread_id)
		if item is not None and sent:
			queued_adds.set_message(item["id"], sent.message_id)
		return
	pending_id = new_pending_torrent(name, magnet=magnet, data=data)
	if get_known_categories():
		ask_add_category(chat_id, pending_id, name, thread_id=thread_id)
	else:
		ask_download_dir(chat_id, pending_id, name, thread_id=thread_id)


def extract_magnet_name(magnet):
	match = re.search(r"dn=([^&]+)", magnet)
	if match:
		try:
			from urllib.parse import unquote_plus
			return unquote_plus(match.group(1))
		except Exception:
			pass
	return "magnet"


class MagnetRedirect(Exception):
	"""A torrent link that leads to a magnet (indexers that only have the
	magnet answer their download link with a redirect to it)"""

	def __init__(self, magnet):
		super().__init__(magnet)
		self.magnet = magnet


def download_torrent_from_url(url):
	"""Downloads a .torrent from a URL with size/time limits and validates
	the content is bencoded torrent metadata. Returns (data, name), raises
	MagnetRedirect when the link leads to a magnet, or ValueError if the
	content is not a torrent. It never takes longer than URL_DOWNLOAD_DEADLINE:
	the read timeout alone lets a server that sends a byte now and then keep a
	handler (there are only two) busy for hours"""
	outcome = {}
	cancelled = threading.Event()

	def worker():
		try:
			outcome["value"] = _download_torrent(url, cancelled, outcome)
		except BaseException as e:
			outcome["error"] = e

	thread = threading.Thread(target=worker, daemon=True)
	thread.start()
	thread.join(URL_DOWNLOAD_DEADLINE)
	if thread.is_alive():
		cancelled.set()  # The worker stops at its next chunk...
		_abort_response(outcome.get("response"))  # ...or now, if it is waiting on the server
		raise ValueError(f"the download took more than {URL_DOWNLOAD_DEADLINE} s")
	if "error" in outcome:
		raise outcome["error"]
	return outcome["value"]


def _abort_response(response):
	"""Cuts the connection of a download from another thread: closing alone
	does not wake a read blocked on the socket, shutting it down does"""
	if response is None:
		return
	try:
		sock = getattr(getattr(response.raw, "_connection", None), "sock", None)
		if sock is not None:
			sock.shutdown(socket.SHUT_RDWR)
	except Exception:
		pass
	try:
		response.close()
	except Exception:
		pass


def _download_torrent(url, cancelled, holder=None):
	headers = {"User-Agent": f"torrent-controller-bot/{VERSION}"}
	# Redirects are followed by hand: requests would follow one to a magnet
	# and fail with InvalidSchema, a ValueError, told as "not a torrent"
	for _ in range(URL_MAX_REDIRECTS + 1):
		response = requests.get(url, stream=True, timeout=URL_DOWNLOAD_TIMEOUT, headers=headers, allow_redirects=False)
		if holder is not None:
			holder["response"] = response
		if not response.is_redirect:
			break
		location = (response.headers.get("Location") or "").strip()
		response.close()
		if location.lower().startswith("magnet:"):
			raise MagnetRedirect(location)
		url = urljoin(url, location)
	else:
		raise ValueError("too many redirects")
	data = b""
	try:
		response.raise_for_status()
		length = response.headers.get("Content-Length")
		if length and int(length) > URL_DOWNLOAD_MAX_BYTES:
			raise ValueError("too big")
		for chunk in response.iter_content(chunk_size=16 * 1024):
			if cancelled.is_set():
				raise ValueError("cancelled")
			data += chunk
			if len(data) > URL_DOWNLOAD_MAX_BYTES:
				raise ValueError("too big")
			# A torrent file is a bencoded dict: abort early if it cannot be one
			if not data.startswith(b"d"):
				raise ValueError("not a torrent")
	finally:
		response.close()
	if b"4:info" not in data or not data.endswith(b"e"):
		raise ValueError("not a torrent")
	return data, torrent_data_name(data) or "torrent"


def torrent_data_name(data):
	"""The name inside the metadata of a .torrent file, or None"""
	if not data:
		return None
	match = re.search(rb"4:name(\d+):", data)
	if not match:
		return None
	start = match.end()
	return data[start:start + int(match.group(1))].decode("utf-8", errors="replace") or None


def torrent_data_files(data):
	"""The paths of the files inside a .torrent file, or None without one (a
	magnet) or when it cannot be read"""
	if not data:
		return None
	try:
		start = data.index(b"4:info") + len(b"4:info")
		info = _bdecode(data, start)[0]
		if b"files" in info:
			return ["/".join(part.decode("utf-8", "replace") for part in entry[b"path"]) for entry in info[b"files"]]
		return [info[b"name"].decode("utf-8", "replace")]
	except (ValueError, KeyError, TypeError, IndexError, AttributeError, RecursionError):
		return None


def _bdecode(data, start):
	"""(value, end) of the bencoded value at start"""
	kind = data[start:start + 1]
	if kind == b"i":
		end = data.index(b"e", start)
		return int(data[start + 1:end]), end + 1
	if kind in (b"l", b"d"):
		items, position = [], start + 1
		while data[position:position + 1] != b"e":
			if position >= len(data):
				raise ValueError("unterminated")
			value, position = _bdecode(data, position)
			items.append(value)
		if kind == b"l":
			return items, position + 1
		return dict(zip(items[::2], items[1::2])), position + 1
	end = _bencode_end(data, start)
	return data[data.index(b":", start) + 1:end], end


def _bencode_end(data, start):
	"""Where the bencoded value that starts at start ends"""
	kind = data[start:start + 1]
	if kind == b"i":
		return data.index(b"e", start) + 1
	if kind in (b"l", b"d"):
		position = start + 1
		while data[position:position + 1] != b"e":
			following = _bencode_end(data, position)
			if following <= position:
				raise ValueError(f"no progress at {position}")
			position = following
		return position + 1
	colon = data.index(b":", start)
	length = int(data[start:colon])
	# A negative length would point backwards and the caller would loop on
	# the same value forever (while holding the add lock)
	if length < 0:
		raise ValueError(f"negative string length at {start}")
	return colon + 1 + length


def torrent_data_hash(data):
	"""The info hash of a .torrent file (SHA-1 of its info dictionary), or None"""
	if not data or data[:1] != b"d":
		return None
	try:
		position = 1
		while data[position:position + 1] != b"e":
			key_end = _bencode_end(data, position)
			key = data[data.index(b":", position) + 1:key_end]
			value_end = _bencode_end(data, key_end)
			if key == b"info":
				return hashlib.sha1(data[key_end:value_end]).hexdigest()
			if value_end <= position:
				return None  # Malformed: it would never move on
			position = value_end
	except (ValueError, IndexError, RecursionError):
		return None
	return None


def magnet_hash(magnet):
	"""The info hash of a magnet link, in hex, or None. It comes in hex or in base32"""
	match = re.search(r"xt=urn:btih:([0-9A-Za-z]+)", magnet or "")
	if not match:
		return None
	value = match.group(1)
	if len(value) == 40 and re.fullmatch(r"[0-9A-Fa-f]+", value):
		return value.lower()
	if len(value) == 32:
		try:
			return base64.b32decode(value.upper()).hex()
		except ValueError:
			return None
	return None


def expected_info_hash(magnet=None, torrent_data=None):
	"""The info hash a torrent will have once added, or None when it cannot be known"""
	return magnet_hash(magnet) if magnet else torrent_data_hash(torrent_data)


# ---------------------------------------------------------------------------
# GLOBAL SPEED LIMITS
# ---------------------------------------------------------------------------

def saved_speed_limit(direction):
	return (bot_settings.get("saved_speed_limits") or {}).get(direction) or 0


def remember_speed_limit(direction, kbps):
	if kbps and kbps > 0:
		saved = dict(bot_settings.get("saved_speed_limits") or {})
		saved[direction] = int(kbps)
		bot_settings.set("saved_speed_limits", saved)


def turn_speed_limit_off(direction, settings=None):
	"""Off, keeping the limit it had: most managers forget it (qBittorrent
	stores no limit as 0) or keep it only until the bot restarts"""
	settings = settings or client.get_settings()
	if settings.get(f"speed_limit_{direction}_enabled"):
		remember_speed_limit(direction, settings.get(f"speed_limit_{direction}"))
	client.set_speed_limit(direction, None, enabled=False)


# ---------------------------------------------------------------------------
# MASS ACTIONS
# ---------------------------------------------------------------------------

def render_mass_confirm(chat_id, message_id, action, filter_key, cat_page=0, thread_id=None):
	try:
		torrents = get_filtered_torrents(filter_key)
	except ExpiredContext:
		edit_message(chat_id, message_id, get_text("MASS_EXPIRED"), back_close_markup())
		return
	except TorrentClientError as e:
		edit_message(chat_id, message_id, client_error_text(e), back_close_markup())
		return

	count = len(torrents)
	back_call = build_call("list", filter_key, 0)
	if count == 0:
		edit_message(chat_id, message_id, get_text("LIST_EMPTY"), back_close_markup(back_call))
		return

	# The buttons carry what was counted here, not the filter: a filter is
	# read again when pressed, and by then it can hold other torrents (the
	# ones downloading now, a search a new torrent matches...)
	mass_ctx = new_action_context("m", filter_key=filter_key, ids=[str(t.id) for t in torrents])
	markup = InlineKeyboardMarkup(row_width=1)
	if action == "resume":
		text = get_text("MASS_CONFIRM_RESUME", count)
		markup.add(InlineKeyboardButton(get_text("BUTTON_CONFIRM"), callback_data=build_call("confirmMass", "resume", mass_ctx, "-"), style=STYLE_ON))
	elif action == "pause":
		text = get_text("MASS_CONFIRM_PAUSE", count)
		markup.add(InlineKeyboardButton(get_text("BUTTON_CONFIRM"), callback_data=build_call("confirmMass", "pause", mass_ctx, "-"), style=STYLE_ON))
	elif action == "verify" and client.supports_verify:
		text = get_text("MASS_CONFIRM_VERIFY", count)
		markup.add(InlineKeyboardButton(get_text("BUTTON_CONFIRM"), callback_data=build_call("confirmMass", "verify", mass_ctx, "-"), style=STYLE_ON))
	elif action == "reannounce" and client.supports_reannounce:
		# Only the active ones are counted. The trackers of the listing are not
		# looked at: qBittorrent names there only a tracker that is answering,
		# and the ones whose tracker is failing are the ones to ask again
		announcing = [str(t.id) for t in torrents if announces(t)]
		if not announcing:
			edit_message(chat_id, message_id, get_text("MASS_REANNOUNCE_NONE", count), back_close_markup(back_call))
			return
		mass_ctx = new_action_context("m", filter_key=filter_key, ids=announcing)
		text = get_text("MASS_CONFIRM_REANNOUNCE", len(announcing))
		if len(announcing) < count:
			text += "\n" + get_text("MASS_REANNOUNCE_SKIPPED", count - len(announcing))
		markup.add(InlineKeyboardButton(get_text("BUTTON_CONFIRM"), callback_data=build_call("confirmMass", "reannounce", mass_ctx, "-"), style=STYLE_ON))
	elif action == "delete":
		text = get_text("MASS_CONFIRM_DELETE", count)
		markup.add(InlineKeyboardButton(get_text("BUTTON_DELETE_KEEP_DATA"), callback_data=build_call("confirmMass", "delete", mass_ctx, "0"), style=STYLE_DELETE))
		markup.add(InlineKeyboardButton(get_text("BUTTON_DELETE_WITH_DATA"), callback_data=build_call("confirmMass", "delete", mass_ctx, "1"), style=STYLE_DELETE))
	elif action == "ratio":
		text, markup = build_mass_limits(mass_ctx, filter_key, count)
		edit_message(chat_id, message_id, text, markup)
		return
	elif action == "move":
		show_dir_picker(chat_id, message_id, open_dir_picker(
			get_text("MASS_MOVE_ASK_DIR", count), choose=("massMoveDir", mass_ctx), write=("massMoveNew", mass_ctx),
			leave=leave_row(build_call("massMenu", filter_key, 0)), torrent_ids=[t.id for t in torrents]), thread_id=thread_id)
		return
	elif action == "cat" and client.supports_categories:
		# What changing it does depends on each torrent: the manager moves the
		# ones it manages to the folder of the category, and only labels the rest
		managed = sum(1 for torrent in torrents if torrent.auto_managed)
		effect = (get_text("MASS_CATEGORY_STAYS") if not managed else get_text("MASS_CATEGORY_MOVES_ALL") if managed == count
				else get_text("MASS_CATEGORY_MOVES_SOME", managed))
		text = f"{get_text('MASS_CATEGORY_ASK', count)}\n\n{effect}"
		markup = build_category_markup(
			cat_call=lambda cat_id: build_call("massCat", mass_ctx, cat_id),
			cancel_call=back_call,
			page_parts=("mass", "cat", filter_key),
			page=cat_page,
		)
	else:
		return
	if action != "cat":
		markup.row(*back_close_row(back_call))
	edit_message(chat_id, message_id, text, markup)


def mass_targets(mass_ctx):
	"""(filter key, ids) a mass confirmation counted, keeping only the torrents
	still in the manager, or None when the confirmation is not known (expired,
	the bot restarted, or a button from before the confirmations kept them)"""
	ctx = get_action_context(mass_ctx, "m")
	if ctx is None:
		return None
	present = {str(t.id) for t in client.get_torrents()}
	return ctx["filter_key"], [torrent_id for torrent_id in ctx["ids"] if torrent_id in present]


def resume_old_mass_button(chat_id, message_id, action, key):
	"""A mass button that does not carry a known confirmation: an expired one
	says so, and one from an older version (it carries the filter itself) shows
	the confirmation again, counted now, instead of acting on whatever the
	filter holds at this moment"""
	if key.startswith("m"):
		edit_message(chat_id, message_id, get_text("MASS_EXPIRED"), back_close_markup())
	else:
		render_mass_confirm(chat_id, message_id, action, key)


def build_mass_limits(mass_ctx, filter_key, count, done=None):
	"""The limits of every torrent a confirmation counted: nothing is marked,
	since each one may have its own, and every choice stays on the screen"""
	lines = [done, ""] if done else []
	lines.append(get_text("MASS_LIMITS_TITLE", count))
	markup = InlineKeyboardMarkup()
	if client.supports_ratio_limit:
		lines += ["", get_text("MASS_RATIO_HINT")]
		for row in ratio_option_rows(-1, "", lambda value: build_call("confirmMass", "ratio", mass_ctx, value),
									build_call("massRatioAsk", mass_ctx), with_global=True):
			markup.row(*row)
	if client.supports_torrent_speed_limit:
		markup.row(
			InlineKeyboardButton(get_text("BUTTON_TORRENT_DOWN_LIMIT"), callback_data=build_call("massSpeedAsk", mass_ctx, "down")),
			InlineKeyboardButton(get_text("BUTTON_TORRENT_UP_LIMIT"), callback_data=build_call("massSpeedAsk", mass_ctx, "up")),
		)
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_BACK"), callback_data=build_call("list", filter_key, 0)),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	return "\n".join(lines), markup


def mass_ratio_label(limit):
	if limit is None:
		return get_text("BUTTON_RATIO_GLOBAL")
	return decimal(f"{limit:g}") if limit >= 0 else get_text("NO_LIMIT")


def do_mass_action(chat_id, message_id, action, mass_ctx, extra=None):
	"""Runs a confirmed mass action on the torrents its confirmation counted
	that are still there, never on what the filter holds now"""
	try:
		targets = mass_targets(mass_ctx)
	except TorrentClientError as e:
		edit_message(chat_id, message_id, client_error_text(e), back_close_markup())
		return
	if targets is None:
		resume_old_mass_button(chat_id, message_id, "ratio" if action == "speed" else action, mass_ctx)
		return
	filter_key, ids = targets
	count = len(ids)
	back_call = build_call("list", filter_key, 0)
	if not ids:
		# Never an empty id list to the manager: some read it as every torrent
		edit_message(chat_id, message_id, get_text("MASS_GONE"), back_close_markup(back_call))
		return
	try:
		if action == "resume":
			client.resume_torrents(ids)
			text = get_text("MASS_DONE_RESUME", count)
		elif action == "pause":
			client.pause_torrents(ids)
			text = get_text("MASS_DONE_PAUSE", count)
		elif action == "verify":
			client.verify_torrents(ids)
			text = get_text("MASS_DONE_VERIFY", count)
		elif action == "reannounce":
			client.reannounce_torrents(ids)
			text = get_text("MASS_DONE_REANNOUNCE", count)
		elif action == "ratio":
			limit = None if extra == "g" else (-1 if extra == "n" else parse_ratio(extra or ""))
			if limit is None and extra != "g":
				return
			client.set_ratio_limit(ids, limit)
			text, markup = build_mass_limits(mass_ctx, filter_key, count, done=get_text("MASS_DONE_RATIO", count, mass_ratio_label(limit)))
			edit_message(chat_id, message_id, text, markup)
			return
		elif action == "speed":
			direction, _, kbps = (extra or "").partition(":")
			if direction not in ("down", "up") or not kbps.isdigit():
				return
			client.set_torrent_speed_limit(ids, direction, int(kbps))
			done = get_text("MASS_DONE_DOWN" if direction == "down" else "MASS_DONE_UP", count, speed_limit_text(int(kbps)))
			text, markup = build_mass_limits(mass_ctx, filter_key, count, done=done)
			edit_message(chat_id, message_id, text, markup)
			return
		elif action == "delete":
			client.remove_torrents(ids, delete_data=extra == "1")
			text = get_text("MASS_DONE_DELETE", count)
			back_call = build_call("dashboard")
		elif action == "move":
			progress_text = get_text("MASS_MOVING", count, html.escape(extra))
			success_text = get_text("MASS_DONE_MOVE", count, html.escape(extra))
			deliver_move_order(chat_id, ids, extra, progress_text, success_text, message_id=message_id, reply_markup=back_close_markup(back_call))
			return
		else:
			return
	except TorrentClientError as e:
		text = client_error_text(e)
	edit_message(chat_id, message_id, text, back_close_markup(back_call))


# ---------------------------------------------------------------------------
# PENDING TEXT INPUTS
# ---------------------------------------------------------------------------

def set_pending_input(chat_id, user_id, action, thread_id=None, **extra):
	with _contexts_lock:
		pending_inputs[(chat_id, user_id)] = {"action": action, "ts": time.time(), "thread": normalize_thread(thread_id), **extra}


def pop_pending_input(chat_id, user_id, thread_id=None, any_thread=False):
	"""The question the bot asked this user in this chat and is waiting an
	answer for, taken out. None when there is none, when it is older than
	INPUT_TTL (an answer that never came is not waited for forever: the next
	text could be anything), or when it was asked in another topic (the
	question stays for that one). any_thread takes it wherever it was asked"""
	expire_pending_input(chat_id, user_id)
	with _contexts_lock:
		pending = pending_inputs.get((chat_id, user_id))
		if pending is None:
			return None
		if not any_thread and pending.get("thread") != normalize_thread(thread_id):
			return None
		_close_question(chat_id, pending)
		return pending_inputs.pop((chat_id, user_id))


# Messages whose question is over: (chat, message) -> when. Its cancel button
# is still there until what comes next is painted, and a tap on it is nothing
_closed_questions = {}
CLOSED_QUESTION_TTL = 120


def _close_question(chat_id, pending):
	"""With _contexts_lock taken"""
	now = time.time()
	for key in [key for key, closed in _closed_questions.items() if now - closed > CLOSED_QUESTION_TTL]:
		del _closed_questions[key]
	_closed_questions[(chat_id, pending.get("prompt_message_id"))] = now


def is_question_closed(chat_id, message_id):
	with _contexts_lock:
		return time.time() - _closed_questions.get((chat_id, message_id), 0) <= CLOSED_QUESTION_TTL


def holds_question(chat_id, message_id):
	"""Whether that message is showing a question that waits for its answer"""
	with _contexts_lock:
		return any(key[0] == chat_id and pending.get("prompt_message_id") == message_id
				for key, pending in pending_inputs.items()) if message_id else False


def expire_pending_input(chat_id, user_id, bring_back=False):
	"""Takes out the question asked to this user when it is older than
	INPUT_TTL, and returns it. Its prompt goes, and a torrent that was waiting
	for a typed folder gets its folder choice back (see back_to_add_dir).
	bring_back: so does the screen of any other question, for a late answer"""
	with _contexts_lock:
		pending = pending_inputs.get((chat_id, user_id))
		if pending is None or time.time() - pending.get("ts", 0) <= INPUT_TTL:
			return None
		del pending_inputs[(chat_id, user_id)]
	prompt_message_id = pending.get("prompt_message_id")
	pending["restored"] = back_to_add_dir(chat_id, pending, message_id=prompt_message_id)
	if prompt_message_id and not pending["restored"]:
		if bring_back:
			cancel_question(chat_id, user_id, prompt_message_id, pending, thread_id=pending.get("thread"))
		else:
			delete_message(chat_id, prompt_message_id)
	return pending


def back_to_add_dir(chat_id, pending, message_id=None):
	"""A typed folder for a torrent waiting to be added that never came: the
	question took the place of the folder choice, so that choice comes back,
	otherwise nothing would lead to the torrent any more and it would never be
	added. False when the question was another one, or the torrent is gone"""
	pending_id = (pending or {}).get("pending_id")
	pending_torrent = get_pending_torrent(pending_id) if pending_id else None
	if pending_torrent is None:
		return False
	picker = open_picker_of(pending)
	if picker:
		show_dir_picker(chat_id, message_id, *picker, thread_id=pending.get("thread"))
	else:
		ask_download_dir(chat_id, pending_id, pending_torrent.get("name") or "", thread_id=pending.get("thread"),
						message_id=message_id)
	return True


def drop_pending_input(chat_id, user_id, pressed_message_id=None):
	"""The user did something else (a button, a command, a file): the question
	is abandoned, and its prompt goes with it. Not when the button was on that
	same message, which is about to show something else"""
	pending = pop_pending_input(chat_id, user_id, any_thread=True)
	prompt_message_id = (pending or {}).get("prompt_message_id")
	if prompt_message_id and prompt_message_id == pressed_message_id:
		return pending
	if not back_to_add_dir(chat_id, pending, message_id=prompt_message_id) and prompt_message_id:
		delete_message(chat_id, prompt_message_id)
	return pending


def take_question(chat_id, message_id):
	"""The question asked in that message, taken out, whoever it was asked to
	and however long ago. None when there is none, as after a restart"""
	with _contexts_lock:
		for key, pending in list(pending_inputs.items()):
			if key[0] == chat_id and pending.get("prompt_message_id") == message_id:
				_close_question(chat_id, pending)
				return pending_inputs.pop(key)
	return None


def cancel_question(chat_id, user_id, message_id, pending, thread_id=None):
	"""Back to what there was before the question, in its same message: the
	screen it took the place of, or nothing when a command asked it. Returns
	whether there is a screen again"""
	if back_to_add_dir(chat_id, pending, message_id=message_id):
		return True
	if pending and not pending.get("replaced"):
		delete_message(chat_id, message_id)
		return False
	picker = open_picker_of(pending)
	back_call = build_call("dirOpen", *picker) if picker else (pending or {}).get("back_call") or build_call("dashboard")
	dispatch_callback(chat_id, message_id, user_id, back_call, thread_id=thread_id)
	return True


def send_limits_screen(chat_id, thread_id, pending, done, back_markup, message_id=None):
	"""After a typed limit: back on the limits screen, as when a preset is
	pressed, with the confirmation on top and the value read back from the manager"""
	torrent = client.get_torrent(pending["torrent_id"])
	if torrent is None:
		show_screen(chat_id, message_id, done, back_markup, thread_id=thread_id)
		return
	text, markup = build_ratio_screen(torrent, pending["filter_key"], pending["page"])
	show_screen(chat_id, message_id, f"{done}\n\n{text}", markup, thread_id=thread_id)


def handle_pending_input(message, pending):
	chat_id = message.chat.id
	thread_id = message_thread(message)
	text = message.text.strip()
	action = pending["action"]

	# The answer goes, and the question becomes what comes next
	message_id = pending.get("prompt_message_id")
	delete_message(chat_id, message.message_id)
	back_markup = back_close_markup(pending.get("back_call"))

	def answer(answer_text, markup=back_markup):
		return show_screen(chat_id, message_id, answer_text, markup, thread_id=thread_id)

	# The button cancels, and so do the words: '/cancel@Bot' is how a group sends the command
	if not text or text.lower() in ("cancel", "cancelar") or re.fullmatch(r'/cancel(?:@\w+)?', text, re.IGNORECASE):
		if not cancel_question(chat_id, message.from_user.id, message_id, pending, thread_id=thread_id):
			send_notice(chat_id, get_text("INPUT_CANCELLED"), thread_id=thread_id)
		return
	# Taken: a slow manager can keep what comes next waiting, and meanwhile
	# the question has nothing left to ask nor to cancel
	stop_live_view(chat_id, message_id, thread_id)
	message_id = show_screen(chat_id, message_id, "⏳", thread_id=thread_id)

	if action == "search":
		ctx_id = new_search_context(text)
		render_list(chat_id, message_id, f"q{ctx_id}", 0, thread_id=thread_id)
	elif action == "gotoPage":
		pages = pending["pages"]
		try:
			number = int(text)
		except ValueError:
			number = 0
		if number < 1 or number > pages:
			answer(get_text("GOTO_PAGE_INVALID", pages))
			return
		# In the topic of the message: the screen it repaints is live there
		dispatch_callback(chat_id, message_id, message.from_user.id, f"{pending['base']}|{number - 1}",
						thread_id=thread_id)
	elif action == "rename":
		if "/" in text:
			# A torrent name is its folder or its file: a slash would move it
			torrent = client.get_torrent(pending["torrent_id"])
			key = "FOLDER_RENAME_INVALID" if torrent and torrent_is_folder(torrent) else "FILE_RENAME_INVALID"
			answer(get_text(key))
			return
		try:
			# The check and the rename go together, see auto_rename_torrent
			with _rename_lock:
				duplicate = name_already_exists(text, exclude_id=pending["torrent_id"])
				if not duplicate:
					torrent = client.get_torrent(pending["torrent_id"])
					client.rename_torrent(pending["torrent_id"], text)
			if duplicate:
				answer(get_text("RENAME_DUPLICATE", html.escape(text)))
				return
			key = rename_key(torrent, "RENAME_OK") if torrent else "RENAME_OK"
			answer(get_text(key, html.escape(text)))
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "renameFile":
		torrent_id = pending["torrent_id"]
		file_path = pending["file_path"]
		if "/" in text:
			answer(get_text("FILE_RENAME_INVALID"))
			return
		try:
			torrent = client.get_torrent(torrent_id)
			plan = [(file_path, text)]
			if torrent:
				# Two files of a torrent must never end up under one name: not
				# every manager refuses it (Deluge takes it as it comes)
				taken = {file_basename(p) for p in torrent_folders(torrent)[1:] + [p for p, _, _ in torrent.files]
						if file_folder(p) == file_folder(file_path) and p != file_path}
				if text in taken:
					answer(get_text("FILE_RENAME_DUPLICATE", html.escape(text)))
					return
				taken.add(text)
				for path, companion in subtitle_renames(torrent, file_path, text) if is_video_file(file_path) else []:
					# A subtitle whose new name is taken keeps the one it has
					if companion not in taken - {file_basename(path)}:
						taken.discard(file_basename(path))
						taken.add(companion)
						plan.append((path, companion))
			done, errors = apply_rename_plan(torrent_id, plan)
			if pending.get("file_nav"):
				# Back to the file under its new name, wherever the rename put it in the list
				back_markup = back_close_markup(renamed_file_call(*pending["file_nav"], torrent_id, file_path, text))
			if errors:
				answer(get_text("FILES_RENAME_PARTIAL", done, len(errors), html.escape(errors[0])))
			else:
				answer(file_rename_ok_text(text, done))
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "renameFolder":
		if "/" in text:
			answer(get_text("FOLDER_RENAME_INVALID"))
			return
		try:
			torrent = client.get_torrent(pending["torrent_id"])
			if torrent is None:
				answer(get_text("TORRENT_NOT_FOUND"))
				return
			failure = rename_folder_to(torrent, pending["folder_path"], text)
			answer(failure or get_text("RENAME_OK_FOLDER", html.escape(text)))
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "move":
		progress_text, success_text = move_texts(pending.get("name", ""), text)
		deliver_move_order(chat_id, [pending["torrent_id"]], text, progress_text, success_text, message_id=message_id, thread_id=thread_id, reply_markup=back_markup)
	elif action == "newDir":
		name_new_dir(chat_id, message.from_user.id, pending, text, thread_id=thread_id, message_id=message_id)
	elif action == "addDir":
		pending_id = pending["pending_id"]
		pending_torrent = pop_pending_torrent(pending_id)
		if pending_torrent is None:
			answer(get_text("ADD_EXPIRED"))
			return
		result, markup, item = add_or_queue(pending_torrent, text, chat_id, thread_id)
		shown = answer(result, markup if item is not None else markup or back_markup)
		if item is not None and shown:
			queued_adds.set_message(item["id"], shown)
	elif action == "autoDir":
		bot_settings.set("auto_download_dir", text.rstrip("/") or "/")
		send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_UPDATED"), screen="add", message_id=message_id)
	elif action == "newSerDir":
		new_dir = text.rstrip("/") or "/"
		problem = new_series_dir_problem(new_dir)
		if problem:
			warning_text, warning_markup = new_series_dir_warning(new_dir, problem)
			answer(warning_text, warning_markup)
			return
		bot_settings.set("new_series_dir", new_dir)
		send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_UPDATED"), screen="add", message_id=message_id)
	elif action == "favDir":
		directory = text.rstrip("/") or "/"
		favorites = bot_settings.get("favorite_dirs") or []
		if directory not in favorites:
			favorites.append(directory)
			bot_settings.set("favorite_dirs", favorites)
		fav_text, fav_markup = build_favorite_dirs_menu()
		answer(f"{get_text('SETTINGS_UPDATED')}\n\n{fav_text}", fav_markup)
	elif action == "replaceMin":
		# "7", "7 días", "0,5": the days, 0 for no minimum. Back on the screen
		# either way, like the fields of the mover
		match = re.fullmatch(r"(\d+(?:[.,]\d+)?)\s*([a-zñáí]*)", text.strip().lower())
		if not match or match.group(2) not in MOVER_DAY_UNITS:
			send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("MOVER_ERROR_DAYS"), screen="replace", message_id=message_id)
			return
		days = min(round(float(match.group(1)[:12].replace(",", ".")), 3), REPLACE_MIN_DAYS_MAX)
		bot_settings.set("replace_min_seed_days", int(days) if days == int(days) else days)
		send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_UPDATED"), screen="replace", message_id=message_id)
	elif action == "replacePick":
		try:
			screen_text, markup = build_replace_pick(pending["torrent_id"], pending["filter_key"], pending["page"], text)
		except TorrentClientError as e:
			screen_text, markup = client_error_text(e), back_markup
		answer(screen_text, markup)
	elif action == "moverField":
		# Back on the rule either way: a refused answer is told on top of it,
		# with the buttons to try again right there
		problem = set_mover_field(pending["field"], text)
		send_settings_menu(chat_id, thread_id=thread_id, prefix=problem or get_text("SETTINGS_UPDATED"), screen="mover", message_id=message_id)
	elif action == "template":
		kind = pending["kind"]
		try:
			validate_template(text)
		except TemplateError as e:
			if e.code == "unknown_field":
				error_text = get_text("TPL_ERROR_UNKNOWN_FIELD", html.escape(e.detail))
			elif e.code == "padding_not_allowed":
				error_text = get_text("TPL_ERROR_PADDING_NOT_ALLOWED", html.escape(e.detail))
			elif e.code == "invalid_char":
				error_text = get_text("TPL_ERROR_INVALID_CHAR", html.escape(e.detail))
			elif e.code == "padding_too_wide":
				error_text = get_text("TPL_ERROR_PADDING_TOO_WIDE", html.escape(e.detail))
			else:
				error_text = get_text("TPL_ERROR_INVALID")
			answer(f"{error_text}\n\n{get_text('TPL_FIELDS_HELP')}")
			return
		bot_settings.set(f"template_{kind}", text)
		example = {"movie": TEMPLATE_EXAMPLE_MOVIE, "series": TEMPLATE_EXAMPLE_SERIES, "season": TEMPLATE_EXAMPLE_SEASON}[kind]
		preview = parse_name(example) or "-"
		answer(get_text("TPL_SAVED", html.escape(text), html.escape(example), html.escape(preview)))
	elif action == "massRatio":
		limit = parse_ratio(text)
		if limit is None:
			answer(get_text("RATIO_INVALID", MAX_RATIO_LIMIT))
			return
		if message_id:
			do_mass_action(chat_id, message_id, "ratio", pending["mass_ctx"], f"{limit:g}")
	elif action == "massSpeed":
		try:
			kbps = parse_speed(text)
		except ValueError:
			answer(get_text("INVALID_SPEED"))
			return
		if message_id:
			do_mass_action(chat_id, message_id, "speed", pending["mass_ctx"], f"{pending['direction']}:{kbps}")
	elif action == "massMove":
		do_mass_move_to(chat_id, pending["mass_ctx"], text, thread_id=thread_id, message_id=message_id)
	elif action == "ratioLimit":
		limit = parse_ratio(text)
		if limit is None:
			answer(get_text("RATIO_INVALID", MAX_RATIO_LIMIT))
			return
		try:
			client.set_ratio_limit([pending["torrent_id"]], limit)
			keep_hand_limit(pending["torrent_id"], ["ratio"])
			send_limits_screen(chat_id, thread_id, pending, get_text("RATIO_SET_OK", html.escape(pending.get("name", "")), decimal(f"{limit:g}")), back_markup, message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "torrentSpeed":
		try:
			kbps = parse_speed(text)
		except ValueError:
			answer(get_text("INVALID_SPEED"))
			return
		try:
			client.set_torrent_speed_limit([pending["torrent_id"]], pending["direction"], kbps)
			keep_hand_limit(pending["torrent_id"], [pending["direction"]])
			send_limits_screen(chat_id, thread_id, pending, get_text("LIMIT_SET_OK"), back_markup, message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "trackerRatio":
		limit = parse_ratio(text)
		if limit is None:
			answer(get_text("RATIO_INVALID", MAX_RATIO_LIMIT))
			return
		try:
			count = set_tracker_rule(pending["tracker"], "ratio", limit)
			send_tracker_rule_screen(chat_id, thread_id, pending["tracker"], pending["back_filter"], get_text("TRACKER_LIMITS_APPLIED", count), message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "trackerSpeed":
		try:
			kbps = parse_speed(text)
		except ValueError:
			answer(get_text("INVALID_SPEED"))
			return
		try:
			count = set_tracker_rule(pending["tracker"], pending["direction"], kbps)
			send_tracker_rule_screen(chat_id, thread_id, pending["tracker"], pending["back_filter"], get_text("TRACKER_LIMITS_APPLIED", count), message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "globalRatio":
		limit = parse_ratio(text)
		if limit is None:
			answer(get_text("RATIO_INVALID", MAX_RATIO_LIMIT))
			return
		try:
			client.set_global_ratio_limit(limit)
			send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_UPDATED"), screen="ratio", message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action == "turtleLimit":
		screen_name = "turtleDown" if pending.get("direction") == "down" else "turtleUp"
		try:
			kbps = parse_speed(text)
		except ValueError:
			kbps = 0
		if kbps <= 0:
			# Back on its screen, with the buttons to try again right there
			send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_TURTLE_LIMIT_INVALID"), screen=screen_name, message_id=message_id)
			return
		try:
			client.set_alt_speed_limit(pending.get("direction") or "down", kbps)
			send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_UPDATED"), screen=screen_name, message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))
	elif action in ("downLimit", "upLimit"):
		try:
			kbps = parse_speed(text)
		except ValueError:
			answer(get_text("INVALID_SPEED"))
			return
		direction = "down" if action == "downLimit" else "up"
		try:
			if kbps == 0:
				turn_speed_limit_off(direction)
			else:
				client.set_speed_limit(direction, kbps, enabled=True)
				remember_speed_limit(direction, kbps)
			send_settings_menu(chat_id, thread_id=thread_id, prefix=get_text("SETTINGS_UPDATED"), screen="speedDown" if direction == "down" else "speedUp", message_id=message_id)
		except TorrentClientError as e:
			answer(get_text("ERROR_GENERIC", html.escape(str(e))))


# The last move order given for each torrent: id -> order number. A retry of
# an older order gives up once a newer one exists
_move_orders = {}
_move_orders_lock = threading.Lock()
_move_order_counter = [0]


def register_move_order(ids):
	with _move_orders_lock:
		_move_order_counter[0] += 1
		for torrent_id in ids:
			_move_orders[str(torrent_id)] = _move_order_counter[0]
		return _move_order_counter[0]


def move_order_superseded(ids, order):
	with _move_orders_lock:
		return any(_move_orders.get(str(torrent_id), order) != order for torrent_id in ids)


def run_move_order(deliver, ids, order, target, on_retrying=None, plain=False):
	"""Delivers a move order, blocking until it is delivered or given up: the
	RPC blocks until the physical move is finished, and a daemon that does not
	answer (e.g. busy relocating large amounts of data) is asked again until
	it does. deliver must be safe to call again. Returns None once delivered,
	or the text telling why it was not: a whole message, or with plain only
	what the manager said, for a caller that words its own"""
	def told(key, reason):
		return reason if plain else get_text(key, html.escape(reason))

	try:
		deliver()
		return None
	except PermanentTorrentError as e:
		# The manager will not do it: retrying only delays the bad news
		warning(f"Move order refused: {e}")
		return told("MOVE_REFUSED", str(e))
	except TorrentClientError as e:
		err = str(e)
	except Exception as e:
		error(f"Unexpected error delivering move order: {e}")
		return told("MOVE_GIVE_UP", str(e))
	warning(f"Move order not delivered, will retry in background: {err}")
	if on_retrying:
		on_retrying()
	for _ in range(MOVE_RETRY_ATTEMPTS):
		time.sleep(MOVE_RETRY_DELAY)
		if move_order_superseded(ids, order):
			# A newer order for these torrents went out meanwhile: retrying
			# this one would send them back where they are no longer wanted
			debug(f"Move order to {target} superseded, not retried")
			return get_text("MOVE_SUPERSEDED")
		try:
			deliver()
			debug(f"Move order delivered after retrying: {len(ids)} torrents -> {target}")
			return None
		except PermanentTorrentError as e:
			# A retry can learn what the first try could not (Download Station
			# telling that File Station failed half way): told, not retried
			warning(f"Move order refused on a retry: {e}")
			return told("MOVE_REFUSED", str(e))
		except TorrentClientError as e:
			err = str(e)
		except Exception as e:
			error(f"Unexpected error delivering move order on a retry: {e}")
			return told("MOVE_GIVE_UP", str(e))
	error(f"Move order gave up after {MOVE_RETRY_ATTEMPTS} attempts: {err}")
	return told("MOVE_GIVE_UP", err)


def move_texts(name, new_dir, moving="MOVING", moved="MOVE_OK"):
	"""What is told of the move of a torrent, as (while it lasts, once done)"""
	name, where = html.escape(name), rich_text.copyable(new_dir) if new_dir else "?"
	return (with_table(get_text(moving, name), [[get_text("MOVER_TARGET"), where]], get_text("MOVE_WAIT")),
			with_table(get_text(moved, name), [[get_text("INFO_DIR"), where]]))


def deliver_move_order(chat_id, ids, new_dir, progress_text, success_text, message_id=None, thread_id=None, reply_markup=None, apply=None, target=None, wrap=None, failure_markup="same"):
	"""Show a progress message and deliver the move order in a background thread
	(see run_move_order). The message is updated with the final result.
	apply overrides what is delivered, for the operations that also relocate the
	data and block the same way (assigning a category to an auto managed
	torrent); it must be safe to call again on a retry.
	wrap turns the texts that tell about a retry or a failure into the whole
	message, for a message that has more to say than the move itself."""
	# What a failure is left with: by default the same buttons as a success
	failure_markup = reply_markup if failure_markup == "same" else failure_markup
	deliver = apply or (lambda: client.move_torrents(ids, new_dir))
	wrap = wrap or (lambda text: text)
	target = target or new_dir  # What the logs call the destination
	order = register_move_order(ids)
	message_id = show_screen(chat_id, message_id, progress_text, thread_id=thread_id)

	def finish(text, markup=reply_markup):
		if message_id is not None:
			edit_message(chat_id, message_id, text, markup)
		else:
			send_message(chat_id, text, reply_markup=markup, thread_id=thread_id)

	def retrying():
		if message_id is not None:
			edit_message(chat_id, message_id, wrap(get_text("MOVE_RETRYING")))

	def worker():
		failure = run_move_order(deliver, ids, order, target, on_retrying=retrying)
		if failure is None:
			finish(success_text)
		else:
			finish(wrap(failure), failure_markup)

	threading.Thread(target=worker, daemon=True).start()


def do_mass_move_to(chat_id, mass_ctx, new_dir, thread_id=None, message_id=None):
	"""Moves the torrents the "move all" screen counted that are still there"""
	def answer(text, markup):
		show_screen(chat_id, message_id, text, markup, thread_id=thread_id)

	try:
		targets = mass_targets(mass_ctx)
	except TorrentClientError as e:
		answer(client_error_text(e), back_close_markup())
		return
	if targets is None:
		answer(get_text("MASS_EXPIRED"), back_close_markup())
		return
	filter_key, ids = targets
	back_markup = back_close_markup(build_call("list", filter_key, 0))
	if not ids:
		answer(get_text("MASS_GONE"), back_markup)
		return
	progress_text = get_text("MASS_MOVING", len(ids), html.escape(new_dir))
	success_text = get_text("MASS_DONE_MOVE", len(ids), html.escape(new_dir))
	deliver_move_order(chat_id, ids, new_dir, progress_text, success_text, message_id=message_id, thread_id=thread_id, reply_markup=back_markup)


def do_mass_category(chat_id, mass_ctx, category, thread_id=None, message_id=None):
	"""Gives a category (none, with "") to the torrents the "category of all"
	screen counted that are still there. The manager moves the data of the
	ones it manages, which blocks like a move: delivered and retried as one"""
	try:
		targets = mass_targets(mass_ctx)
	except TorrentClientError as e:
		edit_message(chat_id, message_id, client_error_text(e), back_close_markup())
		return
	if targets is None:
		edit_message(chat_id, message_id, get_text("MASS_EXPIRED"), back_close_markup())
		return
	filter_key, ids = targets
	back_markup = back_close_markup(build_call("list", filter_key, 0))
	if not ids:
		edit_message(chat_id, message_id, get_text("MASS_GONE"), back_markup)
		return
	label = html.escape(category)
	deliver_move_order(
		chat_id, ids, "",
		get_text("MASS_CATEGORY_CHANGING", len(ids), label) if category else get_text("MASS_CATEGORY_CLEARING", len(ids)),
		get_text("MASS_CATEGORY_DONE", len(ids), label) if category else get_text("MASS_CATEGORY_CLEARED", len(ids)),
		message_id=message_id, thread_id=thread_id, reply_markup=back_markup,
		apply=lambda: client.set_category(ids, category),
		target=f"category '{category}'" if category else "no category")


# ---------------------------------------------------------------------------
# COMMAND HANDLERS
# ---------------------------------------------------------------------------

_bot_username = None


def bot_username():
	"""Username of this bot, asked to Telegram once. None while it cannot be
	known, and then every command is taken as addressed to this bot"""
	global _bot_username
	if _bot_username is None:
		try:
			_bot_username = bot.get_me().username.lower()
		except Exception as e:
			warning(f"Cannot get the bot username: {describe_error(e)}")
	return _bot_username


def is_for_another_bot(message):
	"""True for /command@OtherBot. telebot drops the @mention when matching
	commands, so in a group with several bots every one of them would answer"""
	if not message.text or not message.text.startswith("/"):
		return False
	command = message.text.split(maxsplit=1)[0]
	if "@" not in command:
		return False
	mentioned = command.split("@", 1)[1].lower()
	own = bot_username()
	return own is not None and mentioned != own


def for_me(message):
	return not is_for_another_bot(message)


def check_auth(message):
	"""For commands and files: the user is allowed, or is told not to be. An
	allowed one moved on from any question the bot was still waiting for"""
	if not is_authorized(message.from_user.id, message.chat.id):
		warning(f"Unauthorized access attempt: user {message.from_user.id} in chat {message.chat.id}")
		send_message(message.chat.id, get_text("USER_NOT_ALLOWED", message.from_user.id), thread_id=message_thread(message))
		return False
	drop_pending_input(message.chat.id, message.from_user.id)
	return True


@bot.message_handler(func=for_me, commands=["start"])
def command_start(message):
	if not check_auth(message):
		return
	count_usage("cmd_start")
	delete_message(message.chat.id, message.message_id)
	show_dashboard(message.chat.id, thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["help"])
def command_help(message):
	if not check_auth(message):
		return
	count_usage("cmd_help")
	delete_message(message.chat.id, message.message_id)
	lines = get_text("START_MESSAGE").split("\n")
	if client.supports_alt_speed:
		# Right below /settings, where turtle mode also is
		after = next(i for i, line in enumerate(lines) if "/settings" in line)
		lines.insert(after + 1, get_text("HELP_TURTLE", turtle_command()))
	text = "\n".join(lines)
	send_message(message.chat.id, text, thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["list"])
def command_list(message):
	if not check_auth(message):
		return
	count_usage("cmd_list")
	delete_message(message.chat.id, message.message_id)
	render_list(message.chat.id, None, FILTER_ALL, 0, thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["find"])
def command_find(message):
	if not check_auth(message):
		return
	count_usage("cmd_find")
	delete_message(message.chat.id, message.message_id)
	parts = message.text.split(maxsplit=1)
	if len(parts) > 1 and parts[1].strip():
		ctx_id = new_search_context(parts[1].strip())
		render_list(message.chat.id, None, f"q{ctx_id}", 0, thread_id=message_thread(message))
	else:
		ask_for_input(message.chat.id, message.from_user.id, "search", get_text("SEARCH_ASK"), thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["add"])
def command_add(message):
	if not check_auth(message):
		return
	count_usage("cmd_add")
	delete_message(message.chat.id, message.message_id)
	send_message(message.chat.id, get_text("ADD_USAGE"), thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["settings"])
def command_settings(message):
	if not check_auth(message):
		return
	count_usage("cmd_settings")
	delete_message(message.chat.id, message.message_id)
	try:
		text, markup = build_settings()
	except TorrentClientError as e:
		text = client_error_text(e)
		markup = back_close_markup()
	send_message(message.chat.id, text, reply_markup=markup, thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["turtle", "tortuga"])
def command_turtle(message):
	"""Turns turtle mode on or off in one step, without going through /settings"""
	if not check_auth(message):
		return
	count_usage("cmd_turtle")
	delete_message(message.chat.id, message.message_id)
	thread_id = message_thread(message)
	if not client.supports_alt_speed:
		send_message(message.chat.id, get_text("TURTLE_NOT_SUPPORTED"), reply_markup=close_markup(), thread_id=thread_id)
		return
	try:
		client.set_alt_speed(not client.get_settings()["alt_speed_enabled"])
		settings = client.get_settings()  # What the manager reports, not what was asked
	except TorrentClientError as e:
		send_message(message.chat.id, client_error_text(e), reply_markup=close_markup(), thread_id=thread_id)
		return
	if settings["alt_speed_enabled"]:
		text = get_text("TURTLE_ON", speed_text(settings["alt_speed_down"]), speed_text(settings["alt_speed_up"]), turtle_command())
	else:
		text = get_text("TURTLE_OFF", speed_label(settings), turtle_command())
	markup = InlineKeyboardMarkup()
	markup.row(
		InlineKeyboardButton(get_text("BUTTON_TURTLE_SPEED_SETTINGS"), callback_data=settings_call("speed")),
		InlineKeyboardButton(get_text("BUTTON_CLOSE"), callback_data=build_call("cerrar")),
	)
	send_message(message.chat.id, text, reply_markup=markup, thread_id=thread_id)


def turtle_command():
	"""The turtle command in the language of the bot; both work in any language"""
	return "/tortuga" if LANGUAGE.upper() == "ES" else "/turtle"


@bot.message_handler(func=for_me, commands=["version"])
def command_version(message):
	if not check_auth(message):
		return
	count_usage("cmd_version")
	delete_message(message.chat.id, message.message_id)
	try:
		connected_to = html.escape(client.test_connection())
	except TorrentClientError as e:
		# The error can carry the HTML page of a proxy, which Telegram would refuse
		connected_to = f"❌ {html.escape(str(e))}"
	send_message(message.chat.id, get_text("VERSION_TEXT", VERSION, connected_to), thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["donate"])
def command_donate(message):
	if not check_auth(message):
		return
	count_usage("cmd_donate")
	delete_message(message.chat.id, message.message_id)
	send_message(message.chat.id, get_text("DONATE"), thread_id=message_thread(message))


@bot.message_handler(func=for_me, commands=["donors"])
def command_donors(message):
	if not check_auth(message):
		return
	count_usage("cmd_donors")
	delete_message(message.chat.id, message.message_id)
	donors = get_donors_online()
	if donors:
		text = get_text("DONORS_LIST", rich_text.bullets(html.escape(d) for d in donors))
	else:
		text = get_text("ERROR_GETTING_DONORS")
	send_message(message.chat.id, text, thread_id=message_thread(message))


def get_donors_online():
	"""Sorted list of donor names, empty when the list cannot be retrieved"""
	try:
		response = requests.get(DONORS_URL, timeout=URL_DOWNLOAD_TIMEOUT, headers={"Cache-Control": "no-cache", "Pragma": "no-cache"})
	except Exception as e:
		error(f"Error getting donors: {e}")
		return []
	if response.status_code != 200:
		error(f"Error getting donors: error code [{response.status_code}]")
		return []
	try:
		data = response.json()
	except ValueError:
		error(f"Error getting donors: data is not a json [{response.text}]")
		return []
	if not isinstance(data, list):
		error(f"Error getting donors: data is not a list [{data}]")
		return []
	return sorted(str(d) for d in data)


def ask_dir_text(*lines):
	"""The question of a typed folder, with what it is about (lines) over it"""
	return get_text("MOVE_NEW_DIR_ASK", "".join(f"{line}\n" for line in lines if line))


def current_dirs_text(dirs):
	dirs = sorted(set(d.rstrip("/") or "/" for d in dirs if d))
	if not dirs:
		return ""
	if len(dirs) == 1:
		return get_text("CURRENT_DIR", html.escape(dirs[0]))
	shown = rich_text.bullets(f"<code>{html.escape(d)}</code>" for d in dirs[:5])
	if len(dirs) > 5:
		shown += "\n" + get_text("INFO_AND_MORE_FILES", len(dirs) - 5)
	return get_text("CURRENT_DIRS", shown)


def ask_for_input(chat_id, user_id, action, prompt, thread_id=None, message_id=None, **extra):
	"""Asks for a text, in the message of the screen it was asked from. In a
	group a bot may only be given the messages that answer its own, so there
	the reply is forced, which Telegram only does for a new message"""
	in_group = str(chat_id).startswith("-")
	text = f"{prompt}\n\n{get_text('INPUT_HINT_REPLY' if in_group else 'INPUT_HINT')}"
	markup = InlineKeyboardMarkup(force_reply=in_group or None)
	markup.row(InlineKeyboardButton(get_text("BUTTON_CANCEL"), callback_data=build_call("cancelInput")))
	if in_group and message_id:
		delete_message(chat_id, message_id)
	if message_id:
		take_question(chat_id, message_id)
	prompt_message_id = show_screen(chat_id, None if in_group else message_id, text, markup, thread_id=thread_id)
	if not prompt_message_id:
		return  # Nobody saw it: the next text is not its answer
	# replaced: the question took the place of a screen, which comes back if it is cancelled
	set_pending_input(chat_id, user_id, action, thread_id=thread_id, prompt_message_id=prompt_message_id,
					replaced=bool(message_id), **extra)


def download_telegram_file(file_id):
	"""Downloads a file sent to the bot. Telegram's servers sometimes stop
	answering for a while, so a network failure is retried: both requests only
	read, repeating them is harmless. An error answered by Telegram itself
	(file too big, expired...) is final and raised straight away.
	bot.download_file is not used because it sets no timeout: a stalled
	download would hang the handler forever"""
	for attempt in range(1, TELEGRAM_DOWNLOAD_ATTEMPTS + 1):
		try:
			file_info = bot.get_file(file_id)
			response = requests.get(f"https://api.telegram.org/file/bot{TELEGRAM_TOKEN}/{file_info.file_path}",
									timeout=(telebot.apihelper.CONNECT_TIMEOUT, telebot.apihelper.READ_TIMEOUT))
			if response.status_code != 200:
				raise telebot.apihelper.ApiHTTPException("Download file", response)
			return response.content
		except requests.exceptions.RequestException as e:
			if attempt == TELEGRAM_DOWNLOAD_ATTEMPTS:
				raise
			warning(f"Cannot download file from Telegram (attempt {attempt}/{TELEGRAM_DOWNLOAD_ATTEMPTS}), retrying: {describe_error(e)}")
			time.sleep(TELEGRAM_DOWNLOAD_RETRY_DELAY)


@bot.message_handler(content_types=["document"])
def handle_document(message):
	document = message.document
	is_torrent = bool(document.file_name) and document.file_name.lower().endswith(".torrent")
	# Any other file with a link in its caption is a post carrying a torrent:
	# its links are added, as with a photo
	links = [] if is_torrent or not message.caption else message_links(message)
	# In a group the bot sees every file anyone posts: only an admin's .torrent
	# (or post with a link) is for it, and the rest gets no answer, as with
	# the links posted there
	if getattr(message.chat, "type", None) != "private" and (
			not (is_torrent or links) or not is_authorized(message.from_user.id, message.chat.id)):
		return
	if not check_auth(message):
		return
	if links:
		add_links_from_message(message, links, quiet=True)
		return
	if not is_torrent:
		send_message(message.chat.id, get_text("ADD_INVALID_FILE"), thread_id=message_thread(message))
		return
	if document.file_size and document.file_size > 20 * 1024 * 1024:
		send_message(message.chat.id, get_text("ADD_INVALID_FILE"), thread_id=message_thread(message))
		return
	try:
		data = download_telegram_file(document.file_id)
	except Exception as e:
		send_message(message.chat.id, get_text("ADD_ERROR", html.escape(describe_error(e))), thread_id=message_thread(message))
		return
	name = document.file_name[:-len(".torrent")]
	count_usage("add_file")
	start_add_flow(message.chat.id, name, data=data, thread_id=message_thread(message))


@bot.message_handler(func=lambda message: True)
def handle_text(message):
	if not message.text:
		return
	# Before the pending input: a command for another bot must not consume it
	if is_for_another_bot(message):
		return
	if not is_authorized(message.from_user.id, message.chat.id):
		return

	text = message.text.strip()
	if is_link(text):
		# A link pasted while a question waits is a torrent to add: taken as
		# the answer it was a move to a folder called "magnet:?xt=..." or a
		# torrent renamed to it, and the torrent was never added
		drop_pending_input(message.chat.id, message.from_user.id)
	else:
		expired = expire_pending_input(message.chat.id, message.from_user.id, bring_back=not message_links(message))
		# A text with a link in it is a torrent to add, not the late answer
		if (expired and expired.get("thread") == normalize_thread(message_thread(message))
				and not message_links(message)):
			# The answer to a question no longer waited for: said, or it would
			# look like the bot took it and did nothing
			send_notice(message.chat.id, get_text("INPUT_EXPIRED_ADD" if expired["restored"] else "INPUT_EXPIRED", INPUT_TTL // 60),
						thread_id=message_thread(message))
			return
		pending = pop_pending_input(message.chat.id, message.from_user.id, thread_id=message_thread(message))
		if pending:
			handle_pending_input(message, pending)
			return

	alone = is_link(text) and not re.search(r"\s", text)
	if alone and text.lower().startswith("magnet:"):
		add_magnet_from_message(message, text)
	elif alone:
		add_url_from_message(message, text)
	else:
		# Links inside a longer message or hidden behind text ("Hola! Esto es
		# un enlace"), and a magnet with something after it
		add_links_from_message(message, message_links(message))


@bot.message_handler(content_types=["photo", "video", "animation", "audio"])
def handle_media(message):
	"""A post with a picture (a forwarded release from a channel) carries its
	text and links in the caption: its links are torrents to add. Without a
	link it is not for the bot and gets no answer"""
	if not message.caption or not is_authorized(message.from_user.id, message.chat.id):
		return
	links = message_links(message)
	if not links:
		return
	drop_pending_input(message.chat.id, message.from_user.id)
	add_links_from_message(message, links, quiet=True)


def add_links_from_message(message, links, quiet=False):
	"""quiet: a link that is not a torrent, or cannot be downloaded, gets no
	answer. A post forwarded from a channel carries others (the film's page,
	the trailer...) next to the one to the torrent, and each would be told
	as not being one. When none of them was a torrent that is told, once and
	only in private: in a group the post may not be for the bot"""
	added = 0
	for url in links:
		if url.lower().startswith("magnet:"):
			add_magnet_from_message(message, url)
			added += 1
		elif url.lower().startswith(("http://", "https://")):
			added += add_url_from_message(message, url, quiet=quiet)
	if quiet and not added and message.chat.type == "private":
		send_message(message.chat.id, get_text("ADD_NO_TORRENT_LINK"), thread_id=message_thread(message))


def is_link(text):
	"""A message that is a single web link, or that starts with a magnet:
	alone, with its name written with spaces or with something after it, it
	is a torrent to add and never the answer to a question ("Magnet: ..." is
	a message with a magnet in it)"""
	lowered = (text or "").strip().lower()
	return lowered.startswith("magnet:?") or (lowered.startswith(("http://", "https://")) and not re.search(r"\s", lowered))


# A magnet inside a text ends at the first space, except in its name (dn),
# which some sites write with its spaces: there it goes on while more of the
# magnet (&tr=...) follows on the same line. Cut at the first space it lost
# its trackers
_MAGNET_PARAM = r"(?:dn=(?:(?!magnet:\?|://)[^&\n])*(?=&)|[^\s&]+)"
MAGNET_IN_TEXT = re.compile(rf"magnet:\?{_MAGNET_PARAM}(?:&{_MAGNET_PARAM}?)*", re.IGNORECASE)


def message_links(message):
	"""The URLs of the link entities of a message or of the caption of a
	photo or video, without duplicates. A text_link carries its URL; a url
	entity is a slice of the text, whose offsets Telegram counts in UTF-16
	code units"""
	links = []
	if message.text:
		text, entities = message.text, message.entities
	else:
		text, entities = message.caption or "", getattr(message, "caption_entities", None)
	encoded = text.encode("utf-16-le")
	for entity in entities or []:
		if entity.type == "text_link":
			url = entity.url
		elif entity.type == "url":
			url = encoded[entity.offset * 2:(entity.offset + entity.length) * 2].decode("utf-16-le", errors="ignore")
		else:
			continue
		if url and url not in links:
			links.append(url)
	# Telegram does not mark a magnet as a link: one in the middle of the text
	# is only text. Without what closes the sentence around it, and not when
	# it is cut short ("…") or is one a link already gave
	hashes = {magnet_hash(url) for url in links if url.lower().startswith("magnet:")}
	for url in MAGNET_IN_TEXT.findall(text):
		url = re.sub(r"[ \t]", "%20", url.rstrip(".,;:!?)]}>»\"'"))
		info_hash = magnet_hash(url)
		if "…" in url or not info_hash or info_hash in hashes:
			continue
		hashes.add(info_hash)
		links.append(url)
	return links


def add_magnet_from_message(message, magnet):
	name = extract_magnet_name(magnet)
	count_usage("add_magnet")
	start_add_flow(message.chat.id, name, magnet=magnet, thread_id=message_thread(message))


def add_url_from_message(message, url, quiet=False):
	"""Whether the link was a torrent. quiet: see add_links_from_message"""
	# In groups, ignore invalid links silently (the bot may live with other
	# bots and people pasting links); only reply in private chats
	is_private = message.chat.type == "private"
	try:
		data, name = download_torrent_from_url(url)
	except MagnetRedirect as redirect:
		add_magnet_from_message(message, redirect.magnet)
		return True
	except ValueError:
		debug(f"URL is not a torrent, ignored: {url}")
		if is_private and not quiet:
			send_message(message.chat.id, get_text("ADD_URL_NOT_TORRENT"), thread_id=message_thread(message))
		return False
	except Exception as e:
		debug(f"Cannot download URL {url}: {e}")
		if is_private and not quiet:
			send_message(message.chat.id, get_text("ADD_URL_ERROR", html.escape(str(e))), thread_id=message_thread(message))
		return False
	count_usage("add_url")
	start_add_flow(message.chat.id, name, data=data, thread_id=message_thread(message))
	return True


# ---------------------------------------------------------------------------
# CALLBACK HANDLER
# ---------------------------------------------------------------------------

@bot.callback_query_handler(func=lambda call: True)
def handle_callback(call):
	if not is_authorized(call.from_user.id, call.message.chat.id):
		bot.answer_callback_query(call.id, get_text("USER_NOT_ALLOWED", call.from_user.id).replace("<code>", "").replace("</code>", ""))
		return

	chat_id = call.message.chat.id
	message_id = call.message.message_id
	command = call.data.split("|")[0]

	tooltip = None
	if command == "cancelInput":
		tooltip = get_text("INPUT_CANCELLED") if holds_question(chat_id, message_id) else None
	elif command == "cancelAdd":
		tooltip = get_text("ADD_CANCELLED")
	elif command == "addQCancel" and queued_adds.is_busy(call.data.split("|")[1] if "|" in call.data else ""):
		tooltip = get_text("ADD_QUEUE_BUSY")
	elif command == "reannounce":
		tooltip = get_text("REANNOUNCED")
	try:
		bot.answer_callback_query(call.id, tooltip)
	except Exception:
		pass

	if command != "noop":
		count_usage(f"btn_{command}")
	thread_id = message_thread(call.message)
	# A button means the user moved on from any question still waiting
	if command != "cancelInput":
		drop_pending_input(chat_id, call.from_user.id, pressed_message_id=message_id)
	# Only a button that repaints this message stops it repainting itself: the
	# dead arrows of a list leave it as it was, and a stopped screen would be
	# left saying it updates itself, with no button. A second tap on cancel
	# comes when the screen is back, so that one looks for itself
	if command not in ("noop", "cancelInput"):
		stop_live_view(chat_id, message_id, thread_id)
	dispatch_callback(chat_id, message_id, call.from_user.id, call.data, thread_id=thread_id, message_html=message_text_html(call.message),
					message_markup=message_keyboard(call.message))


def dispatch_callback(chat_id, message_id, user_id, data, thread_id=None, message_html=None, message_markup=None):
	"""Runs the action encoded in a callback_data string, editing message_id.
	thread_id is the topic the button was pressed in: the screens that answer by
	sending a new message instead of editing must stay in that same topic.
	message_html is the message the button is under, for the buttons that
	update a message they did not build (the ones under an add message), and
	message_markup the buttons it has"""
	parts = data.split("|")
	command = parts[0]
	args = parts[1:]
	if command != "cancelInput":
		take_question(chat_id, message_id)

	try:
		if command == "noop":
			pass

		elif command == "cerrar":
			# Telegram does not let a message older than 48 hours be deleted:
			# it is left without buttons instead of the tap doing nothing
			if not delete_message(chat_id, message_id):
				remove_markup(chat_id, message_id, message_html)

		elif command == "dashboard" or command == "refreshDashboard":
			show_dashboard(chat_id, thread_id=thread_id, message_id=message_id)

		elif command == "list":
			filter_key, page = args[0], args[1]
			render_list(chat_id, message_id, filter_key, page, thread_id=thread_id)

		elif command == "massMenu":
			text, markup = build_mass_menu(args[0], args[1] if len(args) > 1 else 0)
			edit_message(chat_id, message_id, text, markup)

		elif command == "sort":
			text, markup = build_sort_menu(args[0])
			edit_message(chat_id, message_id, text, markup)

		elif command == "sortSet":
			# The menu stays, with the mark moved, so the order can be turned
			# around right away. Its back button opens the list on the first
			# page: the one being looked at shows other torrents now
			set_sort(args[1])
			text, markup = build_sort_menu(args[0])
			edit_message(chat_id, message_id, text, markup)

		elif command == "info":
			torrent_id, filter_key, page = args[0], args[1], args[2]
			render_detail(chat_id, message_id, torrent_id, filter_key, page, thread_id=thread_id)

		elif command in ("pause", "resume", "verify", "reannounce"):
			torrent_id, filter_key, page = args[0], args[1], args[2]
			# A button left in the chat can outlive its torrent (or carry an id
			# the client no longer honors), and that is not a connection error
			if client.get_torrent(torrent_id) is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
				return
			if command == "pause":
				client.pause_torrents([torrent_id])
			elif command == "resume":
				client.resume_torrents([torrent_id])
			elif command == "reannounce":
				client.reannounce_torrents([torrent_id])
			else:
				client.verify_torrent(torrent_id)
			time.sleep(0.5)
			render_detail(chat_id, message_id, torrent_id, filter_key, page, thread_id=thread_id)

		elif command == "delete":
			torrent_id, filter_key, page = args[0], args[1], args[2]
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				# The torrent id does not always fit in callback_data alongside the
				# filter (a tracker filter is longer), so the confirmation travels
				# through a nav context like the files and move screens do
				nav_ctx = new_nav_context(torrent_id, filter_key, page)
				markup = InlineKeyboardMarkup(row_width=1)
				markup.add(InlineKeyboardButton(get_text("BUTTON_DELETE_KEEP_DATA"), callback_data=build_call("confirmDelete", nav_ctx, "0"), style=STYLE_DELETE))
				markup.add(InlineKeyboardButton(get_text("BUTTON_DELETE_WITH_DATA"), callback_data=build_call("confirmDelete", nav_ctx, "1"), style=STYLE_DELETE))
				markup.row(*back_close_row(build_call("info", torrent_id, filter_key, page)))
				edit_message(chat_id, message_id, with_table(get_text("DELETE_CONFIRM", html.escape(torrent.name)), where_rows(torrent.download_dir, torrent.total_size)), markup)

		elif command == "confirmDelete":
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("DELETE_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			with_data = args[1]
			torrent = client.get_torrent(torrent_id)
			name = torrent.name if torrent else torrent_id
			client.remove_torrents([torrent_id], delete_data=with_data == "1")
			edit_message(chat_id, message_id, get_text("DELETED", html.escape(name)), back_close_markup(build_call("list", filter_key, page)))

		elif command in ("replace", "replaceOk", "rpAsk", "rpType", "rpPick", "rpOk", "addRep") and not replace_enabled():
			# A button from when the replacement was on: it does nothing now, and says where it is switched on
			edit_message(chat_id, message_id, get_text("REPLACE_DISABLED"), back_close_markup(settings_call("replace")))

		elif command in ("replace", "replaceNo"):
			# The button under a completion notice, and the way back to it
			show_replace(chat_id, message_id, args[0], confirm=command == "replace")

		elif command == "replaceSkip":
			# Both stay: the notice is left as a plain completion, with no buttons.
			# A torrent gone since then still has its name in the notice
			torrent = client.get_torrent(args[0])
			if torrent is not None:
				keep_both(torrent)
				edit_message(chat_id, message_id, completed_text(torrent))
			elif message_html:
				# Up to its name and, but for the notices of long ago, where it is
				notice = re.match(r"(?:.*\n)*?🧲.*(?:\n📂.*(?:\n💾.*)?|\s*<table>[\s\S]*?</table>)?", message_html)
				edit_message(chat_id, message_id, notice.group(0) if notice else message_html)

		elif command == "replaceOk":
			ctx = get_action_context(args[0], "r")
			if ctx is None:
				# Expired, or a button from before the confirmation kept what it
				# listed (it carries the torrent id): asked again, listed now
				if args[0].startswith("r") and len(args[0]) == 7:
					edit_message(chat_id, message_id, get_text("REPLACE_EXPIRED"), close_markup())
				else:
					show_replace(chat_id, message_id, args[0], confirm=True)
				return
			torrent = client.get_torrent(ctx["torrent_id"])
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), close_markup())
				return
			edit_message(chat_id, message_id, f"{completed_text(torrent)}\n\n{get_text('REPLACING')}")
			rows = []
			told = replace_confirmed(torrent, set(ctx["previous"]), rows)
			edit_message(chat_id, message_id, f"{completed_text(torrent, rows)}\n\n{told}")

		elif command in ("rpAsk", "rpType", "rpCancel"):
			# From the screen of a torrent: pick the one it replaces, among the
			# ones like it or typing its name, or forget the replacement it is in
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("REPLACE_PICK_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			elif command == "rpCancel":
				cancel_pending_of(torrent_id, args[1] if len(args) > 1 else None)
				render_detail(chat_id, message_id, torrent_id, filter_key, page, thread_id=thread_id)
			else:
				similar = build_replace_pick(torrent_id, filter_key, page) if command == "rpAsk" else None
				if similar is not None:
					edit_message(chat_id, message_id, *similar)
					return
				replace_pick_ask(chat_id, user_id, message_id, torrent, filter_key, page, thread_id=thread_id)

		elif command == "rpPick":
			text, markup = build_replace_pick_confirm(args[0], args[1])
			edit_message(chat_id, message_id, text, markup)

		elif command == "rpOk":
			replace_picked(chat_id, message_id, args[0], args[1], thread_id=thread_id)

		elif command == "rename":
			torrent_id, filter_key, page = args[0], args[1], args[2]
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				suggested, files_plan, folders_plan, skipped = build_torrent_rename(torrent)
				if suggested or files_plan or folders_plan:
					# Same as the delete confirmation: these commands are long and the
					# torrent id plus a tracker filter would not fit in callback_data
					nav_ctx = new_nav_context(torrent_id, filter_key, page)
					auto_key = "BUTTON_RENAME_AUTO_ALL" if files_plan or folders_plan else "BUTTON_RENAME_AUTO"
					markup = InlineKeyboardMarkup(row_width=1)
					markup.add(InlineKeyboardButton(get_text(auto_key), callback_data=build_call("renameAuto", nav_ctx), style=STYLE_SUGGESTED))
					markup.add(InlineKeyboardButton(get_text("BUTTON_RENAME_MANUAL"), callback_data=build_call("renameManual", nav_ctx)))
					markup.row(*back_close_row(build_call("info", torrent_id, filter_key, page)))
					edit_message(chat_id, message_id, torrent_rename_text(torrent, suggested, files_plan, folders_plan, skipped), markup)
				else:
					ask_for_input(chat_id, user_id, "rename", get_text(rename_key(torrent, "RENAME_ASK"), html.escape(torrent.name)),
								thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, back_call=build_call("info", torrent_id, filter_key, page))

		elif command == "renameAuto":
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("RENAME_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				suggested, files_plan, folders_plan, _ = build_torrent_rename(torrent)
				info_call = build_call("info", torrent_id, filter_key, page)
				if not suggested and not files_plan and not folders_plan:
					edit_message(chat_id, message_id, get_text("RENAME_NO_SUGGESTION"), back_close_markup(info_call))
				elif suggested and not files_plan and not folders_plan and name_already_exists(suggested, exclude_id=torrent_id):
					edit_message(chat_id, message_id, get_text("RENAME_DUPLICATE", html.escape(suggested)), back_close_markup(info_call))
				else:
					edit_message(chat_id, message_id, apply_torrent_rename(torrent, suggested, files_plan, folders_plan), back_close_markup(info_call))

		elif command == "renameManual":
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("RENAME_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				ask_for_input(chat_id, user_id, "rename", get_text(rename_key(torrent, "RENAME_ASK"), html.escape(torrent.name)),
							thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, back_call=build_call("info", torrent_id, filter_key, page))

		elif command in ("files", "file", "fileAuto", "fileManual", "filesAll", "filesAllOk", "folder", "folderAuto", "folderManual",
				"filePrio", "folderPrio"):
			ctx = get_nav_context(args[0])
			if ctx is None or len(args) < 3:
				edit_message(chat_id, message_id, get_text("FILES_CONTEXT_EXPIRED"), back_close_markup(build_call("dashboard")))
				return
			torrent_id, filter_key, page = ctx
			ctx_id = args[0]
			folder_index = args[1]
			file_page = args[2]
			back_call = build_call("files", ctx_id, folder_index, file_page)

			if command == "files":
				render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=thread_id)

			elif command == "filePrio":
				# filePrio|ctx|folder|page|index|key|code (older: without the key)
				file_index = args[3] if len(args) > 3 else None
				key, code = (args[4], args[5]) if len(args) > 5 else (None, args[4] if len(args) > 4 else None)
				torrent = client.get_torrent(torrent_id)
				resolved = resolve_file(torrent, file_index, key)
				priority = FILE_NORMAL if code == FILE_WANT_CODE else FILE_PRIORITY_BY_CODE.get(code)
				if resolved is None or priority not in client.file_priority_levels:
					render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=thread_id)
					return
				client.set_file_priority(torrent_id, [resolved[1]], priority)
				# Read back from the manager, so the mark shows what really applies
				torrent = client.get_torrent(torrent_id) or torrent
				resolved = resolve_file(torrent, resolved[0], file_key(resolved[1])) or resolved
				render_file_detail(chat_id, message_id, thread_id, torrent, resolved, ctx_id, folder_index, file_page)

			elif command == "folderPrio":
				torrent = client.get_torrent(torrent_id)
				if torrent is None:
					edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
					return
				folder = get_torrent_folder(torrent, folder_index, strict=len(args) > 3)
				if folder is None:
					# The folder is gone (renamed meanwhile): nothing is left out
					render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=thread_id)
					return
				if len(args) > 3:
					paths, priority = folder_download_change(torrent, folder, args[3])
					if paths:
						client.set_file_priority(torrent_id, paths, priority)
						# Read back from the manager: the screen stays, showing what really applies
						torrent = client.get_torrent(torrent_id) or torrent
				text, markup = build_folder_priority(torrent, folder, ctx_id, folder_index, file_page)
				edit_message(chat_id, message_id, text, markup)

			elif command in ("file", "fileAuto", "fileManual"):
				file_index = args[3] if len(args) > 3 else None
				torrent = client.get_torrent(torrent_id)
				resolved = resolve_file(torrent, file_index, args[4] if len(args) > 4 else None)
				if resolved is None:
					render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=thread_id)
					return
				index, path, _size = resolved
				entry = (path, _size)
				file_back_call = file_call("file", ctx_id, folder_index, file_page, index, path)
				if command == "file":
					render_file_detail(chat_id, message_id, thread_id, torrent, resolved, ctx_id, folder_index, file_page)
				elif command == "fileManual":
					ask_for_input(chat_id, user_id, "renameFile", get_text("FILE_RENAME_ASK", html.escape(file_basename(path))),
								thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, file_path=path, back_call=file_back_call,
								file_nav=[ctx_id, folder_index, file_page])
				else:
					plan, collisions = build_rename_plan(torrent, only_path=entry[0])
					if collisions:
						edit_message(chat_id, message_id, get_text("FILE_RENAME_DUPLICATE", html.escape(collisions[0])), back_close_markup(file_back_call))
					elif not plan:
						edit_message(chat_id, message_id, get_text("FILE_NO_SUGGESTION"), back_close_markup(file_back_call))
					else:
						done, errors = apply_rename_plan(torrent_id, plan)
						# Back to the file under its new name, wherever the rename put it in the list
						file_back_call = renamed_file_call(ctx_id, folder_index, file_page, torrent_id, path, plan[0][1])
						if errors:
							edit_message(chat_id, message_id, get_text("FILES_RENAME_PARTIAL", done, len(errors), html.escape(errors[0])), back_close_markup(file_back_call))
						else:
							edit_message(chat_id, message_id, file_rename_ok_text(plan[0][1], done), back_close_markup(file_back_call))

			elif command in ("folder", "folderAuto", "folderManual"):
				torrent = client.get_torrent(torrent_id)
				if torrent is None:
					edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
					return
				folder = get_torrent_folder(torrent, folder_index, strict=True)
				if not folder:
					render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=thread_id)
					return
				if command == "folder":
					text, markup = build_folder_detail(torrent, folder, ctx_id, folder_index, file_page)
					edit_message(chat_id, message_id, text, markup)
				elif command == "folderManual":
					ask_for_input(chat_id, user_id, "renameFolder", get_text("FOLDER_RENAME_ASK", html.escape(file_basename(folder))),
								thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, folder_path=folder,
								back_call=folder_rename_back_call(torrent, ctx_id, folder))
				else:
					suggested = suggest_for_folder(torrent, folder)
					if not suggested:
						edit_message(chat_id, message_id, get_text("FOLDER_NO_SUGGESTION"), back_close_markup(back_call))
					else:
						failure = rename_folder_to(torrent, folder, suggested)
						if failure:
							edit_message(chat_id, message_id, failure, back_close_markup(back_call))
						else:
							edit_message(chat_id, message_id, get_text("RENAME_OK_FOLDER", html.escape(suggested)),
										back_close_markup(folder_rename_back_call(torrent, ctx_id, folder)))

			else:
				torrent = client.get_torrent(torrent_id)
				if torrent is None:
					edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
				else:
					folder = get_torrent_folder(torrent, folder_index, strict=True)
					if folder is None:
						render_files(chat_id, message_id, ctx_id, torrent_id, filter_key, page, folder_index, file_page, thread_id=thread_id)
						return
					files_plan, folders_plan, skipped = build_full_plan(torrent, within=folder)
					if not files_plan and not folders_plan:
						edit_message(chat_id, message_id, get_text("FILES_NO_SUGGESTIONS"), back_close_markup(back_call))
					elif command == "filesAll":
						text = get_text("FILES_RENAME_CONFIRM", rename_count_text(len(files_plan), len(folders_plan)),
										build_plan_preview(files_plan, folders_plan))
						if skipped:
							text += f"\n\n{get_text('FILES_RENAME_SKIPPED', skipped)}"
						markup = InlineKeyboardMarkup(row_width=1)
						markup.add(InlineKeyboardButton(get_text("BUTTON_CONFIRM"), callback_data=build_call("filesAllOk", ctx_id, folder_index, file_page), style=STYLE_ON))
						markup.row(*back_close_row(back_call))
						edit_message(chat_id, message_id, text, markup)
					else:
						files_done, folders_done, errors = apply_full_plan(torrent_id, files_plan, folders_plan)
						edit_message(chat_id, message_id, rename_result_text(files_done, folders_done, errors), back_close_markup(back_call))

		elif command == "move":
			torrent_id, filter_key, page = args[0], args[1], args[2]
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				nav_ctx = new_nav_context(torrent_id, filter_key, page)
				series = torrent_series_name(torrent)
				suggested = series_dirs(series, exclude_id=torrent.id, current_dir=torrent.download_dir)
				# Moving one whose folder goes by category is offered in the screen of its category
				back_call = build_call("catMenu", nav_ctx) if torrent.auto_managed else build_call("info", torrent_id, filter_key, page)
				show_dir_picker(chat_id, message_id, open_dir_picker(
					get_text("MOVE_ASK_DIR", html.escape(torrent.name)), choose=("moveToDir", nav_ctx), write=("moveNewDir", nav_ctx),
					leave=leave_row(back_call), suggested=suggested, hint=series_hint(series, suggested), torrent_ids=[torrent.id]), thread_id=thread_id)

		elif command in ("dirOpen", "dirNew", "dirOk"):
			# dirOpen|picker|folder(|page), and the other two without a page
			picker_id, folder_ref = args[0], args[1]
			picker = get_dir_picker(picker_id)
			if picker is not None and picker["used_in"]:
				# A second tap: what came of the first one is on its way. In another
				# message (two questions asked in a group at once) there is nothing to wait for
				if picker["used_in"] != message_id:
					edit_message(chat_id, message_id, get_text("DIR_PICKER_EXPIRED"), back_close_markup())
			elif picker is None or command == "dirOpen":
				if picker is not None and len(args) > 2:
					folder = get_dir_by_id(folder_ref) if folder_ref != DIR_START else None
					picker["pages"][_same_key(folder)] = int(args[2])
				show_dir_picker(chat_id, message_id, picker_id, folder_ref, thread_id=thread_id)
			elif command == "dirNew":
				ask_new_dir(chat_id, user_id, picker_id, picker, get_dir_by_id(folder_ref), thread_id=thread_id, message_id=message_id)
			elif claim_dir_picker(picker, message_id):
				dispatch_callback(chat_id, message_id, user_id, build_call(*picker["choose"], folder_ref), thread_id=thread_id)

		elif command in ("moveToDir", "moveNewDir"):
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("ADD_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			back_call = build_call("info", torrent_id, filter_key, page)
			torrent = client.get_torrent(torrent_id)
			if command == "moveToDir":
				new_dir = get_dir_by_id(args[1])
				name = torrent.name if torrent else torrent_id
				if new_dir is None:
					edit_message(chat_id, message_id, get_text("ADD_EXPIRED"), back_close_markup(back_call))
				else:
					progress_text, success_text = move_texts(name, new_dir)
					deliver_move_order(chat_id, [torrent_id], new_dir, progress_text, success_text, thread_id=thread_id, message_id=message_id, reply_markup=back_close_markup(back_call))
			else:
				name = torrent.name if torrent else ""
				prompt = ask_dir_text(get_text("TORRENT_NAME", html.escape(name)) if name else "",
									current_dirs_text([torrent.download_dir]) if torrent else "")
				ask_for_input(chat_id, user_id, "move", prompt, thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, name=name, back_call=back_call,
							**dir_picker_return(args[1:]))

		elif command in ("serMove", "serUndo"):
			place_series_from_message(chat_id, message_id, message_html, args[0], args[1], kept=only_buttons(message_markup, ADD_REPLACE_COMMANDS))

		elif command == "serDrop":
			if message_html:
				edit_message(chat_id, message_id, without_series_block(message_html), only_buttons(message_markup, ADD_REPLACE_COMMANDS))
			else:
				remove_markup(chat_id, message_id)

		elif command == "serKeep":
			kept = only_buttons(message_markup, ADD_REPLACE_COMMANDS)
			if kept and message_html:
				edit_message(chat_id, message_id, message_html, kept)
			else:
				remove_markup(chat_id, message_id, message_html)

		elif command in ADD_REPLACE_COMMANDS:
			answer_add_replace(chat_id, message_id, command, args, message_html, only_buttons(message_markup, SERIES_COMMANDS))

		elif command == "search":
			ask_for_input(chat_id, user_id, "search", get_text("SEARCH_ASK"), thread_id=thread_id, message_id=message_id)

		elif command == "trackers":
			text, markup = build_trackers_menu()
			edit_message(chat_id, message_id, text, markup)

		elif command == "categories":
			text, markup = build_categories_menu(int(args[0]) if args else 0)
			edit_message(chat_id, message_id, text, markup)

		elif command == "catMenu":
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("SEARCH_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			cat_page = int(args[1]) if len(args) > 1 else 0
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				text, markup = build_torrent_category_screen(torrent, filter_key, page, cat_page)
				edit_message(chat_id, message_id, text, markup)

		elif command in ("ratioMenu", "ratioSet", "ratioAsk", "tSpeedAsk"):
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("SEARCH_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			elif command == "ratioMenu":
				text, markup = build_ratio_screen(torrent, filter_key, page)
				edit_message(chat_id, message_id, text, markup)
			elif command == "tSpeedAsk":
				direction = "up" if args[1:] == ["up"] else "down"
				prompt = "LIMITS_ASK_UP" if direction == "up" else "LIMITS_ASK_DOWN"
				ask_for_input(chat_id, user_id, "torrentSpeed", get_text(prompt, html.escape(torrent.name)),
							thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, name=torrent.name, direction=direction,
							filter_key=filter_key, page=page, back_call=build_call("ratioMenu", args[0]))
			elif command == "ratioAsk":
				ask_for_input(chat_id, user_id, "ratioLimit", get_text("RATIO_ASK_VALUE", html.escape(torrent.name)),
							thread_id=thread_id, message_id=message_id, torrent_id=torrent_id, name=torrent.name,
							filter_key=filter_key, page=page, back_call=build_call("ratioMenu", args[0]))
			else:
				value = args[1]
				limit = None if value == "g" else (-1 if value == "n" else parse_ratio(value))
				if limit is not None or value == "g":
					client.set_ratio_limit([torrent_id], limit)
					keep_hand_limit(torrent_id, ["ratio"])
				# Stays on the screen with the mark on what was just chosen, read
				# back from the manager so it shows what really applies
				torrent = client.get_torrent(torrent_id) or torrent
				text, markup = build_ratio_screen(torrent, filter_key, page)
				edit_message(chat_id, message_id, text, markup)

		elif command == "catSet":
			ctx = get_nav_context(args[0])
			category = get_cat_by_id(args[1])
			if ctx is None or category is None:
				edit_message(chat_id, message_id, get_text("SEARCH_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			elif torrent.auto_managed:
				# Relocates the data: same blocking call and same progress and
				# retry treatment as a move, or the screen would just hang
				back_call = build_call("info", torrent_id, filter_key, page)
				label = html.escape(category) if category else get_text("CATEGORY_NONE")
				deliver_move_order(
					chat_id, [torrent_id], "",
					get_text("CATEGORY_CHANGING", html.escape(torrent.name), label),
					get_text("CATEGORY_DONE", html.escape(torrent.name), label),
					message_id=message_id, thread_id=thread_id,
					reply_markup=back_close_markup(back_call),
					apply=lambda: client.set_category([torrent_id], category),
					target=f"category '{category}'" if category else "no category")
			else:
				client.set_category([torrent_id], category)
				time.sleep(0.5)
				render_detail(chat_id, message_id, torrent_id, filter_key, page, thread_id=thread_id)

		elif command == "addTo":
			pending_id, dir_id = args[0], args[1]
			download_dir = get_dir_by_id(dir_id)
			if download_dir is None:
				edit_message(chat_id, message_id, get_text("ADD_EXPIRED"))
			else:
				do_add_torrent(chat_id, message_id, pending_id, download_dir, thread_id=thread_id)

		elif command == "autoManage":
			ctx = get_nav_context(args[0])
			if ctx is None:
				edit_message(chat_id, message_id, get_text("SEARCH_EXPIRED"), back_close_markup())
				return
			torrent_id, filter_key, page = ctx
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), back_close_markup(build_call("list", filter_key, page)))
			else:
				# Handing the location over relocates the data to the category
				# folder, so it blocks exactly like a move does
				back_call = build_call("info", torrent_id, filter_key, page)
				destination = category_save_path(torrent.category)
				deliver_move_order(
					chat_id, [torrent_id], "",
					*move_texts(torrent.name, destination, "AUTO_MANAGE_CHANGING", "AUTO_MANAGE_DONE"),
					message_id=message_id, thread_id=thread_id,
					reply_markup=back_close_markup(back_call),
					apply=lambda: client.set_auto_managed([torrent_id], True),
					target=f"automatic management -> {destination or '?'}")

		elif command == "addCatPage":
			pending_id, cat_page = args[0], int(args[1])
			pending = get_pending_torrent(pending_id)
			if pending is None:
				edit_message(chat_id, message_id, get_text("ADD_EXPIRED"))
			else:
				ask_add_category(chat_id, pending_id, pending["name"], message_id=message_id, cat_page=cat_page)

		elif command == "addCat":
			pending_id, cat_id = args[0], args[1]
			category = get_cat_by_id(cat_id)
			if category is None or get_pending_torrent(pending_id) is None:
				edit_message(chat_id, message_id, get_text("ADD_EXPIRED"))
			else:
				do_add_torrent(chat_id, message_id, pending_id, None, thread_id=thread_id, category=category)

		elif command == "addNewDir":
			pending_id = args[0]
			pending_torrent = get_pending_torrent(pending_id)
			if pending_torrent is None:
				edit_message(chat_id, message_id, get_text("ADD_EXPIRED"))
			else:
				name = pending_torrent.get("name")
				prompt = ask_dir_text(get_text("TORRENT_NAME", html.escape(name)) if name else "")
				ask_for_input(chat_id, user_id, "addDir", prompt, thread_id=thread_id, message_id=message_id, pending_id=pending_id,
							back_call=build_call("dashboard"), **dir_picker_return(args[1:]))

		elif command == "addQCancel":
			item = queued_adds.cancel(args[0])
			if isinstance(item, dict):
				# A try that timed out may still land: it is not the bot's add
				# to tell any more
				with _bot_adds_lock:
					for torrent_id in item["ids"]:
						pop_late_add(torrent_id)
				edit_message(chat_id, message_id, get_text("ADD_QUEUE_CANCELLED", html.escape(item["name"] or "?")))
			# "busy": being sent right now, its result is about to land on this
			# message. None: it ended already, and this message tells how

		elif command == "cancelAdd":
			# Gone already means the folder was chosen and the add is under way:
			# its result is about to land on this message, and a dashboard
			# opened here would paint itself over it
			with _contexts_lock:
				under_way = args[0] in _adding
			if not under_way:
				# Cancelled, or expired (a restart forgets them): either way the
				# prompt is done with, and the dashboard takes its place
				pop_pending_torrent(args[0])
				show_dashboard(chat_id, thread_id=thread_id, message_id=message_id)

		elif command == "addDirPage":
			pending_id = args[0]
			pending = get_pending_torrent(pending_id)
			if pending is None:
				edit_message(chat_id, message_id, get_text("ADD_EXPIRED"))
			else:
				ask_download_dir(chat_id, pending_id, pending["name"], thread_id=thread_id, message_id=message_id)

		elif command == "mass":
			action, filter_key = args[0], args[1]
			render_mass_confirm(chat_id, message_id, action, filter_key, cat_page=int(args[2]) if len(args) > 2 else 0, thread_id=thread_id)

		elif command == "confirmMass":
			action, mass_ctx, extra = args[0], args[1], args[2]
			do_mass_action(chat_id, message_id, action, mass_ctx, extra)

		elif command in ("massSpeedAsk", "massRatioAsk"):
			ctx = get_action_context(args[0], "m")
			if ctx is None:
				resume_old_mass_button(chat_id, message_id, "ratio", args[0])
				return
			back_call = build_call("mass", "ratio", ctx["filter_key"])
			if command == "massSpeedAsk":
				direction = "up" if args[1:2] == ["up"] else "down"
				ask_for_input(chat_id, user_id, "massSpeed", get_text("MASS_LIMITS_ASK_UP" if direction == "up" else "MASS_LIMITS_ASK_DOWN"),
							thread_id=thread_id, message_id=message_id, mass_ctx=args[0], direction=direction, back_call=back_call)
			else:
				ask_for_input(chat_id, user_id, "massRatio", get_text("MASS_RATIO_ASK_VALUE"), thread_id=thread_id, message_id=message_id,
							mass_ctx=args[0], back_call=back_call)

		elif command == "keepSeeding":
			torrent_id = args[0]
			torrent = client.get_torrent(torrent_id)
			if torrent is None:
				edit_message(chat_id, message_id, get_text("TORRENT_NOT_FOUND"), close_markup())
				return
			client.set_ratio_limit([torrent_id], -1)
			keep_hand_limit(torrent_id, ["ratio"])
			client.resume_torrents([torrent_id])
			base = message_html or get_text("NOTIFY_RATIO_REACHED", html.escape(torrent.name), "")
			edit_message(chat_id, message_id, f"{base}\n\n{get_text('KEEP_SEEDING_DONE')}", close_markup())

		elif command == "massMoveDir":
			mass_ctx, dir_id = args[0], args[1]
			if get_action_context(mass_ctx, "m") is None:
				resume_old_mass_button(chat_id, message_id, "move", mass_ctx)
				return
			new_dir = get_dir_by_id(dir_id)
			if new_dir is None:
				edit_message(chat_id, message_id, get_text("MASS_EXPIRED"), back_close_markup())
			else:
				do_mass_move_to(chat_id, mass_ctx, new_dir, thread_id=thread_id, message_id=message_id)

		elif command == "massCat":
			mass_ctx = args[0]
			category = get_cat_by_id(args[1])
			if get_action_context(mass_ctx, "m") is None or category is None:
				edit_message(chat_id, message_id, get_text("MASS_EXPIRED"), back_close_markup())
			else:
				do_mass_category(chat_id, mass_ctx, category, thread_id=thread_id, message_id=message_id)

		elif command == "massMoveNew":
			mass_ctx = args[0]
			ctx = get_action_context(mass_ctx, "m")
			if ctx is None:
				resume_old_mass_button(chat_id, message_id, "move", mass_ctx)
				return
			try:
				counted = set(ctx["ids"])
				prompt = ask_dir_text(current_dirs_text([t.download_dir for t in client.get_torrents() if str(t.id) in counted]))
			except TorrentClientError:
				prompt = ask_dir_text()
			ask_for_input(chat_id, user_id, "massMove", prompt, thread_id=thread_id, message_id=message_id, mass_ctx=mass_ctx,
						back_call=build_call("list", ctx["filter_key"], 0), **dir_picker_return(args[1:]))

		elif command == "settings":
			render_settings(chat_id, message_id, args[0] if args else "main")

		elif command == "tlPage":
			text, markup = build_settings_tracker_limits(args[0] if args else 0)
			edit_message(chat_id, message_id, text, markup)

		elif command == "tlAdd":
			text, markup = build_tracker_rule_pick()
			edit_message(chat_id, message_id, text, markup)

		elif command in ("tlRule", "tlRatio", "tlRatioAsk", "tlSpeedAsk", "tlDel", "tlDelOk"):
			tracker = tracker_from_key(args[0]) if args else None
			if tracker is None:
				edit_message(chat_id, message_id, get_text("TRACKER_LIMITS_GONE"), back_close_markup(settings_call("tlimits")))
				return
			# The tracker filter the rule was opened from, the last argument of every button
			back_filter = {"tlRule": args[1:2], "tlRatio": args[2:3], "tlRatioAsk": args[1:2], "tlSpeedAsk": args[2:3],
						"tlDel": args[1:2], "tlDelOk": args[2:3]}[command]
			back_filter = back_filter[0] if back_filter else ""
			rule_call = build_call("tlRule", args[0], *([back_filter] if back_filter else []))
			done = None
			if command == "tlRatioAsk":
				ask_for_input(chat_id, user_id, "trackerRatio", get_text("TRACKER_LIMITS_ASK_RATIO", html.escape(tracker)),
							thread_id=thread_id, message_id=message_id, tracker=tracker, back_filter=back_filter, back_call=rule_call)
				return
			if command == "tlSpeedAsk":
				direction = "up" if args[1:2] == ["up"] else "down"
				prompt = "TRACKER_LIMITS_ASK_UP" if direction == "up" else "TRACKER_LIMITS_ASK_DOWN"
				ask_for_input(chat_id, user_id, "trackerSpeed", get_text(prompt, html.escape(tracker)), thread_id=thread_id,
							message_id=message_id, tracker=tracker, direction=direction, back_filter=back_filter, back_call=rule_call)
				return
			if command == "tlDel":
				text, markup = build_tracker_rule_delete(tracker, back_filter)
				edit_message(chat_id, message_id, text, markup)
				return
			if command == "tlDelOk":
				restored = delete_tracker_rule(tracker, restore=args[1:2] == ["1"])
				text = get_text("TRACKER_LIMITS_DELETED", html.escape(tracker))
				if restored:
					text += "\n" + get_text("TRACKER_LIMITS_RESTORED", restored)
				edit_message(chat_id, message_id, text, back_close_markup(tracker_rule_back(back_filter)))
				return
			if command == "tlRatio":
				value = args[1] if len(args) > 1 else ""
				limit = None if value == "g" else (-1 if value == "n" else parse_ratio(value))
				if limit is not None or value == "g":
					count = set_tracker_rule(tracker, "ratio", limit)
					done = get_text("TRACKER_LIMITS_APPLIED", count)
			text, markup = build_tracker_rule_screen(tracker, back_filter, done=done)
			edit_message(chat_id, message_id, text, markup)

		elif command == "toggleAltSpeed":
			settings = client.get_settings()
			client.set_alt_speed(not settings["alt_speed_enabled"])
			render_settings(chat_id, message_id, "speed")

		elif command in ("toggleDownLimit", "toggleUpLimit"):
			direction = "down" if command == "toggleDownLimit" else "up"
			settings = client.get_settings()
			if settings[f"speed_limit_{direction}_enabled"]:
				turn_speed_limit_off(direction, settings)
			else:
				kbps = settings[f"speed_limit_{direction}"] or saved_speed_limit(direction)
				if not kbps:
					# No limit known to bring back: asked, as when setting one
					ask_for_input(chat_id, user_id, f"{direction}Limit",
								get_text("SETTINGS_ASK_DOWN_LIMIT" if direction == "down" else "SETTINGS_ASK_UP_LIMIT"),
								thread_id=thread_id, message_id=message_id, back_call=settings_call("speed"))
					return
				client.set_speed_limit(direction, kbps, enabled=True)
			render_settings(chat_id, message_id, "speed")

		elif command == "globalRatioSet":
			value = args[0] if args else ""
			limit = -1 if value == "n" else parse_ratio(value)
			if limit is not None:
				client.set_global_ratio_limit(limit)
			render_settings(chat_id, message_id, "ratio")

		elif command == "globalRatioAsk":
			ask_for_input(chat_id, user_id, "globalRatio", get_text("SETTINGS_ASK_RATIO"), thread_id=thread_id, message_id=message_id,
						back_call=settings_call("ratio"))

		elif command == "speedSet":
			# One of the limits offered with a button, 0 for none
			try:
				kbps = int(args[1])
			except (IndexError, ValueError):
				kbps = -1
			if args and args[0] in ("tdown", "tup"):
				# A limit of the turtle mode, which is never none
				turtle_direction = "down" if args[0] == "tdown" else "up"
				if kbps > 0 and client.supports_alt_speed:
					client.set_alt_speed_limit(turtle_direction, kbps)
				render_settings(chat_id, message_id, "turtleDown" if turtle_direction == "down" else "turtleUp")
				return
			direction = args[0] if args and args[0] in ("down", "up") else None
			if direction and kbps == 0:
				turn_speed_limit_off(direction)
			elif direction and kbps > 0:
				client.set_speed_limit(direction, kbps, enabled=True)
				remember_speed_limit(direction, kbps)
			render_settings(chat_id, message_id, "speedUp" if direction == "up" else "speedDown" if direction else "speed")

		elif command == "setTurtleLimit":
			direction = "up" if args and args[0] == "up" else "down"
			ask_for_input(chat_id, user_id, "turtleLimit", get_text("SETTINGS_ASK_TURTLE_DOWN" if direction == "down" else "SETTINGS_ASK_TURTLE_UP"),
						thread_id=thread_id, message_id=message_id, direction=direction,
						back_call=settings_call("turtleDown" if direction == "down" else "turtleUp"))

		elif command == "setDownLimit":
			ask_for_input(chat_id, user_id, "downLimit", get_text("SETTINGS_ASK_DOWN_LIMIT"), thread_id=thread_id, message_id=message_id,
						back_call=settings_call("speedDown"))

		elif command == "setUpLimit":
			ask_for_input(chat_id, user_id, "upLimit", get_text("SETTINGS_ASK_UP_LIMIT"), thread_id=thread_id, message_id=message_id,
						back_call=settings_call("speedUp"))

		elif command == "telemetryMenu":
			text, markup = build_telemetry_settings()
			edit_message(chat_id, message_id, text, markup)

		elif command == "toggleTelemetry":
			if not bot_settings.toggle("telemetry"):
				# The id goes too, so turning them back on later starts as a new
				# installation instead of stitching the two periods together
				telemetry_client.forget()
			text, markup = build_telemetry_settings()
			edit_message(chat_id, message_id, text, markup)

		elif command == "telemetryShow":
			# A message of its own, so the screen it was pressed on stays as it was
			text, markup = build_telemetry_preview()
			send_message(chat_id, text, reply_markup=markup, thread_id=thread_id)

		elif command == "toggleSetting":
			enabled = bot_settings.toggle(args[0])
			if args[0] == "auto_rename" and not enabled:
				# Both depend on the torrent rename: never leave them active but hidden
				bot_settings.set("auto_rename_files", False)
				bot_settings.set("auto_rename_external", False)
				bot_settings.set("auto_replace", False)
			if args[0] == "auto_move_series" and not enabled:
				bot_settings.set("auto_move_series_external", False)
			render_settings(chat_id, message_id, SETTING_SCREENS.get(args[0], "main"))

		elif command == "autoDirMenu":
			show_dir_picker(chat_id, message_id, open_dir_picker(
				get_text("AUTO_DIR_ASK"), choose=("autoDirSet",), write=("autoDirNew",), leave=leave_row(settings_call("add")),
				intro=f"{get_text('AUTO_DIR_HELP')}\n\n{get_text('AUTO_DIR_CURRENT', auto_dir_label())}",
				extra=InlineKeyboardButton(get_text("BUTTON_AUTO_DIR_DEFAULT"), callback_data=build_call("autoDirDefault"))), thread_id=thread_id)

		elif command == "autoDirSet":
			new_dir = get_dir_by_id(args[0])
			if new_dir is not None:
				bot_settings.set("auto_download_dir", new_dir)
			render_settings(chat_id, message_id, "add")

		elif command == "autoDirDefault":
			bot_settings.set("auto_download_dir", "")
			render_settings(chat_id, message_id, "add")

		elif command == "autoDirNew":
			ask_for_input(chat_id, user_id, "autoDir", ask_dir_text(), thread_id=thread_id, message_id=message_id,
						back_call=settings_call("add"), **dir_picker_return(args))

		elif command == "newSerMenu":
			show_dir_picker(chat_id, message_id, open_dir_picker(
				get_text("NEW_SERIES_DIR_ASK"), choose=("newSerSet",), write=("newSerNew",), leave=leave_row(settings_call("add")),
				intro=f"{get_text('NEW_SERIES_DIR_HELP')}\n\n{get_text('NEW_SERIES_DIR_CURRENT', new_series_dir_label())}",
				extra=InlineKeyboardButton(get_text("BUTTON_NEW_SERIES_DIR_NONE"), callback_data=build_call("newSerNone")),
				suggested=series_parent_dirs(), hint=get_text("NEW_SERIES_DIR_SUGGESTED")), thread_id=thread_id)

		elif command in ("newSerSet", "newSerForce"):
			new_dir = get_dir_by_id(args[0])
			if new_dir is None:
				render_settings(chat_id, message_id, "add")
			elif command == "newSerSet" and new_series_dir_problem(new_dir):
				text, markup = new_series_dir_warning(new_dir, new_series_dir_problem(new_dir))
				edit_message(chat_id, message_id, text, markup)
			else:
				bot_settings.set("new_series_dir", new_dir.rstrip("/") or "/")
				render_settings(chat_id, message_id, "add")

		elif command == "newSerNone":
			bot_settings.set("new_series_dir", "")
			render_settings(chat_id, message_id, "add")

		elif command == "newSerNew":
			ask_for_input(chat_id, user_id, "newSerDir", ask_dir_text(), thread_id=thread_id, message_id=message_id,
						back_call=settings_call("add"), **dir_picker_return(args))

		elif command == "autoCatMenu":
			markup = build_category_markup(
				cat_call=lambda cat_id: build_call("autoCatSet", cat_id),
				cancel_call=settings_call("add"),
				include_none=False,
				page_parts=("autoCatMenu",),
				page=int(args[0]) if args else 0,
			)
			markup.keyboard.insert(0, [InlineKeyboardButton(get_text("BUTTON_AUTO_CATEGORY_NONE"), callback_data=build_call("autoCatSet", get_cat_id("")))])
			text = f"{get_text('AUTO_CATEGORY_ASK')}\n\n{get_text('AUTO_CATEGORY_CURRENT', auto_category_label())}"
			edit_message(chat_id, message_id, text, markup)

		elif command == "autoCatSet":
			category = get_cat_by_id(args[0])
			if category is not None:
				bot_settings.set("auto_category", category)
			render_settings(chat_id, message_id, "add")

		elif command == "favDirsMenu":
			render_favorite_dirs_menu(chat_id, message_id)

		elif command == "favDirAdd":
			ask_for_input(chat_id, user_id, "favDir", ask_dir_text(), thread_id=thread_id, message_id=message_id,
						back_call=build_call("favDirsMenu"))

		elif command == "favDirDel":
			directory = get_dir_by_id(args[0])
			favorites = bot_settings.get("favorite_dirs") or []
			if directory in favorites:
				favorites.remove(directory)
				bot_settings.set("favorite_dirs", favorites)
			render_favorite_dirs_menu(chat_id, message_id)

		elif command == "moverAsk" and args and args[0] in ("source", "target") and build_mover_folder(args[0]):
			text, markup = build_mover_folder(args[0])
			edit_message(chat_id, message_id, text, markup)

		elif command == "moverSet":
			directory = get_dir_by_id(args[1])
			problem = get_text("SEARCH_EXPIRED") if directory is None else set_mover_field(args[0], directory)
			text, markup = build_settings("mover")
			edit_message(chat_id, message_id, f"{problem or get_text('SETTINGS_UPDATED')}\n\n{text}", markup)

		elif command == "replaceMinAsk":
			scheduled = len(pending_replaces.entries())
			prompt = get_text("REPLACE_MIN_ASK", f"\n{get_text('SETTINGS_REPLACE_PENDING', scheduled)}" if scheduled else "")
			ask_for_input(chat_id, user_id, "replaceMin", prompt, thread_id=thread_id,
						message_id=message_id, back_call=settings_call("replace"))

		elif command == "replaceMinSet":
			# One of the days offered with a button, 0 for no minimum
			try:
				days = float(args[0])
			except (IndexError, ValueError):
				days = None
			if days is not None and 0 <= days <= REPLACE_MIN_DAYS_MAX:
				bot_settings.set("replace_min_seed_days", int(days) if days == int(days) else days)
			render_settings(chat_id, message_id, "replace")

		elif command == "rpDrop":
			# Calls off one of the scheduled replacements listed. A list that
			# expired calls nothing off: it is shown again, as it is now
			ctx = get_action_context(args[0], "s")
			try:
				new_id = ctx["ids"][int(args[1])] if ctx else None
			except (IndexError, ValueError):
				new_id = None
			if new_id is not None:
				cancel_pending_of(new_id, "new")
			render_settings(chat_id, message_id, "scheduled" if pending_replaces.entries() else "replace")

		elif command in ("moverAsk", "moverType"):
			field = args[0] if args and args[0] in MOVER_FIELDS else "source"
			ask_for_input(chat_id, user_id, "moverField", mover_ask_text(field), thread_id=thread_id,
						message_id=message_id, field=field, back_call=settings_call("mover"))

		elif command == "moverPreview":
			text, markup = build_mover_preview()
			edit_message(chat_id, message_id, text, markup)

		elif command == "moverRun":
			# The notice of the move takes the place of this screen, and the
			# move updates it when it is over
			plan = run_auto_mover(force=True, chat_id=chat_id, thread_id=thread_id, message_id=message_id)
			with _auto_mover_lock:
				job = _auto_mover_job[0] or {}
			if message_id and (job.get("chat_id"), job.get("message_id")) == (chat_id, message_id):
				pass  # Its notice is this message, also for a second tap
			elif plan.outcome != "move":
				edit_message(chat_id, message_id, mover_outcome_text(plan), back_close_markup(settings_call("mover")))

		elif command == "tplMenu":
			render_templates_menu(chat_id, message_id)

		elif command == "tplEdit":
			kind = args[0]
			current = bot_settings.get(f"template_{kind}") or {
				"movie": DEFAULT_MOVIE_TEMPLATE, "series": DEFAULT_SERIES_TEMPLATE, "season": DEFAULT_SEASON_PACK_TEMPLATE}[kind]
			example = {"movie": TEMPLATE_EXAMPLE_MOVIE, "series": TEMPLATE_EXAMPLE_SERIES, "season": TEMPLATE_EXAMPLE_SEASON}[kind]
			current_block = get_text("TPL_ASK_CURRENT", html.escape(localized_template(current)), html.escape(parse_name(example) or "-"))
			prompt_key = {"movie": "TPL_ASK_MOVIE", "series": "TPL_ASK_SERIES", "season": "TPL_ASK_SEASON"}[kind]
			prompt = get_text(prompt_key, f"{current_block}\n\n{get_text('TPL_FIELDS_HELP')}")
			ask_for_input(chat_id, user_id, "template", prompt, thread_id=thread_id, message_id=message_id, kind=kind,
						back_call=build_call("tplMenu"))

		elif command == "tplReset":
			bot_settings.set("template_movie", "")
			bot_settings.set("template_series", "")
			bot_settings.set("template_season", "")
			render_templates_menu(chat_id, message_id)

		elif command == "goto":
			base = get_page_context(args[0])
			page, pages = int(args[1]), int(args[2])
			if base is None:
				edit_message(chat_id, message_id, get_text("SEARCH_EXPIRED"), back_close_markup())
			else:
				# The one of a picker brings it back, or a torrent waiting for its folder would be lost with it
				picker_args = base.split("|")[1:] if base.startswith("dirOpen|") else []
				picker = get_dir_picker(picker_args[0]) if picker_args else None
				ask_for_input(chat_id, user_id, "gotoPage", get_text("GOTO_PAGE_ASK", pages), thread_id=thread_id,
							message_id=message_id, back_call=f"{base}|{page}", base=base, pages=pages,
							pending_id=picker["pending_id"] if picker else None, **dir_picker_return(picker_args))

		elif command == "cancelInput":
			question = take_question(chat_id, message_id)
			if question is None and is_question_closed(chat_id, message_id):
				return  # Tapped twice, or already answered: what comes next is on its way
			stop_live_view(chat_id, message_id, thread_id)
			cancel_question(chat_id, user_id, message_id, question, thread_id=thread_id)

		else:
			debug(f"Unknown callback: {data}")

	except TorrentClientError as e:
		edit_message(chat_id, message_id, client_error_text(e), back_close_markup())
	except ExpiredContext:
		edit_message(chat_id, message_id, get_text("SEARCH_EXPIRED"), back_close_markup())
	except Exception as e:
		error(f"Error handling callback {data}: {e}")
		edit_message(chat_id, message_id, get_text("ERROR_GENERIC", html.escape(str(e))), back_close_markup())


# ---------------------------------------------------------------------------
# MAIN
# ---------------------------------------------------------------------------

def send_startup_message():
	if not client.connected:
		# A manager that answers and refuses the bot (a wrong password...)
		# will not connect by waiting: the user has to fix the configuration
		key = "STARTUP_MESSAGE_REFUSED" if client.refused else "STARTUP_MESSAGE_WAITING"
		notify(get_text(key, VERSION, html.escape(str(client.last_error))))
		return
	try:
		torrent_count = len(client.get_torrents())
		text = get_text("STARTUP_MESSAGE", VERSION, html.escape(client.version), torrent_count)
	except TorrentClientError as e:
		text = get_text("STARTUP_MESSAGE_ERROR", VERSION, html.escape(str(e)))
	notify(text)


def handle_external_torrent(torrent_id):
	"""A torrent the bot did not add (another app, the manager's own UI...).
	Tells about it and auto-renames it, depending on the settings"""
	try:
		torrent = client.get_torrent(torrent_id)
	except TorrentClientError as e:
		warning(f"Cannot read the externally added torrent {torrent_id}: {e}")
		return
	if torrent is None:
		return
	lines = []
	block, markup, target, new = None, None, None, False
	if (bot_settings.get("notify_external_added") or auto_move_series_enabled(external=True)) and not torrent.auto_managed:
		target, new = external_series_target(torrent)
		if target is None and bot_settings.get("notify_external_added"):
			block, markup = series_suggestion(torrent, torrent.download_dir or "")
	renamed_rows, renamed_lines = [], []
	if auto_rename_enabled() and bot_settings.get("auto_rename_external"):
		if torrent.files:
			renamed_rows, renamed_lines = auto_rename_lines(torrent)
		else:
			# Its own notifications tell the outcome once the metadata arrives
			lines.append(get_text("ADD_AUTO_RENAME_PENDING"))
			threading.Thread(target=deferred_auto_rename, args=(torrent.id, torrent.name), daemon=True).start()
	# With the add notification off, a rename or a move is still worth telling:
	# the torrent changed without anyone in the chat asking for it
	if bot_settings.get("notify_external_added") or renamed_rows or renamed_lines or target:
		count_usage("auto_notify_external")
		table = rich_text.table(where_rows(torrent.download_dir, torrent.total_size) + renamed_rows)
		text = "\n".join([get_text("NOTIFY_EXTERNAL_ADDED", html.escape(torrent.name)), table] + lines + renamed_lines)
		if target:
			move_external_to_series(torrent, text, target, new)
			return
		if block:
			text = f"{text}\n\n{block}"
		notify(text, reply_markup=markup)


def external_series_target(torrent):
	"""The folder of its series a torrent the bot did not add goes to with
	the automatic move on, as (folder, new), see series_target"""
	current_dir = torrent.download_dir or ""
	if not (auto_move_series_enabled(external=True) and current_dir):
		return None, False
	files = [path for path, _size, _done in torrent.files] if torrent.files else None
	return series_target(torrent_series_name(torrent), exclude_id=torrent.id, current_dir=current_dir, files=files)


def move_external_to_series(torrent, text, target, new=False):
	"""Moves a torrent the bot did not add to the folder of its series. It is
	already in the manager, so this really moves its data, which can take
	long: the notice goes out at once saying where it is going, and the move
	is delivered (and retried) in the background like any other, which then
	updates the notice with where it ended up. Done inline, the monitor
	waited for the move, and a timeout was told as the torrent staying where
	it was while the manager went on moving it"""
	count_usage("auto_new_series" if new else "auto_move_series")
	chat_id = TELEGRAM_GROUP if TELEGRAM_GROUP else ADMIN_IDS[0]
	progress_text = f"{text}\n\n{get_text('SERIES_MOVING', html.escape(target))}"
	sent = notify(progress_text)
	placed_block, placed_markup = series_placed(torrent.id, series_identity(torrent_series_name(torrent))["title"], torrent.download_dir or "", new)
	deliver_move_order(chat_id, [torrent.id], target, progress_text, f"{with_dir_line(text, target)}\n\n{placed_block}",
					message_id=sent.message_id if sent else None, thread_id=TELEGRAM_THREAD, reply_markup=placed_markup,
					wrap=lambda failure: f"{text}\n\n{failure}", failure_markup=None)


def torrent_finished(torrent, prev):
	"""Whether the monitor counts the torrent as finished. While a torrent is
	checked (or queued to be), qBittorrent and Deluge give the progress of the
	check, so a finished one goes 100 -> 0 -> 100 and looked freshly completed
	after every recheck: it keeps what it was. None is unknown (first seen
	while checking: data that was already there, or a restart), and becoming
	finished from unknown is not a completion. A torrent with nothing left to
	download (every file left out) is not finished either: there was no
	download to announce"""
	if torrent.status in (TorrentStatus.CHECKING, TorrentStatus.QUEUED) and not torrent.is_finished:
		if prev:
			return prev["finished"]
		return None if torrent.status == TorrentStatus.CHECKING else False
	return bool(torrent.is_finished) and (torrent.total_size or 0) > 0


def torrent_error_text(torrent):
	return torrent.error_message or ""


# Polls a torrent that stopped is looked at again for, while the manager does
# not answer whether one of its limits stopped it
STOP_CHECK_TRIES = 10


# The clock of a manager can be set right between two polls: only a torrent
# added this much later than the one remembered under its id is another one
ADDED_AGAIN_SECONDS = 5


def was_added_again(prev, torrent):
	"""Whether the torrent is not the one remembered under its id but one
	added later: the same .torrent or magnet, removed and added again"""
	before = (prev or {}).get("added") or 0
	return before > 0 and added_timestamp(torrent.added_date) > before + ADDED_AGAIN_SECONDS


def stopped_by_itself(prev, state):
	"""Whether a finished torrent that was going is now stopped, which is what
	a limit of the manager does (and someone pausing it: handle_seeding_stopped
	tells them apart). Also one seen downloading on the last poll: it finished
	and reached its limit at once, with a limit of 0 or a ratio it already had.
	Never one started by force: the manager does not stop those at their
	limits, so it was paused by hand, however far past its limit it is. And a
	stop that could not be looked at on the last poll is looked at again"""
	if not prev or state["status"] != TorrentStatus.PAUSED or state["finished"] is not True:
		return False
	if prev.get("stop_tries"):
		return True
	return prev.get("status") in (TorrentStatus.SEEDING, TorrentStatus.DOWNLOADING) and not prev.get("forced")


def poll_torrents(states, had_before=None):
	"""One pass of the monitor. states holds the last state of every torrent
	seen since the bot started (None on the first poll, which only builds the
	baseline). Torrents that drop out of the list are remembered too, so a
	manager that is restarting and lists them bit by bit never makes them look
	new or freshly completed. While the baseline settles (see monitor_pass)
	had_before is when it was built: a torrent seen for the first time that
	the manager says it had by then joins it silently, unless the bot added
	it. One added since is new, and one that does not say when it was added
	is taken as new too. Returns the updated states"""
	baseline = states is None
	states = {} if baseline else states
	torrents = client.get_torrents()
	# A torrent removed and added again keeps its id but not when it was added:
	# it is a new torrent, with nothing of what the old one was told or given
	added_again = [str(t.id) for t in torrents if was_added_again(states.get(str(t.id)), t)]
	for torrent_id in added_again:
		del states[torrent_id]
	if added_again:
		tracker_limits.unmark(added_again)
		for torrent in torrents:
			if str(torrent.id) in added_again:
				forget_replaces_before(torrent)
	new_ids = [str(t.id) for t in torrents if str(t.id) not in states]
	external = set()
	late = {}
	absorbed = set()
	added = {str(t.id): added_timestamp(t.added_date) for t in torrents} if had_before else {}
	if new_ids and not baseline:
		watch = (bot_settings.get("notify_external_added") or (auto_rename_enabled() and bot_settings.get("auto_rename_external"))
				or auto_move_series_enabled(external=True))
		# Asked before taking the lock: where it means asking the manager
		# (Download Station), an add must not wait behind a slow NAS
		add_keys_of = {torrent_id: torrent_add_keys(torrent_id) for torrent_id in new_ids}
		# Waits for any add in progress: the bot registers what it added
		with _bot_adds_lock:
			for torrent_id in new_ids:
				if _bot_added_ids.pop(torrent_id, None) is not None:
					continue
				# Every key it goes by: the others of the same add must not stay behind
				keys = add_keys_of[torrent_id]
				late_add = next((found for found in [pop_late_add(key) for key in keys] if found is not None), None)
				if late_add is None and any(queued_adds.find(key) is not None for key in keys):
					late_add = {}  # Its queued add has what it was for
				if late_add is not None:
					late[torrent_id] = late_add
				elif had_before and 0 < added[torrent_id] < had_before:
					absorbed.add(torrent_id)
				elif watch:
					external.add(torrent_id)
	for torrent in torrents:
		torrent_id = str(torrent.id)
		prev = states.get(torrent_id)
		state = {"finished": torrent_finished(torrent, prev), "error": torrent_error_text(torrent), "status": torrent.status,
				"forced": bool(torrent.forced), "added": added_timestamp(torrent.added_date)}
		if not baseline and torrent_id not in absorbed:
			if torrent_id in late:
				try:
					handle_late_add(torrent.id, late[torrent_id])
				except Exception as e:
					warning(f"Cannot handle the late added torrent {torrent.name}: {e}")
			if torrent_id in external:
				# Inline, so it is told before a completion seen in this same poll.
				# A failure must not stop it from being recorded as seen, or the
				# next poll would handle it again
				try:
					handle_external_torrent(torrent.id)
				except Exception as e:
					warning(f"Cannot handle the externally added torrent {torrent.name}: {e}")
			# A torrent already finished the first time it is seen is a
			# download that completed between two polls, not a leftover:
			# the baseline built on the first poll is what covers restarts
			if state["finished"] is True and (prev is None or prev["finished"] is False):
				try:
					handle_completed(torrent)
				except Exception as e:
					warning(f"Cannot handle the completion of {torrent.name}: {e}")
			if (stopped_by_itself(prev, state) and client.supports_ratio_limit
					and (bot_settings.get("notify_ratio_reached") or auto_remove_ratio_enabled()
						or pending_replaces.replaced_by(torrent_id) is not None)):
				try:
					handle_seeding_stopped(torrent.id)
				except Exception as e:
					# Looked at again on the next polls: the stop is seen only once
					tries = prev.get("stop_tries", 0) + 1
					if tries < STOP_CHECK_TRIES:
						state["stop_tries"] = tries
					warning(f"Cannot handle {torrent.name} stopping seeding: {e}")
			if (state["error"] and (prev is None or state["error"] != prev["error"]) and bot_settings.get("notify_errors")
					and not mover_tells(torrent_id)):
				count_usage("auto_notify_error")
				notify(get_text("NOTIFY_TORRENT_ERROR", html.escape(torrent.name), html.escape(state["error"])))
		states[torrent_id] = state
	if tracker_limits_supported():
		try:
			apply_pending_tracker_limits(torrents)
		except Exception as e:
			warning(f"Cannot apply the limits per tracker: {e}")
	try:
		check_pending_replaces(torrents)
	except Exception as e:
		warning(f"Cannot look at the scheduled replacements: {e}")
	return states


# A manager that has just started (with the bot, or after it) can list only
# part of its torrents at first: for this many polls after the first one the
# baseline keeps taking in what the manager already had, see poll_torrents
BASELINE_SETTLE_POLLS = 10
# The clock of the manager is not the one of the bot: a torrent added up to
# this long before the baseline, by the clock of the manager, counts as new.
# Telling one the manager had for a minute is better than missing a new one
BASELINE_CLOCK_MARGIN = 60


def monitor_pass(monitor):
	"""One pass of torrent_monitor. monitor holds what it carries from pass
	to pass: the states, when the baseline was built and the polls it still
	settles for, whether the connection still has to be told (the bot started
	without the manager), when the mover last ran and whether the wait for
	the manager was logged"""
	before = monitor["states"]
	started = time.time()
	settling = monitor["baseline_at"] is not None and monitor["settle_polls"] > 0
	try:
		monitor["states"] = poll_torrents(before, monitor["baseline_at"] - BASELINE_CLOCK_MARGIN if settling else None)
	except Exception as e:
		# While the manager has never answered every pass fails the same way:
		# once in the log is enough
		if client.connected:
			warning(f"Torrent monitor: {e}")
		elif not monitor["wait_logged"]:
			monitor["wait_logged"] = True
			how_often = "now and then, without insisting" if client.refused else f"every {MONITOR_INTERVAL_SECONDS} s"
			warning(f"Torrent monitor: {e}. Trying again {how_often}")
	else:
		if before is None:
			monitor["baseline_at"] = started
		elif settling:
			monitor["settle_polls"] -= 1
	if monitor["tell_connected"] and client.connected and monitor["states"] is not None:
		monitor["tell_connected"] = False
		debug(f"Connected to {client.version}")
		notify(get_text("CLIENT_CONNECTED", html.escape(client.version)))
		# What was added while it was away goes now, not after the back-off of
		# the queue (only here: a manager that answers this but not an add is
		# busy, and is left alone as the queue decides)
		if len(queued_adds):
			queued_adds.succeeded()
	if not client.connected:
		return
	# The first check of the mover comes one interval after the manager
	# answered, once it had time to be listing all its torrents
	if monitor["last_mover"] is None:
		monitor["last_mover"] = time.monotonic()
	elif time.monotonic() - monitor["last_mover"] >= AUTO_MOVER_INTERVAL_SECONDS:
		monitor["last_mover"] = time.monotonic()
		try:
			auto_mover_tick()
		except Exception as e:
			warning(f"Automatic mover: {e}")


def new_monitor():
	return {"states": None, "baseline_at": None, "settle_polls": BASELINE_SETTLE_POLLS, "tell_connected": not client.connected,
			"last_mover": time.monotonic() if client.connected else None, "wait_logged": False}


def torrent_monitor():
	"""Background loop that detects finished/errored/externally added torrents
	and notifies. The first poll only builds the baseline, so restarting the
	bot never re-notifies torrents that were already there. It is also what
	connects to a manager that was not answering when the bot started"""
	monitor = new_monitor()
	while True:
		monitor_pass(monitor)
		time.sleep(MONITOR_INTERVAL_SECONDS)


def track_polling_heartbeat():
	"""Touches HEARTBEAT_PATH every time Telegram answers a poll. infinity_polling
	swallows every error and retries forever, so a bot that serves nobody (no
	network, or a 409 because another instance uses the same token) keeps the
	process alive; the Docker HEALTHCHECK looks at how old this file is instead"""
	get_updates = bot.get_updates
	def get_updates_with_heartbeat(*args, **kwargs):
		updates = get_updates(*args, **kwargs)
		try:
			with open(HEARTBEAT_PATH, "a"):
				os.utime(HEARTBEAT_PATH)
		except OSError as e:
			warning(f"Cannot update heartbeat file {HEARTBEAT_PATH}: {e}")
		return updates
	bot.get_updates = get_updates_with_heartbeat


if __name__ == "__main__":
	if client.connected:
		debug(f"torrent-controller-bot {VERSION} started. Connected to {client.version}")
	else:
		debug(f"torrent-controller-bot {VERSION} started. Waiting for the torrent client to answer")
	send_startup_message()
	mover_close_lost_notice()
	threading.Thread(target=torrent_monitor, daemon=True).start()
	threading.Thread(target=add_queue_worker, daemon=True).start()
	if TELEMETRY_DEBUG:
		warning(f"TELEMETRY_DEBUG is on: statistics go to {TELEMETRY_ENDPOINT} a minute after every start")
	telemetry_client.start()
	try:
		commands = [
			telebot.types.BotCommand("/start", get_text("MENU_START")),
			telebot.types.BotCommand("/list", get_text("MENU_LIST")),
			telebot.types.BotCommand("/find", get_text("MENU_FIND")),
			telebot.types.BotCommand("/add", get_text("MENU_ADD")),
			telebot.types.BotCommand("/settings", get_text("MENU_SETTINGS")),
		]
		if client.supports_alt_speed:
			commands.append(telebot.types.BotCommand(turtle_command(), get_text("MENU_TURTLE")))
		commands += [
			telebot.types.BotCommand("/version", get_text("MENU_VERSION")),
			telebot.types.BotCommand("/help", get_text("MENU_HELP")),
			telebot.types.BotCommand("/donate", get_text("MENU_DONATE")),
			telebot.types.BotCommand("/donors", get_text("MENU_DONORS")),
		]
		bot.set_my_commands(commands)
	except Exception as e:
		warning(f"Cannot set bot commands: {e}")
	track_polling_heartbeat()
	bot.infinity_polling(timeout=60)
