# Freesound MCP Server

A Model Context Protocol (MCP) server that integrates with [Freesound.org](https://freesound.org), enabling AI agents to search and discover audio content for video editing and content creation workflows.

## Features

The Freesound MCP Server enables AI assistants to:

- **Search Audio Content**: Find sound effects, ambient sounds, and music loops using natural language queries
- **Access Metadata**: Get detailed information about audio files including duration, tags, licensing, and descriptions
- **Preview Content**: Access preview URLs for immediate audio playback evaluation
- **License Compliance**: Retrieve licensing information to ensure proper attribution and usage rights

## Installation

### Prerequisites

You will need to obtain a Freesound API key:

1. Create an account at [Freesound.org](https://freesound.org)
2. Apply for an API key at [https://freesound.org/api/apply/](https://freesound.org/api/apply/)
3. Once approved, note your API key for configuration

### Docker Installation (Recommended)

The easiest way to run the Freesound MCP Server is using Docker. No local Python installation required.


#### Setup

1. Clone the repository:
```bash
git clone https://github.com/johnkimdw/freesound-mcp-server.git
cd freesound-mcp-server
```

2. Build docker image:
```bash
docker build -t freesound-mcp .  
```


#### Claude Desktop

Add the following configuration to your Claude Desktop config file:

**macOS**: `~/Library/Application Support/Claude/claude_desktop_config.json`
**Windows**: `%APPDATA%/Claude/claude_desktop_config.json`

```json
{
  "mcpServers": {
    "freesound": {
      "command": "docker",
      "args": [
        "run",
        "-i",
        "--rm",
        "-e",
        "FREESOUND_API_KEY",
        "freesound-mcp"
      ],
      "env": {
        "FREESOUND_API_KEY": "<YOUR_FREESOUND_API_KEY>"
      }
    }
  }
}
```

`fetch_sound` writes into the container's own filesystem, so mount the folders it should write to
at the same path (add `"-v", "/home/you/songs:/home/you/songs"` to `args`).

### Local Installation

If you prefer not to use Docker, you can install and run the server locally using Python and uv.

#### Requirements

- Python 3.10+
- [uv](https://github.com/astral-sh/uv) package manager

#### Setup

1. Clone the repository:
```bash
git clone https://github.com/johnkimdw/freesound-mcp-server.git
cd freesound-mcp-server
```

2. Install dependencies:
```bash
uv sync
```

3. Set your API key, either in the environment or in a `.env` file in the repository root
   (git ignores it; the server finds it wherever it is started from):
```bash
echo "FREESOUND_API_KEY=your_api_key_here" > .env
```

4. Install `ffmpeg` if `fetch_sound` should write WAV files (`sudo apt install ffmpeg`).

#### Claude Code Configuration

With the key in `.env`, nothing secret goes into the Claude configuration:

```bash
claude mcp add --scope user freesound -- uv --directory /path/to/freesound-mcp-server run freesound-mcp
```

#### Claude Desktop Configuration

```json
{
  "mcpServers": {
    "freesound": {
      "command": "/path/to/uv",
      "args": [
        "--directory",
        "/path/to/freesound-mcp-server",
        "run",
        "freesound-mcp"
      ],
      "env": {
        "FREESOUND_API_KEY": "<YOUR_FREESOUND_API_KEY>"
      }
    }
  }
}
```

## Usage

Once configured, you can interact with the Freesound MCP Server through your AI assistant. Here are some example queries:

- "Find thunder sound effects for a storm scene"
- "Search for ambient city sounds under 30 seconds"
- "Look for piano music loops with Creative Commons licensing"
- "Find dog barking sound effects"
- "Search for ocean waves background audio"

## Available Tools

### search_sounds

Search Freesound. Only sounds a released track can use are returned unless you ask for more:
the default licences are CC0 and CC BY (credit needed).

**Parameters:**
- `query` (string, required): search terms, e.g. `"rain on tin roof"`
- `max_results` (integer): 1-50, default 10
- `licenses` (list): any of `"cc0"`, `"by"`, `"by-nc"` (non-commercial), `"sampling+"`; default `["cc0", "by"]`
- `min_duration`, `max_duration` (number): length bounds in seconds
- `tags` (list): tags every result must have
- `sort` (string): `score` (default), `duration_desc`, `duration_asc`, `created_desc`, `created_asc`,
  `downloads_desc`, `downloads_asc`, `rating_desc`, `rating_asc`
- `with_analysis` (boolean): add Freesound's analysis: `bpm`, `note_name`, `note_midi`, `tonality`
  (such as `"C minor"`), `loudness` (LUFS), `loopable`, `single_event`, with their confidences
- `filter` (string): extra Freesound filter text, e.g. `"bpm:[118 TO 122]"`, `"note_name:A"`,
  `"loopable:true"`, `"single_event:true"`

**Returns:** for each sound its name, length, tags, licence (name, URL, whether credit is needed
and whether commercial use is allowed), a ready-made attribution line, uploader, page and preview URLs.

### get_sound

`sound_id` (integer): one sound's details, licence, attribution line and analysis.

### fetch_sound

Downloads a sound's high-quality preview (Ogg, about 192 kbps) into a folder and records its credit.

- `sound_id` (integer, required)
- `directory` (string, required): absolute path, created if missing; normally a song's `samples/` folder
- `name` (string): short name for the file, default the sound's name; the file is `<name>-<id>.wav`
- `licenses` (list): as for `search_sounds`; a sound under any other licence is refused
- `sample_rate` (integer): default 48000
- `keep_preview` (boolean): keep the Ogg beside the WAV

With `ffmpeg` installed the preview is converted to a 16-bit PCM WAV, the plain format that Valis
and the Downspout samplers (Mosaic, Campione) load, and the conversion is bit-exact, so fetching
again gives the same file. Without ffmpeg the Ogg is kept (Valis can load it; Mosaic cannot).

Each fetch writes the sound's credit beside it as `<name>-<id>.json`. Its first keys (`id`, `name`,
`author`, `license`, `page`, `file`, `kind`) are the record [Valis](https://github.com/danja/valis)'s
own `freesound_download` writes, so files fetched by either read alike. After them come the licence
name and URL, whether credit is needed and commercial use allowed, the attribution line, the file's
`sha256` and the analysis. The reply also has a Valis snippet,
`val:file "samples/<file>" ; val:sha256 "<hash>"`.

The full-quality original needs OAuth2 and is not fetched.

## Development

### Building from Source

```bash
# Clone the repository
git clone https://github.com/danja/freesound-mcp-server.git
cd freesound-mcp-server

# Install dependencies
uv sync

# Run tests (a mock Freesound: no network or key needed)
uv run pytest

# Build Docker image
docker build -t freesound-mcp .
```

### Testing

Use the MCP Inspector for detailed debugging:

```bash
npx @modelcontextprotocol/inspector uv run freesound-mcp
```

## Licensing and Attribution

The Freesound API is free for non-commercial use only; commercial use of the API needs an
agreement with Freesound. Sounds keep their own licences: CC0 needs nothing, CC BY needs a credit,
CC BY-NC allows no commercial use. `fetch_sound` writes the credit for you in a `.json` beside each file.

This MCP server respects Freesound.org's terms of service and API usage guidelines. All audio content retrieved through this server:

- Originates from Freesound.org and is subject to their licensing terms
- Requires proper attribution as specified by individual file licenses
- Should be used in compliance with Creative Commons and other applicable licenses

**Important**: Always review the licensing information provided with each audio file to ensure compliance with attribution requirements and usage restrictions.

## Error Handling

The server includes comprehensive error handling for common scenarios:

- **Invalid API Key**: Clear error messages when authentication fails
- **Rate Limiting**: Automatic handling of API rate limits with appropriate error responses
- **Network Issues**: Timeout handling and connection error management
- **Invalid Queries**: Input validation and sanitization

## Configuration

### Environment Variables

- `FREESOUND_API_KEY` (required): Your Freesound.org API key

### Advanced Configuration

For advanced users, additional configuration options are available through command-line arguments:

```bash
uv run freesound-mcp --help
```

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

The audio content accessed through this server is provided by Freesound.org and is subject to individual Creative Commons and other open licenses as specified by content creators.
