"""Freesound MCP server.

Tools:
  search_sounds  text search, filtered by licence, length and tags, optionally with
                 Freesound's musical analysis (tempo, key, note, loudness)
  get_sound      one sound's details and analysis
  fetch_sound    download a sound's high-quality preview into a folder, convert it to
                 WAV when ffmpeg is installed, and write its credit in a .json beside it
                 (the same record Valis's freesound_download writes, with more fields)

The API key is read from FREESOUND_API_KEY (or a .env file) and sent only to the
Freesound API in an Authorization header, never in a URL, so it cannot leak into an
error message. Previews are public files and are downloaded without it.
"""

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Optional

import httpx
from dotenv import load_dotenv
from fastmcp import FastMCP

load_dotenv()
FREESOUND_BASE_URL = "https://freesound.org/apiv2"

# Licence names as Freesound's filter takes them, with what each one allows.
LICENSES = {
    "cc0": {
        "filter": "Creative Commons 0",
        "name": "CC0 1.0",
        "url": "https://creativecommons.org/publicdomain/zero/1.0/",
        "attribution": False,
        "commercial": True,
    },
    "by": {
        "filter": "Attribution",
        "name": "CC BY",
        "url": "https://creativecommons.org/licenses/by/4.0/",
        "attribution": True,
        "commercial": True,
    },
    "by-nc": {
        "filter": "Attribution NonCommercial",
        "name": "CC BY-NC",
        "url": "https://creativecommons.org/licenses/by-nc/4.0/",
        "attribution": True,
        "commercial": False,
    },
    "sampling+": {
        "filter": "Sampling+",
        "name": "Sampling+",
        "url": "https://creativecommons.org/licenses/sampling+/1.0/",
        "attribution": True,
        "commercial": False,
    },
}
DEFAULT_LICENSES = ("cc0", "by")

BASIC_FIELDS = "id,name,tags,license,duration,previews,url,username,type,description,channels,samplerate"
ANALYSIS_FIELDS = (
    "bpm,bpm_confidence,note_name,note_midi,note_confidence,tonality,tonality_confidence,"
    "loudness,loopable,single_event"
)
SORTS = ("score", "duration_desc", "duration_asc", "created_desc", "created_asc",
         "downloads_desc", "downloads_asc", "rating_desc", "rating_asc")

mcp = FastMCP("freesound")


class FreesoundError(Exception):
    pass


def classify_license(value: Optional[str]) -> dict:
    """Map a licence as Freesound reports it (a name such as "Attribution" or a
    Creative Commons URL) to one of LICENSES, keeping the reported text."""
    text = (value or "").strip()
    low = text.lower().replace("%2b", "+")
    key = None
    if low == "creative commons 0" or "publicdomain/zero" in low:
        key = "cc0"
    elif low == "attribution noncommercial" or "/by-nc" in low:
        key = "by-nc"
    elif "sampling+" in low:
        key = "sampling+"
    elif low == "attribution" or "/licenses/by/" in low:
        key = "by"
    if key is None:
        return {"key": "unknown", "name": text or "unknown", "url": text if low.startswith("http") else "",
                "attribution": True, "commercial": False, "reported": text}
    info = {k: v for k, v in LICENSES[key].items() if k != "filter"}
    if low.startswith("http"):
        info["url"] = text
    info["key"] = key
    info["reported"] = text
    return info


def build_filter(licenses=None, min_duration=None, max_duration=None, tags=None, extra=None) -> str:
    """Freesound filter text: filtername:value pairs separated by spaces."""
    keys = list(licenses) if licenses else list(DEFAULT_LICENSES)
    unknown = [k for k in keys if k not in LICENSES]
    if unknown:
        raise FreesoundError(f"unknown licence {unknown}; use any of {sorted(LICENSES)}")
    names = [f'"{LICENSES[k]["filter"]}"' for k in keys]
    parts = ["license:" + (names[0] if len(names) == 1 else "(" + " OR ".join(names) + ")")]
    if min_duration is not None or max_duration is not None:
        lo = "*" if min_duration is None else f"{float(min_duration):g}"
        hi = "*" if max_duration is None else f"{float(max_duration):g}"
        parts.append(f"duration:[{lo} TO {hi}]")
    for tag in tags or []:
        tag = str(tag).strip()
        if tag:
            parts.append(f'tag:"{tag}"' if " " in tag else f"tag:{tag}")
    if extra:
        parts.append(str(extra).strip())
    return " ".join(parts)


def attribution(sound: dict, licence: dict) -> str:
    sid = sound.get("id")
    who = sound.get("username") or "unknown"
    line = f'"{sound.get("name", sid)}" by {who} (https://freesound.org/s/{sid}/), {licence["name"]}'
    if licence.get("url"):
        line += f" ({licence['url']})"
    return line


def _api_key() -> str:
    key = os.getenv("FREESOUND_API_KEY", "").strip()
    if not key:
        raise FreesoundError("FREESOUND_API_KEY is not set (put it in the environment or a .env file)")
    return key


def _client() -> httpx.AsyncClient:
    """The HTTP client. Tests replace this with one on a mock transport."""
    return httpx.AsyncClient(timeout=30.0, follow_redirects=True)


async def _api_get(path: str, params: Optional[dict] = None) -> dict:
    headers = {"Authorization": f"Token {_api_key()}"}
    async with _client() as client:
        try:
            response = await client.get(f"{FREESOUND_BASE_URL}{path}", params=params, headers=headers)
        except httpx.HTTPError as e:
            raise FreesoundError(f"request to Freesound failed: {type(e).__name__}") from None
    if response.status_code != 200:
        detail = ""
        try:
            body = response.json()
            detail = body.get("detail", "") if isinstance(body, dict) else ""
        except ValueError:
            pass
        raise FreesoundError(f"Freesound API returned {response.status_code} for {path}" + (f": {detail}" if detail else ""))
    try:
        return response.json()
    except ValueError:
        raise FreesoundError(f"Freesound API returned invalid JSON for {path}") from None


def _analysis(sound: dict) -> dict:
    return {k: sound[k] for k in ANALYSIS_FIELDS.split(",") if k in sound}


def format_sound(sound: dict, with_analysis: bool = False) -> dict:
    description = sound.get("description", "") or ""
    if len(description) > 200:
        description = description[:200] + "..."
    licence = classify_license(sound.get("license"))
    out = {
        "id": sound.get("id"),
        "name": sound.get("name"),
        "duration_seconds": sound.get("duration"),
        "description": description,
        "tags": sound.get("tags", []),
        "license": licence["name"],
        "license_url": licence["url"],
        "attribution_required": licence["attribution"],
        "commercial_use": licence["commercial"],
        "attribution": attribution(sound, licence),
        "file_type": sound.get("type"),
        "channels": sound.get("channels"),
        "sample_rate": sound.get("samplerate"),
        "uploader": sound.get("username"),
        "freesound_page": sound.get("url"),
        "preview_urls": sound.get("previews", {}),
    }
    if with_analysis:
        out["analysis"] = _analysis(sound)
    return out


async def search(query: str, max_results: int = 10, licenses=None, min_duration=None, max_duration=None,
                 tags=None, sort: str = "score", with_analysis: bool = False, extra_filter=None) -> dict:
    max_results = max(1, min(int(max_results), 50))
    if sort not in SORTS:
        raise FreesoundError(f"unknown sort '{sort}'; use one of {list(SORTS)}")
    params = {
        "query": query.strip(),
        "filter": build_filter(licenses, min_duration, max_duration, tags, extra_filter),
        "sort": sort,
        "page_size": max_results,
        "fields": BASIC_FIELDS + ("," + ANALYSIS_FIELDS if with_analysis else ""),
    }
    data = await _api_get("/search/", params)
    sounds = [format_sound(s, with_analysis) for s in data.get("results", [])]
    out = {
        "query": query,
        "filter": params["filter"],
        "total_found": data.get("count", 0),
        "results_returned": len(sounds),
        "sounds": sounds,
    }
    if data.get("next"):
        out["note"] = f"Showing the first {len(sounds)} of {data.get('count', 0)} results."
    if not sounds:
        out["message"] = f"No sounds found for '{query}' with filter {params['filter']}."
    return out


async def sound_details(sound_id: int) -> dict:
    data = await _api_get(f"/sounds/{int(sound_id)}/", {"fields": BASIC_FIELDS + "," + ANALYSIS_FIELDS})
    return format_sound(data, with_analysis=True)


def slug(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return s[:48].rstrip("-") or "sound"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 16), b""):
            h.update(chunk)
    return h.hexdigest()


def _ffmpeg() -> Optional[str]:
    return shutil.which("ffmpeg")


def convert_to_wav(source: Path, target: Path, sample_rate: int) -> None:
    """16-bit PCM WAV: the plain format every Valis and Downspout loader takes
    (Mosaic reads only 16-bit PCM or 32-bit float, and no WAVE_FORMAT_EXTENSIBLE)."""
    tmp = target.with_name(target.stem + ".part.wav")
    cmd = [_ffmpeg(), "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
           "-ar", str(int(sample_rate)), "-c:a", "pcm_s16le", "-map_metadata", "-1",
           "-fflags", "+bitexact", "-flags:a", "+bitexact", str(tmp)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        tmp.unlink(missing_ok=True)
        raise FreesoundError(f"ffmpeg could not convert {source.name}: {result.stderr.strip()[:300]}")
    os.replace(tmp, target)


def write_sidecar(audio: Path, record: dict) -> Path:
    """The credit record beside the file, <stem>.json, written atomically. Its first
    keys are those Valis's freesound_download writes, so either tool's files read alike."""
    path = audio.with_suffix(".json")
    tmp = path.with_name(path.name + ".part")
    tmp.write_text(json.dumps(record, indent=2) + "\n")
    os.replace(tmp, path)
    return path


async def fetch(sound_id: int, directory: str, name: Optional[str] = None, licenses=None,
                sample_rate: int = 48000, keep_preview: bool = False) -> dict:
    allowed = list(licenses) if licenses else list(DEFAULT_LICENSES)
    folder = Path(directory).expanduser()
    if not folder.is_absolute():
        raise FreesoundError("directory must be an absolute path (a song's samples/ folder, say)")
    sound = await _api_get(f"/sounds/{int(sound_id)}/", {"fields": BASIC_FIELDS + "," + ANALYSIS_FIELDS})
    licence = classify_license(sound.get("license"))
    if licence["key"] not in allowed:
        raise FreesoundError(
            f"sound {sound_id} is licensed {licence['name']}, which is not in the allowed licences {allowed}; "
            "pass licenses to accept it")
    previews = sound.get("previews") or {}
    preview_url = previews.get("preview-hq-ogg") or previews.get("preview-hq-mp3")
    if not preview_url:
        raise FreesoundError(f"sound {sound_id} has no high-quality preview")
    suffix = ".ogg" if preview_url == previews.get("preview-hq-ogg") else ".mp3"

    async with _client() as client:
        try:
            response = await client.get(preview_url)
        except httpx.HTTPError as e:
            raise FreesoundError(f"preview download failed: {type(e).__name__}") from None
    if response.status_code != 200 or not response.content:
        raise FreesoundError(f"preview download returned {response.status_code}")

    folder.mkdir(parents=True, exist_ok=True)
    stem = f"{slug(name or sound.get('name', ''))}-{int(sound_id)}"
    preview_path = folder / f"{stem}{suffix}"
    preview_path.write_bytes(response.content)

    notes = []
    kbps = "192 kbps Ogg" if suffix == ".ogg" else "128 kbps MP3"
    if _ffmpeg():
        final = folder / f"{stem}.wav"
        convert_to_wav(preview_path, final, sample_rate)
        if not keep_preview:
            preview_path.unlink()
        kind = f"16-bit WAV decoded from the {kbps} preview, not the original upload"
    else:
        final = preview_path
        kind = f"{kbps} preview, not the original upload"
        notes.append(f"ffmpeg is not installed, so the preview was kept as {suffix[1:]}. "
                     "Valis loads Ogg; Downspout samplers such as Mosaic need WAV.")

    digest = sha256_file(final)
    record = {
        # The keys Valis's freesound_download writes.
        "id": int(sound_id),
        "name": sound.get("name"),
        "author": sound.get("username"),
        "license": licence["reported"],
        "page": f"https://freesound.org/s/{int(sound_id)}/",
        "file": final.name,
        "kind": kind,
        # More for a song: what the licence allows, the credit line, the hash and the analysis.
        "license_name": licence["name"],
        "license_url": licence["url"],
        "attribution_required": licence["attribution"],
        "commercial_use": licence["commercial"],
        "attribution": attribution(sound, licence),
        "sha256": digest,
        "duration_seconds": sound.get("duration"),
        "analysis": _analysis(sound),
    }
    sidecar = write_sidecar(final, record)
    out = dict(record)
    out["path"] = str(final)
    out["credit_file"] = str(sidecar)
    out["valis"] = f'val:file "samples/{final.name}" ; val:sha256 "{digest}"'
    if notes:
        out["notes"] = notes
    return out


async def _tool(coro) -> dict:
    try:
        return await coro
    except FreesoundError as e:
        return {"error": str(e)}


@mcp.tool()
async def search_sounds(query: str, max_results: int = 10, licenses: Optional[list[str]] = None,
                        min_duration: Optional[float] = None, max_duration: Optional[float] = None,
                        tags: Optional[list[str]] = None, sort: str = "score", with_analysis: bool = False,
                        filter: Optional[str] = None) -> dict:
    """
    Search Freesound for sounds.

    Args:
        query: Search terms, e.g. "rain on tin roof", "tabla", "vinyl crackle"
        max_results: Number of results (1-50, default 10)
        licenses: Licences to accept: "cc0", "by" (credit needed), "by-nc" (non-commercial),
            "sampling+". Default ["cc0", "by"], which a released track can use.
        min_duration, max_duration: Length bounds in seconds
        tags: Tags every result must have
        sort: score, duration_desc, duration_asc, created_desc, created_asc,
            downloads_desc, downloads_asc, rating_desc or rating_asc
        with_analysis: Add Freesound's analysis: bpm, note_name, note_midi, tonality
            (e.g. "C minor"), loudness (LUFS), loopable, single_event, with confidences
        filter: Extra Freesound filter text, e.g. "bpm:[118 TO 122]", "note_name:A",
            "loopable:true", "single_event:true"

    Returns:
        Sounds with licence, attribution text, page and preview URLs.
    """
    return await _tool(search(query, max_results, licenses, min_duration, max_duration, tags, sort,
                              with_analysis, filter))


@mcp.tool()
async def get_sound(sound_id: int) -> dict:
    """
    One Freesound sound: details, licence, attribution text and analysis
    (bpm, note, tonality, loudness, loopable, single_event).
    """
    return await _tool(sound_details(sound_id))


@mcp.tool()
async def fetch_sound(sound_id: int, directory: str, name: Optional[str] = None,
                      licenses: Optional[list[str]] = None, sample_rate: int = 48000,
                      keep_preview: bool = False) -> dict:
    """
    Download a sound's high-quality preview (Ogg, about 192 kbps) into a folder and
    record its credit.

    With ffmpeg installed the preview becomes a 16-bit WAV at sample_rate, which Valis
    and Downspout samplers (Mosaic, Campione) load. Its credit goes in <name>-<id>.json
    beside it, the record Valis's freesound_download writes (id, name, author, license,
    page, file, kind) plus licence terms, an attribution line, sha256 and analysis.
    The full-quality original needs OAuth2 and is not fetched.

    Args:
        sound_id: Freesound sound id
        directory: Absolute path of the folder to write into (created if missing),
            normally a song's samples/ folder
        name: Short name for the file; default the sound's name. The file is
            <name>-<id>.wav
        licenses: Licences to accept, as in search_sounds; default ["cc0", "by"].
            A sound under any other licence is refused.
        sample_rate: WAV sample rate (default 48000)
        keep_preview: Keep the downloaded Ogg beside the WAV

    Returns:
        path, sha256, the credit entry and a Valis snippet (val:file, val:sha256).
    """
    return await _tool(fetch(sound_id, directory, name, licenses, sample_rate, keep_preview))


def main() -> None:
    parser = argparse.ArgumentParser(description="Freesound MCP server")
    parser.add_argument("--transport", choices=["stdio", "streamable-http", "sse"], default="stdio")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    if args.transport == "stdio":
        mcp.run(transport="stdio")
    else:
        mcp.run(transport=args.transport, host=args.host, port=args.port)


if __name__ == "__main__":
    main()
