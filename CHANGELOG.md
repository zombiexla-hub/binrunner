# Changelog

## 0.1.2 (2026-12-30)
- `rough_mix`: a track can be left out by number or by its name in Avid (`{"MUSIC": "off"}`), for versions without music. `label` names the copies and their bin.
- `batch_export`: a batch stops when Avid stops answering and says at which cut. Start it again and it picks up there. A half-written master no longer counts as done: that cut is exported again.
- `batch_export`: `stage='setting'` finds the base export setting in any Avid user profile on the Mac, not only the newest one.

## 0.1.1 (2026-12-26)
- `batch_export`: upload files play sound and picture together. In 0.1.0 the sound was early by about a frame and a half (62 ms at 23.976). Upload files made with 0.1.0 have this offset; the masters do not. To remake them, move the old upload files away and run the batch again: it uses the masters that are there.

## 0.1.0 (2026-12-26)
First public release. 56 MCP tools across four AE roles:
- **Night AE (read-only):** status, bins, where_is, what_changed, media_check, bin_lint, open_bins, pair_check,
  dailies_report, transcript_tracker, handoff_notes, transcribe.
- **Day AE:** pull, output (preview with timecode burn-in / master / turnover AAF), version_cut, notes_in,
  group_pair, prep_media, link_media.
- **Lead AE:** conform_check, cue_sheet, legal_log, act_timing, turnover_sound, turnover_package, bible_keep,
  project_tidy, label_sequences, tidy_exports, online_cleanup, group_angles, music_registry, duplicate_drift.
- **Associate editor:** bite_ledger, paper_cut_in, stringout, speech_index, speech_search, speakers, voice_split,
  sound_tags, picture_index, picture_search.
- `music_edit`: a song cut to length on the beat, as a sequence with audio dissolves in a new bin.
- `music_cut`: footage cut to a song, picture cuts on the beat, punch-ins, vertical fill.
- `music_selects`: a playlist of whole songs, or the best stretch of each, by name, tempo or energy, as one sequence.
- `music_bed`: a song chosen for each of a set of cuts and laid under it.
- `rough_cut`: shaky stretches, and stretches without the named subject, taken out of a string-out in sync.
- `rough_mix`: clip gain per track in dB or to a measured loudness, as mixed copies.
- `project_setup`: folders of camera files become a project that is ready to cut.
- `graphics`: title cards and watermarks, drawn with alpha and laid over the cuts.
- `batch_export`: a list of cuts exported in the background, with an upload file per platform.
- `seq_check`: Avid's sequence rules checked offline; a gate on both offline writers.
- Write confirm: the editor confirms each project write in the client (`confirm_writes`).
- `status` reports `compat`: installed Media Composer vs tested versions, where the API schema came from, and API
  methods this version lacks. See COMPATIBILITY.md.
- `speech_search`: a word of up to 3 letters finds itself and its own forms ("cry" finds "crying", not "crystal");
  `*` matches the start of a word. A single word does not match inside a set phrase ("oh my god", "mind your
  business"). One recording transcribed twice is reported once. Interview lines holding both voices are cut at
  the voice change (`voice_split`); set-up talk before an interview is left out; sung lyrics are left out and words
  over music are kept and marked `over_music` (`sound_tags`).
- `binrunner-setup`: extracts the API schema from the user's own Media Composer; writes a read-only starter config.
- Settings layer: environment, then `~/.binrunner/config.yaml`, then safe defaults (nothing may be written until a duplicate project is named;
  network mounts denied).
