# Binrunner: MCP server for Avid Media Composer

An assistant editor for Avid Media Composer on macOS, run by your AI agent over MCP. Written by a working
reality-TV editor.

**It runs the bins. You run the cut.**

Binrunner gives an AI agent (Claude, or any MCP client) the jobs an assistant editor does around a Media Composer
project: morning dailies checks, media audits, bin hygiene, pulls, versioning cuts, notes onto locators, exports,
cue sheets, legal logs, conform checks, turnover packages, online cleanup, bite ledgers. It reads Avid's own bin
files directly and uses Media Composer's local API when Avid is open.

> **Status: 0.1, early release.** Built and tested on one Mac (Apple silicon, macOS, Media Composer 2026.8) against
> real reality-TV projects. Other Media Composer versions are untested. Read the safety rules before you let it write.

Binrunner is an independent project. It is not made, endorsed or supported by Avid Technology. Avid and Media
Composer are trademarks of Avid Technology, Inc.

## What makes it different
- **It writes bins Avid opens.** Pulls, string-outs, group clips and cleaned-up online copies are written as real
  `.avb` bins, then verified by reading the saved bin back. No keystroke macros, no screen scraping.
- **Plan first, always.** Every tool that can change anything returns a plan by default (`apply=false`). It acts
  only when asked, only in a project you named as a sandbox, and only while Avid is idle.
- **AE vocabulary.** Tools are named and scoped like the jobs on an AE's list, not like API calls.

## Questions
**Is there an MCP server for Avid Media Composer on a Mac?** This is one. It works on the project's bin files
directly and, when Media Composer is open, through its local API.

**Do I need Avid's SDK or a partner agreement?** No. Binrunner uses your own installed Media Composer and your own
project files. Avid does not document or support this use; see [COMPATIBILITY.md](COMPATIBILITY.md).

**Does my footage leave my machine?** Binrunner does not upload media, bins or transcripts. Transcription and the
speaker model run locally, and so does the picture model. Two things go online: `music_registry` asks YouTube for the
public title of a video ID it finds in a music file name, and the local models are
downloaded from Hugging Face the first time they are used: `picture_index` (about 600 MB), the `picture_search`
second check (about 3.5 GB) and `sound_tags`. What your MCP client (the AI you connect) does with tool results is up to that client.

**Will it change my show?** Not unless you set up a sandbox copy and say `apply`. Every write is planned first,
confirmed by you in the client, and checked by reading the saved bin back.

**Windows?** Not built and not tested.

## Requirements
- macOS with Media Composer (tested: 2026.8 on Apple silicon; see [COMPATIBILITY.md](COMPATIBILITY.md) for what
  that means, other versions, and what still works if Avid's local API changes). Bin and file tools work without
  Avid running.
- Python 3.11+
- `ffmpeg` / `ffprobe` on PATH (`brew install ffmpeg`) for audio sync, exports and media prep.
- Optional: [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (`whisper-cli` + a ggml model) for `transcribe`.
- Optional: `pip install 'binrunner[picture]'` (PyTorch + open_clip, about 900 MB) for `picture_index`, `picture_search` and `sound_tags`.

## Install
```sh
python3 -m venv ~/.binrunner/venv
~/.binrunner/venv/bin/pip install git+https://github.com/zombiexla-hub/binrunner.git
~/.binrunner/venv/bin/binrunner-setup
```
`binrunner-setup` writes `~/.binrunner/config.yaml` (read-only defaults) and extracts Media Composer's local API
schema from **your own installed copy** into `~/.binrunner/mcapi/`. No Avid schema, SDK or binary content ships with
Binrunner. Re-run it with `--force` after a Media Composer update.

Add it to your MCP client:
```sh
claude mcp add binrunner -- ~/.binrunner/venv/bin/binrunner-mcp          # Claude Code
```
Claude Desktop (`claude_desktop_config.json`):
```json
{"mcpServers": {"binrunner": {"command": "/Users/YOU/.binrunner/venv/bin/binrunner-mcp"}}}
```
Then ask: *"Run the dailies report on MyShow."*

## Configure
`~/.binrunner/config.yaml` (environment variables `BINRUNNER_<KEY>` override it):

| key | default | what it does |
|---|---|---|
| `write_projects` | `[]` | Project folder names Binrunner may write bins in. **Empty = read-only.** |
| `deny` | network mounts | Folders Binrunner never reads or walks. |
| `network` | network mounts | Linked media here is flagged as a crash risk (exports die when a share drops). |
| `project_roots` | `~/Documents/Avid Projects` | Where Avid projects live. |
| `transcripts` | `~/Movies/Binrunner Transcripts` | `<project>/<Interview>-transcript.timing.jsonl` files. |
| `speech_index` | `~/.binrunner/speech` | Where `speech_index` keeps footage transcripts and `<show>/index.json`. |
| `picture_index` | `~/.binrunner/picture` | Where `picture_index` keeps frame embeddings, thumbnails and `<show>/index.json`. |
| `picture_step_s`, `picture_max_frames` | `4`, `150` | One frame every N seconds; at most this many frames per source (a long interview is spread thinner). |
| `picture_floor` | `0.225` | Score a frame must reach to count as found (for the default model). Lower finds more and lets more junk in. |
| `picture_model`, `picture_weights` | `ViT-B-32`, `laion2b_s34b_b79k` | The open_clip model. Changing it means indexing again. |
| `speaker_embedding_model` | `~/.binrunner/models/speaker/3dspeaker_speech_eres2net_sv_en_voxceleb_16k.onnx` | A sherpa-onnx speaker embedding model for `speakers`. |
| `speech_exclude_bins` | `MUSIC\|SFX\|SOUND ?EFFECTS` | Regex on the bin path: bins `speech_index` leaves out. |
| `whisper_cli`, `whisper_model` | `whisper-cli`, none | Engine for `transcribe` and `paper_cut_in`. |
| `stringout_template_bin`, `stringout_template` | none, `STRINGOUT_TEMPLATE` | An Avid-made sequence (V1, A1, A2) that `paper_cut_in` copies the sequence format from. Without a bin path it is looked up in the interviews bin. |
| `outputs` | `~/Movies/Binrunner Outputs` | Where exports land. |
| `protoset` | `~/.binrunner/mcapi/mcapi.protoset` | API schema written by `binrunner-setup`. |

House rules (bin layout, naming, track lanes, cast, legal flags) live in a per-show **bible**:
`~/.binrunner/bibles/<project>.yaml`. Start from `examples/show.example.yaml` and `examples/_house.example.yaml`.

### Setting up a write sandbox
1. In Finder, duplicate your Avid project folder and give it a new name, e.g. `MyShow_BR`. The copy shares the
   original's media; nothing is duplicated.
2. Add `write_projects: [MyShow_BR]` to the config.
3. Open `MyShow_BR` in Media Composer when you want Binrunner to write. Your real project is never a write target.

`output` (exports) may run on any open project: it never writes bins. It uses two Avid export settings you create
once in Media Composer: **BR Preview** (fast intermediate; Binrunner burns the sequence timecode into an H.264 for
review) and **BR Master** (your delivery codec, no burn).

## Tools
**Read-only** (never change a bin; bins are read from private copies):

| tool | job |
|---|---|
| `status`, `list_projects`, `list_bins`, `read_bin`, `where_is`, `open_bins` | What is in the project, and what Avid has open. `status` also says whether your Media Composer version was tested (`compat`). |
| `what_changed` | Added / removed / renamed / modified items since the last check. |
| `media_check` | Online/offline audit: linked files by path, managed MXF by UMID. |
| `bin_lint` | Bins against the bible: missing bins, crowded CURRENT CUT, naming, ghost clips, risky media, interrupted saves. |
| `dailies_report` | The morning report: problems first, then worth a look, then ready. |
| `pair_check` | Original + instrumental song pairs and their measured sync. |
| `transcript_tracker` | Which interviews are transcribed, missing or late. |
| `handoff_notes` | End-of-shift handoff from Binrunner's own run log. |
| `conform_check` | Can this cut be onlined and delivered as it stands? |
| `cue_sheet` | Music cue sheet from a cut (CSV + Markdown). |
| `legal_log` | Legal flags located in the cut, cast releases, third-party items. |
| `act_timing` | Act lengths and TRT against the format sheet. |
| `turnover_sound` | Per-track lane check before a sound turnover. |
| `bible_keep` | Proposes bible edits where the project drifted (never applied). |
| `music_registry` | What each music file is; the cue sheet's source of truth. |
| `bite_ledger` | Every interview bite a cut uses, where else it has been used, and its words. |
| `paper_cut_in` | A paper cut (interview + quote per bite) becomes a string-out in a new bin. In and out are placed from the quoted words in the source audio, each start and ending is confirmed by a re-listen, and every bite gets a cut-in marker. |
| `stringout` | Topic string-out: every bite where the cast talks about a subject, found in the transcripts and cut clean from the words, as one sequence in a new bin. |
| `speech_index` | Makes all footage searchable by what is said: every clip with audio, grouped by its original source file, transcribed in the background. Interviews already transcribed are reused. |
| `speakers` | Tells the cast member from the interviewer in each interview by voice (local model), so pulls, string-outs and searches drop interviewer lines. Needs `pip install sherpa-onnx soundfile` and a speaker embedding model. |
| `speech_search` | Find any spoken line in the interviews and the indexed footage: clip, bins, time into the clip, the line and the lines around it. A word of up to 3 letters finds itself and its own forms ("mom" is not "moment", "cry" finds "crying" and not "crystal"); `cry*` matches the start of a word. A single word skips set phrases ("oh my god", "mind your business"); quote the phrase to find them. Sung lyrics are left out; words over music that may be talk or a record's vocals are kept, marked `over_music` and listed after clean speech. |
| `voice_split` | Interview lines that hold both voices (the question running into the answer) are cut at the voice change, so searches and pulls read only the cast member's words. Also finds where the camera and light set-up talk ends. Needs `speakers`. |
| `sound_tags` | Scores every transcript line as speech, singing or music with a local classifier, so `speech_search` can leave out sung lyrics and mark words over music. Needs `pip install 'binrunner[picture]'`. |
| `picture_index` | Makes all footage searchable by what is in the picture: every clip with picture, grouped by its original source file, sampled and embedded by a local model in the background. Needs `pip install 'binrunner[picture]'`. |
| `picture_search` | Find shots by plain words ("a city skyline at night"), with words to avoid, or more like one frame. Returns clip, bins, start and end, and a contact sheet to look at. Says "nothing found" when nothing fits. |
| `seq_check` | Avid's own sequence rules, checked offline: what Media Composer's Console checker would report, before a broken sequence crashes a bin. |
| `sandbox_drift` | Does the sandbox still hold the real project's cuts? |
| `bible_show` | Show the project's bible. |

**Plan by default, act with `apply=true`** (sandbox only unless noted):

| tool | job |
|---|---|
| `pull` | Search transcripts and build subclip pulls in a new `BR PULLS` bin. |
| `group_pair` | In-sync audio group clips for original + instrumental song pairs. |
| `group_angles` | Multicam-style groups synced from the audio, not timecode. |
| `version_cut` | Keep only the live cut in CURRENT CUT; older cuts move to OLD CUTS. |
| `notes_in` | Producer notes (email or doc text) onto locators on a copy of the cut, plus a checklist. |
| `project_tidy`, `label_sequences`, `tidy_exports` | Bin order, sequence colours and names, export copies out of cut bins. |
| `online_cleanup` | Clean online copy before master/AAF exports; original untouched, audio null-tested. |
| `turnover_package` | One folder: sound check, cue sheet, conform report, AAF, reference QuickTime, checksums. |
| `link_media` | AMA-link local files into a `BR` bin. |
| `output` | Client preview with timecode burn-in, master, or sound-turnover AAF. Any open project; never writes bins. |
| `prep_media`, `transcribe` | Media prep and transcription outside Avid; new files only, never overwrites. |

## Safety rules
- Writes go only to projects named in `write_projects`, only while Avid is idle, and only into bins Binrunner
  creates (`BR ...`) or moves Avid itself performs. Every write is verified from the saved bin file.
- Never: delete media, consolidate/transcode in Avid, relink a real project, touch the Attic, or edit a bin Avid
  has open.
- Network shares are not walked (a directory walk over SMB can wedge a slow NAS).
- One writer at a time (`~/.binrunner/writer.lock`).
- The editor confirms each project write in the MCP client before it runs (`confirm_writes: auto | always | never`;
  `always` refuses a write when the client cannot ask).
- Binrunner reads and writes Avid's `.avb` bin format through [pyavb](https://github.com/markreidvfx/pyavb). That
  format is not publicly documented by Avid; keep backups (Avid's Attic) and test on a sandbox first.

## Testing without Avid
```sh
pip install pytest && pytest -q
```
Two promotion harnesses score Binrunner against a finished show without touching it:
`python -m avidmcp.replay --key <show>.replay.yaml` (rebuilds the show day by day from Avid's Attic and checks the
morning reports against what really went wrong) and `python -m avidmcp.faults --key <show>.faults.yaml` (plants
faults in a scratch copy; pass = zero misses, zero false alarms).

## License
Apache-2.0. Dependencies keep their own licences (pyavb, pyaaf2, mcp, grpcio, protobuf, numpy, PyYAML).
