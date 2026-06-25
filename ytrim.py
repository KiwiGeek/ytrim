#!/usr/bin/env python3
"""
ytrim — Download a YouTube playlist as audio, trim trailing silence,
        embed thumbnails, and normalise ID3 tags.

Requirements:
    pip install yt-dlp mutagen
    ffmpeg must be on PATH (https://ffmpeg.org/download.html)

Usage:
    python ytrim.py <url> [url ...] [options]

Examples:
    python ytrim.py "https://youtube.com/playlist?list=PL..." -o ./music

    # Individual videos or a mix of playlists and videos:
    python ytrim.py "https://youtu.be/abc123" "https://youtu.be/def456" -o ./music

    # Extract tags from the downloaded filename (which includes playlist index):
    python ytrim.py "..." \\
        --title-regex "(?P<track>\\d+) - (?P<artist>.+?) - (?P<title>.+?)(?:\\s*\\(?(?:\\w+\\s+)?covers?\\)?|\\s*\\(\\w+\\))?\\s*\\[" \\
        --regex-flags "i" \\
        --album "Covers" \\
        --filename-template "{track} - {artist} - {title}"

    # Override tags for every track:
    python ytrim.py "..." --artist "IMY2" --album "Live Sessions"

    # Download items 101-200 at 320kbps:
    python ytrim.py "..." --playlist-items "101-200" --bitrate 320

Regex named groups (applied to the downloaded filename stem, which includes
the playlist index number — all groups are optional):
    ?P<title>         → Song title         (TIT2)
    ?P<artist>        → Artist             (TPE1)
    ?P<album_artist>  → Album artist       (TPE2)
    ?P<album>         → Album title        (TALB)
    ?P<track>         → Track number       (TRCK)
    ?P<year>          → Year               (TDRC)
    ?P<genre>         → Genre              (TCON)

Filename template fields (--filename-template):
    {track}           Zero-padded track number (e.g. 057)
    {title}           Song title
    {artist}          Artist
    {album_artist}    Album artist
    {album}           Album
    {year}            Year
    {genre}           Genre
    {id}              YouTube video ID
"""

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
from pathlib import Path

try:
    import yt_dlp
except ImportError:
    sys.exit("Missing dependency: pip install yt-dlp")

try:
    from mutagen.id3 import (
        ID3, ID3NoHeaderError,
        TIT2, TPE1, TPE2, TALB, TRCK, TDRC, TCON, COMM, APIC,
    )
except ImportError:
    sys.exit("Missing dependency: pip install mutagen")


# ---------------------------------------------------------------------------
# Progress bar
# ---------------------------------------------------------------------------

class ProgressBar:
    """Simple single-line progress bar that updates in place on a TTY."""

    BAR_WIDTH = 30

    def __init__(self, total: int, label: str):
        self.total = max(total, 1)
        self.label = label
        self.n = 0
        self._tty = hasattr(sys.stdout, "isatty") and sys.stdout.isatty()

    def update(self, suffix: str = "") -> None:
        self.n += 1
        self._draw(suffix)

    def set(self, n: int, suffix: str = "") -> None:
        self.n = n
        self._draw(suffix)

    def finish(self, suffix: str = "") -> None:
        self.n = self.total
        self._draw(suffix)
        print()

    def _draw(self, suffix: str) -> None:
        frac = self.n / self.total
        filled = int(self.BAR_WIDTH * frac)
        bar = "█" * filled + "░" * (self.BAR_WIDTH - filled)
        line = f"  {self.label} [{bar}] {self.n}/{self.total}"
        if suffix:
            max_suffix = 78 - len(line)
            if max_suffix > 0:
                line += f"  {suffix[:max_suffix]}"
        if self._tty:
            # \033[2K clears the entire current line before rewriting it,
            # so stray output from subprocesses can't leave ghost characters.
            print(f"\r\033[2K{line}", end="", flush=True)
        else:
            print(line, flush=True)


# ---------------------------------------------------------------------------
# Config file loading
# ---------------------------------------------------------------------------

def load_config(path: str) -> dict:
    """
    Load a TOML config file.  Keys use underscores matching argparse dest names
    (e.g. output_dir, set_album, title_regex).  Boolean flags are plain true/false.
    """
    try:
        with open(path, "rb") as f:
            return tomllib.load(f)
    except FileNotFoundError:
        sys.exit(f"Config file not found: {path}")
    except tomllib.TOMLDecodeError as e:
        sys.exit(f"Invalid TOML in config file: {e}")


def _bool_from_config(value) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).lower() in ("true", "1", "yes")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

DEFAULT_FILENAME_TEMPLATE = "{track} - {title}"


def parse_args() -> argparse.Namespace:
    # First pass: extract --config before building the full parser, so we can
    # load config values and use them as argparse defaults.
    pre = argparse.ArgumentParser(add_help=False)
    pre.add_argument("--config", default=None)
    pre_args, _ = pre.parse_known_args()

    cfg: dict = {}
    if pre_args.config:
        cfg = load_config(pre_args.config)

    p = argparse.ArgumentParser(
        description="Download YouTube playlist audio with silence trimming and normalised ID3 tags.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__.split("Requirements:")[0].strip(),
    )

    p.add_argument("--config", default=None, metavar="FILE",
                   help="Path to a TOML config file. CLI arguments override config values. "
                        "See config.example.toml for the full list of keys.")

    # url(s) — one or more positional args, or a string/list in the config file
    cfg_urls = cfg.get("url", [])
    if isinstance(cfg_urls, str):
        cfg_urls = [cfg_urls] if cfg_urls else []
    p.add_argument("url", nargs="*", default=cfg_urls,
                   help="One or more YouTube playlist or video URLs. "
                        "Can be omitted if 'url' is set in the config file.")
    p.add_argument("-o", "--output-dir", default=cfg.get("output_dir", "."), metavar="DIR",
                   help="Directory to save finished files (default: current dir)")
    p.add_argument("--bitrate", default=cfg.get("bitrate", "0"), metavar="KBPS",
                   help="MP3 encoding bitrate in kbps: 128, 192, 256, 320. "
                        "Omit or use 0 for VBR best quality (default).")
    p.add_argument("--playlist-items", default=cfg.get("playlist_items"), metavar="SPEC",
                   help="Items to download, e.g. '1-50', '101-200', '1,3,5', '42'. "
                        "Default: entire playlist (no limit).")
    p.add_argument("--filename-template",
                   default=cfg.get("filename_template", DEFAULT_FILENAME_TEMPLATE), metavar="TMPL",
                   help=f"Output filename template. Available fields: {{track}}, {{title}}, "
                        f"{{artist}}, {{album_artist}}, {{album}}, {{year}}, {{genre}}, {{id}}. "
                        f"Default: \"{DEFAULT_FILENAME_TEMPLATE}\"")
    p.add_argument("--temp-dir", default=cfg.get("temp_dir"), metavar="DIR",
                   help="Persistent working directory for downloaded audio files. "
                        "On re-run, any track already present is skipped — only missing "
                        "tracks are downloaded. The directory is NOT deleted after the run. "
                        "If omitted, a throwaway temp directory is used each time.")

    # --- silence trimming ---
    trim = p.add_argument_group("silence trimming")
    trim.add_argument("--noise", default=cfg.get("noise", "-35dB"), metavar="LEVEL",
                      help="Silence gate threshold (default: -35dB). Higher = more aggressive.")
    trim.add_argument("--min-silence", default=cfg.get("min_silence", "0.5"), metavar="SECS",
                      help="Minimum continuous silence in seconds before trimming (default: 0.5)")
    trim.add_argument("--no-trim", action="store_true",
                      default=_bool_from_config(cfg.get("no_trim", False)),
                      help="Skip silence trimming entirely")
    trim.add_argument("--ffmpeg", default=cfg.get("ffmpeg", "ffmpeg"), metavar="PATH",
                      help="Path to ffmpeg binary if not on PATH")

    # --- regex extraction ---
    rx = p.add_argument_group(
        "regex tag extraction",
        "Apply a Python regex with named groups to the downloaded filename stem "
        "(which includes the playlist index). Extracted values override yt-dlp "
        "metadata but are overridden by any --set-* flag. If the regex does not "
        "match a track, that track falls back to yt-dlp metadata with a warning.",
    )
    rx.add_argument("--title-regex", default=cfg.get("title_regex"), metavar="PATTERN",
                    help="Regex applied to the filename stem of each downloaded track")
    rx.add_argument("--regex-flags", default=cfg.get("regex_flags", ""), metavar="FLAGS",
                    help="Optional regex flags: i (ignore case), s (dot-all), x (verbose)")

    # --- manual tag overrides ---
    ov = p.add_argument_group(
        "tag overrides",
        "Explicitly set a tag for every track. These always win over regex and yt-dlp metadata.",
    )
    ov.add_argument("--title",        default=cfg.get("title"),        metavar="TEXT", help="Override title (TIT2)")
    ov.add_argument("--artist",       default=cfg.get("artist"),       metavar="TEXT", help="Override artist (TPE1)")
    ov.add_argument("--album-artist", default=cfg.get("album_artist"), metavar="TEXT", help="Override album artist (TPE2)")
    ov.add_argument("--album",        default=cfg.get("album"),        metavar="TEXT", help="Override album (TALB)")
    ov.add_argument("--track",        default=cfg.get("track"),        metavar="TEXT", help="Override track number (TRCK)")
    ov.add_argument("--year",         default=cfg.get("year"),         metavar="TEXT", help="Override year (TDRC)")
    ov.add_argument("--genre",        default=cfg.get("genre"),        metavar="TEXT", help="Override genre (TCON)")

    p.add_argument("--ignore", nargs="+", default=cfg.get("ignore", []), metavar="ID",
                   help="One or more YouTube video IDs to skip entirely. "
                        "Can also be set as a list in the config file.")
    p.add_argument("--keep-temp", action="store_true",
                   default=_bool_from_config(cfg.get("keep_temp", False)),
                   help="(Debug) copy pre-trim files into the output directory.")
    p.add_argument("--overwrite", action="store_true",
                   default=_bool_from_config(cfg.get("overwrite", False)),
                   help="Re-process and overwrite output files that already exist. "
                        "By default, existing output files are skipped.")
    p.add_argument("-v", "--verbose", action="store_true",
                   default=_bool_from_config(cfg.get("verbose", False)),
                   help="Print detailed progress for every track.")

    args = p.parse_args()

    if not args.url:
        p.error("at least one URL is required (on the command line or via 'url' in the config file)")

    args.ignore = set(args.ignore)

    # Per-video-ID overrides — too structured for CLI flags, config only.
    args.overrides = {
        vid: {k: str(v).strip() for k, v in fields.items()}
        for vid, fields in cfg.get("overrides", {}).items()
    }

    return args


def compile_regex(pattern: str, flags_str: str):
    flag_map = {"i": re.IGNORECASE, "s": re.DOTALL, "x": re.VERBOSE}
    flags = 0
    for ch in flags_str.lower():
        if ch in flag_map:
            flags |= flag_map[ch]
        else:
            sys.exit(f"Unknown regex flag '{ch}'. Supported: i, s, x")
    try:
        return re.compile(pattern, flags)
    except re.error as e:
        sys.exit(f"Invalid --title-regex: {e}")


# ---------------------------------------------------------------------------
# Download
# ---------------------------------------------------------------------------

def parse_item_spec(spec: str, total: int) -> list[int]:
    """
    Parse a playlist item spec like '1-50', '101-200', '1,3,5' into a sorted
    list of 0-based indices.  Out-of-range values are silently clamped.
    """
    indices: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            a, _, b = part.partition("-")
            lo = max(0, int(a.strip()) - 1)
            hi = min(total, int(b.strip()))
            indices.update(range(lo, hi))
        else:
            idx = int(part.strip()) - 1
            if 0 <= idx < total:
                indices.add(idx)
    return sorted(indices)


def _innertube_post(payload: dict) -> dict:
    """POST to YouTube's InnerTube browse endpoint."""
    data = json.dumps(payload).encode()
    req = urllib.request.Request(
        "https://www.youtube.com/youtubei/v1/browse",
        data=data,
        headers={
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0",
            "X-YouTube-Client-Name": "1",
            "X-YouTube-Client-Version": "2.20240101.00.00",
        },
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read())


_IT_CONTEXT = {"client": {"clientName": "WEB", "clientVersion": "2.20240101.00.00", "hl": "en"}}


def _extract_playlist_id(url: str) -> str | None:
    """Extract the playlist ID from a YouTube playlist URL."""
    m = re.search(r"[?&]list=([A-Za-z0-9_\-]+)", url)
    return m.group(1) if m else None


def _parse_lockup_items(items: list, index_offset: int = 0) -> tuple[list[dict], str | None]:
    """
    Parse a list of items containing lockupViewModel entries (YouTube's current
    playlist format).  Returns (videos, next_continuation_token).
    """
    videos: list[dict] = []
    next_token: str | None = None
    for item in items:
        if "lockupViewModel" in item:
            vm = item["lockupViewModel"]
            video_id = vm.get("contentId", "")
            if not video_id:
                continue
            try:
                title = (
                    vm["metadata"]["lockupMetadataViewModel"]["title"]["content"]
                )
            except (KeyError, TypeError):
                title = ""
            videos.append({
                "id":             video_id,
                "title":          title,
                "url":            f"https://www.youtube.com/watch?v={video_id}",
                "webpage_url":    f"https://www.youtube.com/watch?v={video_id}",
                "playlist_index": index_offset + len(videos) + 1,
            })
        elif "continuationItemRenderer" in item:
            try:
                next_token = (
                    item["continuationItemRenderer"]
                    ["continuationEndpoint"]["continuationCommand"]["token"]
                )
            except (KeyError, TypeError):
                pass
    return videos, next_token


def fetch_all_playlist_entries_innertube(playlist_id: str) -> list[dict]:
    """
    Fetch every entry in a YouTube playlist by walking InnerTube continuation
    tokens.  Returns [] on any failure so the caller can fall back gracefully.
    """
    entries: list[dict] = []
    try:
        data = _innertube_post({"context": _IT_CONTEXT, "browseId": f"VL{playlist_id}"})
        isr_contents = (
            data["contents"]["twoColumnBrowseResultsRenderer"]["tabs"][0]
            ["tabRenderer"]["content"]["sectionListRenderer"]["contents"][0]
            ["itemSectionRenderer"]["contents"]
        )
        videos, token = _parse_lockup_items(isr_contents, index_offset=0)
        entries.extend(videos)

        while token:
            data = _innertube_post({"context": _IT_CONTEXT, "continuation": token})
            token = None
            for action in data.get("onResponseReceivedActions", []):
                items = action.get("appendContinuationItemsAction", {}).get("continuationItems", [])
                if items:
                    videos, token = _parse_lockup_items(items, index_offset=len(entries))
                    entries.extend(videos)
                    break

    except Exception as e:
        print(f"[warn] InnerTube fetch failed: {e}", file=sys.stderr)
        return []
    return entries


def fetch_entries_ytdlp(url: str) -> list[dict]:
    """
    Fall-back flat extraction via yt-dlp.  Limited to ~100 items on large
    playlists due to a yt-dlp lazy-pagination bug, but works for singles and
    short playlists.
    """
    cmd = [
        sys.executable, "-m", "yt_dlp",
        "--flat-playlist",
        "--print", "%(playlist_index)s\t%(id)s\t%(title)s",
        "--no-warnings", "--quiet",
        url,
    ]
    result = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8")
    entries = []
    for line in result.stdout.splitlines():
        parts = line.split("\t", 2)
        if len(parts) < 2:
            continue
        idx_raw, video_id, *rest = parts
        title = rest[0] if rest else ""
        try:
            idx = int(idx_raw)
        except ValueError:
            idx = len(entries) + 1
        if video_id:
            entries.append({
                "id":             video_id,
                "title":          title,
                "url":            f"https://www.youtube.com/watch?v={video_id}",
                "webpage_url":    f"https://www.youtube.com/watch?v={video_id}",
                "playlist_index": idx,
            })
    return entries


def _fetch_entries_for_url(url: str, verbose: bool) -> list[dict]:
    """Fetch entries for a single URL — playlist or individual video."""
    playlist_id = _extract_playlist_id(url)
    entries: list[dict] = []

    if playlist_id:
        entries = fetch_all_playlist_entries_innertube(playlist_id)

    if not entries:
        if verbose:
            print("\n  (using yt-dlp flat extraction)", flush=True)
        entries = fetch_entries_ytdlp(url)

    return entries


def get_playlist_entries(urls: list[str], playlist_items: str | None, verbose: bool) -> list[dict]:
    """
    Phase 1: fetch the full entry list from one or more URLs.
    Each URL may be a playlist or an individual video. Entries from multiple
    sources are combined and re-numbered sequentially.
    """
    label = "source" if len(urls) == 1 else f"{len(urls)} sources"
    print(f"  Fetching {label} …", end="", flush=True)

    all_entries: list[dict] = []
    for url in urls:
        entries = _fetch_entries_for_url(url, verbose)
        if not entries:
            print()
            sys.exit(f"Could not fetch any entries from: {url}")
        all_entries.extend(entries)

    # Re-number sequentially so track indices are contiguous across all sources
    for i, entry in enumerate(all_entries, 1):
        entry["playlist_index"] = i

    total = len(all_entries)

    if playlist_items:
        indices = parse_item_spec(playlist_items, total)
        if not indices:
            print()
            sys.exit(f"--playlist-items '{playlist_items}' matched nothing in a {total}-item list.")
        all_entries = [all_entries[i] for i in indices]
        print(f"  {len(all_entries)}/{total} tracks selected ({playlist_items})", flush=True)
    else:
        print(f"  {total} track(s) found", flush=True)

    return all_entries


class _YtdlpLogger:
    """Swallow all yt-dlp output except genuine errors."""
    def debug(self, msg):   pass
    def info(self, msg):    pass
    def warning(self, msg): pass
    def error(self, msg):
        print(f"\n[yt-dlp] {msg}", file=sys.stderr)


def build_ydl_opts(temp_dir: Path, bitrate: str, progress_hook=None) -> dict:
    opts = {
        "format": "bestaudio/best",
        "postprocessors": [
            {
                "key": "FFmpegExtractAudio",
                "preferredcodec": "mp3",
                "preferredquality": bitrate,
            },
            {
                "key": "FFmpegThumbnailsConvertor",
                "format": "jpg",
                "when": "before_dl",
            },
        ],
        "writethumbnail": True,
        "writeinfojson": True,
        "outtmpl": str(temp_dir / "%(title)s [%(id)s].%(ext)s"),
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "ignoreerrors": True,
        "retries": 5,
        "logger": _YtdlpLogger(),
        "postprocessor_args": {
            "ffmpeg": ["-id3v2_version", "3"],
        },
    }
    if progress_hook:
        opts["progress_hooks"] = [progress_hook]
    return opts


def find_existing_downloads(temp_dir: Path) -> dict[str, Path]:
    """
    Scan temp_dir for MP3 files from a previous run.
    Returns {video_id: mp3_path} for every file whose name contains an 11-char
    YouTube ID in brackets, e.g. "Title [DRVHXYLlGko].mp3".
    """
    existing: dict[str, Path] = {}
    for mp3 in temp_dir.glob("*.mp3"):
        m = re.search(r"\[([A-Za-z0-9_\-]{11})\]", mp3.stem)
        if m:
            existing[m.group(1)] = mp3
    return existing


def download_entries(entries: list[dict], temp_dir: Path, bitrate: str, verbose: bool) -> list[Path]:
    """
    Phase 2: download audio for each entry by its video URL.
    Already-downloaded files (matched by video ID in filename) are reused.
    """
    existing = find_existing_downloads(temp_dir)

    to_download = [e for e in entries if e.get("id") not in existing]
    skipped     = [e for e in entries if e.get("id") in existing]

    if not to_download and not skipped:
        sys.exit("No downloadable URLs found in the selected entries.")

    if to_download:
        total_dl = len(to_download)
        bar = ProgressBar(total_dl, "Downloading")
        bar.set(len(skipped) if not skipped else 0)

        # Progress hook: fires once per file when download (not postprocessing) finishes
        completed = [0]
        def _hook(d):
            if d["status"] == "finished":
                completed[0] += 1
                name = Path(d.get("filename", "")).stem
                bar.set(completed[0], name)

        opts = build_ydl_opts(temp_dir, bitrate, progress_hook=_hook)
        urls = [e["url"] for e in to_download if e.get("url")]

        if skipped and verbose:
            print(f"  Resuming: {len(skipped)} cached, {total_dl} to download.")

        with yt_dlp.YoutubeDL(opts) as ydl:
            ydl.download(urls)

        bar.finish()
    else:
        print(f"  Downloading  — all {len(skipped)} track(s) already cached, skipping download.")

    # Return only the MP3s that correspond to our selected entries
    entry_ids = {e["id"] for e in entries}
    existing_after = find_existing_downloads(temp_dir)
    mp3s = sorted(
        (path for vid, path in existing_after.items() if vid in entry_ids),
        key=lambda p: p.name,
    )
    if not mp3s:
        sys.exit("No MP3 files produced — check that ffmpeg is installed.")
    return mp3s


# ---------------------------------------------------------------------------
# Thumbnails
# ---------------------------------------------------------------------------

_YT_THUMB_SIZES = ["maxresdefault", "sddefault", "hqdefault"]
_MIN_THUMB_BYTES = 8_000


def fetch_hires_thumbnail(video_id: str, dest_dir: Path) -> Path | None:
    """Try to download the highest-resolution YouTube thumbnail directly."""
    if not video_id:
        return None
    out = dest_dir / f"{video_id}_hires.jpg"
    for size in _YT_THUMB_SIZES:
        url = f"https://img.youtube.com/vi/{video_id}/{size}.jpg"
        try:
            urllib.request.urlretrieve(url, out)
            if out.stat().st_size >= _MIN_THUMB_BYTES:
                return out
        except (urllib.error.URLError, OSError):
            pass
    if out.exists():
        out.unlink(missing_ok=True)
    return None


def find_ydl_thumbnail(mp3_path: Path, info: dict) -> Path | None:
    """Find the thumbnail that yt-dlp wrote alongside the audio file."""
    stem_base = mp3_path.with_suffix("")
    image_exts = ("jpg", "jpeg", "png", "webp")

    for ext in image_exts:
        candidate = stem_base.with_suffix(f".{ext}")
        if candidate.exists():
            return candidate

    video_id = info.get("id", "")
    if video_id:
        for candidate in mp3_path.parent.iterdir():
            if candidate.suffix.lstrip(".") in image_exts and video_id in candidate.name:
                return candidate

    for candidate in mp3_path.parent.iterdir():
        if candidate.suffix.lstrip(".") in image_exts:
            return candidate

    return None


def get_thumbnail(mp3_path: Path, info: dict, temp_dir: Path) -> Path | None:
    video_id = info.get("id", "")
    hires = fetch_hires_thumbnail(video_id, temp_dir)
    if hires:
        return hires
    return find_ydl_thumbnail(mp3_path, info)


# ---------------------------------------------------------------------------
# Silence trimming
# ---------------------------------------------------------------------------

def bitrate_flags(bitrate: str) -> list[str]:
    if bitrate == "0":
        return ["-q:a", "0"]
    return ["-b:a", f"{bitrate}k"]


def trim_trailing_silence(ffmpeg: str, src: Path, dst: Path,
                           noise: str, min_silence: str, bitrate: str) -> None:
    filter_chain = (
        f"areverse,"
        f"silenceremove=start_periods=1"
        f":start_silence={min_silence}"
        f":start_threshold={noise},"
        f"areverse"
    )
    cmd = [
        ffmpeg, "-y",
        "-i", str(src),
        "-af", filter_chain,
        "-codec:a", "libmp3lame",
        *bitrate_flags(bitrate),
        "-map_metadata", "0",
        str(dst),
    ]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        print(f"\n[warn] ffmpeg error for {src.name}:\n{result.stderr[-800:]}", file=sys.stderr)
        shutil.copy2(src, dst)


# ---------------------------------------------------------------------------
# Tag resolution
# ---------------------------------------------------------------------------

def safe_str(value) -> str:
    return str(value).strip() if value is not None else ""


def year_from_upload_date(upload_date: str | None) -> str:
    if upload_date and re.match(r"\d{8}", upload_date):
        return upload_date[:4]
    return ""


def extract_regex_tags(stem: str, pattern) -> dict[str, str]:
    if pattern is None or not stem:
        return {}
    try:
        m = pattern.search(stem)
    except Exception as e:
        print(f"\n[warn] regex error: {e}", file=sys.stderr)
        return {}
    if not m:
        return {}
    return {k: v.strip() for k, v in m.groupdict().items() if v is not None}


def resolve_tags(mp3_path: Path, info: dict, flat_entry: dict,
                 title_regex, args: argparse.Namespace) -> dict[str, str]:
    yt_title = safe_str(info.get("title") or info.get("fulltitle") or flat_entry.get("title"))
    video_id  = safe_str(info.get("id") or flat_entry.get("id"))

    flat_index = flat_entry.get("playlist_index") or info.get("playlist_index")
    track_base = f"{int(flat_index):03d}" if flat_index else ""

    tags: dict[str, str] = {
        "title":        yt_title,
        "artist":       safe_str(info.get("artist") or ""),
        "album_artist": "",
        "album":        safe_str(info.get("playlist_title") or info.get("playlist") or ""),
        "track":        track_base,
        "year":         year_from_upload_date(info.get("upload_date")),
        "genre":        safe_str(info.get("genre") or ""),
        "url":          safe_str(info.get("webpage_url") or flat_entry.get("webpage_url") or ""),
        "id":           video_id,
    }

    virtual_stem = f"{track_base} - {yt_title} [{video_id}]" if track_base else mp3_path.stem

    regex_tags = extract_regex_tags(virtual_stem, title_regex)
    if title_regex and not regex_tags:
        print(f"\n[warn] regex did not match: {virtual_stem!r}", file=sys.stderr)
    elif regex_tags and args.verbose:
        print(f"    regex → {regex_tags}")

    for key, value in regex_tags.items():
        if key in tags and value:
            if key == "track" and value.isdigit():
                value = f"{int(value):03d}"
            tags[key] = value

    overrides = {
        "title":        args.title,
        "artist":       args.artist,
        "album_artist": args.album_artist,
        "album":        args.album,
        "track":        args.track,
        "year":         args.year,
        "genre":        args.genre,
    }
    for key, value in overrides.items():
        if value is not None:
            tags[key] = value.strip()

    return tags


# ---------------------------------------------------------------------------
# Filename generation
# ---------------------------------------------------------------------------

def build_output_filename(template: str, tags: dict[str, str]) -> str:
    try:
        name = template.format_map(tags)
    except (KeyError, ValueError) as e:
        print(f"\n[warn] filename template error ({e}), falling back to default", file=sys.stderr)
        name = DEFAULT_FILENAME_TEMPLATE.format_map(tags)
    return safe_filename(name) + ".mp3"


def safe_filename(name: str) -> str:
    return re.sub(r'[\\/:*?"<>|]', "_", name).strip()


# ---------------------------------------------------------------------------
# ID3 writing
# ---------------------------------------------------------------------------

def write_tags(dst: Path, tags: dict[str, str], thumbnail_path: Path | None) -> None:
    try:
        id3 = ID3(str(dst))
    except ID3NoHeaderError:
        id3 = ID3()

    id3.clear()

    field_map = {
        "title":        (TIT2, "TIT2"),
        "artist":       (TPE1, "TPE1"),
        "album_artist": (TPE2, "TPE2"),
        "album":        (TALB, "TALB"),
        "track":        (TRCK, "TRCK"),
        "year":         (TDRC, "TDRC"),
        "genre":        (TCON, "TCON"),
    }
    for key, (frame_cls, frame_id) in field_map.items():
        value = tags.get(key, "")
        if value:
            id3[frame_id] = frame_cls(encoding=3, text=value)

    if tags.get("url"):
        id3["COMM:url:eng"] = COMM(encoding=3, lang="eng", desc="url", text=tags["url"])

    if thumbnail_path and thumbnail_path.exists():
        suffix = thumbnail_path.suffix.lower().lstrip(".")
        mime = {"png": "image/png", "webp": "image/webp"}.get(suffix, "image/jpeg")
        with open(thumbnail_path, "rb") as img:
            id3["APIC:"] = APIC(encoding=0, mime=mime, type=3, desc="Cover", data=img.read())

    id3.save(str(dst), v2_version=3)


def print_tags(tags: dict[str, str]) -> None:
    label_map = [
        ("title",        "Title       "),
        ("artist",       "Artist      "),
        ("album_artist", "Album Artist"),
        ("album",        "Album       "),
        ("track",        "Track       "),
        ("year",         "Year        "),
        ("genre",        "Genre       "),
    ]
    for key, label in label_map:
        value = tags.get(key, "")
        if value:
            print(f"    {label}: {value}")


def load_info(mp3_path: Path) -> dict:
    json_path = mp3_path.with_suffix(".info.json")
    if json_path.exists():
        with open(json_path, encoding="utf-8") as f:
            return json.load(f)
    return {}


# ---------------------------------------------------------------------------
# Main pipeline
# ---------------------------------------------------------------------------

def main() -> None:
    args = parse_args()

    if not args.no_trim and not shutil.which(args.ffmpeg):
        sys.exit(
            f"ffmpeg not found ('{args.ffmpeg}'). "
            f"Install from https://ffmpeg.org/download.html, "
            f"pass --ffmpeg /path/to/ffmpeg, or use --no-trim."
        )

    title_regex = compile_regex(args.title_regex, args.regex_flags) if args.title_regex else None

    output_dir = Path(args.output_dir).expanduser()
    output_dir.mkdir(parents=True, exist_ok=True)

    if args.temp_dir:
        temp_dir = Path(args.temp_dir).expanduser()
        temp_dir.mkdir(parents=True, exist_ok=True)
        _temp_ctx = None
    else:
        _tmp_obj = tempfile.TemporaryDirectory(prefix="ytrim_")
        temp_dir = Path(_tmp_obj.name)
        _temp_ctx = _tmp_obj

    try:
        if args.verbose:
            br_label = "VBR best" if args.bitrate == "0" else f"{args.bitrate} kbps"
            print(f"\n{'='*60}")
            print(f"  Bitrate  : {br_label}")
            print(f"  Temp dir : {temp_dir.resolve()}")
            if args.temp_dir:
                print(f"  (persistent — re-running will reuse already-downloaded files)")
            print(f"{'='*60}\n")

        entries = get_playlist_entries(args.url, args.playlist_items, args.verbose)

        if args.ignore:
            before = len(entries)
            entries = [e for e in entries if e["id"] not in args.ignore]
            skipped = before - len(entries)
            if skipped:
                print(f"  Ignored      {skipped} track(s) (ignore list)")

        entries_by_id = {e["id"]: e for e in entries}

        mp3_files = download_entries(entries, temp_dir, args.bitrate, args.verbose)

        total_files = len(mp3_files)
        bar = None if args.verbose else ProgressBar(total_files, "Processing ")

        for i, mp3 in enumerate(mp3_files, 1):
            info = load_info(mp3)

            id_match = re.search(r"\[([A-Za-z0-9_\-]{11})\]$", mp3.stem)
            video_id  = id_match.group(1) if id_match else (info.get("id") or "")
            flat_entry = entries_by_id.get(video_id, {})

            tags = resolve_tags(mp3, info, flat_entry, title_regex, args)

            # Per-video overrides win over everything else
            per_track = args.overrides.get(video_id, {})
            if per_track:
                tags.update(per_track)
                if args.verbose:
                    print(f"\n  [{video_id}] applying overrides: {per_track}")

            out_name = build_output_filename(args.filename_template, tags)
            out_path = output_dir / out_name

            if out_path.exists() and not args.overwrite:
                if args.verbose:
                    print(f"\n  [{i}/{total_files}] skipping (exists): {out_name}")
                if bar:
                    bar.update(tags.get("title") or mp3.stem)
                continue

            if args.verbose:
                print(f"\n{'─'*60}")
                print(f"  [{i}/{total_files}] {mp3.stem}")

            if args.no_trim:
                shutil.copy2(mp3, out_path)
            else:
                trim_trailing_silence(args.ffmpeg, mp3, out_path,
                                      noise=args.noise, min_silence=args.min_silence,
                                      bitrate=args.bitrate)

            thumb = get_thumbnail(mp3, info, temp_dir)
            if not thumb and args.verbose:
                print(f"  [warn] thumbnail not found", file=sys.stderr)

            write_tags(out_path, tags, thumb)

            if args.verbose:
                print_tags(tags)
                print(f"  → {out_path}")

            if args.keep_temp:
                shutil.copy2(mp3, output_dir / ("_temp_" + mp3.name))

            if bar:
                bar.update(tags.get("title") or mp3.stem)

        if bar:
            print()

    finally:
        if _temp_ctx:
            _temp_ctx.cleanup()

    print(f"  Done — {output_dir.resolve()}")


if __name__ == "__main__":
    main()
