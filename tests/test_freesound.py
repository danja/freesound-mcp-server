"""Tests for the Freesound MCP server, against a mock Freesound API (no network, no key)."""

import json
import shutil
import struct
import subprocess

import httpx
import pytest
from fastmcp import Client

from freesound_mcp_server import freesound as fs

KEY = "test-key-not-real-0123456789"
OGG_BYTES = b"OggS fake preview bytes"


def sound(sid=1234, license="Creative Commons 0", **extra):
    base = {
        "id": sid,
        "name": "Rain on Tin Roof.wav",
        "tags": ["rain", "roof"],
        "license": license,
        "duration": 12.5,
        "previews": {
            "preview-hq-ogg": f"https://cdn.freesound.org/previews/1/{sid}_hq.ogg",
            "preview-hq-mp3": f"https://cdn.freesound.org/previews/1/{sid}_hq.mp3",
        },
        "url": f"https://freesound.org/people/someone/sounds/{sid}/",
        "username": "someone",
        "type": "wav",
        "description": "Rain recorded under a shed roof.",
        "channels": 2,
        "samplerate": 44100,
        "bpm": 0,
        "note_name": "A4",
        "note_midi": 69,
        "tonality": "A minor",
        "loudness": -23.5,
        "loopable": True,
        "single_event": False,
    }
    base.update(extra)
    return base


class Api:
    """A mock Freesound: records every request and answers from a table of sounds."""

    def __init__(self, sounds=None, status=200, preview=OGG_BYTES):
        self.sounds = {s["id"]: s for s in (sounds or [sound()])}
        self.status = status
        self.preview = preview
        self.requests = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        if request.url.host == "cdn.freesound.org":
            return httpx.Response(200, content=self.preview)
        if self.status != 200:
            return httpx.Response(self.status, json={"detail": "Invalid token."})
        path = request.url.path
        if path == "/apiv2/search/":
            results = list(self.sounds.values())
            return httpx.Response(200, json={"count": 40, "next": "https://x/next", "results": results})
        if path.startswith("/apiv2/sounds/"):
            sid = int(path.rstrip("/").split("/")[-1])
            if sid in self.sounds:
                return httpx.Response(200, json=self.sounds[sid])
            return httpx.Response(404, json={"detail": "Not found."})
        return httpx.Response(404)


@pytest.fixture
def api(monkeypatch):
    mock = Api()
    monkeypatch.setenv("FREESOUND_API_KEY", KEY)
    monkeypatch.setattr(fs, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(mock)))
    return mock


@pytest.fixture
def no_ffmpeg(monkeypatch):
    monkeypatch.setattr(fs, "_ffmpeg", lambda: None)


# Filters and licences

def test_default_filter_accepts_only_cc0_and_attribution():
    assert fs.build_filter() == 'license:("Creative Commons 0" OR "Attribution")'


def test_filter_combines_licence_length_tags_and_extra():
    text = fs.build_filter(["cc0"], 0.5, None, ["field-recording", "tin roof"], "bpm:[118 TO 122]")
    assert text == ('license:"Creative Commons 0" duration:[0.5 TO *] tag:field-recording '
                    'tag:"tin roof" bpm:[118 TO 122]')
    assert fs.build_filter(["by"], None, 3).endswith("duration:[* TO 3]")


def test_unknown_licence_is_refused():
    with pytest.raises(fs.FreesoundError):
        fs.build_filter(["gpl"])


@pytest.mark.parametrize("reported,key,commercial,credit", [
    ("Creative Commons 0", "cc0", True, False),
    ("http://creativecommons.org/publicdomain/zero/1.0/", "cc0", True, False),
    ("Attribution", "by", True, True),
    ("https://creativecommons.org/licenses/by/4.0/", "by", True, True),
    ("http://creativecommons.org/licenses/by/3.0/", "by", True, True),
    ("Attribution NonCommercial", "by-nc", False, True),
    ("https://creativecommons.org/licenses/by-nc/4.0/", "by-nc", False, True),
    ("http://creativecommons.org/licenses/sampling+/1.0/", "sampling+", False, True),
    ("Something Else", "unknown", False, True),
])
def test_licences_are_classified_from_names_and_urls(reported, key, commercial, credit):
    info = fs.classify_license(reported)
    assert info["key"] == key
    assert info["commercial"] is commercial
    assert info["attribution"] is credit
    if reported.startswith("http"):
        assert info["url"] == reported


# Search and details

async def test_search_sends_the_key_in_a_header_and_the_filter(api):
    out = await fs.search("rain", max_results=5, tags=["rain"], with_analysis=True)
    request = api.requests[0]
    assert request.url.path == "/apiv2/search/"
    assert request.headers["authorization"] == f"Token {KEY}"
    assert KEY not in str(request.url)
    params = request.url.params
    assert params["query"] == "rain"
    assert params["page_size"] == "5"
    assert params["filter"] == 'license:("Creative Commons 0" OR "Attribution") tag:rain'
    assert "tonality" in params["fields"] and "note_name" in params["fields"]
    first = out["sounds"][0]
    assert first["license"] == "CC0 1.0" and first["commercial_use"] is True
    assert first["analysis"]["tonality"] == "A minor"
    assert first["attribution"].startswith('"Rain on Tin Roof.wav" by someone (https://freesound.org/s/1234/)')
    assert out["total_found"] == 40 and "note" in out


async def test_search_without_analysis_does_not_ask_for_it(api):
    out = await fs.search("rain")
    assert "tonality" not in api.requests[0].url.params["fields"]
    assert "analysis" not in out["sounds"][0]


async def test_results_are_capped_and_sort_is_checked(api):
    await fs.search("rain", max_results=500)
    assert api.requests[0].url.params["page_size"] == "50"
    with pytest.raises(fs.FreesoundError):
        await fs.search("rain", sort="loudest")


async def test_a_missing_key_is_reported_without_a_request(api, monkeypatch):
    monkeypatch.delenv("FREESOUND_API_KEY")
    with pytest.raises(fs.FreesoundError, match="FREESOUND_API_KEY"):
        await fs.search("rain")
    assert api.requests == []


async def test_an_api_error_names_the_status_but_never_the_key(api):
    api.status = 401
    with pytest.raises(fs.FreesoundError) as e:
        await fs.search("rain")
    assert "401" in str(e.value) and KEY not in str(e.value)


async def test_get_sound_includes_analysis(api):
    out = await fs.sound_details(1234)
    assert api.requests[0].url.path == "/apiv2/sounds/1234/"
    assert out["analysis"]["note_midi"] == 69 and out["analysis"]["loopable"] is True


# Fetch

async def test_fetch_without_ffmpeg_keeps_the_preview_and_writes_its_credit_beside_it(api, no_ffmpeg, tmp_path):
    out = await fs.fetch(1234, str(tmp_path / "samples"))
    kept = tmp_path / "samples" / "rain-on-tin-roof-wav-1234.ogg"
    assert kept.read_bytes() == OGG_BYTES
    assert out["path"] == str(kept)
    assert out["sha256"] == fs.sha256_file(kept)
    assert out["valis"] == f'val:file "samples/{kept.name}" ; val:sha256 "{out["sha256"]}"'
    assert any("ffmpeg" in n for n in out["notes"])
    preview = api.requests[1]
    assert preview.url.host == "cdn.freesound.org" and "authorization" not in preview.headers
    record = json.loads((tmp_path / "samples" / "rain-on-tin-roof-wav-1234.json").read_text())
    assert out["credit_file"] == str(tmp_path / "samples" / "rain-on-tin-roof-wav-1234.json")
    # The record Valis's freesound_download writes comes first, unchanged in meaning.
    assert list(record)[:7] == ["id", "name", "author", "license", "page", "file", "kind"]
    assert record["id"] == 1234 and record["author"] == "someone" and record["file"] == kept.name
    assert record["license"] == "Creative Commons 0" and record["page"] == "https://freesound.org/s/1234/"
    assert record["kind"] == "192 kbps Ogg preview, not the original upload"
    assert record["license_name"] == "CC0 1.0" and record["commercial_use"] is True
    assert record["sha256"] == out["sha256"] and record["analysis"]["tonality"] == "A minor"
    assert sorted(p.name for p in (tmp_path / "samples").iterdir()) == ["rain-on-tin-roof-wav-1234.json", kept.name]


async def test_refetching_rewrites_the_same_files(api, no_ffmpeg, tmp_path):
    api.sounds[77] = sound(77, "http://creativecommons.org/licenses/by/3.0/", name="Tabla Na")
    folder = str(tmp_path)
    await fs.fetch(1234, folder)
    tabla = await fs.fetch(77, folder, name="tabla na")
    await fs.fetch(1234, folder)
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "rain-on-tin-roof-wav-1234.json", "rain-on-tin-roof-wav-1234.ogg", "tabla-na-77.json", "tabla-na-77.ogg"]
    record = json.loads((tmp_path / "tabla-na-77.json").read_text())
    assert record["attribution_required"] is True
    assert record["license"] == "http://creativecommons.org/licenses/by/3.0/"
    assert record["license_url"] == record["license"]
    assert tabla["attribution"] == ('"Tabla Na" by someone (https://freesound.org/s/77/), CC BY '
                                    '(http://creativecommons.org/licenses/by/3.0/)')


async def test_non_commercial_sounds_are_refused_unless_accepted(api, no_ffmpeg, tmp_path):
    api.sounds[9] = sound(9, "Attribution NonCommercial")
    with pytest.raises(fs.FreesoundError, match="BY-NC"):
        await fs.fetch(9, str(tmp_path))
    assert list(tmp_path.iterdir()) == []
    out = await fs.fetch(9, str(tmp_path), licenses=["by-nc"])
    assert out["commercial_use"] is False


async def test_fetch_needs_an_absolute_directory(api, no_ffmpeg):
    with pytest.raises(fs.FreesoundError, match="absolute"):
        await fs.fetch(1234, "samples")
    assert api.requests == []


def wav_header(path):
    data = path.read_bytes()
    assert data[:4] == b"RIFF" and data[8:12] == b"WAVE"
    pos = 12
    while pos < len(data):
        cid, size = data[pos:pos + 4], struct.unpack("<I", data[pos + 4:pos + 8])[0]
        if cid == b"fmt ":
            fmt, channels, rate = struct.unpack("<HHI", data[pos + 8:pos + 16])
            bits = struct.unpack("<H", data[pos + 22:pos + 24])[0]
            return fmt, channels, rate, bits
        pos += 8 + size + (size & 1)
    raise AssertionError("no fmt chunk")


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg is not installed")
async def test_with_ffmpeg_the_preview_becomes_a_plain_16_bit_wav(api, tmp_path):
    ogg = tmp_path / "tone.ogg"
    made = subprocess.run(["ffmpeg", "-nostdin", "-loglevel", "error", "-f", "lavfi", "-i",
                           "sine=frequency=440:duration=1:sample_rate=44100", "-ac", "2", str(ogg)])
    if made.returncode != 0:
        pytest.skip("this ffmpeg cannot write Ogg")
    api.preview = ogg.read_bytes()
    out = await fs.fetch(1234, str(tmp_path / "samples"))
    wav = tmp_path / "samples" / "rain-on-tin-roof-wav-1234.wav"
    assert out["path"] == str(wav) and wav.exists()
    assert not (tmp_path / "samples" / "rain-on-tin-roof-wav-1234.ogg").exists()
    record = json.loads((tmp_path / "samples" / "rain-on-tin-roof-wav-1234.json").read_text())
    assert record["file"] == wav.name and record["kind"].startswith("16-bit WAV decoded from the 192 kbps Ogg")
    assert wav_header(wav) == (1, 2, 48000, 16)   # PCM, not WAVE_FORMAT_EXTENSIBLE: Mosaic loads it
    assert out["sha256"] == fs.sha256_file(wav)
    again = await fs.fetch(1234, str(tmp_path / "samples"))
    assert again["sha256"] == out["sha256"]       # bit-exact, so a song's val:sha256 stays valid


# The MCP surface

async def test_the_server_offers_three_tools_and_errors_come_back_as_data(api):
    async with Client(fs.mcp) as client:
        names = sorted(t.name for t in await client.list_tools())
        assert names == ["fetch_sound", "get_sound", "search_sounds"]
        result = await client.call_tool("search_sounds", {"query": "rain", "licenses": ["gpl"]})
        assert "unknown licence" in result[0].text
        result = await client.call_tool("get_sound", {"sound_id": 1234})
        assert json.loads(result[0].text)["analysis"]["tonality"] == "A minor"
