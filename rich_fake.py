"""Rich messages for the fake Telegram of the tests.

The bot sends its screens as rich messages, with the buttons inside. install()
goes over the fakes a test already has: each rich message is read back as
Telegram would, compared with the screen it was made from, and handed to those
fakes as the plain one (text and keyboard), which is what the tests look at."""

import html
import re

from telebot.apihelper import ApiTelegramException

PROBLEMS = []  # What Telegram would refuse, or show different from the screen
PAINTED = [0]  # Rich messages taken
REFUSE = [None]  # The answer of Telegram to every rich message, None to take them

_ROW = re.compile(r"<tg-button-row>(.*?)</tg-button-row>")
_BUTTON = re.compile(r'<tg-button type="callback_data"(?: style="(\w+)")? data="([^"]*)">([^<]*)</tg-button>')
_BLOCK = re.compile(r"<p>(.*?)</p>|(<pre>.*?</pre>)", re.DOTALL)
_KNOWN_TAGS = {"b", "i", "u", "s", "code", "a", "pre"}


def refusal(description, code=400):
	return ApiTelegramException("sendRichMessage", None, {"error_code": code, "description": description})


def _unbalanced(text):
	stack = []
	for closing, tag in re.findall(r"<(/?)([a-z]+)[^>]*>", text):
		if tag == "br":
			continue
		if tag not in _KNOWN_TAGS:
			return True
		if not closing:
			stack.append(tag)
		elif not stack or stack.pop() != tag:
			return True
	return bool(stack)


def label(button):
	"""What a button says, with the green of the ones chosen or on as a mark"""
	return f"✅ {button.text}" if button.style == "success" else button.text


def _words(text):
	"""The text of a screen however its blank lines are written"""
	return re.sub(r"\n{2,}", "\n\n", text).strip("\n")


def read(content):
	"""(text, rows of (text, data, style)) of the HTML of a rich message"""
	rows = [[(html.unescape(text), html.unescape(data), style or None) for style, data, text in _BUTTON.findall(row)]
			for row in _ROW.findall(content)]
	blocks = [paragraph.replace("<br>", "\n") if paragraph else pre for paragraph, pre in _BLOCK.findall(_ROW.sub("", content))]
	return "\n\n".join(blocks), rows


def verify(module, content, text, markup):
	def problem(what):
		PROBLEMS.append(f"{what}: {text[:80]!r}")

	shown, rows = read(content)
	body = _ROW.sub("", content)
	if _BLOCK.sub("", body):
		problem(f"text out of any block ({_BLOCK.sub('', body)[:60]!r})")
	for paragraph, _pre in _BLOCK.findall(body):
		if "\n" in paragraph:
			problem("a line break that is lost")
		if _unbalanced(paragraph):
			problem(f"tags that do not match in a paragraph ({paragraph[:80]!r})")
	if re.sub(r"\s+", " ", shown).strip() != re.sub(r"\s+", " ", _words(text)).strip():
		problem(f"another text ({shown[:80]!r})")
	if any(_BUTTON.sub("", row) for row in _ROW.findall(content)):
		problem("something that is no button in a row")
	if [button for row in rows for button in row] != [(b.text, b.callback_data, b.style) for row in markup.keyboard for b in row]:
		problem("other buttons")
	if not all(1 <= len(row) <= 8 for row in rows):
		problem("a row with no buttons or too many")
	for row in rows:
		room = ((module.ROW_WIDTH - module.BUTTON_GAP * (len(row) - 1)) / len(row) - module.BUTTON_PADDING) / module.LETTER_WIDTH
		if len(row) > 1 and max(module.label_width(label) for label, _, _ in row) > room:
			problem(f"a row whose texts are cut ({[label for label, _, _ in row]})")
	if len(content) > 32768 or len(rows) + len(_BLOCK.findall(body)) > 500:
		problem("too long")


def install(module):
	build = module.rich_message
	plain_edit = module.bot.edit_message_text
	sources = {}

	def rich_message(text, markup):
		message = build(text, markup)
		sources[id(message)] = (message, text, markup)
		return message

	def take(message):
		if REFUSE[0]:
			raise REFUSE[0]
		_, text, markup = sources.pop(id(message))
		verify(module, message.html, text, markup)
		PAINTED[0] += 1
		return text, markup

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
