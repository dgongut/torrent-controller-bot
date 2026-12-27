"""
The markup of the texts of the bot, apart from it so it can be tested alone.

Every text is written once, with the tags Telegram only has in rich messages:
<h3> the title of a screen, <h4> the one of a section or a notice, <ul> and
<ol> lists, <table>, <details> what is folded, <footer> the small print, and
<blockquote> what is set apart (a question inside a notice), which can have a
table. Around them, a line break is a line break and a blank line starts a
paragraph.

- to_rich gives the HTML of a rich message, where a line break is nothing
- to_plain gives the same text for a plain message, which has none of those
  tags: the titles are bold, the rows of a table lines
- from_blocks gives back the text of a rich message Telegram hands over

What goes inside the tags is HTML already: names are escaped by the caller.
"""

import html
import re

# The looks of every table, in one place
TABLE_STYLE = "striped compact"

_BLOCK = re.compile(r"<(h[1-6]|ul|ol|table|blockquote|details|pre|footer|tg-button-row)\b[^>]*>(.*?)</\1>|<hr/>", re.DOTALL)
_DETAILS = re.compile(r"<details( open)?>\s*<summary>(.*?)</summary>(.*)</details>", re.DOTALL)
_ITEM = re.compile(r"<li>(.*?)</li>", re.DOTALL)
_ROW = re.compile(r"<tr>(.*?)</tr>", re.DOTALL)
_CELL = re.compile(r"<(th|td)\b([^>]*)>(.*?)</\1>", re.DOTALL)
_COPYABLE = re.compile(r"<code>([^<]*)</code> <copy/>")
_COPY_MAX = 256  # What Telegram lets a button copy
_BUTTON_DATA = re.compile(r'<tg-button\b[^>]*\bdata="([^"]*)"')
_BUTTON_TAG = re.compile(r"</?tg-button\b[^>]*>")
_BUTTON_ROW = re.compile(r"<tg-button-row>.*?</tg-button-row>\n?", re.DOTALL)
# The line breaks between the tags of a list or a table, which are not text
_LAYOUT_BREAK = re.compile(r"\s*\n\s*(?=</?(?:ul|ol|li|table|tr|td|th)\b)|(?<=<ul>)\n|(?<=<ol>)\n|(?<=<table>)\n|(?<=<tr>)\n")


# ---------------------------------------------------------------------------
# WRITING
# ---------------------------------------------------------------------------

def bullets(items):
	return _list("ul", items)


def numbered(items):
	return _list("ol", items)


def _list(tag, items):
	# One item per line, so a text that has to be cut is cut between two
	lines = [f"<li>{item}</li>" for item in items]
	return "\n".join([f"<{tag}>", *lines, f"</{tag}>"]) if lines else ""


def table(rows, header=None, figures=False):
	"""A table: the first cell of a row says what it is. With a header, or
	with figures, the other columns are numbers to compare, on the right"""
	align = ' align="right"' if header or figures else ""
	lines = ["<table>"]
	if header:
		lines.append("<tr>" + "".join(f"<th{align if index else ''}>{cell}</th>" for index, cell in enumerate(header)) + "</tr>")
	for row in rows:
		lines.append("<tr>" + "".join(f"<td{align if index else ''}>{cell}</td>" for index, cell in enumerate(row)) + "</tr>")
	return "\n".join(lines + ["</table>"]) if rows else ""


def folded(summary, body):
	return f"<details><summary>{summary}</summary>\n{body}\n</details>"


def copyable(path):
	"""A path in a cell, with a button to copy it: there a tap on it does not"""
	return f"<code>{html.escape(path)}</code> <copy/>"


def button(text, data):
	"""A button in the middle of a text or in a cell, which looks like a link
	and breaks in lines like the rest. The same button has to be in the keyboard
	of the message, for a plain one: see button_data"""
	return f'<tg-button type="callback_data" style="link" data="{html.escape(data)}">{html.escape(text)}</tg-button>'


def button_row(text, data, style=None):
	"""A button of its own between two blocks of the text, as over a table. A
	plain message only has the one of its keyboard, which has to be there too"""
	style = f' style="{style}"' if style else ""
	return f'<tg-button-row><tg-button type="callback_data"{style} data="{html.escape(data)}">{html.escape(text)}</tg-button></tg-button-row>'


def button_data(text):
	"""What the buttons that are in a text send"""
	return {html.unescape(data) for data in _BUTTON_DATA.findall(text)}


def moment(timestamp, text, lasting=False):
	"""A moment the app of each user counts by itself ("5 minutes ago", "in 3
	days"), and shows whole when it is tapped. A plain message takes it too.
	lasting is the date and time instead, for what is read long after it was
	sent. text is what an app that does not know how to shows"""
	return f'<tg-time unix="{int(timestamp)}" format="{"Dt" if lasting else "r"}">{text}</tg-time>'


# ---------------------------------------------------------------------------
# READING
# ---------------------------------------------------------------------------

def has_blocks(text):
	"""Whether the text has something only a rich message can show"""
	return bool(_BLOCK.search(text))


def without_tags(text):
	return re.sub(r"<[^>]*>", "", text)


def _split(text):
	"""The text in order, as (text between blocks, block match or None)"""
	position = 0
	for match in _BLOCK.finditer(text):
		yield text[position:match.start()], match
		position = match.end()
	yield text[position:], None


def to_rich(text):
	text = _COPYABLE.sub(_copy_button, text)
	parts = []
	for between, block in _split(text):
		parts += [f"<p>{_breaks(paragraph)}</p>" for paragraph in _paragraphs(between.strip("\n"))]
		if block:
			parts.append(_rich_block(block))
	return "".join(parts)


def _copy_button(match):
	path = html.unescape(match.group(1))
	if not 0 < len(path.encode("utf-16-le")) // 2 <= _COPY_MAX:
		return f"<code>{match.group(1)}</code>"
	return f'<code>{match.group(1)}</code> <tg-button type="copy_text" text="{html.escape(path)}">📋</tg-button>'


def _paragraphs(text):
	"""The text cut at its blank lines, but for the ones inside a tag: the
	error of a manager can have them, and half a tag in each paragraph is
	something Telegram does not take"""
	paragraphs, pending = [], ""
	for piece in re.split(r"\n{2,}", text):
		pending = f"{pending}\n\n{piece}" if pending else piece
		if len(re.findall(r"<[a-z]", pending)) == pending.count("</"):
			paragraphs.append(pending)
			pending = ""
	return [paragraph for paragraph in paragraphs + [pending] if paragraph]


def _breaks(text):
	return text.replace("\n", "<br>")


def _rich_block(match):
	block, tag = match.group(0), match.group(1)
	if tag in (None, "pre", "tg-button-row"):
		return block
	if tag == "details":
		is_open, summary, body = _DETAILS.fullmatch(block).groups()
		return f"<details{is_open or ''}><summary>{summary}</summary>{to_rich(body)}</details>"
	if tag == "blockquote" and has_blocks(match.group(2)):
		return f"<blockquote>{to_rich(match.group(2))}</blockquote>"
	if tag in ("ul", "ol", "table"):
		block = _LAYOUT_BREAK.sub("", block)
	if tag == "table":
		block = block.replace("<table>", f"<table {TABLE_STYLE}>", 1)
	return _breaks(block)


def to_plain(text):
	text = _BUTTON_TAG.sub("", _BUTTON_ROW.sub("", text.replace(" <copy/>", "")))
	plain = ""
	for between, block in _split(text):
		if plain and between and not plain.endswith("\n") and not between.startswith("\n"):
			plain += "\n"
		plain += between
		shown = _plain_block(block) if block else ""
		if shown:
			if plain and not plain.endswith("\n"):
				plain += "\n"
			plain += shown
	return re.sub(r"\n{3,}", "\n\n", plain).strip("\n")


def _plain_block(match):
	block, tag, inner = match.group(0), match.group(1), match.group(2)
	if tag is None:
		return ""
	if tag == "blockquote":
		return f"<blockquote>{to_plain(inner)}</blockquote>"
	if tag == "pre":
		return block
	if tag == "footer":
		return inner
	if tag == "details":
		_is_open, summary, body = _DETAILS.fullmatch(block).groups()
		body = to_plain(body)
		return f"{_bold(summary)}\n{body}"
	if tag in ("ul", "ol"):
		return "\n".join(f"{f'{number}.' if tag == 'ol' else '•'} " + item.replace("\n", "\n   ")
						for number, item in enumerate(_ITEM.findall(inner), 1))
	if tag == "table":
		return _plain_table(inner)
	return _bold(inner)


def _bold(text):
	return "<b>" + re.sub(r"</?b>", "", text) + "</b>"


def _plain_table(inner):
	"""A line per row: what it is and its values, each with the title of its
	column when there is one"""
	header, lines = [], []
	for row in _ROW.findall(inner):
		cells = _CELL.findall(row)
		texts = [text for _tag, _attributes, text in cells]
		if all(tag == "th" for tag, _attributes, _text in cells):
			header = texts
			continue
		values = [f"{title} {value}" if title else value
				for title, value in zip(header[1:] or [""] * len(texts), texts[1:]) if value]
		lines.append(f"{texts[0]}: {' · '.join(values)}" if values else texts[0])
	return "\n".join(lines)


# ---------------------------------------------------------------------------
# WHAT TELEGRAM HANDS OVER
# ---------------------------------------------------------------------------

_INLINE_TAGS = {"bold": "b", "italic": "i", "underline": "u", "strikethrough": "s", "code": "code"}


def inline_html(text):
	"""A RichText as Telegram gives it (a string, a list, or an object with a
	type and more text) as HTML"""
	if isinstance(text, str):
		return html.escape(text, quote=False)
	if isinstance(text, list):
		return "".join(inline_html(part) for part in text)
	if text.get("type") == "button" and text["button"].get("copy_text"):
		return "<copy/>"  # Made again from the path it is next to, which can be another by then
	if text.get("type") == "button":
		return inline_html(text["button"].get("text") or "")  # What it said: it is no button any more
	inner = inline_html(text.get("text") or "")
	if text.get("type") in _INLINE_TAGS:
		tag = _INLINE_TAGS[text["type"]]
		return f"<{tag}>{inner}</{tag}>"
	if text.get("type") == "date_time" and text.get("unix_time"):
		return f'<tg-time unix="{text["unix_time"]}" format="{html.escape(text.get("date_time_format") or "")}">{inner}</tg-time>'
	# A link Telegram found by itself (its text is the address) needs no tag
	if text.get("type") == "url" and text.get("url") and _address(text["url"]) != _address(html.unescape(without_tags(inner))):
		return f'<a href="{html.escape(text["url"])}">{inner}</a>'
	return inner


def _address(url):
	return re.sub(r"^https?://|/$", "", url.lower())


def from_blocks(blocks):
	"""The text of the blocks of a rich message, without its buttons"""
	return "\n\n".join(part for part in map(_from_block, blocks) if part)


def _from_block(block):
	kind = block.get("type")
	if kind == "divider":
		return "<hr/>"
	if kind == "list":
		items = [_inside(item) for item in block.get("items") or []]
		ordered = any(item.get("type") for item in block.get("items") or [])
		return numbered(items) if ordered else bullets(items)
	if kind == "table":
		return "\n".join(["<table>", *("<tr>" + "".join(map(_from_cell, row)) + "</tr>" for row in block.get("cells") or []), "</table>"])
	if kind in ("blockquote", "expandable_blockquote"):
		return f"<blockquote>{_inside(block)}</blockquote>"
	if kind == "details":
		return (f"<details{' open' if block.get('is_open') else ''}><summary>{inline_html(block.get('summary') or '')}</summary>"
				f"\n{from_blocks(block.get('blocks') or [])}\n</details>")
	text = inline_html(block.get("text") or "")
	if not text:
		return ""
	if kind == "heading":
		return f"<h{block.get('size', 3)}>{text}</h{block.get('size', 3)}>"
	if kind in ("pre", "footer"):
		return f"<{kind}>{text}</{kind}>"
	return text


def _inside(holder):
	"""What a list item or a quote holds: paragraphs only, as the bot writes them"""
	return "\n".join(part for part in map(_from_block, holder.get("blocks") or []) if part)


def _from_cell(cell):
	tag = "th" if cell.get("is_header") else "td"
	align = ' align="right"' if cell.get("align") == "right" else ""
	return f"<{tag}{align}>{inline_html(cell.get('text') or '')}</{tag}>"
