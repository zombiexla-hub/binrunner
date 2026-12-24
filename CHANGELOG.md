# Changelog

## 0.1.0 (unreleased)
First public release. 47 MCP tools across four AE roles:
- **Night AE (read-only):** status, bins, where_is, what_changed, media_check, bin_lint, open_bins, pair_check,
  dailies_report, transcript_tracker, handoff_notes, transcribe.
- **Day AE:** pull, output (preview with timecode burn-in / master / turnover AAF), version_cut, notes_in,
  group_pair, prep_media, link_media.
- **Lead AE:** conform_check, cue_sheet, legal_log, act_timing, turnover_sound, turnover_package, bible_keep,
  project_tidy, label_sequences, tidy_exports, online_cleanup, group_angles, music_registry, duplicate_drift.
- **Associate editor:** bite_ledger, paper_cut_in, stringout, speech_index, speech_search, speakers, voice_split,
  sound_tags, picture_index, picture_search.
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
