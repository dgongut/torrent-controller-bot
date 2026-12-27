"""Rich messages for the fake Telegram of the tests.

The bot sends its screens as rich messages, with the buttons inside. install()
goes over the fakes a test already has: each rich message is read as Telegram
would, compared with the screen it was made from, and handed to those fakes as
the text and the keyboard of that screen, which is what the tests look at."""

import html
import re
from html.parser import HTMLParser

from telebot.apihelper import ApiTelegramException

import rich_text

PROBLEMS = []  # What Telegram would refuse, or show different from the screen
PAINTED = [0]  # Rich messages taken
REFUSE = [None]  # The answer of Telegram to every rich message, None to take them


class Rich(str):
	"""The text of a rich message, for the fakes that look at how long one is"""


_INLINE = {"b": "bold", "i": "italic", "u": "underline", "s": "strikethrough", "code": "code", "a": "url", "tg-time": "date_time"}
_TEXT_BLOCKS = {"p": "paragraph", "pre": "pre", "footer": "footer"} | {f"h{size}": "heading" for size in range(1, 7)}
# What each tag that holds others takes, straight inside
_HOLDS = {"ul": {"li"}, "ol": {"li"}, "table": {"tr"}, "tr": {"td", "th"}, "tg-button-row": {"tg-button"}}
_INSIDE = re.compile(r"</?tg-button\b[^>]*>")
_BLOCKS = set(_TEXT_BLOCKS) | {"ul", "ol", "table", "blockquote", "details", "tg-button-row", "hr"}
_ATTRIBUTES = {"a": {"href"}, "tg-time": {"unix", "format"}, "table": {"striped", "compact"}, "td": {"align"}, "th": {"align"}, "details": {"open"},
			"tg-button": {"type", "style", "data", "text"}}


def refusal(description, code=400):
	return ApiTelegramException("sendRichMessage", None, {"error_code": code, "description": description})


def label(button):
	"""What a button says, with the green of the ones chosen or on as a mark"""
	return f"✅ {button.text}" if button.style == "success" else button.text


class _Tree(HTMLParser):
	"""The tags of a message as (tag, attributes, children), text as it is"""

	def __init__(self, content):
		super().__init__(convert_charrefs=True)
		self.root = ("", {}, [])
		self.open = [self.root]
		self.problems = []
		self.feed(content)
		self.close()
		if len(self.open) > 1:
			self.problems.append(f"<{self.open[-1][0]}> is not closed")

	def handle_starttag(self, tag, attrs):
		if set(dict(attrs)) - _ATTRIBUTES.get(tag, set()):
			self.problems.append(f"<{tag}> with {dict(attrs)}")
		node = (tag, dict(attrs), [])
		self.open[-1][2].append(node)
		if tag not in ("br", "hr"):
			self.open.append(node)

	def handle_startendtag(self, tag, attrs):
		self.handle_starttag(tag, attrs)

	def handle_endtag(self, tag):
		if len(self.open) > 1 and self.open[-1][0] == tag:
			self.open.pop()
		else:
			self.problems.append(f"</{tag}> closes nothing")

	def handle_data(self, data):
		self.open[-1][2].append(data)


def parse(content):
	"""(blocks, problems) of the HTML of a rich message: the blocks as Telegram
	hands them over (checked against the real one on 2026-12-25)"""
	tree = _Tree(content)
	problems = tree.problems

	def inline(children, where, verbatim=False):
		parts = []
		for child in children:
			if isinstance(child, str):
				if "\n" in child and not verbatim:
					problems.append(f"a line break that is lost in <{where}>: {child[:60]!r}")
				parts.append(child)
			elif child[0] == "br":
				parts.append("\n")
			elif child[0] == "tg-button" and child[1].get("type") == "copy_text":
				if not 0 < len(child[1]["text"]) <= 256:
					problems.append(f"a text to copy that is too long: {child[1]['text'][:60]!r}")
				parts.append({"type": "button", "button": {"text": "".join(inline(child[2], "tg-button")), "copy_text": {"text": child[1]["text"]}}})
			elif child[0] == "tg-button" and child[1].get("type") == "disabled":
				problems.append("a button in the text that does nothing")
			elif child[0] == "tg-button":
				parts.append({"type": "button", "button": {"text": "".join(inline(child[2], "tg-button")), "callback_data": child[1].get("data"),
							"style": child[1].get("style")}})
			elif child[0] in _INLINE:
				part = {"type": _INLINE[child[0]], "text": inline(child[2], where, verbatim)}
				if child[0] == "a":
					part["url"] = child[1].get("href")
				if child[0] == "tg-time":
					part |= {"unix_time": int(child[1]["unix"]), "date_time_format": child[1].get("format", "")}
				parts.append(part)
			else:
				problems.append(f"<{child[0]}> inside <{where}>")
		return parts

	def held(node):
		"""The children of a list, a table or a row, and nothing else"""
		for child in node[2]:
			if isinstance(child, str) or child[0] not in _HOLDS[node[0]]:
				problems.append(f"{child if isinstance(child, str) else child[0]!r} straight inside <{node[0]}>")
			else:
				yield child

	def flow(children, where):
		"""Blocks, or loose text, which Telegram takes as a paragraph"""
		if any(not isinstance(child, str) and child[0] in _BLOCKS for child in children):
			return blocks_of(children, where)
		return [{"type": "paragraph", "text": inline(children, where)}]

	def blocks_of(children, where):
		blocks = []
		for child in children:
			if isinstance(child, str) or child[0] not in _BLOCKS:
				problems.append(f"text out of any block in <{where}>: {str(child)[:60]!r}")
				continue
			tag, attributes, inside = child
			if tag in _TEXT_BLOCKS:
				block = {"type": _TEXT_BLOCKS[tag], "text": inline(inside, tag, verbatim=tag == "pre")}
				blocks.append(block | ({"size": int(tag[1])} if block["type"] == "heading" else {}))
			elif tag == "hr":
				blocks.append({"type": "divider"})
			elif tag in ("ul", "ol"):
				number = {"type": "1"} if tag == "ol" else {}
				blocks.append({"type": "list", "items": [{"blocks": flow(item[2], "li")} | number for item in held(child)]})
			elif tag == "table":
				blocks.append({"type": "table", "cells": [[
					{"text": inline(cell[2], cell[0]), "align": cell[1].get("align", "center" if cell[0] == "th" else "left")}
					| ({"is_header": True} if cell[0] == "th" else {}) for cell in held(row)] for row in held(child)]})
			elif tag == "blockquote":
				blocks.append({"type": "blockquote", "blocks": flow(inside, tag)})
			elif tag == "details":
				if not inside or isinstance(inside[0], str) or inside[0][0] != "summary":
					problems.append("<details> without its <summary>")
					continue
				blocks.append({"type": "details", "summary": inline(inside[0][2], "summary"), "blocks": blocks_of(inside[1:], tag)}
							| ({"is_open": True} if "open" in attributes else {}))
			else:
				# A disabled one is told by what it would have sent: nothing
				blocks.append({"type": "buttons", "buttons": [{"text": "".join(inline(button[2], "tg-button")),
								"callback_data": "noop" if button[1].get("type") == "disabled" else button[1].get("data"),
								"style": button[1].get("style")} for button in held(child)]})
		return blocks

	return blocks_of(tree.root[2], "message"), problems


def read(content):
	"""(text, rows of (text, data, style)) of the HTML of a rich message"""
	blocks, _problems = parse(content)
	return rich_text.from_blocks(blocks), [[(b["text"], b["callback_data"], b["style"]) for b in block["buttons"]] for block in blocks if block["type"] == "buttons"]


def read_back(text):
	"""A text sent in a rich message as the bot gets it when a button of that
	message is pressed"""
	return rich_text.from_blocks(parse(rich_text.to_rich(text))[0])


def table_row(*cells):
	"""A row of a table of a screen, to look for it in its text"""
	return "<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>"


def _buttons_inside(found):
	"""The buttons that are in the text of a message, in order"""
	if isinstance(found, dict):
		if found.get("type") == "button":
			if "callback_data" in found["button"]:
				yield found["button"]
		elif found.get("type") != "buttons":
			for value in found.values():
				yield from _buttons_inside(value)
	elif isinstance(found, list):
		for value in found:
			yield from _buttons_inside(value)


def _same(text):
	"""A text however its tags are laid out in lines and its quotes written,
	without the buttons it has between two blocks"""
	text = re.sub(r"<tg-button-row>.*?</tg-button-row>", "", text)
	return re.sub(r"\s+", " ", re.sub(r"\s*(</?(?:h\d|ul|ol|li|table|tr|td|th|details|summary|blockquote|pre|footer)\b[^>]*>|<hr/>)\s*", r" \1 ", html.unescape(_INSIDE.sub("", text.replace(" <copy/>", ""))))).strip()


def _count(blocks):
	"""The blocks Telegram counts: the nested ones, the items and the rows too"""
	return sum(1 + _count(block.get("blocks") or []) + len(block.get("cells") or [])
			+ sum(1 + _count(item["blocks"]) for item in block.get("items") or []) for block in blocks)


def verify(module, content, text, markup):
	def problem(what):
		PROBLEMS.append(f"{what}: {text[:80]!r}")

	blocks, problems = parse(content)
	for found in problems:
		problem(found)
	shown, rows = read(content)
	if _same(shown) != _same(text):
		problem(f"another text ({shown[:80]!r})")
	for tables in (block["cells"] for block in blocks if block["type"] == "table"):
		if len({len(row) for row in tables}) != 1:
			problem("a table whose rows are not as long")
	if re.search(r"<[^>]*>", re.sub(r"</?(?:b|i|u|s|code|a|pre|blockquote|tg-time)\b[^>]*>", "", rich_text.to_plain(text))):
		problem("a tag that a plain message does not take")
	inside = [button["callback_data"] for button in _buttons_inside(blocks)]
	keyboard = [b for row in (markup.keyboard if markup else []) for b in row]
	if [button for row in rows for button in row] != [(b.text, b.callback_data, b.style) for b in keyboard if b.callback_data not in inside]:
		problem("other buttons")
	if inside != [b.callback_data for b in keyboard if b.callback_data in inside]:
		problem("a button in the text that a plain message would not have")
	if not all(1 <= len(row) <= 8 for row in rows):
		problem("a row with no buttons or too many")
	for row in rows:
		room = ((module.ROW_WIDTH - module.BUTTON_GAP * (len(row) - 1)) / len(row) - module.BUTTON_PADDING) / module.LETTER_WIDTH
		if len(row) > 1 and max(module.label_width(label) for label, _, _ in row) > room:
			problem(f"a row whose texts are cut ({[label for label, _, _ in row]})")
	if len(content) > 32768 or _count(blocks) > 500:
		problem("too long")


def install(module):
	build = module.rich_message
	plain_edit = module.bot.edit_message_text
	sources = {}

	def rich_message(text, markup=None):
		message = build(text, markup)
		sources[id(message)] = (message, text, markup)
		return message

	def take(message):
		if REFUSE[0]:
			raise REFUSE[0]
		_, text, markup = sources.pop(id(message))
		verify(module, message.html, text, markup)
		PAINTED[0] += 1
		return Rich(text), markup

	def edit_message_text(text=None, chat_id=None, message_id=None, rich_message=None, **kwargs):
		if rich_message is not None:
			text, kwargs["reply_markup"] = take(rich_message)
		return plain_edit(text, chat_id, message_id, **kwargs)

	def send_rich_message(chat_id, message, **kwargs):
		text, markup = take(message)
		return module.bot.send_message(chat_id, text, reply_markup=markup, **kwargs)

	module.rich_message = rich_message
	module.bot.edit_message_text = edit_message_text
	module.bot.send_rich_message = send_rich_message
