# Torrent-Controller-Bot

[VERSIÓN EN ESPAÑOL](README.md) | **ENGLISH VERSION**

[![](https://badgen.net/badge/icon/github?icon=github&label)](https://github.com/dgongut/torrent-controller-bot)
[![](https://badgen.net/badge/icon/docker?icon=docker&label)](https://hub.docker.com/r/dgongut/torrent-controller-bot)
[![Docker Pulls](https://badgen.net/docker/pulls/dgongut/torrent-controller-bot?icon=docker&label=pulls)](https://hub.docker.com/r/dgongut/torrent-controller-bot/)
[![Docker Stars](https://badgen.net/docker/stars/dgongut/torrent-controller-bot?icon=docker&label=stars)](https://hub.docker.com/r/dgongut/torrent-controller-bot/)
[![Docker Image Size](https://badgen.net/docker/size/dgongut/torrent-controller-bot?icon=docker&label=image%20size)](https://hub.docker.com/r/dgongut/torrent-controller-bot/)
![Github stars](https://badgen.net/github/stars/dgongut/torrent-controller-bot?icon=github&label=stars)
![Github forks](https://badgen.net/github/forks/dgongut/torrent-controller-bot?icon=github&label=forks)
![Github last-commit](https://img.shields.io/github/last-commit/dgongut/torrent-controller-bot)
![Github last-commit](https://badgen.net/github/license/dgongut/torrent-controller-bot)

![Torrent-Controller-Bot](assets/cover-en.png)

Control your torrent client from a single place.

<!-- dockerhub:skip -->
<table>
  <tr>
    <th width="33%">📋 <code>/list</code></th>
    <th width="33%">🧲 A torrent</th>
    <th width="33%">📥 Adding</th>
  </tr>
  <tr>
    <td><img src="assets/list-en.png" alt="List of torrents"></td>
    <td><img src="assets/detail-en.png" alt="The screen of a torrent, with its buttons"></td>
    <td><img src="assets/add-en.png" alt="Choosing where a torrent is downloaded"></td>
  </tr>
</table>
<!-- /dockerhub:skip -->

- ✅ Dashboard with overall status: speeds, free space, data transferred this session and all time, and torrents grouped by state
- ✅ Total size of the torrents in every listing, filter or search
- ✅ Torrent list with filters (downloading, seeding, paused, completed, with errors...) and pagination, sortable by date, name, size, progress, ratio, speed or last activity
- ✅ Search torrents by name or by path
- ✅ Add torrents by sending a `.torrent` file, a magnet link or a URL to a `.torrent` file, choosing the download folder
- ✅ Add queue: when the manager does not answer (busy moving data, restarting...), what you send waits in a queue that survives a restart of the bot and is added on its own as soon as the manager answers
- ✅ Starts even if the torrent client is not answering yet (for example, when the bot starts before it): the startup message says so, and it connects on its own as soon as the client answers and tells you
- ✅ Pause, resume, verify, reannounce to the tracker and delete torrents (with or without their data)
- ✅ Move torrents to another folder with a notice when the move finishes
- ✅ Per torrent limits: up to which ratio each one seeds (the manager's, no limit, 0.5, 1, 2 or any other value) and its download and upload speed, and the manager's own ratio from the settings
- ✅ Limits per tracker: ratio and speed for every torrent of a tracker, the ones it already has and the ones that arrive later (for example, seed forever on private trackers and just a little on public ones), from the settings or from the filter of that tracker
- ✅ Renaming with automatic suggestion for movies and series (`The.Matrix.1999.1080p.mkv` → `The Matrix (1999) - 1080p.mkv`)
- ✅ Renaming the folders and files inside a torrent, one by one or in batch, dragging their subtitles along
- ✅ Choose which files are downloaded and with what priority, one by one or a whole folder at once (for example, only some episodes of a season), seeing how far each file has got
- ✅ Complete series: renames the folder, the season subfolders and the episodes in one go
- ✅ Mass actions over a filter or search: resume, pause, verify, reannounce, delete, move all or set their ratio and speed limits
- ✅ Filter torrents by tracker and tracker info in each torrent's detail
- ✅ qBittorrent categories: filter by them, assign them and pick one when adding a torrent
- ✅ Client settings: turtle mode (and its limits) and upload/download speed limits
- ✅ Notifications for completed downloads, torrent errors, torrents added outside the bot and torrents that stop seeding at their ratio limit, with a button to keep them seeding (can be toggled from the settings)
- ✅ Remove from the manager the torrents that stop seeding at their limit (ratio or seeding time), leaving the downloaded files untouched, with an optional notice (off by default)
- ✅ Automatic download without asking for the folder, which you can choose
- ✅ Automatic rename when adding a torrent, optionally including the subfolders and files it contains and the torrents added outside the bot (can be toggled from the settings)
- ✅ Replace a previous copy: when you add something you already had, it offers to delete the old one (with its data) once the download finishes, or does it on its own. Also by hand from a torrent's screen, and waiting until it has seeded for some days
- ✅ Series folder: a new episode is offered (or sent straight, if you turn it on) to the folder where the previous ones already are, and a new series can get a folder of its own
- ✅ Automatic mover: when the download folder runs out of space, it moves the oldest torrents to another folder with the same layout (for example from an SSD to the disks)
- ✅ Warning if the torrent you add may not fit on the disk
- ✅ Bot settings persist across restarts (`/config` volume)
- ✅ Notification to the administrator when the bot starts
- ✅ Designed for large libraries (tested with more than 10,000 torrents)
- ✅ Multi-arch image (amd64, arm64, armv7…) compatible with Raspberry Pi, NAS and standard servers
- ✅ Language support (Spanish, English)

It currently supports **Transmission**, **qBittorrent**, **Deluge** and **Synology Download Station** as torrent clients. The internal architecture is client-agnostic, so more clients may be added in the future. Their APIs do not all offer the same operations: the detail is in [what the bot can do with each client](#what-the-bot-can-do-with-each-client).

Looking for it on [![](https://badgen.net/badge/icon/docker?icon=docker&label)](https://hub.docker.com/r/dgongut/torrent-controller-bot)?

> [!IMPORTANT]
> The messages have tables, lists and buttons inside, which Telegram added at the end of August 2026: use an up-to-date Telegram app. An older one will not show them properly.

## Create your Telegram bot

Before starting the container you need your own Telegram bot and your user identifier.

1. Open [@BotFather](https://t.me/BotFather) on Telegram and send `/newbot`. Follow the instructions (a name and a username ending in `bot`).

> [!WARNING]
> Do NOT name the bot **TCB** or use a username containing it: Telegram associates it with drug-related terms and may ban the bot automatically. Use a more descriptive name instead, such as `TorrentControllerBot`.

2. BotFather will give you the bot token. Save it: it goes in the `TELEGRAM_TOKEN` variable.
3. To find out your own chat ID (needed for `TELEGRAM_ADMIN`), talk to [@MissRose_bot](https://t.me/MissRose_bot) and send `/id`. It will reply with a number, that is your ID.
4. *(Optional)* If you are going to use the bot inside a group, add it, make it an administrator and get the group chat ID the same way; that value goes in `TELEGRAM_GROUP`.
5. *(Optional)* If you want to set the official icon for the bot, download the high-resolution image [here](https://raw.githubusercontent.com/dgongut/pictures/main/torrent-controller-bot/torrent-controller-bot.png) and send it to [@BotFather](https://t.me/BotFather) using the `/setuserpic` option.

## Available commands

| Command | Description |
|---|---|
| `/start` | Dashboard with the overall status and torrents grouped by state |
| `/list` | Full torrent list with filters and pagination |
| `/find text` | Search torrents by name or by path, ignoring case and accents. Words can come in any order (`/find casa papel` finds `La.Casa.de.Papel`); a path has to appear as is (`/find /ssd/movies` does not find `/media/Movies`) and quoted text as an exact phrase (`/find "the office"`) |
| `/add` | Add a torrent (you can also send a `.torrent` file or a magnet link directly) |
| `/settings` | Client settings: turtle mode, speed limits and ratio |
| `/turtle` `/tortuga` | Turns turtle mode on or off (qBittorrent and Transmission) |
| `/version` | Shows the current version and the client it is connected to |
| `/help` | List of commands |

## Smart renaming

<!-- dockerhub:skip -->
![Renaming a film with the suggestion, and a whole series](assets/rename-en.png)
<!-- /dockerhub:skip -->

When pressing ✏️ Rename on a torrent, the bot tries to generate a clean name suggestion:

- **Movies**: `The.Matrix.1999.1080p.BluRay.x264.mkv` → `The Matrix (1999) - 1080p.mkv`
- **Series**: `Operaciones Especiales Lioness [HDTV 1080p][Cap.103]` → `1x03 - Operaciones Especiales Lioness - 1080p` (supports `Cap.103`, `S01E03`, `T01E03`, `3x05` and `Temporada 1 Capitulo 3` formats, ranges such as `Cap.101_107` or `S01E01E02`, and packs such as `2ª Temporada` or `Temporada Completa 1-5`)
- **No year**: when a movie does not carry one, the suggestion leaves it out (`El Hoyo 2 [WEB-DL 1080p]` → `El Hoyo 2 - 1080p`). Custom templates are untouched: if yours requires `{year}`, it still suggests nothing

If no suggestion can be generated, you can always type the name manually.

### Complete series

On a torrent that is a folder, 🪄 Rename renames everything in one go, with a preview before confirming: the main folder, the season subfolders and the episodes.

```
Mad.Men.2007.COMPLETE.1080p.NF.WEB-DL/                  Mad Men (2007) - 1080p/
├── Mad.Men.2007.S01.NF.WEB-DL.1080P.AV1-Txv2/    →    ├── S1 - Mad Men - 1080p/
│   └── Mad.Men.S01E01.1080p.mkv                        │   └── 1x01 - Mad Men - 1080p.mkv
└── Extras/                                             └── Extras/
```

Subfolders use the season pack template (or the series or movie one when the folder is an episode or a movie with its year) and take from the torrent whatever they lack, so `Season 2` or `S04` get renamed too. Folders that identify nothing, like `Extras` or `Subs`, are left as they are.

### Files inside the torrent

From a torrent's detail, the 🗂️ Files button lets you browse its folders (enter a subfolder, go back up with `📁 ..`) and rename the folder you are in, each file one by one or everything in that folder at once (with a preview before confirming). Files inherit from their season folder and the torrent name whatever they do not carry themselves (title, year and season, never the episode), so a bare episode like `01.mkv` inside `Show.Name.S02.1080p` becomes `2x01 - Show Name - 1080p.mkv`. Subtitles next to a video are renamed along with it so they keep matching, and everything goes through the torrent client, so seeding is preserved.

### Episode title

The `{episode_title}` field picks up the text that follows the episode marker, so `Family.Guy.S01E01.Death.Has.a.Shadow.1080p.mkv` keeps `Death Has a Shadow`. Not every episode carries one, so it is best used inside brackets:

```
{season}x{episode.2} - {title}[ - {episode_title}][.{extension}]
```

### Zero-padding

`{season}` and `{episode}` accept a `.N` suffix that pads the number with zeros up to **N digits in total**, so seasons and episodes line up:

| Template | Season 1, episode 7 |
|---|---|
| `{season}x{episode}` | `1x7` |
| `{season}x{episode.2}` | `1x07` |
| `{season.2}x{episode.2}` | `01x07` |
| `{season.2}x{episode.3}` | `01x007` |

Things to keep in mind:

- The number is **never truncated**: with `{episode.2}`, episode 123 stays `123`.
- Ranges are padded on each side, so `S01-S08` with `{season.2}` gives `01-08`.
- It only works on `{season}` and `{episode}`; on any other field the bot rejects the template.
- `{chapter}` is unaffected: it always keeps its two-digit format (`1x03`, `T2`).

## Replace a previous copy

When you add something you already had (a better copy of the same movie, say), the add message tells you and asks whether to replace it:

<!-- dockerhub:skip -->
![The question when adding a new copy, and the replacement scheduled when it finishes](assets/replace-en.png)
<!-- /dockerhub:skip -->

- 🔁 **Replace the previous one** schedules it. When the download finishes, the bot deletes the old torrent **with its data** and renames the new one to the name it should have (its subfolders and files too, when the automatic rename includes them). Until then it can be called off from the torrent's screen.
- 👌 **Keep both** leaves both torrents as they are, and it is not asked again.
<!-- dockerhub:skip -->
- **With no answer**, the question moves to the completion notice (the add message is left without it), and there it is confirmed before deleting. It also asks only on completion when it could not be known on adding: with a magnet, whose files are not known yet, or with a torrent added outside the bot.
<!-- /dockerhub:skip -->

<!-- dockerhub:skip -->
The old torrent does not have to carry exactly the name the new one would take: if a library renamed the copy (a film called `Origen (2010) - mHD.mkv` next to a `1080p` download, or a series named with the year the library gave it) it is recognised as the same one and offered to replace it. Two series of one title whose years differ by more than two are not paired (another year is another series: `Doctor Who (1963)` is not `Doctor.Who.2005`), though the year a library puts on a season does not count (`Loki S02 (2023)` is `Loki 2021 S02`), and specials (season 0) pair like any other season. That offer **is never made on its own**, not even with the automatic replacement on: it is confirmed with the button. The automatic one stays for the copy that carries exactly the name the new one would take. A copy with a better resolution than the new one is not offered (a `2160p` one next to a `1080p` download; when its name does not say, its video is looked at), nor is one still downloading, nor what only looks alike: another volume or part, a show of another date, the soundtrack or the extras. With the completion notice off it is only asked when adding.
<!-- /dockerhub:skip -->

With **"Replace without asking when the name exists"** (in Settings → Replacement, with the automatic rename) it does it on its own when the download finishes and tells you what it deleted. A torrent sharing files with the new one is never replaced, since deleting its data would delete the new download too. Nor does anything get replaced by a download with files left out (even if you leave them out after saying yes), or with fewer videos than the old torrent: it is not a whole copy of what would be deleted. And the confirmation deletes exactly what it lists, even if another torrent with that name turns up meanwhile.

<!-- dockerhub:skip -->
### Switching it off

If you do not want the bot to replace anything, switch **"Allow replacing"** off in **Settings → 🔁 Replacement**. Off, no replacement is offered or done (not without asking either), and the 🔁 **Replace another** button is not on the torrent screens. What was already scheduled is neither lost nor done: it stays on hold, can be cancelled, and goes on when it is switched back on.

### Turning only the suggestions off

If you would rather not have replacements offered to you, turn **"Suggest replacements"** off in **Settings → 🔁 Replacement**. It is not asked when adding nor on completion, but 🔁 **Replace another** is still on the torrent screens, and so is the automatic one if you have it on.

### Minimum seeding time

Many private trackers ask for a minimum seeding time. In **Settings → 🔁 Replacement** you can pick those days (3, 7, 14 or the ones you type; there is no minimum by default). With a minimum, if the previous torrent has not seeded for that long yet the replacement is not done on the spot: it is **scheduled**, and the bot does it on its own when the time comes and tells you.

While it waits, the screen of both torrents says so (`🔁 Will replace: … (in 5 days)` on the new one, `🔁 Will be replaced by: …` on the previous one) and has the ↩️ **Cancel replacement** button. Settings → Replacement lists every scheduled one together, with how long each has left and a button to cancel it.

- What counts is the time the torrent has been **seeding**, as the manager reports it, not the days since it was downloaded. While it is paused that time does not go by, and its screen says so. qBittorrent only updates that figure when something happens to the torrent (an announce to its tracker, a peer), so there the replacement can come a few minutes after it is due.
- If the manager has already stopped it at its ratio or time limit (or, on Download Station, the task is finished), it will not seed any longer and is replaced without waiting.
- The minimum is the one set at each moment: changing it also changes the wait of the replacements already scheduled (the settings tell you how many there are).
- With "Remove from the manager at its limit" on, a torrent that is waiting to replace another is not removed when it reaches its limit: it is removed after replacing it.
- If either torrent leaves the manager before its time, the replacement is cancelled without deleting anything and you are told; when it is the previous one that leaves, the new one takes the name it was meant to have if it is now free.
- While the new torrent is in error or the previous one is being checked, the replacement waits.
- They can be **chained**: if A replaces B and B replaces C, each one is done when its time comes. If the time of B comes before it has replaced C, B is deleted all the same and it is A that replaces C once C has seeded long enough. The screen of B tells both and lets you cancel each one on its own.
- Scheduled replacements are stored in `/config`, so they survive restarts of the bot.

### Replacing by hand

When the names do not match, the bot cannot know that a torrent is a newer copy of another. For those cases the screen of any torrent has the 🔁 **Replace another** button: it suggests the torrents with a similar title so you can pick the old one (if it is none of them, or there are none, you type part of its name), and then you confirm. The old torrent is deleted **with its data** (right away, or scheduled if there is a minimum seeding time it has not reached) and the new one keeps the name it has (unless the old one was exactly what held the name it should have: then it takes it, and the confirmation says so). You can also mark it while the new one is still downloading: the replacement waits for it to finish. It works with every manager, including the ones that cannot rename; on Download Station deleting the data needs the File Station permission, like any other deletion with data. A torrent sharing data with the new one is never replaced.
<!-- /dockerhub:skip -->

<!-- dockerhub:skip -->
## Choosing the folder

When adding or moving torrents, and when setting the automatic folder or the one for new series, you browse a table, as in the 🗂️ files of a torrent:

- It starts with your favorites (⭐) and the folders the torrent manager uses the most (📂), with how many torrents there are in each one, counting its subfolders. When there is only one, it opens straight away. Favorites are chosen in `/settings`.
- Tapping a folder opens it, `📁 ..` goes to the one above and **✅ Choose this folder** picks the one that is open.
- **➕ New folder** asks for a name, for a folder inside the one that is open. It is not created until you choose it and something is saved in it, and the torrent manager is who creates it (Download Station needs the File Station permission: without it, the button is not shown).
- **📝 Type a path** is for any other one.

The bot does not see your disks: it only knows the folders the torrent manager uses, your favorites and the automatic one. The ones above those with no torrent of their own can be walked through, but not chosen nor given a new folder, because with the manager in Docker they may not be mounted, and what was moved there would be lost. If you know they are, type the path. The folder a torrent is already in cannot be chosen either.
<!-- /dockerhub:skip -->

## Series folder

<!-- dockerhub:skip -->
![An episode offered to go with the others, and another sent straight there](assets/series-en.png)
<!-- /dockerhub:skip -->

When an episode or a season pack arrives, the bot looks among the torrents in the manager for others of the same series and offers their folder.

<!-- dockerhub:skip -->
Two names are the same series when their titles match ignoring case, accents and punctuation (`Chicago.Fire.S14E04`, `14x03 - Chicago Fire.mkv` and `chicago fire s14e02` are the same series), and when both carry a year it has to be the same one. It never matches partially: `Chicago Fire` and `Chicago Med` are different series, and a movie such as *El Camino: A Breaking Bad Movie* is not an episode of anything, so no folder is looked for.
<!-- /dockerhub:skip -->

- **When choosing the folder** (adding or moving a torrent), the series folder is a blue button marked with ✨, above all the others, that picks it in one tap.
- **With automatic download**, the torrent added message ends with a 💡 that offers the folder, with buttons to move it or dismiss it. Moving it edits that same message so it shows the new folder.
- **With "Episodes to their series folder"** (under automatic download, off by default), the bot looks in the manager for other episodes of the same series and, when there is no doubt, the torrent is added straight into the series folder instead of the automatic one, and the message carries an ↩️ Undo button. It only happens when there is a single folder named after the series; in doubt (two possible folders, or a shared one such as `/media/series`) it is offered instead of decided for you. It can also apply to torrents added outside the bot, which are then really moved, since they are already in the manager.
- **With "Folder for new series"** (right under it, unset by default), a series with no episode in the manager goes to a folder named after it inside the one you pick: with `/ssd/SERIES`, the first episode of *The Bear* goes to `/ssd/SERIES/The Bear` (or `Doctor Who (2005)` when it carries a year), and the next ones find it there.
  <!-- dockerhub:skip -->
  - It only takes series out of the default download folder or the automatic one. When there is any doubt about where the series is, or the manager does not answer while looking, you are asked as always.
  - A torrent named like a series but with no video inside, such as a soundtrack, gets no folder.
  - A torrent named just after the show (`Twin Peaks`) counts as that series when every video in it is one of its episodes (`1x01 - Twin Peaks.mkv`). Any doubt (a movie inside, extras numbered as episodes, another name) keeps it where it was going.
  - If the manager cannot create the folder (Download Station needs File Station permission), the torrent is downloaded where it was going to go and the message says why.
  - When picking it, the bot marks with ✨ the folders where you already keep your series, and warns if you pick the folder of one series or the folder everything is downloaded to.
  - If you remove from the manager the torrents of a series you already have on disk, the bot cannot know it exists: the folder it creates takes the name it reads from the torrent, so it is worth matching yours.
  <!-- /dockerhub:skip -->

<!-- dockerhub:skip -->
If you keep seasons in subfolders (`Mad Men/Season 01`), an episode of the next season is offered `Mad Men/Season 02` with the same format, even if that folder does not exist yet. The default download folder and the automatic download one are never offered unless they are named after the series. An auto managed qBittorrent torrent is left alone: its category decides the folder.
<!-- /dockerhub:skip -->

## Automatic mover

<!-- dockerhub:skip -->
![Settings of the mover, and the notice of what it moved](assets/mover-en.png)
<!-- /dockerhub:skip -->

Meant for those who download to a small, fast disk (an SSD, a cache) and keep things in the long run on a big one with the same folders, like the UnRAID *mover* does. It is set up in `/settings` → 🚚 Automatic mover and is off by default:

- **Source** and **target**: two folders as the torrent manager sees them, on different disks. Each torrent goes to the same subfolder it had: with source `/ssd` and target `/media`, what is in `/ssd/MOVIES` goes to `/media/MOVIES`.
- **Start with less than**: while the source has more free space than this, nothing is moved.
- **Stop on reaching**: when it is time to move, torrents are moved until the source has this much free space, and not one more.
- **Days finished**: only the torrents that finished downloading at least this many days ago are moved, the oldest first. They keep seeding from the target.

The bot checks every five minutes. When it moves something it sends a notice with the list, and that same message changes once the torrents really are in the target. 👀 **See what would be moved** shows which torrents would go right now and to which folder, and from there it can be run by hand without waiting for the minimum.

It is built not to surprise:

- If nothing can be moved, it says so once and explains why (torrents too recent, unfinished...).
- If what has to be moved does not fit in the target, or the source and the target are on the same disk, it moves nothing and tells you.
- If the manager fails to move something (permissions, space), it tells you with the reason and **turns itself off**, instead of repeating the error every five minutes. The same if the source gained no space after a move.
- Torrents that share the same data (the same name in the same folder, as cross-seeding leaves them) are always moved together.
- Torrents that are unfinished, being checked or with an error in their data are left alone (a tracker that does not answer does not count), and so are the qBittorrent ones under automatic management, whose folder is decided by their category.

Transmission answers nothing while it moves data between disks: during a big move the bot will show connection errors until it is done, and the notice of the mover is updated then. Whatever you send meanwhile waits in the queue and is added once it is done.

The free space is asked to the manager, so the bot does not need the disks mounted. A recent qBittorrent (5.3) tells it for any folder; an old one only for its default download folder: with it, the source has to be that folder or be inside it, and the screen warns when it is not.

## What the bot can do with each client

The architecture of the bot is client-agnostic, but their APIs do not offer the same operations. The bot **hides the buttons** for whatever the configured client cannot do, so you never see options that would fail.

| | Transmission | qBittorrent | Deluge | Download Station |
|:---|:---:|:---:|:---:|:---:|
| Add by magnet or `.torrent` | ✅ | ✅ | ✅ | ✅ |
| Pause and resume | ✅ | ✅ | ✅ | ✅ |
| Listings, search and filters | ✅ | ✅ | ✅ | ✅ |
| Filter by tracker | ✅ | ✅ | ✅ | ✅ |
| Mass actions | ✅ | ✅ | ✅ | ✅ |
| Completed, error and external add notifications | ✅ | ✅ | ✅ | ✅ |
| Move the data to another folder | ✅ | ✅ | ✅ | ✅ |
| Delete the torrent along with its data | ✅ | ✅ | ✅ | ✅ |
| Free space and low disk warning | ✅ | ✅ | ✅ | ✅ |
| Transfer statistics, this session and all time | ✅ | ✅ | ⚠️ ⁹ | ❌ ⁹ |
| Speed limits | ✅ | ✅ | ✅ | ✅ |
| Alternative speed (turtle mode) | ✅ | ✅ | ❌ ¹ | ❌ ¹ |
| Ratio limit, per torrent and the manager's | ✅ | ✅ | ✅ ⁵ | ❌ ⁶ |
| Remove from the manager at its limit | ✅ ¹³ | ✅ ¹³ | ✅ ¹³ | ❌ ⁶ |
| Speed limit per torrent | ✅ | ✅ | ✅ | ❌ ⁶ |
| Limits per tracker | ✅ | ✅ ⁸ | ✅ ⁸ | ❌ ⁶ |
| Reannounce to the tracker | ✅ | ✅ | ✅ | ❌ ⁷ |
| Verify the data | ✅ | ✅ | ✅ | ❌ ² |
| Smart, manual and automatic renaming | ✅ | ✅ | ✅ | ❌ ³ |
| Categories | ❌ ⁴ | ✅ | ❌ ⁴ | ❌ ⁴ |
| Sort the lists | ✅ | ✅ | ✅ | ✅ ¹⁰ |
| Choose the files to download and their priority | ✅ | ✅ ¹¹ | ✅ | ✅ ¹² |

¹ Neither Deluge nor Download Station has an alternative speed mode. Regular speed limits do work on both.

² Download Station exposes no way to re-check the data of a task.

⁴ Categories are a qBittorrent concept: each one carries a folder, and a torrent under **Automatic Torrent Management** takes its folder from its category, so changing the category moves the files. That is why the bot never offers both at once: on an auto managed torrent the move button is replaced by the category one, and moving by hand stays available inside that screen, stating that the torrent switches to manual mode. The actions on all the torrents of a list have both, "Move all" and "Category of all", and the screen tells how many torrents the manager will move when their category changes. Transmission and Deluge have labels, but they are plain labels with no folder attached (and Deluge needs the Label plugin on top), so the bot does not use them.

³ The Download Station API has no field for the name of a task or of the files it contains: the only editable thing about a task is its destination. The content can be renamed on disk with File Station, but then the task no longer finds its files and breaks on the next check DSM makes (a reboot of the NAS, of the package, or a pause and resume), so the bot does not do it. It is the same limitation the DSM interface itself has, where a download cannot be renamed either.

⁵ No Deluge torrent "follows" the global setting: it is copied into each torrent when added. Choosing "Manager's" copies the current global setting into that torrent again, and changing the manager's ratio from the settings only affects the torrents added afterwards.

⁶ Download Station only has a global ratio and global speed limits in its settings; its API cannot change them for a single task.

⁷ The Download Station API has no way to ask the tracker for peers on demand.

⁸ In their torrent lists, qBittorrent and Deluge only tell the tracker each torrent is working with (Deluge, besides, by its domain: `tracker.example.org` shows as `example.org`). A torrent just added gets the limits of its tracker as soon as it announces for the first time, and one with several trackers, by the one it is using at that moment.

⁹ Transmission and qBittorrent keep count of what was downloaded and uploaded, both for the session and in total. Deluge only counts the session, since the daemon started, and the Download Station API does not give these figures.

¹⁰ Download Station does not tell when a task was last active, so it cannot sort by that.

¹¹ qBittorrent has no low priority: a file is downloaded with normal or high priority, or not at all.

¹² Needs DSM 7. Download Station still counts the files left out in the size of a task.

¹³ The bot removes the torrent when the manager stops it for one of its limits, never when you pause it. qBittorrent has ratio and seeding time limits, the latter set in the manager itself; Transmission and Deluge, only ratio.

## Synology Download Station

To use Download Station (`TORRENT_CLIENT=download_station`) the bot talks to the DSM web API with a NAS user, the same kind of account you use to log in to DSM. The recommended setup is to **create a user dedicated to the bot**:

1. In DSM, go to `Control Panel` → `User & Group` → `Create`.
2. Give it a password and **do not enable two step verification** on it: the login API rejects the account without a TOTP code and the bot will not be able to start.
3. In the application permissions, grant it access to **Download Station** and to **File Station**. File Station is used to move data, to delete it, to create destination folders that do not exist yet and to read the free space, things the Download Station API cannot do.
4. It does not need to be an administrator, nor to have write access to any shared folder other than the download ones.

Those credentials go into `TORRENT_CLIENT_USER` and `TORRENT_CLIENT_PASSWORD`. The port is the DSM one: 5000 over http or 5001 over https (set `TORRENT_CLIENT_PROTOCOL=https` if you use 5001).

> [!NOTE]
> Download Station download paths are relative to the shared folder, not absolute: they are written as `Downloads` or `video/movies`, not `/volume1/Downloads`. The bot creates the folder you type if it does not exist yet, unless it is a shared folder, which can only be created from DSM.

> [!NOTE]
> The bot lists **every** Download Station task, including the HTTP or FTP downloads you added from DSM. For those, Download Station considers the download closed as soon as it ends and no longer allows changing its destination: if you try to move one, the bot says so and leaves the files alone.

> [!NOTE]
> Moving a torrent that is seeding leaves it waiting for a few seconds and runs a quick check before it seeds again. That is how DSM behaves when its destination changes, not an error.

## Configuration via Docker Compose variables

| KEY  | MANDATORY | VALUE |
|:------------- |:---------------:| :-------------|
|TELEGRAM_TOKEN |✅| Bot token |
|TELEGRAM_ADMIN |✅| Administrator's chatId (you can get it by talking to the [Rose](https://t.me/MissRose_bot) bot and typing /id). Supports multiple administrators separated by commas. For example 12345,54431,55944 |
|TELEGRAM_GROUP |❌| Group chatId. If this bot is going to be part of a group, you need to specify the chatId of that group. The bot must be an administrator of the group |
|TELEGRAM_THREAD |❌| Topic thread inside a supergroup; numeric value (2,3,4..). Default 1. Used together with the TELEGRAM_GROUP variable |
|TZ |✅| Timezone (e.g. Europe/Madrid) |
|LANGUAGE |❌| Language, can be ES / EN. Default ES (Spanish) |
|TORRENT_CLIENT |❌| Torrent client: `transmission`, `qbittorrent`, `deluge` or `download_station`. Default transmission |
|TORRENT_CLIENT_HOST |✅| Host or IP where the torrent client is running |
|TORRENT_CLIENT_PORT |❌| Torrent client port. Default 9091 (Transmission), 8080 (qBittorrent), 8112 (Deluge Web UI) or 5000/5001 (Synology DSM) |
|TORRENT_CLIENT_USER |❌| Torrent client user, if it has authentication |
|TORRENT_CLIENT_PASSWORD |❌| Torrent client password, if it has authentication |
|TORRENT_CLIENT_PROTOCOL |❌| Connection protocol, http or https. Default http |
|TORRENT_CLIENT_RPC_PATH |❌| RPC path. Default /transmission/rpc (Transmission) or /webapi (Synology) |
|TORRENTS_PER_PAGE |❌| Number of torrents per page in the lists, from 1 to 90. Default 10 |
|TELEMETRY |❌| `false` to turn the [anonymous statistics](#anonymous-statistics) off without going through `/settings`. Turning them off from `/settings` is the usual way; this is for those who prefer to pin it in the compose file |

## Docker-Compose example for normal execution

```yaml
services:
    torrent-controller-bot:
        environment:
            - TELEGRAM_TOKEN=
            - TELEGRAM_ADMIN=
            - TZ=Europe/Madrid
            - TORRENT_CLIENT=transmission
            - TORRENT_CLIENT_HOST=
            #- TELEGRAM_GROUP=
            #- TELEGRAM_THREAD=1
            #- LANGUAGE=ES
            #- TORRENT_CLIENT_PORT=9091
            #- TORRENT_CLIENT_USER=
            #- TORRENT_CLIENT_PASSWORD=
        image: dgongut/torrent-controller-bot:latest
        container_name: torrent-controller-bot
        restart: always
        tty: true
        volumes:
            - /path/of/your/choice:/config # Persistent bot settings
```

## Anonymous statistics

Since 1.7.0 the bot sends a few anonymous figures once a day to know how many people use it, with which torrent manager and which features are used the most. That tells me where to put the effort. The statistics are public: [stats.dgongut.com/torrent-controller-bot](https://stats.dgongut.com/torrent-controller-bot).

**What is sent:** the manager and its major version, how many torrents it manages, which settings are on, the bot version, the architecture, how many times a day each command and button was used, and how torrents reach the bot (file, magnet or URL). The full list, field by field, is on [the privacy page](https://stats.dgongut.com/torrent-controller-bot/privacy). The server drops anything that is not on it. From `/settings` → *Anonymous statistics* → *See what is sent* you can see exactly what the next report would carry.

**What is never sent:** torrent names, paths, categories, trackers, manager addresses, Telegram IDs or anything you type. Your IP is not stored.

**How to turn it off:** from `/settings` → *Anonymous statistics*, or with `TELEMETRY=false`. Turning them off also deletes the installation's identifier.

They are on by default. Nothing is sent until the bot has been running for at least 10 minutes. Nothing is sent either if `/config` is not on a volume, because without one every recreate of the container would count as a new installation.

<!-- dockerhub:skip -->
## Where the image comes from

The image on Docker Hub is not built on anybody's computer: GitHub Actions builds it when the tag of each version is pushed, from the code of that tag, and the log of the build is public ([Actions](https://github.com/dgongut/torrent-controller-bot/actions/workflows/docker-image.yml)). Each image also carries a signed attestation telling which workflow, of which repository, built it from which commit. It can be checked with the [GitHub CLI](https://cli.github.com/):

```
gh attestation verify oci://docker.io/dgongut/torrent-controller-bot:1.17.0 --owner dgongut
```

Versions are built this way from 1.17.0 on; the earlier ones were pushed by hand.
<!-- /dockerhub:skip -->

## Notes
> [!NOTE]
> The bot does not need access to the downloaded files: it communicates with the torrent client via RPC only. The only volume you need to map is `/config`, where the bot stores its settings so they persist across restarts.

> [!NOTE]
> If Transmission runs on the same machine as the bot but outside Docker, use `host.docker.internal` as `TORRENT_CLIENT_HOST` (on Linux add `extra_hosts: ["host.docker.internal:host-gateway"]`).

---
## Developers only

### Running with local code

To run it locally and test new code changes, rename the `.env.example` file to `.env` with the values needed for execution.
You need to set a valid `TELEGRAM_TOKEN` and `TELEGRAM_ADMIN`, different from the ones used in the normal execution.

The folder structure should look like:

```
torrent-controller-bot/
    ├── .env
    ├── .gitignore
    ├── LICENSE
    ├── requirements.txt
    ├── README.md
    ├── bot_settings.py
    ├── config.py
    ├── logger.py
    ├── message_queue.py
    ├── torrent-controller-bot.py
    ├── Dockerfile_local
    ├── docker-compose.yaml
    ├── dev
    │   └── readme_images.sh  # draws the images of this README again
    ├── torrent_clients
    │   ├── __init__.py
    │   ├── base.py
    │   ├── deluge_client.py
    │   ├── factory.py
    │   ├── qbittorrent_client.py
    │   ├── synology_client.py
    │   └── transmission_client.py
    └── locale
        ├── en.json
        └── es.json
```

To start it, run in that path: `docker compose -f docker-compose.yaml up -d --build --force-recreate` using the `Dockerfile_local`.

It can also be run directly with Python:

```bash
pip install -r requirements.txt
set -a && source .env && set +a
LOCALE_PATH=./locale python3 torrent-controller-bot.py
```
