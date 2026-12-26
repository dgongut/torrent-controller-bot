"""Checks of the markup of the texts. Run with: python3 test_rich_text.py"""

import json
import os
import re
import sys

REPO = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, REPO)

import rich_fake
import rich_text

FAILED = []
CHECKS = [0]


def check(description, actual, expected):
	CHECKS[0] += 1
	if actual != expected:
		FAILED.append(f"{description}\n  expected: {expected!r}\n  actual:   {actual!r}")


NAMES = rich_text.table([["🧲 Name", "<b>A &amp; B</b>"], ["💾 Size", "3GiB"]])
PERIODS = rich_text.table([["🔽", "1GiB", "2TiB"], ["⚖️", "", "1,5"]], header=["", "Session", "Total"])

# In a rich message a line break is nothing, and a block stands on its own
check("lines and paragraphs", rich_text.to_rich("a\nb\n\nc"), "<p>a<br>b</p><p>c</p>")
check("a blank line inside a tag does not cut it in two", rich_text.to_rich("a\n\n<b>b\n\n<code>c\n\n\nd</code></b> e\n\nf"), "<p>a</p><p><b>b<br><br><code>c<br><br>d</code></b> e</p><p>f</p>")
check("a title and what follows it", rich_text.to_rich("<h3>T</h3>\na"), "<h3>T</h3><p>a</p>")
check("a list keeps the breaks inside its items only", rich_text.to_rich(rich_text.bullets(["a\nb", "c"])), "<ul><li>a<br>b</li><li>c</li></ul>")
check("a break before a tag that is not of the list is kept", rich_text.to_rich("<ul>\n<li>a\n<i>b</i></li>\n</ul>"), "<ul><li>a<br><i>b</i></li></ul>")
check("a table has the looks of all", rich_text.to_rich(NAMES).startswith(f"<table {rich_text.TABLE_STYLE}><tr><td>"), True)
check("what is in <pre> is left as it is", rich_text.to_rich("x\n\n<pre>{\n\n1}</pre>"), "<p>x</p><pre>{\n\n1}</pre>")
check("what is folded is read too", rich_text.to_rich(rich_text.folded("S", "a\n\n" + rich_text.bullets(["b"]))), "<details><summary>S</summary><p>a</p><ul><li>b</li></ul></details>")

# A plain message has none of it, and still says the same
check("a title is bold, once", rich_text.to_plain("<h4>🔁 T <b>x</b></h4>\na"), "<b>🔁 T x</b>\na")
check("a list has its marks", rich_text.to_plain("a:\n" + rich_text.bullets(["b\nc", "d"]) + "\ne"), "a:\n• b\n   c\n• d\ne")
check("and its numbers", rich_text.to_plain(rich_text.numbered(["b", "c"])), "1. b\n2. c")
check("a table is a line per row", rich_text.to_plain(NAMES), "🧲 Name: <b>A &amp; B</b>\n💾 Size: 3GiB")
check("with a header each value says what it is of", rich_text.to_plain(PERIODS), "🔽: Session 1GiB · Total 2TiB\n⚖️: Total 1,5")
QUOTED = f"<blockquote>q\n{rich_text.table([['Folder', rich_text.copyable('/a')], ['Size', '1']])}\nr</blockquote>"
check("a quote can have a table", rich_text.to_rich(QUOTED), '<blockquote><p>q</p><table striped compact><tr><td>Folder</td><td><code>/a</code> '
	'<tg-button type="copy_text" text="/a">📋</tg-button></td></tr><tr><td>Size</td><td>1</td></tr></table><p>r</p></blockquote>')
check("which is lines in a plain message", rich_text.to_plain(QUOTED), "<blockquote>q\nFolder: <code>/a</code>\nSize: 1\nr</blockquote>")
check("and is read back as it was written", rich_fake.read_back(QUOTED), QUOTED)
check("the footer and the quote", rich_text.to_plain("a\n\n<footer>f</footer>\n\n<blockquote>q</blockquote>"), "a\n\nf\n\n<blockquote>q</blockquote>")
check("what is folded is in sight", rich_text.to_plain("a\n\n" + rich_text.folded("S", rich_text.bullets(["b"]))), "a\n\n<b>S</b>\n• b")
check("blocks with nothing between them are not glued", rich_text.to_plain("a<h4>T</h4>b"), "a\n<b>T</b>\nb")
check("a text without blocks is the same", rich_text.to_plain("<b>a</b>\n\nb"), "<b>a</b>\n\nb")
check("an empty list or table is nothing", (rich_text.bullets([]), rich_text.bullets(iter([])), rich_text.table([])), ("", "", ""))

check("only what a plain message cannot show asks for a rich one", [rich_text.has_blocks(text) for text in ("<b>a</b> <code>b</code>", "<h3>a</h3>", NAMES, "<footer>a</footer>")], [False, True, True, True])

# What Telegram hands over is the text that was sent, whatever it had
text = "\n\n".join(["<h3>T &amp; <code>x</code></h3>", "a\n<b>b</b>", NAMES, PERIODS, rich_text.bullets(["c\nd"]), rich_text.numbered(["e", "f"]),
					"<blockquote>g\nh</blockquote>", rich_text.folded("S", "i"), "<footer>j " + rich_text.moment(1766659200, "12:00") + " " + rich_text.moment(1766659200, "x", lasting=True) + "</footer>", "<pre>k\n l</pre>"])
check("a text comes back as it went", rich_fake.read_back(text), text)

check("a link Telegram found by itself in a name is still the name", rich_text.inline_html(
	["🌐 ", {"type": "url", "url": "http://tracker.org/", "text": {"type": "bold", "text": "tracker.org"}}]), "🌐 <b>tracker.org</b>")
check("a button in a text is what it says once it is gone", (rich_fake.read_back(rich_text.table([["🌱 " + rich_text.button("a < b", "x|1"), "1%"]])), rich_text.to_plain(rich_text.button("a < b", "x|1"))),
	("<table>\n<tr><td>🌱 a &lt; b</td><td>1%</td></tr>\n</table>", "a &lt; b"))
path = rich_text.copyable("/a & b/Grey's")
check("a path in a cell has a button that copies it as it is", rich_text.to_rich(path),
	'<p><code>/a &amp; b/Grey&#x27;s</code> <tg-button type="copy_text" text="/a &amp; b/Grey&#x27;s">📋</tg-button></p>')
check("which comes back to be made again, for the path there is then", rich_fake.read_back(rich_text.table([["📂", path]])), "<table>\n<tr><td>📂</td><td><code>/a &amp; b/Grey's</code> <copy/></td></tr>\n</table>")
check("and is not in a plain message", rich_text.to_plain(path), "<code>/a &amp; b/Grey&#x27;s</code>")
check("one too long for a button is left without it, and so is an empty one", ["tg-button" in rich_text.to_rich(rich_text.copyable(path)) for path in ("/" * 256, "/" * 257, "/" + "😀" * 128, "")], [True, False, False, False])
check("and what it sends is known", rich_text.button_data("a" + rich_text.button("b", 'x|"&') + rich_text.button("c", "y")), {'x|"&', "y"})
check("one of the bot keeps its address", rich_text.inline_html({"type": "url", "url": "https://e.org/", "text": "here"}), '<a href="https://e.org/">here</a>')

# Every text of the bot, in both languages, on its own
for language in ("es", "en"):
	with open(os.path.join(REPO, "locale", f"{language}.json"), encoding="utf-8") as file:
		for key, value in json.load(file).items():
			if value.startswith("<tr>"):
				value = f"<table>\n{value}\n</table>"
			check(f"[{language}] {key} is something Telegram takes", rich_fake.parse(rich_text.to_rich(value))[1], [])
			check(f"[{language}] {key} still is with a value that has a blank line", rich_fake.parse(rich_text.to_rich(re.sub(r"\$\d", "x\n\ny", value)))[1], [])
			check(f"[{language}] {key} has no tag a plain message does not take",
				set(re.findall(r"</?([a-z][a-z0-9]*)", rich_text.to_plain(value))) - {"b", "i", "u", "s", "code", "a", "pre", "blockquote"}, set())
check("a plain message takes a moment too", rich_text.to_plain("<footer>" + rich_text.moment(1766659200, "12:00") + "</footer>"), '<tg-time unix="1766659200" format="r">12:00</tg-time>')

if FAILED:
	print(f"{len(FAILED)} FAILED of {CHECKS[0]} checks:")
	print("\n\n".join(FAILED))
	sys.exit(1)
print(f"ALL TESTS OK ({CHECKS[0]} checks)")
