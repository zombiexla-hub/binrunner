"""Binrunner MCP server (stdio).

Run:  binrunner-mcp   (or python -m avidmcp.server)
Read tools read bins from private copies, MXF headers and Avid's live API; they never change a bin.
Tools with an `apply` flag return a plan by default (apply=false). With apply=true they act only inside a
project named in the write_projects setting (a duplicate of your show), with Avid idle; exports
(`output`) may run on any open project and never write bins.
"""
import functools
import os
from typing import Annotated

from mcp.server.mcpserver import Context, ElicitationResult, MCPServer, Resolve

from mcp.server.mcpserver.exceptions import ToolError

from . import confirm, gates, tools


def _readable(fn):
    """Say what went wrong ("no Avid project matching 'Shwo'"). The SDK hides the message of any other exception."""
    @functools.wraps(fn)
    def run(*a, **k):
        try:
            return fn(*a, **k)
        except (OSError, ValueError, RuntimeError) as e:
            raise ToolError(str(e) or type(e).__name__) from e
    return run

def _gate(resolver):
    """The type of a tool's `confirmed` parameter: filled by the write confirm gate, never by the model."""
    return Annotated[ElicitationResult[confirm.Confirm], Resolve(_readable(resolver))]


try:
    from importlib.metadata import version as _version
    __version__ = _version("binrunner")
except Exception:
    __version__ = "0.1.2"

mcp = MCPServer(
    name="binrunner",
    version=__version__,
    instructions=("Binrunner is an assistant editor and junior editor for Avid Media Composer. Read tools never change a bin. "
                  "Tools with an `apply` flag return a plan unless apply=true; show the plan to the editor "
                  "before applying. A call that changes a project asks the editor to confirm in the client first "
                  "when the client can ask; if the editor declines, do not retry unless asked. Writes happen only in a configured duplicate project. Project and bin names "
                  "can be partial (e.g. 'MyShow', 'CURRENT CUT')."),
)
_register = mcp.tool


def _tool(**k):
    def add(fn):
        _register(**k)(_readable(fn))
        return fn
    return add


mcp.tool = _tool


@mcp.tool(description="Is Media Composer running, idle, and which project is open. Lists known projects. `client` "
                      "says which MCP client is connected and whether it can show the editor a write confirm. `compat` "
                      "says which Media Composer is installed, whether Binrunner was tested on it, and which API "
                      "methods it calls that this version lacks (read its notes before any write on a new version).")
def status(ctx: Context) -> dict:
    out = tools.status()
    out["client"] = confirm.client(ctx)
    return out


@mcp.tool(description="List Avid projects found on this Mac.")
def list_projects() -> list:
    return tools.list_projects()


@mcp.tool(description="List the bins in a project (Trash excluded unless asked).")
def list_bins(project: str, include_trash: bool = False) -> dict:
    return tools.list_bins(project, include_trash)


@mcp.tool(description="Read one bin: its clips, sequences, groups and effects. kinds filters "
                      "(clip, sequence, group, effect, motion_effect). with_media adds media paths.")
def read_bin(project: str, bin: str, kinds: list[str] | None = None,
             with_media: bool = False, limit: int = 500) -> dict:
    return tools.read_bin(project, bin, kinds, with_media, limit)


@mcp.tool(description="Find which bin holds a clip or sequence by name (substring, or regex=True).")
def where_is(project: str, query: str, regex: bool = False, include_trash: bool = False) -> dict:
    return tools.where_is(project, query, regex, include_trash)


@mcp.tool(description="What changed in the project's bins since the last check (added, removed, "
                      "renamed or modified items). The first run records a baseline.")
def what_changed(project: str, include_trash: bool = False) -> dict:
    return tools.what_changed(project, include_trash)


@mcp.tool(description="Media online/offline audit: linked files by path, managed MXF by UMID. "
                      "Offline clips listed first. Optional single bin.")
def media_check(project: str, bin: str | None = None, rescan: bool = True) -> dict:
    return tools.media_check(project, bin, rescan)


@mcp.tool(description="Check a project's bins against its bible: missing/unfiled bins, CURRENT CUT "
                      "crowding, sequence + interview naming, Avid junk suffixes, ghost clips, sequences "
                      "pointing at masters in no bin, missing linked media. Errors first. Proposes fixes; "
                      "never changes a bin.")
def bin_lint(project: str, include_trash: bool = False) -> dict:
    from .lint import lint_project
    return lint_project(project, include_trash)


@mcp.tool(description="Which bins are open in the live Avid session right now, with their paths and "
                      "which have unsaved changes. Read-only.")
def open_bins() -> dict:
    return tools.open_bins()


@mcp.tool(description="Find original + instrumental song pairs in a bin (default MUSIC) and measure their sync "
                      "from the audio. READY = strong, consistent match; offset_s says how far the instrumental "
                      "must slip (negative = instrumental has extra lead-in). REVIEW = do not group blindly. Read-only.")
def pair_check(project: str, bin: str = "MUSIC", rescan: bool = False) -> dict:
    return tools.pair_check(project, bin, rescan)


@mcp.tool(description="Morning dailies report for a project: what needs the editor before cutting (problems first), "
                      "what's worth a look, and what's ready. Combines what_changed, media_check, bin_lint, pair_check and "
                      "the live Avid session. Writes a markdown copy to ~/.binrunner/reports. Never changes a bin.")
def dailies_report(project: str, music_bin: str = "MUSIC") -> dict:
    from .dailies import dailies_report as run
    return run(project, music_bin)


@mcp.tool(description="Where every interview stands on the way to a transcript: transcribed (a transcript file or "
                      "transcription-log DB row found on local disk), missing, or late (older than the SLA, default 24 h, with no transcript). "
                      "Generations of one interview (Name + Name.new.01) count once. TRANSCRIPTS lamp LIT when anything "
                      "is late. Read-only; never opens a bin.")
def transcript_tracker(project: str, bin: str | None = None, sla_hours: float | None = None) -> dict:
    from .transcripts import transcript_tracker as run
    return run(project, bin, sla_hours)


@mcp.tool(description="Build in-sync audio group clips for original + instrumental song pairs (the music bin's READY pairs "
                      "from pair_check). apply=false (default) returns the PLAN only: which pairs, how many head frames each side is "
                      "trimmed by, what gets skipped and why. apply=true WRITES: fresh unmarked subclips + one group per pair into "
                      "Binrunner's own 'BR GROUPS <date>' bin, then verifies every group's sync from the bin file and stops at the "
                      "first failure. Writes are refused unless the open project is on the write_projects list and Avid is idle. "
                      "Never touches the source bin (opened read-only), never deletes.")
def group_pair(project: str, bin: str = "MUSIC", only: list[str] | None = None,
               dest_bin: str | None = None, apply: bool = False,
               confirmed: _gate(gates.group_pair) = None) -> dict:
    from .groups import group_pair as run
    no = confirm.verdict(confirmed, project, "group_pair")
    if no:
        return no
    out = run(project, bin, only, dest_bin, apply)
    if not apply:
        gates.saw_group_pair(project, bin, only, dest_bin, out)
    return out


@mcp.tool(description="End-of-shift handoff: what Binrunner did since the last handoff (done), what broke, and what is "
                      "waiting on the editor (REVIEW pairs, dailies problems, late transcripts). Built from Binrunner's own "
                      "run receipts; writes a markdown copy to ~/.binrunner/reports. Never touches Avid.")
def handoff_notes(project: str, hours: float = 12.0) -> dict:
    from .handoff import handoff_notes as run
    return run(project, hours)


@mcp.tool(description="Media prep outside Avid (writes NEW files only; never a bin, an Avid project folder or the NAS; never "
                      "overwrites). mode='pair_mux': original+instrumental -> one 4-channel WAV (A1-2 original, A3-4 instrumental "
                      "shifted by the measured offset and loudness-matched), re-measured after writing; the fallback to group clips. "
                      "mode='loudness': LUFS/true peak of every clip in a bin (writes nothing). mode='burn_tc': H.264 review copy "
                      "with a timecode window (pass src). apply=false (default) returns the plan only.")
def prep_media(project: str = "", mode: str = "pair_mux", bin: str = "MUSIC", only: str | None = None,
               out_dir: str | None = None, src: str | None = None, apply: bool = False) -> dict:
    from . import prepmedia
    if mode == "pair_mux":
        return prepmedia.pair_mux(project, bin, only, out_dir, apply)
    if mode == "loudness":
        return prepmedia.bin_loudness(project, bin)
    if mode == "burn_tc":
        if not src:
            return {"error": "burn_tc needs src (a video file path)"}
        import os
        out = os.path.join(out_dir, os.path.splitext(os.path.basename(src))[0] + "_TCW.mp4") if out_dir else None
        return prepmedia.burn_tc(src, out=out, apply=apply)
    return {"error": f"unknown mode {mode!r} (pair_mux | loudness | burn_tc)"}


@mcp.tool(description="Keep only the live cut in CURRENT CUT: superseded sequences move to OLD CUTS with Avid's own Move "
                      "(same sequence, nothing copied or deleted), then the bin FILES are checked (moved ones in OLD CUTS with the "
                      "same media refs, gone from CURRENT CUT, live cut untouched). Keeps the newest by default or `keep` by name. "
                      "apply=false (default) returns the plan. Writes only in a duplicate project, one writer at a time; the receipt "
                      "carries the undo.")
def version_cut(project: str, keep: str | None = None, apply: bool = False,
                confirmed: _gate(gates.version_cut) = None) -> dict:
    from .versioncut import version_cut as run
    no = confirm.verdict(confirmed, project, "version_cut")
    if no:
        return no
    return run(project, keep, apply)


@mcp.tool(description="Producer/network notes -> locators on a Binrunner COPY of the cut + a per-version notes checklist. "
                      "notes_file = plain text (email, doc, 'M:SS note' lines). Timed notes land at their timecode (open locator "
                      "colour), untimed ones just after the previous note and are flagged approximate, global notes go on the "
                      "checklist only. apply=false (default) = plan + checklist. apply=true duplicates the cut (new mob id; the "
                      "original is never marked) into 'BR NOTES <date>' and adds the locators; idempotent. compare_to = a later "
                      "version: which notes it changed (ADDRESSED?) vs left as they were (OPEN) — evidence, not a verdict.")
def notes_in(project: str, notes_file: str, sequence: str, author: str = "Notes", apply: bool = False,
             compare_to: str | None = None, confirmed: _gate(gates.notes_in) = None) -> dict:
    from .notesin import notes_in as run
    no = confirm.verdict(confirmed, project, "notes_in")
    if no:
        return no
    return run(project, notes_file, sequence, author, apply, compare_to)


@mcp.tool(description="Night AE: transcribe every interview the transcript tracker calls missing/late with whisper.cpp "
                      "(settings whisper_cli + whisper_model; Marker Studio's engine if installed), straight from the media drive, "
                      "into <transcripts>/<project>/ named after the interview. start=false (default) returns the plan (interviews, media, hours, estimate); "
                      "start=true launches it detached and returns the log path. Resumable; never touches Avid or the NAS.")
def transcribe(project: str, only: str | None = None, start: bool = False) -> dict:
    from . import transcribe as t
    return t.start(project, only) if start else t.plan(project, only)


@mcp.tool(description="Pull every bite where someone talks about something: searches the show's transcripts (query = words that "
                      "must all appear, \"quoted phrases\", a|b alternatives; who = a cast name/code from the bible). apply=false "
                      "(default) lists the bites with source TCs. apply=true makes one subclip per bite in 'BR PULLS <date>' "
                      "(duplicate project only, one writer at a time), named '<WHO> | <first words> | <TC>', verified from the bin file.")
def pull(project: str, query: str, who: str | None = None, context_s: float = 1.0, max_bites: int = 40,
         apply: bool = False, confirmed: _gate(gates.pull) = None) -> dict:
    from .pull import pull as run
    no = confirm.verdict(confirmed, project, "pull")
    if no:
        return no
    return run(project, query, who, context_s, max_bites, apply)


@mcp.tool(description="Send out a cut the way an AE does. profile=preview (client review: Avid preset BR Preview, then an H.264 with the sequence timecode burned in), master (BR Master = ProRes 422 HQ, no burn) or turnover (sound turnover AAF via Avid's 'AAF' preset, verified: tracks + length). Avid exports the sequence (default = the live cut in CURRENT CUT) "
                      "with a named export setting to a LOCAL folder as <SEQUENCE>_<STAGE>_<YYMMDD> (never overwrites, never "
                      "the NAS), checks the file's duration against the sequence, makes an H.264 review copy with a timecode "
                      "window, and logs it (who it is for) in the distribution log. apply=false (default) = plan + preflight "
                      "(missing/network linked media; allow_missing=true exports anyway with Media Offline slates). apply=true = any open project (bins opened read-only), Avid Idle, one writer at a time.")
def output(project: str, profile: str = "preview", sequence: str | None = None, stage: str | None = None,
           export_setting: str | None = None, to: list[str] | None = None, apply: bool = False,
           allow_missing: bool = False) -> dict:
    from .output import output as run
    return run(project, sequence, stage, export_setting, to, apply, allow_missing=allow_missing, profile=profile)


@mcp.tool(description="Lead AE conform check (read-only): can this cut be onlined and delivered as it stands? Every source "
                      "the cut plays (default = the live cut in CURRENT CUT): offline MXF / missing or network-linked files, "
                      "placeholders, low-res proxies vs low-res sources, foreign codecs, frame-rate mismatches, originals gone; "
                      "plus a relink list with same-name candidates on local drives. Writes a report to ~/.binrunner/reports.")
def conform_check(project: str, sequence: str | None = None, rescan: bool = True) -> dict:
    from .conform import conform_check as run
    return run(project, sequence, rescan)


@mcp.tool(description="Music cue sheet from a cut (read-only; CSV + Markdown to ~/.binrunner/reports): one row per cue "
                      "with title, artist, record in/out, duration, usage (BI = background instrumental, BV = background "
                      "vocal), tracks and source file. SFX are listed apart. Composer/publisher/PRO columns are left blank "
                      "for the editor or music supervisor.")
def cue_sheet(project: str, sequence: str | None = None, gap_seconds: float = 1.0) -> dict:
    from .cuesheet import cue_sheet as run
    return run(project, sequence, gap_seconds)


@mcp.tool(description="Legal log for a cut (read-only): the bible's legal flags searched in the interview transcripts and "
                      "LOCATED in the cut by record timecode (only lines the cut actually plays), cast releases for everyone "
                      "the cut shows, third-party footage (social/YouTube/stock pulls), and commercial or explicit music. "
                      "Writes a report to ~/.binrunner/reports.")
def legal_log(project: str, sequence: str | None = None) -> dict:
    from .legal import legal_log as run
    return run(project, sequence)


@mcp.tool(description="Act timing (read-only): act lengths and TRT against the bible's format sheet. Acts = act sequences "
                      "in the cut bin, else breaks of black+silence >= break_seconds inside the cut, else the whole cut.")
def act_timing(project: str, sequence: str | None = None, break_seconds: float = 1.0) -> dict:
    from .acttiming import act_timing as run
    return run(project, sequence, break_seconds)


@mcp.tool(description="Sound turnover check (read-only): per audio track its lane (Avid track name, else the house layout), "
                      "what sits on it (dialogue / music / sfx / tone), format, mute/solo; flags clips on the wrong lane, muted "
                      "or soloed tracks, unnamed tracks with clips. Report to ~/.binrunner/reports. AAF export is a later step.")
def turnover_sound(project: str, sequence: str | None = None) -> dict:
    from .turnover import turnover_sound as run
    return run(project, sequence)


@mcp.tool(description="Propose bible edits where the project drifted (never applied): a track map from the live cut's "
                      "track names, naming-rule exceptions, unknown root bins, interview names that look like a cast member "
                      "(alias to add), final cut name/length. Writes a proposal file to ~/.binrunner/reports.")
def bible_keep(project: str) -> dict:
    from .biblekeep import bible_keep as run
    return run(project)


@mcp.tool(description="Build a turnover package for one cut in ONE local folder: sound turnover check, music cue sheet, "
                      "conform report, MANIFEST with checksums; apply=true also exports the sound AAF (verified) and a "
                      "reference QuickTime with a timecode-burned review copy. Never overwrites (folder gets _v2).")
def turnover_package(project: str, sequence: str | None = None, apply: bool = False, with_reference: bool = True,
                     to: list[str] | None = None) -> dict:
    from .package import turnover_package as run
    return run(project, sequence, apply, with_reference, to)


@mcp.tool(description="Put a project's bins in order: CURRENT CUT keeps only the live cut, its other "
                      "clips go to '<cut bin> - SOURCES', older sequences and sequences from old_cuts_from bins go to OLD "
                      "CUTS, loose root bins (file_into_archive, except keep_root) go to the archive folder, empty and "
                      "Binrunner test bins go to '_BINRUNNER'. Never deletes. apply=false = plan. stage='items' needs Avid "
                      "open (MoveBinItems, verified from bin files); stage='files' needs Avid closed (whole-bin moves). "
                      "live_cut names the current cut when its date cannot tell (Avid re-dates a bin it saves).")
def project_tidy(project: str, apply: bool = False, stage: str = "items", old_cuts_from: list[str] | None = None,
                 file_into_archive: list[str] | None = None, keep_root: list[str] | None = None, live_cut: str | None = None,
                 confirmed: _gate(gates.project_tidy) = None) -> dict:
    from .projtidy import project_tidy as run
    no = confirm.verdict(confirmed, project, "project_tidy")
    if no:
        return no
    return run(project, apply, stage, old_cuts_from=old_cuts_from or (), file_into_archive=file_into_archive or (),
               keep_root=keep_root or (), live_cut=live_cut)


@mcp.tool(description="Colour + name every sequence by the house bible's sequence_labels: the current cut "
                      "green and renamed Show_YYMMDD_INITIALS (last_change = YYMMDD of its last real change), finals blue "
                      "+ '_FINAL', export copies purple + '_EXPORT', all others red. Skips Trash and _BINRUNNER. "
                      "apply=false = plan; apply=true (duplicate project only) verifies every change from the bin files.")
def label_sequences(project: str, show: str, last_change: str, finals: list[str] | None = None, initials: str = "",
                    apply: bool = False, confirmed: _gate(gates.label_sequences) = None) -> dict:
    from .projtidy import label_sequences as run
    no = confirm.verdict(confirmed, project, "label_sequences")
    if no:
        return no
    return run(project, show, last_change, finals or (), initials, apply)


@mcp.tool(description="Online cleanup before master/AAF turnover exports (never client previews). Works on an "
                      "Avid-native COPY '<seq>_ONLINE_<day>' in bin 'BR ONLINE <day>'; the original is never touched. "
                      "stage='plan' (read-only, scratch copy) | 'duplicate' (Avid open: make the copy) | 'edit' (Avid CLOSED: "
                      "wrong-lane clips -> next free track in the lane, new track only if all busy; discard muted clips, muted "
                      "tracks, hidden video above the video monitor, locators; REVERB/MUSIC OPTIONS untouched; gates: integrity, "
                      "lengths, no wrong-lane left; apply=true writes with a backup) | 'verify' (Avid open: open/close twice + "
                      "track read-back) | 'nulltest' (export + audio null vs reference= .mov of the original). Duplicate project only.")
def online_cleanup(project: str, stage: str = "plan", apply: bool = False, sequence: str | None = None,
                   online: str | None = None, day: str | None = None, reference: str | None = None,
                   confirmed: _gate(gates.online_cleanup) = None) -> dict:
    from .online import online_cleanup as run
    no = confirm.verdict(confirmed, project, "online_cleanup")
    if no:
        return no
    out = run(project, sequence=sequence, stage=stage, apply=apply, day=day, online=online, reference=reference)
    if stage == "edit" and not apply:
        gates.saw_online_edit(project, sequence, online, day, out)
    return out


@mcp.tool(description="Music registry: what each music file IS (title, artist, version, explicit, composer, publisher, PRO, "
                      "licence), keyed by source file name; the cue sheet reads it instead of clip names. action='list' | "
                      "'reconcile' (project[, sequence]: add a PROPOSED entry for every music file the cut uses that is not "
                      "registered: YouTube page title when the file name carries a video id, else file tags, else the file "
                      "name) | 'set' (file + any of title/artist/version/explicit/composer/publisher/pro/licence/source/note "
                      "-> confirmed) | 'confirm' (files: accept proposals as they are). Local file only; never the NAS.")
def music_registry(action: str = "list", project: str | None = None, sequence: str | None = None, file: str | None = None,
                   files: list[str] | None = None, title: str | None = None, artist: str | None = None,
                   version: str | None = None, explicit: bool | None = None, composer: str | None = None,
                   publisher: str | None = None, pro: str | None = None, licence: str | None = None,
                   source: str | None = None, note: str | None = None) -> dict:
    from .musicreg import music_registry as run
    f = {k: v for k, v in dict(title=title, artist=artist, version=version, explicit=explicit, composer=composer,
                               publisher=publisher, pro=pro, licence=licence, source=source, note=note).items() if v is not None}
    return run(action, project=project, sequence=sequence, file=file, files=files, **f)


@mcp.tool(description="Paper cut in: a paper cut (per bite: interview + the QUOTE; timecodes are only hints) becomes a "
                      "string-out. stage='plan' listens to the source audio (whisper.cpp) and places every in and out from "
                      "the quoted words: out = last quoted word + air, never into the next word; in = the paper cut's own start "
                      "when it is at most 2 s before the quote and on a pause, else the silence right before the first "
                      "quoted word (max 2 s of air, no earlier words). Both ends are confirmed by a re-listen; what "
                      "cannot be confirmed is flagged. Writes a report; touches no project. stage='build' (apply=true, Avid "
                      "closed) writes the string-out as a new bin '_BINRUNNER/BR PAPERCUT <date>' in the duplicate project. "
                      "stage='markers' (apply=true, duplicate open in Avid) puts a Blue cut-in marker on each bite's first "
                      "quoted word. plan_file: .json list of {interview, quote, [quote_end], [in], [out], [speaker]}.")
def paper_cut_in(project: str, plan_file: str | None = None, stage: str = "plan", apply: bool = False,
                 name: str = "PAPERCUT", run: str | None = None, source_bin: str | None = None,
                 tsv: str | None = None, max_lead: float = 2.0,
                 confirmed: _gate(gates.paper_cut_in) = None) -> dict:
    from .papercutin import paper_cut_in as go
    no = confirm.verdict(confirmed, project, "paper_cut_in")
    if no:
        return no
    return go(project, plan_file, stage, apply, name, run, source_bin, tsv, max_lead)


@mcp.tool(description="Topic string-out: every bite where the cast talks about a subject, as one sequence. Searches the "
                      "interview transcripts like `pull` (query: words, 'a b' = both, 'a | b' = either; who = a cast "
                      "member), then cuts each bite clean from its words like paper_cut_in (in on the first word, out "
                      "after the last, both re-listened) and marks each cut-in. stage='plan' writes a report only; "
                      "stage='build' (apply=true, Avid closed) writes a new bin '_BINRUNNER/BR STRINGOUT <date>' in the "
                      "duplicate; stage='markers' (apply=true, duplicate open in Avid) adds the cut-in markers.")
def stringout(project: str, query: str, who: str | None = None, stage: str = "plan", apply: bool = False,
              name: str | None = None, max_bites: int = 40, run: str | None = None,
              confirmed: _gate(gates.stringout) = None) -> dict:
    from .papercutin import stringout as go
    no = confirm.verdict(confirmed, project, "stringout")
    if no:
        return no
    return go(project, query, who, stage, apply, name, max_bites, run)


@mcp.tool(description="Music edit: cut a song to a length (length='0:30' or seconds, or sequence=<a cut> to fit it), joining "
                      "on the beat at a place where the song repeats, and keeping its own ending. clip = the song's clip in "
                      "the project. stage='plan' finds up to three edits and renders each as a WAV to listen to (writes no "
                      "bin); a 'by_ear' or 'dissolve' result must be listened to before building. stage='build' (apply=true, "
                      "Avid closed) writes the chosen one (choice=1..3) as a sequence with audio dissolves in a new bin "
                      "'_BINRUNNER/BR MUSIC <date>' in the duplicate. ending='fade' fades out instead. tolerance = seconds "
                      "the result may be off; when nothing fits, the lengths that do work are listed.")
def music_edit(project: str, clip: str | None = None, length: str | float | None = None, sequence: str | None = None,
               stage: str = "plan", apply: bool = False, tolerance: float = 1.0, ending: str = "song",
               bin: str | None = None, dissolve: int = 2, choice: int | None = None, run: str | None = None,
               name: str | None = None, confirmed: _gate(gates.music_edit) = None) -> dict:
    from .musicedit import music_edit as go
    no = confirm.verdict(confirmed, project, "music_edit")
    if no:
        return no
    return go(project, clip, length, sequence, stage, apply, tolerance, ending, bin, dissolve, choice, run, name)


@mcp.tool(description="Cut footage to music: a one-minute piece (or any length) from an existing sequence of selects, a "
                      "string-out or a rough cut. sequence = the footage in order; clip = the song's clip in the project. "
                      "The song is brought to length like music_edit, every clip gets its share of the time, picture cuts "
                      "land on the bass hits, and a long clip is split with a punch-in (punch = percent, 0 = off; shot = "
                      "seconds per shot). vertical=true fills a 9:16 frame with landscape clips (the source sequence must "
                      "be vertical already). stage='plan' gives the shot list and a music preview; stage='build' "
                      "(apply=true, Avid closed) writes a new sequence in a new bin '_BINRUNNER/BR CUTDOWN <date>' in the "
                      "duplicate. The source sequence is not changed; its sound is left out.")
def music_cut(project: str, sequence: str | None = None, clip: str | None = None, length: str | float = "1:05",
              stage: str = "plan", apply: bool = False, tolerance: float = 3.5, vertical: bool = False, punch: int = 40,
              shot: float = 6.0, bin: str | None = None, ending: str = "song", run: str | None = None,
              name: str | None = None, confirmed: _gate(gates.music_cut) = None) -> dict:
    from .musiccut import music_cut as go
    no = confirm.verdict(confirmed, project, "music_cut")
    if no:
        return no
    return go(project, sequence, clip, length, stage, apply, tolerance, vertical, punch, shot, bin, ending, run, name)


@mcp.tool(description="Rough cut: a first cleaning pass over a string-out or a day's footage in a sequence. Takes out the "
                      "stretches where the camera shakes (steady=true) and, when subject is given (plain words such as 'a "
                      "bird' or 'a woman at a desk'), the stretches where it is not in frame; what is left is closed up on all "
                      "tracks in sync. stage='plan' says clip by clip what stays (a long scan runs in the background: call "
                      "plan again until it is done); stage='build' (apply=true, Avid closed) writes a new sequence in a new "
                      "bin '_BINRUNNER/BR ROUGHCUT <date>' in the duplicate. The source sequence is not changed. The subject "
                      "test needs the picture extra and downloads its model (OWLv2, about 620 MB, from Hugging Face) on first use.")
def rough_cut(project: str, sequence: str | None = None, subject: str | None = None, steady: bool = True,
              stage: str = "plan", apply: bool = False, min_piece: float = 1.0, bin: str | None = None,
              run: str | None = None, name: str | None = None, confirmed: _gate(gates.rough_cut) = None) -> dict:
    from .roughcut import rough_cut as go
    no = confirm.verdict(confirmed, project, "rough_cut")
    if no:
        return no
    return go(project, sequence, subject, steady, stage, apply, min_piece, bin, run, name)


@mcp.tool(description="Rough mix: set clip gain across a cut so it plays at listening levels. levels maps sound tracks to dB or "
                      "to a loudness measured clip by clip, such as {'A1-A2': -5, 'A3-A4': '-24 LUFS'}; 'off' leaves a track out, "
                      "and a track can be named as in Avid: {'MUSIC': 'off'} makes versions without music, and label='NOMUSIC' "
                      "puts that in their names (default MIX). sequence = one name "
                      "or a list; bin alone = every sequence in it. stage='plan' lists every clip with its old and new gain; "
                      "stage='build' (apply=true, Avid closed) writes mixed copies in a new bin '_BINRUNNER/BR MIX <date>' in "
                      "the duplicate. Edits, pan and volume automation stay as they are; sources are not changed.")
def rough_mix(project: str, levels: dict | None = None, sequence: str | list[str] | None = None, bin: str | None = None,
              stage: str = "plan", apply: bool = False, run: str | None = None, label: str | None = None,
              confirmed: _gate(gates.rough_mix) = None) -> dict:
    from .roughmix import rough_mix as go
    no = confirm.verdict(confirmed, project, "rough_mix")
    if no:
        return no
    return go(project, levels, sequence, bin, stage, apply, run, label)


@mcp.tool(description="Batch export: every named sequence, or every sequence in a bin, exported from Avid one after the other, "
                      "then an upload file for each platform (instagram, tiktok, youtube) made to its published specification, "
                      "sound at -14 LUFS. stage='plan' lists the work; 'start' (apply=true) runs it in the background, Avid "
                      "is busy meanwhile; 'status' shows how far it is and what each file measured; 'stop' ends it after the "
                      "current cut. A cut that already has a master is not exported again and files are never overwritten. "
                      "stage='setting' (apply=true) adds an export setting of another frame size to Avid, copied from one it "
                      "has: base, export_setting (new name), size '1080x1920', rate.")
def batch_export(project: str | None = None, sequences: str | list[str] | None = None, bin: str | None = None,
                 platforms: str | list[str] | None = None, export_setting: str | None = None, stage: str = "plan",
                 apply: bool = False, base: str | None = None, size: str | None = None, rate: str = "23.976") -> dict:
    from .batchexport import batch_export as go
    return go(project, sequences, bin, platforms, export_setting, stage, apply, base, size, rate)


@mcp.tool(description="Music bed: find music for a set of finished cuts and lay it under them. Every song in songs_bin (or the "
                      "ones named in songs) is analysed; each cut gets the song that fits its length best, cut on the beat, and "
                      "songs are not repeated within the set while another one fits. sequences = one name or a list; bin alone "
                      "= every sequence in it. tracks such as 'A3-A4' (default: the first free pair), level in dB. stage='plan' "
                      "gives the choices with a preview each; stage='build' (apply=true, Avid closed) writes copies with the "
                      "music in a new bin '_BINRUNNER/BR MUSIC BED <date>' in the duplicate. The cuts are not changed.")
def music_bed(project: str, sequences: str | list[str] | None = None, bin: str | None = None, songs_bin: str | None = None,
              songs: str | list[str] | None = None, tracks: str | None = None, level: float = -15.0, stage: str = "plan",
              apply: bool = False, run: str | None = None, confirmed: _gate(gates.music_bed) = None) -> dict:
    from .musicbed import music_bed as go
    no = confirm.verdict(confirmed, project, "music_bed")
    if no:
        return no
    return go(project, sequences, bin, songs_bin, songs, tracks, level, stage, apply, run)


@mcp.tool(description="Music playlists and selects: one sequence of a project's music to listen through and pull from. "
                      "kind='playlist' = whole songs; kind='selects' = the best stretch of each (parts: peak, open, end; seconds "
                      "each). songs_bin = the music bin, or songs = names. Every song gets a tempo and an energy (low, mid, high, "
                      "compared with the other songs heard). Narrow with match (words in the name), bpm ('110-130'), energy, count; "
                      "order = bin, name, bpm or energy. It does not know genre or mood. stage='plan' gives the list, a CSV and a "
                      "preview of selects (a big library: call again until done); stage='build' (apply=true, Avid closed) writes "
                      "the sequence in a new bin '_BINRUNNER/BR MUSIC PLAYLIST <date>' or 'BR MUSIC SELECTS <date>' in the duplicate.")
def music_selects(project: str, kind: str = "selects", songs_bin: str | None = None, songs: str | list[str] | None = None,
                  match: str | list[str] | None = None, bpm: str | float | None = None, energy: str | list[str] | None = None,
                  order: str = "bin", count: int | None = None, parts: str | list[str] | None = None, seconds: float = 20.0,
                  gap: float = 1.0, stage: str = "plan", apply: bool = False, run: str | None = None, name: str | None = None,
                  confirmed: _gate(gates.music_selects) = None) -> dict:
    from .musicselects import music_selects as go
    no = confirm.verdict(confirmed, project, "music_selects")
    if no:
        return no
    return go(project, kind, songs_bin, songs, match, bpm, energy, order, count, parts, seconds, gap, stage, apply, run, name)


@mcp.tool(description="Title cards and watermarks. stage='make' (apply=true) draws a full-frame graphic with alpha as a new "
                      "file: a title card from text, or a watermark from image (a logo with a transparent background); name, "
                      "frame ('1080x1920'), place ('top right', 'bottom left', 'center' ...), size (text height or logo width in "
                      "pixels), opacity in percent, seconds, fade, ink and panel colours (panel 'none' = no box). Look at the "
                      "still it returns, then bring the file in with link_media. stage='plan' puts the linked clip on a video "
                      "track above everything in the named sequences, or every sequence of bin: over the whole cut, or from "
                      "`at` for `seconds`. stage='build' (apply=true, Avid closed) writes copies in a new bin '_BINRUNNER/BR GFX "
                      "<date>' in the duplicate. The cuts are not changed.")
def graphics(project: str | None = None, stage: str = "plan", apply: bool = False, name: str | None = None, frame: str | None = None,
             text: str | None = None, image: str | None = None, place: str | None = None, size: int | None = None, opacity: int = 70,
             font: str | None = None, ink: str = "#F4EFE3", panel: str = "#0C2540", seconds: float | None = None,
             fade: float | None = None, margin: int | None = None, rate: str = "23.976", clip: str | None = None,
             sequences: str | list[str] | None = None, bin: str | None = None, at: str | float | None = None,
             run: str | None = None, confirmed: _gate(gates.graphics) = None) -> dict:
    from .graphics import graphics as go
    no = confirm.verdict(confirmed, project, "graphics")
    if no:
        return no
    return go(project, stage, apply, name, frame, text, image, place, size, opacity, font, ink, panel, seconds, fade, margin, rate,
              clip, sequences, bin, at, run)


@mcp.tool(description="Set up a project from folders of camera files. stage='plan' (sources = local folders or files) reads every "
                      "video: unique shots, shoot days, what would be made. stage='prep' (apply=true) makes ProRes LT media in the "
                      "background: one frame rate, Rec.709, upright, two mono tracks, time of day as timecode; the camera files are "
                      "only read. stage='status' and 'stop' follow it. stage='build' (apply=true, the project open in Avid) makes the "
                      "bins in folders, links the media with shoot day and camera filled in, and has Avid assemble one string-out per "
                      "shoot day, named <prefix>_DAY_<YYMMDD>. Each stage picks up where it was. The empty project itself is made by "
                      "the editor in Avid (File > New Project) and must be one Binrunner may write in.")
def project_setup(project: str, stage: str = "plan", apply: bool = False, sources: str | list[str] | None = None,
                  prefix: str | None = None, rate: str = "23.976", out_dir: str | None = None, bins: list[str] | None = None,
                  run: str | None = None, confirmed: _gate(gates.project_setup) = None) -> dict:
    from .setup_project import project_setup as go
    no = confirm.verdict(confirmed, project, "project_setup")
    if no:
        return no
    return go(project, stage, apply, sources, prefix, rate, out_dir, bins, run)


@mcp.tool(description="Speaker labels (read-only for Avid): tells the cast member from the interviewer in each interview, "
                      "so `pull`, `stringout` and `speech_search` drop interviewer lines by VOICE, not by wording. The "
                      "interviews are calls with both voices on one track: short windows of each transcript segment get a "
                      "voice embedding (local model, sherpa-onnx; setting speaker_embedding_model) and are split into two "
                      "voices; the one that talks most is the cast member. stage='plan' (default) | 'start' (background, "
                      "resumable) | 'status' (per interview: segments per voice, flags when the split is not reliable).")
def speakers(project: str, stage: str = "plan", only: str | None = None, redo: bool = False) -> dict:
    from .speakers import speakers as run
    return run(project, stage, only, redo)


@mcp.tool(description="Voice split (read-only for Avid): interview lines that hold BOTH voices (labelled 'mixed' by "
                      "`speakers`, e.g. the cast member's last words + the interviewer's next question, or camera set-up "
                      "talk) are listened to again: whisper.cpp word times + short voice windows compared with the "
                      "interview's cast / interviewer voice prints cut each line where the voice changes. `pull` and "
                      "`speech_search` then search only the cast member's pieces. stage='plan' (default) | 'start' "
                      "(background, resumable) | 'status'.")
def voice_split(project: str, stage: str = "plan", only: str | None = None, redo: bool = False) -> dict:
    from .voicesplit import voice_split as run
    return run(project, stage, only, redo)


@mcp.tool(description="Sound tags (read-only for Avid): every transcript line speech_search reads gets speech / singing / "
                      "music scores from a local AudioSet classifier (AST; needs the [picture] extra), once, stored per "
                      "transcript. speech_search uses them to leave out sung lyrics. stage='plan' (default) | 'start' "
                      "(background, resumable) | 'status'.")
def sound_tags(project: str, stage: str = "plan", only: str | None = None, redo: bool = False) -> dict:
    from .soundtags import sound_tags as run
    return run(project, stage, only, redo)


@mcp.tool(description="Speech index (read-only for Avid): makes ALL of a project's footage searchable by what is said, not "
                      "only the interviews. Every clip with audio (b-roll, social, stock, archive) is grouped by its original "
                      "source file, so a master, its transcodes and its consolidated pieces count once; the longest playable "
                      "copy on local disk is transcribed with the `transcribe` engine. Interviews already transcribed are "
                      "reused. Music and SFX bins are skipped (setting speech_exclude_bins). stage='plan' (default) = what "
                      "there is, hours, estimate, what has no playable copy; stage='start' runs it in the background "
                      "(resumable, one file at a time); stage='status' = progress. Never touches a bin or the NAS.")
def speech_index(project: str, stage: str = "plan", only: str | None = None, limit: int | None = None) -> dict:
    from .speech import speech_index as run
    return run(project, stage, only, limit)


@mcp.tool(description="Speech search (read-only): find any spoken line in the interviews AND the indexed footage. Query as "
                      "in `pull`: words that must all appear, \"quoted phrases\", a|b alternatives; who = a cast name/code "
                      "from the bible; where = all | interviews | footage. Each hit: the clip, its bins, the time into the "
                      "clip, the line and the lines around it. A line found in two copies of one recording is reported "
                      "once (also_in), also when the two transcripts differ. A word of up to 3 letters finds itself and "
                      "its own forms (\"mom\" finds mom, moms, mom's, not moment; \"cry\" finds crying, not crystal); add * "
                      "for the start of a word (\"cry*\"). A single word does not match inside a set phrase (\"god\" skips "
                      "\"oh my god\", \"business\" skips \"mind your business\"); `left_out` counts those and a quoted phrase "
                      "finds them. Interview lines holding both voices are split by `voice_split` (only the cast "
                      "member's words are searched) and the camera / light set-up talk before an interview starts is left "
                      "out. Sung lines (lyrics, from `sound_tags`) are left out unless include_sung=True; `left_out_sung` "
                      "counts them. Words over music that may be talk or a record's vocals are kept, marked "
                      "`over_music` and listed after clean speech. Says how much footage is not indexed yet.")
def speech_search(project: str, query: str, who: str | None = None, where: str = "all", max_hits: int = 40,
                  include_sung: bool = False) -> dict:
    from .speech import search as run
    return run(project, query, who, where, max_hits, include_sung)


@mcp.tool(description="Picture index (read-only for Avid): makes a project's footage searchable by what is IN the picture. "
                      "Every clip with picture (video with or without sound, stills, graphics) is grouped by its original "
                      "source file; the best local copy is sampled (one frame every picture_step_s seconds, at most "
                      "picture_max_frames per source), black and flat frames are dropped, and each frame gets an embedding "
                      "from a local image-text model. Needs the optional extra: pip install 'binrunner[picture]'; the model "
                      "file is downloaded once. stage='plan' (default) = what there is to index and how long it takes | "
                      "'start' (background, resumable) | 'status'. only = regex on clip, bin or file name; retry_failed = try "
                      "again the sources that failed before.")
def picture_index(project: str, stage: str = "plan", only: str | None = None, limit: int | None = None,
                  retry_failed: bool = False) -> dict:
    from .picture import picture_index as run
    return run(project, stage, only, limit, retry_failed)


@mcp.tool(description="Picture search (read-only): find shots by plain words (query='a city skyline at night'), with words "
                      "to avoid (not_words), or more like one frame (like='<clip name>@<seconds>', as returned in each "
                      "hit's `like`). who = a cast name/code from the bible (matched on clip, bin and folder names, not on "
                      "faces); where = regex on the bin path. Neighbouring frames of one clip merge into one shot with a "
                      "start and an end; at most per_clip shots per clip. Below the floor (setting picture_floor) the "
                      "answer is nothing_found, not the least bad frames. Each hit: clip, bins, start, end, score. `sheet` "
                      "is a contact sheet image for the editor: show it, do not describe it. Says how much footage is not "
                      "indexed.")
def picture_search(project: str, query: str | None = None, not_words: str | None = None, like: str | None = None,
                   who: str | None = None, where: str | None = None, max_hits: int = 24, per_clip: int = 2) -> dict:
    from .picture import search as run
    return run(project, query, not_words, like, who, where, max_hits, per_clip)


@mcp.tool(description="Bite ledger (Phase 4, read-only): every interview bite a cut uses, in record order: who, interview "
                      "time (consolidated pieces map back to the full interview), transcript text, how many clips make up "
                      "the bite, repeats inside the cut, and which other cuts in the project carry the same bite (Binrunner "
                      "and export copies and stringouts are not counted as reuse). Default sequence = the live cut. "
                      "who= filters by cast member. Writes a report + ~/.binrunner/ledger/<project>.json.")
def bite_ledger(project: str, sequence: str | None = None, who: str | None = None, write_file: bool = True) -> dict:
    from .biteledger import bite_ledger as run
    return run(project, sequence=sequence, who=who, write_file=write_file)


@mcp.tool(description="Read-only: does a duplicate project still hold the real project's cuts? Compares every sequence in both "
                      "projects (matched by mob id) by edit structure (per-track components, positions, lengths, source "
                      "clips). Run before trusting any export from the duplicate; drift = something edited the duplicate project cut.")
def duplicate_drift(duplicate: str, real: str) -> dict:
    from .drift import duplicate_drift as run
    return run(duplicate, real)


@mcp.tool(description="Move Avid's '<cut>.Exported.NN' copies (left by AAF exports) out of the cut bins into the "
                      "'AAF EXPORTS' bin, verified from the bin files (same mob ids, nothing else touched). apply=false = plan. "
                      "apply=true asks the editor to confirm in the client first, when the client can ask.")
def tidy_exports(project: str, apply: bool = False, confirmed: _gate(gates.tidy_exports) = None) -> dict:
    from .aafexports import tidy_exports as run
    no = confirm.verdict(confirmed, project, "tidy_exports")
    if no:
        return no
    return run(project, apply)


@mcp.tool(description="Multicam-style group clips for 2+ angles of the same moment, synced from the AUDIO (camera "
                      "timecodes rarely agree). Setups come from clip-name prefixes (SETUP_A, SETUP_B...) or are listed. "
                      "Each angle is measured against the first; an unsure angle sends its setup to REVIEW. apply=true "
                      "(duplicate project only) builds subclips + groups in a 'BR GROUPS' bin and verifies every angle's sync point.")
def group_angles(project: str, bin: str, setups: list[dict] | None = None, dest_bin: str | None = None,
                 apply: bool = False, confirmed: _gate(gates.group_angles) = None) -> dict:
    from .multigroup import group_angles as run
    no = confirm.verdict(confirmed, project, "group_angles")
    if no:
        return no
    out = run(project, bin, setups, dest_bin, apply)
    if not apply:
        gates.saw_group_angles(project, bin, setups, dest_bin, out)
    return out


@mcp.tool(description="AMA-link local media files into a Binrunner 'BR ' bin (duplicate project only; never the NAS, never copies).")
def link_media(project: str, files: list[str], bin: str | None = None, apply: bool = False,
               confirmed: _gate(gates.link_media) = None) -> dict:
    from .multigroup import link_media as run
    no = confirm.verdict(confirmed, project, "link_media")
    if no:
        return no
    return run(project, files, bin, apply)


@mcp.tool(description="Avid's own sequence rules, checked offline (read-only): every sequence in one bin, or in all "
                      "of a project's bins (about half a minute), against the rules Media Composer's Console checker "
                      "(CheckSequences) reports, plus the one-holder rule whose breach crashes Avid when a bin closes. "
                      "Avid does not run these checks when it opens a bin, so a broken sequence opens fine and fails "
                      "later. Findings name the rule, the sequence and the place. sequence = one sequence by name.")
def seq_check(project: str, bin: str | None = None, sequence: str | None = None) -> dict:
    from .seqcheck import check_project
    return check_project(project, bin, sequence)


@mcp.tool(description="Show the project's bible.yaml (house rules every check lints against).")
def bible_show(project: str) -> dict:
    return tools.bible_show(project)


def tool_path():
    """Apps started from the Dock (Claude Desktop) hand over a bare PATH: add where Homebrew puts ffmpeg."""
    have = os.environ.get("PATH", "").split(os.pathsep)
    os.environ["PATH"] = os.pathsep.join([p for p in have if p]
                                         + [p for p in ("/opt/homebrew/bin", "/usr/local/bin") if p not in have])


def main():
    tool_path()
    mcp.run("stdio")


if __name__ == "__main__":
    main()
