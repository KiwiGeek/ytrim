# ytrim

Download audio from a YouTube playlist (or single video) as MP3, with:

- Trailing silence trimmed automatically (configurable gate threshold)
- Cover art embedded in the MP3 (from the YouTube thumbnail, high-res where available)
- ID3 tags normalised from YouTube metadata
- Tags overridable via command-line flags or extracted from the video title using a regex
- Full playlists supported — no 100-item cap
- Resume support — re-running with the same temp folder skips already-downloaded tracks
- Config file support — store all your settings in a TOML file instead of typing flags every time

---

## Requirements

### Python

Python 3.11 or later. Check with:

```
python --version
```

Download from [python.org](https://www.python.org/downloads/) if needed.

### Python packages

```
pip install yt-dlp mutagen
```

### ffmpeg

ffmpeg is required for audio conversion and silence trimming.

**Windows:** Download a build from [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) (the "essentials" build is fine). Extract it and either:
- Add the `bin` folder to your system PATH, **or**
- Pass the full path to `ffmpeg.exe` via `--ffmpeg "C:\path\to\ffmpeg.exe"` each time you run the script.

**macOS:**
```
brew install ffmpeg
```

**Linux (Debian/Ubuntu):**
```
sudo apt install ffmpeg
```

---

## Installation

No installer needed. Just place `ytrim.py` in any folder and run it from a terminal.

---

## Basic usage

```
python ytrim.py "<url>" [<url> ...] -o ./music
```

Pass one or more YouTube playlist or video URLs. Individual videos and playlists can be mixed freely — entries are combined into a single run and numbered sequentially. The `-o` flag sets the output folder (created automatically if it doesn't exist).

### Using a config file

Instead of typing flags every time, store your settings in a TOML file and point the script at it:

```
python ytrim.py --config covers.toml
```

The URL can also stay on the command line if you prefer:

```
python ytrim.py "https://..." --config covers.toml
```

Command-line arguments always take priority over values in the config file. See [Config file](#config-file) for the full format.

---

## Command-line reference

### Positional argument

| Argument | Description |
|---|---|
| `url [url ...]` | One or more YouTube playlist or video URLs. Mix freely — individual videos and playlists are combined into a single run. Can be omitted if `url` is set in the config file |

### General options

| Flag | Default | Description |
|---|---|---|
| `-o`, `--output-dir DIR` | `.` (current folder) | Where to save the finished MP3 files |
| `--temp-dir DIR` | auto (deleted on exit) | Working directory for intermediate files. Setting this makes the folder persist between runs so already-downloaded tracks are reused — useful for resuming interrupted downloads |
| `--bitrate KBPS` | `0` (VBR best) | MP3 encoding bitrate: `128`, `192`, `256`, `320`, or `0` for VBR best quality |
| `--playlist-items SPEC` | all | Which items to download — see [Downloading part of a playlist](#downloading-part-of-a-playlist) |
| `--ignore ID [ID ...]` | none | One or more YouTube video IDs to skip entirely — not downloaded, not processed. Can also be set as a list in the config file |
| `--keep-temp` | off | Keep the intermediate files in the temp folder after the script exits |
| `--overwrite` | off | Re-process and overwrite output files that already exist. By default, tracks whose output file is already present are skipped |
| `-v`, `--verbose` | off | Print detailed per-track progress (stem, tags, output path). By default only progress bars are shown |
| `--config FILE` | none | Path to a TOML config file — see [Config file](#config-file) |

### Silence trimming

| Flag | Default | Description |
|---|---|---|
| `--noise LEVEL` | `-35dB` | Volume threshold below which audio is considered silence. More negative (e.g. `-45dB`) = less aggressive trimming; closer to zero (e.g. `-25dB`) = more aggressive |
| `--min-silence SECS` | `0.5` | Minimum continuous silence in seconds that triggers trimming. Raise this if short quiet passages inside a track are being cut |
| `--no-trim` | off | Skip silence trimming entirely |
| `--ffmpeg PATH` | `ffmpeg` | Full path to the ffmpeg binary, if it is not on your PATH |

### Output filename template

| Flag | Default | Description |
|---|---|---|
| `--filename-template TEMPLATE` | `{title} [{id}]` | Template for the output filename (without extension). Use `{field}` placeholders — see table below |

**Available placeholders:**

| Placeholder | Value |
|---|---|
| `{title}` | Song title (from regex, tag override, or YouTube title) |
| `{artist}` | Artist |
| `{album_artist}` | Album artist |
| `{album}` | Album title |
| `{track}` | Track number |
| `{year}` | Year |
| `{genre}` | Genre |
| `{id}` | YouTube video ID |

Example: `--filename-template "{track} - {artist} - {title}"`

### Tag extraction from the video title (regex)

These options let you parse ID3 tags out of the YouTube video title automatically using a [Python regular expression](https://docs.python.org/3/howto/regex.html) with **named capture groups**.

| Flag | Default | Description |
|---|---|---|
| `--title-regex PATTERN` | none | Regex applied to each video's filename stem. Use named groups (see below) to capture tag values |
| `--regex-flags FLAGS` | none | One or more of: `i` (ignore case), `s` (dot matches newline), `x` (verbose/whitespace-ignored) |

The regex is matched against a string in this format:

```
057 - Alanis Morissette - You Oughta Know (IMY2 Cover) [gat8d1ozuZ8]
```

(playlist track number · YouTube title · video ID in brackets)

**Supported named groups:**

| Group name | ID3 field | Tag |
|---|---|---|
| `?P<title>` | TIT2 | Song title |
| `?P<artist>` | TPE1 | Artist |
| `?P<album_artist>` | TPE2 | Album artist |
| `?P<album>` | TALB | Album title |
| `?P<track>` | TRCK | Track number |
| `?P<year>` | TDRC | Year |
| `?P<genre>` | TCON | Genre |

All groups are optional — include only the ones you need.

### Tag overrides

These flags set a tag to a fixed value for **every track** in the download. They take priority over both the regex and the YouTube metadata.

| Flag | ID3 field | Description |
|---|---|---|
| `--title TEXT` | TIT2 | Song title |
| `--artist TEXT` | TPE1 | Artist |
| `--album-artist TEXT` | TPE2 | Album artist |
| `--album TEXT` | TALB | Album title |
| `--track TEXT` | TRCK | Track number |
| `--year TEXT` | TDRC | Year |
| `--genre TEXT` | TCON | Genre |

**Priority order (highest wins):** tag override flags → `--title-regex` groups → YouTube metadata

---

## Examples

### Download a playlist, save to a folder

```
python ytrim.py "https://www.youtube.com/playlist?list=PL..." -o ./music
```

### Higher quality and stricter silence trimming

```
python ytrim.py "https://www.youtube.com/playlist?list=PL..." \
    -o ./music \
    --bitrate 320 \
    --noise -30dB \
    --min-silence 1.0
```

### Extract tags from the video title using a regex

For a playlist where video titles follow this pattern:

```
015 - The Animals - House of The Rising Sun (IMY2 Cover) [DRVHXYLlGko]
```

Run:

```
python ytrim.py "https://www.youtube.com/playlist?list=PL..." \
    --title-regex "(?P<track>\d+) - (?P<artist>.+?) - (?P<title>.+?)(?:\s*\(?(?:\w+\s+)?covers?\)?|\s*\(\w+\))?\s*\[" \
    --regex-flags "i" \
    --album "Covers" \
    --album-artist "IMY2" \
    --filename-template "{track} - {artist} - {title}" \
    -o ./music
```

This produces tags:

| Tag | Value |
|---|---|
| Title | House of The Rising Sun |
| Artist | The Animals |
| Album Artist | IMY2 |
| Album | Covers *(set manually)* |
| Track | 015 |

And saves the file as `015 - The Animals - House of The Rising Sun.mp3`.

### Override tags for every track

Useful when the YouTube metadata is wrong or missing:

```
python ytrim.py "https://www.youtube.com/playlist?list=PL..." \
    --album-artist "IMY2" \
    --album "Live Sessions" \
    --genre "Rock" \
    -o ./music
```

### Download only part of a large playlist

```
python ytrim.py "https://www.youtube.com/playlist?list=PL..." \
    --playlist-items "1-50" \
    -o ./music
```

### Resume an interrupted download

```
python ytrim.py "https://www.youtube.com/playlist?list=PL..." \
    --temp-dir ./temp \
    -o ./music
```

The script prints the temp folder path at startup. Re-run the same command and tracks already present in `./temp` are skipped — only missing ones are downloaded. Without `--temp-dir` the temp folder is deleted on exit.

---

## Config file

Instead of typing long flag lists every time, put your settings in a `.toml` file and pass it with `--config`:

```toml
url               = "https://www.youtube.com/playlist?list=PL..."
output_dir        = "./music"
temp_dir          = "./temp"
filename_template = "{track} - {artist} - {title}"
title_regex       = '(?P<track>\d+) - (?P<artist>.+?) - (?P<title>.+?)(?:\s*\(?(?:\w+\s+)?covers?\)?|\s*\(\w+\))?\s*\['
regex_flags       = "i"
album        = "Covers"
album_artist = "IMY2"
noise             = "-45dB"
```

Then run:

```
python ytrim.py --config covers.toml
```

The `url` key accepts either a single string or a list of strings:

```toml
# Single URL
url = "https://www.youtube.com/playlist?list=PL..."

# Multiple URLs (playlists and/or individual videos)
url = [
    "https://www.youtube.com/playlist?list=PL...",
    "https://www.youtube.com/watch?v=abc123",
]
```

**Key names** use underscores (not hyphens), matching the long flag names with `--` removed and `-` replaced by `_`. For example, `--output-dir` becomes `output_dir`, `--set-album-artist` becomes `set_album_artist`.

A fully annotated example covering every available key is in [`config.example.toml`](config.example.toml).

---

## Ignoring tracks

To skip specific tracks entirely — they won't be downloaded or processed — pass `--ignore` on the command line:

```
python ytrim.py "https://..." --ignore abc123defgh xyz456uvwxy
```

Or add an `ignore` list to your config file (more practical for permanent exclusions):

```toml
ignore = ["abc123defgh", "xyz456uvwxy"]
```

The video ID is the `v=` parameter in any YouTube URL, e.g. `watch?v=abc123defgh`. Ignored tracks are filtered out before downloading, so they won't appear in the temp folder.

> **Note:** Per-track metadata fixes (`[overrides]`) are config-file only — they're too structured to express as CLI flags. See [Per-track overrides](#per-track-overrides).

---

## Per-track overrides

Sometimes a video title is simply wrong and no regex can fix it. Add an `[overrides]` block to your config file, keyed by the 11-character YouTube video ID:

```toml
[overrides.ZHVa_a8FzE8]
artist = "The Kid LAROI, Justin Bieber"
title  = "STAY"

[overrides.anotherVideoId]
title = "Correct Title"
year  = "2023"
```

Supported fields: `title`, `artist`, `album_artist`, `album`, `track`, `year`, `genre`.

These are applied **after** everything else — regex, tag overrides, YouTube metadata — so they always win. The corrected values are used for both the ID3 tags and the output filename. Re-running with `--overwrite` will re-process the track with the fixed tags.

The video ID is visible in any YouTube URL (`watch?v=ZHVa_a8FzE8`) and is also printed next to the track in verbose mode (`-v`).

---

## Downloading part of a playlist

The `--playlist-items` flag (or `playlist_items` in a config file) accepts a range or list:

| Spec | Meaning |
|---|---|
| `1-50` | First 50 items |
| `101-200` | Items 101 to 200 |
| `1,3,5` | Specific items by index |
| `42` | A single item |

Playlists longer than 100 items are fully supported — the script fetches the complete playlist index via the YouTube API before downloading, bypassing a known yt-dlp limitation.

---

## Troubleshooting

**"No MP3 files produced"**
ffmpeg is not installed or not on PATH. Install it and try again, or pass `--ffmpeg "C:\path\to\ffmpeg.exe"`.

**Thumbnail not embedded**
Run with `--keep-temp` and check the temp folder that the script prints at startup. If there is no image file alongside the MP3, yt-dlp could not fetch the thumbnail (sometimes happens with age-restricted or unlisted videos).

**Silence trimming cuts into the audio**
Make the noise threshold more negative (e.g. `--noise -45dB`) or raise `--min-silence` (e.g. `--min-silence 2.0`). A more negative dB value means the gate only triggers at lower volumes, so it trims less aggressively.

**Silence trimming is not removing enough**
Raise the `--noise` threshold closer to zero (e.g. `--noise -25dB`).

**Regex not matching**
Test your pattern against a real title using [regex101.com](https://regex101.com) with the Python flavour selected. Remember the regex is matched against a string like `057 - Video Title [videoId]`, not just the bare YouTube title. Run with a single video URL first so you can iterate quickly.

**Only 100 items downloaded from a large playlist**
This should no longer happen — the script fetches the full playlist index via the YouTube API before starting downloads. If you still see it, make sure you are running the latest version of `ytrim.py`.
