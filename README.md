# Binrunner™: MCP server for Avid Media Composer

**Assistant editor. Story producer. Junior editor. Mastering expert.** An AI editor for Avid Media Composer on macOS, run by your AI
agent over MCP. Written by a working reality-TV editor at [LionRose](https://lionrose.ai).

**Every job in the bay, cut your way.** Product page and 30-second demo: [lionrose.ai/p-binrunner](https://lionrose.ai/p-binrunner.html)

[![Watch the 30-second Binrunner demo](https://lionrose.ai/products/video/binrunner-demo.jpg)](https://lionrose.ai/p-binrunner.html#watch)

Binrunner gives Claude, or any MCP client, the work of an assistant editor, a story producer and a junior editor:

- **Transcription.** Interviews become searchable text on your own Mac.
- **Image recognition.** Describe a shot and it finds it, b-roll included.
- **Story producing.** Pulls bites by topic and strings them together, from a subject or your paper cut.
- **Music editing.** Creates playlists and selects, adds music to cuts, cuts to length and cuts to the beat.
- **Online and mastering.** It cleans up the online copy, checks the conform, preps the sound turnover and exports the master.
- **The assistant editor's list.** Dailies checks, group clips, versions, notes onto locators, cue sheets, legal logs.

It already follows your house rules, from naming to track layout, and we have used it to build rough cuts and finished
one-minute cuts in Avid. **Coming soon:** training it on your own cuts so it learns to edit the way you edit, and in
time every job in the edit bay. You bring the sensibilities. It brings the hours.

It reads Avid's own bin files directly and uses Media Composer's local API when Avid is open.

> **Before anything else: duplicate your project.** Binrunner edits bins. Let it work on a duplicate of your show, never on
> the show itself: [how to set that up](#work-on-a-duplicate-of-your-project). Until you name a duplicate it can only read.

> **Status: 0.1, early beta.** Built and tested on one Mac: Apple silicon, projects on local disks, Media Composer
> 2026.8. Other versions can be read, but Binrunner will not write in them unless you allow it. See [known issues](#known-issues).

Binrunner is an independent project. It is not made, endorsed or supported by Avid Technology. Avid and Media
Composer are trademarks of Avid Technology, Inc.

## What makes it different
- **It writes bins Avid opens.** Pulls, string-outs, group clips and cleaned-up online copies are written as real
  `.avb` bins, then verified by reading the saved bin back. No screen scraping. The one key press
  Binrunner sends answers Avid's Group Clips dialog.
- **Plan first, always.** Every tool that can change anything returns a plan by default (`apply=false`). It acts
  only when asked, only in a duplicate project you named, and only while Avid is idle.
- **AE vocabulary.** Tools are named and scoped like the jobs on an AE's list, not like API calls.

## Questions
**Is there an MCP server for Avid Media Composer on a Mac?** This is one. It works on the project's bin files
directly and, when Media Composer is open, through its local API.

**Do I need Avid's SDK or a partner agreement?** No. Binrunner uses your own installed Media Composer and your own
project files. Avid does not document or support this use; see [COMPATIBILITY.md](https://github.com/zombiexla-hub/binrunner/blob/main/COMPATIBILITY.md).

**Does my footage leave my machine?** Binrunner does not upload media, bins or transcripts. Transcription and the
speaker model run locally, and so does the picture model. Two things go online: `music_registry` asks YouTube for the
public title of a video ID it finds in a music file name (switch it off with `youtube_lookup: false`), and the local models are
downloaded from Hugging Face the first time they are used: `picture_index` (about 600 MB), the `picture_search`
second check (about 3.5 GB), the subject test of `rough_cut` (about 620 MB) and `sound_tags`. What your MCP client (the AI you connect) does with tool results is up to that client.

**Will it change my show?** Edits need a duplicate project that you name, and `apply`. Exports are the exception: they may run on
any open project and tidy up after themselves (see [below](#work-on-a-duplicate-of-your-project)). Every write is planned first and
checked by reading the saved bin back. If your client can ask questions, you confirm each edit there; if it cannot, set
`confirm_writes: always` to refuse edits.

**Windows?** Not built and not tested.

## Requirements
- macOS with Media Composer (tested: 2026.8 on Apple silicon; see [COMPATIBILITY.md](https://github.com/zombiexla-hub/binrunner/blob/main/COMPATIBILITY.md) for what
  that means, other versions, and what still works if Avid's local API changes). Bin and file tools work without
  Avid running.
- Python 3.11+
- `ffmpeg` / `ffprobe` on PATH (`brew install ffmpeg`) for audio sync, exports and media prep.
- Optional: [whisper.cpp](https://github.com/ggml-org/whisper.cpp) (`whisper-cli` + a ggml model) for `transcribe`.
- Optional: `~/.binrunner/venv/bin/pip install 'binrunner[picture]'` (PyTorch + open_clip, about 900 MB) for `picture_index`, `picture_search` and `sound_tags`.

## Install
```sh
python3 -m venv ~/.binrunner/venv
~/.binrunner/venv/bin/pip install binrunner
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
| `write_projects` | `[]` | The project folders Binrunner may write bins in: the folder path of a **copy** of your show, never the show itself. **Empty = read-only.** |
| `deny` | `[]` | Folders Binrunner never reads or walks. Network mounts are always on this list. |
| `network` | `[]` | Linked media here is flagged as a crash risk (exports die when a share drops). Network mounts are always on this list. |
| `allow_network` | `[]` | Network mounts Binrunner may read after all. |
| `allow_untested_version` | `false` | Write in a Media Composer version Binrunner was not tested on. |
| `confirm_writes` | `auto` | Ask you before each write: `auto` when the client can ask, `always` (refuse when it cannot), `never`. |
| `initials` | none | Your initials, put at the end of the names `label_sequences` gives. |
| `youtube_lookup` | `true` | Let `music_registry` ask YouTube for a video's public title. |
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
`~/.binrunner/bibles/<project>.yaml`. `binrunner-setup` puts two examples to start from in
`~/.binrunner/examples/`.

### Work on a duplicate of your project
1. In Finder, duplicate your Avid project folder and give it a new name, e.g. `MyShow_BR`. The copy shares the
   original's media; nothing is duplicated.
2. Add the copy's folder path to the config: `write_projects: ["~/Documents/Avid Projects/MyShow_BR"]`. Binrunner
   checks the folder, so a project with the same name in another place is refused. (A bare name such as `MyShow_BR`
   also works when it is the only project with that name in `project_roots`.)
3. Open `MyShow_BR` in Media Composer when you want Binrunner to write. Your real project is never a write target.

`output` (exports) may run on any open project. It closes the cut's bin, which makes Avid save it, and after an AAF
export it moves the `.Exported` copy Avid adds out of the cut bin into a bin named `AAF EXPORTS`. `tidy_exports` does
the same clean-up on its own. Nothing else is changed in any other project. `output` uses two Avid export settings you create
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
| `speech_index` | Makes all footage searchable by what is said: every clip with audio, grouped by its original source file, transcribed in the background. Interviews already transcribed are reused. |
| `speakers` | Tells the cast member from the interviewer in each interview by voice (local model), so pulls, string-outs and searches drop interviewer lines. Needs `~/.binrunner/venv/bin/pip install sherpa-onnx soundfile` and a speaker embedding model. |
| `speech_search` | Find any spoken line in the interviews and the indexed footage: clip, bins, time into the clip, the line and the lines around it. A word of up to 3 letters finds itself and its own forms ("mom" is not "moment", "cry" finds "crying" and not "crystal"); `cry*` matches the start of a word. A single word skips set phrases ("oh my god", "mind your business"); quote the phrase to find them. Sung lyrics are left out; words over music that may be talk or a record's vocals are kept, marked `over_music` and listed after clean speech. |
| `voice_split` | Interview lines that hold both voices (the question running into the answer) are cut at the voice change, so searches and pulls read only the cast member's words. Also finds where the camera and light set-up talk ends. Needs `speakers`. |
| `sound_tags` | Scores every transcript line as speech, singing or music with a local classifier, so `speech_search` can leave out sung lyrics and mark words over music. Needs `~/.binrunner/venv/bin/pip install 'binrunner[picture]'`. |
| `picture_index` | Makes all footage searchable by what is in the picture: every clip with picture, grouped by its original source file, sampled and embedded by a local model in the background. Needs `~/.binrunner/venv/bin/pip install 'binrunner[picture]'`. |
| `picture_search` | Find shots by plain words ("a city skyline at night"), with words to avoid, or more like one frame. Returns clip, bins, start and end, and a contact sheet to look at. Says "nothing found" when nothing fits. |
| `seq_check` | Avid's own sequence rules, checked offline: what Media Composer's Console checker would report, before a broken sequence crashes a bin. |
| `duplicate_drift` | Does the duplicate still hold the real project's cuts? |
| `bible_show` | Show the project's bible. |

**Plan by default, act with `apply=true`** (duplicate project only unless noted):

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
| `output` | Client preview with timecode burn-in, master, or sound-turnover AAF. Any open project; see the note above on what it does to the cut's bin. |
| `paper_cut_in` | A paper cut (interview + quote per bite) becomes a string-out in a new bin. In and out are placed from the quoted words in the source audio, each start and ending is confirmed by a re-listen, and every bite gets a cut-in marker. |
| `stringout` | Topic string-out: every bite where the cast talks about a subject, found in the transcripts and cut clean from the words, as one sequence in a new bin. |
| `music_edit` | Cut a song to a length, or to the length of a cut: joins on the beat where the song repeats, keeps its own ending, and lays it out in a new bin with audio dissolves. Renders a preview of every option first. |
| `music_cut` | Cut footage to a song: picture cuts land on the beat, a long clip is split with a punch-in, landscape clips can fill a vertical frame. A new sequence in a new bin. |
| `music_selects` | Music playlists and selects: whole songs, or the best stretch of each, picked and ordered by name, tempo or energy, as one sequence in a new bin with a list and a preview. |
| `music_bed` | Music for a set of finished cuts: the song that fits each cut's length best, cut on the beat, no repeats within the set while another fits. Copies with the music on their own tracks in a new bin. |
| `rough_cut` | First cleaning pass over a string-out or a day's footage: takes out shaky stretches and, when you name a subject, the stretches where it is not in frame. All tracks stay in sync. A new sequence in a new bin. |
| `rough_mix` | Clip gain across a cut, per track, in dB or to a measured loudness, or a track left out (versions without music). Mixed copies in a new bin. |
| `project_setup` | Camera files to a project ready to cut: unique shots, ProRes media, bins in folders, linked clips, one string-out per shoot day. |
| `graphics` | Title cards from text and watermarks from a logo, drawn as graphics with alpha and laid over the picture on their own track. Copies in a new bin. |
| `batch_export` | Export a list of cuts one after the other, then an upload file per platform (Instagram, TikTok, YouTube), checked against its published specification. |
| `prep_media`, `transcribe` | Media prep and transcription outside Avid; new files only, never overwrites. |

## Safety rules
- Apart from that export clean-up, writes go only to projects named in `write_projects`, only while Avid is idle, and only into bins Binrunner
  creates (`BR ...`) or moves Avid itself performs. Every write is verified from the saved bin file.
- Never: delete media, consolidate/transcode in Avid, relink a real project, touch the Attic, or edit a bin Avid
  has open.
- Network shares are not walked (a directory walk over SMB can wedge a slow NAS).
- One writer at a time (`~/.binrunner/writer.lock`).
- The editor confirms each project write in the MCP client before it runs (`confirm_writes: auto | always | never`;
  `always` refuses a write when the client cannot ask).
- Binrunner reads and writes Avid's `.avb` bin format through [pyavb](https://github.com/markreidvfx/pyavb). That
  format is not publicly documented by Avid; keep backups (Avid's Attic) and test on a duplicate project first.

## Known issues
- One Mac, one Media Composer version. Intel Macs, Windows, and shared projects with bin locking have not been tried.
- A bin Avid has open is closed and opened again around each edit, so Avid saves it. Unsaved work in it is
  saved too, and if that changes what Binrunner was about to do, it stops and you ask again. The bin window can come back in another place on screen.
- `group_pair` and `group_angles` need Avid's Group Clips dialog set to **Inpoints**, and Avid in front while they run. macOS asks once whether
  the app that runs Binrunner may control System Events: they need that to press Return in the dialog.
- While Avid shows any dialog its local API does not answer. Binrunner stops and says so.
- There is no undo button. Every edit saves the bins first in `~/.binrunner/backups/<tool>/<time>/` and names that folder in
  its answer; with the bin closed in Avid, copy the file back.

## Testing without Avid
```sh
pip install -e '.[test]' && pytest -q
```
Two promotion harnesses score Binrunner against a finished show without touching it:
`python -m avidmcp.replay --key <show>.replay.yaml` (rebuilds the show day by day from Avid's Attic and checks the
morning reports against what really went wrong) and `python -m avidmcp.faults --key <show>.faults.yaml` (plants
faults in a scratch copy; pass = zero misses, zero false alarms).

## Who makes it, and how to reach us
Binrunner is a product of LionRose Entertainment Inc., Los Angeles: [lionrose.ai](https://lionrose.ai).
- Something broke or is missing: open an [issue](https://github.com/zombiexla-hub/binrunner/issues) with your macOS and Media Composer versions.
  Leave out show names, bins and transcripts.
- A security problem: see [SECURITY.md](https://github.com/zombiexla-hub/binrunner/blob/main/SECURITY.md).
- Anything else: info@lionrose.ai

## License
Copyright 2026 LionRose Entertainment Inc. The code is under Apache-2.0: see [LICENSE](https://github.com/zombiexla-hub/binrunner/blob/main/LICENSE) and [NOTICE](https://github.com/zombiexla-hub/binrunner/blob/main/NOTICE).
Binrunner is a trademark of LionRose Entertainment Inc. U.S. trademark application pending (Serial No. 50296522).
The name is not part of the code license: see [TRADEMARKS.md](https://github.com/zombiexla-hub/binrunner/blob/main/TRADEMARKS.md). To contribute, read
[CONTRIBUTING.md](https://github.com/zombiexla-hub/binrunner/blob/main/CONTRIBUTING.md) first.

Dependencies keep their own licences (pyavb, pyaaf2, mcp, grpcio, protobuf, numpy, PyYAML).
